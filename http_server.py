from __future__ import annotations
from pathlib import Path
import socket
from urllib.parse import unquote

try:
    from server.ws_protocol import handle_upgrade
except ImportError:
    try:
        from ws_protocol import handle_upgrade
    except ImportError:
        handle_upgrade = None

MAX_HEADER_BYTES = 16384 # http header limits
RECV_CHUNK_SIZE= 4096 # reading from TCP 4 Kb
BASE_DIR = Path(__file__).resolve().parent
CLIENT_DIR = (BASE_DIR / "frontend").resolve()
CRYPTO_FILE = (BASE_DIR / "client" / "crypto.js").resolve()

CONTENT_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8", 
    ".css": "text/css; charset=utf-8",  
    ".js": "application/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".ico": "image/x-icon",
}


class HeaderTooLargeError(Exception):
    '''Raised when incoming HTTP headers exceed MAX_HEADER_BYTES'''

    # reads headers and returns (head_bytes, leftover)
def _read_http_head(sock: socket.socket) -> tuple[bytes, bytes]:
    buffer = bytearray()
    while b"\r\n\r\n" not in buffer:
        chunk = sock.recv(RECV_CHUNK_SIZE)
        if not chunk:
             break
        buffer.extend(chunk)
        if len(buffer) > MAX_HEADER_BYTES:
            raise HeaderTooLargeError("HTTP headers exceed 16384 bytes")
    sep_index = buffer.find (b"\r\n\r\n")
    if sep_index == -1:
        return bytes(buffer), b""
    head_bytes = bytes(buffer[:sep_index])
    leftover = bytes(buffer[sep_index + 4:])
    return head_bytes, leftover
    
def _parse_http_request(head_bytes: bytes) -> tuple[str, str, str, dict[str, str]]:
    text = head_bytes.decode("iso-8859-1")
    lines = text.split("\r\n")
    if not lines or not lines[0].strip():
        raise ValueError("Empty HTTP request line")
    parts = lines[0].split(" ")
    if len(parts) != 3:
        raise ValueError("Malformed HTTP request line")
    method, raw_target, version = parts[0].upper(), parts[1], parts[2].upper()
    if not version.startswith("HTTP/1."):
        raise ValueError("Unsupported HTTP version")
    path_only = raw_target.split("?", 1)[0]
    headers: dict[str, str] = {}
    for line in lines[1:]:
        if not line:
            continue
        if ":" not in line:
            raise ValueError("Malformed HTTP header")
        name, value = line.split(":", 1)
        clean_name = name.strip().lower()
        clean_value = value.strip()

        # if duplicated header
        if clean_name in headers:
            headers[clean_name] = f"{headers[clean_name]}, {clean_value}"
        else:
            headers[clean_name] = clean_value

    if version == 'HTTP/1.1' and "host" not in headers:
        raise ValueError("Missing Host header in HTTP/1.1")
    return method, path_only, version, headers
        
def _send_http_response(
    sock: socket.socket,
    status_code: int, 
    reason: str,
    body: bytes,
    content_type: str = "text/plain; charset=utf-8",
    include_body: bool = True,
    extra_headers: dict[str, str] | None = None,
    ) -> None:
    response_headers: dict[str, str] = {
        "Content-Type": content_type,
        "Content-Length": str(len(body)),
         "Connection": "close"
    }
    if extra_headers:
        response_headers.update(extra_headers)
    lines = [f"HTTP/1.1 {status_code} {reason}"]
    for k, v in response_headers.items():
        lines.append(f"{k}: {v}")
    raw_response = ("\r\n".join(lines) + "\r\n\r\n").encode("iso-8859-1")
    sock.sendall(raw_response)
    if include_body and body:
        sock.sendall(body)

    # Helper for error handling 
def _send_error(sock: socket.socket, code: int, reason: str, include_body: bool = True) -> None:
    message = f"{code} {reason}\n".encode("utf-8")
    _send_http_response(sock, code, reason, message, include_body = include_body)

# URL-path -> file, restriction to go out of client/, returnes file or 404
def _resolve_static_file(url_path: str) -> Path | None:
    decoded = unquote(url_path)
    if "\x00" in decoded:
        return None
    if decoded == "/":
        rel_path = Path("index.html")
    else:
        if not decoded.startswith("/"):
            return None
        stripped = decoded.lstrip("/")
        if not stripped or stripped.endswith("/"):
            return None
        rel_path = Path(stripped)
    if ".." in rel_path.parts:
        return None
    if decoded == "/crypto.js":
        return CRYPTO_FILE if CRYPTO_FILE.is_file() else None
    target = (CLIENT_DIR / rel_path).resolve()
    if target == CLIENT_DIR or CLIENT_DIR not in target.parents:
        return None
    if not target.is_file():
        return None
    return target
    
# static file or 404
def _serve_static(sock: socket.socket, url_path: str, include_body: bool) -> None:
    file_path = _resolve_static_file(url_path)
    if file_path is None:
        _send_error(sock, 404, "Not Found", include_body = include_body)
        return
    content = file_path.read_bytes()
    ext = file_path.suffix.lower()
    content_type = CONTENT_TYPES.get(ext, "application/octet-stream")
    extra: dict[str, str] | None = None
    if ext == ".html":
        extra= {
            "Content-Security-Policy": "default-src 'self'; connect-src 'self' ws: wss:; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; font-src 'self' https://fonts.gstatic.com data:; img-src 'self' data:"
        }      
    _send_http_response(
        sock,
        200, 
        "OK",
        content, 
        content_type = content_type,
        include_body = include_body,
        extra_headers = extra
    )  

def _is_websocket_upgrade(path: str, headers: dict[str, str]) -> bool:
    if path != "/ws":
        return False
    upgrade_val = headers.get("upgrade", "").lower()
    connection_val = headers.get("connection", "").lower()
    has_upgrade = "websocket" in [item.strip() for item in upgrade_val.split(",")]
    has_connection_upgrade = "upgrade" in [item.strip() for item in connection_val.split(",")]
    return has_upgrade and has_connection_upgrade
    
def handle_client(sock: socket.socket, addr: tuple[str, int] | None = None) -> None:
    handed_off = False
    try:
        try:
            head_bytes, leftover = _read_http_head(sock)
            method, path, _version, headers = _parse_http_request(head_bytes)
        except HeaderTooLargeError:
            _send_error(sock, 431, "Request Header Fields Too Large")
            return
        except ValueError:
            _send_error(sock, 400, "Bad Request")
            return
        if _is_websocket_upgrade(path, headers):
            if method != "GET":
                _send_error(sock, 405, "Method Not Allowed")
                return 
            if handle_upgrade is None:
                _send_error(sock, 501, "Not Implemented")
                return 
            handed_off = True
            try:
                handle_upgrade(sock, headers, leftover)
            except Exception:
                try:
                    sock.close()
                except OSError:
                    pass
            return
        if method not in ("GET", "HEAD"):
            _send_error(sock, 405, "Method Not Allowed")
            return 
            
        _serve_static(sock, path, include_body = (method == "GET"))
    except OSError:
        pass
    except Exception: 
        if not handed_off:
            try:
                _send_error(sock, 500, "Internal Server Error")
            except OSError:
                pass
    finally:
        if not handed_off:
            try: 
                sock.close()
            except OSError:
                pass