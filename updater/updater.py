#!/usr/bin/env python3
"""jambox updater: announces new releases, installs them only when asked. Stdlib only.

Layout under JAMBOX_HOME (a writable partition on the Pi):
  repo.git/        bare mirror of the release branch
  releases/<sha>/  one unpacked copy per version
  current          symlink to the version the services run
  previous         symlink to the version before it
  state.json       pending switch and rejected versions

Config (environment):
  JAMBOX_HOME           default /srv/jambox
  JAMBOX_REPO           git URL (or path) to fetch from
  JAMBOX_BRANCH         default release
  JAMBOX_PORT           default 8081
  JAMBOX_CHECK_SECONDS  default 900
  JAMBOX_RESTART_CMD    restarts the services that run from `current`
  JAMBOX_HEALTH_URL     must answer with JSON containing `uptime`
  JAMBOX_CHIME_DEVICE   ALSA device, default: auto-detect a Scarlett
  JAMBOX_CHIME_CMD      override the player; the WAV path is appended ("true" silences it)
"""
import array
import io
import json
import math
import os
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request
import wave
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

REQUIRED = ["recorder/jamrec.py", "recorder/web/index.html"]


class UpdateError(Exception):
    pass


class Updater:
    def __init__(self, home, repo, branch="release", restart=None, healthy=None, chime=None):
        self.home = Path(home)
        self.repo = repo
        self.branch = branch
        self.releases = self.home / "releases"
        self.gitdir = self.home / "repo.git"
        self.restart = restart or restart_services
        self.healthy = healthy or wait_healthy
        self.chime = chime or play_chime
        self.lock = threading.Lock()  # one git or switch operation at a time
        self.busy = ""
        self.check_error = "not checked yet"
        self.checked_at = None
        self.chimed = None
        self.releases.mkdir(parents=True, exist_ok=True)
        self._state_path = self.home / "state.json"
        try:
            self.state = json.loads(self._state_path.read_text())
        except (OSError, ValueError):
            self.state = {}
        self.state.setdefault("pending", None)
        self.state.setdefault("rejected", [])
        self.state.setdefault("last", None)

    # ---- small helpers ----
    def git(self, *args, binary=False, timeout=120):
        r = subprocess.run(["git", f"--git-dir={self.gitdir}", *args], capture_output=True, timeout=timeout)
        if r.returncode:
            lines = r.stderr.decode(errors="replace").strip().splitlines()
            raise UpdateError(lines[-1] if lines else f"git {args[0]} failed")
        return r.stdout if binary else r.stdout.decode(errors="replace").strip()

    def save(self):
        tmp = self._state_path.with_suffix(".tmp")
        with open(tmp, "w") as f:
            json.dump(self.state, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self._state_path)

    def link(self, name):
        """Version id the `current` / `previous` symlink points at, or None."""
        p = self.home / name
        return Path(os.readlink(p)).name if p.is_symlink() and p.exists() else None

    def point(self, name, sha):
        tmp = self.home / (name + ".new")
        if tmp.is_symlink():
            tmp.unlink()
        os.symlink(Path("releases") / sha, tmp)
        os.replace(tmp, self.home / name)  # atomic: a power cut leaves old or new
        os.sync()

    def head(self):
        try:
            return self.git("rev-parse", "--verify", "-q", f"refs/heads/{self.branch}")
        except (UpdateError, OSError):
            return None

    def describe(self, sha):
        if not sha:
            return None
        date, subject = self.git("log", "-1", "--format=%cs%x00%s", sha).split("\0", 1)
        return {"sha": sha, "short": sha[:7], "date": date, "subject": subject}

    # ---- fetching and unpacking ----
    def fetch(self):
        if not (self.gitdir / "HEAD").exists():
            subprocess.run(["git", "init", "-q", "--bare", str(self.gitdir)], check=True)
        self.git("fetch", "-q", "--no-tags", self.repo, f"+refs/heads/{self.branch}:refs/heads/{self.branch}")

    def check(self):
        """Fetch, and chime once per new version. Returns True if the fetch worked."""
        with self.lock:
            try:
                self.fetch()
                self.check_error = ""
                self.checked_at = time.time()
            except (UpdateError, OSError, subprocess.SubprocessError) as e:
                self.check_error = str(e)
                return False
            sha = self.head()
        if sha and sha != self.link("current") and sha != self.chimed and sha not in self.state["rejected"]:
            if self.chime():
                self.chimed = sha
        return True

    def prepare(self, sha):
        dest = self.releases / sha
        if dest.is_dir():
            return dest
        tmp = self.releases / (sha + ".tmp")
        shutil.rmtree(tmp, ignore_errors=True)
        data = self.git("archive", "--format=tar", sha, binary=True)
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            tar.extractall(tmp, filter="data")
        for rel in REQUIRED:
            if not (tmp / rel).is_file():
                shutil.rmtree(tmp)
                raise UpdateError(f"release has no {rel}")
        for py in tmp.rglob("*.py"):
            try:
                compile(py.read_bytes(), str(py.relative_to(tmp)), "exec")
            except (SyntaxError, ValueError) as e:
                shutil.rmtree(tmp)
                raise UpdateError(f"release does not compile: {e}")
        os.sync()
        os.replace(tmp, dest)
        return dest

    def prune(self):  # only ever called once a switch is settled
        keep = {self.link("current"), self.link("previous")}
        for p in self.releases.iterdir():
            if p.name not in keep:
                shutil.rmtree(p, ignore_errors=True)

    # ---- switching ----
    def bootstrap(self):
        """First install: take the head of the branch, no health check."""
        with self.lock:
            self.fetch()
            sha = self.head()
            self.prepare(sha)
            self.point("current", sha)
        return sha

    def switch(self, sha):
        """Run version `sha`; go back to the old one if it does not come up."""
        old, older = self.link("current"), self.link("previous")
        self.prepare(sha)
        self.state["pending"] = {"from": old, "to": sha, "older": older}  # survives a power cut
        self.save()
        if old:
            self.point("previous", old)
        self.point("current", sha)
        self.restart()
        if self.healthy():
            self.finish(True, f"now running {sha[:7]}")
            return True
        self.revert(old, sha, older)
        return False

    def revert(self, old, bad, older):
        if old:
            self.point("current", old)
            self.restart()
        if older:  # a failed attempt must not cost the "Go back" target
            self.point("previous", older)
        if bad not in self.state["rejected"]:
            self.state["rejected"].append(bad)
        self.finish(False, f"{bad[:7]} did not start, so {(old or 'nothing')[:7]} was restored")

    def finish(self, ok, message):
        self.state["pending"] = None
        self.state["last"] = {"ok": ok, "message": message, "at": time.time()}
        self.save()
        self.prune()

    def recover(self):
        """At startup: settle a switch that was interrupted by a power cut."""
        with self.lock:
            p = self.state["pending"]
            if not p:
                return
            if self.link("current") != p["to"]:
                self.finish(False, "update was interrupted before it was applied")
            elif self.healthy():
                self.finish(True, f"now running {p['to'][:7]}")
            else:
                self.revert(p["from"], p["to"], p.get("older"))

    def install(self, sha):
        """Install the version the user was shown (must still be the branch head)."""
        with self.lock:
            if sha != self.head() or sha == self.link("current"):
                raise UpdateError("that version is no longer the one on offer; reload the page")
            if sha in self.state["rejected"]:  # the user is trying it again
                self.state["rejected"].remove(sha)
            try:
                return self.switch(sha)
            except UpdateError as e:
                self.finish(False, str(e))
                return False

    def rollback(self):
        with self.lock:
            cur, prev = self.link("current"), self.link("previous")
            if not prev or prev == cur:
                raise UpdateError("there is no previous version")
            if self.switch(prev) and cur not in self.state["rejected"]:
                self.state["rejected"].append(cur)  # don't chime about it again
                self.save()

    def run_in_background(self, label, fn, *args):
        if self.busy:
            raise UpdateError(f"busy: {self.busy}")
        self.busy = label

        def work():
            try:
                fn(*args)
            except Exception as e:  # report it on the page rather than die quietly
                self.state["last"] = {"ok": False, "message": str(e), "at": time.time()}
                self.save()
            finally:
                self.busy = ""

        threading.Thread(target=work, daemon=True).start()

    def status(self):
        cur, head, prev = self.link("current"), self.head(), self.link("previous")
        available = None
        if head and head != cur:
            available = self.describe(head)
            available["rejected"] = head in self.state["rejected"]
            rng = f"{cur}..{head}" if cur else head
            available["changes"] = self.git("log", "--format=%s", "-20", rng).splitlines()
        return {"current": self.describe(cur), "available": available,
                "previous": self.describe(prev) if prev != cur else None,
                "busy": self.busy, "last": self.state["last"],
                "check_error": self.check_error, "checked_at": self.checked_at, "now": time.time()}


