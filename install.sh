#!/bin/sh
# Run ON THE PI, from a clone of this repo:  sudo ./install.sh <repo-url>
# Safe to run again. Does NOT make the SD card read-only (see README.md).
set -eu
[ "$(id -u)" = 0 ] || { echo "run with sudo"; exit 1; }
[ $# -ge 1 ] || { echo "usage: sudo ./install.sh <repo-url-or-path> [branch]"; exit 1; }
repo=$1
branch=${2:-release}
cd "$(dirname "$0")"

apt-get update
apt-get install -y python3 git alsa-utils ffmpeg avahi-daemon sudo

for u in jamrec jambox; do
  id $u >/dev/null 2>&1 || useradd --system --no-create-home --groups audio --shell /usr/sbin/nologin $u
done
install -d /opt/jambox-updater /mnt/jam
install -d -o jambox -g jambox -m 755 /srv/jambox
install -m 644 updater/updater.py updater/index.html /opt/jambox-updater/
install -m 644 system/jamrec.service system/jambox-updater.service /etc/systemd/system/
install -m 440 system/sudoers /etc/sudoers.d/jambox
visudo -cf /etc/sudoers.d/jambox
printf 'JAMBOX_HOME=/srv/jambox\nJAMBOX_REPO=%s\nJAMBOX_BRANCH=%s\n' "$repo" "$branch" > /etc/jambox.env

# First copy of the code, fetched the same way updates will be.
if [ ! -e /srv/jambox/current ]; then
  runuser -u jambox -- env JAMBOX_HOME=/srv/jambox JAMBOX_REPO="$repo" JAMBOX_BRANCH="$branch" \
    python3 /opt/jambox-updater/updater.py bootstrap
fi

# Don't let the journal write to the SD card.
install -d /etc/systemd/journald.conf.d
printf '[Journal]\nStorage=volatile\n' > /etc/systemd/journald.conf.d/volatile.conf

systemctl daemon-reload
systemctl enable jamrec.service jambox-updater.service
systemctl restart jamrec.service jambox-updater.service

echo "Recorder: http://$(hostname).local    Updates: http://$(hostname).local:8081"
