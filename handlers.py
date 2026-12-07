
import base64
import binascii
import hashlib
import hmac
import importlib
import json
import logging
import re
import secrets
import sqlite3
import threading
import time
import uuid
from collections import deque
from typing import Any, Callable, NamedTuple

try:
    from server import db, draw
except ImportError:
    import db
    import draw


registry = None


def _registry():
    if registry is not None:
        return registry
    for name in ("registry", "server.registry"):
        try:
            return importlib.import_module(name)
        except ModuleNotFoundError:
            continue
    return None

log = logging.getLogger("handlers")

PROTOCOL_VERSION = 1


SCRYPT_N = 2 ** 14
SCRYPT_R = 8
SCRYPT_P = 1
SCRYPT_DKLEN = 32
SALT_BYTES = 16
TOKEN_BYTES = 32            
TOKEN_MAX_LEN = 128

USERNAME_RE = re.compile(r"[a-z0-9_]{3,20}")
PASSWORD_MIN_LEN = 8
DISPLAY_NAME_MAX_LEN = 30

# Rooms (CONTRACT.md 2.5)
ROOM_NAME_MAX_LEN = 40
BUDGET_MIN = 1
BUDGET_MAX = 1_000_000
DEFAULT_CURRENCY = "USD"
CURRENCY_RE = re.compile(r"[A-Z]{3}")
ROOM_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  
ROOM_CODE_LEN = 6
ROOM_CODE_RE = re.compile(f"[{ROOM_CODE_ALPHABET}]{{{ROOM_CODE_LEN}}}")
ROOM_CODE_ATTEMPTS = 10
ID_MAX = 2 ** 63 - 1
GENDERS = ("female", "male", "other", "unspecified")
WISH_MAX_ITEMS = 10
WISH_MAX_LEN = 100

PUBKEY_BYTES = 65              
KEY_SALT_BYTES = 16
KEY_IV_BYTES = 12
PBKDF2_MIN_ITERS = 210_000
PBKDF2_MAX_ITERS = 10_000_000   
WRAPPED_MIN_BYTES = 16 + 16    
WRAPPED_MAX_CHARS = 4096

GROUP_TEXT_MAX_LEN = 1000
CIPHERTEXT_MAX_CHARS = 4096
CIPHERTEXT_MIN_BYTES = 1 + 16
RATE_LIMIT_MESSAGES = 20
RATE_LIMIT_WINDOW = 10.0
PRIVATE_CHANNELS = {"TO_SANTA": ("RECIPIENT", "TO_RECIPIENT"),
                    "TO_RECIPIENT": ("SANTA", "TO_SANTA")}

_DUMMY_SALT = secrets.token_bytes(SALT_BYTES)

_sessions: dict[str, dict] = {}
_sessions_lock = threading.Lock()

_clock = time.monotonic
_sent_times: dict[int, deque] = {}
_rate_lock = threading.Lock()




class ProtocolError(Exception):


    def __init__(self, code: str, message: str):
        super().__init__(code)
        self.code = code
        self.message = message


class FieldError(ProtocolError):


    def __init__(self, field: str):
        super().__init__("BAD_FIELD", f"Missing or invalid field: {field}")
        self.field = field




def str_field(min_len: int = 1, max_len: int | None = None) -> Callable:

    def check(value: Any) -> str:
        if not isinstance(value, str) or len(value) < min_len:
            raise ValueError
        if max_len is not None and len(value) > max_len:
            raise ValueError
        return value
    return check


def int_field(min_value: int, max_value: int) -> Callable:

    def check(value: Any) -> int:
        if type(value) is not int or not min_value <= value <= max_value:
            raise ValueError
        return value
    return check


def username_field(value: Any) -> str:

    if not isinstance(value, str):
        raise ValueError
    value = value.lower()
    if not USERNAME_RE.fullmatch(value):
        raise ValueError
    return value


def currency_field(value: Any) -> str:

    if not isinstance(value, str):
        raise ValueError
    value = value.upper()
    if not CURRENCY_RE.fullmatch(value):
        raise ValueError
    return value


def room_code_field(value: Any) -> str:

    if not isinstance(value, str):
        raise ValueError
    value = value.strip().upper()
    if not ROOM_CODE_RE.fullmatch(value):
        raise ValueError
    return value


def choice_field(choices: tuple) -> Callable:
    def check(value: Any) -> str:
        if value not in choices or not isinstance(value, str):
            raise ValueError
        return value
    return check