# --------------------------------------------------------------------------
# Talking to the rest of the Pi
# --------------------------------------------------------------------------
def restart_services():
    cmd = os.environ.get("JAMBOX_RESTART_CMD", "sudo -n /usr/bin/systemctl restart jamrec.service")
    subprocess.run(shlex.split(cmd), check=False, timeout=60)


def recorder_status():
    url = os.environ.get("JAMBOX_HEALTH_URL", "http://127.0.0.1/api/status")
    try:
        with urllib.request.urlopen(url, timeout=2) as r:
            return json.load(r)
    except (OSError, ValueError):
        return None


def wait_healthy(probe=recorder_status, timeout=45, stable=8, interval=1.0):
    """True once the recorder has stayed up `stable` polls with uptime only rising.

    A missing Scarlett is not a failure; a crash loop (uptime resetting) is.
    """
    deadline = time.monotonic() + timeout
    good, last = 0, -1.0
    while time.monotonic() < deadline:
        time.sleep(interval)
        s = probe()
        up = s.get("uptime") if isinstance(s, dict) else None
        if up is None:
            good, last = 0, -1.0
            continue
        good = good + 1 if up > last else 1
        last = up
        if good >= stable:
            return True
    return False


def chime_wav(rate=48000):
    """Two soft rising notes, stereo S16."""
    out = array.array("h")
    for freq, secs in ((660, 0.18), (990, 0.35)):
        n = int(rate * secs)
        for i in range(n):
            env = min(1.0, i / (rate * 0.01)) * (1 - i / n)
            v = int(7000 * env * math.sin(2 * math.pi * freq * i / rate))
            out.extend((v, v))
    if sys.byteorder == "big":
        out.byteswap()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(out.tobytes())
    return buf.getvalue()


