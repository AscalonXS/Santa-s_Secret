# Santa's Secret — connected build

This build serves the existing `frontend/index.html` design and connects it to the Python backend over `/ws`.
The old standalone `script.js` demo is intentionally not loaded; the live client logic is already embedded in `frontend/index.html`.

## Windows
1. Install Python 3.10 or newer.
2. Open Command Prompt in this folder.
3. Run `py -3 -m venv .venv`
4. Run `.venv\\Scripts\\activate`
5. Run `python main.py`
6. Open `http://localhost:8080`

## macOS
1. Open Terminal in this folder.
2. Run `python3 -m venv .venv`
3. Run `source .venv/bin/activate`
4. Run `python3 main.py`
5. Open `http://localhost:8080`

## Access from another device
Use an HTTPS tunnel such as ngrok:
1. Keep `python main.py` running.
2. In a second terminal run `ngrok http 8080`.
3. Open the generated `https://...ngrok-free.app` address on the other device.

The frontend automatically uses `wss://<host>/ws` on HTTPS and `ws://<host>/ws` on HTTP.
Do not open the app on another device using plain `http://<LAN-IP>`: Web Crypto requires a secure context, so use HTTPS for remote devices.

## Notes
- The SQLite database is created as `secretsanta.db` in this folder.
- Do not delete `secretsanta.db` if you want to keep registered accounts and rooms.
- `frontend/stye.css` is included as uploaded, but the current `index.html` uses its own inline stylesheet.
- The crypto library is served from `client/crypto.js` at `/crypto.js`.
