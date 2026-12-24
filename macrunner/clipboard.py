"""Mac clipboard text validation and the display clipboard API."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Protocol

from .util import AppError, RemoteError, atomic_write_json, now_iso, read_json

LOG = logging.getLogger("macrunner.clipboard")
MAX_CLIPBOARD_CHARS = 64000
CLIPBOARD_STATUS_FILE = "clipboard_status.json"


class ClipboardApiHandler(Protocol):
    def _read_json(self) -> dict[str, Any]: ...

    def _send_json(self, status: int, payload: Any) -> None: ...


def validate_clipboard_text(text: object) -> str:
    """Check clipboard text before it goes to the Mac. Raises ValueError with a user message."""
    if not isinstance(text, str) or not text.strip():
        raise ValueError("Enter text to send to the Mac clipboard.")
    return validate_clipboard_result(text)


def validate_clipboard_result(text: object) -> str:
    """Check clipboard text from the Mac or the display. Raises ValueError with a user message."""
    if not isinstance(text, str):
        raise ValueError("The clipboard text is not valid.")
    if "\x00" in text:
        raise ValueError("The clipboard text has a null character. Remove it and try again.")
    if len(text) > MAX_CLIPBOARD_CHARS:
        raise ValueError(f"The clipboard text is too long. Use {MAX_CLIPBOARD_CHARS:,} characters or fewer.")
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        raise ValueError("The clipboard text has invalid characters. Remove them and try again.") from None
    return text


def clipboard_status_path(data_dir: str | Path) -> Path:
    return Path(data_dir) / CLIPBOARD_STATUS_FILE


def last_clipboard_status(data_dir: str | Path) -> dict[str, Any] | None:
    """Return the last saved clipboard panel status, or None when none was saved yet."""
    data = read_json(clipboard_status_path(data_dir), None)
    return dict(data) if isinstance(data, dict) else None


def empty_clipboard_status() -> dict[str, Any]:
    """Return the placeholder saved in the support bundle when no status exists yet."""
    return {
        "ok": None,
        "action": "",
        "updated_at": "",
        "characters": 0,
        "error": "",
        "note": "No clipboard status has been saved yet.",
    }


def record_clipboard_status(
    data_dir: str | Path | None,
    *,
    action: str,
    ok: bool,
    characters: int = 0,
    error: str = "",
) -> None:
    """Save the last clipboard panel result for the support bundle."""
    if not data_dir:
        return
    payload = {
        "updated_at": now_iso(),
        "action": str(action or ""),
        "ok": bool(ok),
        "characters": max(0, int(characters or 0)),
        "error": str(error or ""),
    }
    try:
        atomic_write_json(clipboard_status_path(data_dir), payload)
    except OSError:
        LOG.warning("MacRunner could not save the last clipboard status.", exc_info=True)


def handle_clipboard_api(handler: ClipboardApiHandler, method: str, path: str, app: Any) -> bool:
    """Handle the display clipboard API for the clipboard panel."""
    if path != "/api/display/clipboard":
        return False
    if method == "GET":
        try:
            text = validate_clipboard_result(app.runtime.get_host().read_clipboard())
        except ValueError as exc:
            message = str(exc)
            record_clipboard_status(getattr(app, "data_dir", None), action="read", ok=False, error=message)
            raise AppError(message, code="bad_request", status=400) from None
        except RemoteError as exc:
            message = f"Could not read the clipboard from the Mac. {exc.message}"
            record_clipboard_status(getattr(app, "data_dir", None), action="read", ok=False, error=message)
            raise RemoteError(message) from None
        except AppError as exc:
            message = f"Could not read the clipboard from the Mac. {exc.message}"
            record_clipboard_status(getattr(app, "data_dir", None), action="read", ok=False, error=message)
            raise AppError(message, code=exc.code, status=exc.status, detail=exc.detail) from exc
        record_clipboard_status(getattr(app, "data_dir", None), action="read", ok=True, characters=len(text))
        handler._send_json(200, {"ok": True, "text": text, "characters": len(text)})
        return True
    if method == "POST":
        body = handler._read_json()
        try:
            text = validate_clipboard_text(body.get("text"))
        except ValueError as exc:
            message = str(exc)
            record_clipboard_status(getattr(app, "data_dir", None), action="send", ok=False, error=message)
            raise AppError(message, code="bad_request", status=400) from None
        try:
            app.runtime.get_host().copy_to_clipboard(text)
        except RemoteError as exc:
            message = f"Could not copy the text to the Mac clipboard. {exc.message}"
            record_clipboard_status(getattr(app, "data_dir", None), action="send", ok=False, error=message)
            raise RemoteError(message) from None
        except AppError as exc:
            message = f"Could not copy the text to the Mac clipboard. {exc.message}"
            record_clipboard_status(getattr(app, "data_dir", None), action="send", ok=False, error=message)
            raise AppError(message, code=exc.code, status=exc.status, detail=exc.detail) from exc
        record_clipboard_status(getattr(app, "data_dir", None), action="send", ok=True, characters=len(text))
        handler._send_json(200, {"ok": True, "characters": len(text)})
        return True
    return False
