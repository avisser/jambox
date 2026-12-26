"""The looper: which loops play, when they change, and the mixed audio. No I/O.

Time is counted in rendered frames. Changes asked for by a press happen on the next
bar line. Not thread safe: call everything from one thread (the audio callback
drains a queue of presses, then renders).
"""
from typing import NamedTuple

import numpy as np

import protocol
from loopset import RATE
from reverb import Reverb

GRACE = RATE * 80 // 1000      # a press this soon after a bar line counts as on it
FADE_IN = RATE // 1000         # 1 ms, so a downbeat keeps its attack
FADE_OUT = RATE * 4 // 1000
MASTER = 0.7                   # headroom before the limiter
KNEE = 0.8
DUCK = 0.8                     # the master, while a take is being recorded
CLICK = RATE * 30 // 1000
CLICK_LEVEL = 9000


class Take(NamedTuple):
    """A recording the phone is making: the engine only keeps the time and clicks."""
    id: str
    start: int   # clock frames
    end: int     # one loop later: the take ends here even if nobody says stop
    click: bool  # click on the beats while it records
    fresh: bool  # it started from silence, on a new bar 0


def _click(beat):
    x = np.arange(CLICK, dtype=np.float32) / RATE
    tone = np.sin(2 * np.pi * (1760 if beat == 0 else 1175) * x) * np.exp(-x * 150) * CLICK_LEVEL
    return tone[:, None]


class Voice:
    """One sounding copy of a loop, including one that is fading out."""

    def __init__(self, pad, loop, position):
        self.pad = pad
        self.loop = loop
        self.position = position % len(loop.audio)
        self.level = 0.0
        self.target = 1.0

    def read(self, n):
        audio = self.loop.audio
        out = np.empty((n, 2), dtype=np.float32)
        done = 0
        while done < n:
            take = min(n - done, len(audio) - self.position)
            out[done:done + take] = audio[self.position:self.position + take]
            self.position = (self.position + take) % len(audio)
            done += take
        return out

    def envelope(self, n):
        """Per-frame fade level for the next n frames, or a plain number."""
        if self.level == self.target:
            return self.level
        step = 1 / FADE_IN if self.target > self.level else -1 / FADE_OUT
        lo, hi = sorted((self.level, self.target))
        ramp = np.clip(self.level + step * np.arange(1, n + 1, dtype=np.float32), lo, hi)
        self.level = float(ramp[-1])
        return ramp[:, None]


