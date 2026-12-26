#!/bin/sh
# Tests update.sh on a throwaway Debian with systemd (needs Docker, not a Pi):  system/test_update.sh
set -eu
cd "$(dirname "$0")/.."
docker build -q -t jambox-test - >/dev/null <<'D'
FROM debian:trixie
RUN apt-get update && apt-get install -y systemd git sudo python3 python3-numpy python3-pyaudio \
    python3-bleak alsa-utils ffmpeg bluez rfkill avahi-daemon curl
CMD ["/sbin/init"]
D
box=$(docker run -d --privileged -v "$PWD:/src:ro" jambox-test)
trap 'docker rm -f $box >/dev/null' EXIT
sleep 3
docker exec -i "$box" bash -s <<'T'
set -eu
trap 'echo "FAILED at line $LINENO"' ERR
say() { echo "--- $*"; }
git config --global user.name t; git config --global user.email t@example.invalid
git config --global init.defaultBranch main

say "a copy of the working tree plays GitHub"
mkdir /hub && cd /src && tar -cf - --exclude=.git --exclude=.venv --exclude=demo-set --exclude='*.wav' . | tar -xf - -C /hub
cd /hub && git init -q && git add -A && git commit -qm one

say "the old layout, with takes and a certificate"
useradd --system jambox; useradd --system -G audio looper
old=/opt/looper-test
mkdir -p $old/certs /srv/jambox /opt/jambox-updater /etc/letsencrypt
cp /src/looper/*.py $old/ && cp -r /src/looper/web $old/
python3 $old/make_set.py $old/demo-set >/dev/null
echo take > $old/demo-set/take-abc123.wav
echo '# mine' >> $old/demo-set/set.toml
echo key > $old/certs/server.key; chmod 640 $old/certs/server.key
echo example.invalid > $old/certs/name
chown -R looper:looper $old/demo-set; chgrp -R looper $old/certs; chmod 750 $old/certs
(umask 077; printf 'NAME=x\nTOKEN=y\nDEST="/opt/looper-test/certs"\n' > /etc/letsencrypt/duckdns.env)
for u in looper-test jamrec jambox-updater; do
  printf '[Service]\nExecStart=/bin/sleep inf\n[Install]\nWantedBy=multi-user.target\n' > /etc/systemd/system/$u.service
done
systemctl daemon-reload; systemctl enable -q --now looper-test jamrec jambox-updater
sum=$(cd $old/demo-set && sha256sum * | sha256sum)

say "moving to the new one"
git clone -q /hub /opt/jambox
up=/opt/jambox/update.sh
$up
data=/var/lib/jambox
[ "$(cd $data/set && sha256sum * | sha256sum)" = "$sum" ]
[ "$(cd $old/demo-set && sha256sum * | sha256sum)" = "$sum" ]
[ "$(stat -c %U:%a $data/certs/server.key)" = jambox:640 ]
grep -qx "DEST=\"$data/certs\"" /etc/letsencrypt/duckdns.env
grep -qx TOKEN=y /etc/letsencrypt/duckdns.env
[ "$(stat -c %a /etc/letsencrypt/duckdns.env)" = 600 ]
for u in looper-test jamrec jambox-updater; do ! systemctl is-active -q $u || false; [ ! -e /etc/systemd/system/$u.service ]; done
[ ! -e /srv/jambox ]
systemctl is-enabled -q jambox-recorder jambox-looper

say "a new take survives an update"
runuser -u jambox -- sh -c "echo new > $data/set/take-new123.wav"
cd /hub && echo '# two' >> README.md && git commit -qam two
$up | grep -q "Running .* two"
[ -e $data/set/take-new123.wav ] && [ -e $data/set/take-abc123.wav ]

say "a broken version is reported, and the printed command goes back"
cd /hub && echo 'raise SystemExit("broken")' > looper/looper.py && git commit -qam three
sed -i 's/--retry 30/--retry 5/' /hub/update.sh && git commit -qam four
if $up > /tmp/out; then echo "should have failed"; false; fi
grep -q broken /tmp/out
$(sed -n 's/^To go back: sudo //p' /tmp/out) | grep -q "Running .* two"

say "unsaved grabs stop an update"
systemctl stop jambox-recorder
mkdir -p /tmp/fake/api && echo '{"snapshots": [{"id": "a"}]}' > /tmp/fake/api/status
python3 -m http.server -d /tmp/fake 80 >/dev/null 2>&1 & sleep 1
if $up > /tmp/out; then echo "should have failed"; false; fi
grep -q "would lose them" /tmp/out
kill %1

say "a first install makes a starter set"
systemctl stop jambox-looper; rm -rf $data
$up HEAD
[ -e $data/set/set.toml ]
echo PASSED
T
