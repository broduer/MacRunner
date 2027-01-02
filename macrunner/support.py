"""Build one redacted support bundle for troubleshooting."""

from __future__ import annotations

import io
import json
import os
import re
import time
import zipfile
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote, quote_plus

from . import __version__
from .clipboard import empty_clipboard_status
from .qemu import OSK_RE
from .util import default_data_dir, now_iso

BUNDLE_PREFIX = "macrunner-support"
RECENT_INSTALL_LOG_LIMIT = 10
MAX_SUPPORT_LOG_BYTES = 2 * 1024 * 1024
EMPTY_LOG_TEXT = "No log entries recorded yet.\n"
PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.DOTALL,
)
URL_KEY_RE = re.compile(r"(?i)([?&]key=)[^&\s\"'<>]+")
URL_SENSITIVE_RE = re.compile(
    r"(?i)([?&](?:access[_-]?token|refresh[_-]?token|id[_-]?token|token|api[_-]?key|apikey|key|password|passwd|secret|client[_-]?secret|authorization)=)[^&\s\"'<>]+"
)
AUTH_HEADER_RE = re.compile(
    r"(?i)\b(authorization\s*[:=]\s*)(?:(?:bearer|basic|token)\s+)?(?:\"[^\"]*\"|'[^']*'|[^\s,;]+)"
)
BEARER_RE = re.compile(r"(?i)\b(bearer)\s+(?:\"[^\"]*\"|'[^']*'|[A-Za-z0-9._~+/=-]{4,})")
BASIC_RE = re.compile(
    r"(?i)\b(basic)\s+(?=[A-Za-z0-9._~+/=-]*(?:[0-9+/=]|[a-z][A-Z]|[A-Z][a-z]+[A-Z]))(?:\"[^\"]*\"|'[^']*'|[A-Za-z0-9._~+/=-]{6,})"
)
SENSITIVE_ASSIGN_RE = re.compile(
    r"(?i)\b(?P<key>(?:[A-Za-z0-9]+[_-])*(?:access[_-]?key|api[_-]?key|apikey|private[_-]?key|session[_-]?id|"
    r"refresh[_-]?token|access[_-]?token|id[_-]?token|client[_-]?secret|authorization|password|passwd|secret|token|key|osk|pass|pwd|credential))"
    r"(?P<sep>\s*[:=]\s*)(?:\"[^\"]*\"|'[^']*'|[^\s,;&]+)"
)
SENSITIVE_KEY_WORDS = {
    "token",
    "accesstoken",
    "refreshtoken",
    "idtoken",
    "password",
    "passwd",
    "secret",
    "clientsecret",
    "authorization",
    "key",
    "apikey",
    "accesskey",
    "osk",
    "pass",
    "pwd",
    "credential",
    "credentials",
    "cookie",
}
ENV_SECRET_WORDS = {
    "TOKEN",
    "PASSWORD",
    "PASSWD",
    "SECRET",
    "SECRETS",
    "CREDENTIAL",
    "CREDENTIALS",
    "COOKIE",
    "PASS",
    "PWD",
    "OSK",
    "AUTH",
}
REDACTED_LOCAL_PATH = "[local path]"
PATH_START_RE = re.compile(r"(?<![A-Za-z0-9_:/~])(?:[A-Za-z]:[\\/]|\\\\|/)")
REMOTE_MAC_PATH_RE = re.compile(r"^/(?:Applications|Library|System|Volumes|usr|bin|sbin)(?:/|$)")
PATH_EXT_RE = re.compile(r"(?i)^[^\s/\\]+\.[A-Za-z0-9]{1,10}$")
_PATH_STOP_CHARS = "\"'<>|\r\n"


def _mask_assignment(match: re.Match[str]) -> str:
    return f"{match.group('key')}{match.group('sep')}***"


