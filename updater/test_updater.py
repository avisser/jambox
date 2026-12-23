import subprocess
import tempfile
import unittest
import wave
import io
from pathlib import Path

import updater


class Base(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.src = self.root / "src"
        self.src.mkdir()
        self.run_git("init", "-q", "-b", "release")
        self.restarts, self.chimes, self.health = 0, 0, True
        self.v1 = self.commit("one")
        self.u = self.make()
        self.u.bootstrap()

    def make(self):
        def restart():
            self.restarts += 1

        def chime():
            self.chimes += 1
            return True

        return updater.Updater(self.root / "home", str(self.src), restart=restart,
                               healthy=lambda: self.health, chime=chime)

    def run_git(self, *a):
        return subprocess.run(["git", "-C", str(self.src), "-c", "user.name=t", "-c", "user.email=t@example.invalid",
                               "-c", "commit.gpgsign=false", *a], check=True, capture_output=True, text=True).stdout.strip()

    def commit(self, msg, code="x = 1\n"):
        for rel, text in (("recorder/jamrec.py", code), ("recorder/web/index.html", msg)):
            p = self.src / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        self.run_git("add", "-A")
        self.run_git("commit", "-q", "-m", msg)
        return self.run_git("rev-parse", "HEAD")


class UpdaterTests(Base):
    def test_new_release_chimes_once_and_changes_nothing(self):
        v2 = self.commit("two")
        self.assertTrue(self.u.check())
        self.u.check()
        self.assertEqual((self.chimes, self.restarts, self.u.link("current")), (1, 0, self.v1))
        s = self.u.status()
        self.assertEqual((s["available"]["sha"], s["available"]["changes"]), (v2, ["two"]))

    def test_no_chime_when_up_to_date(self):
        self.u.check()
        self.assertEqual(self.chimes, 0)

    def test_install_switches_and_keeps_previous(self):
        v2 = self.commit("two")
        self.u.check()
        self.assertTrue(self.u.install(v2))
        self.assertEqual((self.u.link("current"), self.u.link("previous"), self.restarts), (v2, self.v1, 1))

    def test_install_refuses_a_version_the_user_was_not_shown(self):
        v2 = self.commit("two")
        self.u.check()
        self.commit("three")
        self.u.check()
        with self.assertRaises(updater.UpdateError):
            self.u.install(v2)

    def test_unhealthy_release_is_reverted_and_not_chimed_again(self):
        v2 = self.commit("two")
        self.u.fetch()
        self.health = False
        self.assertFalse(self.u.install(v2))
        self.assertEqual(self.u.link("current"), self.v1)
        self.u.check()
        self.assertEqual(self.chimes, 0)
        self.assertTrue(self.u.status()["available"]["rejected"])

    def test_release_that_does_not_compile_never_goes_live(self):
        v2 = self.commit("two", code="def broken(:\n")
        self.u.check()
        self.assertFalse(self.u.install(v2))
        self.assertEqual((self.u.link("current"), self.restarts), (self.v1, 0))
        self.assertIn("compile", self.u.state["last"]["message"])

    def test_go_back(self):
        v2 = self.commit("two")
        self.u.check()
        self.u.install(v2)
        self.u.rollback()
        self.assertEqual(self.u.link("current"), self.v1)
        self.assertIn(v2, self.u.state["rejected"])

    def test_power_cut_mid_switch_is_settled_on_next_start(self):
        v2 = self.commit("two")
        self.u.fetch()

        def pull_the_plug():
            raise KeyboardInterrupt

        self.u.restart = pull_the_plug
        with self.assertRaises(KeyboardInterrupt):
            self.u.install(v2)
        self.health = False
        u2 = self.make()
        u2.recover()
        self.assertEqual((u2.link("current"), u2.state["pending"]), (self.v1, None))

    def test_old_releases_are_pruned(self):
        for msg in ("two", "three", "four"):
            sha = self.commit(msg)
            self.u.fetch()
            self.u.install(sha)
        self.assertEqual(len(list(self.u.releases.iterdir())), 2)

    def test_failed_update_leaves_go_back_working(self):
        v2 = self.commit("two")
        self.u.fetch()
        self.u.install(v2)
        v3 = self.commit("three")
        self.u.fetch()
        self.health = False
        self.u.install(v3)
        self.assertEqual((self.u.link("current"), self.u.link("previous")), (v2, self.v1))
        self.health = True
        self.u.rollback()
        self.assertEqual(self.u.link("current"), self.v1)

    def test_offline_check_reports_instead_of_raising(self):
        self.u.repo = str(self.root / "gone")
        self.assertFalse(self.u.check())
        self.assertTrue(self.u.check_error)


class HealthTests(unittest.TestCase):
    def check(self, uptimes):
        it = iter(uptimes)

        def probe():
            v = next(it, None)
            return None if v is None else {"uptime": v}

        return updater.wait_healthy(probe, timeout=0.2, stable=4, interval=0.001)

    def test_steady_uptime_is_healthy(self):
        self.assertTrue(self.check([1, 2, 3, 4]))

    def test_crash_loop_is_not(self):
        self.assertFalse(self.check([1, 2, 1, 2, None, 1, 2, 1]))

    def test_chime_is_a_valid_wav(self):
        with wave.open(io.BytesIO(updater.chime_wav())) as w:
            self.assertEqual((w.getnchannels(), w.getframerate()), (2, 48000))


if __name__ == "__main__":
    unittest.main()
