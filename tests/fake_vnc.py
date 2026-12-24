"""Small fake VNC (RFB 3.8) server for screen and browser tests.

The server speaks enough RFB for noVNC to connect, receive one raw
framebuffer image, and send keyboard and mouse input. It is for local tests
only and binds to 127.0.0.1.
"""

from __future__ import annotations

import socket
import struct
import threading
from typing import Any


def _recv_exact(conn: socket.socket, size: int, stop: threading.Event) -> bytes | None:
    data = bytearray()
    while len(data) < size:
        if stop.is_set():
            return None
        try:
            chunk = conn.recv(size - len(data))
        except socket.timeout:
            continue
        except OSError:
            return None
        if not chunk:
            return None
        data.extend(chunk)
    return bytes(data)


class FakeVncServer:
    """A minimal RFB server that sends a solid color frame and records input."""

    def __init__(
        self,
        *,
        width: int = 64,
        height: int = 48,
        color: tuple[int, int, int] = (220, 60, 70),
        name: str = "MacRunner test display",
        host: str = "127.0.0.1",
        port: int = 0,
        port_range: tuple[int, int] | None = None,
    ):
        self.host = host
        self.width = int(width)
        self.height = int(height)
        self.color = tuple(int(value) for value in color)
        self.name = name
        self.port = int(port)
        self._port_range = port_range
        self._listener: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self._client_threads: list[threading.Thread] = []
        self._clients: list[socket.socket] = []
        self._stop = threading.Event()
        self._lock = threading.RLock()
        self._send_lock = threading.Lock()
        self.connections = 0
        self.active_connections = 0
        self.closed_connections = 0
        self.handshakes = 0
        self.updates = 0
        self.keys: list[tuple[int, bool]] = []
        self.pointers: list[tuple[int, int, int]] = []
        self.clipboard: list[str] = []
        self.sent_clipboard: list[str] = []

    # ---- lifecycle ------------------------------------------------------

    def start(self) -> "FakeVncServer":
        self._stop.clear()
        listener = self._bind()
        listener.listen(8)
        listener.settimeout(0.2)
        self._listener = listener
        self._accept_thread = threading.Thread(
            target=self._accept_loop,
            name="fake-vnc-accept",
            daemon=True,
        )
        self._accept_thread.start()
        return self

    def _bind(self) -> socket.socket:
        if self.port or self._port_range is None:
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((self.host, self.port))
            self.port = sock.getsockname()[1]
            return sock
        low, high = self._port_range
        last_error: OSError | None = None
        for port in range(int(low), int(high) + 1):
            sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((self.host, port))
                self.port = sock.getsockname()[1]
                return sock
            except OSError as exc:
                last_error = exc
                sock.close()
        raise OSError(f"No free VNC test port in range {low}-{high}.") from last_error

    def stop(self) -> None:
        self._stop.set()
        listener = self._listener
        if listener is not None:
            try:
                listener.close()
            except OSError:
                pass
        with self._lock:
            clients = list(self._clients)
            threads = list(self._client_threads)
        for conn in clients:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                conn.close()
            except OSError:
                pass
        if self._accept_thread is not None:
            self._accept_thread.join(timeout=2.0)
        for thread in threads:
            thread.join(timeout=2.0)
        self._listener = None
        self._accept_thread = None

    # ---- accept and client handling ------------------------------------

    def _accept_loop(self) -> None:
        while not self._stop.is_set():
            listener = self._listener
            if listener is None:
                break
            try:
                conn, _address = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            conn.settimeout(0.2)
            with self._lock:
                self.connections += 1
                self.active_connections += 1
                self._clients.append(conn)
            thread = threading.Thread(
                target=self._serve_client,
                args=(conn,),
                name="fake-vnc-client",
                daemon=True,
            )
            with self._lock:
                self._client_threads.append(thread)
            thread.start()

    def _serve_client(self, conn: socket.socket) -> None:
        try:
            self._session(conn)
        finally:
            with self._lock:
                self.active_connections = max(0, self.active_connections - 1)
                self.closed_connections += 1
                if conn in self._clients:
                    self._clients.remove(conn)
            try:
                conn.close()
            except OSError:
                pass

    def _send(self, conn: socket.socket, data: bytes) -> bool:
        try:
            with self._send_lock:
                conn.sendall(data)
            return True
        except OSError:
            return False

    def send_clipboard(self, text: str) -> int:
        """Send a standard ServerCutText message to each connected client."""
        data = text.encode("latin-1", "replace")
        message = struct.pack(">B3xI", 3, len(data)) + data
        with self._lock:
            clients = list(self._clients)
            self.sent_clipboard.append(text)
        sent = 0
        for conn in clients:
            if self._send(conn, message):
                sent += 1
        return sent

    def _session(self, conn: socket.socket) -> None:
        stop = self._stop
        if not self._send(conn, b"RFB 003.008\n"):
            return
        version = _recv_exact(conn, 12, stop)
        if not version or not version.startswith(b"RFB "):
            return
        # Security types: one entry, type 1 (no authentication).
        if not self._send(conn, bytes((1, 1))):
            return
        selected = _recv_exact(conn, 1, stop)
        if not selected or selected[0] != 1:
            return
        if not self._send(conn, struct.pack(">I", 0)):
            return
        if _recv_exact(conn, 1, stop) is None:
            return

        init = struct.pack(
            ">HHBBBBHHHBBB3x",
            self.width,
            self.height,
            32,  # bits per pixel
            24,  # depth
            0,  # little-endian
            1,  # true color
            255,
            255,
            255,
            0,
            8,
            16,
        )
        name = self.name.encode("utf-8")
        if not self._send(conn, init + struct.pack(">I", len(name)) + name):
            return
        with self._lock:
            self.handshakes += 1

        sent_frame = False
        while not stop.is_set():
            raw_type = _recv_exact(conn, 1, stop)
            if raw_type is None:
                break
            message_type = raw_type[0]
            if message_type == 0:  # SetPixelFormat
                if _recv_exact(conn, 19, stop) is None:
                    break
            elif message_type == 2:  # SetEncodings
                header = _recv_exact(conn, 3, stop)
                if header is None:
                    break
                count = struct.unpack(">H", header[1:3])[0]
                if count and _recv_exact(conn, count * 4, stop) is None:
                    break
            elif message_type == 3:  # FramebufferUpdateRequest
                if _recv_exact(conn, 9, stop) is None:
                    break
                if not sent_frame:
                    sent_frame = self._send(conn, self._framebuffer_update())
                    if not sent_frame:
                        break
                    with self._lock:
                        self.updates += 1
            elif message_type == 4:  # KeyEvent
                body = _recv_exact(conn, 7, stop)
                if body is None:
                    break
                down = bool(body[0])
                keysym = struct.unpack(">I", body[3:7])[0]
                with self._lock:
                    self.keys.append((keysym, down))
            elif message_type == 5:  # PointerEvent
                body = _recv_exact(conn, 5, stop)
                if body is None:
                    break
                buttons = body[0]
                x, y = struct.unpack(">HH", body[1:5])
                with self._lock:
                    self.pointers.append((buttons, x, y))
            elif message_type == 6:  # ClientCutText
                header = _recv_exact(conn, 7, stop)
                if header is None:
                    break
                length = struct.unpack(">I", header[3:7])[0]
                payload = _recv_exact(conn, length, stop) if length else b""
                if payload is None:
                    break
                with self._lock:
                    self.clipboard.append(payload.decode("latin-1"))
            else:
                break

    def _framebuffer_update(self) -> bytes:
        red, green, blue = self.color
        pixel = bytes((red & 0xFF, green & 0xFF, blue & 0xFF, 0))
        data = pixel * (self.width * self.height)
        header = struct.pack(">BxH", 0, 1)
        rect = struct.pack(">HHHH", 0, 0, self.width, self.height)
        encoding = struct.pack(">i", 0)  # raw
        return header + rect + encoding + data

    # ---- test helpers ---------------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return {
                "port": self.port,
                "connections": self.connections,
                "active_connections": self.active_connections,
                "closed_connections": self.closed_connections,
                "handshakes": self.handshakes,
                "updates": self.updates,
                "keys": list(self.keys),
                "pointers": list(self.pointers),
                "clipboard": list(self.clipboard),
                "sent_clipboard": list(self.sent_clipboard),
            }