def _b64_bytes(value: Any, exact: int | None = None,
               min_len: int = 1, max_chars: int = WRAPPED_MAX_CHARS) -> bytes:

    if not isinstance(value, str) or not value or len(value) > max_chars:
        raise ValueError
    try:
        raw = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError):
        raise ValueError from None
    if base64.b64encode(raw).decode("ascii") != value:
        raise ValueError       
    if exact is not None and len(raw) != exact:
        raise ValueError
    if len(raw) < min_len:
        raise ValueError
    return raw


def pubkey_field(value: Any) -> str:
    raw = _b64_bytes(value, exact=PUBKEY_BYTES)
    if raw[0] != 0x04:
        raise ValueError
    return value


def wrapped_privkey_field(value: Any) -> dict:

    if not isinstance(value, dict):
        raise ValueError
    _b64_bytes(value.get("salt"), exact=KEY_SALT_BYTES)
    _b64_bytes(value.get("iv"), exact=KEY_IV_BYTES)
    _b64_bytes(value.get("ciphertext"), min_len=WRAPPED_MIN_BYTES)
    int_field(PBKDF2_MIN_ITERS, PBKDF2_MAX_ITERS)(value.get("iters"))
    return {k: value[k] for k in ("salt", "iters", "iv", "ciphertext")}


def client_msg_id_field(value: Any) -> str:
    if not isinstance(value, str) or len(value) != 36:
        raise ValueError
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        raise ValueError from None
    if str(parsed) != value.lower():
        raise ValueError
    return value


def group_text_field(value: Any) -> str:
    value = str_field(1)(value)
    if len(value) > GROUP_TEXT_MAX_LEN:
        raise ProtocolError("TOO_LONG", "text is longer than 1000 characters.")
    return value


def iv_field(value: Any) -> str:
    _b64_bytes(value, exact=KEY_IV_BYTES)
    return value


def ciphertext_field(value: Any) -> str:
    if isinstance(value, str) and len(value) > CIPHERTEXT_MAX_CHARS:
        raise ProtocolError("TOO_LONG",
                            "ciphertext is longer than 4096 characters.")
    _b64_bytes(value, min_len=CIPHERTEXT_MIN_BYTES,
               max_chars=CIPHERTEXT_MAX_CHARS)
    return value


def str_list_field(max_items: int, max_len: int) -> Callable:

    item_check = str_field(1, max_len)

    def check(value: Any) -> list[str]:
        if not isinstance(value, list) or len(value) > max_items:
            raise ValueError
        return [item_check(item) for item in value]
    return check




def _clean_req_id(value: Any) -> str | int | float | None:

    if isinstance(value, bool):
        return None
    if isinstance(value, (str, int, float)):
        return value
    return None


def _send(conn_id: str, obj: dict) -> None:

    reg = _registry()
    if reg is None:
        log.warning("registry missing, dropped %s for conn=%s",
                    obj.get("action"), conn_id)
        return
    try:
        reg.send_to_conn(conn_id, obj)
    except Exception:
        log.exception("send_to_conn failed for conn=%s", conn_id)


def _reply(conn_id: str, req_id, action: str, **fields) -> None:
    _send(conn_id, {"v": PROTOCOL_VERSION, "action": action,
                    "req_id": req_id, **fields})


def _send_error(conn_id: str, req_id, code: str, message: str) -> None:
    _reply(conn_id, req_id, "ERROR", code=code, message=message)


def _hash_password(password: str, salt: bytes) -> bytes:
    return hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N,
                          r=SCRYPT_R, p=SCRYPT_P, dklen=SCRYPT_DKLEN)


def _conn_has_session(conn_id: str) -> bool:
    with _sessions_lock:
        return conn_id in _sessions


def _start_session(conn_id: str, req_id, user: dict,
                   token: str | None = None) -> None:
    if token is None:
        token = secrets.token_urlsafe(TOKEN_BYTES)
        token_hash = db.create_session(user["id"], token)
    else:
        token_hash = db.hash_token(token)
    with _sessions_lock:
        _sessions[conn_id] = {"user_id": user["id"], "token_hash": token_hash}
    reg = _registry()
    if reg is not None:
        reg.bind_user(conn_id, user["id"])
    _reply(conn_id, req_id, "AUTH_OK",
           token=token,
           user={
               "id": user["id"],
               "username": user["username"],
               "display_name": user["display_name"],
               "has_key": user["pubkey"] is not None,
           },
           rooms=db.list_user_rooms(user["id"]))


