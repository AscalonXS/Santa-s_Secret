import base64
import socket
import unittest

from ws_protocol import encode_frame, read_frame, websocket_accept, WebSocketError

class WebSocketProtocolTests(unittest.TestCase):
    def test_rfc_accept_example(self):
        self.assertEqual(websocket_accept("dGhlIHNhbXBsZSBub25jZQ=="),
                         "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")

    def test_reject_invalid_key(self):
        with self.assertRaises(ValueError):
            websocket_accept("not-base64")

    def test_server_text_frame(self):
        self.assertEqual(encode_frame("hi"), b"\x81\x02hi")

    def test_reads_masked_client_frame(self):
        left, right = socket.socketpair()
        try:
            mask = b"abcd"
            raw = b"hello"
            masked = bytes(value ^ mask[i % 4] for i, value in enumerate(raw))
            left.sendall(bytes((0x81, 0x80 | len(raw))) + mask + masked)
            self.assertEqual(read_frame(right), (True, 0x1, raw))
        finally:
            left.close(); right.close()

    def test_rejects_unmasked_client_frame(self):
        left, right = socket.socketpair()
        try:
            left.sendall(b"\x81\x01x")
            with self.assertRaises(WebSocketError):
                read_frame(right)
        finally:
            left.close(); right.close()

if __name__ == "__main__":
    unittest.main()
