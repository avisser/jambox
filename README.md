# jambox

The software on the Raspberry Pi in the studio. Two halves, always updated together:

| Folder | What | Where |
|---|---|---|
| `recorder/` | rolling RAM-buffer recorder with a phone UI | `http://<pi>.local` |
| `looper/` | 16-pad loop player, see [its README](looper/README.md) | `http://<pi>.local:8082` |

## Updating the Pi

The Pi runs a git clone of `main`. Push to `main`, then:

    ssh -t <pi> sudo /opt/jambox/update.sh

Or `task update` ([Task](https://taskfile.dev)), with `PI=<user>@<pi>` in an uncommitted `.env`.

That pulls, restarts both halves and checks that they answer. Nothing updates by itself.
An update stops whatever is playing and empties the recorder's memory (the last ten minutes);
it refuses to start while there are grabs on the recorder's page.

If the new version is bad, `sudo /opt/jambox/update.sh HEAD~1` steps back one commit; any
commit works. The next plain `update.sh` returns to the newest `main`.

What is running: `git -C /opt/jambox log -1`. Logs: `journalctl -u 'jambox-*'`.

Your loops, takes and certificate are in `/var/lib/jambox`, outside the clone, so an update
cannot touch them. Everything else on the Pi comes from this repo.

## First install

On the Pi. The same commands also move a Pi from the old layout (`/opt/looper-test` and the
updater on port 8081) to this one, keeping its loops, takes and certificate:

    [ -d /opt/jambox ] || sudo git clone <repo-url> /opt/jambox
    sudo /opt/jambox/update.sh

For the phone's mic, see [HTTPS](looper/README.md#record-a-sample-from-your-phone).

Thumb drive: exFAT, label `JAMDRIVE`, one line in `/etc/fstab`:

    LABEL=JAMDRIVE /mnt/jam exfat nofail,noatime,x-systemd.device-timeout=3s,uid=jambox,gid=jambox,umask=022 0 0

## Develop on a Mac

    brew install ffmpeg portaudio
    python3 -m venv .venv && .venv/bin/pip install numpy pyaudio    # both once

    ./dev.sh          # both halves from the working tree: recorder on :8080, looper on :8082
    .venv/bin/python -m unittest discover -s recorder && .venv/bin/python -m unittest discover -s looper
    system/test_update.sh      # after changing update.sh or system/ (needs Docker)
