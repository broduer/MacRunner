"""Mac connection preflight checks before an app is installed on the Mac."""

from __future__ import annotations

import logging
import socket
import threading
from socket import create_connection
from pathlib import Path
from typing import Any

from .archive import app_arch_compatibility
from .remote import friendly_ssh_error
from .runtime import RuntimeManager, app_macos_compatibility
from .util import AppError, HOST_RE, atomic_write_json, format_bytes, is_valid_app_id, now_iso, read_json, truncate

LOG = logging.getLogger("macrunner.preflight")
PREFLIGHT_MARKER = "MACRUNNER_PREFLIGHT_V1"
PREFLIGHT_END = "MACRUNNER_PREFLIGHT_END"
PREFLIGHT_HISTORY_LIMIT = 5
PREFLIGHT_ALL_APPS_HISTORY_LIMIT = 3

CHECK_LABELS = (
    ("host_reachable", "Host reachable"),
    ("ssh_login", "SSH login"),
    ("macos_version", "macOS version"),
    ("free_disk", "Free disk space"),
    ("cpu_type", "CPU type"),
    ("applications_folder", "Applications folder"),
    ("clipboard_copy", "Clipboard copy (pbcopy)"),
    ("clipboard_paste", "Clipboard paste (pbpaste)"),
)


def format_preflight_report(result: dict[str, Any]) -> str:
    """Build plain Markdown text that can be pasted into docs/VERIFICATION.md."""
    target = result.get("target") if isinstance(result.get("target"), dict) else {}
    mode = str(target.get("mode") or "").strip()
    host = str(target.get("host") or "").strip()
    user = str(target.get("user") or "").strip()
    port = target.get("port")
    endpoint = f"{user}@{host}" if user and host else host
    if endpoint and port:
        endpoint = f"{endpoint}:{port}"
    target_text = " ".join(part for part in (mode, endpoint) if part) or "Not set"
    summary = result.get("summary") if isinstance(result.get("summary"), dict) else {}
    passed = int(summary.get("passed") or 0)
    failed = int(summary.get("failed") or 0)
    ok = bool(result.get("ok"))
    app_summary = result.get("app_summary") if isinstance(result.get("app_summary"), dict) else None
    lines = ["## MacRunner readiness report", ""]
    if app_summary is not None:
        lines.append(
            f"- Apps: {int(app_summary.get('total') or 0)} checked, "
            f"{int(app_summary.get('passed') or 0)} passed, "
            f"{int(app_summary.get('failed') or 0)} failed"
        )
    lines.extend(
        [
            f"- Date: {result.get('generated_at') or 'unknown'}",
            f"- Target: {target_text}",
            f"- Result: {'PASS' if ok else 'FAIL'} ({passed} passed, {failed} failed)",
        ]
    )
    record = result.get("app") if isinstance(result.get("app"), dict) else None
    if record and (record.get("name") or record.get("id")):
        app_name = str(record.get("name") or "").strip()
        app_id = str(record.get("id") or "").strip()
        if app_name and app_id:
            lines.append(f"- App: {app_name} ({app_id})")
        else:
            lines.append(f"- App: {app_name or app_id}")
    lines.append("")
    checks = result.get("checks") if isinstance(result.get("checks"), list) else []
    rendered = False
    for check in checks:
        if not isinstance(check, dict):
            continue
        rendered = True
        check_ok = bool(check.get("ok"))
        label = str(check.get("label") or check.get("id") or "Check").strip()
        message = str(check.get("message") or "").strip()
        text = f"{label}: {message}" if message else label
        lines.append(f"- [{'x' if check_ok else ' '}] {'PASS' if check_ok else 'FAIL'} {text}")
    if not rendered:
        for raw_line in result.get("lines") or []:
            text = str(raw_line or "").strip()
            if not text:
                continue
            status = "PASS" if text.startswith("PASS") else "FAIL" if text.startswith("FAIL") else ""
            if status:
                rest = text[len(status) :].lstrip(" :")
                lines.append(f"- [{'x' if status == 'PASS' else ' '}] {status} {rest}")
            else:
                lines.append(f"- {text}")
    failures = app_summary.get("failures") if app_summary is not None else None
    if isinstance(failures, list) and failures:
        lines.append("")
        lines.append("- Failed apps:")
        for failure in failures:
            if not isinstance(failure, dict):
                continue
            name = str(failure.get("name") or failure.get("id") or "App").strip()
            reason = str(failure.get("reason") or " ".join(str(item) for item in failure.get("reasons") or [])).strip()
            lines.append(f"  - {name}: {reason}" if reason else f"  - {name}")
    return "\n".join(lines).rstrip() + "\n"


