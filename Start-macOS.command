#!/bin/bash
set -e
cd "$(dirname "$0")"

printf '%s\n' "==========================================" \
              "      Santa's Secret - macOS Server" \
              "==========================================" ""

if ! command -v python3 >/dev/null 2>&1; then
    echo "ERROR: Python 3 was not found."
    echo "Install Python 3.10 or newer from https://www.python.org/downloads/macos/"
    echo "Then run this file again."
    read -r -p "Press Return to close..."
    exit 1
fi

if ! python3 builder.py; then
    echo "Setup failed. Please review the error above."
    read -r -p "Press Return to close..."
    exit 1
fi

echo
echo "Starting Santa's Secret..."
echo "Open http://localhost:8080 in your browser."
echo "Press Ctrl+C to stop the server."
echo
"$PWD/.venv/bin/python" "$PWD/main.py"
