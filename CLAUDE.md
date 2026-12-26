# jambox

This repo is **public**. Keep addresses, host names, logins, key paths and Bluetooth
addresses out of committed files.

## The looper on the Pi

A release does **not** update it. `git push origin main:release` covers only what
runs from the release (see README.md). The looper is a hand-installed test copy.

Facts as of 2026-12-23, from the session that installed it. Check before relying on them.

### What is there

- Raspberry Pi 3B, reached over SSH.
- Code in `/opt/looper-test`: a flat copy of `looper/*.py`, `web/` and `setup_https.sh`. Not a git checkout.
- `looper-test.service` (`/etc/systemd/system/`): enabled, `Restart=always`, user `looper`
  in groups `audio` and `bluetooth`, runs `/usr/bin/python3 -u /opt/looper-test/looper.py`.
- Environment: `LOOPER_HOST=0.0.0.0`, `LOOPER_DEVICE=headphones`, `LOOPER_BLOCK=1024`, `LOOPER_PAD=1`.
  Ports and `LOOPER_CERTS` are the code defaults.
- apt: `python3-bleak`, `python3-pyaudio`, `python3-numpy`, `openssl`.
- HTTPS: `setup_https.sh` was run on 2026-12-26. certbot's timer renews the certificate and
  its deploy hook fills `certs/`; the looper reloads it without a restart.
- Bluetooth: `rfkill unblock bluetooth`, `bluetoothctl power on`. The pad needs no pairing.

### Do not overwrite or delete

- `/opt/looper-test/demo-set/` (owned by `looper`): the set in use. Phone takes
  (`take-*.wav`), `set.toml` and `set.toml.orig` are written here. Do not copy a local
  `demo-set` over it or run `make_set.py` on it.

### Updating

Copy the code only, then restart. This stops whatever is playing. Then check `underruns`
and `render load` at the bottom of the web page.

    cd looper && COPYFILE_DISABLE=1 tar --no-xattrs -cf - *.py web setup_https.sh \
      | ssh <pi> 'tar -C /opt/looper-test --no-same-owner -xf - && systemctl restart looper-test'

The reverb was installed this way on 2026-12-23.

### Pad sketch

Only needed when `looper/sketch/` changes. On the Mac, with the pad on USB and
`arduino-cli` package `smcpad:br25` 0.1.1:

    arduino-cli compile --fqbn smcpad:br25:smcpad looper/sketch/PadLooper
    arduino-cli upload --fqbn smcpad:br25:smcpad -p <port> looper/sketch/PadLooper

SHIFT + PLAY at power-on is upload mode. The bootloader is already installed: never
rerun `install_from_stock.py`.

### Gotchas

- 512-frame blocks underrun on the headphone jack, hence 1024.
- The Pi 3 is slow at numpy: time audio changes there, not only on the Mac.
- ALSA and JACK noise in the journal is harmless.
- The pad's Bluetooth address changes if the sketch's service list changes, so `link.py`
  finds it by service UUID.
- Wi-Fi and Bluetooth share one radio on the Pi.