def chime_device():
    try:
        text = Path("/proc/asound/cards").read_text()
    except OSError:
        return "default"
    for cid, desc in re.findall(r"^\s*\d+\s+\[(\S+)\s*\]:\s*(.*)$", text, re.M):
        if re.search(r"scarlett|focusrite", desc, re.I):
            return f"plughw:CARD={cid},DEV=0"
    return "default"


def play_chime():
    """True if it played. A failure is retried at the next check."""
    cmd = os.environ.get("JAMBOX_CHIME_CMD")
    cmd = shlex.split(cmd) if cmd else ["aplay", "-q", "-D", os.environ.get("JAMBOX_CHIME_DEVICE") or chime_device()]
    with tempfile.NamedTemporaryFile(suffix=".wav") as f:
        f.write(chime_wav())
        f.flush()
        try:
            return subprocess.run([*cmd, f.name], capture_output=True, timeout=10).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False


# --------------------------------------------------------------------------
# Web
# --------------------------------------------------------------------------
def make_handler(updater):
    page = Path(__file__).resolve().parent / "index.html"

    class Handler(BaseHTTPRequestHandler):
        server_version = "jambox-updater"

        def log_message(self, fmt, *args):
            pass

        def send(self, code, body, ctype="application/json", cors=False):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if cors:  # lets the recorder page (another port) show its banner
                self.send_header("Access-Control-Allow-Origin", "*")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/":
                return self.send(200, page.read_bytes(), "text/html; charset=utf-8")
            if self.path == "/api/state":
                try:
                    s = updater.status()
                except (UpdateError, OSError) as e:
                    return self.send(500, {"error": str(e)})
                r = recorder_status()
                s["unsaved"] = r and {"buffered": r.get("buffered", 0), "grabs": len(r.get("snapshots", []))}
                return self.send(200, s, cors=True)
            self.send(404, {"error": "not found"})

        def do_POST(self):
            # A custom header cannot be sent cross-site without a CORS preflight,
            # which is never granted, so other web pages can't press these buttons.
            if self.headers.get("X-Jambox") != "1":
                return self.send(403, {"error": "forbidden"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(n) or b"{}")
                if self.path == "/api/check":
                    updater.run_in_background("checking", updater.check)
                elif self.path == "/api/install":
                    updater.run_in_background("installing", updater.install, str(body.get("sha", "")))
                elif self.path == "/api/rollback":
                    updater.run_in_background("going back", updater.rollback)
                else:
                    return self.send(404, {"error": "not found"})
            except (UpdateError, ValueError, AttributeError) as e:
                return self.send(409, {"error": str(e)})
            self.send(202, {"ok": True})

    return Handler


def main():
    u = Updater(os.environ.get("JAMBOX_HOME", "/srv/jambox"), os.environ.get("JAMBOX_REPO", ""),
                os.environ.get("JAMBOX_BRANCH", "release"))
    if not u.repo:
        sys.exit("JAMBOX_REPO is not set")
    if sys.argv[1:] == ["bootstrap"]:
        print("installed", u.bootstrap()[:7])
        return
    port = int(os.environ.get("JAMBOX_PORT", 8081))
    every = int(os.environ.get("JAMBOX_CHECK_SECONDS", 900))

    def checker():
        u.recover()
        while True:
            # Retry soon until wifi (and, with no hardware clock, the time) is up.
            time.sleep(every if u.check() else 20)

    threading.Thread(target=checker, daemon=True).start()
    print(f"updater: http://0.0.0.0:{port} watching {u.repo} ({u.branch})", flush=True)
    ThreadingHTTPServer(("0.0.0.0", port), make_handler(u)).serve_forever()


if __name__ == "__main__":
    main()
