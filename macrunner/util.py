"""Shared helpers for MacRunner."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

APP_ID_RE = re.compile(r"^[a-f0-9]{12}$")
HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,252}$")
SSH_USER_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,63}$")


class AppError(Exception):
    """An expected error with a message that is safe to show to a user."""

    code = "error"
    status = 400

    def __init__(self, message: str, *, code: str | None = None, status: int | None = None, detail: str = "", data: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code
        if status is not None:
            self.status = status
        self.detail = detail
        self.data = dict(data) if isinstance(data, dict) else {}


class RemoteError(AppError):
    code = "remote_error"
    status = 502


_PATH_GUARDS: dict[str, threading.Lock] = {}
_PATH_GUARDS_LOCK = threading.Lock()


def _path_guard_for(path: Path) -> threading.Lock:
    key = os.path.normcase(os.path.abspath(str(path)))
    with _PATH_GUARDS_LOCK:
        guard = _PATH_GUARDS.get(key)
        if guard is None:
            guard = threading.Lock()
            _PATH_GUARDS[key] = guard
        return guard


class OperationGate:
    """One shared owner for VM lifecycle operations such as start, setup, backup, and restore.

    When a data folder is given, the gate also locks a byte in
    ``<data_folder>/vm/operation.lock``. Separate processes share this file
    lock. The operating system releases it when a process exits.
    """

    def __init__(self, data_dir: Path | str | None = None, *, lock_path: Path | str | None = None):
        self._lock = threading.Lock()
        self._owner: str | None = None
        self._handle: Any = None
        if lock_path is not None:
            path = Path(lock_path).expanduser()
            path = Path(os.path.abspath(str(path)))
        elif data_dir is not None:
            base = Path(data_dir).expanduser()
            base = Path(os.path.abspath(str(base)))
            path = base / "vm" / "operation.lock"
        else:
            path = None
        self._path = path
        self._path_guard = _path_guard_for(path) if path is not None else None
        self._path_guard_held = False

    @property
    def lock_path(self) -> Path | None:
        return self._path

    def _open_file(self, *, create: bool) -> Any:
        path = self._path
        if path is None:
            return None
        if create:
            path.parent.mkdir(parents=True, exist_ok=True)
            flags = os.O_RDWR | os.O_CREAT
        else:
            if not path.is_file():
                return None
            flags = os.O_RDWR
        fd = os.open(str(path), flags, 0o600)
        try:
            return os.fdopen(fd, "r+b", buffering=0)
        except BaseException:
            os.close(fd)
            raise

    @staticmethod
    def _try_lock(handle: Any) -> bool:
        if os.name == "nt":
            import msvcrt

            try:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                return True
            except OSError:
                return False
        import fcntl

        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            return False

    @staticmethod
    def _unlock(handle: Any) -> None:
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass

    def _acquire_file(self) -> Any:
        handle = None
        try:
            handle = self._open_file(create=True)
            if handle is None:
                return None
            if os.fstat(handle.fileno()).st_size == 0:
                try:
                    handle.seek(0)
                    handle.write(b"\n")
                except OSError:
                    pass
            if not self._try_lock(handle):
                handle.close()
                return None
            return handle
        except OSError:
            if handle is not None:
                try:
                    handle.close()
                except OSError:
                    pass
            return None

    def _write_metadata(self, handle: Any, owner: str) -> None:
        payload = json.dumps(
            {"owner": owner, "pid": os.getpid(), "started_at": now_iso()},
            separators=(",", ":"),
        ).encode("utf-8") + b"\n"
        try:
            handle.seek(1)
            handle.truncate(1)
            handle.seek(1)
            handle.write(payload)
        except OSError:
            pass

    def _read_owner(self, attempts: int = 4) -> str | None:
        if self._path is None:
            return None
        for attempt in range(attempts):
            try:
                with self._path.open("rb") as handle:
                    handle.seek(1)
                    raw = handle.read(4096)
                if raw:
                    data = json.loads(raw.decode("utf-8", errors="replace"))
                    owner = data.get("owner") if isinstance(data, dict) else None
                    if isinstance(owner, str) and owner:
                        return owner
            except (OSError, ValueError):
                pass
            if attempt + 1 < attempts:
                time.sleep(0.01)
        return None

    def _probe_owner(self) -> str | None:
        guard = self._path_guard
        if guard is None:
            return None
        if not guard.acquire(blocking=False):
            return self._read_owner()
        handle = None
        try:
            try:
                handle = self._open_file(create=False)
            except OSError:
                return None
            if handle is None:
                return None
            if self._try_lock(handle):
                self._unlock(handle)
                return None
            return self._read_owner()
        finally:
            if handle is not None:
                try:
                    handle.close()
                except OSError:
                    pass
            guard.release()

    def owner(self) -> str | None:
        with self._lock:
            if self._owner is not None:
                return self._owner
            path = self._path
        if path is None:
            return None
        return self._probe_owner()

    def acquire(self, owner: str) -> bool:
        with self._lock:
            if self._owner is not None:
                return False
            guard = self._path_guard
            if guard is not None and not guard.acquire(blocking=False):
                return False
            handle = None
            try:
                if self._path is not None:
                    handle = self._acquire_file()
                    if handle is None:
                        if guard is not None:
                            guard.release()
                        return False
            except BaseException:
                if guard is not None:
                    guard.release()
                raise
            self._owner = owner
            self._handle = handle
            self._path_guard_held = guard is not None
            if handle is not None:
                self._write_metadata(handle, owner)
            return True

    def release(self, owner: str) -> None:
        with self._lock:
            if self._owner != owner:
                return
            handle = self._handle
            guard = self._path_guard if self._path_guard_held else None
            self._owner = None
            self._handle = None
            self._path_guard_held = False
            if handle is not None:
                self._unlock(handle)
                try:
                    handle.close()
                except OSError:
                    pass
            if guard is not None:
                guard.release()


def is_windows() -> bool:
    return os.name == "nt"


def now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def default_data_dir() -> Path:
    override = os.environ.get("MACRUNNER_HOME")
    if override:
        return Path(override).expanduser()
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "MacRunner"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "MacRunner"
    return Path.home() / ".macrunner"


def ensure_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    return path


def read_json(path: Path, default: Any = None) -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except FileNotFoundError:
        return default
    except (OSError, ValueError):
        return default


def atomic_write_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, indent=2, ensure_ascii=False, sort_keys=True)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def format_bytes(size: int | float | None) -> str:
    if size is None:
        return "Unknown"
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


MIN_FREE_SPACE_RESERVE_BYTES = 64 * 1024 * 1024


def disk_free_bytes(path: Path | str) -> int | None:
    """Return the free bytes on the drive that holds path, or None."""
    candidate = Path(path)
    while not candidate.exists() and candidate != candidate.parent:
        candidate = candidate.parent
    try:
        return int(shutil.disk_usage(candidate).free)
    except OSError:
        return None


def total_memory_bytes() -> int | None:
    """Return the total physical memory in bytes, or None when unknown."""
    if os.name == "nt":
        try:
            import ctypes

            class MemoryStatusEx(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_uint32),
                    ("dwMemoryLoad", ctypes.c_uint32),
                    ("ullTotalPhys", ctypes.c_uint64),
                    ("ullAvailPhys", ctypes.c_uint64),
                    ("ullTotalPageFile", ctypes.c_uint64),
                    ("ullAvailPageFile", ctypes.c_uint64),
                    ("ullTotalVirtual", ctypes.c_uint64),
                    ("ullAvailVirtual", ctypes.c_uint64),
                    ("ullAvailExtendedVirtual", ctypes.c_uint64),
                ]

            status = MemoryStatusEx()
            status.dwLength = ctypes.sizeof(MemoryStatusEx)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return int(status.ullTotalPhys)
        except Exception:
            pass
        return None
    try:
        meminfo = Path("/proc/meminfo")
        if meminfo.is_file():
            for line in meminfo.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    try:
        page_size = int(os.sysconf("SC_PAGE_SIZE"))
        pages = int(os.sysconf("SC_PHYS_PAGES"))
        if page_size > 0 and pages > 0:
            return page_size * pages
    except (ValueError, OSError, AttributeError):
        pass
    return None


def is_valid_app_id(app_id: str) -> bool:
    return isinstance(app_id, str) and bool(APP_ID_RE.fullmatch(app_id))


def safe_relative_path(relative: str) -> Path:
    """Turn an untrusted relative upload path into a safe path below a base folder."""
    if not isinstance(relative, str) or not relative:
        raise AppError("A file path is missing.", code="invalid_path")
    if "\x00" in relative:
        raise AppError("The file path contains an invalid character.", code="invalid_path")
    normalized = relative.replace("\\", "/")
    if normalized.startswith("/") or re.match(r"^[A-Za-z]:", normalized):
        raise AppError("Absolute paths are not allowed in uploads.", code="invalid_path")
    parts = normalized.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            raise AppError("The upload path contains an unsafe folder name.", code="invalid_path")
        if ":" in part:
            raise AppError("The upload path contains an unsafe character.", code="invalid_path")
    return Path(*parts)


def sanitize_upload_filename(name: str) -> str:
    if not isinstance(name, str):
        raise AppError("A file name is missing.", code="invalid_filename")
    cleaned = name.replace("\\", "/").split("/")[-1]
    cleaned = "".join(ch for ch in cleaned if ch >= " " and ch != "\x7f").strip()
    if cleaned in ("", ".", ".."):
        raise AppError("The file name is not valid.", code="invalid_filename")
    if len(cleaned) > 200:
        stem, dot, suffix = cleaned.rpartition(".")
        if dot and len(suffix) <= 20:
            cleaned = stem[: 200 - len(suffix) - 1] + "." + suffix
        else:
            cleaned = cleaned[:200]
    return cleaned


def shell_quote(value: str) -> str:
    """Quote one value for a POSIX shell script (used only for scripts run on macOS)."""
    return "'" + str(value).replace("'", "'\\''") + "'"


def port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    if not host or not port:
        return False
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def port_free(host: str, port: int) -> bool:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind((host, int(port)))
        return True
    except OSError:
        return False
    finally:
        sock.close()


def truncate(text: str, limit: int = 600) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def find_executable(names: list[str], extra: list[Path] | None = None) -> str | None:
    import shutil

    for candidate in extra or []:
        try:
            if candidate.is_file():
                return str(candidate)
        except OSError:
            continue
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    return None


def open_folder_in_file_manager(path: str | Path) -> None:
    """Open one folder in the file manager on this PC."""
    folder = Path(path)
    if os.name == "nt":
        try:
            os.startfile(str(folder))  # type: ignore[attr-defined]
        except OSError as exc:
            raise AppError(f"MacRunner could not open the folder: {exc}", code="open_folder_failed", status=500) from None
        return
    command = ["open", str(folder)] if sys.platform == "darwin" else ["xdg-open", str(folder)]
    try:
        subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        raise AppError(f"MacRunner could not open the folder: {exc}", code="open_folder_failed", status=500) from None
