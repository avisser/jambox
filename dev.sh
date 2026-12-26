#!/bin/sh
# Run jambox on this Mac, straight from the working tree. Edit, Ctrl-C, run again.
#   recorder http://localhost:8080 (hears a synthetic "band")
#   looper   http://localhost:8082 (plays on this Mac; ./dev.sh --silent for no sound)
set -eu
cd "$(dirname "$0")"
py=.venv/bin/python
[ -x $py ] || {
  echo "Once: brew install ffmpeg portaudio && python3 -m venv .venv && .venv/bin/pip install numpy pyaudio"
  exit 1
}
[ -e looper/demo-set/set.toml ] || $py looper/make_set.py looper/demo-set
mkdir -p dev-drive
export JAMREC_BUFFER_SECONDS=60 JAMREC_SAVE_DIR="$PWD/dev-drive" JAMREC_REQUIRE_MOUNT=0
export JAMREC_SOURCE_CMD="ffmpeg -v error -re -f lavfi -i sine=frequency=220:sample_rate=48000 -f lavfi -i sine=frequency=330:sample_rate=48000 -filter_complex [0][1]amerge,volume='0.15+0.8*abs(sin(2*PI*t/3.7))':eval=frame -ac 2 -f s16le -"

$py recorder/jamrec.py & recorder=$!
$py looper/looper.py "$@" & looper=$!
trap 'kill $recorder $looper 2>/dev/null || true' EXIT
trap 'exit 0' INT TERM
wait
