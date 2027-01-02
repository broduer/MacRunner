"""File transfer between this PC and the Mac over SSH."""

from __future__ import annotations

import inspect
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
from pathlib import Path, PurePosixPath
from typing import Any

from .archive import extract_tar_gz_to, is_app_bundle_dir
from .remote import RemoteError, _remote_path_expression, parse_remote_error, validate_mac_app_path
from .util import AppError, atomic_write_json, now_iso, read_json

TOKEN_RE = re.compile(r"^[a-f0-9]{24}$")


class TransferError(AppError):
    code = "transfer_error"
    status = 409


def transfer_filename(remote_path: str) -> str:
    raw = str(remote_path or "").strip().replace("\\", "/").rstrip("/")
    name = PurePosixPath(raw).name.strip()
    cleaned = "".join(ch for ch in name if ch >= " " and ch not in "\x7f/\\")
    cleaned = cleaned.strip(". ") or "download"
    return cleaned[:180] or "download"


class TransferManager:
    """Store prepared downloads and send uploaded files to the Mac."""

    def __init__(self, data_dir: Path, runtime: Any, uploads: Any, installer: Any = None):
        self.data_dir = Path(data_dir)
        self.runtime = runtime
        self.uploads = uploads
        self.installer = installer
        self.root = self.data_dir / "tmp" / "transfers"
        self.root.mkdir(parents=True, exist_ok=True)
        self._sends_lock = threading.Lock()
        self._sends: dict[str, threading.Event] = {}
        self.cleanup_stale()

    def cleanup_stale(self, max_age_hours: int = 24) -> None:
        cutoff = time.time() - max_age_hours * 3600
        try:
            children = list(self.root.iterdir())
        except OSError:
            return
        for child in children:
            try:
                if child.is_symlink():
                    continue
                if child.stat().st_mtime < cutoff:
                    if child.is_dir():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink(missing_ok=True)
            except OSError:
                continue

    # ---- send -----------------------------------------------------------

    def send_local(self, local_path: Path, folder: str = "MacRunner") -> dict[str, Any]:
        self.runtime.require_online()
        host = self.runtime.get_host()
        try:
            result = host.send_file(Path(local_path), folder=folder)
        except RemoteError:
            self.runtime.invalidate()
            raise
        return {"ok": True, **result}

    def active_jobs(self) -> list[dict[str, Any]]:
        with self._sends_lock:
            return [
                {
                    "session_id": session_id,
                    "kind": "transfer",
                    "status": "running",
                    "cancel_requested": bool(event.is_set()),
                }
                for session_id, event in self._sends.items()
            ]

    def cancel_send(self, session_id: str) -> bool:
        """Ask an active SSH send for this upload session to stop. Returns True when found."""
        if not isinstance(session_id, str) or not TOKEN_RE.fullmatch(session_id):
            return False
        with self._sends_lock:
            event = self._sends.get(session_id)
            if event is None:
                return False
            event.set()
            return True

    @staticmethod
    def _send_file(host: Any, source: Path, folder: str, cancel_event: threading.Event) -> Any:
        send = host.send_file
        try:
            params = inspect.signature(send).parameters
        except (TypeError, ValueError):
            params = {}
        if "cancel_event" in params:
            return send(source, folder=folder, cancel_event=cancel_event)
        return send(source, folder=folder)

    def send_uploaded(self, session_id: str, folder: str = "MacRunner", *, open_after: bool = False) -> dict[str, Any]:
        self.runtime.require_online()
        meta, source, _directory = self.uploads.prepare_commit(session_id)
        if meta.get("kind") != "file":
            raise TransferError("Only one file can be sent at a time. Upload a single file to send.", code="invalid_transfer", status=400)
        claim = getattr(self.uploads, "claim_owner", None)
        release = getattr(self.uploads, "release_owner", None)
        if callable(claim):
            claim(session_id, str(meta.get("filename") or source.name or "File transfer"), kind="transfer")
        cancel_event = threading.Event()
        with self._sends_lock:
            self._sends[session_id] = cancel_event
        try:
            host = self.runtime.get_host()
            try:
                result = self._send_file(host, source, folder, cancel_event)
                if cancel_event.is_set():
                    raise RemoteError("The file transfer was canceled.", code="transfer_canceled", status=409)
                if open_after:
                    remote_path = str(result.get("remote_path") or f"~/{result.get('folder') or folder}/{result.get('filename') or source.name}")
                    opened = host.run(f"open {_remote_path_expression(remote_path)}", timeout=60)
                    if cancel_event.is_set():
                        raise RemoteError("The file transfer was canceled.", code="transfer_canceled", status=409)
                    if not opened.ok:
                        raise RemoteError(parse_remote_error(opened))
                    result = {**result, "opened": True}
            except RemoteError as exc:
                if exc.code == "transfer_canceled" or cancel_event.is_set():
                    self.uploads.discard(session_id)
                    raise TransferError("The file transfer was canceled.", code="transfer_canceled", status=409) from None
                self.runtime.invalidate()
                raise
            if cancel_event.is_set():
                self.uploads.discard(session_id)
                raise TransferError("The file transfer was canceled.", code="transfer_canceled", status=409)
            self.uploads.discard(session_id)
            return {"ok": True, **result}
        finally:
            with self._sends_lock:
                if self._sends.get(session_id) is cancel_event:
                    self._sends.pop(session_id, None)
            if callable(release):
                release(session_id)

    # ---- receive --------------------------------------------------------

    def download_to(self, remote_path: str, local_path: Path) -> dict[str, Any]:
        self.runtime.require_online()
        host = self.runtime.get_host()
        target = Path(local_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(f".{target.name}.download-{secrets.token_hex(4)}")
        try:
            info = host.download(remote_path, part)
            os.replace(part, target)
        except RemoteError:
            self.runtime.invalidate()
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        except OSError as exc:
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
            raise TransferError(f"MacRunner could not save the downloaded file: {exc}", code="download_failed") from None
        return {
            "ok": True,
            "filename": info.get("filename") or transfer_filename(remote_path),
            "path": str(target),
            "size_bytes": int(info.get("size_bytes") or target.stat().st_size),
        }

    def prepare_download(self, remote_path: str) -> dict[str, Any]:
        self.runtime.require_online()
        host = self.runtime.get_host()
        token = secrets.token_hex(12)
        part = self.root / f"{token}.part"
        final = self.root / f"{token}.bin"
        meta_path = self.root / f"{token}.json"
        try:
            info = host.download(remote_path, part)
        except RemoteError:
            self.runtime.invalidate()
            try:
                part.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        filename = transfer_filename(remote_path)
        meta = {
            "token": token,
            "filename": filename,
            "size_bytes": int(info.get("size_bytes") or part.stat().st_size),
            "created_at": now_iso(),
        }
        try:
            os.replace(part, final)
            atomic_write_json(meta_path, meta)
        except OSError as exc:
            for path in (part, final, meta_path):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            raise TransferError(f"MacRunner could not prepare the downloaded file: {exc}", code="download_failed") from None
        return {"ok": True, "token": token, "filename": filename, "size_bytes": meta["size_bytes"]}

    def download_path(self, token: str) -> tuple[Path, dict[str, Any]]:
        if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
            raise TransferError("This download link is not valid. Prepare the download again.", code="transfer_not_found", status=404)
        final = self.root / f"{token}.bin"
        meta = read_json(self.root / f"{token}.json", None)
        if not isinstance(meta, dict) or not final.is_file():
            raise TransferError("This download expired. Prepare it again.", code="transfer_not_found", status=404)
        return final, meta

    # ---- Mac apps -------------------------------------------------------

    def list_mac_apps(self) -> dict[str, Any]:
        """List installed .app bundles on the Mac."""
        self.runtime.require_online()
        host = self.runtime.get_host()
        try:
            result = host.list_mac_apps()
        except RemoteError:
            self.runtime.invalidate()
            raise
        if isinstance(result, dict):
            raw_apps = result.get("apps") or []
            truncated = bool(result.get("truncated"))
        else:
            raw_apps = result or []
            truncated = False
        apps = [item for item in raw_apps if isinstance(item, dict) and item.get("path")]
        return {"ok": True, "apps": apps, "count": len(apps), "truncated": truncated}

    def import_mac_app(self, remote_path: str) -> dict[str, Any]:
        """Copy an installed app back from the Mac and add it to the library."""
        if self.installer is None:
            raise TransferError(
                "MacRunner cannot add apps to the library in this mode.",
                code="install_unavailable",
                status=500,
            )
        canonical, bundle_name = validate_mac_app_path(remote_path)
        self.runtime.require_online()
        host = self.runtime.get_host()
        work_dir = Path(tempfile.mkdtemp(prefix="return-", dir=self.root))
        archive = work_dir / "app.tar.gz"
        extract_dir = work_dir / "files"
        try:
            try:
                host.download_app(canonical, archive)
            except RemoteError:
                self.runtime.invalidate()
                raise
            if not archive.is_file() or archive.stat().st_size <= 0:
                raise TransferError("The Mac did not send the app files. Try again.", code="app_download_failed")
            try:
                warnings = extract_tar_gz_to(archive, extract_dir)
            except AppError as exc:
                raise TransferError(
                    f"MacRunner could not unpack {bundle_name} from the Mac: {exc.message}",
                    code=exc.code if exc.code in ("unsafe_archive", "archive_too_large", "invalid_archive") else "invalid_app_archive",
                    status=400,
                ) from None
            bundle_dir = extract_dir / bundle_name
            if not is_app_bundle_dir(bundle_dir):
                raise TransferError(
                    f"The files copied from the Mac did not contain a complete {bundle_name} bundle.",
                    code="invalid_app_bundle",
                    status=400,
                )
            result = self.installer.install_path(bundle_dir)
            app = result.get("app") if isinstance(result, dict) else None
            log_id = result.get("log_id") if isinstance(result, dict) else ""
            return {
                "ok": True,
                "app": app or {},
                "log_id": log_id or "",
                "remote_path": canonical,
                "source": "mac",
                "warnings": warnings,
            }
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)

    def discard_download(self, token: str) -> None:
        if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
            return
        for name in (f"{token}.bin", f"{token}.json", f"{token}.part"):
            try:
                (self.root / name).unlink(missing_ok=True)
            except OSError:
                pass
