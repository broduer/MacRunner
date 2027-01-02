"""Access scopes, roles, and the managed scoped-key file for MacRunner."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import stat
import tempfile
from pathlib import Path
from typing import Any

from .util import now_iso

SCOPE_FULL = "*"
SCOPE_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,31}$")
KEY_ID_RE = re.compile(r"^[a-f0-9]{8,32}$")
KEY_FILE_NAME = "access_keys.json"
ROLE_OWNER = "owner"
ROLE_OPERATOR = "operator"
ROLE_READ_ONLY = "read-only"
KEY_FILE_ROLES = (ROLE_OPERATOR, ROLE_READ_ONLY)


class KeyFileError(Exception):
    """Raised when the scoped-key file cannot be used safely."""

    code = "key_file_invalid"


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


def normalize_role(value: Any, *, default: str = ROLE_OPERATOR) -> str:
    """Return a valid role name, or default when the value is empty or invalid."""
    if value is None or value == "":
        return default
    text = str(value).strip().lower().replace("_", "-")
    if text in (ROLE_OWNER, ROLE_OPERATOR, ROLE_READ_ONLY):
        return text
    return ""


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


def key_id_for(key: str) -> str:
    return hashlib.sha256(str(key).encode("utf-8")).hexdigest()[:12]


def key_fingerprint(key: str) -> str:
    return hashlib.sha256(str(key).encode("utf-8")).hexdigest()


def generate_key() -> str:
    return secrets.token_urlsafe(32)


def new_key_id() -> str:
    return secrets.token_hex(6)


def public_key_entry(entry: dict[str, Any]) -> dict[str, str]:
    """Return safe metadata for a key entry. The secret key is never included."""
    return {
        "id": str(entry.get("id") or ""),
        "scope": str(entry.get("scope") or ""),
        "role": str(entry.get("role") or ROLE_OPERATOR),
        "created_at": str(entry.get("created_at") or ""),
        "rotated_at": str(entry.get("rotated_at") or ""),
    }


def _key_file_error(message: str) -> KeyFileError:
    return KeyFileError(message)


def load_key_store(data_dir: Path | str) -> list[dict[str, str]]:
    """Read and strictly validate the scoped-key file.

    A missing file means there are no extra keys. Any permission, format, or
    entry problem raises KeyFileError so callers can fail closed.
    """
    path = Path(data_dir) / KEY_FILE_NAME
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return []
    except OSError:
        raise _key_file_error("The access key file could not be read.") from None
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise _key_file_error("The access key file must be a regular file.")
    if os.name == "posix":
        if hasattr(os, "getuid") and info.st_uid != os.getuid():
            raise _key_file_error("The access key file is owned by another user.")
        if stat.S_IMODE(info.st_mode) & 0o077:
            raise _key_file_error(
                "The access key file can be read by other users. Set its permissions to 600."
            )
    try:
        raw_text = path.read_text(encoding="utf-8")
        raw = json.loads(raw_text)
    except (OSError, ValueError, UnicodeDecodeError):
        raise _key_file_error("The access key file is not valid JSON.") from None
    if isinstance(raw, dict):
        entries = raw.get("keys")
        if not isinstance(entries, list):
            raise _key_file_error("The access key file must have a keys list.")
    elif isinstance(raw, list):
        entries = raw
    else:
        raise _key_file_error("The access key file must have a keys list.")
    result: list[dict[str, str]] = []
    seen_keys: set[str] = set()
    seen_ids: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise _key_file_error("The access key file has an invalid entry.")
        key = entry.get("key")
        if not isinstance(key, str):
            raise _key_file_error("The access key file has an invalid entry.")
        key = key.strip()
        if not key or len(key) > 512:
            raise _key_file_error("The access key file has an invalid entry.")
        scope_raw = entry.get("scope")
        scope = normalize_scope(scope_raw, default="")
        if not scope or scope == SCOPE_FULL:
            raise _key_file_error("Every scoped key needs a named scope.")
        role_raw = entry.get("role")
        role = normalize_role(role_raw, default=ROLE_OPERATOR)
        if role not in KEY_FILE_ROLES:
            raise _key_file_error("The access key file has an invalid role.")
        raw_id = entry.get("id")
        if raw_id is None or raw_id == "":
            key_id = key_id_for(key)
        else:
            key_id = str(raw_id).strip()
            if not KEY_ID_RE.fullmatch(key_id):
                raise _key_file_error("The access key file has an invalid key id.")
        if key in seen_keys or key_id in seen_ids:
            raise _key_file_error("The access key file has a duplicate key or id.")
        seen_keys.add(key)
        seen_ids.add(key_id)
        created_at = entry.get("created_at")
        rotated_at = entry.get("rotated_at")
        result.append(
            {
                "id": key_id,
                "key": key,
                "scope": scope,
                "role": role,
                "created_at": str(created_at) if isinstance(created_at, str) else "",
                "rotated_at": str(rotated_at) if isinstance(rotated_at, str) else "",
            }
        )
    return result


def load_scoped_keys(data_dir: Path | str) -> list[dict[str, str]]:
    """Load extra scoped keys, returning no keys when the file is not safe."""
    try:
        return load_key_store(data_dir)
    except KeyFileError:
        return []


def write_key_store(data_dir: Path | str, entries: list[dict[str, Any]]) -> Path:
    """Write the scoped-key file with user-only permissions."""
    root = Path(data_dir)
    root.mkdir(parents=True, exist_ok=True)
    path = root / KEY_FILE_NAME
    clean: list[dict[str, Any]] = []
    for entry in entries:
        clean.append(
            {
                "id": str(entry.get("id") or ""),
                "key": str(entry.get("key") or ""),
                "scope": str(entry.get("scope") or ""),
                "role": str(entry.get("role") or ROLE_OPERATOR),
                "created_at": str(entry.get("created_at") or ""),
                "rotated_at": str(entry.get("rotated_at") or ""),
            }
        )
    payload = json.dumps({"keys": clean}, indent=2, ensure_ascii=False) + "\n"
    fd, temp_name = tempfile.mkstemp(prefix=f".{KEY_FILE_NAME}.", suffix=".tmp", dir=str(root))
    try:
        try:
            os.fchmod(fd, 0o600)
        except (AttributeError, OSError):
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_name, path)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    except BaseException:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return path


def select_key_entry(entries: list[dict[str, str]], target: str) -> dict[str, str]:
    """Find one key entry by id or by unique scope."""
    text = str(target or "").strip()
    if not text:
        raise KeyFileError("Choose a key id or scope.")
    by_id = [entry for entry in entries if entry.get("id") == text]
    if len(by_id) == 1:
        return by_id[0]
    by_scope = [entry for entry in entries if entry.get("scope") == text]
    if len(by_scope) == 1:
        return by_scope[0]
    if len(by_scope) > 1:
        raise KeyFileError("More than one key has that scope. Use the key id.")
    raise KeyFileError("No scoped key matches that id or scope.")


def add_scoped_key(
    data_dir: Path | str, *, scope: str, role: str = ROLE_OPERATOR
) -> dict[str, str]:
    """Add a new scoped key and return it with the one-time secret key value."""
    clean_scope = normalize_scope(scope, default="")
    if not clean_scope or clean_scope == SCOPE_FULL:
        raise KeyFileError("Choose a named scope for a scoped key.")
    clean_role = normalize_role(role, default=ROLE_OPERATOR)
    if clean_role not in KEY_FILE_ROLES:
        raise KeyFileError("Choose the operator or read-only role.")
    entries = load_key_store(data_dir)
    key = generate_key()
    key_id = new_key_id()
    while any(entry.get("id") == key_id for entry in entries):
        key_id = new_key_id()
    entry = {
        "id": key_id,
        "key": key,
        "scope": clean_scope,
        "role": clean_role,
        "created_at": now_iso(),
        "rotated_at": "",
    }
    entries.append(entry)
    write_key_store(data_dir, entries)
    return dict(entry)


def rotate_scoped_key(
    data_dir: Path | str,
    target: str,
    *,
    scope: str | None = None,
    role: str | None = None,
) -> dict[str, str]:
    """Replace the key value for one entry and return it with the new value."""
    entries = load_key_store(data_dir)
    entry = select_key_entry(entries, target)
    if scope is not None:
        clean_scope = normalize_scope(scope, default="")
        if not clean_scope or clean_scope == SCOPE_FULL:
            raise KeyFileError("Choose a named scope for a scoped key.")
        entry["scope"] = clean_scope
    if role is not None:
        clean_role = normalize_role(role, default="")
        if clean_role not in KEY_FILE_ROLES:
            raise KeyFileError("Choose the operator or read-only role.")
        entry["role"] = clean_role
    new_key = generate_key()
    while any(existing.get("key") == new_key for existing in entries):
        new_key = generate_key()
    entry["key"] = new_key
    entry["rotated_at"] = now_iso()
    write_key_store(data_dir, entries)
    return dict(entry)


def revoke_scoped_key(data_dir: Path | str, target: str) -> dict[str, str]:
    """Remove one key entry and return safe metadata for the revoked key."""
    entries = load_key_store(data_dir)
    entry = select_key_entry(entries, target)
    remaining = [item for item in entries if item.get("id") != entry.get("id")]
    write_key_store(data_dir, remaining)
    return public_key_entry(entry)
