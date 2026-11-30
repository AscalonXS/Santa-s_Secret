
import base64
import os
import socket
import struct
import hashlib
import sys


HOST = "127.0.0.1"
PORT = 8080
PATH = "/ws"
TIMEOUT = 5


class WebSocketTestClient:
    def __init__(self, host=HOST, port=PORT, path=PATH, timeout=TIMEOUT):
        self.host = host
        self.port = port
        self.path = path
        self.timeout = timeout
        self.sock = None

    def connect(self):
        self.sock = socket.create_connection(
            (self.host, self.port),
            timeout=self.timeout
        )
        self.sock.settimeout(self.timeout)

        key = base64.b64encode(os.urandom(16)).decode()

        request = (
            f"GET {self.path} HTTP/1.1\r\n"
            f"Host: {self.host}:{self.port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "\r\n"
        )

        self.sock.sendall(request.encode())

        response = self._read_http_headers()

        expected_accept = base64.b64encode(
            hashlib.sha1(
                (key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()
            ).digest()
        ).decode()

        if "101 Switching Protocols" not in response:
            raise ConnectionError(
                f"WebSocket handshake failed:\n{response}"
            )

        if expected_accept not in response:
            raise ConnectionError(
                "Invalid Sec-WebSocket-Accept header."
            )

        print("[+] WebSocket handshake successful.")

    def _read_http_headers(self):
        data = b""

        while b"\r\n\r\n" not in data:
            try:
                chunk = self.sock.recv(4096)
            except socket.timeout:
                raise TimeoutError(
                    "Timed out while waiting for HTTP handshake response."
                )

            if not chunk:
                raise ConnectionError(
                    "Server closed connection during handshake."
                )

            data += chunk

        return data.decode("latin-1")

    def send_frame(self, message):
        payload = message.encode("utf-8")
        mask = os.urandom(4)

        header = bytearray()
        header.append(0x81)  # FIN + text frame

        length = len(payload)

        if length <= 125:
            header.append(0x80 | length)
        elif length <= 65535:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))

        masked_payload = bytes(
            byte ^ mask[i % 4]
            for i, byte in enumerate(payload)
        )

        self.sock.sendall(bytes(header) + mask + masked_payload)
        print(f"[>] Sent: {message}")

    def recv_frame(self):
        first_two = self._read_exact(2)

        first, second = first_two
        opcode = first & 0x0F
        masked = bool(second & 0x80)
        length = second & 0x7F

        if length == 126:
            length = struct.unpack("!H", self._read_exact(2))[0]
        elif length == 127:
            length = struct.unpack("!Q", self._read_exact(8))[0]

        mask = self._read_exact(4) if masked else None
        payload = self._read_exact(length)

        if masked:
            payload = bytes(
                byte ^ mask[i % 4]
                for i, byte in enumerate(payload)
            )

        if opcode == 0x8:
            print("[<] Server sent a close frame.")
            return None

        if opcode == 0x9:
            print("[<] Server sent a ping frame.")
            self._send_control_frame(0xA, payload)
            print("[>] Sent pong.")
            return self.recv_frame()

        if opcode == 0xA:
            print("[<] Server sent a pong frame.")
            return payload

        if opcode == 0x1:
            message = payload.decode("utf-8")
            print(f"[<] Received: {message}")
            return message

        if opcode == 0x2:
            print("[!] Received unexpected binary frame.")
            return payload

        print(f"[!] Received frame with opcode: {opcode}")
        return payload

    def _send_control_frame(self, opcode, payload=b""):
        mask = os.urandom(4)
        masked_payload = bytes(
            byte ^ mask[i % 4]
            for i, byte in enumerate(payload)
        )

        frame = bytes([0x80 | opcode, 0x80 | len(payload)])
        self.sock.sendall(frame + mask + masked_payload)

    def _read_exact(self, size):
        data = bytearray()

        while len(data) < size:
            try:
                chunk = self.sock.recv(size - len(data))
            except socket.timeout:
                raise TimeoutError(
                    f"Timed out waiting for frame data: "
                    f"received {len(data)}/{size} bytes."
                )

            if not chunk:
                raise ConnectionError(
                    f"Connection closed while reading frame: "
                    f"received {len(data)}/{size} bytes."
                )

            data.extend(chunk)

        return bytes(data)

    def close(self):
        if self.sock:
            try:
                self.sock.close()
            finally:
                self.sock = None


if __name__ == "__main__":
    client = WebSocketTestClient()

    try:
        client.connect()

        # Send a message first. A WebSocket server is not required
        # to send an initial message immediately after connecting.
        client.send_frame('{"type":"PING"}')

        try:
            client.recv_frame()
        except TimeoutError as error:
            print(f"[TIMEOUT] {error}")
            print(
                "[INFO] The handshake succeeded, but the server "
                "did not send a frame within the timeout."
            )

    except (ConnectionError, OSError) as error:
        print(f"[ERROR] {error}")
        sys.exit(1)

    finally:
        client.close()
