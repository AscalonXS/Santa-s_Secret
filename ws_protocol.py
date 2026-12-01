"""RFC 6455 WebSocket transport for the Secret Santa application.

Root-level placement matches the current repository's import fallback in
http_server.py. The module deliberately does not change registry.py.
"""
from __future__ import annotations

import base64
import hashlib
import importlib
import json
import os
import select
import socket
import struct
import threading
import time
import uuid
from typing import Any

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MESSAGE_BYTES = 65_536
PING_INTERVAL = 25.0
DEAD_AFTER = 60.0
RECV_SIZE = 4096


class WebSocketError(Exception):
    def __init__(self, message: str, close_code: int = 1002):
        super().__init__(message)
        self.close_code = close_code


def websocket_accept(key: str) -> str:
    """Return Sec-WebSocket-Accept for a valid 16-byte client key."""
    try:
        decoded = base64.b64decode(key.encode("ascii"), validate=True)
    except (ValueError, UnicodeEncodeError) as exc:
        raise ValueError("Invalid Sec-WebSocket-Key") from exc
    if len(decoded) != 16:
        raise ValueError("Sec-WebSocket-Key must decode to 16 bytes")
    digest = hashlib.sha1((key + GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def encode_frame(payload: bytes | str, opcode: int = 0x1) -> bytes:
    """Encode an unmasked server-to-client WebSocket frame."""
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    if opcode >= 0x8 and len(payload) > 125:
        raise ValueError("Control frame payload cannot exceed 125 bytes")
    first = 0x80 | (opcode & 0x0F)
    length = len(payload)
    if length < 126:
        header = bytes((first, length))
    elif length <= 0xFFFF:
        header = bytes((first, 126)) + struct.pack("!H", length)
    else:
        header = bytes((first, 127)) + struct.pack("!Q", length)
    return header + payload


def _recv_exact(sock: socket.socket, count: int) -> bytes:
    chunks = bytearray()
    while len(chunks) < count:
        part = sock.recv(count - len(chunks))
        if not part:
            raise ConnectionError("WebSocket peer disconnected")
        chunks.extend(part)
    return bytes(chunks)


def read_frame(sock: socket.socket) -> tuple[bool, int, bytes]:
    """Read one client frame; return (fin, opcode, unmasked payload).

    Client frames must be masked, as required by RFC 6455.
    """
    first, second = _recv_exact(sock, 2)
    fin = bool(first & 0x80)
    if first & 0x70:
        raise WebSocketError("RSV bits must be zero")
    opcode = first & 0x0F
    masked = bool(second & 0x80)
    if not masked:
        raise WebSocketError("Client frames must be masked")
    length = second & 0x7F
    if length == 126:
        length = struct.unpack("!H", _recv_exact(sock, 2))[0]
        if length < 126:
            raise WebSocketError("Non-minimal payload length")
    elif length == 127:
        raw_length = _recv_exact(sock, 8)
        if raw_length[0] & 0x80:
            raise WebSocketError("Invalid 64-bit payload length")
        length = struct.unpack("!Q", raw_length)[0]
        if length <= 0xFFFF:
            raise WebSocketError("Non-minimal payload length")
    if opcode >= 0x8 and (not fin or length > 125):
        raise WebSocketError("Invalid control frame")
    if length > MAX_MESSAGE_BYTES:
        raise WebSocketError("Message too large", 1009)
    mask = _recv_exact(sock, 4)
    payload = bytearray(_recv_exact(sock, length))
    for index in range(length):
        payload[index] ^= mask[index % 4]
    return fin, opcode, bytes(payload)


class _SocketSender:
    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.lock = threading.Lock()

    def send(self, obj: dict[str, Any]) -> None:
        self.send_text(json.dumps(obj, separators=(",", ":"), ensure_ascii=False))

    def send_text(self, raw: str) -> None:
        with self.lock:
            self.sock.sendall(encode_frame(raw, 0x1))

    def frame(self, payload: bytes, opcode: int) -> None:
        with self.lock:
            self.sock.sendall(encode_frame(payload, opcode))


def _install_registry_compatibility() -> Any:
    """Bridge the checked-in class-based registry to the contract module API.

    This is a runtime adapter only; registry.py itself is not edited.
    """
    try:
        module = importlib.import_module("registry")
    except ImportError:
        module = importlib.import_module("server.registry")
    instance = getattr(module, "_ws_registry_instance", None)
    if instance is None and hasattr(module, "ConnectionRegistry"):
        instance = module.ConnectionRegistry()
        setattr(module, "_ws_registry_instance", instance)
        for name in ("bind_user", "unbind_user", "bind_room", "send_to_conn", "send_to_user", "broadcast_room"):
            setattr(module, name, getattr(instance, name))
    return module


def _call_handler(name: str, *args: Any) -> None:
    try:
        handlers = importlib.import_module("handlers")
    except ImportError:
        try:
            handlers = importlib.import_module("server.handlers")
        except ImportError:
            return
    callback = getattr(handlers, name, None)
    if callable(callback):
        try:
            callback(*args)
        except Exception:
            # Contract: handler callbacks must not escape into the transport.
            pass


def _send_close(sender: _SocketSender, code: int, reason: str = "") -> None:
    data = struct.pack("!H", code) + reason.encode("utf-8", "replace")[:123]
    try:
        sender.frame(data, 0x8)
    except OSError:
        pass


def handle_upgrade(sock: socket.socket, headers: dict[str, str], leftover: bytes = b"") -> None:
    """Complete the HTTP upgrade and run the WebSocket loop on this thread."""
    sender = _SocketSender(sock)
    conn_id = uuid.uuid4().hex
    registered = False
    try:
        key = headers.get("sec-websocket-key", "")
        version = headers.get("sec-websocket-version", "")
        upgrade = headers.get("upgrade", "").lower()
        connection_tokens = {part.strip().lower() for part in headers.get("connection", "").split(",")}
        try:
            accept = websocket_accept(key)
        except ValueError:
            sock.sendall(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            return
        if version != "13" or upgrade != "websocket" or "upgrade" not in connection_tokens:
            sock.sendall(b"HTTP/1.1 400 Bad Request\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
            return
        response = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
        ).encode("ascii")
        sock.sendall(response)

        registry = _install_registry_compatibility()
        instance = getattr(registry, "_ws_registry_instance", None)
        if instance is not None and hasattr(instance, "register_conn"):
            instance.register_conn(conn_id, sock, sender.send_text)
            registered = True

        _call_handler("on_connect", conn_id)
        fragments = bytearray()
        fragment_opcode: int | None = None
        last_activity = time.monotonic()
        next_ping = last_activity + PING_INTERVAL
        frame_sock = _BufferedSocket(sock, bytearray(leftover))
        sock.settimeout(DEAD_AFTER)

        while True:
            now = time.monotonic()
            if now - last_activity >= DEAD_AFTER:
                break
            if now >= next_ping:
                sender.frame(os.urandom(4), 0x9)
                next_ping = now + PING_INTERVAL
            if not frame_sock.buffer:
                readable, _, _ = select.select([sock], [], [], 1.0)
                if not readable:
                    continue
            try:
                # The persistent adapter preserves any bytes beyond this frame.
                fin, opcode, payload = read_frame(frame_sock)
            except socket.timeout:
                break
            except ConnectionError:
                break
            except WebSocketError as exc:
                _send_close(sender, exc.close_code, str(exc))
                break
            last_activity = time.monotonic()

            if opcode == 0x8:
                _send_close(sender, 1000)
                break
            if opcode == 0x9:
                sender.frame(payload, 0xA)
                continue
            if opcode == 0xA:
                continue
            if opcode == 0x2:
                _send_close(sender, 1003, "Binary frames are not supported")
                break
            if opcode == 0x0:
                if fragment_opcode is None:
                    _send_close(sender, 1002, "Unexpected continuation frame")
                    break
                fragments.extend(payload)
                if len(fragments) > MAX_MESSAGE_BYTES:
                    _send_close(sender, 1009, "Message too large")
                    break
                if not fin:
                    continue
                payload = bytes(fragments)
                opcode = fragment_opcode
                fragments.clear()
                fragment_opcode = None
            elif opcode in (0x1,):
                if fragment_opcode is not None:
                    _send_close(sender, 1002, "Interleaved fragmented message")
                    break
                if not fin:
                    fragment_opcode = opcode
                    fragments.extend(payload)
                    continue
            else:
                _send_close(sender, 1002, "Unsupported opcode")
                break

            if opcode == 0x1:
                try:
                    text = payload.decode("utf-8", "strict")
                except UnicodeDecodeError:
                    _send_close(sender, 1007, "Invalid UTF-8")
                    break
                # The server deliberately passes unparsed JSON text to C.
                user_id = None
                if instance is not None:
                    client = getattr(instance, "_by_conn", {}).get(conn_id)
                    if client is not None:
                        user_id = client.user_id
                _call_handler("handle_message", user_id, conn_id, text)
    except OSError:
        pass
    finally:
        if registered:
            try:
                instance = getattr(registry, "_ws_registry_instance", None)
                if instance is not None:
                    instance.unregister(conn_id)
            except Exception:
                pass
        _call_handler("on_disconnect", conn_id)
        try:
            sock.close()
        except OSError:
            pass


class _BufferedSocket:
    """Minimal recv adapter used to consume HTTP parser leftover bytes first."""
    def __init__(self, sock: socket.socket, initial: bytearray):
        self.sock = sock
        self.buffer = initial

    def recv(self, count: int) -> bytes:
        if self.buffer:
            part = bytes(self.buffer[:count])
            del self.buffer[:count]
            return part
        return self.sock.recv(count)
