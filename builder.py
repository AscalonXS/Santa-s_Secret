"""Build the local Python environment and install ngrok for Santa's Secret.

Run automatically through Start-Windows.bat or Start-macOS.command.
The first run asks for an ngrok authtoken from https://dashboard.ngrok.com/get-started/your-authtoken.
"""
from __future__ import annotations

import getpass
import os
import platform
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import venv
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
VENV_DIR = ROOT / ".venv"
TOOLS_DIR = ROOT / "tools"
MARKER = ROOT / ".ngrok_configured"
REQUIRED_PACKAGES: tuple[str, ...] = ()  # Add pip package names here if needed later.


def run(command: list[str], *, check: bool = True) -> subprocess.CompletedProcess:
    print("\n> " + " ".join(command), flush=True)
    return subprocess.run(command, cwd=ROOT, check=check)


def python_in_venv() -> Path:
    return VENV_DIR / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def build_python_environment() -> None:
    if sys.version_info < (3, 10):
        raise RuntimeError(f"Python 3.10+ is required; found {sys.version.split()[0]}")
    if not VENV_DIR.exists():
        print("Creating Python virtual environment...", flush=True)
        venv.EnvBuilder(with_pip=True).create(VENV_DIR)
    py = python_in_venv()
    if REQUIRED_PACKAGES:
        run([str(py), "-m", "pip", "install", *REQUIRED_PACKAGES])
    else:
        print("Python dependencies: none (the app currently uses the standard library).")


def ngrok_download_url() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower()
    if system == "windows":
        target = "windows-amd64"
    elif system == "darwin":
        target = "darwin-arm64" if machine in ("arm64", "aarch64") else "darwin-amd64"
    else:
        raise RuntimeError("This launcher supports Windows and macOS only.")
    return f"https://bin.equinox.io/c/bNyj1mQVY4c/ngrok-v3-stable-{target}.zip"


def install_ngrok() -> Path:
    TOOLS_DIR.mkdir(exist_ok=True)
    executable = TOOLS_DIR / ("ngrok.exe" if os.name == "nt" else "ngrok")
    if executable.exists():
        return executable
    archive = TOOLS_DIR / "ngrok-download.zip"
    url = ngrok_download_url()
    print(f"Downloading ngrok for {platform.system()} ({platform.machine()})...", flush=True)
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "SantaSecretSetup/1.0"})
        with urllib.request.urlopen(request, timeout=60) as response, archive.open("wb") as output:
            shutil.copyfileobj(response, output)
        with zipfile.ZipFile(archive) as zf:
            member = next((n for n in zf.namelist() if n.endswith("ngrok") or n.endswith("ngrok.exe")), None)
            if not member:
                raise RuntimeError("ngrok executable was not found in the downloaded archive.")
            with zf.open(member) as src, executable.open("wb") as dst:
                shutil.copyfileobj(src, dst)
    except Exception:
        executable.unlink(missing_ok=True)
        raise
    finally:
        archive.unlink(missing_ok=True)
    if os.name != "nt":
        executable.chmod(0o755)
    print(f"ngrok installed: {executable}")
    return executable


def configure_ngrok(executable: Path) -> None:
    if MARKER.exists():
        return
    print("\nAn ngrok account is required to create the public HTTPS link.")
    print("1. Create/sign in to an account: https://dashboard.ngrok.com/signup")
    print("2. Copy your authtoken: https://dashboard.ngrok.com/get-started/your-authtoken")
    token = getpass.getpass("Paste your ngrok authtoken (input is hidden): ").strip()
    if not token:
        raise RuntimeError("No ngrok authtoken entered. Run the launcher again when you have it.")
    result = subprocess.run([str(executable), "config", "add-authtoken", token], cwd=ROOT)
    if result.returncode != 0:
        raise RuntimeError("ngrok could not save the authtoken. Check the token and try again.")
    MARKER.write_text("configured\n", encoding="utf-8")
    print("ngrok account configured.")


def start_everything() -> int:
    build_python_environment()
    ngrok = install_ngrok()
    configure_ngrok(ngrok)
    py = str(python_in_venv())

    print("\nStarting Santa's Secret server on port 8080...", flush=True)
    server = subprocess.Popen([py, str(ROOT / "main.py")], cwd=ROOT)
    tunnel = None
    try:
        time.sleep(1.5)
        if server.poll() is not None:
            raise RuntimeError("The web server exited during startup. Check the server error above.")
        print("Starting ngrok HTTPS tunnel...", flush=True)
        tunnel = subprocess.Popen(
            [str(ngrok), "http", "8080", "--log=stdout"], cwd=ROOT,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        public_url = None
        deadline = time.time() + 30
        while time.time() < deadline:
            if server.poll() is not None:
                raise RuntimeError("The web server stopped unexpectedly.")
            if tunnel.poll() is not None:
                raise RuntimeError("ngrok stopped. Check your internet connection and ngrok account/token.")
            try:
                with urllib.request.urlopen("http://127.0.0.1:4040/api/tunnels", timeout=1) as response:
                    import json
                    data = json.loads(response.read().decode("utf-8"))
                for item in data.get("tunnels", []):
                    address = item.get("public_url", "")
                    if address.startswith("https://"):
                        public_url = address
                        break
            except Exception:
                pass
            if public_url:
                break
            time.sleep(0.5)
        if not public_url:
            raise RuntimeError("ngrok did not provide an HTTPS address within 30 seconds.")

        print("\n" + "=" * 58)
        print("SANTA'S SECRET IS ONLINE")
        print("=" * 58)
        print(f"Public HTTPS link: {public_url}")
        print("Send this link to everyone who should join the game.")
        print("Keep this window and your computer running while people play.")
        print("Press Ctrl+C to stop the server and tunnel.")
        print("=" * 58 + "\n", flush=True)
        while server.poll() is None and tunnel.poll() is None:
            time.sleep(1)
        return server.returncode or 0
    except KeyboardInterrupt:
        print("\nStopping Santa's Secret...", flush=True)
        return 0
    finally:
        for process in (tunnel, server):
            if process and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()


def main() -> int:
    try:
        if "--run" in sys.argv:
            return start_everything()
        build_python_environment()
        install_ngrok()
        print("Setup completed. Run the Windows/macOS launcher to start the app and HTTPS tunnel.")
        return 0
    except (OSError, RuntimeError, subprocess.CalledProcessError, urllib.error.URLError) as exc:
        print(f"\nSETUP ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