def _redact_auth_and_assignments(text: str) -> str:
    result = AUTH_HEADER_RE.sub(r"\1***", text)
    result = BEARER_RE.sub(r"\1 ***", result)
    result = BASIC_RE.sub(r"\1 ***", result)
    return SENSITIVE_ASSIGN_RE.sub(_mask_assignment, result)


def is_sensitive_key(key: Any) -> bool:
    """Return True when a job field name likely holds a secret."""
    text = str(key or "")
    if not text:
        return False
    normalized = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", text)
    parts = [part for part in re.split(r"[^A-Za-z0-9]+", normalized.lower()) if part]
    if any(part in SENSITIVE_KEY_WORDS for part in parts):
        return True
    return "session" in parts and "id" in parts


def _env_name_is_sensitive(name: Any) -> bool:
    parts = [part for part in re.split(r"[^A-Za-z0-9]+", str(name or "").upper()) if part]
    if any(part in ENV_SECRET_WORDS for part in parts):
        return True
    pairs = set(zip(parts, parts[1:]))
    if pairs & {("API", "KEY"), ("ACCESS", "KEY"), ("PRIVATE", "KEY"), ("AUTH", "KEY")}:
        return True
    return bool(parts and parts[-1] == "KEY" and not any(part in {"PUBLIC", "SORT", "MAP", "PRIMARY", "FOREIGN"} for part in parts))


def env_secret_values() -> tuple[str, ...]:
    """Collect sensitive environment values for job output redaction."""
    values = [
        value
        for name, value in os.environ.items()
        if _env_name_is_sensitive(name) and isinstance(value, str) and len(value) >= 4
    ]
    unique: list[str] = []
    seen: set[str] = set()
    for value in sorted(values, key=len, reverse=True):
        if value not in seen:
            seen.add(value)
            unique.append(value)
    return tuple(unique)


def _is_absolute_path(value: str) -> bool:
    return bool(
        value.startswith("/")
        or value.startswith("\\\\")
        or re.match(r"^[A-Za-z]:[\\/]", value)
    )


def _path_roots() -> list[str]:
    candidates: list[Any] = []
    for candidate in (default_data_dir(), Path.home(), Path.cwd()):
        try:
            candidates.append(candidate)
        except Exception:
            continue
    for value in os.environ.values():
        if not isinstance(value, str):
            continue
        raw = value.strip()
        if len(raw) > 1 and "\n" not in raw and "\r" not in raw and _is_absolute_path(raw):
            candidates.append(raw)
    roots: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        try:
            raw = str(candidate)
        except Exception:
            continue
        if len(raw) <= 1 or raw in ("/", "\\"):
            continue
        if not re.fullmatch(r"[A-Za-z]:[\\/]", raw):
            stripped = raw.rstrip("/\\")
            raw = stripped if len(stripped) > 1 else raw
        variants = {raw}
        if "\\" in raw:
            variants.add(raw.replace("\\", "/"))
        if "/" in raw:
            variants.add(raw.replace("/", "\\"))
        for variant in variants:
            if len(variant) > 1 and variant not in seen:
                seen.add(variant)
                roots.append(variant)
    return sorted(roots, key=len, reverse=True)


def _continues_path(accumulated: str, token: str) -> bool:
    if not token:
        return False
    if accumulated.endswith(("/", "\\")):
        return True
    if "/" in token or "\\" in token:
        return True
    return bool(PATH_EXT_RE.match(token))