def _handle_register(user_id, conn_id, req_id, args, msg) -> None:
    salt = secrets.token_bytes(SALT_BYTES)
    pw_hash = _hash_password(args["password"], salt)
    try:
        new_id = db.create_user(args["username"], args["display_name"],
                                pw_hash, salt)
    except sqlite3.IntegrityError:

        raise ProtocolError("USERNAME_TAKEN", "This username is taken.")
    _start_session(conn_id, req_id, db.get_user_by_id(new_id))


def _handle_login(user_id, conn_id, req_id, args, msg) -> None:
    user = db.get_user_by_username(args["username"])
    if user is None:
        _hash_password(args["password"], _DUMMY_SALT)   
        ok = False
    else:
        candidate = _hash_password(args["password"], user["salt"])
        ok = hmac.compare_digest(candidate, user["pw_hash"])
    if not ok:
        raise ProtocolError("AUTH_FAILED", "Wrong username or password.")
    _start_session(conn_id, req_id, user)


def _handle_resume(user_id, conn_id, req_id, args, msg) -> None:
    user = db.get_session_user(args["token"])
    if user is None:
        db.delete_expired_sessions()
        raise ProtocolError("SESSION_EXPIRED", "Please log in again.")

    _start_session(conn_id, req_id, user, token=args["token"])


def _handle_logout(user_id, conn_id, req_id, args, msg) -> None:
    with _sessions_lock:
        record = _sessions.pop(conn_id, None)
    if record is not None:
        db.delete_session(record["token_hash"])

    reg = _registry()
    if reg is not None and hasattr(reg, "unbind_user"):
        try:
            reg.unbind_user(conn_id)
        except Exception:
            log.exception("unbind_user failed for conn=%s", conn_id)
    _reply(conn_id, req_id, "LOGOUT_OK")



def _push_user(user_id: int, obj: dict) -> None:
    """Send to every connection of a user. Never raises."""
    reg = _registry()
    if reg is None:
        return
    try:
        reg.send_to_user(user_id, obj)
    except Exception:
        log.exception("send_to_user failed")


def _bind_room(conn_id: str, room_id: int) -> None:
    reg = _registry()
    if reg is not None:
        reg.bind_room(conn_id, room_id)


def _room_state(room: dict, viewer_id: int, members: list[dict]) -> dict:

    return {
        "room_id": room["id"],
        "code": room["code"],
        "name": room["name"],
        "budget": room["budget"],
        "currency": room["currency"],
        "drawn": bool(room["drawn"]),
        "is_organizer": room["organizer_id"] == viewer_id,
        "members": [
            {
                "display_name": m["display_name"],
                "has_profile": m["has_profile"],
                "has_key": m["has_key"],
            }
            for m in members
        ],
    }


def _reply_room_state(conn_id: str, req_id, room_id: int, user_id: int,
                      push_others: bool) -> None:

    room = db.get_room(room_id)
    members = db.room_members(room_id)
    _reply(conn_id, req_id, "ROOM_STATE", **_room_state(room, user_id, members))
    if push_others:
        _push_room_state(room, members, user_id)


def _push_room_state(room: dict, members: list[dict], except_id: int) -> None:
    for m in members:
        if m["user_id"] != except_id:
            _push_user(m["user_id"], {
                "v": PROTOCOL_VERSION, "action": "ROOM_STATE",
                "req_id": None,
                **_room_state(room, m["user_id"], members),
            })


def _require_member(room_id: int, user_id: int) -> dict:

    room = db.get_room(room_id)
    if room is None:
        raise ProtocolError("ROOM_NOT_FOUND", "Room not found.")
    if not db.is_member(room_id, user_id):
        raise ProtocolError("NOT_IN_ROOM", "You are not in this room.")
    return room


def _new_room_code() -> str:
    return "".join(secrets.choice(ROOM_CODE_ALPHABET)
                   for _ in range(ROOM_CODE_LEN))


def _handle_create_room(user_id, conn_id, req_id, args, msg) -> None:
    currency = args.get("currency", DEFAULT_CURRENCY)
    for _ in range(ROOM_CODE_ATTEMPTS):
        try:
            room_id = db.create_room(_new_room_code(), args["name"], user_id,
                                     args["budget"], currency)
            break
        except sqlite3.IntegrityError:

            continue
    else:
        raise ProtocolError("INTERNAL", "Could not create a room code.")
    _bind_room(conn_id, room_id)
    _reply_room_state(conn_id, req_id, room_id, user_id, push_others=False)


