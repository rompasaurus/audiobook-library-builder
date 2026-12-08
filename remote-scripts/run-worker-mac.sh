#!/bin/bash
# Audiobook worker for a Mac (MacBook Pro M1 Max).
#
#   1. CHECK   every dependency and print what is there / missing
#   2. INSTALL whatever is missing (Homebrew, ffmpeg, Python 3.10+, a private venv with mutagen)
#   3. CHECK   again - stops with a clear message if anything is still missing
#   4. RUN     the worker (fetched fresh from the job server on dookintel), Mac kept awake with caffeinate
#
# Start (any of these):
#   - double-click "Mac - start worker.command"
#   - Terminal:  bash "/Volumes/TV Shows 3/Audiobook Workers/run-worker-mac.sh"      (quotes matter: spaces)
#   - without the share:
#       curl -fsS -o ~/run-worker-mac.sh "http://100.123.110.40:8765/bundle/run-worker-mac.sh?token=TOKEN"
#       ABW_TOKEN=TOKEN bash ~/run-worker-mac.sh
# Extra options are passed to the worker, e.g.  --threads 8
# Stop: Ctrl+C, or  bash stop-worker-mac.sh  (finishes the current books first)
#
# Writes only to ~/abw (plus Homebrew's own install, if you agree to it). The only deletion is the old
# ~/abw/STOP file, printed when it happens. Works with macOS's built-in bash 3.2.

set -uo pipefail          # no "set -e": every step checks its own result and says what went wrong

SERVER="http://100.123.110.40:8765"
SERVER_IP="100.123.110.40"
WORK="$HOME/abw"
VENV="$WORK/venv"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

fail() { echo; echo "ERROR: $*"; exit 1; }
row()  { printf '  %-9s %-12s %s\n' "$1" "$2" "$3"; }

# ---------------------------------------------------------------- helpers

load_brew() {
    # Homebrew is often installed but not on PATH (Apple Silicon: /opt/homebrew, Intel: /usr/local).
    local b
    for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do
        if [ -x "$b" ]; then
            eval "$("$b" shellenv)"
            return 0
        fi
    done
    command -v brew >/dev/null 2>&1
}

python_is_new_enough() {
    "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1
}

find_python() {
    # Prefer Homebrew's Python. /usr/bin/python3 is only used when the Xcode command line tools are
    # installed - otherwise it is a stub that pops up an install dialog.
    local candidates="/opt/homebrew/bin/python3 /usr/local/bin/python3"
    if xcode-select -p >/dev/null 2>&1; then candidates="$candidates /usr/bin/python3"; fi
    local p
    for p in $candidates; do
        if [ -x "$p" ] && python_is_new_enough "$p"; then echo "$p"; return 0; fi
    done
    return 1
}

read_token() {
    if [ -n "${ABW_TOKEN:-}" ]; then echo "$ABW_TOKEN"; return 0; fi
    local f
    for f in "$HERE/token.txt" "$WORK/token.txt"; do
        if [ -f "$f" ]; then tr -d '[:space:]' < "$f"; return 0; fi
    done
    return 1
}

server_reachable() {
    curl -fsS -m 15 -o /dev/null -H "X-Token: $TOKEN" "$SERVER/bundle/config.py"
}

# Results of check_all (bash 3.2 has no associative arrays, so plain variables)
HAVE_BREW=no; HAVE_FFMPEG=no; HAVE_PYTHON=no; HAVE_VENV=no; PYTHON=""

check_all() {
    echo
    echo "== Checking dependencies =="
    HAVE_BREW=no; HAVE_FFMPEG=no; HAVE_PYTHON=no; HAVE_VENV=no; PYTHON=""

    if load_brew; then HAVE_BREW=yes; row "[ok]" "Homebrew" "$(command -v brew)"
    else row "[missing]" "Homebrew" "needed to install ffmpeg / Python"; fi

    if command -v ffmpeg >/dev/null 2>&1 && command -v ffprobe >/dev/null 2>&1; then
        HAVE_FFMPEG=yes; row "[ok]" "ffmpeg" "$(command -v ffmpeg)"
    else row "[missing]" "ffmpeg" "ffmpeg + ffprobe"; fi

    if PYTHON="$(find_python)"; then
        HAVE_PYTHON=yes; row "[ok]" "Python" "$PYTHON ($("$PYTHON" --version 2>&1))"
    else row "[missing]" "Python" "3.10 or newer"; fi

    if [ -x "$VENV/bin/python" ] && python_is_new_enough "$VENV/bin/python" \
       && "$VENV/bin/python" -c "import mutagen" >/dev/null 2>&1; then
        HAVE_VENV=yes; row "[ok]" "mutagen" "in $VENV"
    else row "[missing]" "mutagen" "Python environment $VENV"; fi
}

