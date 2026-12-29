"""Resumable, cancellable upload sessions for app installs and file transfers."""

from __future__ import annotations

import os
import re
import secrets
import shutil
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, BinaryIO

from .util import (
    MIN_FREE_SPACE_RESERVE_BYTES,
    AppError,
    atomic_write_json,
    disk_free_bytes,
    format_bytes,
    now_iso,
    read_json,
    safe_relative_path,
    sanitize_upload_filename,
)

SESSION_RE = re.compile(r"^[a-f0-9]{24}$")
CHUNK = 1024 * 1024
CHUNK_SIZE = 2 * 1024 * 1024
PART_PREFIX = "."
PART_SUFFIX = ".upload.part"
UPLOAD_TTL_ENV = "MACRUNNER_UPLOAD_TTL_HOURS"
DEFAULT_UPLOAD_TTL_HOURS = 24.0
MIN_UPLOAD_TTL_HOURS = 1.0
MAX_UPLOAD_TTL_HOURS = 24.0 * 30
UPLOAD_CLEANUP_INTERVAL_SECONDS = 3600.0
UPLOAD_LEASE_SECONDS = 20.0


def _max_upload_bytes() -> int:
    raw = os.environ.get("MACRUNNER_MAX_UPLOAD_MB", "16384")
    try:
        megabytes = int(raw)
    except ValueError:
        megabytes = 16384
    megabytes = max(1, min(megabytes, 262144))
    return megabytes * 1024 * 1024


def upload_max_age_hours() -> float:
    raw = os.environ.get(UPLOAD_TTL_ENV, "")
    try:
        hours = float(raw) if raw.strip() else DEFAULT_UPLOAD_TTL_HOURS
    except ValueError:
        hours = DEFAULT_UPLOAD_TTL_HOURS
    if hours != hours:
        hours = DEFAULT_UPLOAD_TTL_HOURS
    return max(MIN_UPLOAD_TTL_HOURS, min(hours, MAX_UPLOAD_TTL_HOURS))


def _part_name(filename: str) -> str:
    return f"{PART_PREFIX}{filename}{PART_SUFFIX}"


def _original_name(filename: str) -> str | None:
    if len(filename) > len(PART_PREFIX) + len(PART_SUFFIX) and filename.startswith(PART_PREFIX) and filename.endswith(PART_SUFFIX):
        return filename[len(PART_PREFIX):-len(PART_SUFFIX)]
    return None


def _part_path(target: Path) -> Path:
    return target.with_name(_part_name(target.name))


def _is_non_negative_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _upload_error(message: str, code: str, status: int, uploaded: int | None = None) -> AppError:
    exc = AppError(message, code=code, status=status)
    if uploaded is not None:
        exc.uploaded = uploaded  # type: ignore[attr-defined]
    return exc


