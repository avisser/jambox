#!/usr/bin/env python3
"""jamrec: RAM rolling recorder with a phone web UI. Python stdlib only.

Audio is captured from an ALSA device (or any command that writes raw
S16_LE stereo to stdout) into a ring buffer held in RAM. Nothing touches
disk until you explicitly "Keep" a clip, which is written to a mounted
thumb drive. Downloads stream straight from RAM.

Flow: Grab (freezes a copy of the ring in RAM) -> preview/trim in the browser
-> Download to phone and/or Keep on the drive.

Config (environment):
  JAMREC_BUFFER_SECONDS  ring length, default 600 (10 min = ~115 MB at 48k stereo 16-bit)
  JAMREC_DEVICE          ALSA device, default: auto-detect a Scarlett/Focusrite
  JAMREC_SOURCE_CMD      override the capture command (dev/testing)
  JAMREC_RATE            sample rate, default 48000 (must be divisible by 10)
  JAMREC_PORT            default 8080 (the systemd unit uses 80)
  JAMREC_SAVE_DIR        where Keep writes, default /mnt/jam
  JAMREC_REQUIRE_MOUNT   1 (default): refuse to keep unless SAVE_DIR is a real mount
  JAMREC_MAX_SNAPSHOTS   grabs held in RAM at once, default 3
"""
import array
import json
import math
import os
import re
import select
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import threading
import time
import traceback
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

RATE = int(os.environ.get("JAMREC_RATE", 48000))
CHANNELS = 2
FRAME = CHANNELS * 2  # bytes per frame, S16_LE
BLOCK = RATE // 10  # peak/meter resolution: 100 ms
BUFFER_SECONDS = int(os.environ.get("JAMREC_BUFFER_SECONDS", 600))
SAVE_DIR = Path(os.environ.get("JAMREC_SAVE_DIR", "/mnt/jam"))
REQUIRE_MOUNT = os.environ.get("JAMREC_REQUIRE_MOUNT", "1") != "0"
MAX_SNAPSHOTS = int(os.environ.get("JAMREC_MAX_SNAPSHOTS", 3))
WEB_DIR = Path(__file__).resolve().parent / "web"
CHUNK = 1 << 16

if RATE % 10:
    sys.exit("JAMREC_RATE must be divisible by 10")

HAVE_FFMPEG = shutil.which("ffmpeg") is not None
FORMATS = {  # ext -> (content-type, ffmpeg output args)
    "wav": ("audio/wav", None),
    "mp3": ("audio/mpeg", ["-codec:a", "libmp3lame", "-b:a", "192k", "-f", "mp3"]),
    "flac": ("audio/flac", ["-codec:a", "flac", "-f", "flac"]),
}


def available_formats():
    return ["wav", "mp3", "flac"] if HAVE_FFMPEG else ["wav"]


def wav_header(datalen):
    return struct.pack("<4sI4s4sIHHIIHH4sI", b"RIFF", 36 + datalen, b"WAVE", b"fmt ",
                       16, 1, CHANNELS, RATE, RATE * FRAME, FRAME, 16, b"data", datalen)


def block_peak(samples):
    """0..255, square-root scaled so quiet playing is still visible."""
    p = max(max(samples), -min(samples))
    return min(255, int(255 * math.sqrt(min(p, 32768) / 32768)))


# --------------------------------------------------------------------------
# Ring buffer
# --------------------------------------------------------------------------
class Snapshot:
    def __init__(self, pcm, peaks):
        self.id = uuid.uuid4().hex[:10]
        self.pcm = pcm  # bytearray, frozen copy
        self.frames = len(pcm) // FRAME
        self.peaks = peaks  # bytes, one per 100 ms block
        self.created = time.time()

    @property
    def seconds(self):
        return self.frames / RATE