def _handle_join_room(user_id, conn_id, req_id, args, msg) -> None:
    status, room_id = db.join_room(args["code"], user_id)
    if status == "not_found":
        raise ProtocolError("ROOM_NOT_FOUND", "Room not found.")
    if status == "drawn":
        raise ProtocolError("ALREADY_DRAWN",
                            "The draw is done; nobody can join any more.")
    _bind_room(conn_id, room_id)

    _reply_room_state(conn_id, req_id, room_id, user_id,
                      push_others=(status == "joined"))


def _handle_get_room(user_id, conn_id, req_id, args, msg) -> None:
    _require_member(args["room_id"], user_id)
    _bind_room(conn_id, args["room_id"])
    _reply_room_state(conn_id, req_id, args["room_id"], user_id,
                      push_others=False)


def _handle_set_budget(user_id, conn_id, req_id, args, msg) -> None:
    room = _require_member(args["room_id"], user_id)
    if room["organizer_id"] != user_id:
        raise ProtocolError("NOT_ORGANIZER", "Only the organizer can do this.")
    if not db.set_budget(args["room_id"], args["budget"]):

        raise ProtocolError("ALREADY_DRAWN",
                            "The budget is locked after the draw.")
    _reply_room_state(conn_id, req_id, args["room_id"], user_id,
                      push_others=True)


def _handle_set_profile(user_id, conn_id, req_id, args, msg) -> None:
    _require_member(args["room_id"], user_id)

    db.set_profile(args["room_id"], user_id, args["gender"],
                   args["wishlist"], args["wishnot"])
    _reply(conn_id, req_id, "PROFILE_OK", room_id=args["room_id"])
    # Re-read the room: a draw may have finished while the profile was saved.
    room = db.get_room(args["room_id"])
    _push_room_state(room, db.room_members(args["room_id"]), user_id)


def _check_rate_limit(user_id: int) -> None:
    now = _clock()
    with _rate_lock:
        times = _sent_times.setdefault(user_id, deque())
        while times and now - times[0] >= RATE_LIMIT_WINDOW:
            times.popleft()
        if len(times) >= RATE_LIMIT_MESSAGES:
            raise ProtocolError("RATE_LIMITED",
                                "Too many messages. Please wait a moment.")
        times.append(now)


def _ack(conn_id, req_id, client_msg_id, channel, seq, ts, duplicate):
    _reply(conn_id, req_id, "CHAT_ACK", client_msg_id=client_msg_id,
           channel=channel, seq=seq, ts=ts, duplicate=duplicate)


def _ack_if_duplicate(conn_id, req_id, user_id, args, channel) -> bool:
    old = db.get_message_by_client_id(user_id, args["client_msg_id"])
    if old is None:
        return False
    _ack(conn_id, req_id, args["client_msg_id"], channel, old["seq"],
         old["ts"], True)
    return True


def _handle_group_send(user_id, conn_id, req_id, args, msg) -> None:
    room_id = args["room_id"]
    _require_member(room_id, user_id)
    if _ack_if_duplicate(conn_id, req_id, user_id, args, "GROUP"):
        return
    _check_rate_limit(user_id)
    seq, ts, duplicate = db.insert_message(
        room_id, "GROUP", user_id, None, args["text"], args["client_msg_id"])
    _ack(conn_id, req_id, args["client_msg_id"], "GROUP", seq, ts, duplicate)
    if duplicate:
        return
    sender_name = db.get_user_by_id(user_id)["display_name"]
    for member in db.room_members(room_id):
        if member["user_id"] != user_id:
            _push_user(member["user_id"], {
                "v": PROTOCOL_VERSION, "action": "GROUP_MSG",
                "req_id": None, "room_id": room_id, "channel": "GROUP",
                "seq": seq, "sender_name": sender_name,
                "text": args["text"], "ts": ts, "mine": False,
            })


def _handle_chat_send(user_id, conn_id, req_id, args, msg) -> None:
    room_id = args["room_id"]
    channel = args["channel"]
    room = _require_member(room_id, user_id)
    if not room["drawn"]:
        raise ProtocolError("NOT_DRAWN", "The draw has not happened yet.")
    my_role, peer_channel = PRIVATE_CHANNELS[channel]
    pair = db.find_pair(room_id, user_id, my_role)
    if pair is None:
        raise ProtocolError("NOT_DRAWN", "You have no partner in this room.")
    if _ack_if_duplicate(conn_id, req_id, user_id, args, channel):
        return
    _check_rate_limit(user_id)
    seq, ts, duplicate = db.insert_message(
        room_id, pair["pair_key"], user_id, args["iv"], args["ciphertext"],
        args["client_msg_id"])
    _ack(conn_id, req_id, args["client_msg_id"], channel, seq, ts, duplicate)
    if duplicate:
        return
    _push_user(pair["peer_id"], {
        "v": PROTOCOL_VERSION, "action": "CHAT_MSG", "req_id": None,
        "room_id": room_id, "channel": peer_channel, "seq": seq,
        "iv": args["iv"], "ciphertext": args["ciphertext"], "ts": ts,
        "mine": False,
    })


