from __future__ import annotations

import importlib
from typing import Any

BATCH_SIZE = 100
CHANNELS = {"GROUP", "TO_SANTA", "TO_RECIPIENT"}


def _load_module(*names: str) -> Any:
    last_error: Exception | None = None
    for name in names:
        try:
            return importlib.import_module(name)
        except ImportError as exc:
            last_error = exc
    raise ImportError(f"Could not import any of: {', '.join(names)}") from last_error


def handle_sync(user_id: int, conn_id: str, msg: dict) -> None:
    """Send ordered SYNC_BATCH messages for channels the user may read.

    C's dispatcher forwards the parsed SYNC object unchanged. All responses
    are sent through the registry, as required by CONTRACT.md section 2.2.
    """
    req_id = msg.get("req_id")
    room_id = msg.get("room_id")
    cursors = msg.get("cursors")
    try:
        if isinstance(room_id, bool) or not isinstance(room_id, int) or room_id <= 0:
            raise ValueError("room_id")
        if not isinstance(cursors, dict):
            raise ValueError("cursors")
        clean_cursors: dict[str, int] = {}
        for channel, seq in cursors.items():
            if channel not in CHANNELS:
                continue
            if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
                raise ValueError(f"cursors.{channel}")
            clean_cursors[channel] = seq

        db = _load_module("db", "server.db")
        registry = _load_module("registry", "server.registry")
        allowed = db.user_channels(user_id, room_id)
        allowed_by_channel: dict[str, str] = {}
        for item in allowed:
            channel = item.get("channel")
            channel_key = item.get("channel_key")
            if channel in CHANNELS and isinstance(channel_key, str):
                allowed_by_channel[channel] = channel_key

        # Never trust client-provided channel names as authorization.
        for channel, channel_key in allowed_by_channel.items():
            after_seq = clean_cursors.get(channel, 0)
            while True:
                rows = db.get_messages_after(room_id, channel_key, after_seq, BATCH_SIZE + 1)
                has_more = len(rows) > BATCH_SIZE
                rows = rows[:BATCH_SIZE]
                messages: list[dict] = []
                for row in rows:
                    seq = row["seq"]
                    if channel == "GROUP":
                        # sender_name is intentionally resolved by C's DB helper if supplied.
                        item = {
                            "action": "GROUP_MSG", "channel": "GROUP", "seq": seq,
                            "sender_name": row.get("sender_name", ""),
                            "text": row.get("body", row.get("text", "")),
                            "ts": row.get("ts"),
                            "mine": row.get("sender_id") == user_id,
                        }
                    else:
                        item = {
                            "action": "CHAT_MSG", "channel": channel, "seq": seq,
                            "iv": row.get("iv"),
                            "ciphertext": row.get("body", row.get("ciphertext", "")),
                            "ts": row.get("ts"),
                            "mine": row.get("sender_id") == user_id,
                        }
                    messages.append(item)
                    after_seq = seq
                registry.send_to_conn(conn_id, {
                    "v": 1, "action": "SYNC_BATCH", "req_id": req_id,
                    "room_id": room_id, "has_more": has_more,
                    "messages": messages,
                })
                if not has_more:
                    break
    except ValueError as exc:
        field = str(exc) or "message"
        _send_error(conn_id, req_id, "BAD_FIELD", f"Invalid field: {field}")
    except Exception:
        _send_error(conn_id, req_id, "INTERNAL", "An internal error occurred.")


def _send_error(conn_id: str, req_id: Any, code: str, message: str) -> None:
    try:
        registry = _load_module("registry", "server.registry")
        registry.send_to_conn(conn_id, {
            "v": 1, "action": "ERROR", "req_id": req_id,
            "code": code, "message": message,
        })
    except Exception:
        # The transport must not crash if the connection has already gone away.
        pass
