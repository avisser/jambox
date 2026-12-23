#!/usr/bin/env python3
"""Runs the engine: audio out, plus a web page that shows the pads and can press them.

    python3 looper.py [set folder] [--silent]

Config (environment):
  LOOPER_HOST    default 127.0.0.1 (use 0.0.0.0 to reach it from a phone)
  LOOPER_PORT    default 8082
  LOOPER_PAD     1 to connect to the pad over Bluetooth (needs bleak)
  LOOPER_DEVICE  part of an output device name, default "scarlett", else the system default
  LOOPER_BLOCK   frames per audio block, default 512 (raise it if the output underruns)
"""
import json
import os
import queue
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import loopset
import protocol
from engine import Engine

BLOCK = int(os.environ.get("LOOPER_BLOCK", 512))
PAGE = Path(__file__).resolve().parent / "web" / "index.html"


class Player:
    """Owns the engine. Only the audio thread touches it; others send commands."""

    def __init__(self, loops, names):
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

    def block(self, frames):
        started = time.perf_counter()
        while not self.commands.empty():
            name, *args = self.commands.get()
            getattr(self.engine, name)(*args)
        out = self.engine.render(frames)
        self.peak = max(self.peak * 0.9, abs(int(out.max())) / 32767, abs(int(out.min())) / 32767)
        self.load = max(self.load * 0.99, (time.perf_counter() - started) * loopset.RATE / frames)
        self.snapshot = self.engine.snapshot()
        self.view = self._view()
        return out

    def _view(self):
        e = self.engine
        beat, pads = protocol.decode_state(e.snapshot())
        return {"beat": beat, "beats": e.set.beats_per_bar, "bpm": e.set.bpm,
                "bar": e.clock // e.set.bar_frames,
                "pads": [{"colour": protocol.COLOURS[c], "state": s, "name": self.names.get(i, "")}
                         for i, (c, s) in enumerate(pads)],
                "rows": e.row_volume[:], "master": e.master}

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

    def callback(_in, frames, _time, status):
        if status & pyaudio.paOutputUnderflow:
            player.underruns += 1
        return player.block(frames).tobytes(), pyaudio.paContinue

    while True:
        audio = pyaudio.PyAudio()  # a fresh one sees newly plugged devices
        try:
            devices = [audio.get_device_info_by_index(i) for i in range(audio.get_device_count())]
            device = next((d for d in devices if wanted in d["name"].lower() and d["maxOutputChannels"] >= 2), None)
            device = device or audio.get_default_output_device_info()
            stream = audio.open(format=pyaudio.paInt16, channels=2, rate=loopset.RATE, output=True,
                                output_device_index=device["index"], frames_per_buffer=BLOCK,
                                stream_callback=callback)
            player.output = device["name"]
            while stream.is_active():
                time.sleep(0.5)
            player.output = "audio stopped, reopening"
        except OSError as e:
            player.output = f"no audio: {e}"
        finally:
            audio.terminate()
        time.sleep(2)


def parse_command(path, body):
    """(engine method, args...) for a POST, or None. Raises on bad values."""
    if path == "/api/press":
        pad = int(body["pad"])
        if not 0 <= pad < protocol.PADS:
            raise ValueError("no such pad")
        return "press", pad
    if path == "/api/stop":
        return ("stop",)
    if path == "/api/turn":
        return "turn", int(body["knob"]), int(body["steps"])
    return None


def make_handler(player):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt, *args):
            pass

        def send(self, code, body, ctype="application/json"):
            if not isinstance(body, bytes):
                body = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path == "/":
                return self.send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            if self.path == "/api/state":
                return self.send(200, player.state())
            self.send(404, {"error": "not found"})

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            # Other websites can't set this header, so they can't press pads.
            if self.headers.get("X-Jambox") != "1":
                return self.send(403, {"error": "forbidden"})
            try:
                command = parse_command(self.path, json.loads(raw or b"{}"))
            except (KeyError, TypeError, ValueError) as e:
                return self.send(400, {"error": str(e)})
            if not command:
                return self.send(404, {"error": "not found"})
            player.commands.put(command)
            self.send(202, {"ok": True})

    return Handler


def main():
    args = [a for a in sys.argv[1:] if a != "--silent"]
    folder = Path(args[0] if args else Path(__file__).resolve().parent / "demo-set")
    if not (folder / "set.toml").exists():
        sys.exit(f"no set.toml in {folder} (make one: python3 make_set.py {folder})")
    loops = loopset.load(folder)
    import tomllib
    names = {l.get("pad"): Path(l.get("file", "")).stem
             for l in tomllib.loads((folder / "set.toml").read_text()).get("loop", [])}
    player = Player(loops, names)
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
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