def _handle_draw(user_id, conn_id, req_id, args, msg) -> None:
    room_id = args["room_id"]
    room = _require_member(room_id, user_id)
    if room["organizer_id"] != user_id:
        raise ProtocolError("NOT_ORGANIZER", "Only the organizer can do this.")
    status, missing = db.draw_room(room_id, draw.make_assignments)
    if status == "drawn":
        raise ProtocolError("ALREADY_DRAWN", "The draw is already done.")
    if status == "too_few":
        raise ProtocolError("NEED_MORE_PLAYERS",
                            "At least 3 members are needed for the draw.")
    if status == "missing_keys":
        raise ProtocolError("MISSING_KEY",
                            "Waiting for a chat key from: "
                            + ", ".join(missing))
    if status != "ok":
        raise ProtocolError("ROOM_NOT_FOUND", "Room not found.")
    _reply(conn_id, req_id, "DRAW_OK", drawn=True)
    for member in db.room_members(room_id):
        assignment = db.get_assignment(room_id, member["user_id"])
        if assignment is not None:
            _push_user(member["user_id"], {
                "v": PROTOCOL_VERSION, "action": "ASSIGNMENT",
                "req_id": None, "room_id": room_id, **assignment,
            })


def _handle_get_assignment(user_id, conn_id, req_id, args, msg) -> None:
    room_id = args["room_id"]
    room = _require_member(room_id, user_id)
    assignment = db.get_assignment(room_id, user_id) if room["drawn"] else None
    if assignment is None:
        raise ProtocolError("NOT_DRAWN", "The draw has not happened yet.")
    _reply(conn_id, req_id, "ASSIGNMENT", room_id=room_id, **assignment)



def _handle_key_publish(user_id, conn_id, req_id, args, msg) -> None:
    if not db.set_keys(user_id, args["pubkey"], args["wrapped_privkey"]):
        raise ProtocolError(
            "KEY_EXISTS",
            "A different key is already published for this account.")
    _reply(conn_id, req_id, "KEY_OK")


def _handle_key_fetch(user_id, conn_id, req_id, args, msg) -> None:

    pubkey, wrapped = db.get_keys(user_id)
    _reply(conn_id, req_id, "KEY_BUNDLE", pubkey=pubkey,
           wrapped_privkey=wrapped)




def _sync_service():
    for name in ("sync_service", "server.sync_service"):
        try:
            return importlib.import_module(name)
        except ModuleNotFoundError:
            continue
    raise ProtocolError("INTERNAL", "Sync is not available.")


def _forward_sync(user_id, conn_id, req_id, args, msg) -> None:

    room_id = msg.get("room_id")
    if type(room_id) is int and room_id > 0:
        _require_member(room_id, user_id)
    _sync_service().handle_sync(user_id, conn_id, msg)



class Action(NamedTuple):
    handler: Callable
    fields: tuple = ()         
    needs_auth: bool = True
    optional: tuple = ()     


_AUTH_ACTIONS = ("REGISTER", "LOGIN", "RESUME")

