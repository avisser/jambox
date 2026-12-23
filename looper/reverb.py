"""A stereo convolution reverb, numpy only. No I/O.

The impulse response is made up here (decaying noise, highs dying first) and applied
by FFT in partitions of PART frames. Output comes PART frames after its input, which
serves as the reverb's pre-delay, so render() can be any length.
"""
from functools import lru_cache

import numpy as np

from loopset import RATE

PART = 1024                # also the pre-delay: 21 ms. 512 costs a Pi 3 over twice as much
SECONDS = 1.8              # length of the tail
# (from Hz, to Hz, seconds to fall 60 dB). Nothing below 200 Hz, so drums stay tight.
BANDS = ((200, 800, 2.0), (800, 4000, 1.7), (4000, 10000, 0.8))


def impulse_response():
    """(frames, 2) float32, each side with an energy of 1."""
    frames = int(RATE * SECONDS)
    noise = np.random.default_rng(1).standard_normal((frames, 2))
    spectrum = np.fft.rfft(noise, axis=0)
    hz = np.fft.rfftfreq(frames, 1 / RATE)
    t = np.arange(frames)[:, None] / RATE
    ir = sum(np.fft.irfft(spectrum * ((hz >= lo) & (hz < hi))[:, None], frames, axis=0) * 10 ** (-3 * t / rt60)
             for lo, hi, rt60 in BANDS)
    ir *= np.minimum(1, t / 0.005) * np.minimum(1, (SECONDS - t) / 0.1)   # no clicks at either end
    return (ir / np.sqrt((ir ** 2).sum(axis=0))).astype(np.float32)


@lru_cache(maxsize=1)
def _partitions():
    ir = impulse_response()
    count = -(-len(ir) // PART)
    ir = np.concatenate([ir, np.zeros((count * PART - len(ir), 2), dtype=np.float32)])
    return np.fft.rfft(ir.reshape(count, PART, 2), 2 * PART, axis=1).astype(np.complex64)


class Reverb:
    def __init__(self):
        self.ir = _partitions()                        # (partitions, bins, 2)
        self.history = np.zeros_like(self.ir)          # spectra of past input, newest at `newest`
        self.newest = 0
        self.input = np.zeros((2 * PART, 2), dtype=np.float32)   # last partition, then this one
        self.output = np.zeros((PART, 2), dtype=np.float32)
        self.filled = 0
        self.quiet = len(self.ir) + 1                  # silent partitions in a row

    def process(self, x):
        """The wet signal for `x`, both (frames, 2)."""
        out = np.empty_like(x)
        done = 0
        while done < len(x):
            n = min(len(x) - done, PART - self.filled)
            out[done:done + n] = self.output[self.filled:self.filled + n]
            self.input[PART + self.filled:PART + self.filled + n] = x[done:done + n]
            self.filled += n
            done += n
            if self.filled == PART:
                self._partition()
                self.filled = 0
        return out

    def _partition(self):
        self.quiet = 0 if self.input[PART:].any() else self.quiet + 1
        count = len(self.ir)
        if self.quiet > count:       # the tail is over and the history is all zeros: rest
            self.output[:] = 0
            return
        self.newest = i = (self.newest - 1) % count
        self.history[i] = np.fft.rfft(self.input, axis=0)
        self.input[:PART] = self.input[PART:]
        # A plain loop: on a Pi 3 it is faster than einsum.
        total = np.zeros_like(self.history[0])
        product = np.empty_like(total)
        for p in range(count):
            total += np.multiply(self.history[(i + p) % count], self.ir[p], out=product)
        self.output[:] = np.fft.irfft(total, axis=0)[PART:]
