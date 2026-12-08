#!/bin/bash
# Audiobook worker for a Mac (MacBook Pro M1 Max).
# Installs whatever is missing (ffmpeg via Homebrew, a private Python venv with mutagen), fetches the current
# worker.py from the job server on dookintel, and builds books until the queue is empty or you stop it.
#
#   Start : bash run-worker-mac.sh            (extra options are passed on, e.g. --threads 8)
#   Stop  : Ctrl+C, or: bash stop-worker-mac.sh   (finishes the current books first)
#
# Nothing outside ~/abw is written. The only deletion is the old STOP file (printed when it happens).
set -euo pipefail

SERVER="http://100.123.110.40:8765"
WORK="$HOME/abw"
HERE="$(cd "$(dirname "$0")" && pwd)"
TOKEN="$(tr -d '[:space:]' < "$HERE/token.txt")"

echo "== Audiobook worker setup =="
mkdir -p "$WORK"

if ! command -v ffmpeg >/dev/null; then
    if ! command -v brew >/dev/null; then
        echo "Homebrew is needed to install ffmpeg: see https://brew.sh, then run this script again."
        exit 1
    fi
    echo "Installing ffmpeg (Homebrew)..."
    brew install ffmpeg
fi
echo "ffmpeg : $(command -v ffmpeg)"

if [ ! -x "$WORK/venv/bin/python" ]; then
    echo "Creating Python environment in $WORK/venv ..."
    python3 -m venv "$WORK/venv"
fi
if ! "$WORK/venv/bin/python" -c "import mutagen" 2>/dev/null; then
    echo "Installing mutagen (pip)..."
    "$WORK/venv/bin/pip" install --quiet mutagen
fi
echo "Python : $("$WORK/venv/bin/python" --version)"

if [ -f "$WORK/STOP" ]; then
    echo "Removing old stop file $WORK/STOP"
    rm "$WORK/STOP"
fi

echo "Fetching worker.py from $SERVER ..."
if ! curl -fsS -H "X-Token: $TOKEN" -o "$WORK/worker.py" "$SERVER/bundle/worker.py"; then
    echo "Cannot reach the job server at $SERVER. Is dookintel on, Tailscale connected here, and server.py running there?"
    exit 1
fi

echo "== Starting worker (Ctrl+C to stop); caffeinate keeps the Mac awake =="
exec caffeinate -i "$WORK/venv/bin/python" "$WORK/worker.py" --server "$SERVER" --token "$TOKEN" --work "$WORK" "$@"
