# jambox

Software for a Raspberry Pi in the studio.

| Folder | What | Where |
|---|---|---|
| `recorder/` | rolling RAM-buffer recorder with a phone UI | `http://<pi>.local` |
| `looper/` | 16-pad loop player, see [its README](looper/README.md) (not yet part of releases) | `http://<pi>:8082` |
| `updater/` | chimes when there is a new release, installs it when you tap | `http://<pi>.local:8081` |

## Release

Work on `main`. When the studio should get it:

    git push origin main:release

Next time the Pi is on, it chimes and both pages show "Update available".
Nothing changes until you tap **Install**. A version that does not start is
rolled back automatically; **Go back** covers one that starts but misbehaves.

## First install

    git clone <repo-url> && cd jambox && sudo ./install.sh <repo-url>

Updates reach only what runs from the release (the recorder). Changes to
`updater/`, `system/` or apt packages need `git pull && sudo ./install.sh <repo-url>`
on the Pi. That is deliberate: a bad release cannot break the updater or gain root.

## Thumb drive

exFAT, label `JAMDRIVE`, one line in `/etc/fstab`:

    LABEL=JAMDRIVE /mnt/jam exfat nofail,noatime,x-systemd.device-timeout=3s,uid=jamrec,gid=jamrec,umask=022 0 0

## Read-only SD card (do last; not yet tried on the Pi)

Releases must survive power-off, so `/srv/jambox` needs its own ext4 partition
(label `JAMBOX`, owned by `jambox`), made while the card is being set up:

    LABEL=JAMBOX /srv/jambox ext4 noatime,nofail 0 2

Then enable the overlay with `raspi-config`, and before rebooting change
`overlayroot=tmpfs` to `overlayroot=tmpfs:recurse=0` in `/boot/firmware/cmdline.txt`.
Without `recurse=0` the overlay also covers `/srv/jambox`, and every installed
update disappears at power-off.

## Develop

    python3 -m unittest discover -s recorder && python3 -m unittest discover -s updater
    ./dev.sh
