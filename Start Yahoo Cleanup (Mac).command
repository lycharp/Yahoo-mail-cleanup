#!/bin/bash
# Double-click starter for Mac. Finds Python 3 and runs the program with it.
cd "$(dirname "$0")" || exit 1
if [ ! -f app/yahoo_cleanup.py ]; then
  echo "The app folder is missing. Unzip the whole folder and try again."
  read -r -p "Press Return to close."
  exit 1
fi
try() {
  [ -x "$1" ] && "$1" -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null && PY="$1"
}
PY=""
try /Library/Frameworks/Python.framework/Versions/Current/bin/python3 ||
  try /opt/homebrew/bin/python3 || try /usr/local/bin/python3 ||
  { xcode-select -p >/dev/null 2>&1 && try /usr/bin/python3; }   # without Apple's tools that one only shows an install prompt
if [ -z "$PY" ]; then
  echo
  echo "  This program needs Python, which is free."
  echo "  1. Download it from https://www.python.org/downloads/macos/"
  echo "  2. Open the downloaded file and follow the installer."
  echo "  3. Start Yahoo Cleanup again."
  echo
  read -r -p "  Press Return to open the download page. " && open "https://www.python.org/downloads/macos/"
  exit 1
fi
"$PY" -I app/yahoo_cleanup.py || read -r -p "Press Return to close."