def _iso_timestamp(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp, timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_timestamp(value: Any) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


class UploadStore:
    def __init__(
        self,
        data_dir: Path,
        max_bytes: int | None = None,
        max_age_hours: float | None = None,
        lease_seconds: float | None = None,
        free_space_reserve: int | None = None,
    ):
        self.root = Path(data_dir) / "tmp" / "uploads"
        self.root.mkdir(parents=True, exist_ok=True)
        self.max_bytes = max_bytes if max_bytes is not None else _max_upload_bytes()
        self.max_age_hours = upload_max_age_hours() if max_age_hours is None else max(0.0, float(max_age_hours))
        self.lease_seconds = UPLOAD_LEASE_SECONDS if lease_seconds is None else max(0.0, float(lease_seconds))
        self.free_space_reserve = (
            MIN_FREE_SPACE_RESERVE_BYTES if free_space_reserve is None else max(0, int(free_space_reserve))
        )
        self.chunk_size = CHUNK_SIZE
        self._lock = threading.RLock()
        self._owners: dict[str, str] = {}
        self._owner_kinds: dict[str, str] = {}
        self._leases: dict[str, tuple[str, float]] = {}

    # ---- sessions -------------------------------------------------------

    def _active_lease_locked(self, session_id: str, now: float | None = None) -> tuple[str, float] | None:
        lease = self._leases.get(session_id)
        if lease is None:
            return None
        name, expires = lease
        if (time.time() if now is None else now) >= expires:
            self._leases.pop(session_id, None)
            return None
        return lease

    def acquire_lease(self, session_id: str, job_name: str = "", timeout_seconds: float | None = None) -> dict[str, Any]:
        """Hold the session during its upload phase. The lease expires without a renew."""
        with self._lock:
            _directory, meta = self._meta(session_id)
            owner = self._owners.get(session_id, "")
            if owner:
                return {"ok": True, "leased": False, "job_name": owner}
            name = str(job_name or "").strip() or str(meta.get("filename") or "").strip() or "Upload"
            name = name[:200]
            seconds = self.lease_seconds if timeout_seconds is None else max(0.0, float(timeout_seconds))
            expires = time.time() + seconds
            self._leases[session_id] = (name, expires)
            return {"ok": True, "leased": True, "job_name": name, "expires_at": _iso_timestamp(expires)}

    def release_lease(self, session_id: str) -> bool:
        """Clear an upload lease. Returns True when a lease was present."""
        with self._lock:
            return self._leases.pop(session_id, None) is not None

    def lease_of(self, session_id: str) -> str:
        with self._lock:
            lease = self._active_lease_locked(session_id)
            return lease[0] if lease is not None else ""

    def claim_owner(self, session_id: str, job_name: str, kind: str = "job") -> None:
        """Mark a live session as used by a running install or transfer job."""
        if not isinstance(session_id, str) or not SESSION_RE.fullmatch(session_id):
            return
        name = str(job_name or "").strip() or "Upload job"
        with self._lock:
            owner = self._owners.get(session_id, "")
            if owner:
                raise AppError(
                    f"This upload session is in use by {owner}. Wait for that job to finish.",
                    code="upload_in_use",
                    status=409,
                )
            self._owners[session_id] = name[:200]
            self._owner_kinds[session_id] = str(kind or "job").strip()[:40] or "job"
            self._leases.pop(session_id, None)

    def release_owner(self, session_id: str) -> None:
        """Clear the running job mark for a session."""
        with self._lock:
            self._owners.pop(session_id, None)
            self._owner_kinds.pop(session_id, None)

    def owner_of(self, session_id: str) -> str:
        with self._lock:
            owner = self._owners.get(session_id, "")
            if owner:
                return owner
            lease = self._active_lease_locked(session_id)
            return lease[0] if lease is not None else ""

    def cleanup_stale(self, max_age_hours: float | None = None) -> int:
        """Remove upload sessions with no activity for longer than the time limit."""
        hours = self.max_age_hours if max_age_hours is None else max(0.0, float(max_age_hours))
        cutoff = time.time() - hours * 3600
        removed = 0
        with self._lock:
            try:
                children = list(self.root.iterdir())
            except OSError:
                return 0
            for child in children:
                try:
                    if child.is_symlink():
                        continue
                    if child.is_dir() and (child.name in self._owners or self._active_lease_locked(child.name) is not None):
                        continue
                    if child.is_dir() and child.stat().st_mtime < cutoff:
                        shutil.rmtree(child, ignore_errors=True)
                        if not child.exists():
                            self._owner_kinds.pop(child.name, None)
                            removed += 1
                except OSError:
                    continue
        return removed

    @staticmethod
    def _files_stats(directory: Path) -> tuple[int, int]:
        total_bytes = 0
        file_count = 0
        files_root = directory / "files"
        if files_root.is_dir():
            for root, _dirs, names in os.walk(files_root):
                for name in names:
                    try:
                        size = (Path(root) / name).stat().st_size
                    except OSError:
                        continue
                    total_bytes += size
                    file_count += 1
        return total_bytes, file_count

    def active_sessions(self) -> list[dict[str, Any]]:
        """List live upload sessions with their size, age, and expiry time. Does not touch sessions."""
        now = time.time()
        ttl_seconds = self.max_age_hours * 3600
        sessions: list[dict[str, Any]] = []
        with self._lock:
            try:
                children = list(self.root.iterdir())
            except OSError:
                return []
            for child in children:
                try:
                    if child.is_symlink() or not child.is_dir() or not SESSION_RE.fullmatch(child.name):
                        continue
                    meta_path = child / "meta.json"
                    if not meta_path.is_file():
                        continue
                    last_activity = child.stat().st_mtime
                    lease = self._active_lease_locked(child.name, now)
                    owner = self._owners.get(child.name, "") or (lease[0] if lease is not None else "")
                    owner_kind = (
                        self._owner_kinds.get(child.name, "") or "job"
                        if self._owners.get(child.name)
                        else ("upload" if lease is not None else "")
                    )
                    if not owner and last_activity < now - ttl_seconds:
                        continue
                    meta = read_json(meta_path, None)
                    if not isinstance(meta, dict) or meta.get("kind") not in ("file", "folder"):
                        continue
                    filename = meta.get("filename")
                    if not isinstance(filename, str) or not filename or sanitize_upload_filename(filename) != filename:
                        continue
                    created = _parse_timestamp(meta.get("created_at"))
                    if created is None:
                        created = last_activity
                    created_text = meta.get("created_at") if isinstance(meta.get("created_at"), str) and meta.get("created_at") else _iso_timestamp(created)
                    total_bytes, file_count = self._files_stats(child)
                    sessions.append(
                        {
                            "session_id": child.name,
                            "kind": meta["kind"],
                            "filename": filename,
                            "bytes": total_bytes,
                            "file_count": file_count,
                            "created_at": created_text,
                            "last_activity_at": _iso_timestamp(last_activity),
                            "expires_at": _iso_timestamp(last_activity + ttl_seconds),
                            "age_seconds": round(max(0.0, now - created), 1),
                            "in_use": bool(owner),
                            "job_name": owner,
                            "job_kind": owner_kind,
                        }
                    )
                except OSError:
                    continue
        sessions.sort(key=lambda item: (item["expires_at"], item["session_id"]))
        return sessions

    def start_cleanup_timer(self, interval_seconds: float | None = None) -> threading.Event:
        """Run cleanup_stale on a timer in a daemon thread. Set the event to stop it."""
        interval = UPLOAD_CLEANUP_INTERVAL_SECONDS if interval_seconds is None else max(0.05, float(interval_seconds))
        stop = threading.Event()

        def run() -> None:
            while not stop.wait(interval):
                try:
                    self.cleanup_stale()
                except Exception:
                    continue

        thread = threading.Thread(target=run, name="macrunner-upload-cleanup", daemon=True)
        thread.start()
        return stop

    def _touch(self, directory: Path) -> None:
        try:
            os.utime(directory, None)
        except OSError:
            pass

    def _is_expired(self, directory: Path) -> bool:
        try:
            return directory.stat().st_mtime < time.time() - self.max_age_hours * 3600
        except OSError:
            return False

    def _session_dir(self, session_id: str) -> Path:
        if not isinstance(session_id, str) or not SESSION_RE.fullmatch(session_id):
            raise AppError("This upload session is not valid. Choose the file again.", code="upload_not_found", status=404)
        directory = self.root / session_id
        if not (directory / "meta.json").is_file():
            raise AppError("This upload session expired. Choose the file again.", code="upload_not_found", status=404)
        return directory

    def _meta(self, session_id: str) -> tuple[Path, dict[str, Any]]:
        with self._lock:
            directory = self._session_dir(session_id)
            if self._is_expired(directory):
                shutil.rmtree(directory, ignore_errors=True)
                raise AppError("This upload session expired. Choose the file again.", code="upload_not_found", status=404)
            meta = read_json(directory / "meta.json", None)
            if not isinstance(meta, dict) or meta.get("kind") not in ("file", "folder"):
                raise AppError("This upload session is damaged. Choose the file again.", code="upload_not_found", status=404)
            filename = meta.get("filename")
            if not isinstance(filename, str) or not filename or sanitize_upload_filename(filename) != filename:
                raise AppError("This upload session is damaged. Choose the file again.", code="upload_not_found", status=404)
            self._touch(directory)
            return directory, meta

    def _check_free_space(self, extra_bytes: int = 0) -> None:
        free = disk_free_bytes(self.root)
        if free is None:
            return
        needed = max(0, int(extra_bytes)) + self.free_space_reserve
        if free < needed:
            raise AppError(
                f"There is not enough free disk space to save this upload. {format_bytes(free)} is free. "
                f"MacRunner needs about {format_bytes(needed)} free, including a small safety margin.",
                code="insufficient_space",
                status=507,
            )

    def session_exists(self, session_id: str) -> bool:
        """Return True when a saved upload session and its payload are still present and not expired."""
        if not isinstance(session_id, str) or not SESSION_RE.fullmatch(session_id):
            return False
        with self._lock:
            directory = self.root / session_id
            try:
                if directory.is_symlink() or not directory.is_dir():
                    return False
                meta = read_json(directory / "meta.json", None)
                if not isinstance(meta, dict) or meta.get("kind") not in ("file", "folder"):
                    return False
                filename = meta.get("filename")
                if not isinstance(filename, str) or not filename or sanitize_upload_filename(filename) != filename:
                    return False
                files_root = directory / "files"
                if meta.get("kind") == "file":
                    if not (files_root / filename).is_file():
                        return False
                elif not files_root.is_dir() or not any(path.is_file() for path in files_root.rglob("*")):
                    return False
                return not self._is_expired(directory)
            except OSError:
                return False

    def create(self, kind: str, filename: str) -> dict[str, Any]:
        if kind not in ("file", "folder"):
            raise AppError("Upload kind must be “file” or “folder”.", code="invalid_upload")
        cleaned = sanitize_upload_filename(filename)
        session_id = secrets.token_hex(12)
        directory = self.root / session_id
        with self._lock:
            self._check_free_space(0)
            (directory / "files").mkdir(parents=True, exist_ok=False)
            meta = {"kind": kind, "filename": cleaned, "created_at": now_iso(), "updated_at": now_iso()}
            atomic_write_json(directory / "meta.json", meta)
            atomic_write_json(directory / "state.json", {"files": {}})
        return {
            "session_id": session_id,
            "kind": kind,
            "filename": cleaned,
            "max_bytes": self.max_bytes,
            "chunk_size": self.chunk_size,
        }

    def discard(self, session_id: str) -> None:
        if not isinstance(session_id, str) or not SESSION_RE.fullmatch(session_id):
            return
        with self._lock:
            self._owners.pop(session_id, None)
            self._owner_kinds.pop(session_id, None)
            self._leases.pop(session_id, None)
            shutil.rmtree(self.root / session_id, ignore_errors=True)

    def remove_session(self, session_id: str) -> dict[str, Any]:
        """Remove one upload session and its files. Waits for an upload chunk in progress."""
        if not isinstance(session_id, str) or not SESSION_RE.fullmatch(session_id):
            raise AppError("This upload session is not valid. Choose the file again.", code="upload_not_found", status=404)
        with self._lock:
            directory = self.root / session_id
            if directory.is_symlink() or not directory.is_dir() or not (directory / "meta.json").is_file():
                raise AppError("This upload session expired. Choose the file again.", code="upload_not_found", status=404)
            lease = self._active_lease_locked(session_id)
            owner = self._owners.get(session_id, "") or (lease[0] if lease is not None else "")
            if owner:
                raise AppError(
                    f"This upload session is in use by {owner}. Wait for that job to finish.",
                    code="upload_in_use",
                    status=409,
                )
            meta = read_json(directory / "meta.json", {})
            filename = meta.get("filename") if isinstance(meta, dict) and isinstance(meta.get("filename"), str) else ""
            kind = meta.get("kind") if isinstance(meta, dict) and meta.get("kind") in ("file", "folder") else ""
            total_bytes, file_count = self._files_stats(directory)
            shutil.rmtree(directory, ignore_errors=True)
            if directory.exists():
                raise AppError("MacRunner could not remove this upload session.", code="upload_failed", status=500)
            self._owners.pop(session_id, None)
            self._owner_kinds.pop(session_id, None)
            self._leases.pop(session_id, None)
            return {
                "removed": session_id,
                "filename": filename,
                "kind": kind,
                "removed_bytes": total_bytes,
                "removed_files": file_count,
            }

    # ---- paths and state ------------------------------------------------

    def _files_root(self, directory: Path) -> Path:
        return (directory / "files").resolve()

    def _resolve_target(
        self,
        directory: Path,
        meta: dict[str, Any],
        relative: str | None,
        *,
        required: bool,
    ) -> tuple[Path, str]:
        files_root = self._files_root(directory)
        if meta["kind"] == "file":
            target = files_root / meta["filename"]
            return target, meta["filename"]
        if relative is None:
            if required:
                raise AppError("A relative file path is required for folder uploads.", code="invalid_path")
            raise AppError("A relative file path is required for folder uploads.", code="invalid_path")
        relative_path = safe_relative_path(relative)
        target = (files_root / relative_path).resolve()
        if target == files_root or files_root not in target.parents:
            raise AppError("The upload path is unsafe.", code="invalid_path")
        return target, relative_path.as_posix()

    def _load_state(self, directory: Path) -> dict[str, Any]:
        state = read_json(directory / "state.json", {})
        if not isinstance(state, dict) or not isinstance(state.get("files"), dict):
            return {"files": {}}
        return state

    def _save_state(self, directory: Path, files: dict[str, Any]) -> None:
        try:
            atomic_write_json(directory / "state.json", {"files": files})
        except OSError:
            pass

    @staticmethod
    def _state_total(entry: Any) -> int | None:
        if isinstance(entry, dict) and _is_non_negative_int(entry.get("total")):
            return int(entry["total"])
        return None

    def _scan(self, directory: Path, meta: dict[str, Any]) -> tuple[dict[str, dict[str, Any]], int]:
        """Return per-file upload state and the physical byte total of the session."""
        files_root = directory / "files"
        state = self._load_state(directory)
        state_files = state["files"]
        entries: dict[str, dict[str, Any]] = {}
        parts: dict[str, dict[str, Any]] = {}
        physical_total = 0
        if files_root.is_dir():
            for root, _dirs, names in os.walk(files_root):
                for name in names:
                    path = Path(root) / name
                    try:
                        size = path.stat().st_size
                    except OSError:
                        continue
                    physical_total += size
                    relative = path.relative_to(files_root).as_posix()
                    original = _original_name(name)
                    if original is not None:
                        key_path = (path.parent.relative_to(files_root) / original).as_posix()
                        parts[key_path] = {
                            "uploaded": size,
                            "complete": False,
                            "total": self._state_total(state_files.get(key_path)),
                        }
                    else:
                        entries[relative] = {"uploaded": size, "complete": True, "total": size}
        entries.update(parts)
        if meta["kind"] == "file":
            key = meta["filename"]
            target = files_root / key
            part = _part_path(target)
            if key not in entries and not target.is_file() and not part.is_file():
                entries[key] = {"uploaded": 0, "complete": False, "total": self._state_total(state_files.get(key))}
        return entries, physical_total

    def status(self, session_id: str, relative: str | None = None) -> dict[str, Any]:
        with self._lock:
            directory, meta = self._meta(session_id)
            entries, physical_total = self._scan(directory, meta)
            if meta["kind"] == "folder" and relative is not None:
                _target, key = self._resolve_target(directory, meta, relative, required=True)
                entries = {key: entries.get(key, {"uploaded": 0, "complete": False, "total": None})}
            return {
                "session_id": session_id,
                "kind": meta["kind"],
                "filename": meta["filename"],
                "max_bytes": self.max_bytes,
                "chunk_size": self.chunk_size,
                "total_bytes": physical_total,
                "files": entries,
            }

    # ---- writing --------------------------------------------------------

    def write_chunk(
        self,
        session_id: str,
        relative: str | None,
        offset: int,
        rfile: BinaryIO,
        length: int,
        *,
        total: int | None = None,
    ) -> dict[str, Any]:
        if not _is_non_negative_int(offset):
            raise AppError("The upload offset must be a whole number of zero or more.", code="invalid_offset")
        if not _is_non_negative_int(length):
            raise AppError("A valid Content-Length header is required.", code="length_required", status=411)
        if total is not None and not _is_non_negative_int(total):
            raise AppError("The upload size must be a whole number of zero or more.", code="invalid_offset")
        if length > self.max_bytes:
            raise AppError(
                f"This file is larger than the {self.max_bytes // (1024 * 1024)} MB upload limit. Raise MACRUNNER_MAX_UPLOAD_MB if needed.",
                code="upload_too_large",
                status=413,
            )
        new_end = offset + length
        if total is not None and new_end > total:
            raise AppError("The upload chunk goes past the declared file size.", code="upload_size_mismatch")
        if new_end > self.max_bytes:
            raise AppError(
                f"This file is larger than the {self.max_bytes // (1024 * 1024)} MB upload limit. Raise MACRUNNER_MAX_UPLOAD_MB if needed.",
                code="upload_too_large",
                status=413,
            )

        with self._lock:
            directory, meta = self._meta(session_id)
            owner = self._owners.get(session_id, "")
            if owner:
                raise AppError(
                    f"This upload session is in use by {owner}. Wait for that job to finish.",
                    code="upload_in_use",
                    status=409,
                )
            target, key = self._resolve_target(directory, meta, relative, required=True)
            part = _part_path(target)
            old_part_size = part.stat().st_size if part.is_file() else 0
            if offset != 0 and old_part_size != offset:
                raise _upload_error(
                    "The upload offset does not match the server. Resume from the saved position.",
                    "upload_offset_mismatch",
                    409,
                    uploaded=old_part_size,
                )
            _entries, physical_total = self._scan(directory, meta)
            projected = physical_total - old_part_size + new_end
            if projected > self.max_bytes:
                raise AppError(
                    f"This upload is larger than the {self.max_bytes // (1024 * 1024)} MB limit. Raise MACRUNNER_MAX_UPLOAD_MB if needed.",
                    code="upload_too_large",
                    status=413,
                )
            self._check_free_space(max(0, new_end - old_part_size))
            state = self._load_state(directory)
            state_files = state["files"]
            previous_state = state_files.get(key) if isinstance(state_files.get(key), dict) else {}
            effective_total = total if total is not None else self._state_total(previous_state)
            if effective_total is not None and effective_total > self.max_bytes:
                raise AppError(
                    f"This file is larger than the {self.max_bytes // (1024 * 1024)} MB upload limit. Raise MACRUNNER_MAX_UPLOAD_MB if needed.",
                    code="upload_too_large",
                    status=413,
                )

            try:
                target.parent.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise AppError(f"MacRunner could not create an upload folder: {exc}", code="upload_failed", status=500) from None

            written = 0
            try:
                if offset == 0:
                    with part.open("wb"):
                        pass
                else:
                    if not part.is_file():
                        raise _upload_error(
                            "The upload offset does not match the server. Resume from the saved position.",
                            "upload_offset_mismatch",
                            409,
                            uploaded=old_part_size,
                        )
                if length > 0:
                    with part.open("r+b") as output:
                        output.seek(offset)
                        remaining = length
                        while remaining > 0:
                            chunk = rfile.read(min(CHUNK, remaining))
                            if not chunk:
                                break
                            output.write(chunk)
                            written += len(chunk)
                            remaining -= len(chunk)
                        output.flush()
            except AppError:
                raise
            except (ConnectionError, TimeoutError) as exc:
                current_size = part.stat().st_size if part.is_file() else old_part_size
                raise _upload_error(
                    "The upload connection closed early. Resume to continue.",
                    "upload_incomplete",
                    400,
                    uploaded=current_size,
                ) from None
            except OSError as exc:
                current_size = part.stat().st_size if part.is_file() else old_part_size
                raise _upload_error(f"MacRunner could not save the uploaded file: {exc}", "upload_failed", 500, uploaded=current_size) from None

            current_size = part.stat().st_size if part.is_file() else 0
            if effective_total is not None:
                state_files[key] = {"total": effective_total}
                self._save_state(directory, state_files)
            if written != length:
                raise _upload_error("The upload ended early. Resume to continue.", "upload_incomplete", 400, uploaded=current_size)
            new_offset = offset + length
            if total is not None and new_offset == total:
                try:
                    os.replace(part, target)
                except OSError as exc:
                    raise _upload_error(f"MacRunner could not finish the uploaded file: {exc}", "upload_failed", 500, uploaded=current_size) from None
                state_files[key] = {"total": total}
                self._save_state(directory, state_files)
                return {"ok": True, "received": length, "uploaded": new_offset, "complete": True, "total": total}
            return {"ok": True, "received": length, "uploaded": new_offset, "complete": False, **({"total": total} if total is not None else {})}

    def finish_file(self, session_id: str, relative: str | None, total: int) -> dict[str, Any]:
        if not _is_non_negative_int(total):
            raise AppError("The upload size must be a whole number of zero or more.", code="invalid_offset")
        if total > self.max_bytes:
            raise AppError(
                f"This file is larger than the {self.max_bytes // (1024 * 1024)} MB upload limit. Raise MACRUNNER_MAX_UPLOAD_MB if needed.",
                code="upload_too_large",
                status=413,
            )
        with self._lock:
            directory, meta = self._meta(session_id)
            target, key = self._resolve_target(directory, meta, relative, required=True)
            part = _part_path(target)
            if not part.is_file():
                if target.is_file() and target.stat().st_size == total:
                    return {"ok": True, "uploaded": total, "complete": True, "total": total}
                raise _upload_error("No partial upload was found for this file.", "upload_missing", 404, uploaded=0)
            current_size = part.stat().st_size
            if current_size != total:
                raise _upload_error(
                    "The saved upload size does not match the expected file size. Resume or restart the upload.",
                    "upload_offset_mismatch",
                    409,
                    uploaded=current_size,
                )
            try:
                os.replace(part, target)
            except OSError as exc:
                raise _upload_error(f"MacRunner could not finish the uploaded file: {exc}", "upload_failed", 500, uploaded=current_size) from None
            state = self._load_state(directory)
            state["files"][key] = {"total": total}
            self._save_state(directory, state["files"])
            return {"ok": True, "uploaded": total, "complete": True, "total": total}

    def write_file(self, session_id: str, relative: str | None, rfile: BinaryIO, length: int) -> int:
        result = self.write_chunk(session_id, relative, 0, rfile, length, total=length)
        return int(result["received"])

    def prepare_commit(self, session_id: str) -> tuple[dict[str, Any], Path, Path]:
        directory, meta = self._meta(session_id)
        files_root = directory / "files"
        if meta["kind"] == "file":
            source = files_root / meta["filename"]
            if not source.is_file():
                raise AppError("No file was uploaded for this install. Choose the file again.", code="upload_missing")
            return meta, source, directory
        if not files_root.is_dir():
            raise AppError("No folder was uploaded for this install. Choose the folder again.", code="upload_missing")
        has_file = False
        for _root, _dirs, files in os.walk(files_root):
            for name in files:
                if _original_name(name) is None:
                    has_file = True
                    break
            if has_file:
                break
        if not has_file:
            raise AppError("The uploaded folder is empty.", code="upload_missing")
        return meta, files_root, directory
