import asyncio
import json
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import numpy as np

import engine
import link
import looper
import loopset
import make_set
import protocol
import reverb
import takes
from engine import FADE_IN, FADE_OUT, GRACE, Engine

BAR = 48000  # a round number for tests


def make(pads=(0, 1, 4), bars=None, one_per_row=False, bar=BAR, level=8000):
    """Loops whose samples are constant, so the output shows exactly what is sounding."""
    loops = {p: loopset.Loop(np.full(((bars or {}).get(p, 1) * bar, 2), level, dtype=np.int16), 1.0) for p in pads}
    return loopset.LoopSet(120, 4, bar, [1, 2, 3, 4] * 2, one_per_row, loops, [])


class Timing(unittest.TestCase):
    def test_first_press_from_silence_starts_at_once(self):
        e = Engine(make())
        e.render(12345)
        e.press(0)
        self.assertEqual((e.state(0), e.clock), (protocol.PLAYING, 0))
        self.assertTrue(e.render(FADE_IN)[-1, 0] > 0)

    def test_start_lands_on_the_exact_bar_frame(self):
        e = Engine(make(level=1000))
        e.press(0)
        e.render(10000)
        e.press(1)
        self.assertEqual(e.state(1), protocol.QUEUED_ON)
        out = e.render(BAR)[:, 0].astype(int)
        line = BAR - 10000
        self.assertTrue(np.all(out[:line] == out[0]))
        self.assertGreater(out[line], out[0])
        self.assertEqual(e.state(1), protocol.PLAYING)

    def test_press_just_after_the_line_counts(self):
        e = Engine(make())
        e.press(0)
        e.render(BAR + GRACE - 1)
        e.press(1)
        self.assertEqual(e.state(1), protocol.PLAYING)
        e.press(4)
        e.render(1)
        e.press(1)
        self.assertEqual(e.state(1), protocol.QUEUED_OFF)

    def test_second_press_cancels(self):
        e = Engine(make())
        e.press(0)
        e.render(10000)
        for _ in range(2):
            e.press(1)
            e.press(0)
        self.assertEqual((e.state(0), e.state(1)), (protocol.PLAYING, protocol.OFF))

    def test_off_fades_out_on_the_line(self):
        e = Engine(make())
        e.press(0)
        e.render(10000)
        e.press(0)
        out = e.render(BAR)[:, 0]
        line = BAR - 10000
        self.assertTrue(out[line - 1] > 0)
        self.assertEqual(out[line + FADE_OUT], 0)
        self.assertEqual(e.voices, [])

    def test_loops_of_different_lengths_stay_in_step(self):
        e = Engine(make(pads=(0, 1), bars={1: 4}, bar=1000))
        e.press(0)
        e.render(2500)
        e.press(1)
        for _ in range(1000):
            e.render(997)
        for v in e.voices:
            self.assertEqual(v.position, e.clock % len(v.loop.audio))

    def test_silence_resets_the_bar(self):
        e = Engine(make())
        e.press(0)
        e.render(30000)
        e.stop()
        e.render(5000)
        e.press(1)
        self.assertEqual((e.clock, e.state(1)), (0, protocol.PLAYING))