def redact_local_paths(text: Any) -> str:
    """Replace absolute local paths, including paths with spaces, with [local path]."""
    result = str(text or "")
    for root in _path_roots():
        pattern = re.compile(
            r"(?<![A-Za-z0-9_])"
            + re.escape(root)
            + r"(?:[\\/][^\s\"'<>|,;]*)?(?![A-Za-z0-9_])"
        )
        result = pattern.sub(REDACTED_LOCAL_PATH, result)
    out: list[str] = []
    pos = 0
    n = len(result)
    while pos < n:
        match = PATH_START_RE.search(result, pos)
        if match is None:
            out.append(result[pos:])
            break
        start = match.start()
        end = start
        while end < n and result[end] not in " \t" and result[end] not in _PATH_STOP_CHARS:
            end += 1
        first = result[start:end]
        if first in ("/", "\\", "\\\\", "//"):
            out.append(result[pos:end])
            pos = end
            continue
        if first.startswith("/") and REMOTE_MAC_PATH_RE.match(first):
            out.append(result[pos:end])
            pos = end
            continue
        accumulated = first
        while end < n and result[end] in " \t":
            token_start = end
            while token_start < n and result[token_start] in " \t":
                token_start += 1
            if token_start >= n or result[token_start] in _PATH_STOP_CHARS:
                break
            token_end = token_start
            while token_end < n and result[token_end] not in " \t" and result[token_end] not in _PATH_STOP_CHARS:
                token_end += 1
            token = result[token_start:token_end]
            if not _continues_path(accumulated, token.rstrip(".,;:")):
                break
            accumulated += " " + token
            end = token_end
        out.append(result[pos:start])
        out.append(REDACTED_LOCAL_PATH)
        span_end = end
        while span_end > start and result[span_end - 1] in ",;":
            span_end -= 1
        if span_end < end:
            out.append(result[span_end:end])
        pos = end
    return "".join(out)


def redact_job_text(
    text: Any,
    *,
    config: dict[str, Any] | None = None,
    extra_secrets: Iterable[Any] = (),
) -> str:
    """Redact an arbitrary job text field, including local absolute paths."""
    return redact_local_paths(redact_text(text, config=config, extra_secrets=extra_secrets))


