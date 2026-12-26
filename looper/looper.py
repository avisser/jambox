#!/usr/bin/env python3
"""Runs the engine: audio out, plus a web page that shows the pads and can press them.

    python3 looper.py [set folder] [--silent]

Config (environment):
  LOOPER_HOST    default 127.0.0.1 (use 0.0.0.0 to reach it from a phone)
  LOOPER_PORT    default 8082
  LOOPER_PAD     1 to connect to the pad over Bluetooth (needs bleak)
  LOOPER_DEVICE  part of an output device name, default "scarlett", else the system default
  LOOPER_BLOCK   frames per audio block, default 512 (raise it if the output underruns)
  LOOPER_CERTS   folder with server.crt and server.key, default ./certs (see setup_https.sh);
                 when they exist the page is also served over https, which phone mics need
  LOOPER_TLS_PORT default 8443
"""
import json
import os
import queue
import re
import ssl
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import loopset
import protocol
import takes
from engine import Engine

BLOCK = int(os.environ.get("LOOPER_BLOCK", 512))
HERE = Path(__file__).resolve().parent
WEB = HERE / "web"
CERTS = Path(os.environ.get("LOOPER_CERTS", HERE / "certs"))
MAX_UPLOAD = 8 << 20  # bytes; four bars at 40 bpm is under 3 MB