class Behaviour(unittest.TestCase):
    def test_empty_pad_does_nothing(self):
        e = Engine(make())
        e.press(9)
        self.assertEqual((e.state(9), e.voices), (protocol.EMPTY, []))

    def test_one_per_row_swaps_on_the_line_and_cancel_undoes_it(self):
        e = Engine(make(one_per_row=True))
        e.press(0)
        e.render(10000)
        e.press(1)
        self.assertEqual((e.state(0), e.state(1)), (protocol.QUEUED_OFF, protocol.QUEUED_ON))
        e.press(1)
        self.assertEqual((e.state(0), e.state(1)), (protocol.PLAYING, protocol.OFF))
        e.press(1)
        e.render(BAR)
        self.assertEqual((e.state(0), e.state(1)), (protocol.OFF, protocol.PLAYING))

    def test_row_and_master_volume(self):
        e = Engine(make())
        e.press(0)
        e.render(1000)
        e.turn(1, -100)
        e.render(512)
        self.assertEqual(int(np.abs(e.render(512)).max()), 0)
        e.turn(1, 100)
        e.turn(6, -100)
        e.render(512)
        self.assertEqual(int(np.abs(e.render(512)).max()), 0)

    def test_everything_at_once_never_clips(self):
        e = Engine(make(pads=range(16), level=32767))
        for p in range(16):
            e.press(p)
        out = e.render(4800)
        self.assertGreater(out.min(), 0)
        self.assertLessEqual(out.max(), 32767)

    def test_new_set_takes_over_on_the_line_keeping_the_bar_count(self):
        e = Engine(make(bars={0: 4}))
        e.press(0)
        e.render(2 * BAR + 100)
        e.change_set(make(bars={0: 4}, bar=BAR // 2))
        e.render(BAR - 200)
        self.assertEqual(e.set.bar_frames, BAR)
        e.render(100)
        self.assertEqual((e.set.bar_frames, e.clock, e.state(0)), (BAR // 2, 3 * BAR // 2, protocol.PLAYING))
        e.render(FADE_OUT)
        self.assertEqual([v.position for v in e.voices], [e.clock % (4 * BAR // 2)])


class Takes(unittest.TestCase):
    def test_from_silence_a_take_starts_on_a_new_bar_0_and_ends_after_one_loop(self):
        e = Engine(make())
        e.render(12345)
        e.arm("abcdef", 9, 2)
        self.assertEqual(e.take[1:], (0, 2 * BAR, False, True))
        self.assertEqual(np.abs(e.render(2 * BAR)).max(), 0)   # no count-in, no click
        e.render(1)
        self.assertIsNone(e.take)

    def test_over_loops_a_take_starts_at_once_and_drops_the_target_pad(self):
        e = Engine(make())
        e.press(0)
        e.press(1)
        e.render(10000)
        e.arm("abcdef", 0, 1)
        self.assertEqual(e.take[1:], (10000, 10000 + BAR, False, False))
        self.assertEqual((e.state(0), e.state(1)), (protocol.OFF, protocol.PLAYING))

    def test_click_is_on_the_beats_after_the_start(self):
        e = Engine(make())
        e.render(100)
        e.arm("abcdef", 9, 1, click=True)
        self.assertGreater(np.abs(e.render(100)).max(), 0)     # on the one, from silence
        e.press(9)
        out = e.render(BAR // 4)
        self.assertEqual(np.abs(out[2000:BAR // 4 - 100]).max(), 0)
        self.assertGreater(np.abs(out[-100:]).max(), 0)        # beat two

    def test_the_master_is_20_percent_down_while_recording(self):
        e = Engine(make(level=1000))
        e.press(0)
        full = int(e.render(1000)[-1, 0])
        e.arm("abcdef", 9, 1)
        self.assertAlmostEqual(int(e.render(1000)[-1, 0]), full * 0.8, delta=2)
        e.cancel_take()
        self.assertEqual(int(e.render(1000)[-1, 0]), full)
        self.assertEqual(e.master, 1.0)

    def test_a_clock_jump_cancels_the_take(self):
        e = Engine(make())
        e.arm("abcdef", 9, 1)
        epoch = e.epoch
        e.press(0)
        self.assertEqual((e.take, e.epoch), (None, epoch + 1))

    def test_replace_swaps_a_playing_pad_and_can_empty_it(self):
        e = Engine(make())
        e.press(0)
        e.render(1000)
        e.replace(0, loopset.Loop(np.zeros((BAR, 2), dtype=np.int16), 1.0))
        e.render(FADE_OUT)
        self.assertEqual(int(np.abs(e.render(512)).max()), 0)
        e.replace(0, None)
        self.assertEqual(e.state(0), protocol.EMPTY)

    def test_save_and_restore_keep_the_set_loadable(self):
        with tempfile.TemporaryDirectory() as d:
            make_set.write_set(d)
            original = Path(d, "set.toml").read_text()
            frames = 2 * loopset.load(d).bar_frames
            pcm = np.full(frames, 1000, dtype="<i2").tobytes()
            _, name, previous = takes.save(d, "abcdef", 3, 2, pcm)
            s = loopset.load(d)
            self.assertEqual((s.warnings, len(s.loops), len(s.loops[3].audio)), ([], 16, frames))
            self.assertEqual(int(s.loops[3].audio.max()), 8000)      # boost is capped
            self.assertEqual(Path(d, "set.toml.orig").read_text(), original)
            takes.restore(d, 3, previous)
            self.assertEqual(len(loopset.load(d).loops[3].audio), frames // 2)
            takes.save(d, "ghijkl", 3, 2, pcm)
            takes.restore(d, 3, None)
            self.assertNotIn(3, loopset.load(d).loops)
            with self.assertRaises(ValueError):
                takes.save(d, "abcdef", 3, 1, pcm)


class Banks(unittest.TestCase):
    def test_hardware_presses_and_lights_follow_the_bank_and_both_keep_playing(self):
        e = Engine(make(pads=(0, 16)))
        e.tap(0)
        e.next_bank()
        self.assertEqual(protocol.decode_state(e.snapshot())[1][0], (1, protocol.OFF))
        e.tap(0)
        e.render(2 * BAR)
        self.assertEqual((e.state(0), e.state(16)), (protocol.PLAYING, protocol.PLAYING))
        e.next_bank()
        self.assertEqual(e.bank, 0)

    def test_knobs_2_4_6_8_are_the_rows_of_the_bank_shown_and_7_the_master(self):
        e = Engine(make())
        for knob in (1, 3, 5, 7):
            e.turn(knob, -knob)
        self.assertEqual([round(v, 2) for v in e.row_volume], [.95, .85, .75, .65, 1, 1, 1, 1])
        e.next_bank()
        e.turn(1, -4)
        e.turn(6, -2)
        for unused in (0, 2, 4):
            e.turn(unused, -5)
        self.assertEqual([round(v, 2) for v in e.row_volume], [.95, .85, .75, .65, .8, 1, 1, 1])
        self.assertEqual(round(e.master, 2), .9)


class Reverb(unittest.TestCase):
    def test_matches_plain_convolution_whatever_the_block_sizes(self):
        x = np.random.default_rng(2).standard_normal((6000, 2)).astype(np.float32)
        r = reverb.Reverb()
        out = np.concatenate([r.process(x[a:b]) for a, b in ((0, 100), (100, 1700), (1700, 1701), (1701, 6000))])
        ir = reverb.impulse_response()
        n = len(x) - reverb.PART
        for side in (0, 1):
            expected = np.convolve(x[:n, side], ir[:n, side])[:n]
            np.testing.assert_allclose(out[reverb.PART:, side], expected, atol=1e-3)
        self.assertEqual(np.abs(out[:reverb.PART]).max(), 0)

    def test_tail_dies_away_and_then_it_rests(self):
        r = reverb.Reverb()
        r.process(np.ones((reverb.PART, 2), dtype=np.float32))
        silence = np.zeros((reverb.PART, 2), dtype=np.float32)
        self.assertGreater(np.abs(r.process(silence)).max(), 0)
        for _ in range(len(r.ir) + 1):
            out = r.process(silence)
        self.assertEqual((np.abs(out).max(), r.quiet > len(r.ir)), (0, True))

    def test_only_a_row_with_a_send_rings_on_after_it_stops(self):
        for knob, rings in ((1, True), (3, False)):     # pad 0 is in the row of knob index 1
            e = Engine(make())
            e.turn(knob, 20, send=True)
            e.press(0)
            e.render(BAR // 2)
            e.stop()
            e.render(FADE_OUT + reverb.PART)
            self.assertEqual(bool(np.abs(e.render(4800)).max() > 0), rings)

    def test_master_silences_the_tail_too(self):
        e = Engine(make())
        e.turn(1, 20, send=True)
        e.press(0)
        e.render(BAR // 2)
        e.turn(6, -100)
        e.render(512)
        self.assertEqual(int(np.abs(e.render(512)).max()), 0)

    def test_shift_turns_the_row_knobs_into_sends_of_the_bank_shown(self):
        e = Engine(make())
        e.next_bank()
        e.set_shift(True)
        e.turn(3, 4)
        e.turn(6, -2)                       # the master is the master either way
        e.turn(5, -2, send=False)           # the page's volume buttons ignore SHIFT
        e.set_shift(False)
        e.turn(3, -2)
        self.assertEqual([round(v, 2) for v in e.row_send], [0, 0, 0, 0, 0, .2, 0, 0])
        self.assertEqual([round(v, 2) for v in e.row_volume], [1, 1, 1, 1, 1, .9, .9, 1])
        self.assertEqual(round(e.master, 2), .9)


class Protocol(unittest.TestCase):
    def test_state_round_trip_is_17_bytes(self):
        e = Engine(make())
        e.press(0)
        e.render(BAR // 2)
        data = e.snapshot()
        self.assertEqual(len(data), 17)
        beat, pads = protocol.decode_state(data)
        self.assertEqual((beat, pads[0], pads[1], pads[9]),
                         (2, (1, protocol.PLAYING), (1, protocol.OFF), (0, protocol.EMPTY)))

    def test_events(self):
        self.assertEqual(protocol.decode_event(bytes([1, 3, 99])), (protocol.PRESS, 3, 99))
        self.assertEqual(protocol.decode_event(bytes([3, 7, 255])).value, -1)
        for bad in (b"", bytes([9, 0, 0]), bytes([1, 16, 1])):
            self.assertIsNone(protocol.decode_event(bad))


class Sets(unittest.TestCase):
    def test_placeholder_set_loads_clean_and_bad_files_leave_a_pad_empty(self):
        with tempfile.TemporaryDirectory() as d:
            make_set.write_set(d)
            s = loopset.load(d)
            self.assertEqual((len(s.loops), s.warnings), (16, []))
            for pad, loop in s.loops.items():
                self.assertEqual(len(loop.audio), (1 if pad < 4 else 4) * s.bar_frames)
                self.assertGreater(np.abs(loop.audio).max(), 1000)
            with open(f"{d}/drums-1.wav", "wb") as f:
                f.write(b"junk")
            s = loopset.load(d)
            self.assertEqual((0 in s.loops, len(s.loops), len(s.warnings)), (False, 15, 1))

@unittest.skipUnless(shutil.which("openssl"), "needs openssl")
class Certificates(unittest.TestCase):
    def make_pair(self, folder, cn):
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                        "-subj", f"/CN={cn}", "-keyout", folder / "server.key",
                        "-out", folder / "server.crt"], check=True, capture_output=True)

    def served(self, port):
        return ssl.get_server_certificate(("127.0.0.1", port))

    def test_a_renewed_certificate_is_served_without_a_restart(self):
        with tempfile.TemporaryDirectory() as d:
            certs = Path(d)
            self.make_pair(certs, "old")
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(certs / "server.crt", certs / "server.key")
            server = ThreadingHTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            server.handle_error = lambda *_: None
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            port, old = server.server_address[1], self.served(server.server_address[1])
            stamp = looper.cert_stamp(certs)

            key = (certs / "server.key").read_bytes()
            self.make_pair(certs, "new")
            new_key = (certs / "server.key").read_bytes()
            (certs / "server.key").write_bytes(key)    # half copied: the old one stays
            self.assertEqual(looper.reload_certs(context, certs, stamp), stamp)
            self.assertEqual(self.served(port), old)

            (certs / "server.key").write_bytes(new_key)
            self.assertNotEqual(looper.reload_certs(context, certs, stamp), stamp)
            self.assertNotEqual(self.served(port), old)


class Web(unittest.TestCase):
    def setUp(self):
        self.player = looper.Player(make(), {0: "drums"})
        server = ThreadingHTTPServer(("127.0.0.1", 0), looper.make_handler(self.player))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"

    def post(self, path, body, header=True):
        req = urllib.request.Request(self.url + path, json.dumps(body).encode(), {"X-Jambox": "1"} if header else {})
        try:
            with urllib.request.urlopen(req) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def test_press_reaches_the_engine_on_the_next_block(self):
        self.assertEqual(self.post("/api/press", {"pad": 0}), 202)
        self.player.block(512)
        with urllib.request.urlopen(self.url + "/api/state") as r:
            pad = json.load(r)["pads"][0]
        self.assertEqual(pad, {"colour": "red", "state": protocol.PLAYING, "name": "drums"})

    def test_bad_or_cross_site_requests_are_refused(self):
        self.assertEqual(self.post("/api/press", {"pad": 0}, header=False), 403)
        self.assertEqual(self.post("/api/press", {"pad": 32}), 400)
        self.assertEqual(self.post("/api/press", {}), 400)
        self.assertTrue(self.player.commands.empty())

class Upload(unittest.TestCase):
    def test_upload_puts_the_loop_on_the_pad_and_revert_removes_it(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "set.toml").write_text("bpm = 120\n")
            player = looper.Player(loopset.load(d), {}, Path(d))
            server = ThreadingHTTPServer(("127.0.0.1", 0), looper.make_handler(player))
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            url = f"http://127.0.0.1:{server.server_port}/api/"

            def post(path, data):
                try:
                    with urllib.request.urlopen(urllib.request.Request(url + path, data, {"X-Jambox": "1"})) as r:
                        return r.status
                except urllib.error.HTTPError as e:
                    return e.code

            pcm = bytes(2 * player.engine.set.bar_frames)
            self.assertEqual(post("take?id=../../x&pad=5&bars=1", pcm), 400)
            self.assertEqual(post("take?id=abcdef&pad=5&bars=1", pcm[:100]), 400)
            self.assertEqual(post("take?id=abcdef&pad=5&bars=1", pcm), 200)
            player.block(512)
            self.assertEqual(player.view["pads"][5]["state"], protocol.OFF)
            self.assertEqual(post("revert", b'{"id": "abcdef"}'), 200)
            player.block(512)
            self.assertEqual(player.view["pads"][5]["state"], protocol.EMPTY)
            self.assertEqual(post("revert", b'{"id": "abcdef"}'), 400)


class FakePad:
    """Stands in for bleak's client: one press, then hangs up after the first light write."""

    def __init__(self):
        self.is_connected, self.written = True, []

    async def start_notify(self, uuid, callback):
        callback(None, bytearray([protocol.PRESS, 0, 100]))

    async def write_gatt_char(self, uuid, data, response):
        self.written.append((uuid, bytes(data)))
        self.is_connected = False


class Link(unittest.TestCase):
    def test_session_passes_presses_in_and_state_out(self):
        player, pad = looper.Player(make(), {}), FakePad()
        asyncio.run(link.session(pad, player))
        self.assertEqual(player.commands.get_nowait(), ("set_shift", False))
        self.assertEqual(player.commands.get_nowait(), ("tap", 0))
        self.assertEqual(pad.written, [(protocol.STATE_UUID, player.snapshot)])

    def test_stop_button_and_knob(self):
        self.assertEqual(link.command(bytes([protocol.BUTTON, 6, 1])), ("stop",))
        self.assertIsNone(link.command(bytes([protocol.BUTTON, 6, 0])))
        self.assertEqual(link.command(bytes([protocol.KNOB, 2, 254])), ("turn", 2, -2))
        self.assertEqual(link.command(bytes([protocol.BUTTON, 1, 1])), ("next_bank",))
        self.assertEqual(link.command(bytes([protocol.BUTTON, 8, 1])), ("set_shift", True))
        self.assertEqual(link.command(bytes([protocol.BUTTON, 8, 0])), ("set_shift", False))

    def test_only_a_pad_the_system_still_holds_is_disconnected(self):
        calls = []

        async def bluetoothctl(*args):
            calls.append(args)
            if args[0] == "devices":
                return "Device AA:AA speaker\nDevice BB:BB SMC-PAD\n"
            return f"UUID: Vendor ({protocol.SERVICE_UUID})" if args == ("info", "BB:BB") else ""

        asyncio.run(link.release_stale(bluetoothctl))
        self.assertEqual([c for c in calls if c[0] == "disconnect"], [("disconnect", "BB:BB")])


@unittest.skipUnless(shutil.which("c++"), "no C++ compiler")
class PadSketch(unittest.TestCase):
    def test_sketch_decodes_what_the_pi_encodes(self):
        here = Path(__file__).resolve().parent / "sketch" / "PadLooper"
        pads = [(i % 10, i % 5) for i in range(16)]
        data = ",".join(map(str, protocol.encode_state(3, pads)))
        code = """#include <cstdio>
#include "pad_state.h"
int main() {
  uint8_t d[] = {%s}; padlooper::View v;
  if (!padlooper::decode(d, 17, v) || padlooper::decode(d, 16, v)) return 1;
  printf("%%d", v.beat);
  for (int i = 0; i < 16; i++) printf(" %%d %%d", v.colour[i], v.state[i]);
}""" % data
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "t.cpp").write_text(code)
            subprocess.run(["c++", "-std=c++11", "-I", str(here), f"{d}/t.cpp", "-o", f"{d}/t"], check=True)
            out = subprocess.run([f"{d}/t"], check=True, capture_output=True, text=True).stdout.split()
        self.assertEqual(list(map(int, out)), [3] + [x for pair in pads for x in pair])


if __name__ == "__main__":
    unittest.main()
