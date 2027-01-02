"""Protocol tests for the fake VNC server used by browser screen tests."""

from __future__ import annotations

import socket
import struct
import time
import unittest

try:
    from .fake_vnc import FakeVncServer
except ImportError:  # unittest discover -s tests
    from fake_vnc import FakeVncServer


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    data = bytearray()
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise AssertionError("connection closed during VNC handshake")
        data.extend(chunk)
    return bytes(data)


def _wait_until(predicate, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("timed out waiting for fake VNC state")


class FakeVncServerTests(unittest.TestCase):
    def setUp(self):
        self.server = FakeVncServer(color=(12, 34, 56), port=0).start()
        self.addCleanup(self.server.stop)

    def _connect(self) -> socket.socket:
        sock = socket.create_connection((self.server.host, self.server.port), timeout=3.0)
        self.addCleanup(sock.close)
        version = _recv_exact(sock, 12)
        self.assertEqual(version, b"RFB 003.008\n")
        sock.sendall(b"RFB 003.008\n")
        self.assertEqual(_recv_exact(sock, 2), bytes((1, 1)))
        sock.sendall(b"\x01")
        self.assertEqual(struct.unpack(">I", _recv_exact(sock, 4))[0], 0)
        sock.sendall(b"\x01")  # shared flag
        width, height = struct.unpack(">HH", _recv_exact(sock, 4))
        self.assertEqual((width, height), (self.server.width, self.server.height))
        pixel_format = _recv_exact(sock, 16)
        self.assertEqual(pixel_format[0], 32)
        self.assertEqual(pixel_format[1], 24)
        name_length = struct.unpack(">I", _recv_exact(sock, 4))[0]
        name = _recv_exact(sock, name_length).decode("utf-8")
        self.assertEqual(name, "MacRunner test display")
        return sock

    def test_handshake_framebuffer_and_input(self):
        sock = self._connect()
        _wait_until(lambda: self.server.snapshot()["handshakes"] == 1)

        pixel_format = struct.pack(">BBBBHHHBBB3x", 32, 24, 0, 1, 255, 255, 255, 0, 8, 16)
        sock.sendall(b"\x00\x00\x00\x00" + pixel_format)
        sock.sendall(struct.pack(">BBH", 2, 0, 1) + struct.pack(">i", 0))
        sock.sendall(struct.pack(">BBHHHH", 3, 0, 0, 0, self.server.width, self.server.height))

        header = _recv_exact(sock, 4)
        self.assertEqual(header[:1], b"\x00")
        self.assertEqual(struct.unpack(">H", header[2:4])[0], 1)
        rect = _recv_exact(sock, 12)
        self.assertEqual(struct.unpack(">HHHH", rect[:8]), (0, 0, self.server.width, self.server.height))
        self.assertEqual(struct.unpack(">i", rect[8:12])[0], 0)
        pixels = _recv_exact(sock, self.server.width * self.server.height * 4)
        self.assertEqual(pixels[:4], bytes((12, 34, 56, 0)))

        sock.sendall(struct.pack(">BBxxI", 4, 1, ord("a")))
        sock.sendall(struct.pack(">BBxxI", 4, 0, ord("a")))
        sock.sendall(struct.pack(">BBHH", 5, 1, 12, 34))

        def received_input():
            snapshot = self.server.snapshot()
            return len(snapshot["keys"]) == 2 and snapshot["pointers"] == [(1, 12, 34)]

        _wait_until(received_input)
        snapshot = self.server.snapshot()
        self.assertEqual(snapshot["updates"], 1)
        self.assertEqual(snapshot["keys"], [(ord("a"), True), (ord("a"), False)])
        self.assertEqual(snapshot["pointers"], [(1, 12, 34)])
        self.assertEqual(snapshot["active_connections"], 1)

        sock.close()
        _wait_until(lambda: self.server.snapshot()["active_connections"] == 0)

    def test_client_cut_text_records_clipboard_payloads(self):
        sock = self._connect()
        _wait_until(lambda: self.server.snapshot()["handshakes"] == 1)

        text = b"sw_vers && echo 'secret'"
        sock.sendall(struct.pack(">B3xI", 6, len(text)) + text)

        _wait_until(lambda: self.server.snapshot()["clipboard"] == [text.decode("latin-1")])
        sock.close()
        _wait_until(lambda: self.server.snapshot()["active_connections"] == 0)

    def test_server_cut_text_sends_clipboard_to_connected_client(self):
        sock = self._connect()
        _wait_until(lambda: self.server.snapshot()["handshakes"] == 1)

        self.assertEqual(self.server.send_clipboard("echo café"), 1)
        header = _recv_exact(sock, 8)
        self.assertEqual(header[0], 3)
        length = struct.unpack(">I", header[4:8])[0]
        self.assertEqual(_recv_exact(sock, length).decode("latin-1"), "echo café")
        self.assertEqual(self.server.snapshot()["sent_clipboard"], ["echo café"])
        sock.close()
        _wait_until(lambda: self.server.snapshot()["active_connections"] == 0)

    def test_server_accepts_a_new_connection_and_bad_client_closes_cleanly(self):
        bad = socket.create_connection((self.server.host, self.server.port), timeout=3.0)
        self.addCleanup(bad.close)
        _recv_exact(bad, 12)
        bad.close()
        _wait_until(lambda: self.server.snapshot()["closed_connections"] >= 1)

        first = self._connect()
        _wait_until(lambda: self.server.snapshot()["handshakes"] == 1)
        first.close()
        _wait_until(lambda: self.server.snapshot()["active_connections"] == 0)

        second = self._connect()
        _wait_until(lambda: self.server.snapshot()["handshakes"] == 2)
        self.assertEqual(self.server.snapshot()["connections"], 3)
        second.close()
        _wait_until(lambda: self.server.snapshot()["active_connections"] == 0)


if __name__ == "__main__":
    unittest.main()
