#!/bin/bash
# Audiobook worker for Linux (CachyOS / Arch, Debian / Ubuntu, Fedora).
#
#   1. CHECK   every dependency and print what is there / missing
#   2. INSTALL whatever is missing with the system package manager (asks for your sudo password),
#              then a private Python venv with mutagen in ~/abw/venv
#   3. CHECK   again - stops with a clear message if anything is still missing
#   4. RUN     the worker (fetched fresh from the job server), sleep blocked while it runs
#
# Needs token.txt and server.txt (e.g. http://100.64.0.1:8765) next to this script - or ABW_TOKEN /
# ABW_SERVER in front of the command. Both are remembered in ~/abw for the next start.
#
# Start:  bash run-worker-linux.sh                 (extra options are passed on, e.g. --threads 12)
#   without a share:
#     curl -fsS -o ~/run-worker-linux.sh "http://SERVER:8765/bundle/run-worker-linux.sh?token=TOKEN"
#     ABW_SERVER=http://SERVER:8765 ABW_TOKEN=TOKEN bash ~/run-worker-linux.sh
# Stop:   Ctrl+C, or  echo stop > ~/abw/STOP   (finishes the current books first)
#
# Writes only to ~/abw (plus system packages, if missing). The only deletion is the old ~/abw/STOP file,
# printed when it happens.

set -uo pipefail          # no "set -e": every step checks its own result and says what went wrong

WORK="$HOME/abw"
VENV="$WORK/venv"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

fail() { echo; echo "ERROR: $*"; exit 1; }
row()  { printf '  %-9s %-12s %s\n' "$1" "$2" "$3"; }

# ---------------------------------------------------------------- helpers

package_manager() {
    if command -v pacman >/dev/null 2>&1; then echo pacman
    elif command -v apt-get >/dev/null 2>&1; then echo apt
    elif command -v dnf >/dev/null 2>&1; then echo dnf
    else echo none; fi
}

install_packages() {     # $1 = what: "ffmpeg" or "python"
    case "$(package_manager)/$1" in
        pacman/ffmpeg) sudo pacman -S --needed --noconfirm ffmpeg ;;
        pacman/python) sudo pacman -S --needed --noconfirm python ;;
        apt/ffmpeg)    sudo apt-get update && sudo apt-get install -y ffmpeg ;;
        apt/python)    sudo apt-get update && sudo apt-get install -y python3 python3-venv ;;
        dnf/ffmpeg)    sudo dnf install -y ffmpeg-free || sudo dnf install -y ffmpeg ;;
        dnf/python)    sudo dnf install -y python3 ;;
        *)             return 1 ;;
    esac
}

python_is_new_enough() {
    "$1" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1
}

find_python() {
    local p
    for p in python3 python; do
        if command -v "$p" >/dev/null 2>&1 && python_is_new_enough "$(command -v "$p")"; then
            command -v "$p"; return 0
        fi
    done
    return 1
}

read_setting() {
    # $1 = environment variable, $2 = file name: the variable wins, then the file next to this script,
    # then the copy remembered in ~/abw from an earlier start.
    local value="${!1:-}" f
    if [ -n "$value" ]; then echo "$value"; return 0; fi
    for f in "$HERE/$2" "$WORK/$2"; do
        if [ -f "$f" ]; then tr -d '[:space:]' < "$f"; return 0; fi
    done
    return 1
}

HAVE_FFMPEG=no; HAVE_PYTHON=no; HAVE_VENV=no; PYTHON=""

check_all() {
    echo
    echo "== Checking dependencies =="
    HAVE_FFMPEG=no; HAVE_PYTHON=no; HAVE_VENV=no; PYTHON=""
    if command -v ffmpeg >/dev/null 2>&1 && command -v ffprobe >/dev/null 2>&1; then
        HAVE_FFMPEG=yes; row "[ok]" "ffmpeg" "$(command -v ffmpeg)"
    else row "[missing]" "ffmpeg" "ffmpeg + ffprobe"; fi
    if PYTHON="$(find_python)"; then
        HAVE_PYTHON=yes; row "[ok]" "Python" "$PYTHON ($("$PYTHON" --version 2>&1))"
    else row "[missing]" "Python" "3.10 or newer"; fi
    if [ -x "$VENV/bin/python" ] && "$VENV/bin/python" -c "import mutagen" >/dev/null 2>&1; then
        HAVE_VENV=yes; row "[ok]" "mutagen" "in $VENV"
    else row "[missing]" "mutagen" "Python environment $VENV"; fi
}