def evaluate_app_limits(record: dict[str, Any], probe: dict[str, str]) -> dict[str, Any]:
    """Evaluate one app's limits against one Mac probe. The single app check and All apps use this."""
    app_id = str(record.get("id") or "").strip()
    name = str(record.get("name") or record.get("bundle_name") or app_id or "App").strip()
    reasons: list[str] = []
    warnings: list[str] = []

    macos_version = probe.get("VERSION", "").strip()
    minimum = str(record.get("min_macos") or "").strip()
    macos: dict[str, Any] = {"ok": True, "reason": "", "message": "", "minimum": minimum, "version": macos_version}
    if not macos_version:
        macos.update({"ok": False, "reason": "Could not read the macOS version.", "message": "Could not read the macOS version."})
    elif minimum:
        compatibility = app_macos_compatibility(minimum, macos_version)
        if not compatibility["compatible"]:
            reason = str(compatibility.get("message") or f"This app needs macOS {minimum} or newer.")
            macos.update({"ok": False, "reason": reason, "message": reason})
        else:
            macos["message"] = f"macOS {macos_version} meets the app requirement (macOS {minimum} or newer)."
    else:
        macos["message"] = f"macOS {macos_version}."
    if not macos["ok"]:
        reasons.append(macos["reason"])

    free_kb_text = probe.get("FREE_KB", "").strip()
    try:
        free_bytes = max(0, int(free_kb_text) * 1024)
    except (TypeError, ValueError):
        free_bytes = -1
    try:
        app_size = max(0, int(record.get("size_bytes") or 0))
    except (TypeError, ValueError):
        app_size = 0
    disk: dict[str, Any] = {
        "ok": True,
        "reason": "",
        "message": "",
        "app_size": app_size,
        "free_bytes": free_bytes,
    }
    if free_bytes < 0:
        disk.update(
            {
                "ok": False,
                "reason": "Could not read free disk space on the Mac.",
                "message": "Could not read free disk space on the Mac.",
            }
        )
    else:
        free_text = format_bytes(free_bytes)
        if app_size > 0 and app_size > free_bytes:
            reason = f"This app needs {format_bytes(app_size)} free. The Mac has {free_text} free."
            disk.update({"ok": False, "reason": reason, "message": reason})
        elif app_size > 0:
            disk["message"] = f"{free_text} free. {name} needs {format_bytes(app_size)}."
        else:
            disk["message"] = f"{free_text} free."
    if not disk["ok"]:
        reasons.append(disk["reason"])

    arch = probe.get("ARCH", "").strip()
    brand = probe.get("CPU", "").strip()
    cpu_desc = arch + (f" ({brand})" if brand else "")
    cpu: dict[str, Any] = {
        "ok": True,
        "reason": "",
        "warning": "",
        "message": "",
        "cpu_desc": cpu_desc,
        "arch": arch,
        "brand": brand,
    }
    if not arch:
        cpu.update({"ok": False, "reason": "Could not read the CPU type.", "message": "Could not read the CPU type."})
    else:
        cpu["message"] = f"{cpu_desc}."
        architectures = record.get("architectures") or []
        if architectures:
            compatibility = app_arch_compatibility(architectures, arch)
            if not compatibility["compatible"]:
                reason = str(compatibility.get("message") or "The CPU type does not fit this app.")
                cpu.update({"ok": False, "reason": reason, "message": reason})
            elif compatibility.get("message"):
                warning = str(compatibility["message"])
                cpu["warning"] = warning
                cpu["message"] = f"{cpu_desc}. {warning}"
                warnings.append(warning)
    if not cpu["ok"]:
        reasons.append(cpu["reason"])

    if reasons:
        message = " ".join(reasons)
    else:
        message = "fits this Mac."
        if warnings:
            message = f"fits this Mac. {warnings[0]}"
    return {
        "app_id": app_id,
        "name": name,
        "ok": not reasons,
        "reasons": reasons,
        "warnings": warnings,
        "message": message,
        "macos": macos,
        "disk": disk,
        "cpu": cpu,
    }


