"""Mac clipboard text validation and the display clipboard API."""

from __future__ import annotations

import logging
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from .util import AppError, RemoteError, atomic_write_json, now_iso, read_json

LOG = logging.getLogger("macrunner.clipboard")
MAX_CLIPBOARD_CHARS = 64000
CLIPBOARD_STATUS_FILE = "clipboard_status.json"
CLIPBOARD_STALE_MS = 9000
CLIPBOARD_STATUS_HISTORY_LIMIT = 20
CLIPBOARD_PANEL_STATES = ("idle", "fresh", "stale", "failed", "paused", "paused_failed")
_EMPTY_PANEL_FIELDS: dict[str, Any] = {
    "state": "",
    "line": "",
    "changed_at": "",
    "paused": False,
    "last_refresh_at": "",
    "last_error": "",
    "paused_at": "",
    "error_at": "",
    "history": [],
}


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


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _iso_text(value: datetime) -> str:
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _parse_iso(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def format_refresh_age(age_ms: float) -> str:
    """Format the elapsed time since a refresh with the same words as the clipboard panel."""
    if not isinstance(age_ms, (int, float)) or not math.isfinite(age_ms) or age_ms < 1000:
        return "just now"
    seconds = max(0, int(age_ms // 1000))
    if seconds < 60:
        return f"{seconds}s ago"
    minutes = seconds // 60
    if minutes < 60:
        return f"{minutes}m {seconds % 60}s ago"
    hours = minutes // 60
    return f"{hours}h {minutes % 60}m ago"


def render_clipboard_panel(status: dict[str, Any], *, now: datetime | None = None) -> dict[str, str]:
    """Return the clipboard panel refresh state and line for the saved state at this time."""
    current = now or _utcnow()
    paused = bool(status.get("paused"))
    last_refresh = _parse_iso(status.get("last_refresh_at"))
    last_error = str(status.get("last_error") or "").strip()
    reason = last_error.rstrip(".")
    age_text = ""
    if last_refresh is not None:
        age_text = format_refresh_age((current - last_refresh).total_seconds() * 1000)
    last_good = f" Last good refresh {age_text}." if last_refresh is not None else ""
    if paused:
        if last_error:
            return {"state": "paused_failed", "line": f"Refresh paused. Refresh failed: {reason}.{last_good}"}
        if last_refresh is None:
            return {"state": "paused", "line": "Refresh paused. Mac clipboard has not refreshed yet."}
        return {"state": "paused", "line": f"Refresh paused. Last refreshed {age_text}."}
    if last_error:
        return {"state": "failed", "line": f"Refresh failed: {reason}.{last_good}"}
    if last_refresh is None:
        return {"state": "idle", "line": "Mac clipboard has not refreshed yet."}
    if (current - last_refresh).total_seconds() * 1000 >= CLIPBOARD_STALE_MS:
        return {"state": "stale", "line": f"Mac clipboard refresh is stale. Last refreshed {age_text}."}
    return {"state": "fresh", "line": f"Mac clipboard refreshed {age_text}."}


def last_clipboard_status(data_dir: str | Path) -> dict[str, Any] | None:
    """Return the last saved clipboard status, or None when none was saved yet."""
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
        **_EMPTY_PANEL_FIELDS,
        "history": [],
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
    """Save the last clipboard read or send result, keeping any saved panel state."""
    if not data_dir:
        return
    existing = last_clipboard_status(data_dir) or {}
    payload = dict(existing)
    payload.pop("note", None)
    payload.update(
        {
            "updated_at": now_iso(),
            "action": str(action or ""),
            "ok": bool(ok),
            "characters": max(0, int(characters or 0)),
            "error": str(error or ""),
        }
    )
    try:
        atomic_write_json(clipboard_status_path(data_dir), payload)
    except OSError:
        LOG.warning("MacRunner could not save the last clipboard status.", exc_info=True)


def record_clipboard_panel_status(
    data_dir: str | Path | None, payload: Any, *, now: datetime | None = None
) -> dict[str, Any]:
    """Save one clipboard panel refresh status change and return the saved status."""
    if not isinstance(payload, dict):
        raise AppError("Clipboard status must be a JSON object.", code="bad_request", status=400)
    paused = payload.get("paused")
    if not isinstance(paused, bool):
        raise AppError("paused must be true or false.", code="bad_request", status=400)
    last_error = payload.get("last_error", "")
    if not isinstance(last_error, str):
        raise AppError("last_error must be text.", code="bad_request", status=400)
    last_error = last_error.strip()
    if len(last_error) > 2000:
        raise AppError("last_error is too long.", code="bad_request", status=400)
    last_refresh_text = payload.get("last_refresh_at", "")
    if not isinstance(last_refresh_text, str):
        raise AppError("last_refresh_at must be text.", code="bad_request", status=400)
    last_refresh_at = _parse_iso(last_refresh_text)
    if last_refresh_text.strip() and last_refresh_at is None:
        raise AppError("last_refresh_at must be an ISO date.", code="bad_request", status=400)
    normalized_refresh = (
        last_refresh_at.isoformat(timespec="milliseconds").replace("+00:00", "Z") if last_refresh_at else ""
    )

    current = now or _utcnow()
    now_text = _iso_text(current)
    existing = last_clipboard_status(data_dir) if data_dir else None
    existing = dict(existing) if existing else {}
    existing.pop("note", None)
    status = {**_EMPTY_PANEL_FIELDS, **existing}
    previous_state = str(status.get("state") or "")
    previous_paused = bool(status.get("paused"))
    previous_error = str(status.get("last_error") or "").strip()
    previous_refresh = str(status.get("last_refresh_at") or "")
    rendered = render_clipboard_panel(
        {"paused": paused, "last_error": last_error, "last_refresh_at": normalized_refresh},
        now=current,
    )
    changed = (
        previous_state not in CLIPBOARD_PANEL_STATES
        or rendered["state"] != previous_state
        or paused != previous_paused
        or last_error != previous_error
        or normalized_refresh != previous_refresh
    )
    if changed:
        state_changed = previous_state not in CLIPBOARD_PANEL_STATES or rendered["state"] != previous_state
        paused_at = status.get("paused_at") or ""
        if paused and (not previous_paused or not paused_at):
            paused_at = now_text
        if not paused:
            paused_at = ""
        error_at = status.get("error_at") or ""
        if last_error and (not previous_error or previous_error != last_error):
            error_at = now_text
        if not last_error:
            error_at = ""
        changed_at = now_text if state_changed else str(status.get("changed_at") or now_text)
        history = status.get("history") if isinstance(status.get("history"), list) else []
        history = [dict(item) for item in history if isinstance(item, dict)]
        if state_changed or last_error != previous_error:
            history.append(
                {
                    "state": rendered["state"],
                    "line": rendered["line"],
                    "changed_at": changed_at,
                    "paused": paused,
                    "last_error": last_error,
                    "last_refresh_at": normalized_refresh,
                }
            )
            history = history[-CLIPBOARD_STATUS_HISTORY_LIMIT:]
        status.update(
            {
                "updated_at": now_text,
                "changed_at": changed_at,
                "state": rendered["state"],
                "line": rendered["line"],
                "paused": paused,
                "last_refresh_at": normalized_refresh,
                "last_error": last_error,
                "paused_at": paused_at,
                "error_at": error_at,
                "history": history,
            }
        )
        if not str(existing.get("action") or ""):
            failed = rendered["state"] in ("failed", "paused_failed")
            status["action"] = "state"
            status["ok"] = not failed
            status["characters"] = 0
            status["error"] = last_error if failed else ""
    else:
        status["state"] = rendered["state"]
        status["line"] = rendered["line"]
    if data_dir:
        try:
            atomic_write_json(clipboard_status_path(data_dir), status)
        except OSError:
            LOG.warning("MacRunner could not save the clipboard panel status.", exc_info=True)
    return dict(status)


def clipboard_status_for_bundle(
    data_dir: str | Path | None, *, now: datetime | None = None
) -> dict[str, Any] | None:
    """Return the last clipboard status with the panel line rendered at bundle time."""
    if not data_dir:
        return None
    status = last_clipboard_status(data_dir)
    if status is None:
        return None
    if "paused" in status or status.get("state") in CLIPBOARD_PANEL_STATES:
        current = now or _utcnow()
        rendered = render_clipboard_panel(status, now=current)
        previous_state = str(status.get("state") or "")
        history = status.get("history") if isinstance(status.get("history"), list) else []
        history = [dict(item) for item in history if isinstance(item, dict)]
        status["state"] = rendered["state"]
        status["line"] = rendered["line"]
        if rendered["state"] != previous_state:
            changed_at = _iso_text(current)
            status["changed_at"] = changed_at
            history.append(
                {
                    "state": rendered["state"],
                    "line": rendered["line"],
                    "changed_at": changed_at,
                    "paused": bool(status.get("paused")),
                    "last_error": str(status.get("last_error") or "").strip(),
                    "last_refresh_at": str(status.get("last_refresh_at") or ""),
                }
            )
            status["history"] = history[-CLIPBOARD_STATUS_HISTORY_LIMIT:]
            if data_dir:
                try:
                    atomic_write_json(clipboard_status_path(data_dir), status)
                except OSError:
                    LOG.warning("MacRunner could not save the clipboard panel status.", exc_info=True)
        else:
            status["history"] = history[-CLIPBOARD_STATUS_HISTORY_LIMIT:]
    return status


def handle_clipboard_api(handler: ClipboardApiHandler, method: str, path: str, app: Any) -> bool:
    """Handle the display clipboard API for the clipboard panel."""
    if path == "/api/display/clipboard/status":
        if method != "POST":
            return False
        body = handler._read_json()
        saved = record_clipboard_panel_status(getattr(app, "data_dir", None), body)
        handler._send_json(200, {"ok": True, "status": saved})
        return True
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