# ---------------------------------------------------------------- 0. basics

echo "== Audiobook worker for Linux =="
for tool in curl tr; do
    command -v "$tool" >/dev/null 2>&1 || fail "'$tool' is missing - install it with your package manager."
done
TOKEN="$(read_setting ABW_TOKEN token.txt)" \
    || fail "no access token: put token.txt next to this script, or run with ABW_TOKEN=... in front."
SERVER="$(read_setting ABW_SERVER server.txt)" \
    || fail "no server address: put server.txt (e.g. http://100.64.0.1:8765) next to this script, or run with ABW_SERVER=... in front."
SERVER="${SERVER%/}"
SERVER_IP="${SERVER#*://}"; SERVER_IP="${SERVER_IP%%[:/]*}"      # host part, for the ping diagnosis
mkdir -p "$WORK" || fail "cannot create $WORK"
echo "$TOKEN" > "$WORK/token.txt"      # remembered for the next start
echo "$SERVER" > "$WORK/server.txt"

# ---------------------------------------------------------------- 1. check, 2. install

check_all
if [ "$HAVE_FFMPEG" = no ]; then
    echo; echo "Installing ffmpeg with $(package_manager) (sudo password may be asked)..."
    install_packages ffmpeg || fail "could not install ffmpeg - install it with your package manager and run this again."
fi
if [ "$HAVE_PYTHON" = no ]; then
    echo; echo "Installing Python with $(package_manager) (sudo password may be asked)..."
    install_packages python || fail "could not install Python 3.10+ - install it and run this again."
    PYTHON="$(find_python)" || fail "Python was installed but no Python 3.10+ was found."
fi
if [ "$HAVE_VENV" = no ]; then
    echo; echo "Setting up the Python environment in $VENV with mutagen..."
    [ -x "$VENV/bin/python" ] || "$PYTHON" -m venv "$VENV" \
        || fail "could not create $VENV (Debian/Ubuntu: sudo apt-get install python3-venv)"
    "$VENV/bin/python" -m pip install --quiet mutagen || fail "pip install mutagen failed (see above)."
fi

# ---------------------------------------------------------------- 3. check again

check_all
[ "$HAVE_FFMPEG" = yes ] || fail "ffmpeg is still missing."
[ "$HAVE_VENV" = yes ]   || fail "the Python environment with mutagen is still missing."

echo
echo "== Checking the connection to the job server ($SERVER) =="
if ! curl -fsS -m 15 -o /dev/null -H "X-Token: $TOKEN" "$SERVER/bundle/config.py"; then
    if ping -c 1 -W 3 "$SERVER_IP" >/dev/null 2>&1; then
        fail "the server PC answers but the job server does not: start 'Server PC - start server and build.cmd' there (or the token is wrong)."
    fi
    fail "the server PC ($SERVER_IP) is not reachable: is Tailscale up on this computer (sudo tailscale up) and is the server PC on?"
fi
row "[ok]" "server" "$SERVER"

# ---------------------------------------------------------------- 4. run

if [ -f "$WORK/STOP" ]; then
    echo "Removing old stop file $WORK/STOP"
    rm "$WORK/STOP"
fi
curl -fsS -H "X-Token: $TOKEN" -o "$WORK/worker.py" "$SERVER/bundle/worker.py" || fail "could not download worker.py"

echo
echo "== Starting worker (Ctrl+C to stop) =="
RUN=("$VENV/bin/python" "$WORK/worker.py" --server "$SERVER" --token "$TOKEN" --work "$WORK")
if command -v systemd-inhibit >/dev/null 2>&1; then     # keep the laptop from sleeping while it works
    exec systemd-inhibit --what=sleep:idle --who="audiobook worker" --why="converting audiobooks" "${RUN[@]}" ${1+"$@"}
fi
exec "${RUN[@]}" ${1+"$@"}