def _failure_entries(run: dict[str, Any] | None) -> list[dict[str, str]]:
    summary = run.get("app_summary") if isinstance(run, dict) else None
    failures = summary.get("failures") if isinstance(summary, dict) else None
    entries: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in failures if isinstance(failures, list) else []:
        if not isinstance(item, dict):
            continue
        app_id = str(item.get("id") or item.get("app_id") or "").strip()
        name = str(item.get("name") or item.get("label") or app_id or "App").strip()
        reason = item.get("reason") or item.get("reasons") or ""
        if isinstance(reason, list):
            reason = " ".join(str(part) for part in reason if part)
        reason = str(reason).strip()
        key = app_id or name
        if key in seen:
            continue
        seen.add(key)
        entries.append({"id": app_id, "name": name or app_id or "App", "reason": reason})
    return entries


def _passed_app_keys(run: dict[str, Any] | None) -> set[str]:
    checks = run.get("checks") if isinstance(run, dict) else None
    passed: set[str] = set()
    for check in checks if isinstance(checks, list) else []:
        if not isinstance(check, dict):
            continue
        ok = check.get("status") == "pass" if check.get("status") else bool(check.get("ok"))
        if not ok:
            continue
        app_id = str(check.get("app_id") or "").strip()
        name = str(check.get("name") or "").strip()
        if app_id:
            passed.add(app_id)
        if name:
            passed.add(name)
    return passed