def redact_job_value(
    value: Any,
    *,
    config: dict[str, Any] | None = None,
    extra_secrets: Iterable[Any] = (),
    preserve_keys: Iterable[str] = (),
) -> Any:
    """Redact a job value recursively, masking secrets by field name and content."""
    preserve = {str(key) for key in preserve_keys}
    if isinstance(value, dict):
        return {
            str(key): (
                "***"
                if is_sensitive_key(key) and str(key) not in preserve
                else redact_job_value(
                    item,
                    config=config,
                    extra_secrets=extra_secrets,
                    preserve_keys=preserve,
                )
            )
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [
            redact_job_value(
                item,
                config=config,
                extra_secrets=extra_secrets,
                preserve_keys=preserve,
            )
            for item in value
        ]
    if isinstance(value, str):
        return redact_job_text(value, config=config, extra_secrets=extra_secrets)
    return value


def redact_job_json(
    value: Any,
    *,
    config: dict[str, Any] | None = None,
    extra_secrets: Iterable[Any] = (),
    preserve_keys: Iterable[str] = ("session_id",),
) -> Any:
    """Redact job JSON for the API and event stream.

    Opaque ids such as session_id stay usable for the authenticated UI and retry.
    """
    return redact_job_value(
        value,
        config=config,
        extra_secrets=extra_secrets,
        preserve_keys=preserve_keys,
    )


def redact_queue_json(
    payload: Any,
    *,
    config: dict[str, Any] | None = None,
    extra_secrets: Iterable[Any] = (),
) -> Any:
    """Redact free text in queue items before the API or CLI shows them."""
    if not isinstance(payload, dict):
        return payload

    def clean_item(item: Any) -> Any:
        if not isinstance(item, dict):
            return item
        clean = dict(item)
        for field in ("app_name", "bundle_name", "reason"):
            if isinstance(clean.get(field), str):
                clean[field] = redact_job_text(
                    clean[field], config=config, extra_secrets=extra_secrets
                )
        steps = clean.get("steps")
        if isinstance(steps, list):
            clean["steps"] = [
                redact_job_text(step, config=config, extra_secrets=extra_secrets)
                for step in steps
                if isinstance(step, str)
            ]
        return clean

    result = dict(payload)
    if isinstance(result.get("item"), dict):
        result["item"] = clean_item(result["item"])
    if isinstance(result.get("items"), list):
        result["items"] = [clean_item(item) for item in result["items"]]
    return result


def redact_log_meta(
    meta: Any,
    *,
    config: dict[str, Any] | None = None,
    extra_secrets: Iterable[Any] = (),
) -> Any:
    """Redact free text fields in install log metadata."""
    if not isinstance(meta, dict):
        return meta
    clean = dict(meta)
    for key in ("source_name", "error_message", "app_name", "error_code"):
        if isinstance(clean.get(key), str):
            clean[key] = redact_job_text(
                clean[key], config=config, extra_secrets=extra_secrets
            )
    return clean


def redact_install_log(
    payload: Any,
    *,
    include_content: bool = True,
    config: dict[str, Any] | None = None,
    extra_secrets: Iterable[Any] = (),
) -> Any:
    """Redact an install log entry returned by the API or CLI."""
    if not isinstance(payload, dict):
        return payload
    clean = dict(payload)
    if isinstance(clean.get("log"), dict):
        clean["log"] = redact_log_meta(
            clean["log"], config=config, extra_secrets=extra_secrets
        )
    if include_content and isinstance(clean.get("content"), str):
        clean["content"] = redact_job_text(
            clean["content"], config=config, extra_secrets=extra_secrets
        )
    return clean


def _secret_values(config: dict[str, Any] | None, extra_secrets: Iterable[Any]) -> list[str]:
    values: list[str] = []
    if isinstance(config, dict):
        runtime = config.get("runtime")
        if isinstance(runtime, dict):
            qemu = runtime.get("qemu")
            if isinstance(qemu, dict):
                osk = qemu.get("osk")
                if isinstance(osk, str):
                    values.append(osk)
        network = config.get("network")
        if isinstance(network, dict):
            password = network.get("proxy_password")
            if isinstance(password, str):
                values.append(password)
        raw_secrets = config.get("secrets")
        if isinstance(raw_secrets, dict):
            values.extend(item for item in raw_secrets.values() if isinstance(item, str))
        elif isinstance(raw_secrets, list):
            values.extend(item for item in raw_secrets if isinstance(item, str))
    for item in extra_secrets or ():
        if isinstance(item, str):
            values.append(item)
    unique: list[str] = []
    seen: set[str] = set()
    for value in sorted(values, key=len, reverse=True):
        if value and value not in seen:
            seen.add(value)
            unique.append(value)
    return unique


def redact_text(
    text: Any,
    *,
    config: dict[str, Any] | None = None,
    extra_secrets: Iterable[Any] = (),
) -> str:
    """Hide keys, passwords, and private keys from log and report text."""
    result = str(text or "")
    result = PRIVATE_KEY_RE.sub("[private key hidden]", result)
    result = OSK_RE.sub(r"\1***", result)
    result = URL_KEY_RE.sub(r"\1***", result)
    result = URL_SENSITIVE_RE.sub(r"\1***", result)
    result = _redact_auth_and_assignments(result)
    variants: list[str] = []
    seen_variants: set[str] = set()
    for secret in _secret_values(config, extra_secrets):
        for candidate in (
            secret,
            json.dumps(secret)[1:-1],
            quote(secret, safe=""),
            quote_plus(secret, safe=""),
        ):
            if candidate and candidate not in seen_variants:
                seen_variants.add(candidate)
                variants.append(candidate)
    for variant in sorted(variants, key=len, reverse=True):
        result = result.replace(variant, "***")
    return result


def trim_log_text(text: Any, max_bytes: int = MAX_SUPPORT_LOG_BYTES) -> str:
    """Keep the newest part of a log under a byte limit."""
    content = str(text or "")
    limit = max(1, int(max_bytes or 0))
    raw = content.encode("utf-8", errors="replace")
    if len(raw) <= limit:
        return content
    tail = raw[-limit:]
    newline = tail.find(b"\n")
    if 0 <= newline < len(tail) - 1:
        tail = tail[newline + 1 :]
    return "[Earlier log output was omitted.]\n" + tail.decode("utf-8", errors="replace")


def build_setup_log(diagnostics: dict[str, Any]) -> str:
    """Format the saved VM setup state and recent setup log lines."""
    setup = diagnostics.get("vm_setup") if isinstance(diagnostics, dict) else None
    setup = setup if isinstance(setup, dict) else {}
    lines = [
        "MacRunner VM setup log",
        "----------------",
        f"Status: {setup.get('status') or 'unknown'}",
    ]
    for key, label in (
        ("macos_label", "macOS"),
        ("macos_version", "macOS key"),
        ("disk_gb", "Disk GB"),
        ("started_at", "Started"),
        ("finished_at", "Finished"),
        ("updated_at", "Updated"),
    ):
        value = setup.get(key)
        if value not in (None, ""):
            lines.append(f"{label}: {value}")
    message = setup.get("message")
    if message:
        lines.append(f"Message: {message}")
    error = setup.get("error")
    if isinstance(error, dict) and error:
        code = error.get("code") or "error"
        error_message = error.get("message") or ""
        lines.append(f"Error: {code}: {error_message}".rstrip(": "))
        detail = error.get("detail")
        if detail:
            lines.append(f"Error detail: {detail}")
    steps = setup.get("steps")
    if isinstance(steps, list) and steps:
        lines.append("----------------")
        lines.append("Steps:")
        for step in steps:
            if not isinstance(step, dict):
                continue
            step_id = str(step.get("id") or step.get("key") or "step")
            status = str(step.get("status") or "unknown")
            step_message = str(step.get("message") or "")
            detail = str(step.get("detail") or "")
            line = f"  {step_id} [{status}]"
            if step_message:
                line += f": {step_message}"
            if detail:
                line += f" ({detail})"
            lines.append(line)
    logs = setup.get("logs")
    lines.append("----------------")
    if isinstance(logs, list) and logs:
        lines.extend(str(item) for item in logs)
    else:
        lines.append(EMPTY_LOG_TEXT.rstrip())
    return "\n".join(lines) + "\n"


def _safe_entry_name(filename: Any, used: set[str]) -> str:
    base = Path(str(filename or "install.log")).name
    base = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._") or "install.log"
    if not base.lower().endswith(".log"):
        base += ".log"
    candidate = base
    counter = 2
    while candidate.lower() in used:
        stem = base[:-4]
        candidate = f"{stem}-{counter}.log"
        counter += 1
    used.add(candidate.lower())
    return candidate


def _redact_json_value(value: Any, *, config: dict[str, Any] | None, secrets: tuple[Any, ...]) -> Any:
    if isinstance(value, dict):
        return {key: _redact_json_value(item, config=config, secrets=secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_json_value(item, config=config, secrets=secrets) for item in value]
    if isinstance(value, str):
        return redact_job_text(value, config=config, extra_secrets=secrets)
    return value


def build_support_bundle(
    *,
    diagnostics: dict[str, Any],
    setup_log: str,
    vm_log: str,
    launch_log: str,
    install_logs: Iterable[tuple[str, str]],
    preflight: dict[str, Any] | None = None,
    preflight_history: list[dict[str, Any]] | None = None,
    all_apps_history: list[dict[str, Any]] | None = None,
    all_apps_comparison: dict[str, Any] | None = None,
    clipboard_status: dict[str, Any] | None = None,
    jobs: dict[str, Any] | None = None,
    config: dict[str, Any] | None = None,
    extra_secrets: Iterable[Any] = (),
    generated_at: str | None = None,
    filename: str | None = None,
) -> tuple[bytes, str]:
    """Return the ZIP bytes and download name for a redacted support bundle."""
    created = generated_at or now_iso()
    secrets = tuple(extra_secrets or ())
    archive_name = filename or f"{BUNDLE_PREFIX}-{time.strftime('%Y%m%d-%H%M%S', time.gmtime())}.zip"

    def clean(text: Any) -> str:
        return redact_job_text(trim_log_text(text), config=config, extra_secrets=secrets)

    safe_diagnostics = _redact_json_value(diagnostics, config=config, secrets=secrets)
    diagnostic_text = json.dumps(safe_diagnostics, indent=2, ensure_ascii=False) + "\n"
    preflight_payload = (
        preflight
        if isinstance(preflight, dict) and preflight
        else {
            "ok": None,
            "generated_at": "",
            "checks": [],
            "lines": [],
            "note": "No Mac connection preflight has run yet.",
        }
    )
    safe_preflight = _redact_json_value(preflight_payload, config=config, secrets=secrets)
    preflight_text = json.dumps(safe_preflight, indent=2, ensure_ascii=False) + "\n"
    history_payload = preflight_history if isinstance(preflight_history, list) else []
    safe_history = _redact_json_value(history_payload, config=config, secrets=secrets)
    history_text = json.dumps(safe_history, indent=2, ensure_ascii=False) + "\n"
    all_apps_payload = all_apps_history if isinstance(all_apps_history, list) else []
    labeled_all_apps: list[Any] = []
    for raw in all_apps_payload:
        if isinstance(raw, dict):
            entry = dict(raw)
            entry["label"] = "Recheck" if entry.get("recheck_failed") else "All apps"
        else:
            entry = raw
        labeled_all_apps.append(entry)
    all_apps_entry_count = len(labeled_all_apps)
    safe_all_apps = _redact_json_value(labeled_all_apps, config=config, secrets=secrets)
    all_apps_text = json.dumps(safe_all_apps, indent=2, ensure_ascii=False) + "\n"
    if not isinstance(all_apps_comparison, dict):
        from .preflight import compare_all_apps_runs

        all_apps_comparison = compare_all_apps_runs(None, None)
    safe_comparison = _redact_json_value(all_apps_comparison, config=config, secrets=secrets)
    comparison_text = json.dumps(safe_comparison, indent=2, ensure_ascii=False) + "\n"
    clipboard_payload = (
        clipboard_status if isinstance(clipboard_status, dict) and clipboard_status else empty_clipboard_status()
    )
    safe_clipboard = _redact_json_value(clipboard_payload, config=config, secrets=secrets)
    clipboard_text = json.dumps(safe_clipboard, indent=2, ensure_ascii=False) + "\n"
    jobs_payload = (
        jobs
        if isinstance(jobs, dict)
        else {
            "generated_at": created,
            "install": [],
            "launch": [],
            "install_queue": {"items": [], "active": False},
            "transfers": [],
            "active_uploads": [],
        }
    )
    safe_jobs = _redact_json_value(jobs_payload, config=config, secrets=secrets)
    jobs_text = json.dumps(safe_jobs, indent=2, ensure_ascii=False) + "\n"
    setup_text = clean(setup_log) or EMPTY_LOG_TEXT
    vm_text = clean(vm_log) or EMPTY_LOG_TEXT
    launch_text = clean(launch_log) or EMPTY_LOG_TEXT
    readme = (
        "MacRunner support bundle\n"
        "----------------\n"
        f"Generated: {created}\n"
        f"Version: {__version__}\n"
        "Redacted: yes\n\n"
        "Contents:\n"
        "  manifest.json - list of every file in this bundle with its size in bytes\n"
        "  diagnostics.json - redacted diagnostic report\n"
        "  preflight.json - latest Mac connection preflight result\n"
        "  preflight_history.json - recent Readiness reports, newest first (up to 5; [] when none yet)\n"
        "  all_apps_history.json - recent All apps runs, newest first (up to 3; [] when none yet), with a label on each run\n"
        "  all_apps_comparison.json - new failures and fixed apps compared with the previous All apps run\n"
        "  clipboard_status.json - every clipboard panel state and change time, with the panel line at bundle time\n"
        "  jobs.json - active and recent install, launch, transfer, and Mac install queue jobs\n"
        "  logs/setup.log - VM setup log\n"
        "  logs/vm.log - QEMU VM log\n"
        "  logs/launch.log - app launch log\n"
        f"  logs/installs/ - recent install logs (up to {RECENT_INSTALL_LOG_LIMIT})\n\n"
        "The Apple OSK, proxy password, private keys, access key, and URL key values are hidden.\n"
        "Uploaded app files and VM disks are not included.\n"
    )
    used_names: set[str] = set()
    install_entries: list[tuple[str, str]] = []
    for filename_value, content in list(install_logs or [])[:RECENT_INSTALL_LOG_LIMIT]:
        entry_name = _safe_entry_name(filename_value, used_names)
        install_entries.append((f"logs/installs/{entry_name}", clean(content) or EMPTY_LOG_TEXT))

    payload_files: list[tuple[str, str]] = [
        ("diagnostics.json", diagnostic_text),
        ("preflight.json", preflight_text),
        ("preflight_history.json", history_text),
        ("all_apps_history.json", all_apps_text),
        ("all_apps_comparison.json", comparison_text),
        ("clipboard_status.json", clipboard_text),
        ("jobs.json", jobs_text),
        ("logs/setup.log", setup_text),
        ("logs/vm.log", vm_text),
        ("logs/launch.log", launch_text),
        *install_entries,
    ]

    def manifest_text(manifest_size: int) -> str:
        entries: list[dict[str, Any]] = [
            {"path": "README.txt", "size_bytes": len(readme.encode("utf-8"))},
            {"path": "manifest.json", "size_bytes": manifest_size},
        ]
        for entry, text in payload_files:
            item: dict[str, Any] = {"path": entry, "size_bytes": len(text.encode("utf-8"))}
            if entry == "all_apps_history.json":
                item["entry_count"] = all_apps_entry_count
            if entry == "all_apps_comparison.json":
                item["has_previous"] = bool(safe_comparison.get("has_previous"))
                item["new_failure_count"] = len(safe_comparison.get("new_failures") or [])
                item["fixed_count"] = len(safe_comparison.get("fixed") or [])
            if entry == "jobs.json":
                queue = safe_jobs.get("install_queue") if isinstance(safe_jobs.get("install_queue"), dict) else {}
                item["install_count"] = len(safe_jobs.get("install") or [])
                item["launch_count"] = len(safe_jobs.get("launch") or [])
                item["queue_count"] = len(queue.get("items") or [])
                item["transfer_count"] = len(safe_jobs.get("transfers") or [])
            entries.append(item)
        payload = {
            "generated_at": created,
            "file_count": len(entries),
            "files": entries,
        }
        return json.dumps(payload, indent=2, ensure_ascii=False) + "\n"

    manifest_size = 0
    for _ in range(12):
        candidate = manifest_text(manifest_size)
        actual_size = len(candidate.encode("utf-8"))
        if actual_size == manifest_size:
            break
        manifest_size = actual_size
    manifest_content = manifest_text(manifest_size)

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        def add(entry: str, text: str) -> None:
            info = zipfile.ZipInfo(entry, date_time=(2020, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            archive.writestr(info, text.encode("utf-8"))

        add("README.txt", readme)
        add("manifest.json", manifest_content)
        for entry, text in payload_files:
            add(entry, text)
    return buffer.getvalue(), archive_name


def support_bundle_entries(archive_bytes: bytes) -> list[dict[str, Any]]:
    """List each file path and uncompressed size in a support bundle ZIP."""
    with zipfile.ZipFile(io.BytesIO(archive_bytes)) as archive:
        return [
            {"path": info.filename, "size_bytes": int(info.file_size)}
            for info in archive.infolist()
        ]
