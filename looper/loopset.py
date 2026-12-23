"""Load a loop set: set.toml plus 48 kHz 16-bit WAVs."""
import tomllib
import wave
from pathlib import Path
from typing import NamedTuple

import numpy as np

import protocol

RATE = 48000


class Loop(NamedTuple):
    audio: np.ndarray  # int16, (frames, 2), exactly bars * bar_frames long
    gain: float


class LoopSet(NamedTuple):
    bpm: float
    beats_per_bar: int
    bar_frames: int
    row_colours: list  # palette indexes, bottom row first, bank A then bank B
    one_per_row: bool
    loops: dict        # pad -> Loop
    warnings: list


def bar_frames(bpm, beats_per_bar):
    return round(RATE * 60 / bpm * beats_per_bar)


def read_wav(path):
    with wave.open(str(path), "rb") as w:
        if w.getframerate() != RATE or w.getsampwidth() != 2 or w.getnchannels() not in (1, 2):
            raise ValueError("need 48 kHz, 16-bit, mono or stereo")
        data = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
        data = data.reshape(-1, w.getnchannels())
    if not len(data):
        raise ValueError("no audio")
    return np.repeat(data, 2, axis=1) if data.shape[1] == 1 else data.copy()


def fit(audio, frames):
    """Trim or pad with silence, so loops can never drift apart."""
    if len(audio) >= frames:
        return audio[:frames]
    return np.concatenate([audio, np.zeros((frames - len(audio), 2), dtype=audio.dtype)])


def load(folder):
    """A bad loop leaves its pad empty and adds a warning; a bad set.toml raises."""
    folder = Path(folder)
    cfg = tomllib.loads((folder / "set.toml").read_text())
    bpm, beats = cfg["bpm"], cfg.get("beats_per_bar", 4)
    if not 40 <= bpm <= 240 or not 1 <= beats <= 12:
        raise ValueError("bpm must be 40-240 and beats_per_bar 1-12")
    frames = bar_frames(bpm, beats)
    colours = []
    for key, default in (("row_colours", ["red", "yellow", "green", "blue"]),
                         ("row_colours_b", ["orange", "pink", "cyan", "purple"])):
        row = [protocol.COLOURS.index(c) for c in cfg.get(key, default)]
        if len(row) != 4:
            raise ValueError(f"{key} needs 4 entries")
        colours += row
    loops, warnings = {}, []
    for entry in cfg.get("loop", []):
        try:
            pad, bars = entry["pad"], entry["bars"]
            if not 0 <= pad < protocol.LOOPS or pad in loops or bars < 1:
                raise ValueError("bad or repeated pad, or bars < 1")
            audio = read_wav(folder / entry["file"])
            want = bars * frames
            if abs(len(audio) - want) > RATE // 100:
                warnings.append(f"{entry['file']}: {len(audio) / RATE:.2f} s, expected {want / RATE:.2f} s")
            loops[pad] = Loop(fit(audio, want), float(entry.get("gain", 1.0)))
        except (KeyError, TypeError, ValueError, OSError, EOFError, wave.Error) as e:
            warnings.append(f"{entry.get('file', '?')}: {e}")
    return LoopSet(bpm, beats, frames, colours, bool(cfg.get("one_per_row", False)), loops, warnings)