class Engine:
    def __init__(self, loopset):
        self.set = loopset
        self.clock = 0          # frames since bar 0
        self.on = set()         # pads playing now
        self.pending = set()    # pads that flip at the next bar line
        self.voices = []
        self.bank = 0           # which 16 the pad and page show; both banks keep playing
        self.row_volume = [1.0] * (4 * protocol.BANKS)
        self.row_send = [0.0] * (4 * protocol.BANKS)   # how much of each row goes to the reverb
        self.master = 1.0
        self.shift = False      # SHIFT held on the pad: row knobs set the send
        self.reverb = Reverb()
        self._next_set = None
        self.take = None
        self.epoch = 0          # goes up whenever the clock jumps
        self._gains = self._row_gains()
        self._sends = self._send_gains()
        self._wet_gain = self.master

    # ---- what the player does ----
    def tap(self, index):
        """A press on the hardware, which only knows its own 16 pads."""
        self.press(self.bank * protocol.PADS + index)

    def next_bank(self):
        self.bank = (self.bank + 1) % protocol.BANKS

    def press(self, pad):
        if pad not in self.set.loops:
            return
        if pad in self.pending:                  # second press: never mind
            self.pending.discard(pad)
            if self.set.one_per_row and pad not in self.on:
                self.pending -= self._row_mates(pad) & self.on
            return
        if not self.on and not self.pending:     # silence: start now, on a fresh bar 0
            self._jump(0)
        turning_on = pad not in self.on
        flips = {pad}
        if turning_on and self.set.one_per_row:
            mates = self._row_mates(pad)
            self.pending -= mates - self.on      # drop other queued starts
            flips |= mates & self.on
        if self.clock % self.set.bar_frames < GRACE:
            for p in flips:
                self._flip(p)
        else:
            self.pending |= flips

    def stop(self):
        self.pending.clear()
        for pad in list(self.on):
            self._flip(pad)

    def set_shift(self, held):
        self.shift = held

    def turn(self, knob, steps, send=None):
        """Row volumes, or with `send` their reverb sends (of the bank shown), and the
        master, all 0..1. `send` defaults to whether SHIFT is held. See protocol."""
        def moved(v):
            return min(1.0, max(0.0, v + steps * 0.05))

        if knob in protocol.ROW_KNOBS:
            row = self.bank * 4 + protocol.ROW_KNOBS.index(knob)
            values = self.row_send if (self.shift if send is None else send) else self.row_volume
            values[row] = moved(values[row])
        elif knob == protocol.MASTER_KNOB:
            self.master = moved(self.master)

    def arm(self, take_id, pad, bars, click=False):
        """Start a take meant for `pad` right now, wherever the loop is. It may run
        for up to `bars` bars, wrapping round to the front of the loop."""
        fresh = not self.on and not self.pending
        if fresh:
            self._jump(0)
        else:
            self.pending.discard(pad)
            if pad in self.on:                   # don't record over the old sound
                self._flip(pad)
        end = self.clock + bars * self.set.bar_frames
        self.take = Take(take_id, self.clock, end, click, fresh)

    def cancel_take(self):
        self.take = None

    def replace(self, pad, loop):
        """New audio for one pad (None empties it). A playing pad changes at once."""
        loops = {p: l for p, l in self.set.loops.items() if p != pad}
        if loop:
            loops[pad] = loop
        self.set = self.set._replace(loops=loops)
        for v in self.voices:
            if v.pad == pad:
                v.target = 0.0
        if not loop:
            self.on.discard(pad)
            self.pending.discard(pad)
        elif pad in self.on:
            self.voices.append(Voice(pad, loop, self.clock))

    def change_set(self, loopset):
        """Swap in new audio (another tempo, say) on the next bar line."""
        if not self.on and not self.pending:
            self._apply_set(loopset)
        else:
            self._next_set = loopset

    # ---- what the pad shows ----
    def beat(self):
        bar = self.set.bar_frames
        return (self.clock % bar) * self.set.beats_per_bar // bar

    def state(self, pad):
        if pad not in self.set.loops:
            return protocol.EMPTY
        if pad in self.on:
            return protocol.QUEUED_OFF if pad in self.pending else protocol.PLAYING
        return protocol.QUEUED_ON if pad in self.pending else protocol.OFF

    def snapshot(self):
        first = self.bank * protocol.PADS
        return protocol.encode_state(self.beat(), [
            (self.set.row_colours[p // 4] if p in self.set.loops else 0, self.state(p))
            for p in range(first, first + protocol.PADS)])

    # ---- audio ----
    def render(self, frames):
        """The next `frames` of audio as int16 (frames, 2)."""
        mix = np.zeros((frames, 2), dtype=np.float32)
        send = np.zeros((frames, 2), dtype=np.float32)
        done = 0
        while done < frames:
            bar = self.set.bar_frames
            to_line = bar - self.clock % bar
            if self.take and self.clock >= self.take.end:
                self.take = None
            n = min(frames - done, to_line)
            self._mix(mix[done:done + n], send[done:done + n])
            self._metronome(mix[done:done + n])
            self.clock += n
            done += n
            if n == to_line:
                self._bar_line()
        # The master comes after the reverb, so it turns the tail down too.
        level = self._level()
        mix += self.reverb.process(send) * self._ramp(self._wet_gain, level, frames)
        self._wet_gain = level
        mix *= MASTER / 32768
        over = np.abs(mix) > KNEE                # soft limit instead of clipping
        if over.any():
            x = mix[over]
            mix[over] = np.sign(x) * (KNEE + (1 - KNEE) * np.tanh((np.abs(x) - KNEE) / (1 - KNEE)))
        return (mix * 32767).astype(np.int16)

    # ---- internals ----
    def _row_mates(self, pad):
        return {p for p in self.set.loops if p // 4 == pad // 4 and p != pad}

    def _jump(self, clock):
        self.clock = clock
        self.epoch += 1
        self.take = None         # it was timed against the old clock

    def _level(self):
        """The master as heard: turned down while a take records."""
        return self.master * (DUCK if self.take else 1.0)

    def _metronome(self, out):
        take = self.take
        if not take or not take.click:
            return
        bar, beats = self.set.bar_frames, self.set.beats_per_bar
        first = take.start // bar * bar
        for k in range((take.end - first) * beats // bar + 1):
            when = first + k * bar // beats
            if not take.start <= when < take.end:
                continue
            at = when - self.clock                  # relative to this chunk
            lo, hi = max(at, 0), min(at + CLICK, len(out))
            if lo < hi:
                out[lo:hi] += _click(k % beats)[lo - at:hi - at] * self._level()

    def _row_gains(self):
        return [v * self._level() for v in self.row_volume]

    def _send_gains(self):
        return [v * s for v, s in zip(self.row_volume, self.row_send)]

    def _ramp(self, old, new, n):
        """Spreads a knob change across the block so it doesn't click."""
        return new if old == new else np.linspace(old, new, n, dtype=np.float32)[:, None]

    def _mix(self, out, send):
        n = len(out)
        gains, sends = self._row_gains(), self._send_gains()
        for v in self.voices:
            row = v.pad // 4
            audio = v.read(n) * v.envelope(n) * v.loop.gain
            out += audio * self._ramp(self._gains[row], gains[row], n)
            if self._sends[row] or sends[row]:
                send += audio * self._ramp(self._sends[row], sends[row], n)
        self._gains, self._sends = gains, sends
        self.voices = [v for v in self.voices if v.level > 0 or v.target > 0]

    def _flip(self, pad):
        if pad in self.on:
            self.on.discard(pad)
            for v in self.voices:
                if v.pad == pad:
                    v.target = 0.0
        else:
            self.on.add(pad)
            self.voices.append(Voice(pad, self.set.loops[pad], self.clock))

    def _bar_line(self):
        if self._next_set:
            self._apply_set(self._next_set)
        for pad in list(self.pending):
            self._flip(pad)
        self.pending.clear()

    def _apply_set(self, new):
        bars = self.clock // self.set.bar_frames     # keep our place, counted in bars
        self.set, self._next_set = new, None
        self._jump(bars * new.bar_frames)
        for v in self.voices:
            v.target = 0.0
        self.on &= set(new.loops)
        self.pending &= set(new.loops)
        self.voices += [Voice(p, new.loops[p], self.clock) for p in sorted(self.on)]
