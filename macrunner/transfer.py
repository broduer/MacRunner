"""File transfer between this PC and the Mac over SSH."""

from __future__ import annotations

import os
import re
import secrets
import shutil
import time
from pathlib import Path, PurePosixPath
from typing import Any

from .remote import RemoteError, _remote_path_expression, parse_remote_error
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

    def __init__(self, data_dir: Path, runtime: Any, uploads: Any):
        self.data_dir = Path(data_dir)
        self.runtime = runtime
        self.uploads = uploads
        self.root = self.data_dir / "tmp" / "transfers"
        self.root.mkdir(parents=True, exist_ok=True)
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

    def send_uploaded(self, session_id: str, folder: str = "MacRunner", *, open_after: bool = False) -> dict[str, Any]:
        self.runtime.require_online()
        meta, source, _directory = self.uploads.prepare_commit(session_id)
        if meta.get("kind") != "file":
            raise TransferError("Only one file can be sent at a time. Upload a single file to send.", code="invalid_transfer", status=400)
        host = self.runtime.get_host()
        try:
            result = host.send_file(source, folder=folder)
            if open_after:
                remote_path = str(result.get("remote_path") or f"~/{result.get('folder') or folder}/{result.get('filename') or source.name}")
                opened = host.run(f"open {_remote_path_expression(remote_path)}", timeout=60)
                if not opened.ok:
                    raise RemoteError(parse_remote_error(opened))
                result = {**result, "opened": True}
        except RemoteError:
            self.runtime.invalidate()
            raise
        self.uploads.discard(session_id)
        return {"ok": True, **result}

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

    def discard_download(self, token: str) -> None:
        if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
            return
        for name in (f"{token}.bin", f"{token}.json", f"{token}.part"):
            try:
                (self.root / name).unlink(missing_ok=True)
            except OSError:
                pass