def _positive_count(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return 0
    return value


def compare_all_apps_runs(latest: dict[str, Any] | None, previous: dict[str, Any] | None) -> dict[str, Any]:
    """Compare the latest two All apps runs and list new failures and fixed apps."""
    latest_run = latest if isinstance(latest, dict) else None
    previous_run = previous if isinstance(previous, dict) else None
    latest_summary = latest_run.get("app_summary") if latest_run else None
    previous_summary = previous_run.get("app_summary") if previous_run else None
    has_previous = isinstance(latest_summary, dict) and isinstance(previous_summary, dict)
    comparison: dict[str, Any] = {
        "has_previous": has_previous,
        "latest_generated_at": str(latest_run.get("generated_at") or "") if latest_run else "",
        "previous_generated_at": str(previous_run.get("generated_at") or "") if has_previous and previous_run else "",
        "new_failures": [],
        "fixed": [],
        "lines": [],
    }
    if not has_previous:
        return comparison
    current_failures = _failure_entries(latest_run)
    previous_failures = _failure_entries(previous_run)
    previous_keys = {entry["id"] or entry["name"] for entry in previous_failures}
    current_keys = {entry["id"] or entry["name"] for entry in current_failures}
    new_failures = [
        {"id": entry["id"], "name": entry["name"], "reason": entry["reason"]}
        for entry in current_failures
        if (entry["id"] or entry["name"]) not in previous_keys
    ]
    candidates = [
        entry for entry in previous_failures if (entry["id"] or entry["name"]) not in current_keys
    ]
    checks = latest_run.get("checks") if isinstance(latest_run.get("checks"), list) else []
    has_app_checks = any(
        isinstance(check, dict) and (check.get("app_id") or str(check.get("id") or "").startswith("app_"))
        for check in checks
    )
    if has_app_checks:
        passed_keys = _passed_app_keys(latest_run)
        fixed = [
            {"id": entry["id"], "name": entry["name"]}
            for entry in candidates
            if entry["id"] in passed_keys or entry["name"] in passed_keys
        ]
    else:
        # Old runs can keep only app_summary. Infer fixed apps only when the
        # summary shows enough passes to cover every previous failure that is
        # no longer failing; a partial recheck is too ambiguous to call fixed.
        summary_total = _positive_count(latest_summary.get("total"))
        summary_passed = _positive_count(latest_summary.get("passed"))
        infer_fixed = summary_total >= len(previous_failures) and summary_passed >= len(candidates)
        fixed = [
            {"id": entry["id"], "name": entry["name"]}
            for entry in candidates
            if infer_fixed
        ]
    lines: list[str] = []
    for entry in new_failures:
        line = f"New failure: {entry['name']}"
        if entry["reason"]:
            line += f": {entry['reason']}"
        lines.append(line)
    for entry in fixed:
        lines.append(f"Fixed: {entry['name']}")
    comparison["new_failures"] = new_failures
    comparison["fixed"] = fixed
    comparison["lines"] = lines
    return comparison


class PreflightManager:
    """Run connection and install readiness checks, then keep the latest result."""

    def __init__(self, data_dir: Path, runtime: Any, library: Any = None, *, reach_timeout: float = 4.0):
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / "preflight.json"
        self.history_path = self.data_dir / "preflight_history.json"
        self.all_apps_history_path = self.data_dir / "all_apps_history.json"
        self.runtime = runtime
        self.library = library if library is not None else getattr(runtime, "library", None)
        self.reach_timeout = float(reach_timeout)
        self._history_lock = threading.RLock()

    @staticmethod
    def _normalize_result(data: Any) -> dict[str, Any] | None:
        if not isinstance(data, dict) or not isinstance(data.get("checks"), list):
            return None
        result = dict(data)
        if not isinstance(result.get("report"), str) or not result["report"].strip():
            result["report"] = format_preflight_report(result)
        return result

    def last_result(self) -> dict[str, Any] | None:
        return self._normalize_result(read_json(self.path, None))

    def history(self) -> list[dict[str, Any]]:
        """Return up to five saved reports, newest first."""
        items: list[dict[str, Any]] = []
        data = read_json(self.history_path, None)
        if isinstance(data, list):
            for raw in data:
                normalized = self._normalize_result(raw)
                if normalized is not None:
                    items.append(normalized)
                if len(items) >= PREFLIGHT_HISTORY_LIMIT:
                    break
        if not items:
            latest = self.last_result()
            if latest is not None:
                items.append(latest)
        return items[:PREFLIGHT_HISTORY_LIMIT]

    def all_apps_history(self) -> list[dict[str, Any]]:
        """Return up to three saved All apps runs, newest first."""
        merged: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        candidates: list[Any] = []
        data = read_json(self.all_apps_history_path, None)
        if isinstance(data, list):
            candidates.extend(data)
        candidates.extend(self.history())
        for raw in candidates:
            normalized = self._normalize_result(raw)
            if normalized is None or not normalized.get("all_apps"):
                continue
            signature = (str(normalized.get("generated_at") or ""), str(normalized.get("report") or ""))
            if signature in seen:
                continue
            seen.add(signature)
            merged.append(normalized)
        merged.sort(key=lambda item: str(item.get("generated_at") or ""), reverse=True)
        return merged[:PREFLIGHT_ALL_APPS_HISTORY_LIMIT]

    def all_apps_snapshot(self) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Return All apps history and its comparison from one history read."""
        runs = self.all_apps_history()
        comparison = compare_all_apps_runs(runs[0] if runs else None, runs[1] if len(runs) > 1 else None)
        return runs, comparison

    def all_apps_comparison(self) -> dict[str, Any]:
        """Return new failures and fixed apps for the latest two All apps runs."""
        return self.all_apps_snapshot()[1]

    def _resolve_app(self, app_id: str | None) -> dict[str, Any] | None:
        if app_id in (None, ""):
            return None
        if not isinstance(app_id, str) or not app_id.strip():
            raise AppError("The app id is not valid.", code="bad_request", status=400)
        if self.library is None:
            raise AppError("That app is not in the library.", code="app_not_found", status=404)
        record = self.library.get_app(app_id)
        if record is None and hasattr(self.library, "find_app"):
            record = self.library.find_app(app_id)
        if record is None:
            raise AppError("That app is not in the library.", code="app_not_found", status=404)
        return record

    def _all_app_records(self) -> list[dict[str, Any]]:
        if self.library is None:
            return []
        raw_records: list[Any] = []
        if hasattr(self.library, "list_apps"):
            try:
                raw_records = list(self.library.list_apps() or [])
            except Exception:
                raw_records = []
        if not raw_records and isinstance(getattr(self.library, "records", None), dict):
            raw_records = list(self.library.records.values())
        records = [
            dict(record)
            for record in raw_records
            if isinstance(record, dict) and str(record.get("id") or "").strip()
        ]

        def sort_name(record: dict[str, Any]) -> str:
            return str(record.get("name") or record.get("bundle_name") or record.get("id") or "").casefold()

        records.sort(key=lambda record: (sort_name(record), str(record.get("id") or "")))
        return records

    @staticmethod
    def _evaluate_app(
        record: dict[str, Any], probe: dict[str, str], unavailable_reason: str = ""
    ) -> tuple[dict[str, Any], dict[str, Any] | None]:
        app_id = str(record.get("id") or "").strip()
        name = str(record.get("name") or record.get("bundle_name") or app_id or "App").strip()
        if unavailable_reason:
            limits = {
                "ok": False,
                "reasons": [unavailable_reason],
                "message": unavailable_reason,
            }
        else:
            limits = evaluate_app_limits(record, probe)
        reasons = list(limits["reasons"])
        message = str(limits["message"])
        ok = not reasons
        check = {
            "id": f"app_{app_id}",
            "app_id": app_id,
            "label": name,
            "ok": ok,
            "status": "pass" if ok else "fail",
            "message": message,
            "line": f"{'PASS' if ok else 'FAIL'} {name}: {message}",
        }
        failure = None
        if not ok:
            failure = {"id": app_id, "name": name, "reason": message, "reasons": list(reasons)}
        return check, failure

    @staticmethod
    def _probe_script(app_id: str = "") -> str:
        app_subpath = f"/{app_id}" if is_valid_app_id(app_id) else ""
        return f"""set -u
echo "{PREFLIGHT_MARKER}"
printf 'OS=%s\\n' "$(uname -s 2>/dev/null || true)"
printf 'VERSION=%s\\n' "$(sw_vers -productVersion 2>/dev/null || true)"
printf 'ARCH=%s\\n' "$(uname -m 2>/dev/null || true)"
printf 'CPU=%s\\n' "$(sysctl -n machdep.cpu.brand_string 2>/dev/null || sysctl -n hw.model 2>/dev/null || true)"
printf 'FREE_KB=%s\\n' "$(df -k "$HOME" 2>/dev/null | awk 'NR==2 {{print $4}}' || true)"
APP_ROOT="$HOME/Applications/MacRunner{app_subpath}"
if mkdir -p "$APP_ROOT" 2>/dev/null && PREFLIGHT_TMP=$(mktemp "$APP_ROOT/.macrunner-preflight.XXXXXX" 2>/dev/null); then
  rm -f "$PREFLIGHT_TMP"
  echo "APPS=ok"
else
  echo "APPS=fail"
fi
if command -v pbcopy >/dev/null 2>&1; then
  echo "PBCOPY=ok"
else
  echo "PBCOPY=missing"
fi
if ! command -v pbpaste >/dev/null 2>&1; then
  echo "PBPASTE=missing"
elif pbpaste >/dev/null 2>&1; then
  echo "PBPASTE=ok"
else
  echo "PBPASTE=fail"
fi
echo "{PREFLIGHT_END}"
"""

    @staticmethod
    def _parse_probe(stdout: str) -> dict[str, str] | None:
        text = (stdout or "").replace("\r\n", "\n")
        lines = text.split("\n")
        try:
            start = next(index for index, line in enumerate(lines) if line.strip() == PREFLIGHT_MARKER)
        except StopIteration:
            return None
        data: dict[str, str] = {}
        ended = False
        for line in lines[start + 1 :]:
            stripped = line.strip()
            if stripped == PREFLIGHT_END:
                ended = True
                break
            if "=" in stripped:
                key, value = stripped.split("=", 1)
                data[key.strip()] = value.strip()
        return data if ended else None

    def run(
        self,
        app_id: str | None = None,
        *,
        all_apps: bool = False,
        app_ids: list[str] | None = None,
        recheck_failed: bool = False,
    ) -> dict[str, Any]:
        if recheck_failed and app_ids is not None:
            raise AppError("Choose failed apps or app_ids, not both.", code="bad_request", status=400)
        if app_id not in (None, "") and (all_apps or app_ids is not None or recheck_failed):
            raise AppError("Choose one app or all apps, not both.", code="bad_request", status=400)
        selected_ids: list[str] | None = None
        if app_ids is not None:
            if isinstance(app_ids, (str, bytes)) or not isinstance(app_ids, (list, tuple)):
                raise AppError("app_ids must be a list of app ids.", code="bad_request", status=400)
            selected_ids = []
            for raw_id in app_ids:
                if not isinstance(raw_id, str) or not raw_id.strip():
                    raise AppError("app_ids must contain app id text.", code="bad_request", status=400)
                cleaned = raw_id.strip()
                if cleaned not in selected_ids:
                    selected_ids.append(cleaned)
            if not selected_ids:
                raise AppError("Choose at least one app to recheck.", code="bad_request", status=400)
        if recheck_failed:
            all_apps_runs = self.all_apps_history()
            latest = all_apps_runs[0] if all_apps_runs else None
            latest_summary = latest.get("app_summary") if isinstance(latest, dict) else None
            if not isinstance(latest, dict) or not isinstance(latest_summary, dict):
                raise AppError(
                    "Run Check all apps first, then recheck failed apps.",
                    code="no_all_apps_report",
                    status=409,
                )
            selected_ids = []
            for failure in latest_summary.get("failures") or []:
                if not isinstance(failure, dict):
                    continue
                failed_id = str(failure.get("id") or "").strip()
                if failed_id and failed_id not in selected_ids:
                    selected_ids.append(failed_id)
            if not selected_ids:
                raise AppError(
                    "The last All apps report has no failed apps to recheck.",
                    code="no_failed_apps",
                    status=409,
                )
        recheck = bool(recheck_failed or app_ids is not None)
        all_apps = bool(all_apps or selected_ids is not None)
        all_records = self._all_app_records() if all_apps else []
        if selected_ids is not None:
            by_id = {str(item.get("id") or ""): item for item in all_records}
            if recheck_failed:
                all_records = [item for item in all_records if str(item.get("id") or "") in set(selected_ids)]
                if not all_records:
                    raise AppError(
                        "The failed apps are no longer in the library.",
                        code="app_not_found",
                        status=404,
                    )
            else:
                missing = [item for item in selected_ids if item not in by_id]
                if missing:
                    raise AppError(
                        f"These apps are not in the library: {', '.join(missing)}.",
                        code="app_not_found",
                        status=404,
                    )
                all_records = [by_id[item] for item in selected_ids]
        record = None if all_apps else self._resolve_app(app_id)
        target_app_id = str(record.get("id") or "") if record else ""
        app_name = str(record.get("name") or record.get("bundle_name") or "the app") if record else ""
        cfg = self.runtime.config_store.load()
        target = RuntimeManager._target(cfg)
        mode = str(target.get("mode") or "remote")
        hostname = str(target.get("host") or "").strip()
        port = int(target.get("port") or 22)
        user = str(target.get("user") or "").strip()
        checks: list[dict[str, Any]] = []

        def add(check_id: str, label: str, ok: bool, message: str) -> None:
            status = "pass" if ok else "fail"
            checks.append(
                {
                    "id": check_id,
                    "label": label,
                    "ok": bool(ok),
                    "status": status,
                    "message": message,
                    "line": f"{status.upper()} {label}: {message}",
                }
            )

        probe: dict[str, str] | None = None

        def finish(unavailable_reason: str = "") -> dict[str, Any]:
            app_summary: dict[str, Any] | None = None
            if all_apps:
                failures: list[dict[str, Any]] = []
                passed_apps = 0
                for app_record in all_records:
                    check, failure = self._evaluate_app(app_record, probe or {}, unavailable_reason)
                    checks.append(check)
                    if failure is not None:
                        failures.append(failure)
                    else:
                        passed_apps += 1
                app_summary = {
                    "total": len(all_records),
                    "passed": passed_apps,
                    "failed": len(failures),
                    "failures": failures,
                }
            return self._save_result(
                checks,
                target,
                record,
                all_apps=all_apps,
                app_summary=app_summary,
                recheck_failed=recheck,
            )

        reachable = False
        reach_error = ""
        if not hostname or not HOST_RE.fullmatch(hostname):
            reach_error = "Set a valid Mac host name or IP address in Runtime settings."
        elif not (1 <= port <= 65535):
            reach_error = "The SSH port must be between 1 and 65535."
        else:
            try:
                with create_connection((hostname, port), timeout=self.reach_timeout):
                    reachable = True
            except socket.gaierror:
                reach_error = f"The Mac address “{hostname}” could not be resolved. Check the hostname or IP address."
            except OSError as exc:
                reason = truncate(str(getattr(exc, "strerror", "") or exc or "Connection failed"), 140)
                if mode == "qemu":
                    reach_error = (
                        f"Could not reach {hostname}:{port} ({reason}). Start the macOS VM and check that Remote Login is on."
                    )
                else:
                    reach_error = (
                        f"Could not reach {hostname}:{port} ({reason}). Check that the Mac is on, Remote Login is on, "
                        "and the network and port are correct."
                    )
        if reachable:
            add("host_reachable", "Host reachable", True, f"{hostname}:{port} answered.")
        else:
            add("host_reachable", "Host reachable", False, reach_error)

        if not reachable:
            for check_id, label in CHECK_LABELS[1:]:
                add(check_id, label, False, "The host is not reachable, so this check did not run.")
            return finish("The Mac could not be checked, so this app did not run.")

        host = self.runtime.get_host(cfg)
        skip_reason = "SSH login failed, so this check did not run."
        try:
            result = host.run(self._probe_script(target_app_id), timeout=30)
            ok = bool(getattr(result, "ok", getattr(result, "returncode", 1) == 0))
            if not ok:
                reason = friendly_ssh_error(
                    f"{getattr(result, 'stderr', '') or ''}\n{getattr(result, 'stdout', '') or ''}", hostname, port
                )
                add("ssh_login", "SSH login", False, reason)
            else:
                probe = self._parse_probe(getattr(result, "stdout", "") or "")
                if probe is None:
                    add(
                        "ssh_login",
                        "SSH login",
                        False,
                        "SSH connected, but the check did not return a response. Check that the remote shell can run sh.",
                    )
                elif probe.get("OS", "").strip() != "Darwin":
                    reported = probe.get("OS", "").strip() or "nothing"
                    add("ssh_login", "SSH login", False, f"The SSH target is not a Mac (uname reported {reported}).")
                    skip_reason = "The SSH target is not a Mac, so this check did not run."
                else:
                    login = f"Logged in as {user}@{hostname}." if user else f"Logged in to {hostname}."
                    add("ssh_login", "SSH login", True, login)
        except Exception as exc:
            message = exc.message if isinstance(exc, AppError) else truncate(str(exc), 500)
            add("ssh_login", "SSH login", False, message or "SSH login failed.")
            probe = None

        if probe is None or not checks[-1]["ok"]:
            for check_id, label in CHECK_LABELS[2:]:
                add(check_id, label, False, skip_reason)
            return finish("The Mac could not be checked, so this app did not run.")

        limits = evaluate_app_limits(record or {}, probe)
        add("macos_version", "macOS version", limits["macos"]["ok"], limits["macos"]["message"])
        add("free_disk", "Free disk space", limits["disk"]["ok"], limits["disk"]["message"])
        add("cpu_type", "CPU type", limits["cpu"]["ok"], limits["cpu"]["message"])

        if probe.get("APPS", "").strip() == "ok":
            if record:
                add("applications_folder", "Applications folder", True, "The app can be saved to ~/Applications/MacRunner.")
            else:
                add("applications_folder", "Applications folder", True, "~/Applications/MacRunner is writable.")
        else:
            add(
                "applications_folder",
                "Applications folder",
                False,
                "Could not write to ~/Applications/MacRunner. Check folder permissions and free space.",
            )

        if probe.get("PBCOPY", "").strip() == "ok":
            add("clipboard_copy", "Clipboard copy (pbcopy)", True, "pbcopy is available over SSH.")
        else:
            add("clipboard_copy", "Clipboard copy (pbcopy)", False, "pbcopy is not available on the Mac.")

        pbpaste = probe.get("PBPASTE", "").strip()
        if pbpaste == "ok":
            add("clipboard_paste", "Clipboard paste (pbpaste)", True, "pbpaste read the Mac clipboard over SSH.")
        elif pbpaste == "fail":
            add(
                "clipboard_paste",
                "Clipboard paste (pbpaste)",
                False,
                "pbpaste is available, but it could not read the Mac clipboard. Check that the Mac has an active user session.",
            )
        else:
            add("clipboard_paste", "Clipboard paste (pbpaste)", False, "pbpaste is not available on the Mac.")
        return finish()

    def _save_result(
        self,
        checks: list[dict[str, Any]],
        target: dict[str, Any],
        record: dict[str, Any] | None,
        *,
        all_apps: bool = False,
        app_summary: dict[str, Any] | None = None,
        recheck_failed: bool = False,
    ) -> dict[str, Any]:
        passed = sum(1 for check in checks if check.get("ok"))
        failed = len(checks) - passed
        result: dict[str, Any] = {
            "generated_at": now_iso(),
            "ok": failed == 0,
            "summary": {"passed": passed, "failed": failed},
            "lines": [check["line"] for check in checks],
            "checks": checks,
            "target": {
                "mode": target.get("mode") or "",
                "host": target.get("host") or "",
                "port": target.get("port") or 0,
                "user": target.get("user") or "",
            },
        }
        if record:
            result["app"] = {"id": record.get("id") or "", "name": record.get("name") or ""}
        if all_apps:
            result["all_apps"] = True
        if recheck_failed:
            result["recheck_failed"] = True
        if app_summary is not None:
            result["app_summary"] = app_summary
        result["report"] = format_preflight_report(result)
        with self._history_lock:
            existing = self.history()
            existing_all_apps = self.all_apps_history() if all_apps else []
            try:
                atomic_write_json(self.path, result)
            except OSError:
                LOG.warning("MacRunner could not save the preflight result.", exc_info=True)
            try:
                atomic_write_json(self.history_path, [result, *existing][:PREFLIGHT_HISTORY_LIMIT])
            except OSError:
                LOG.warning("MacRunner could not save the preflight history.", exc_info=True)
            if all_apps:
                try:
                    atomic_write_json(
                        self.all_apps_history_path,
                        [result, *existing_all_apps][:PREFLIGHT_ALL_APPS_HISTORY_LIMIT],
                    )
                except OSError:
                    LOG.warning("MacRunner could not save the All apps history.", exc_info=True)
        return result
