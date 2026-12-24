#!/bin/zsh
# Runs Runout from this folder instead of the installed app. Double-click it, or run it in Terminal.
cd "$(dirname "$0")" || exit 1
PY="$HOME/miniconda3/bin/python"
[ -x "$PY" ] || PY="$(command -v python3)"
exec "$PY" gui.py
