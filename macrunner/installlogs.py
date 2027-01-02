"""Persistent install logs that users can list, view, and export."""

from __future__ import annotations

import re
import secrets
import shutil
import threading
import time
from pathlib import Path
from typing import Any

from .access import SCOPE_FULL, record_scope
from .util import atomic_write_json, now_iso, read_json

LOG_ID_RE = re.compile(r"^[a-f0-9]{16}$")
MAX_LOGS = 100
MAX_LOG_BYTES = 512 * 1024
TRUNCATED_LINE = "\n[Log truncated: size limit reached]\n"


class InstallLogStore:
    def __init__(self, data_dir: Path):
        self.root = Path(data_dir) / "logs" / "installs"
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _meta_path(self, log_id: str) -> Path:
        return self.root / f"{log_id}.json"

    def _log_path(self, log_id: str) -> Path:
        return self.root / f"{log_id}.log"

    @staticmethod
    def _valid_id(log_id: Any) -> bool:
        return isinstance(log_id, str) and bool(LOG_ID_RE.fullmatch(log_id))

    @staticmethod
    def _sort_key(meta: dict[str, Any]) -> tuple[str, int, str]:
        try:
            created_ns = int(meta.get("created_ns") or 0)
        except (TypeError, ValueError):
            created_ns = 0
        return (str(meta.get("started_at") or ""), created_ns, str(meta.get("id") or ""))

    def _next_created_ns_locked(self) -> int:
        highest = 0
        try:
            meta_files = list(self.root.glob("*.json"))
        except OSError:
            meta_files = []
        for path in meta_files:
            meta = self._read_meta(path.stem)
            if meta is None:
                continue
            try:
                highest = max(highest, int(meta.get("created_ns") or 0))
            except (TypeError, ValueError):
                pass
        return max(time.time_ns(), highest + 1)

    @staticmethod
    def _public(meta: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": meta["id"],
            "filename": meta.get("filename") or f"macrunner-install-{meta['id']}.log",
            "source_name": meta.get("source_name") or "Install",
            "kind": meta.get("kind") or "install",
            "status": meta.get("status") or "running",
            "started_at": meta.get("started_at") or "",
            "updated_at": meta.get("updated_at") or "",
            "finished_at": meta.get("finished_at") or "",
            "error_code": meta.get("error_code") or "",
            "error_message": meta.get("error_message") or "",
            "app_id": meta.get("app_id") or "",
            "app_name": meta.get("app_name") or "",
            "truncated": bool(meta.get("truncated")),
            "scope": record_scope(meta),
        }

    def _write_meta_locked(self, meta: dict[str, Any]) -> None:
        atomic_write_json(self._meta_path(str(meta["id"])), meta)

    def _read_meta(self, log_id: str) -> dict[str, Any] | None:
        if not self._valid_id(log_id):
            return None
        meta = read_json(self._meta_path(log_id), None)
        if not isinstance(meta, dict) or meta.get("id") != log_id:
            return None
        return meta

    def _append_locked(self, log_id: str, text: str) -> None:
        meta = self._read_meta(log_id)
        if meta is None:
            return
        path = self._log_path(log_id)
        try:
            current_size = path.stat().st_size if path.is_file() else 0
        except OSError:
            current_size = 0
        if meta.get("truncated"):
            return
        data = text.encode("utf-8", "replace")
        if current_size + len(data) > MAX_LOG_BYTES:
            try:
                with path.open("ab") as handle:
                    handle.write(TRUNCATED_LINE.encode("utf-8"))
            except OSError:
                pass
            meta["truncated"] = True
        else:
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("ab") as handle:
                    handle.write(data)
            except OSError:
                return
        meta["updated_at"] = now_iso()
        self._write_meta_locked(meta)

    def _prune_locked(self) -> None:
        entries: list[dict[str, Any]] = []
        try:
            meta_files = list(self.root.glob("*.json"))
        except OSError:
            return
        for path in meta_files:
            log_id = path.stem
            meta = self._read_meta(log_id)
            if meta is not None:
                entries.append(meta)
        entries.sort(key=self._sort_key, reverse=True)
        for meta in entries[MAX_LOGS:]:
            if meta.get("status") == "running":
                continue
            log_id = str(meta["id"])
            for path in (self._meta_path(log_id), self._log_path(log_id)):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass

    def prune(self) -> None:
        with self._lock:
            self._prune_locked()

    def start(self, *, source_name: str, kind: str = "install", scope: str = SCOPE_FULL) -> str:
        now = now_iso()
        log_id = secrets.token_hex(8)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
        filename = f"macrunner-install-{stamp}-{log_id}.log"
        source = str(source_name or "Install").strip()[:240] or "Install"
        header = (
            "MacRunner install log\n"
            f"ID: {log_id}\n"
            f"Started: {now}\n"
            f"Source: {source}\n"
            f"Kind: {kind}\n"
            "----------------\n"
        )
        meta: dict[str, Any] = {
            "id": log_id,
            "filename": filename,
            "source_name": source,
            "kind": kind,
            "scope": record_scope({"scope": scope}),
            "status": "running",
            "started_at": now,
            "updated_at": now,
            "finished_at": "",
            "error_code": "",
            "error_message": "",
            "app_id": "",
            "app_name": "",
            "truncated": False,
        }
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            meta["created_ns"] = self._next_created_ns_locked()
            try:
                self._log_path(log_id).write_bytes(header.encode("utf-8"))
            except OSError:
                pass
            self._write_meta_locked(meta)
            self._prune_locked()
        return log_id

    def append(self, log_id: str, message: str) -> None:
        text = str(message or "").strip()
        if not text or not self._valid_id(log_id):
            return
        line = f"[{now_iso()}] {text[:2000]}\n"
        with self._lock:
            self._append_locked(log_id, line)

    def finish(
        self,
        log_id: str,
        *,
        status: str,
        app: dict[str, Any] | None = None,
        error_code: str = "",
        error_message: str = "",
    ) -> None:
        if not self._valid_id(log_id):
            return
        now = now_iso()
        lines = [f"[{now}] Status: {status}\n"]
        if isinstance(app, dict):
            name = str(app.get("name") or "").strip()
            app_id = str(app.get("id") or "").strip()
            if name or app_id:
                lines.append(f"[{now}] App: {name} ({app_id})\n")
        if error_message:
            code = str(error_code or "install_failed")
            lines.append(f"[{now}] Error ({code}): {str(error_message)[:2000]}\n")
        with self._lock:
            meta = self._read_meta(log_id)
            if meta is None:
                return
            for line in lines:
                self._append_locked(log_id, line)
            meta = self._read_meta(log_id) or meta
            meta.update(
                {
                    "status": "done" if status == "done" else "error",
                    "finished_at": now,
                    "updated_at": now,
                    "error_code": str(error_code or "")[:80],
                    "error_message": str(error_message or "")[:500],
                }
            )
            if isinstance(app, dict):
                meta["app_id"] = str(app.get("id") or "")
                meta["app_name"] = str(app.get("name") or "")
            self._write_meta_locked(meta)
            self._prune_locked()

    def list_logs(self, limit: int = 20) -> list[dict[str, Any]]:
        try:
            limit = max(1, min(int(limit), MAX_LOGS))
        except (TypeError, ValueError):
            limit = 20
        with self._lock:
            self._prune_locked()
            entries: list[dict[str, Any]] = []
            for path in self.root.glob("*.json"):
                meta = self._read_meta(path.stem)
                if meta is not None:
                    entries.append(meta)
        entries.sort(key=self._sort_key, reverse=True)
        return [self._public(meta) for meta in entries[:limit]]

    def get(self, log_id: str) -> dict[str, Any] | None:
        with self._lock:
            meta = self._read_meta(log_id)
            return self._public(meta) if meta is not None else None

    def read(self, log_id: str) -> dict[str, Any] | None:
        with self._lock:
            meta = self._read_meta(log_id)
            if meta is None:
                return None
            try:
                content = self._log_path(log_id).read_text(encoding="utf-8", errors="replace")
            except OSError:
                content = ""
            return {"log": self._public(meta), "content": content}

    def export_path(self, log_id: str) -> tuple[Path, str] | None:
        with self._lock:
            meta = self._read_meta(log_id)
            if meta is None:
                return None
            path = self._log_path(log_id)
            if not path.is_file():
                return None
            return path, str(self._public(meta)["filename"])

    def export_to(self, log_id: str, destination: Path) -> Path:
        item = self.export_path(log_id)
        if item is None:
            raise FileNotFoundError(log_id)
        source, _filename = item
        target = Path(destination)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        return target
