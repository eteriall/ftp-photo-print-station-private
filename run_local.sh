#!/bin/bash
set -euo pipefail

cd -P -- "$(dirname -- "$0")"
checkout_id=$(printf '%s' "$PWD" | shasum -a 256 | cut -c1-20)
label="local.ftp-photo-print-station.$checkout_id"
domain="gui/$(id -u)"
service="$domain/$label"
python="$PWD/.venv/bin/python"
log="$PWD/.venv/gallery.log"

if [[ $# -gt 1 ]]; then
    echo "Usage: $0 [start|stop]" >&2
    exit 2
fi

case "${1:-start}" in
    stop)
        if launchctl print "$service" >/dev/null 2>&1; then
            launchctl bootout "$service"
            echo "Gallery stopped."
        else
            echo "Gallery is already stopped."
        fi
        exit 0
        ;;
    start) ;;
    *) echo "Usage: $0 [start|stop]" >&2; exit 2 ;;
esac

running() {
    launchctl print "$service" 2>/dev/null | awk '/^[[:space:]]*pid = [0-9]+$/ {found=1} END {exit !found}'
}

if running; then
    echo "Gallery is already running."
    exit 0
fi
if [[ ! -x "$python" ]]; then
    interpreter=python3.12
    framework=/Library/Frameworks/Python.framework/Versions/3.12/bin/python3.12
    if [[ -x "$framework" ]]; then
        interpreter="$framework"
    fi
    base_python=$("$interpreter" -c 'import os, sys; print(os.path.realpath(sys.executable))')
    "$base_python" -m venv .venv
fi
"$python" -c 'import tkinter; tkinter.Tcl().eval("info library")'
stamp=".venv/.gallery-requirements"
if ! cmp -s requirements.txt "$stamp"; then
    "$python" -m pip install -r requirements.txt
    cp requirements.txt "$stamp"
fi

if launchctl print "$service" >/dev/null 2>&1; then
    launchctl kickstart "$service"
else
    plist="$PWD/.venv/$label.plist"
    "$python" - "$plist" "$label" "$python" "$PWD" "$log" <<'PY'
import plistlib
import sys
from pathlib import Path

plist, label, python, project, log = sys.argv[1:]
with open(plist, "wb") as stream:
    plistlib.dump({
        "Label": label,
        "ProgramArguments": [python, str(Path(project) / "gallery.py")],
        "WorkingDirectory": project,
        "RunAtLoad": True,
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }, stream)
PY
    launchctl bootstrap "$domain" "$plist"
fi

sleep 1
if ! running; then
    echo "Gallery failed to start. See $log" >&2
    exit 1
fi
echo "Gallery started. Log: $log"
