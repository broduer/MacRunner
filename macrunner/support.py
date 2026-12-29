"""Build one redacted support bundle for troubleshooting."""

from __future__ import annotations

import io
import json
import re
import time
import zipfile
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote, quote_plus

from . import __version__
from .clipboard import empty_clipboard_status
from .qemu import OSK_RE
from .util import now_iso

BUNDLE_PREFIX = "macrunner-support"
RECENT_INSTALL_LOG_LIMIT = 10
MAX_SUPPORT_LOG_BYTES = 2 * 1024 * 1024
EMPTY_LOG_TEXT = "No log entries recorded yet.\n"
PRIVATE_KEY_RE = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.DOTALL,
)
URL_KEY_RE = re.compile(r"(?i)([?&]key=)[^&\s\"'<>]+")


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
        return redact_text(value, config=config, extra_secrets=secrets)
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
        return redact_text(trim_log_text(text), config=config, extra_secrets=secrets)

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
