"""Messages between the Pi and the pad over one custom BLE service (see README.md)."""
from typing import NamedTuple

SERVICE_UUID = "7a0c0001-5b1e-4c7a-9d0e-6c6f6f706572"
EVENTS_UUID = "7a0c0002-5b1e-4c7a-9d0e-6c6f6f706572"  # pad -> Pi, notify, 3 bytes
STATE_UUID = "7a0c0003-5b1e-4c7a-9d0e-6c6f6f706572"   # Pi -> pad, write, 17 bytes

VERSION = 1
PADS = 16             # on the hardware; the state message shows one bank of them
BANKS = 2
LOOPS = PADS * BANKS  # loop 16 is pad 0 of the second bank

EMPTY, OFF, QUEUED_ON, PLAYING, QUEUED_OFF = range(5)

# Index into the pad sketch's palette. Append only; at most 16 entries.
COLOURS = ["none", "red", "yellow", "green", "blue", "purple", "cyan", "orange", "pink", "white"]

PRESS, BUTTON, KNOB = 1, 2, 3
PAD_BANK_BUTTON = 1
STOP_BUTTON = 6
SHIFT_BUTTON = 8
ROW_KNOBS = (1, 3, 5, 7)  # knobs 2, 4, 6, 8: volume of rows bottom to top, in the bank shown
                          # (with SHIFT held: their reverb sends)
MASTER_KNOB = 6           # knob 7


class Event(NamedTuple):
    type: int
    index: int
    value: int  # velocity, button down (1) or up (0), or signed knob steps


def encode_state(beat, pads):
    """pads: 16 (colour index, state) pairs, pad 0 = bottom left."""
    if len(pads) != PADS:
        raise ValueError("need 16 pads")
    return bytes([VERSION << 4 | (beat & 0x0F)] + [(c & 0x0F) << 3 | (s & 0x07) for c, s in pads])


def decode_state(data):
    if len(data) != PADS + 1 or data[0] >> 4 != VERSION:
        raise ValueError("not a state message")
    return data[0] & 0x0F, [(b >> 3 & 0x0F, b & 0x07) for b in data[1:]]


def decode_event(data):
    """None for anything that is not a well formed event."""
    if len(data) != 3:
        return None
    kind, index, value = data
    limit = {PRESS: PADS, BUTTON: 10, KNOB: 8}.get(kind)
    if limit is None or index >= limit:
        return None
    if kind == KNOB and value > 127:
        value -= 256
    return Event(kind, index, value)
