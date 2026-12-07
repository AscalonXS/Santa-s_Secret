#!/bin/bash
cd "$(dirname "$0")"
printf '\n===============================================\n'
printf "  SANTA'S SECRET - macOS SERVER + NGROK\n"
printf '===============================================\n\n'
if ! command -v python3 >/dev/null 2>&1; then
  echo 'ERROR: Python 3.10 or newer was not found.'
  echo 'Install it from https://www.python.org/downloads/macos/'
  read -r -p 'Press Return to close...'
  exit 1
fi
python3 builder.py --run
status=$?
if [ "$status" -ne 0 ]; then
  echo
  echo "Santa's Secret could not start. Review the error above."
  read -r -p 'Press Return to close...'
fi
exit "$status"