class Player:
    """Owns the engine. Only the audio thread touches it; others send commands."""

    def __init__(self, loops, names, folder=None):
        self.folder = folder
        self.files = threading.Lock()  # one upload changes the set at a time
        self.originals = {}            # take id -> (pad, the entry it replaced)
        self.engine = Engine(loops)
        self.names = names
        self.commands = queue.SimpleQueue()
        self.output = "starting"
        self.underruns = 0
        self.peak = 0.0
        self.load = 0.0  # render time as a share of the block it fills
        self.pad = "off"
        self.snapshot = self.engine.snapshot()  # what the pad should show
        self.view = self._view()
        self.stamp = (time.monotonic(), 0.0, 0, None)

    def block(self, frames, latency=0.0):
        """`latency`: seconds until these frames come out of the speaker."""
        started = time.perf_counter()
        while not self.commands.empty():
            name, *args = self.commands.get()
            getattr(self.engine, name)(*args)
        e = self.engine
        self.stamp = (time.monotonic(), e.clock - latency * loopset.RATE, e.epoch, e.take)
        out = self.engine.render(frames)
        self.peak = max(self.peak * 0.9, abs(int(out.max())) / 32767, abs(int(out.min())) / 32767)
        self.load = max(self.load * 0.99, (time.perf_counter() - started) * loopset.RATE / frames)
        self.snapshot = self.engine.snapshot()
        self.view = self._view()
        return out

    def _view(self):
        e = self.engine
        beat, pads = protocol.decode_state(e.snapshot())
        first = e.bank * protocol.PADS
        return {"beat": beat, "beats": e.set.beats_per_bar, "bpm": e.set.bpm,
                "bar": e.clock // e.set.bar_frames,
                "pads": [{"colour": protocol.COLOURS[c], "state": s, "name": self.names.get(first + i, "")}
                         for i, (c, s) in enumerate(pads)],
                "rows": e.row_volume[first // 4:first // 4 + 4],
                "sends": e.row_send[first // 4:first // 4 + 4], "master": e.master, "bank": e.bank}

    def clock(self):
        """What is coming out of the speaker now, for the phone to time a take against."""
        at, heard, epoch, take = self.stamp
        return {"heard": heard + (time.monotonic() - at) * loopset.RATE, "epoch": epoch,
                "bar_frames": self.engine.set.bar_frames, "take": take._asdict() if take else None}

    def save_take(self, take_id, pad, bars, pcm):
        with self.files:
            if take_id in self.originals and self.originals[take_id][0] != pad:
                raise ValueError("that take belongs to another pad")
            loop, name, previous = takes.save(self.folder, take_id, pad, bars, pcm)
            self.originals.setdefault(take_id, (pad, previous))
            self.names[pad] = Path(name).stem
            self.commands.put(("replace", pad, loop))

    def revert_take(self, take_id):
        with self.files:
            pad, previous = self.originals[take_id]
            loop = takes.restore(self.folder, pad, previous)
            del self.originals[take_id]
            self.names[pad] = Path(previous["file"]).stem if previous else ""
            self.commands.put(("replace", pad, loop))

    def state(self):
        return {**self.view, "output": self.output, "pad": self.pad, "underruns": self.underruns,
                "peak": self.peak, "load": self.load, "warnings": self.engine.set.warnings}


def play_silently(player):
    """No sound card: keep time by the wall clock, so the page behaves as usual."""
    player.output = "silent (no audio device)"
    due = time.monotonic()
    while True:
        player.block(BLOCK)
        due += BLOCK / loopset.RATE
        time.sleep(max(0.0, due - time.monotonic()))


def play(player):
    """Opens the output, and keeps retrying if it goes away."""
    import pyaudio

    wanted = os.environ.get("LOOPER_DEVICE", "scarlett").lower()

    def callback(_in, frames, when, status):
        if status & pyaudio.paOutputUnderflow:
            player.underruns += 1
        latency = when.get("output_buffer_dac_time", 0) - when.get("current_time", 0)
        if not 0 < latency < 1:      # some drivers report nothing useful
            latency = fallback
        return player.block(frames, latency).tobytes(), pyaudio.paContinue

    while True:
        audio = pyaudio.PyAudio()  # a fresh one sees newly plugged devices
        try:
            devices = [audio.get_device_info_by_index(i) for i in range(audio.get_device_count())]
            device = next((d for d in devices if wanted in d["name"].lower() and d["maxOutputChannels"] >= 2), None)
            device = device or audio.get_default_output_device_info()
            stream = audio.open(format=pyaudio.paInt16, channels=2, rate=loopset.RATE, output=True,
                                output_device_index=device["index"], frames_per_buffer=BLOCK,
                                stream_callback=callback, start=False)
            fallback = stream.get_output_latency()
            stream.start_stream()
            player.output = device["name"]
            while stream.is_active():
                time.sleep(0.5)
            player.output = "audio stopped, reopening"
        except OSError as e:
            player.output = f"no audio: {e}"
        finally:
            audio.terminate()
        time.sleep(2)


def check_pad(value):
    pad = int(value)
    if not 0 <= pad < protocol.LOOPS:
        raise ValueError("no such pad")
    return pad


def check_bars(value):
    bars = int(value)
    if bars not in (1, 2, 4):
        raise ValueError("bars must be 1, 2 or 4")
    return bars


def check_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-z0-9]{6,20}", value):
        raise ValueError("bad take id")
    return value


def parse_command(path, body):
    """(engine method, args...) for a POST, or None. Raises on bad values."""
    if path == "/api/press":
        return "press", check_pad(body["pad"])
    if path == "/api/bank":
        return ("next_bank",)
    if path == "/api/stop":
        return ("stop",)
    if path == "/api/turn":
        # The page says which it means, whatever SHIFT on the pad is doing.
        return "turn", int(body["knob"]), int(body["steps"]), bool(body.get("send"))
    if path == "/api/arm":
        pad, bars = check_pad(body["pad"]), check_bars(body["bars"])
        return "arm", check_id(body["id"]), pad, bars, bool(body.get("click"))
    if path == "/api/cancel":
        return ("cancel_take",)
    return None


def make_handler(player):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass

        def send(self, code, body, ctype="application/json", headers=()):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for header in headers:
                self.send_header(*header)
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/":
                return self.send(200, (WEB / "index.html").read_bytes(), "text/html; charset=utf-8")
            if self.path == "/record.js":
                return self.send(200, (WEB / "record.js").read_bytes(), "text/javascript; charset=utf-8")
            if self.path == "/api/https":   # the name the certificate is for, if known
                name = CERTS / "name"
                host = name.read_text().strip() if name.exists() else None
                # The recorder's page, on another port, reads this to link here.
                return self.send(200, {"host": host}, headers=[("Access-Control-Allow-Origin", "*")])
            if self.path == "/api/clock":
                return self.send(200, player.clock())
            if self.path == "/api/state":
                return self.send(200, player.state())
            self.send(404, {"error": "not found"})

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            if not 0 <= length <= MAX_UPLOAD:
                self.close_connection = True   # the body is left unread
                return self.send(413, {"error": "too big"})
            raw = self.rfile.read(length)
            # Other websites can't set this header, so they can't press pads.
            if self.headers.get("X-Jambox") != "1":
                return self.send(403, {"error": "forbidden"})
            url = urllib.parse.urlsplit(self.path)
            if url.path == "/api/take":
                return self.take(dict(urllib.parse.parse_qsl(url.query)), raw)
            try:
                if url.path == "/api/revert":
                    player.revert_take(check_id(json.loads(raw)["id"]))
                    return self.send(200, {"ok": True})
                command = parse_command(self.path, json.loads(raw or b"{}"))
            except (KeyError, TypeError, ValueError) as e:
                return self.send(400, {"error": str(e)})
            if not command:
                return self.send(404, {"error": "not found"})
            player.commands.put(command)
            self.send(202, {"ok": True})

        def take(self, q, pcm):
            """The body is the loop itself: 48 kHz mono 16-bit samples."""
            try:
                player.save_take(check_id(q["id"]), check_pad(q["pad"]), check_bars(q["bars"]), pcm)
            except (KeyError, ValueError) as e:
                return self.send(400, {"error": str(e)})
            except OSError as e:
                return self.send(500, {"error": f"could not save: {e}"})
            self.send(200, {"ok": True})

    return Handler


def cert_stamp(certs):
    return tuple((certs / f).stat().st_mtime_ns for f in ("server.crt", "server.key"))


def reload_certs(context, certs, loaded):
    """Load a renewed certificate. Returns the stamp of the one now in use."""
    try:
        stamp = cert_stamp(certs)
        if stamp != loaded:
            # Try it aside first: a half-copied pair must not spoil the live context.
            for c in (ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER), context):
                c.load_cert_chain(certs / "server.crt", certs / "server.key")
        return stamp
    except OSError:   # ssl.SSLError is one too; try again next time
        return loaded


def watch_certs(context, certs, loaded):
    while True:
        time.sleep(60)
        loaded = reload_certs(context, certs, loaded)


def tls_server(address, handler, certs):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    loaded = cert_stamp(certs)
    context.load_cert_chain(certs / "server.crt", certs / "server.key")
    threading.Thread(target=watch_certs, args=(context, certs, loaded), daemon=True).start()
    server = ThreadingHTTPServer(address, handler)
    # Handshake on first read, in the request's own thread, so a slow phone holds up nobody.
    server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    server.handle_error = lambda *_: None   # phones that give up during the handshake
    return server


def main():
    args = [a for a in sys.argv[1:] if a != "--silent"]
    folder = Path(args[0] if args else Path(__file__).resolve().parent / "demo-set")
    if not (folder / "set.toml").exists():
        sys.exit(f"no set.toml in {folder} (make one: python3 make_set.py {folder})")
    loops = loopset.load(folder)
    import tomllib
    names = {l.get("pad"): Path(l.get("file", "")).stem
             for l in tomllib.loads((folder / "set.toml").read_text()).get("loop", [])}
    player = Player(loops, names, folder)
    host, port = os.environ.get("LOOPER_HOST", "127.0.0.1"), int(os.environ.get("LOOPER_PORT", 8082))
    server = ThreadingHTTPServer((host, port), make_handler(player))
    silent = "--silent" in sys.argv
    if not silent:
        try:
            import pyaudio  # noqa: F401
        except ImportError:
            print("pyaudio is not installed, running silently", flush=True)
            silent = True
    threading.Thread(target=play_silently if silent else play, args=(player,), daemon=True).start()
    if os.environ.get("LOOPER_PAD") == "1":
        import link
        link.start(player)
    print(f"looper: http://{host}:{port}", flush=True)
    if (CERTS / "server.crt").exists():
        tls_port = int(os.environ.get("LOOPER_TLS_PORT", 8443))
        secure = tls_server((host, tls_port), make_handler(player), CERTS)
        threading.Thread(target=secure.serve_forever, daemon=True).start()
        print(f"looper: https://{host}:{tls_port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
