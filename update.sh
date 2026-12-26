#!/bin/sh
# Makes this Pi run what is on GitHub's main. Also does the first install. Safe to run again.
#   sudo /opt/jambox/update.sh             run the newest main
#   sudo /opt/jambox/update.sh <commit>    run that commit instead (HEAD~1: one step back)
set -eu
umask 022
cd "$(dirname "$0")"
[ "$(uname)" = Linux ] && [ "$(id -u)" = 0 ] && [ "$(pwd -P)" = /opt/jambox ] ||
  { echo "run on the Pi, as root, from a clone in /opt/jambox (see README.md)"; exit 1; }
data=/var/lib/jambox   # the loop set, the takes and the certificate: never part of the code

if [ "${1:-}" != --apply ]; then
  if curl -fs -m 3 http://127.0.0.1/api/status 2>/dev/null | grep -q '"snapshots": \[{'; then
    echo "The recorder holds grabs in memory, and an update would lose them."
    echo "Save what you want on its page, delete the grabs there, then run this again."
    exit 1
  fi
  was=$(git rev-parse HEAD)
  [ $# -gt 0 ] || git fetch -q origin main
  # Older commits have no update.sh: going there would leave the Pi unable to update.
  git cat-file -e "${1:-origin/main}:update.sh" 2>/dev/null ||
    { echo "cannot go to ${1:-origin/main}: it has no update.sh"; exit 1; }
  git checkout -q -B main "${1:-origin/main}"
  exec ./update.sh --apply "$was"   # carry on with the new version of this script
fi
was=$2

pkgs="python3 python3-numpy python3-pyaudio python3-bleak alsa-utils ffmpeg bluez rfkill avahi-daemon curl"
dpkg -s $pkgs >/dev/null 2>&1 || { apt-get update; apt-get install -y $pkgs; }
id jambox >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin jambox
install -d /mnt/jam
install -d -o jambox -g jambox $data

# --- Move from the layout before 2026-12-26 (a release updater, and the looper in
# --- /opt/looper-test). Delete this block once the Pi has been through it.
old=/opt/looper-test
units=/etc/systemd/system
if [ -e $units/looper-test.service ] || [ -e $units/jambox-updater.service ] || [ -e $units/jamrec.service ]; then
  for u in looper-test jambox-updater jamrec; do
    [ ! -e $units/$u.service ] || systemctl disable --now $u.service
  done
  adopt() {   # copy, then rename, so a power cut cannot leave half a copy in place
    [ -e "$1" ] && [ ! -e "$2" ] || return 0
    rm -rf "$2.new"
    cp -a "$1" "$2.new"
    chown -R jambox:jambox "$2.new"
    sync
    mv "$2.new" "$2"
  }
  adopt $old/demo-set $data/set
  adopt $old/certs $data/certs
  # Where certbot's hook puts renewed certificates.
  [ ! -e /etc/letsencrypt/duckdns.env ] ||
    sed -i "s|^DEST=.*|DEST=\"$data/certs\"|" /etc/letsencrypt/duckdns.env
  rm -rf /opt/jambox-updater /srv/jambox /etc/jambox.env /etc/sudoers.d/jambox
  rm -f $units/looper-test.service $units/jambox-updater.service $units/jamrec.service
fi
[ ! -e $old ] || echo "The old looper is still in $old. Once your takes play: sudo rm -rf $old $old.bak-*"
# --- End of the move.

# A set to start with, only when there is none.
[ -e $data/set/set.toml ] || runuser -u jambox -- python3 looper/make_set.py $data/set

rfkill unblock bluetooth 2>/dev/null || true
timeout 10 bluetoothctl power on >/dev/null 2>&1 || true
# Don't let the journal write to the SD card.
install -d /etc/systemd/journald.conf.d
printf '[Journal]\nStorage=volatile\n' > /etc/systemd/journald.conf.d/volatile.conf

install -m 644 system/*.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable -q jambox-recorder jambox-looper
systemctl restart jambox-recorder jambox-looper

check() {
  curl -fs -o /dev/null --retry 30 --retry-delay 1 --retry-connrefused "$2" && return
  journalctl -u "$1" -n 20 --no-pager
  echo "$1 did not start (log above)."
  [ "$was" = "$(git rev-parse HEAD)" ] || echo "To go back: sudo /opt/jambox/update.sh $was"
  exit 1
}
check jambox-recorder http://127.0.0.1/api/status
check jambox-looper http://127.0.0.1:8082/api/state

echo "Running $(git log -1 --format='%h %s')"
echo "Recorder: http://$(hostname).local    Looper: http://$(hostname).local:8082"
