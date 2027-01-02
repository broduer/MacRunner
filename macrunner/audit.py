"""Audit log for actions taken by scoped keys."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import threading
from pathlib import Path
from typing import Any

from .util import now_iso

AUDIT_FILE_NAME = "access_audit.json"
DEFAULT_AUDIT_LIMIT = 100
MAX_AUDIT_ENTRIES = 1000


def _clean_text(value: Any, limit: int = 200) -> str:
    text = str(value or "").replace("\r", " ").replace("\n", " ").strip()
    return text[:limit]


class AuditLog:
    """Small, user-only JSON audit log for scoped-key actions."""

    def __init__(self, data_dir: Path | str, *, max_entries: int = MAX_AUDIT_ENTRIES) -> None:
        self.path = Path(data_dir) / AUDIT_FILE_NAME
        self.max_entries = max(1, int(max_entries))
        self._lock = threading.Lock()

    def _read_unlocked(self) -> list[dict[str, Any]]:
        try:
            info = os.lstat(self.path)
            if not stat.S_ISREG(info.st_mode):
                return []
            with self.path.open("r", encoding="utf-8") as handle:
                raw = json.load(handle)
        except (FileNotFoundError, OSError, ValueError, UnicodeDecodeError):
            return []
        if not isinstance(raw, list):
            return []
        entries = [entry for entry in raw if isinstance(entry, dict)]
        return entries[-self.max_entries :]

    def record(
        self,
        *,
        scope: str,
        action: str,
        result: str,
        role: str = "",
        key_id: str = "",
        status: int = 0,
    ) -> dict[str, Any]:
        entry = {
            "time": now_iso(),
            "scope": _clean_text(scope, 64),
            "role": _clean_text(role, 32),
            "key_id": _clean_text(key_id, 32),
            "action": _clean_text(action, 320),
            "result": _clean_text(result, 80),
            "status": int(status),
        }
        with self._lock:
            entries = self._read_unlocked()
            entries.append(entry)
            entries = entries[-self.max_entries :]
            payload = json.dumps(entries, indent=2, ensure_ascii=False) + "\n"
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, temp_name = tempfile.mkstemp(
                prefix=f".{AUDIT_FILE_NAME}.", suffix=".tmp", dir=str(self.path.parent)
            )
            try:
                try:
                    os.fchmod(fd, 0o600)
                except (AttributeError, OSError):
                    pass
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(payload)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(temp_name, self.path)
                try:
                    os.chmod(self.path, 0o600)
                except OSError:
                    pass
            except BaseException:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass
                raise
        return entry

    def list(self, limit: int = DEFAULT_AUDIT_LIMIT) -> list[dict[str, Any]]:
        try:
            count = max(1, int(limit))
        except (TypeError, ValueError):
            count = DEFAULT_AUDIT_LIMIT
        with self._lock:
            entries = self._read_unlocked()
        return list(reversed(entries[-count:]))
