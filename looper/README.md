# looper

16 pads in two banks, 32 loops, on an M-Vave SMC-PAD connected over Bluetooth LE. Pads start
and stop loops on the bar, PAD BANK switches bank (both keep playing) and STOP silences
everything. Knobs 2, 4, 6 and 8 set drums, bass, chords and melody (bottom row to top) in
the bank shown; knob 7 is the master. Hold SHIFT while turning a row's knob to set how much
of that row goes to the reverb (all off at start). The tail rings on after a loop stops.

Installing and updating it on the Pi is covered in the [main README](../README.md).
Not yet: tempo changes.

## The pad

It needs the [open-smc-pad](https://github.com/fedepaj/open-smc-pad) bootloader in place
of its stock firmware. That is a one-way, brick-capable step; read that project first.
Then, with its `smcpad:br25` Arduino package (release 0.1.1):

    arduino-cli compile --fqbn smcpad:br25:smcpad sketch/PadLooper
    arduino-cli upload --fqbn smcpad:br25:smcpad -p <port> sketch/PadLooper

SHIFT + PLAY at power-on returns to upload mode. The looper finds the pad by itself.

## Record a sample from your phone

Under the pads, choose 1, 2 or 4 bars, tap **Record**, then tap the pad to record onto. The
button flashes red: hold it and sing. There is no count-in. Recording starts at once, wherever
the loop is, wraps round to the front, and stops when you let go or after one whole loop. The
looper turns its volume down 20% meanwhile; tick **click** to hear the beat too. From silence
the loop starts when you press. If it sounds late or early, **earlier** / **later** moves it
10 ms at a time while it plays; the phone remembers the correction. **Put the old one back**
undoes the last take. Old WAVs are never deleted, and `set.toml.orig` is the set as it was.
The mic hears the room, so headphones on the looper's output give the cleanest take.

Phones only allow the mic over https. Once, make a subdomain at [duckdns.org](https://www.duckdns.org),
then on the Pi:

    sudo /opt/jambox/looper/setup_https.sh <name>    # asks for your DuckDNS token

On the phone open `https://<name>.duckdns.org:8443`. Nothing to install there. The script points
the name at the Pi's LAN address, so give the Pi a DHCP reservation on the router (or run the
script again when the address changes). certbot renews the certificate and the looper picks it up
while running; this needs the Pi to be online some time in the month before it expires. If the
name does not resolve in the studio, allow it in the router's DNS rebinding protection. On the
machine itself, `http://127.0.0.1:8082` records without any of this.

## Run it on a Mac

`../dev.sh` runs it next to the recorder, with a starter set in `demo-set/` (setup and tests
are in the main README).

On the page, click the pads or use `zxcv` / `asdf` / `qwer` / `1234` (bottom row first),
Esc to stop. `../dev.sh --silent` runs without a sound card. `render.py demo-set demo.wav` writes a
scripted performance to a file.

`set.toml`, the pad messages and the behaviour are in `loopset.py`, `protocol.py` and `engine.py`;
the reverb is in `reverb.py`, recording in `takes.py` and `web/record.js`.