class Ring:
    """Fixed-size circular PCM buffer with a parallel per-100ms peak track."""

    def __init__(self, seconds):
        self.nblocks = seconds * 10
        self.capacity = self.nblocks * BLOCK  # frames; a multiple of BLOCK
        self.buf = bytearray(self.capacity * FRAME)
        self.peaks = bytearray(self.nblocks)
        self.head = 0  # total frames ever written
        self.lock = threading.Lock()
        self.level = 0.0  # 0..1, last completed block
        self.last_clip = 0.0  # monotonic time of last near-full-scale block
        self._tail = b""  # partial frame carried between writes

    def write(self, data):
        if self._tail:
            data, self._tail = self._tail + data, b""
        extra = len(data) % FRAME
        if extra:
            self._tail = bytes(data[-extra:])
            data = data[:-extra]
        if not data:
            return
        with self.lock:
            n = len(data) // FRAME
            if n > self.capacity:  # absurdly large write: keep the newest part
                skip = n - self.capacity
                data = data[skip * FRAME:]
                self.head += skip
                n = self.capacity
            old = self.head
            pos = (old % self.capacity) * FRAME
            first = min(len(data), len(self.buf) - pos)
            self.buf[pos:pos + first] = data[:first]
            if first < len(data):
                self.buf[:len(data) - first] = data[first:]
            self.head = old + n
            for b in range(old // BLOCK, self.head // BLOCK):
                self._finish_block(b)

    def write_silence(self, frames):
        frames = min(frames, self.capacity)
        zeros = bytes(CHUNK - CHUNK % FRAME)
        while frames > 0:
            n = min(frames, len(zeros) // FRAME)
            self.write(zeros[:n * FRAME])
            frames -= n

    def _finish_block(self, b):
        start = (b % self.nblocks) * BLOCK * FRAME
        a = array.array("h")
        a.frombytes(self.buf[start:start + BLOCK * FRAME])
        v = block_peak(a)
        self.peaks[b % self.nblocks] = v
        self.level = v / 255
        if v >= 254:
            self.last_clip = time.monotonic()

    def buffered_seconds(self):
        return min(self.head, self.capacity) / RATE

    def snapshot(self):
        """Freeze a copy of everything currently buffered. None if empty."""
        with self.lock:
            n = min(self.head, self.capacity)
            start = self.head - n
            # Drop up to 100 ms of the oldest audio so blocks line up with peaks.
            start = -(-start // BLOCK) * BLOCK
            n = self.head - start
            if n < RATE // 10:
                return None
            out = bytearray(n * FRAME)
            mv = memoryview(self.buf)
            pos = (start % self.capacity) * FRAME
            first = min(len(out), len(self.buf) - pos)
            out[:first] = mv[pos:pos + first]
            if first < len(out):
                out[first:] = mv[:len(out) - first]
            peaks = bytearray(self.peaks[b % self.nblocks]
                              for b in range(start // BLOCK, self.head // BLOCK))
        tail_frames = n % BLOCK
        if tail_frames:
            a = array.array("h")
            a.frombytes(bytes(out[-tail_frames * FRAME:]))
            peaks.append(block_peak(a))
        return Snapshot(out, bytes(peaks))


# --------------------------------------------------------------------------
# Capture
# --------------------------------------------------------------------------
def detect_device():
    """Find the Scarlett/Focusrite in /proc/asound/cards, else fall back to 'default'."""
    try:
        text = Path("/proc/asound/cards").read_text()
    except OSError:
        return "default"
    cards = re.findall(r"^\s*(\d+)\s+\[(\S+)\s*\]:\s*(.*)$", text, re.M)
    for _, cid, desc in cards:
        if re.search(r"scarlett|focusrite", desc, re.I):
            return f"plughw:CARD={cid},DEV=0"
    for _, cid, desc in cards:
        if "usb" in desc.lower():
            return f"plughw:CARD={cid},DEV=0"
    return "default"


def capture_command():
    override = os.environ.get("JAMREC_SOURCE_CMD")
    if override:
        return shlex.split(override), "custom source"
    dev = os.environ.get("JAMREC_DEVICE") or detect_device()
    return ["arecord", "-D", dev, "-t", "raw", "-f", "S16_LE", "-r", str(RATE),
            "-c", str(CHANNELS), "-q", "-"], dev


class Capture(threading.Thread):
    """Keeps a capture process alive and feeds the ring. Retries forever."""

    def __init__(self, ring):
        super().__init__(daemon=True)
        self.ring = ring
        self.active = False
        self.error = "starting"
        self.device = ""
        self.stopping = False
        self.proc = None
        self._last_data = None

    def run(self):
        while not self.stopping:
            cmd, self.device = capture_command()
            stderr_tail = []
            try:
                self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            except OSError as e:
                self.error = f"cannot start {cmd[0]}: {e}"
                time.sleep(3)
                continue
            drain = threading.Thread(target=self._drain_stderr, args=(self.proc, stderr_tail), daemon=True)
            drain.start()
            fd = self.proc.stdout.fileno()
            got_data = False
            while not self.stopping:
                ready, _, _ = select.select([fd], [], [], 3.0)
                if not ready:
                    self.error = "audio device stalled"
                    break
                chunk = os.read(fd, CHUNK)
                if not chunk:
                    break
                now = time.monotonic()
                if not got_data:
                    got_data = True
                    # Keep the timeline honest across a gap (device unplugged, etc.).
                    if self._last_data is not None:
                        self.ring.write_silence(int((now - self._last_data) * RATE))
                self._last_data = now
                self.active = True
                self.error = ""
                self.ring.write(chunk)
            self.active = False
            try:
                self.proc.kill()
            except OSError:
                pass
            self.proc.wait()
            drain.join(0.5)
            if stderr_tail:
                self.error = stderr_tail[-1]
            elif not self.error:
                self.error = "audio source ended"
            time.sleep(2)

    @staticmethod
    def _drain_stderr(proc, tail):
        for line in proc.stderr:
            line = line.decode(errors="replace").strip()
            if line:
                tail.append(line)
                del tail[:-5]

    def stop(self):
        self.stopping = True
        if self.proc:
            try:
                self.proc.kill()
            except OSError:
                pass


# --------------------------------------------------------------------------
# State shared with the HTTP handlers
# --------------------------------------------------------------------------
ring = Ring(BUFFER_SECONDS)
capture = Capture(ring)
snapshots = {}  # id -> Snapshot, insertion ordered
snap_lock = threading.Lock()
started = time.time()


def mem_available():
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except OSError:
        pass
    return None


def new_snapshot():
    need = int(min(ring.head, ring.capacity) * FRAME * 1.1)
    with snap_lock:
        while len(snapshots) >= MAX_SNAPSHOTS:
            snapshots.pop(next(iter(snapshots)))
        avail = mem_available()
        while snapshots and avail is not None and avail < need + (128 << 20):
            snapshots.pop(next(iter(snapshots)))
            avail = mem_available()
    snap = ring.snapshot()
    if snap is None:
        return None
    with snap_lock:
        snapshots[snap.id] = snap
    return snap


def drive_state():
    d = {"ready": False, "path": str(SAVE_DIR), "free": None, "reason": ""}
    if not SAVE_DIR.is_dir():
        d["reason"] = "no drive folder"
    elif REQUIRE_MOUNT and not os.path.ismount(SAVE_DIR):
        d["reason"] = "no thumb drive mounted"
    elif not os.access(SAVE_DIR, os.W_OK):
        d["reason"] = "drive is read-only"
    else:
        d["ready"] = True
        d["free"] = shutil.disk_usage(SAVE_DIR).free
    return d


def safe_name(s, default="jam"):
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", s or "").strip("._-")[:80]
    return s or default


# --------------------------------------------------------------------------
# Encoding / byte serving
# --------------------------------------------------------------------------
def encoder(mv, fmt):
    """ffmpeg process that turns PCM from `mv` into `fmt`; read its stdout."""
    cmd = ["ffmpeg", "-v", "error", "-f", "s16le", "-ar", str(RATE), "-ac", str(CHANNELS),
           "-i", "pipe:0", *FORMATS[fmt][1], "pipe:1"]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def feed():
        try:
            for i in range(0, len(mv), 1 << 18):
                proc.stdin.write(mv[i:i + (1 << 18)])
        except OSError:
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

    threading.Thread(target=feed, daemon=True).start()
    return proc


class WavSlice:
    """A WAV file view over part of a snapshot, without copying the PCM."""

    def __init__(self, snap, f0, f1):
        self.mv = memoryview(snap.pcm)[f0 * FRAME:f1 * FRAME]
        self.header = wav_header(len(self.mv))
        self.size = len(self.header) + len(self.mv)

    def chunks(self, start, end):  # byte range, inclusive
        h = len(self.header)
        pos = start
        while pos <= end:
            if pos < h:
                e = min(end, h - 1)
                yield self.header[pos:e + 1]
            else:
                p = pos - h
                e = min(end - h, p + CHUNK - 1)
                yield self.mv[p:e + 1]
                e += h
            pos = e + 1


def parse_range(header, size):
    """-> (start, end) inclusive, None for 'no range', or 'bad'."""
    if not header:
        return None
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", header.strip())
    if not m or (m[1] == "" and m[2] == ""):
        return None
    if m[1] == "":
        n = int(m[2])
        if n == 0 or size == 0:
            return "bad"
        return max(0, size - n), size - 1
    start = int(m[1])
    end = min(int(m[2]), size - 1) if m[2] else size - 1
    if start >= size or start > end:
        return "bad"
    return start, end


class HttpError(Exception):
    def __init__(self, code, msg):
        self.code, self.msg = code, msg


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "jamrec"

    def log_message(self, fmt, *args):  # keep journald (and RAM) quiet
        pass

    def do_GET(self):
        self.route("GET")

    def do_POST(self):
        self.route("POST")

    def do_DELETE(self):
        self.route("DELETE")

    # ---- plumbing ----
    def send_json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b""
        try:
            return json.loads(raw) if raw else {}
        except ValueError:
            raise HttpError(400, "bad JSON")

    def send_ranged(self, size, ctype, chunks, extra=None):
        rng = parse_range(self.headers.get("Range"), size)
        if rng == "bad":
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        start, end = rng if rng else (0, size - 1)
        self.send_response(206 if rng else 200)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(max(0, end - start + 1)))
        if rng:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if size:
            for c in chunks(start, end):
                self.wfile.write(c)

    def route(self, method):
        try:
            url = urllib.parse.urlsplit(self.path)
            q = dict(urllib.parse.parse_qsl(url.query))
            parts = [urllib.parse.unquote(p) for p in url.path.split("/") if p]
            self.dispatch(method, parts, q)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
        except HttpError as e:
            self.send_json({"error": e.msg}, e.code)
        except Exception:
            traceback.print_exc()
            try:
                self.send_json({"error": "internal error"}, 500)
            except OSError:
                self.close_connection = True

    def get_snap(self, sid):
        snap = snapshots.get(sid)
        if not snap:
            raise HttpError(404, "that grab is gone (the Pi restarted or it was evicted)")
        return snap

    def selection(self, snap, q):
        try:
            s = float(q.get("start", 0))
            e = float(q.get("end", snap.seconds))
        except ValueError:
            raise HttpError(400, "bad start/end")
        f0 = max(0, min(snap.frames, round(s * RATE)))
        f1 = max(0, min(snap.frames, round(e * RATE)))
        if f1 - f0 < RATE // 20:
            raise HttpError(400, "selection is empty")
        return f0, f1

    # ---- routes ----
    def dispatch(self, method, parts, q):
        if method == "GET" and not parts:
            body = (WEB_DIR / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if method == "GET" and parts == ["favicon.ico"]:
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if parts[:1] == ["api"]:
            return self.api(method, parts[1:], q)
        if method == "GET" and len(parts) == 2 and parts[0] == "saved":
            return self.serve_saved(parts[1], q)
        raise HttpError(404, "not found")

    def api(self, method, parts, q):
        if method == "GET" and parts == ["status"]:
            return self.send_json({
                "recording": capture.active,
                "error": capture.error,
                "device": capture.device,
                "level": ring.level,
                "clipping": time.monotonic() - ring.last_clip < 5,
                "buffered": ring.buffered_seconds(),
                "capacity": BUFFER_SECONDS,
                "snapshots": [{"id": s.id, "seconds": s.seconds, "created": s.created}
                              for s in list(snapshots.values())],
                "drive": drive_state(),
                "formats": available_formats(),
                "uptime": time.time() - started,
                "now": time.time(),
            })
        if parts == ["snapshots"] and method == "POST":
            snap = new_snapshot()
            if not snap:
                raise HttpError(409, "nothing recorded yet")
            return self.send_json({"id": snap.id, "seconds": snap.seconds})
        if parts[:1] == ["snapshots"] and len(parts) >= 2:
            snap = self.get_snap(parts[1])
            rest = parts[2:]
            if not rest and method == "GET":
                return self.send_json({"id": snap.id, "seconds": snap.seconds, "rate": RATE,
                                       "block": 0.1, "peaks": list(snap.peaks)})
            if not rest and method == "DELETE":
                with snap_lock:
                    snapshots.pop(snap.id, None)
                return self.send_json({"ok": True})
            if len(rest) == 1 and method == "GET" and rest[0].startswith("audio."):
                return self.serve_audio(snap, rest[0].split(".", 1)[1], q)
            if rest == ["keep"] and method == "POST":
                return self.keep(snap, self.read_json())
        if parts == ["saved"] and method == "GET":
            return self.send_json({"drive": drive_state(), "files": list_saved()})
        if len(parts) == 2 and parts[0] == "saved" and method == "DELETE":
            path = saved_path(parts[1])
            path.unlink()
            return self.send_json({"ok": True})
        raise HttpError(404, "not found")

    def serve_audio(self, snap, ext, q):
        if ext not in available_formats():
            raise HttpError(400, f"format {ext} not available")
        f0, f1 = self.selection(snap, q)
        name = safe_name(q.get("name")) + "." + ext
        extra = {"Cache-Control": "no-store"}
        if q.get("dl"):
            extra["Content-Disposition"] = f'attachment; filename="{name}"'
        if ext == "wav":
            wav = WavSlice(snap, f0, f1)
            return self.send_ranged(wav.size, "audio/wav", wav.chunks, extra)
        proc = encoder(memoryview(snap.pcm)[f0 * FRAME:f1 * FRAME], ext)
        self.send_response(200)
        self.send_header("Content-Type", FORMATS[ext][0])
        self.send_header("Connection", "close")
        for k, v in extra.items():
            self.send_header(k, v)
        self.end_headers()
        self.close_connection = True
        try:
            while True:
                data = proc.stdout.read(CHUNK)
                if not data:
                    break
                self.wfile.write(data)
        finally:
            proc.kill()
            proc.wait()

    def keep(self, snap, body):
        drive = drive_state()
        if not drive["ready"]:
            raise HttpError(409, "can't keep: " + drive["reason"])
        ext = body.get("fmt", "wav")
        if ext not in available_formats():
            raise HttpError(400, f"format {ext} not available")
        f0, f1 = self.selection(snap, {"start": body.get("start", 0), "end": body.get("end", snap.seconds)})
        base = safe_name(body.get("name"))
        final = SAVE_DIR / f"{base}.{ext}"
        n = 2
        while final.exists():
            final = SAVE_DIR / f"{base}-{n}.{ext}"
            n += 1
        tmp = final.with_name(final.name + ".part")
        mv = memoryview(snap.pcm)[f0 * FRAME:f1 * FRAME]
        try:
            with open(tmp, "wb") as f:
                if ext == "wav":
                    f.write(wav_header(len(mv)))
                    for i in range(0, len(mv), 1 << 20):
                        f.write(mv[i:i + (1 << 20)])
                else:
                    proc = encoder(mv, ext)
                    shutil.copyfileobj(proc.stdout, f, 1 << 20)
                    if proc.wait() != 0:
                        raise RuntimeError("ffmpeg failed")
                f.flush()
                os.fsync(f.fileno())
            os.rename(tmp, final)
            if hasattr(os, "sync"):
                os.sync()
        except Exception as e:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise HttpError(500, f"write failed: {e}")
        return self.send_json({"name": final.name, "size": final.stat().st_size,
                               "free": shutil.disk_usage(SAVE_DIR).free})

    def serve_saved(self, name, q):
        path = saved_path(name)
        size = path.stat().st_size
        ext = path.suffix[1:]

        def chunks(start, end):
            with open(path, "rb") as f:
                f.seek(start)
                left = end - start + 1
                while left > 0:
                    data = f.read(min(CHUNK, left))
                    if not data:
                        return
                    left -= len(data)
                    yield data

        extra = {}
        if q.get("dl"):
            extra["Content-Disposition"] = f'attachment; filename="{path.name}"'
        self.send_ranged(size, FORMATS[ext][0], chunks, extra)


def saved_path(name):
    if not re.fullmatch(r"[A-Za-z0-9._-]+\.(wav|mp3|flac)", name) or name.startswith("."):
        raise HttpError(400, "bad file name")
    path = SAVE_DIR / name
    if not path.is_file():
        raise HttpError(404, "no such file")
    return path


def list_saved():
    if not SAVE_DIR.is_dir():
        return []
    out = []
    for p in SAVE_DIR.iterdir():
        if p.suffix[1:] in FORMATS and not p.name.startswith("."):
            st = p.stat()
            out.append({"name": p.name, "size": st.st_size, "mtime": st.st_mtime})
    return sorted(out, key=lambda f: -f["mtime"])


def main():
    port = int(os.environ.get("JAMREC_PORT", 8080))
    capture.start()
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    server.daemon_threads = True
    signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=server.shutdown).start())
    print(f"jamrec: {BUFFER_SECONDS}s RAM buffer, http://0.0.0.0:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        capture.stop()


if __name__ == "__main__":
    main()
