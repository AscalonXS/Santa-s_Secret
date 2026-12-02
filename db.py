
import hashlib
import json
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

try:
    from server import config
except ImportError:
    import config

SESSION_TTL = timedelta(days=7)
BUSY_TIMEOUT_SECONDS = 5.0
TS_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id               INTEGER PRIMARY KEY AUTOINCREMENT,
  username         TEXT NOT NULL UNIQUE,
  display_name     TEXT NOT NULL,
  pw_hash          BLOB NOT NULL,
  salt             BLOB NOT NULL,
  pubkey           TEXT,
  wrapped_privkey  TEXT,
  created_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
  token_hash  TEXT PRIMARY KEY,
  user_id     INTEGER NOT NULL REFERENCES users(id),
  created_at  TEXT NOT NULL,
  expires_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rooms (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  code          TEXT NOT NULL UNIQUE,
  name          TEXT NOT NULL,
  organizer_id  INTEGER NOT NULL REFERENCES users(id),
  budget        INTEGER NOT NULL CHECK (budget > 0),
  currency      TEXT NOT NULL DEFAULT 'USD',
  drawn         INTEGER NOT NULL DEFAULT 0,
  created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS members (
  room_id        INTEGER NOT NULL REFERENCES rooms(id),
  user_id        INTEGER NOT NULL REFERENCES users(id),
  gender         TEXT,
  wishlist_json  TEXT NOT NULL DEFAULT '[]',
  wishnot_json   TEXT NOT NULL DEFAULT '[]',
  joined_at      TEXT NOT NULL,
  PRIMARY KEY (room_id, user_id)
);

CREATE TABLE IF NOT EXISTS assignments (
  id            INTEGER PRIMARY KEY AUTOINCREMENT,
  room_id       INTEGER NOT NULL REFERENCES rooms(id),
  santa_id      INTEGER NOT NULL REFERENCES users(id),
  recipient_id  INTEGER NOT NULL REFERENCES users(id),
  pair_key      TEXT NOT NULL UNIQUE,
  CHECK (santa_id != recipient_id),
  UNIQUE (room_id, santa_id),
  UNIQUE (room_id, recipient_id)
);

CREATE TABLE IF NOT EXISTS messages (
  id             INTEGER PRIMARY KEY AUTOINCREMENT,
  room_id        INTEGER NOT NULL REFERENCES rooms(id),
  channel_key    TEXT NOT NULL,
  seq            INTEGER NOT NULL,
  sender_id      INTEGER NOT NULL REFERENCES users(id),
  iv             TEXT,
  body           TEXT NOT NULL,
  ts             TEXT NOT NULL,
  client_msg_id  TEXT NOT NULL,
  UNIQUE (room_id, channel_key, seq),
  UNIQUE (sender_id, client_msg_id)
);

CREATE INDEX IF NOT EXISTS idx_messages_channel
  ON messages (room_id, channel_key, seq);
"""

_USER_COLUMNS = "id, username, display_name, pw_hash, salt, pubkey"

_local = threading.local()



def format_ts(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime(TS_FORMAT)


def now_iso() -> str:
    return format_ts(datetime.now(timezone.utc))



def get_conn() -> sqlite3.Connection:
    path = config.DB_PATH
    conn = getattr(_local, "conn", None)
    if conn is not None and _local.path == path:
        return conn
    if conn is not None:
        conn.close()

    conn = sqlite3.connect(path, timeout=BUSY_TIMEOUT_SECONDS,
                           isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    _local.conn = conn
    _local.path = path
    return conn


def close_conn() -> None:
    
    conn = getattr(_local, "conn", None)
    if conn is not None:
        conn.close()
        _local.conn = None
        _local.path = None


def init_db() -> None:
    get_conn().executescript(_SCHEMA)


def create_user(username: str, display_name: str,
                pw_hash: bytes, salt: bytes) -> int:

    cur = get_conn().execute(
        "INSERT INTO users (username, display_name, pw_hash, salt, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (username, display_name, pw_hash, salt, now_iso()),
    )
    return cur.lastrowid


def get_user_by_username(username: str) -> dict | None:

    row = get_conn().execute(
        "SELECT " + _USER_COLUMNS + " FROM users WHERE username = ?",
        (username,),
    ).fetchone()
    return dict(row) if row else None


def get_user_by_id(user_id: int) -> dict | None:

    row = get_conn().execute(
        "SELECT " + _USER_COLUMNS + " FROM users WHERE id = ?",
        (user_id,),
    ).fetchone()
    return dict(row) if row else None



def hash_token(token: str) -> str:

    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(user_id: int, token: str,
                   ttl: timedelta = SESSION_TTL) -> str:

    now = datetime.now(timezone.utc)
    token_hash = hash_token(token)
    get_conn().execute(
        "INSERT INTO sessions (token_hash, user_id, created_at, expires_at)"
        " VALUES (?, ?, ?, ?)",
        (token_hash, user_id, format_ts(now), format_ts(now + ttl)),
    )
    return token_hash


def get_session_user(token: str) -> dict | None:

    row = get_conn().execute(
        "SELECT u.id, u.username, u.display_name, u.pw_hash, u.salt, u.pubkey"
        " FROM sessions s JOIN users u ON u.id = s.user_id"
        " WHERE s.token_hash = ? AND s.expires_at > ?",
        (hash_token(token), now_iso()),
    ).fetchone()
    return dict(row) if row else None


def delete_session(token_hash: str) -> bool:

    cur = get_conn().execute(
        "DELETE FROM sessions WHERE token_hash = ?", (token_hash,))
    return cur.rowcount > 0


def delete_expired_sessions() -> int:

    cur = get_conn().execute(
        "DELETE FROM sessions WHERE expires_at <= ?", (now_iso(),))
    return cur.rowcount


def list_user_rooms(user_id: int) -> list[dict]:

    rows = get_conn().execute(
        "SELECT r.id, r.name, r.organizer_id, r.drawn"
        " FROM rooms r JOIN members m ON m.room_id = r.id"
        " WHERE m.user_id = ? ORDER BY r.id",
        (user_id,),
    ).fetchall()
    return [
        {
            "room_id": row["id"],
            "name": row["name"],
            "is_organizer": row["organizer_id"] == user_id,
            "drawn": bool(row["drawn"]),
        }
        for row in rows
    ]


def create_room(code: str, name: str, organizer_id: int,
                budget: int, currency: str) -> int:

    conn = get_conn()
    now = now_iso()
    conn.execute("BEGIN IMMEDIATE")
    try:
        cur = conn.execute(
            "INSERT INTO rooms (code, name, organizer_id, budget, currency,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (code, name, organizer_id, budget, currency, now),
        )
        room_id = cur.lastrowid
        conn.execute(
            "INSERT INTO members (room_id, user_id, joined_at)"
            " VALUES (?, ?, ?)",
            (room_id, organizer_id, now),
        )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return room_id


def get_room(room_id: int) -> dict | None:
    row = get_conn().execute(
        "SELECT id, code, name, organizer_id, budget, currency, drawn"
        " FROM rooms WHERE id = ?",
        (room_id,),
    ).fetchone()
    return dict(row) if row else None


def get_room_by_code(code: str) -> dict | None:
    row = get_conn().execute(
        "SELECT id, code, name, organizer_id, budget, currency, drawn"
        " FROM rooms WHERE code = ?",
        (code,),
    ).fetchone()
    return dict(row) if row else None


def is_member(room_id: int, user_id: int) -> bool:
    row = get_conn().execute(
        "SELECT 1 FROM members WHERE room_id = ? AND user_id = ?",
        (room_id, user_id),
    ).fetchone()
    return row is not None


def join_room(code: str, user_id: int) -> tuple[str, int | None]:

    conn = get_conn()
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            "SELECT id, drawn FROM rooms WHERE code = ?", (code,)
        ).fetchone()
        if row is None:
            status, room_id = "not_found", None
        else:
            room_id = row["id"]
            member = conn.execute(
                "SELECT 1 FROM members WHERE room_id = ? AND user_id = ?",
                (room_id, user_id),
            ).fetchone()
            if member is not None:
                status = "already_member"
            elif row["drawn"]:
                status = "drawn"
            else:
                conn.execute(
                    "INSERT INTO members (room_id, user_id, joined_at)"
                    " VALUES (?, ?, ?)",
                    (room_id, user_id, now_iso()),
                )
                status = "joined"
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return status, room_id


def room_members(room_id: int) -> list[dict]:
 
    rows = get_conn().execute(
        "SELECT u.id, u.display_name, m.gender, u.pubkey"
        " FROM members m JOIN users u ON u.id = m.user_id"
        " WHERE m.room_id = ? ORDER BY m.joined_at, m.rowid",
        (room_id,),
    ).fetchall()
    return [
        {
            "user_id": row["id"],
            "display_name": row["display_name"],
            "has_profile": row["gender"] is not None,
            "has_key": row["pubkey"] is not None,
        }
        for row in rows
    ]


def set_budget(room_id: int, budget: int) -> bool:

    cur = get_conn().execute(
        "UPDATE rooms SET budget = ? WHERE id = ? AND drawn = 0",
        (budget, room_id),
    )
    return cur.rowcount > 0


def set_profile(room_id: int, user_id: int, gender: str,
                wishlist: list[str], wishnot: list[str]) -> bool:

    cur = get_conn().execute(
        "UPDATE members SET gender = ?, wishlist_json = ?, wishnot_json = ?"
        " WHERE room_id = ? AND user_id = ?",
        (gender, json.dumps(wishlist, ensure_ascii=False),
         json.dumps(wishnot, ensure_ascii=False), room_id, user_id),
    )
    return cur.rowcount > 0




def set_keys(user_id: int, pubkey: str, wrapped_privkey: dict) -> bool:

    cur = get_conn().execute(
        "UPDATE users SET pubkey = ?, wrapped_privkey = ?"
        " WHERE id = ? AND (pubkey IS NULL OR pubkey = ?)",
        (pubkey, json.dumps(wrapped_privkey, separators=(",", ":")),
         user_id, pubkey),
    )
    return cur.rowcount > 0


def get_keys(user_id: int) -> tuple[str | None, dict | None]:

    row = get_conn().execute(
        "SELECT pubkey, wrapped_privkey FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    if row is None or row["pubkey"] is None:
        return None, None
    return row["pubkey"], json.loads(row["wrapped_privkey"])




def user_channels(user_id: int, room_id: int) -> list[dict]:

    conn = get_conn()
    if conn.execute(
        "SELECT 1 FROM members WHERE room_id = ? AND user_id = ?",
        (room_id, user_id),
    ).fetchone() is None:
        return []
    channels = [{"channel": "GROUP", "channel_key": "GROUP", "role": None}]
    for column, channel, role in (("santa_id", "TO_RECIPIENT", "SANTA"),
                                  ("recipient_id", "TO_SANTA", "RECIPIENT")):
        row = conn.execute(
            "SELECT pair_key FROM assignments"
            " WHERE room_id = ? AND " + column + " = ?",
            (room_id, user_id),
        ).fetchone()
        if row is not None:
            channels.append({"channel": channel,
                             "channel_key": row["pair_key"], "role": role})
    return channels


def get_messages_after(room_id: int, channel_key: str, after_seq: int,
                       limit: int) -> list[dict]:

    rows = get_conn().execute(
        "SELECT m.seq, m.sender_id, m.iv, m.body, m.ts, m.client_msg_id,"
        " u.display_name"
        " FROM messages m JOIN users u ON u.id = m.sender_id"
        " WHERE m.room_id = ? AND m.channel_key = ? AND m.seq > ?"
        " ORDER BY m.seq LIMIT ?",
        (room_id, channel_key, after_seq, limit),
    ).fetchall()
    result = []
    for row in rows:
        item = {
            "seq": row["seq"], "sender_id": row["sender_id"],
            "iv": row["iv"], "body": row["body"], "ts": row["ts"],
            "client_msg_id": row["client_msg_id"],
        }
        if channel_key == "GROUP":
            item["sender_name"] = row["display_name"]
        result.append(item)
    return result


def get_message_by_client_id(sender_id: int,
                             client_msg_id: str) -> dict | None:
    row = get_conn().execute(
        "SELECT room_id, channel_key, seq, ts FROM messages"
        " WHERE sender_id = ? AND client_msg_id = ?",
        (sender_id, client_msg_id),
    ).fetchone()
    return dict(row) if row else None


def insert_message(room_id: int, channel_key: str, sender_id: int,
                   iv: str | None, body: str,
                   client_msg_id: str) -> tuple[int, str, bool]:
    conn = get_conn()
    conn.execute("BEGIN IMMEDIATE")
    try:
        row = conn.execute(
            "SELECT seq, ts FROM messages"
            " WHERE sender_id = ? AND client_msg_id = ?",
            (sender_id, client_msg_id),
        ).fetchone()
        if row is not None:
            conn.execute("COMMIT")
            return row["seq"], row["ts"], True
        seq = conn.execute(
            "SELECT COALESCE(MAX(seq), 0) + 1 FROM messages"
            " WHERE room_id = ? AND channel_key = ?",
            (room_id, channel_key),
        ).fetchone()[0]
        ts = now_iso()
        conn.execute(
            "INSERT INTO messages (room_id, channel_key, seq, sender_id, iv,"
            " body, ts, client_msg_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (room_id, channel_key, seq, sender_id, iv, body, ts,
             client_msg_id),
        )
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return seq, ts, False


def find_pair(room_id: int, user_id: int, my_role: str) -> dict | None:
    if my_role == "SANTA":
        me, peer = "santa_id", "recipient_id"
    elif my_role == "RECIPIENT":
        me, peer = "recipient_id", "santa_id"
    else:
        raise ValueError(my_role)
    row = get_conn().execute(
        "SELECT pair_key, " + peer + " AS peer_id FROM assignments"
        " WHERE room_id = ? AND " + me + " = ?",
        (room_id, user_id),
    ).fetchone()
    return dict(row) if row else None


def draw_room(room_id: int, make_assignments) -> tuple[str, list[str]]:
    conn = get_conn()
    conn.execute("BEGIN IMMEDIATE")
    try:
        room = conn.execute(
            "SELECT drawn FROM rooms WHERE id = ?", (room_id,)
        ).fetchone()
        if room is None:
            conn.execute("ROLLBACK")
            return "not_found", []
        if room["drawn"]:
            conn.execute("ROLLBACK")
            return "drawn", []
        members = conn.execute(
            "SELECT u.id, u.display_name, u.pubkey"
            " FROM members m JOIN users u ON u.id = m.user_id"
            " WHERE m.room_id = ? ORDER BY m.joined_at, m.rowid",
            (room_id,),
        ).fetchall()
        if len(members) < 3:
            conn.execute("ROLLBACK")
            return "too_few", []
        missing = [m["display_name"] for m in members if m["pubkey"] is None]
        if missing:
            conn.execute("ROLLBACK")
            return "missing_keys", missing
        for santa, recipient, pair_key in make_assignments(
                [m["id"] for m in members]):
            conn.execute(
                "INSERT INTO assignments (room_id, santa_id, recipient_id,"
                " pair_key) VALUES (?, ?, ?, ?)",
                (room_id, santa, recipient, pair_key),
            )
        conn.execute("UPDATE rooms SET drawn = 1 WHERE id = ?", (room_id,))
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return "ok", []


def get_assignment(room_id: int, user_id: int) -> dict | None:
    conn = get_conn()
    given = conn.execute(
        "SELECT a.pair_key, u.display_name, u.pubkey, m.gender,"
        " m.wishlist_json, m.wishnot_json"
        " FROM assignments a"
        " JOIN users u ON u.id = a.recipient_id"
        " JOIN members m ON m.room_id = a.room_id"
        "  AND m.user_id = a.recipient_id"
        " WHERE a.room_id = ? AND a.santa_id = ?",
        (room_id, user_id),
    ).fetchone()
    received = conn.execute(
        "SELECT a.pair_key, u.pubkey FROM assignments a"
        " JOIN users u ON u.id = a.santa_id"
        " WHERE a.room_id = ? AND a.recipient_id = ?",
        (room_id, user_id),
    ).fetchone()
    if given is None or received is None:
        return None
    return {
        "recipient": {
            "display_name": given["display_name"],
            "gender": given["gender"],
            "wishlist": json.loads(given["wishlist_json"]),
            "wishnot": json.loads(given["wishnot_json"]),
        },
        "recipient_pubkey": given["pubkey"],
        "santa_pubkey": received["pubkey"],
        "channels": {
            "TO_RECIPIENT": given["pair_key"],
            "TO_SANTA": received["pair_key"],
        },
    }
