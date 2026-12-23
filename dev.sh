#!/bin/sh
# Run recorder + updater on this Mac with a synthetic "band".
#   ./dev.sh   -> recorder http://localhost:8080 , updates http://localhost:8081
# Releases come from this repo's local `release` branch (needs at least one commit).
set -eu
cd "$(dirname "$0")"
root=$PWD
git rev-parse -q --verify release >/dev/null || { echo "make a 'release' branch first: git branch release"; exit 1; }
export JAMBOX_HOME="$root/.dev" JAMBOX_REPO="$root" JAMBOX_CHECK_SECONDS=10
export JAMREC_BUFFER_SECONDS=60 JAMREC_SAVE_DIR="$root/dev-drive" JAMREC_REQUIRE_MOUNT=0
export JAMREC_SOURCE_CMD="ffmpeg -v error -re -f lavfi -i sine=frequency=220:sample_rate=48000 -f lavfi -i sine=frequency=330:sample_rate=48000 -filter_complex [0][1]amerge,volume='0.15+0.8*abs(sin(2*PI*t/3.7))':eval=frame -ac 2 -f s16le -"
export JAMBOX_HEALTH_URL=http://127.0.0.1:8080/api/status
[ "$(uname)" = Darwin ] && export JAMBOX_CHIME_CMD=afplay
mkdir -p dev-drive
[ -e .dev/current ] || python3 updater/updater.py bootstrap

# Stand-in for systemd: keep the recorder running from `current`, restart on request.
export JAMBOX_RESTART_CMD="pkill -F $root/.dev/jamrec.pid"
( while :; do
    python3 "$root/.dev/current/recorder/jamrec.py" & echo $! > .dev/jamrec.pid
    wait $! || true
    sleep 1
  done ) &
loop=$!
python3 updater/updater.py &
up=$!
trap 'kill $loop $up 2>/dev/null; pkill -F .dev/jamrec.pid 2>/dev/null || true' EXIT
trap 'exit 0' INT TERM
wait $up
