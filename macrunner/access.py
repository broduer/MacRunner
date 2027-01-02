"""Access scopes for MacRunner access keys."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .util import read_json

SCOPE_FULL = "*"
SCOPE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
KEY_FILE_NAME = "access_keys.json"


def normalize_scope(value: Any, *, default: str = SCOPE_FULL) -> str:
    """Return a valid scope name, '*' for full scope, or default when invalid."""
    if value is None or value == "":
        return default
    text = str(value).strip().lower()
    if text == SCOPE_FULL:
        return SCOPE_FULL
    if SCOPE_RE.fullmatch(text):
        return text
    return default


def record_scope(record: Any) -> str:
    """Return the scope of a saved job, log, or queue record.

    Older records have no scope field. They keep full-scope access.
    Invalid scope text is never widened to full scope.
    """
    if not isinstance(record, dict):
        return SCOPE_FULL
    if "scope" not in record or record.get("scope") in (None, ""):
        return SCOPE_FULL
    text = str(record.get("scope") or "").strip().lower()
    if text == SCOPE_FULL:
        return SCOPE_FULL
    if SCOPE_RE.fullmatch(text):
        return text
    return ""


def scope_allows(grant_scope: str, target_scope: str) -> bool:
    """Return True when a key scope can use a target scope."""
    if grant_scope == SCOPE_FULL:
        return True
    return bool(grant_scope) and grant_scope == target_scope


def load_scoped_keys(data_dir: Path | str) -> list[dict[str, str]]:
    """Load extra scoped access keys from the data folder.

    The file is optional. Existing setups keep working with the single
    full-scope server key from server_state.json.
    """
    raw = read_json(Path(data_dir) / KEY_FILE_NAME, None)
    entries = raw.get("keys") if isinstance(raw, dict) else raw
    if not isinstance(entries, list):
        return []
    result: list[dict[str, str]] = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        key = str(entry.get("key") or "").strip()
        if not key or len(key) > 512:
            continue
        scope = normalize_scope(entry.get("scope"), default="")
        if not scope:
            continue
        result.append({"key": key, "scope": scope})
    return result
