#!/usr/bin/env python3
"""Write a placeholder loop set: 16 synthesised loops that all fit together.

    python3 make_set.py <folder>

Rows, bottom up: drums, bass, chords, melody. Everything follows Am F C G, one bar each.
"""
import sys
import wave
from pathlib import Path

import numpy as np

from loopset import RATE, bar_frames

BPM, BEATS = 105, 4
BAR = bar_frames(BPM, BEATS)
STEP = BAR / 16  # a sixteenth note, in frames
CHORDS = [(57, 60, 64), (53, 57, 60), (48, 52, 55), (55, 59, 62)]  # MIDI notes


def hz(note):
    return 440 * 2 ** ((note - 69) / 12)


def t(seconds):
    return np.arange(int(RATE * seconds)) / RATE


def kick():
    x = t(0.25)
    return np.sin(2 * np.pi * (50 * x + 90 * (1 - np.exp(-x * 30)) / 30)) * np.exp(-x * 14)


def noise(seconds, decay, bright, seed):
    n = np.random.default_rng(seed).uniform(-1, 1, int(RATE * seconds))
    if bright:
        n = np.diff(n, prepend=0)
    return n * np.exp(-t(seconds) * decay)


def tone(note, seconds, harmonics=(1.0,), decay=0.0):
    x = t(seconds)
    y = sum(a * np.sin(2 * np.pi * hz(note) * (i + 1) * x) for i, a in enumerate(harmonics))
    edge = np.minimum(1, np.minimum(x / 0.008, (seconds - x) / 0.03))  # no clicks
    return y / sum(harmonics) * edge * np.exp(-x * decay)


def place(bars, hits):
    """hits: (step, sound, level). Tails wrap round, so the loop has no seam."""
    out = np.zeros(bars * BAR)
    for step, sound, level in hits:
        start = round(step * STEP)
        np.add.at(out, (np.arange(len(sound)) + start) % len(out), sound * level)
    return out


def drums():
    k, sn, hh, clap = kick(), noise(0.18, 22, False, 1), noise(0.05, 90, True, 2), noise(0.12, 30, True, 3)
    yield 1, place(1, [(s, k, .9) for s in (0, 8, 10)] + [(s, sn, .5) for s in (4, 12)])
    yield 1, place(1, [(s, hh, .35) for s in range(0, 16, 2)])
    yield 1, place(1, [(s, clap, .5) for s in (4, 12, 15)])
    yield 1, place(1, [(s, k, .8) for s in (0, 4, 8, 12)])


def bass():
    patterns = [[(0, 6), (8, 6)], [(s, 2) for s in range(0, 16, 2)], [(0, 3), (3, 3), (6, 4), (12, 3)],
                [(2, 2), (6, 2), (10, 2), (14, 2)]]
    for pattern in patterns:
        yield 4, place(4, [(bar * 16 + s, tone(c[0] - 24, n * STEP / RATE, (1, .5, .25)), .7)
                           for bar, c in enumerate(CHORDS) for s, n in pattern])


def chords():
    styles = [[(0, 16)], [(0, 3), (6, 3), (10, 3)], [(2, 2), (6, 2), (10, 2), (14, 2)], [(0, 8), (8, 8)]]
    for style in styles:
        yield 4, place(4, [(bar * 16 + s, tone(note, n * STEP / RATE, (1, .3, .15), decay=1.0), .22)
                           for bar, c in enumerate(CHORDS) for s, n in style for note in c])


def melody():
    shapes = [[(0, 2), (4, 1), (8, 0), (12, 1)], [(s, s // 2 % 3) for s in range(0, 16, 2)],
              [(0, 0), (3, 1), (6, 2), (8, 2), (11, 1)], [(2, 2), (10, 0)]]
    for i, shape in enumerate(shapes):
        octave = 24 if i == 3 else 12
        yield 4, place(4, [(bar * 16 + s, tone(c[d] + octave, 0.35, (1, .2), decay=7), .4)
                           for bar, c in enumerate(CHORDS) for s, d in shape])


def write_set(folder):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    lines = [f"bpm = {BPM}", f"beats_per_bar = {BEATS}",
             'row_colours = ["red", "yellow", "green", "blue"]   # bottom row first', "one_per_row = false"]
    pad = 0
    for name, row in (("drums", drums), ("bass", bass), ("chords", chords), ("melody", melody)):
        for i, (bars, audio) in enumerate(row()):
            file = f"{name}-{i + 1}.wav"
            with wave.open(str(folder / file), "wb") as w:
                w.setnchannels(1)
                w.setsampwidth(2)
                w.setframerate(RATE)
                w.writeframes((np.clip(audio, -1, 1) * 32000).astype("<i2").tobytes())
            lines += ["", "[[loop]]", f"pad = {pad}", f'file = "{file}"', f"bars = {bars}", "gain = 0.6"]
            pad += 1
    (folder / "set.toml").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    write_set(sys.argv[1])
    print("wrote 16 loops to", sys.argv[1])
