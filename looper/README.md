# looper

16 pads, 16 loops, on an M-Vave SMC-PAD connected over Bluetooth LE. Pads start and stop
loops on the bar, STOP silences everything, knobs 1-4 set row volume and knob 8 the master.

Working with a placeholder set. Not yet: real loops, tempo changes, or a place in the
`jambox` releases (the Pi runs a hand-installed copy).

## The pad

It needs the [open-smc-pad](https://github.com/fedepaj/open-smc-pad) bootloader in place
of its stock firmware. That is a one-way, brick-capable step; read that project first.
Then, with its `smcpad:br25` Arduino package (release 0.1.1):

    arduino-cli compile --fqbn smcpad:br25:smcpad sketch/PadLooper
    arduino-cli upload --fqbn smcpad:br25:smcpad -p <port> sketch/PadLooper

SHIFT + PLAY at power-on returns to upload mode. On the Pi: `apt install python3-bleak
python3-pyaudio python3-numpy`, and run with `LOOPER_PAD=1` as a user in the `audio` and
`bluetooth` groups. On the headphone jack also set `LOOPER_BLOCK=1024`.

## Run it on a Mac

    python3 -m venv ../.venv && ../.venv/bin/pip install numpy pyaudio   # Mac: brew install portaudio first
    ../.venv/bin/python make_set.py demo-set
    ../.venv/bin/python looper.py                 # http://127.0.0.1:8082
    ../.venv/bin/python -m unittest test_looper

On the page, click the pads or use `zxcv` / `asdf` / `qwer` / `1234` (bottom row first),
Esc to stop. `--silent` runs without a sound card. `render.py demo-set demo.wav` writes a
scripted performance to a file.

`set.toml`, the pad messages and the behaviour are in `loopset.py`, `protocol.py` and `engine.py`.
