"""Windows power requests that keep the PC awake while MacRunner is busy."""

from __future__ import annotations

import argparse
import ctypes
import logging
import os
import subprocess
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .util import is_windows

LOG = logging.getLogger("macrunner.power")
POWER_REQUEST_SYSTEM_REQUIRED = 1
POWER_REQUEST_CONTEXT_VERSION = 0
POWER_REQUEST_CONTEXT_SIMPLE_STRING = 1
SYNCHRONIZE = 0x00100000
INFINITE = 0xFFFFFFFF

SETUP_REASON = "MacRunner is preparing the macOS VM"
BACKUP_REASON = "MacRunner is backing up the macOS VM disk"
RESTORE_REASON = "MacRunner is restoring the macOS VM disk"
VM_REASON = "MacRunner macOS VM is running"

WATCHERS: list[subprocess.Popen[Any]] = []
_WATCHERS_LOCK = threading.Lock()


def _try_lock_file(path: Path) -> Any | None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        handle = os.fdopen(fd, "r+b", buffering=0)
    except BaseException:
        os.close(fd)
        raise
    try:
        if os.fstat(handle.fileno()).st_size == 0:
            try:
                handle.seek(0)
                handle.write(b"\n")
            except OSError:
                pass
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return handle
    except OSError:
        try:
            handle.close()
        except OSError:
            pass
        return None


def _release_lock_file(handle: Any | None) -> None:
    if handle is None:
        return
    try:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
    finally:
        try:
            handle.close()
        except OSError:
            pass


class _NoopBackend:
    def acquire(self, reason: str) -> Any:
        return True

    def release(self, handle: Any) -> None:
        return None


_WIN_API: _WindowsApi | None = None
_WIN_API_LOCK = threading.Lock()


