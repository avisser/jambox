"""Put a recorded loop on a pad: write its WAV and point set.toml at it.

Old WAVs are never touched, and the set.toml from before the first recording is kept
as set.toml.orig. Rewriting set.toml drops its comments. Not thread safe.
"""
import json
import os
import shutil
import tomllib
import wave
from pathlib import Path

import numpy as np

import loopset

TARGET = 0.5 * 32767                 # peak level a take is brought to
MAX_BOOST = 8.0                      # so an empty room is not turned up into hiss
EDGE = loopset.RATE * 3 // 1000      # fade at each end, so the seam does not click


def prepare(pcm, frames):
    """Mono int16 bytes from the phone -> stereo int16 of exactly `frames`."""
    if not pcm or len(pcm) % 2 or abs(len(pcm) // 2 - frames) > loopset.RATE // 100:
        raise ValueError(f"expected {frames} samples, got {len(pcm) / 2:g}")
    x = np.frombuffer(pcm, dtype="<i2").astype(np.float32)[:, None]
    x = loopset.fit(np.repeat(x, 2, axis=1), frames)
    peak = np.abs(x).max()
    if peak:
        x = x * min(TARGET / peak, MAX_BOOST)
    ramp = np.linspace(0, 1, EDGE, dtype=np.float32)[:, None]
    x[:EDGE] *= ramp
    x[-EDGE:] *= ramp[::-1]
    return x.astype(np.int16)


def save(folder, take_id, pad, bars, pcm):
    """-> (Loop, file name, the pad's previous entry or None). Same id overwrites."""
    folder = Path(folder)
    cfg = read(folder)
    frames = bars * loopset.bar_frames(cfg["bpm"], cfg.get("beats_per_bar", 4))
    audio = prepare(pcm, frames)
    name = f"take-{take_id}.wav"
    part = folder / (name + ".part")
    with wave.open(str(part), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(loopset.RATE)
        w.writeframes(audio.tobytes())
    os.replace(part, folder / name)
    if not (folder / "set.toml.orig").exists():
        shutil.copyfile(folder / "set.toml", folder / "set.toml.orig")
    previous = put(folder, cfg, pad, {"pad": pad, "file": name, "bars": bars, "gain": 1.0})
    return loopset.Loop(audio, 1.0), name, previous


def restore(folder, pad, previous):
    """Puts a pad's old entry back. -> its Loop, or None if the pad was empty."""
    folder = Path(folder)
    loop = None
    if previous:
        frames = previous["bars"] * loopset.bar_frames(*tempo(read(folder)))
        loop = loopset.Loop(loopset.fit(loopset.read_wav(folder / previous["file"]), frames),
                            float(previous.get("gain", 1.0)))
    put(folder, read(folder), pad, previous)
    return loop


def read(folder):
    return tomllib.loads((folder / "set.toml").read_text())


def tempo(cfg):
    return cfg["bpm"], cfg.get("beats_per_bar", 4)


def put(folder, cfg, pad, entry):
    """Replaces the pad's entry (None removes it) and returns the old one."""
    loops = cfg.get("loop", [])
    previous = next((l for l in loops if l.get("pad") == pad), None)
    loops = [l for l in loops if l.get("pad") != pad] + ([entry] if entry else [])
    lines = [f"{k} = {value(v)}" for k, v in cfg.items() if k != "loop"]
    for l in sorted(loops, key=lambda l: l.get("pad", 0)):
        lines += ["", "[[loop]]"] + [f"{k} = {value(v)}" for k, v in l.items()]
    part = folder / "set.toml.part"
    part.write_text("\n".join(lines) + "\n")
    os.replace(part, folder / "set.toml")
    return previous


def value(v):
    """The TOML for the plain values a set uses (JSON writes them the same way)."""
    return json.dumps(v, ensure_ascii=False)
