"""Protocol tests for the VNC WebSocket bridge close handshake."""

from __future__ import annotations

import socket
import struct
import threading
import time
import unittest

from macrunner.websocket import bridge_websocket


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    data = bytearray()
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            raise EOFError("socket closed before the frame was complete")
        data.extend(chunk)
    return bytes(data)


def _recv_frame(sock: socket.socket, timeout: float = 2.0) -> tuple[int, bytes]:
    sock.settimeout(timeout)
    first = _recv_exact(sock, 2)
    opcode = first[0] & 0x0F
    length = first[1] & 0x7F
    if length == 126:
        length = struct.unpack(">H", _recv_exact(sock, 2))[0]
    elif length == 127:
        length = struct.unpack(">Q", _recv_exact(sock, 8))[0]
    payload = _recv_exact(sock, length) if length else b""
    return opcode, payload


def _masked_frame(opcode: int, payload: bytes, mask: bytes = b"\x01\x02\x03\x04") -> bytes:
    header = bytearray([0x80 | opcode])
    length = len(payload)
    if length < 126:
        header.append(0x80 | length)
    elif length < 65536:
        header.append(0x80 | 126)
        header.extend(struct.pack(">H", length))
    else:
        header.append(0x80 | 127)
        header.extend(struct.pack(">Q", length))
    header.extend(mask)
    masked = bytes(byte ^ mask[index & 3] for index, byte in enumerate(payload))
    return bytes(header) + masked


class BridgeCloseTests(unittest.TestCase):
    def setUp(self):
        self.ws_server, self.ws_client = socket.socketpair()
        self.upstream_bridge, self.upstream_server = socket.socketpair()
        self.rfile = self.ws_server.makefile("rb")
        self.addCleanup(self._close_sockets)
        self.done = threading.Event()
        self.thread = threading.Thread(target=self._run_bridge, daemon=True)

    def _run_bridge(self) -> None:
        try:
            bridge_websocket(self.ws_server, self.rfile, self.upstream_bridge)
        finally:
            self.done.set()

    def _close_sockets(self) -> None:
        for sock in (self.ws_client, self.ws_server, self.upstream_server, self.upstream_bridge):
            try:
                sock.close()
            except OSError:
                pass
        try:
            self.rfile.close()
        except OSError:
            pass

    def _assert_no_more_frames(self) -> None:
        self.ws_client.settimeout(0.25)
        with self.assertRaises((TimeoutError, socket.timeout)):
            self.ws_client.recv(16)

    def test_client_close_sends_one_close_frame(self):
        self.thread.start()
        close_payload = struct.pack(">H", 1000)
        self.ws_client.sendall(_masked_frame(0x8, close_payload))

        self.assertEqual(_recv_frame(self.ws_client), (0x8, close_payload))
        self.assertTrue(self.done.wait(2.0), "bridge did not end after the client close")
        self._assert_no_more_frames()

        self.upstream_server.settimeout(2.0)
        self.assertEqual(self.upstream_server.recv(16), b"")

    def test_upstream_close_sends_one_close_frame_and_ignores_the_client_reply(self):
        self.thread.start()
        self.upstream_server.close()

        self.assertEqual(_recv_frame(self.ws_client), (0x8, struct.pack(">H", 1000)))
        self.ws_client.sendall(_masked_frame(0x8, struct.pack(">H", 1000)))
        self.assertTrue(self.done.wait(2.0), "bridge did not end after the upstream close")
        time.sleep(0.1)
        self._assert_no_more_frames()


if __name__ == "__main__":
    unittest.main()