ACTIONS: dict[str, Action] = {
    "REGISTER": Action(_handle_register, (
        ("username", username_field),
        ("password", str_field(PASSWORD_MIN_LEN)),
        ("display_name", str_field(1, DISPLAY_NAME_MAX_LEN)),
    ), needs_auth=False),
    "LOGIN": Action(_handle_login, (
        ("username", username_field),
        ("password", str_field(PASSWORD_MIN_LEN)),
    ), needs_auth=False),
    "RESUME": Action(_handle_resume, (
        ("token", str_field(1, TOKEN_MAX_LEN)),
    ), needs_auth=False),
    "LOGOUT": Action(_handle_logout),

    "CREATE_ROOM": Action(_handle_create_room, (
        ("name", str_field(1, ROOM_NAME_MAX_LEN)),
        ("budget", int_field(BUDGET_MIN, BUDGET_MAX)),
    ), optional=(
        ("currency", currency_field),
    )),
    "JOIN_ROOM": Action(_handle_join_room, (
        ("code", room_code_field),
    )),
    "GET_ROOM": Action(_handle_get_room, (
        ("room_id", int_field(1, ID_MAX)),
    )),
    "SET_BUDGET": Action(_handle_set_budget, (
        ("room_id", int_field(1, ID_MAX)),
        ("budget", int_field(BUDGET_MIN, BUDGET_MAX)),
    )),
    "SET_PROFILE": Action(_handle_set_profile, (
        ("room_id", int_field(1, ID_MAX)),
        ("gender", choice_field(GENDERS)),
        ("wishlist", str_list_field(WISH_MAX_ITEMS, WISH_MAX_LEN)),
        ("wishnot", str_list_field(WISH_MAX_ITEMS, WISH_MAX_LEN)),
    )),
    "KEY_PUBLISH": Action(_handle_key_publish, (
        ("pubkey", pubkey_field),
        ("wrapped_privkey", wrapped_privkey_field),
    )),
    "KEY_FETCH": Action(_handle_key_fetch),

    "DRAW": Action(_handle_draw, (
        ("room_id", int_field(1, ID_MAX)),
    )),
    "GET_ASSIGNMENT": Action(_handle_get_assignment, (
        ("room_id", int_field(1, ID_MAX)),
    )),

    "GROUP_SEND": Action(_handle_group_send, (
        ("room_id", int_field(1, ID_MAX)),
        ("text", group_text_field),
        ("client_msg_id", client_msg_id_field),
    )),
    "CHAT_SEND": Action(_handle_chat_send, (
        ("room_id", int_field(1, ID_MAX)),
        ("channel", choice_field(tuple(PRIVATE_CHANNELS))),
        ("client_msg_id", client_msg_id_field),
        ("iv", iv_field),
        ("ciphertext", ciphertext_field),
    )),

    "SYNC": Action(_forward_sync),
}



_db_ready = False
_db_ready_lock = threading.Lock()


def on_connect(conn_id: str) -> None:

    global _db_ready
    try:
        with _db_ready_lock:
            if not _db_ready:
                db.init_db()
                _db_ready = True
    except Exception:
        log.exception("init_db failed")


def on_disconnect(conn_id: str) -> None:
    try:
        with _sessions_lock:
            _sessions.pop(conn_id, None)
    except Exception:
        log.exception("on_disconnect failed for conn=%s", conn_id)


def handle_message(user_id: int | None, conn_id: str, payload: str) -> None:

    req_id = None
    action_name = "?"
    try:
        try:
            msg = json.loads(payload)
        except (TypeError, ValueError, RecursionError):
            raise ProtocolError("BAD_JSON", "Payload is not valid JSON.")
        if not isinstance(msg, dict):
            raise ProtocolError("BAD_JSON", "Payload must be a JSON object.")
        req_id = _clean_req_id(msg.get("req_id"))

        action = msg.get("action")
        if not isinstance(action, str) or not action:
            raise FieldError("action")
        version = msg.get("v")
        if type(version) is not int or version != PROTOCOL_VERSION:
            raise FieldError("v")
        entry = ACTIONS.get(action)
        if entry is None:
            raise ProtocolError("BAD_ACTION", "Unknown action.")
        action_name = action


        current_user = user_id if (user_id is not None
                                   and _conn_has_session(conn_id)) else None
        if entry.needs_auth and current_user is None:
            raise ProtocolError("NOT_AUTHENTICATED", "Please log in first.")
        if action in _AUTH_ACTIONS and current_user is not None:

            raise ProtocolError("BAD_ACTION",
                                "Already logged in on this connection.")

        args = {}
        for name, validator in entry.fields:
            if name not in msg:
                raise FieldError(name)
            try:
                args[name] = validator(msg[name])
            except ValueError:
                raise FieldError(name) from None
        for name, validator in entry.optional:
            if name not in msg or msg[name] is None:
                continue
            try:
                args[name] = validator(msg[name])
            except ValueError:
                raise FieldError(name) from None

        entry.handler(current_user, conn_id, req_id, args, msg)
    except ProtocolError as err:
        _send_error(conn_id, req_id, err.code, err.message)
    except Exception as exc:

        log.error("handler error action=%s conn=%s: %s",
                  action_name, conn_id, type(exc).__name__, exc_info=True)
        _send_error(conn_id, req_id, "INTERNAL", "Internal server error.")
