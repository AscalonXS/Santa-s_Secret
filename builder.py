"""Prepare the Santa's Secret Python environment on a new server.

Run with: python builder.py
Requires Python 3.10 or newer. The current server uses only Python's
standard library, so no third-party packages need to be downloaded.
"""
from __future__ import annotations

import os
import subprocess
import sys
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV_DIR = ROOT / ".venv"

# Add third-party dependencies here if the project needs them in the future.
REQUIRED_PACKAGES: tuple[str, ...] = ()


def run(command: list[str]) -> None:
    print("\n> " + " ".join(command), flush=True)
    subprocess.check_call(command, cwd=ROOT)


def main() -> int:
    if sys.version_info < (3, 10):
        print("ERROR: Python 3.10 or newer is required.")
        print(f"Detected: {sys.version.split()[0]}")
        return 1

    print("Santa's Secret — environment builder")
    print(f"Python: {sys.version.split()[0]}")
    print(f"Project: {ROOT}")

    if not VENV_DIR.exists():
        print("\nCreating virtual environment...", flush=True)
        venv.EnvBuilder(with_pip=True).create(VENV_DIR)
    else:
        print("\nVirtual environment already exists; reusing it.")

    if os.name == "nt":
        python = VENV_DIR / "Scripts" / "python.exe"
    else:
        python = VENV_DIR / "bin" / "python"

    if not python.exists():
        print(f"ERROR: Could not find virtual environment Python: {python}")
        return 1

    # This project currently has no external dependencies. If packages are
    # added later, list them in REQUIRED_PACKAGES and this builder installs them.
    if REQUIRED_PACKAGES:
        run([str(python), "-m", "pip", "install", *REQUIRED_PACKAGES])
    else:
        print("\nNo third-party libraries are required; the backend uses Python's standard library.")

    print("\nSetup completed successfully.")
    print("Start the server with the Windows or macOS launcher, or run main.py using .venv.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
