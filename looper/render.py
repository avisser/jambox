#!/usr/bin/env python3
"""Play a scripted performance through the engine into a WAV, to hear it without hardware.

    python3 render.py <set folder> <out.wav>
"""
import sys
import wave

from engine import Engine
from loopset import RATE, load

# (bar, pads to press partway through that bar)
SCRIPT = [(0, [0]), (1, [1]), (2, [4]), (4, [8]), (8, [12]), (12, [3, 0, 5, 4]), (16, [9, 8, 13, 12]),
          (20, [2])]
BARS = 24


def main(folder, out):
    loops = load(folder)
    engine = Engine(loops)
    script = [(bar * loops.bar_frames + (loops.bar_frames // 2 if bar else 0), pads) for bar, pads in SCRIPT]
    with wave.open(out, "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(RATE)
        done = 0
        while done < BARS * loops.bar_frames:
            while script and done >= script[0][0]:
                for pad in script.pop(0)[1]:
                    engine.press(pad)
            w.writeframes(engine.render(512).tobytes())
            done += 512
        engine.stop()
        w.writeframes(engine.render(512).tobytes())
    print(f"wrote {done / RATE:.0f} s to {out}")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    main(*sys.argv[1:])
