#!/bin/sh
# Builds dist/XPM2ADG <version>.app from the version in gui.py.
set -eu
cd "$(dirname "$0")"
"${PYTHON:-../.venv/bin/python}" -m PyInstaller --noconfirm --distpath dist --workpath build XPM2ADG.spec