class _WindowsApi:
    def __init__(self) -> None:
        from ctypes import wintypes

        class _ReasonUnion(ctypes.Union):
            _fields_ = [("SimpleReasonString", wintypes.LPWSTR)]

        class _ReasonContext(ctypes.Structure):
            _fields_ = [
                ("Version", wintypes.ULONG),
                ("Flags", wintypes.DWORD),
                ("Reason", _ReasonUnion),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.PowerCreateRequest.restype = wintypes.HANDLE
        kernel32.PowerCreateRequest.argtypes = [ctypes.POINTER(_ReasonContext)]
        kernel32.PowerSetRequest.restype = wintypes.BOOL
        kernel32.PowerSetRequest.argtypes = [wintypes.HANDLE, ctypes.c_int]
        kernel32.PowerClearRequest.restype = wintypes.BOOL
        kernel32.PowerClearRequest.argtypes = [wintypes.HANDLE, ctypes.c_int]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        self.kernel32 = kernel32
        self.reason_context = _ReasonContext
        self.invalid_handle = ctypes.c_void_p(-1).value


def _windows_api() -> _WindowsApi:
    global _WIN_API
    if _WIN_API is not None:
        return _WIN_API
    with _WIN_API_LOCK:
        if _WIN_API is None:
            _WIN_API = _WindowsApi()
        return _WIN_API


class _WindowsPowerBackend:
    def acquire(self, reason: str) -> Any:
        try:
            from ctypes import wintypes

            api = _windows_api()
            context = api.reason_context()
            context.Version = POWER_REQUEST_CONTEXT_VERSION
            context.Flags = POWER_REQUEST_CONTEXT_SIMPLE_STRING
            reason_buffer = ctypes.create_unicode_buffer(str(reason))
            context.Reason.SimpleReasonString = ctypes.cast(reason_buffer, wintypes.LPWSTR)
            handle = api.kernel32.PowerCreateRequest(ctypes.byref(context))
            if not handle or handle == api.invalid_handle:
                LOG.warning("Windows did not create a power request (error %s).", ctypes.get_last_error())
                return None
            if not api.kernel32.PowerSetRequest(handle, POWER_REQUEST_SYSTEM_REQUIRED):
                LOG.warning("Windows did not activate a power request (error %s).", ctypes.get_last_error())
                api.kernel32.CloseHandle(handle)
                return None
            return handle
        except Exception as exc:
            LOG.warning("MacRunner could not ask Windows to stay awake: %s", exc)
            return None

    def release(self, handle: Any) -> None:
        if not handle:
            return
        try:
            api = _windows_api()
            try:
                api.kernel32.PowerClearRequest(handle, POWER_REQUEST_SYSTEM_REQUIRED)
            finally:
                api.kernel32.CloseHandle(handle)
        except Exception as exc:
            LOG.warning("MacRunner could not release its Windows power request: %s", exc)


def _default_backend() -> Any:
    return _WindowsPowerBackend() if is_windows() else _NoopBackend()


class PowerRequest:
    """Reference-counted sleep blocker shared by setup, backup, and restore work."""

    def __init__(self, backend: Any = None):
        self._backend = backend if backend is not None else _default_backend()
        self._lock = threading.Lock()
        self._holders: dict[int, str] = {}
        self._next_token = 0
        self._handle: Any = None

    @property
    def active(self) -> bool:
        with self._lock:
            return bool(self._holders)

    def acquire(self, reason: str) -> int:
        with self._lock:
            self._next_token += 1
            token = self._next_token
            was_idle = not self._holders
            self._holders[token] = reason
            if was_idle:
                try:
                    self._handle = self._backend.acquire(reason)
                except Exception as exc:
                    LOG.warning("MacRunner could not hold a Windows power request: %s", exc)
                    self._handle = None
        return token

    def release(self, token: int) -> None:
        handle: Any = None
        with self._lock:
            if token not in self._holders:
                return
            del self._holders[token]
            if self._holders:
                return
            handle = self._handle
            self._handle = None
        if handle is not None:
            try:
                self._backend.release(handle)
            except Exception as exc:
                LOG.warning("MacRunner could not release its Windows power request: %s", exc)


_DEFAULT_REQUEST: PowerRequest | None = None
_DEFAULT_REQUEST_LOCK = threading.Lock()


def _request() -> PowerRequest:
    global _DEFAULT_REQUEST
    if _DEFAULT_REQUEST is None:
        with _DEFAULT_REQUEST_LOCK:
            if _DEFAULT_REQUEST is None:
                _DEFAULT_REQUEST = PowerRequest()
    return _DEFAULT_REQUEST


@contextmanager
def keep_awake(reason: str) -> Iterator[None]:
    request = _request()
    token = request.acquire(reason)
    try:
        yield
    finally:
        request.release(token)


def _open_process_for_wait(pid: int) -> tuple[Any, Any] | None:
    if not is_windows() or isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    api = _windows_api()
    handle = api.kernel32.OpenProcess(SYNCHRONIZE, False, pid)
    if not handle or handle == api.invalid_handle:
        return None
    return api.kernel32, handle


def watch_process_forever(
    pid: int,
    reason: str,
    *,
    backend: Any = None,
    lock_path: Path | str | None = None,
) -> int:
    """Hold a Windows power request until the given process exits."""
    if not is_windows():
        return 0
    lock_handle: Any = None
    if lock_path is not None:
        try:
            lock_handle = _try_lock_file(Path(lock_path))
        except OSError as exc:
            LOG.warning("MacRunner power watcher could not open its lock file: %s", exc)
            return 1
        if lock_handle is None:
            return 0
    kernel32: Any = None
    process_handle: Any = None
    request_backend: Any = backend
    request_handle: Any = None
    try:
        opened = _open_process_for_wait(pid)
        if opened is None:
            return 1
        kernel32, process_handle = opened
        if request_backend is None:
            request_backend = _default_backend()
        try:
            request_handle = request_backend.acquire(reason)
        except Exception as exc:
            LOG.warning("MacRunner could not hold a Windows power request: %s", exc)
            return 1
        if request_handle is None:
            return 1
        kernel32.WaitForSingleObject(process_handle, INFINITE)
        return 0
    except Exception as exc:
        LOG.warning("MacRunner power watcher stopped early: %s", exc)
        return 1
    finally:
        if request_handle is not None:
            try:
                request_backend.release(request_handle)
            except Exception as exc:
                LOG.warning("MacRunner could not release its Windows power request: %s", exc)
        if kernel32 is not None and process_handle is not None:
            try:
                kernel32.CloseHandle(process_handle)
            except Exception:
                pass
        _release_lock_file(lock_handle)


def _spawn_watcher(pid: int, reason: str, lock_path: Path | None = None) -> subprocess.Popen[Any] | None:
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return None
    root = str(Path(__file__).resolve().parent.parent)
    env = os.environ.copy()
    existing = env.get("PYTHONPATH")
    env["PYTHONPATH"] = root + (os.pathsep + existing if existing else "")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    command = [sys.executable, "-m", "macrunner.power", "--watch-pid", str(pid), "--reason", reason]
    if lock_path is not None:
        command += ["--lock-path", str(lock_path)]
    try:
        proc = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
            cwd=root,
            env=env,
            creationflags=flags,
        )
    except Exception as exc:
        LOG.warning("MacRunner could not start its power watcher: %s", exc)
        return None
    with _WATCHERS_LOCK:
        WATCHERS[:] = [item for item in WATCHERS if item.poll() is None]
        WATCHERS.append(proc)
    return proc


def watch_process(pid: int, reason: str = VM_REASON) -> None:
    """Start a detached helper that keeps Windows awake while pid is alive."""
    if not is_windows() or isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return
    _spawn_watcher(pid, reason)


def ensure_process_watcher(pid: int, reason: str = VM_REASON, *, lock_path: Path | str | None = None) -> bool:
    """Ensure one watcher is active for pid, using lock_path to detect duplicates."""
    if not is_windows() or isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return False
    lock_file = Path(lock_path) if lock_path is not None else None
    if lock_file is not None:
        try:
            probe = _try_lock_file(lock_file)
        except OSError as exc:
            LOG.warning("MacRunner could not check its power watcher lock: %s", exc)
            return False
        if probe is None:
            return True
        _release_lock_file(probe)
    return _spawn_watcher(pid, reason, lock_file) is not None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m macrunner.power")
    parser.add_argument("--watch-pid", type=int, required=True)
    parser.add_argument("--reason", default="MacRunner is running a task")
    parser.add_argument("--lock-path", default=None)
    args = parser.parse_args(argv)
    if args.watch_pid <= 0:
        return 2
    return watch_process_forever(args.watch_pid, str(args.reason), lock_path=args.lock_path)


if __name__ == "__main__":
    raise SystemExit(main())
