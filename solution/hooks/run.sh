#!/usr/bin/env bash
# Runs one hook script with python3. Never breaks a session: if python3 is
# missing or the script fails, we exit 0 and say nothing.
here="$(cd "$(dirname "$0")" && pwd)"
command -v python3 >/dev/null 2>&1 || exit 0
exec python3 -I "$here/$1.py" 2>/dev/null || exit 0
