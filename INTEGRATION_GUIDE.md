# Santa's Secret — integrated frontend/backend

## What changed

- The HTTP server now serves the existing `frontend/` application at `/`.
- The existing visual layout and CSS were preserved.
- `/crypto.js` serves the existing Web Crypto implementation from `client/crypto.js`.
- The frontend now connects to `ws://<host>/ws` (or `wss://` when hosted over HTTPS); the demo `MockSocket` was removed.
- Registration, login, session resume, room creation/joining, room state, budget updates, profiles, drawing, assignment retrieval, private encrypted messages, and message synchronization are connected to the existing backend protocol.
- SQLite now resolves `secretsanta.db` relative to the project folder, not the shell's current directory.

## Run locally

Python 3.10+ is recommended. The application backend uses the Python standard library.

1. Extract the ZIP.
2. Open a terminal in the `Santa-s_Secret` folder (the folder containing `main.py`).
3. Run:

   ```bash
   python main.py
   ```

4. Open <http://localhost:8080> in your browser.

Use `localhost` or HTTPS. The browser's Web Crypto API is required for key generation and encrypted private chat; ordinary insecure LAN HTTP origins may not provide it.

## First-time setup

1. Register with a display name, email address, and password of at least 8 characters.
2. Select the organizer checkbox if this account should create the room.
3. The app creates a room and displays its six-character invitation code on the Participants page.
4. Other users register without selecting organizer, then enter that invitation code.
5. Each participant saves their profile.
6. The organizer draws once at least three members have joined and every member has published an encryption key.
7. After the draw, the two private-chat tabs use ECDH-derived AES-GCM keys. Private keys are encrypted with the account password before being stored on the server. Decrypted chat text and assignment details are not written to browser local storage; message history is restored from the server after login.

## Account identifier note

The existing UI asks for an email address, while the backend contract authenticates with a 3–20 character username. To keep the UI unchanged, the frontend derives a stable username from the email's local part plus a short SHA-256 suffix. The backend stores that username and display name; it does not store the email address.

Use the same email address and password when logging in. The app asks you to log in again after a page reload so it can unlock your encrypted private-key backup. If you use another frontend or create accounts directly against the backend, use the derived username expected by this UI.

## Current backend constraints

- The backend requires passwords of at least 8 characters.
- A room needs at least 3 members to draw.
- The backend supports one room budget value. The UI's min/max range remains a local presentation setting; only the per-person budget is sent to the backend.
- Participants join through the room code; the existing backend does not expose arbitrary organizer-side add/remove-member actions.
- Private messages are end-to-end encrypted. The current UI's chat tabs are the two private channels; a separate group-chat UI is not implemented in this frontend.
- The account password is used to wrap the private-key backup. If a user forgets it, the existing backend has no password-reset/key-recovery workflow. Do not lose it.

## Validation performed

- `node --check` on the frontend's inline JavaScript.
- `python -m py_compile *.py`.
- `PYTHONPATH=. pytest -q`: 81 tests passed (39 subtests).
- Live HTTP checks: `/` and `/crypto.js` both returned HTTP 200.
- Live WebSocket registration check: returned `AUTH_OK`.
