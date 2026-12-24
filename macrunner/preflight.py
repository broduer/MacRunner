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


class PreflightManager:
    """Run connection and install readiness checks, then keep the latest result."""

    def __init__(self, data_dir: Path, runtime: Any, library: Any = None, *, reach_timeout: float = 4.0):
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / "preflight.json"
        self.history_path = self.data_dir / "preflight_history.json"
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
        reasons: list[str] = []
        warnings: list[str] = []
        if unavailable_reason:
            reasons.append(unavailable_reason)
        else:
            macos_version = probe.get("VERSION", "").strip()
            minimum = str(record.get("min_macos") or "").strip()
            if minimum:
                if not macos_version:
                    reasons.append("MacRunner could not read the macOS version.")
                else:
                    compatibility = app_macos_compatibility(minimum, macos_version)
                    if not compatibility["compatible"]:
                        reasons.append(str(compatibility.get("message") or f"This app needs macOS {minimum} or newer."))
            free_kb_text = probe.get("FREE_KB", "").strip()
            try:
                free_bytes = max(0, int(free_kb_text) * 1024)
            except (TypeError, ValueError):
                free_bytes = -1
            try:
                app_size = max(0, int(record.get("size_bytes") or 0))
            except (TypeError, ValueError):
                app_size = 0
            if app_size > 0:
                if free_bytes < 0:
                    reasons.append("MacRunner could not read free disk space.")
                elif app_size > free_bytes:
                    reasons.append(
                        f"This app needs {format_bytes(app_size)} free. The Mac has {format_bytes(free_bytes)} free."
                    )
            arch = probe.get("ARCH", "").strip()
            architectures = record.get("architectures") or []
            if architectures:
                if not arch:
                    reasons.append("MacRunner could not read the CPU type.")
                else:
                    compatibility = app_arch_compatibility(architectures, arch)
                    if not compatibility["compatible"]:
                        reasons.append(str(compatibility.get("message") or "The CPU type does not fit this app."))
                    elif compatibility.get("message"):
                        warnings.append(str(compatibility["message"]))
        ok = not reasons
        if ok:
            message = "fits this Mac."
            if warnings:
                message = f"fits this Mac. {warnings[0]}"
        else:
            message = " ".join(reasons)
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

    def run(self, app_id: str | None = None, *, all_apps: bool = False) -> dict[str, Any]:
        if all_apps and app_id not in (None, ""):
            raise AppError("Choose one app or all apps, not both.", code="bad_request", status=400)
        all_records = self._all_app_records() if all_apps else []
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
            return self._save_result(checks, target, record, all_apps=all_apps, app_summary=app_summary)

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

        macos_version = probe.get("VERSION", "").strip()
        if not macos_version:
            add("macos_version", "macOS version", False, "Could not read the macOS version.")
        elif record:
            minimum = str(record.get("min_macos") or "").strip()
            compatibility = app_macos_compatibility(minimum, macos_version)
            if not compatibility["compatible"]:
                add("macos_version", "macOS version", False, compatibility["message"])
            elif minimum:
                add(
                    "macos_version",
                    "macOS version",
                    True,
                    f"macOS {macos_version} meets the app requirement (macOS {minimum} or newer).",
                )
            else:
                add("macos_version", "macOS version", True, f"macOS {macos_version}.")
        else:
            add("macos_version", "macOS version", True, f"macOS {macos_version}.")

        free_kb_text = probe.get("FREE_KB", "").strip()
        try:
            free_bytes = max(0, int(free_kb_text) * 1024)
        except (TypeError, ValueError):
            free_bytes = -1
        if free_bytes < 0:
            add("free_disk", "Free disk space", False, "Could not read free disk space on the Mac.")
        else:
            free_text = format_bytes(free_bytes)
            app_size = 0
            if record:
                try:
                    app_size = max(0, int(record.get("size_bytes") or 0))
                except (TypeError, ValueError):
                    app_size = 0
            if record and app_size > free_bytes:
                add(
                    "free_disk",
                    "Free disk space",
                    False,
                    f"{free_text} free, but {app_name} needs {format_bytes(app_size)}.",
                )
            elif record and app_size > 0:
                add(
                    "free_disk",
                    "Free disk space",
                    True,
                    f"{free_text} free. {app_name} needs {format_bytes(app_size)}.",
                )
            else:
                add("free_disk", "Free disk space", True, f"{free_text} free.")

        arch = probe.get("ARCH", "").strip()
        brand = probe.get("CPU", "").strip()
        cpu_desc = arch + (f" ({brand})" if brand else "")
        if not arch:
            add("cpu_type", "CPU type", False, "Could not read the CPU type.")
        elif record:
            compatibility = app_arch_compatibility(record.get("architectures") or [], arch)
            if not compatibility["compatible"]:
                add("cpu_type", "CPU type", False, f"{cpu_desc}. {compatibility['message']}")
            elif compatibility.get("message"):
                add("cpu_type", "CPU type", True, f"{cpu_desc}. {compatibility['message']}")
            else:
                add("cpu_type", "CPU type", True, f"{cpu_desc}.")
        else:
            add("cpu_type", "CPU type", True, f"{cpu_desc}.")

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
        if app_summary is not None:
            result["app_summary"] = app_summary
        result["report"] = format_preflight_report(result)
        with self._history_lock:
            existing = self.history()
            try:
                atomic_write_json(self.path, result)
            except OSError:
                LOG.warning("MacRunner could not save the preflight result.", exc_info=True)
            try:
                atomic_write_json(self.history_path, [result, *existing][:PREFLIGHT_HISTORY_LIMIT])
            except OSError:
                LOG.warning("MacRunner could not save the preflight history.", exc_info=True)
        return result
