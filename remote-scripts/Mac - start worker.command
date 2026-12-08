#!/bin/bash
# Double-click in Finder: opens Terminal and runs the Mac worker script that sits next to this file.
cd "$(dirname "$0")" || exit 1
bash ./run-worker-mac.sh ${1+"$@"}
echo
read -r -p "Press Return to close this window. " _
