# jambox

This repo is **public**. Keep addresses, host names, logins, key paths and Bluetooth
addresses out of committed files.

## How code reaches the Pi

One way only: push to `main`, then `sudo /opt/jambox/update.sh` on the Pi (see README.md).
There is no release branch. Never copy files to the Pi, and run the update only when the
user asks: it stops the music and empties the recorder's memory.

On the Pi (Raspberry Pi 3B, Debian 13):

- `/opt/jambox`: root-owned clone of `main`. Code only; the services cannot write to it.
- `/var/lib/jambox`: the user's data, owned by `jambox`. `set/` holds the loops, phone takes
  (`take-*.wav`), `set.toml` and `set.toml.orig`; `certs/` holds the certificate. Never
  overwrite it, and never run `make_set.py` on `set/`.
- `jambox-recorder.service` and `jambox-looper.service`, user `jambox`, from `system/`.
  Settings are the `Environment=` lines there. apt packages are listed in `update.sh`.
- HTTPS: `looper/setup_https.sh` was run once. certbot's timer renews the certificate and its
  deploy hook fills `certs/`; the looper reloads it without a restart.

`update.sh` has a marked one-time block that moves the Pi from the layout before 2026-12-26.
Delete it, and its part of `system/test_update.sh`, once `/opt/looper-test` is gone from the Pi.

## Pad sketch

Not covered by an update. Only needed when `looper/sketch/` changes; see looper/README.md.
The bootloader is already installed: never rerun `install_from_stock.py`.

## Gotchas

- 512-frame blocks underrun on the headphone jack, hence 1024. After an audio change, check
  `underruns` and `render load` at the bottom of the looper's page.
- The Pi 3 is slow at numpy: time audio changes there, not only on the Mac.
- ALSA and JACK noise in the journal is harmless.
- The pad's Bluetooth address changes if the sketch's service list changes, so `link.py`
  finds it by service UUID.
- Wi-Fi and Bluetooth share one radio on the Pi.