# ---------------------------------------------------------------- 0. basics that come with macOS

echo "== Audiobook worker for macOS =="
[ "$(uname)" = "Darwin" ] || fail "this script is for macOS (on Windows use 'Windows - start worker.cmd')."
for tool in curl caffeinate tr; do
    command -v "$tool" >/dev/null 2>&1 || fail "'$tool' is missing - it normally ships with macOS."
done
TOKEN="$(read_token)" || fail "no access token: put token.txt next to this script, or run with ABW_TOKEN=... in front."
mkdir -p "$WORK" || fail "cannot create $WORK"
echo "$TOKEN" > "$WORK/token.txt"      # remembered for the next start

# ---------------------------------------------------------------- 1. check

check_all

# ---------------------------------------------------------------- 2. install what is missing

if [ "$HAVE_BREW" = no ] && { [ "$HAVE_FFMPEG" = no ] || [ "$HAVE_PYTHON" = no ]; }; then
    echo
    echo "Homebrew (https://brew.sh) is needed to install the missing tools."
    echo "Its official installer asks for your Mac password and may install Apple's command line tools."
    read -r -p "Install Homebrew now? [y/N] " answer
    [ "$answer" = "y" ] || [ "$answer" = "Y" ] || fail "Homebrew not installed - install it from https://brew.sh and run this again."
    /bin/bash -c "$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)" \
        || fail "the Homebrew installer failed (see above)."
    load_brew || fail "Homebrew was installed but 'brew' is still not found."
    HAVE_BREW=yes
fi

if [ "$HAVE_FFMPEG" = no ]; then
    echo; echo "Installing ffmpeg (brew install ffmpeg) - this can take a few minutes..."
    brew install ffmpeg || fail "brew install ffmpeg failed (see above)."
fi

if [ "$HAVE_PYTHON" = no ]; then
    echo; echo "Installing Python (brew install python)..."
    brew install python || fail "brew install python failed (see above)."
    PYTHON="$(find_python)" || fail "Python was installed but no Python 3.10+ was found."
fi

if [ "$HAVE_VENV" = no ]; then
    echo; echo "Setting up the Python environment in $VENV with mutagen..."
    if [ -x "$VENV/bin/python" ] && ! python_is_new_enough "$VENV/bin/python"; then
        fail "$VENV uses an old Python. Move that folder away and run this again."
    fi
    [ -x "$VENV/bin/python" ] || "$PYTHON" -m venv "$VENV" || fail "could not create $VENV"
    "$VENV/bin/python" -m pip install --quiet --upgrade pip >/dev/null 2>&1
    "$VENV/bin/python" -m pip install --quiet mutagen || fail "pip install mutagen failed (see above)."
fi

# ---------------------------------------------------------------- 3. check again

check_all
[ "$HAVE_FFMPEG" = yes ] || fail "ffmpeg is still missing."
[ "$HAVE_VENV" = yes ]   || fail "the Python environment with mutagen is still missing."

echo
echo "== Checking the connection to the job server ($SERVER) =="
if ! server_reachable; then
    if ping -c 1 -t 3 "$SERVER_IP" >/dev/null 2>&1; then
        fail "dookintel answers but the job server does not: start 'dookintel - start server and build.cmd' there (or the token is wrong)."
    fi
    fail "dookintel ($SERVER_IP) is not reachable: is Tailscale connected on this Mac and is dookintel switched on?"
fi
row "[ok]" "server" "$SERVER"

# ---------------------------------------------------------------- 4. run

if [ -f "$WORK/STOP" ]; then
    echo "Removing old stop file $WORK/STOP"
    rm "$WORK/STOP"
fi

curl -fsS -H "X-Token: $TOKEN" -o "$WORK/worker.py" "$SERVER/bundle/worker.py" || fail "could not download worker.py"

echo
echo "== Starting worker (Ctrl+C to stop); caffeinate keeps the Mac awake =="
exec caffeinate -i "$VENV/bin/python" "$WORK/worker.py" --server "$SERVER" --token "$TOKEN" --work "$WORK" ${1+"$@"}
