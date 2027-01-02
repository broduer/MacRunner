"""SSH tunnel for remote Mac screen sharing.

Remote mode opens a local loopback port and forwards it to the Mac's VNC
service through the existing SSH login. VNC traffic then stays inside SSH.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from .remote import MacHost, RemoteError, find_ssh_tool, friendly_ssh_error
from .util import AppError, truncate

LOG_LIMIT = 900
DEFAULT_FAIL_CACHE = 30.0
DEFAULT_START_TIMEOUT = 8.0


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _creation_flags() -> int:
    if os.name == "nt":
        return getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return 0


class VncTunnel:
    """Keep one SSH local port forward alive for the remote Mac display."""

    def __init__(
        self,
        data_dir: Path,
        *,
        ssh_finder: Callable[[str], str | None] = find_ssh_tool,
        popen: Callable[..., Any] | None = None,
        port_check: Callable[..., bool] | None = None,
        remote_check: Callable[..., bool] | None = None,
        free_port: Callable[[], int] | None = None,
        start_timeout: float = DEFAULT_START_TIMEOUT,
        fail_cache_seconds: float = DEFAULT_FAIL_CACHE,
    ):
        self.data_dir = Path(data_dir)
        self.tmp_dir = self.data_dir / "tmp"
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = self.tmp_dir / "vnc-tunnel.log"
        self._ssh_finder = ssh_finder
        self._popen = popen
        self._port_check = port_check
        self._remote_check = remote_check
        self._free_port = free_port
        self.start_timeout = max(0.2, float(start_timeout))
        self.fail_cache_seconds = max(0.0, float(fail_cache_seconds))
        self._lock = threading.RLock()
        self._proc: Any = None
        self._signature = ""
        self._local_port: int | None = None
        self._failed_signature = ""
        self._failed_at = 0.0
        self._failed_reason = ""
        self._log_handle: Any = None

    # ---- process helpers ------------------------------------------------

    def _port_open(self, host: str, port: int, timeout: float = 0.2) -> bool:
        if self._port_check is not None:
            return bool(self._port_check(host, port, timeout=timeout))
        from .util import port_open

        return bool(port_open(host, port, timeout=timeout))

    def _next_port(self) -> int:
        if self._free_port is not None:
            return int(self._free_port())
        return _pick_free_port()

    def _remote_ready(self, local_port: int) -> bool:
        """Check that the forwarded port reaches a real VNC server, not only SSH."""
        if self._remote_check is not None:
            return bool(self._remote_check("127.0.0.1", local_port))
        try:
            with socket.create_connection(("127.0.0.1", int(local_port)), timeout=2.0) as sock:
                sock.settimeout(2.0)
                banner = sock.recv(12)
        except OSError:
            return False
        return banner.startswith(b"RFB ")

    def _proc_alive(self) -> bool:
        proc = self._proc
        return bool(proc is not None and proc.poll() is None)

    def _close_log(self) -> None:
        handle = self._log_handle
        self._log_handle = None
        if handle is not None:
            try:
                handle.close()
            except OSError:
                pass

    def _stop_locked(self) -> None:
        proc = self._proc
        self._proc = None
        self._signature = ""
        self._local_port = None
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2.0)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        try:
                            proc.wait(timeout=2.0)
                        except subprocess.TimeoutExpired:
                            pass
            except OSError:
                pass
        self._close_log()

    def _read_log(self) -> str:
        try:
            text = self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        return truncate(" ".join(lines[-4:]), LOG_LIMIT)

    def _fail(self, signature: str, reason: str) -> tuple[None, str]:
        self._failed_signature = signature
        self._failed_at = time.monotonic()
        self._failed_reason = reason
        return None, reason

    # ---- public API -----------------------------------------------------

    def ensure(
        self,
        *,
        ssh_host: str,
        ssh_port: int,
        user: str,
        key_path: str = "",
        vnc_host: str = "127.0.0.1",
        vnc_port: int = 5900,
    ) -> tuple[int | None, str]:
        """Start or reuse the tunnel. Return (local_port, error_reason)."""
        try:
            host_port = int(ssh_port)
            remote_port = int(vnc_port)
        except (TypeError, ValueError):
            return None, "The SSH or VNC port is not a valid number."
        host = MacHost(
            host=ssh_host,
            port=host_port,
            user=user,
            key_path=key_path,
            tmp_dir=self.tmp_dir,
        )
        ssh_path = self._ssh_finder("ssh") or host.ssh_path
        host.ssh_path = ssh_path
        try:
            host.validate()
        except RemoteError as exc:
            return None, exc.message
        if not ssh_path:
            return None, "The OpenSSH client (ssh) was not found. Install the Windows OpenSSH Client optional feature, then try again."
        forward_host = str(vnc_host or "127.0.0.1").strip() or "127.0.0.1"
        if not 1 <= remote_port <= 65535:
            return None, "The VNC port must be between 1 and 65535."

        signature = json.dumps(
            {
                "ssh_host": host.host,
                "ssh_port": host.port,
                "user": host.user,
                "key": str(Path(host.key_path).expanduser()) if host.key_path else "",
                "vnc_host": forward_host,
                "vnc_port": remote_port,
            },
            sort_keys=True,
        )
        with self._lock:
            if self._signature == signature and self._proc_alive():
                local_port = self._local_port
                if (
                    local_port is not None
                    and self._port_open("127.0.0.1", local_port, timeout=0.25)
                    and self._remote_ready(local_port)
                ):
                    return local_port, ""
            # Always stop an old process before starting another one, even when
            # the SSH options did not change but the previous tunnel is unusable.
            self._stop_locked()
            if (
                self._failed_signature == signature
                and self.fail_cache_seconds > 0
                and (time.monotonic() - self._failed_at) < self.fail_cache_seconds
            ):
                return None, self._failed_reason

            local_port = self._next_port()
            if not 1 <= local_port <= 65535:
                return self._fail(signature, "MacRunner could not reserve a local port for the screen tunnel.")
            args = [
                ssh_path,
                "-N",
                "-T",
                "-p",
                str(host.port),
                *host._common_opts(),
                "-o",
                "ExitOnForwardFailure=yes",
                "-L",
                f"127.0.0.1:{local_port}:{forward_host}:{remote_port}",
                host.destination,
            ]
            popen = self._popen or subprocess.Popen
            try:
                self.tmp_dir.mkdir(parents=True, exist_ok=True)
                handle = self.log_path.open("wb")
                try:
                    proc = popen(
                        args,
                        stdin=subprocess.DEVNULL,
                        stdout=subprocess.DEVNULL,
                        stderr=handle,
                        creationflags=_creation_flags(),
                    )
                finally:
                    handle.close()
            except (OSError, ValueError) as exc:
                return self._fail(signature, f"MacRunner could not start the SSH screen tunnel: {exc}")
            self._proc = proc
            self._signature = signature
            self._local_port = local_port
            self._failed_signature = ""
            self._failed_reason = ""
            if self._port_open("127.0.0.1", local_port, timeout=0.25) and self._remote_ready(local_port):
                return local_port, ""

            deadline = time.monotonic() + self.start_timeout
            local_ready = False
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    text = self._read_log()
                    reason = friendly_ssh_error(text, host.host, host.port) if text else (
                        f"SSH could not open the display tunnel (exit code {proc.returncode}). Check the Mac connection and try again."
                    )
                    self._stop_locked()
                    return self._fail(signature, reason)
                if self._port_open("127.0.0.1", local_port, timeout=0.25):
                    local_ready = True
                    if self._remote_ready(local_port):
                        return local_port, ""
                time.sleep(0.1)

            self._stop_locked()
            if local_ready:
                return self._fail(
                    signature,
                    "The SSH tunnel opened, but Screen Sharing did not answer on the Mac. Turn on Screen Sharing and check the VNC host and port.",
                )
            return self._fail(
                signature,
                "The SSH screen tunnel did not open in time. Check that Remote Login is on and that the Mac can reach its Screen Sharing port.",
            )

    def status(self) -> dict[str, Any]:
        with self._lock:
            alive = self._proc_alive()
            return {
                "running": alive,
                "local_port": self._local_port if alive else None,
                "running_process": alive,
            }

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()
            self._failed_signature = ""
            self._failed_at = 0.0
            self._failed_reason = ""

    close = stop
