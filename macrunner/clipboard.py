"""Mac clipboard text validation and the display clipboard API."""

from __future__ import annotations

from typing import Any, Protocol

from .remote import RemoteError
from .util import AppError

MAX_CLIPBOARD_CHARS = 64000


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


def handle_clipboard_api(handler: ClipboardApiHandler, method: str, path: str, app: Any) -> bool:
    """Handle the display clipboard API for the clipboard panel."""
    if path != "/api/display/clipboard":
        return False
    if method == "GET":
        try:
            text = validate_clipboard_result(app.runtime.get_host().read_clipboard())
        except ValueError as exc:
            raise AppError(str(exc), code="bad_request", status=400) from None
        except RemoteError as exc:
            raise RemoteError(f"Could not read the clipboard from the Mac. {exc.message}") from None
        handler._send_json(200, {"ok": True, "text": text, "characters": len(text)})
        return True
    if method == "POST":
        body = handler._read_json()
        try:
            text = validate_clipboard_text(body.get("text"))
        except ValueError as exc:
            raise AppError(str(exc), code="bad_request", status=400) from None
        try:
            app.runtime.get_host().copy_to_clipboard(text)
        except RemoteError as exc:
            raise RemoteError(f"Could not copy the text to the Mac clipboard. {exc.message}") from None
        handler._send_json(200, {"ok": True, "characters": len(text)})
        return True
    return False
