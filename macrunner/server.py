"""Local HTTP API, static UI server, and WebSocket VNC bridge."""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import platform
import re
import secrets
import select
import shutil
import socket
import threading
import time
import traceback
from collections import deque
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import __version__, startup
from .access import (
    KEY_FILE_NAME,
    ROLE_OPERATOR,
    ROLE_OWNER,
    ROLE_READ_ONLY,
    SCOPE_FULL,
    KeyFileError,
    key_fingerprint,
    key_id_for,
    load_key_store,
    load_scoped_keys,
    normalize_role,
    normalize_scope,
    record_scope,
    scope_allows,
)
from .audit import AuditLog, DEFAULT_AUDIT_LIMIT
from .backups import BACKUP_ID_RE, VMBackupManager
from .clipboard import clipboard_status_for_bundle, handle_clipboard_api
from .config import ConfigError, ConfigStore
from .diskmaint import DiskManager
from .dmg import dmg_tool_label, find_7zip
from .firstboot import build_first_boot_state
from .installer import Installer
from .installjobs import InstallJobManager
from .installlogs import InstallLogStore
from .installqueue import InstallQueueManager
from .launchjobs import LaunchJobManager
from .library import Library, LibraryError
from .preflight import PreflightManager
from .provision import DEFAULT_DISK_GB, DEFAULT_MACOS_VERSION, MACOS_VERSIONS, VmProvisioner
from .qemu import OSK_RE, QemuError, QemuManager, normalize_shutdown_timeout
from .remote import find_ssh_tool
from .runtime import RuntimeManager
from .sshkey import ensure_ssh_key, inspect_ssh_key, managed_key_path
from .storage import StorageManager
from .support import (
    RECENT_INSTALL_LOG_LIMIT,
    build_setup_log,
    build_support_bundle,
    env_secret_values,
    redact_install_log,
    redact_job_json,
    redact_job_text,
    redact_log_meta,
    redact_queue_json,
    support_bundle_entries,
)
from .transfer import TransferError, TransferManager
from .uploads import UploadStore as ResumableUploadStore
from .util import (
    AppError,
    OperationGate,
    atomic_write_json,
    default_data_dir,
    ensure_dir,
    now_iso,
    open_folder_in_file_manager,
    read_json,
    safe_relative_path,
)
from .websocket import accept_key, bridge_websocket

LOG = logging.getLogger("macrunner.server")
STATIC_DIR = Path(__file__).resolve().parent / "static"
DEFAULT_PORT = 3847
MAX_JSON_BYTES = 1024 * 1024
ACCESS_KEY_HEADER = "X-MacRunner-Key"
ACCESS_COOKIE = "macrunner_access"
ACCESS_KEY_PARAM = "key"
JOB_ID_RE = re.compile(r"^[a-f0-9]{16}$")
JOB_STREAM_POLL_SECONDS = 0.2
JOB_STREAM_HEARTBEAT_SECONDS = 5.0
JOB_STREAM_MAX_SECONDS = 3600.0
JOB_STREAM_MAX_IDS = 50
JOB_STREAM_MAX_CONCURRENT = 16
JOB_STREAM_REPLAY_MAX_EVENTS = 256
JOB_STREAM_REPLAY_MAX_AGE_SECONDS = 3600.0
JOB_STREAM_WRITE_TIMEOUT_SECONDS = 10.0
JOB_STREAM_METRICS_HISTORY = 50
JOB_STREAM_SEND_BUFFER_BYTES = 8192
JOB_STREAM_EVENT_ID_RE = re.compile(r"^[0-9a-f]{12}-[0-9a-f]{16}$")
SCOPED_API_GET_PATTERNS = (
    re.compile(r"^/api/apps$"),
    re.compile(r"^/api/apps/[a-f0-9]{12}/icon$"),
    re.compile(r"^/api/jobs/stream$"),
    re.compile(r"^/api/queue/stream$"),
    re.compile(r"^/api/install/logs$"),
    re.compile(r"^/api/install/logs/[a-f0-9]{16}(/export)?$"),
    re.compile(r"^/api/install/jobs$"),
    re.compile(r"^/api/install/jobs/[a-f0-9]{16}$"),
    re.compile(r"^/api/launch/jobs$"),
    re.compile(r"^/api/launch/jobs/[a-f0-9]{16}$"),
    re.compile(r"^/api/install/queue$"),
)
SCOPED_API_POST_PATTERNS = (
    re.compile(r"^/api/apps/[a-f0-9]{12}/launch$"),
    re.compile(r"^/api/install/jobs/[a-f0-9]{16}/(cancel|retry)$"),
    re.compile(r"^/api/launch/jobs/[a-f0-9]{16}/(cancel|retry)$"),
    re.compile(r"^/api/install/queue$"),
    re.compile(r"^/api/install/queue/[a-f0-9]{16}/(cancel|retry|move)$"),
)
SCOPED_API_DELETE_PATTERNS = (
    re.compile(r"^/api/install/queue/[a-f0-9]{16}$"),
)


def _strip_host_brackets(host: str) -> str:
    raw = str(host or "").strip().lower()
    if raw.startswith("[") and raw.endswith("]"):
        return raw[1:-1]
    return raw


def is_loopback_bind_host(host: str) -> bool:
    raw = _strip_host_brackets(host)
    if raw == "localhost":
        return True
    try:
        return ipaddress.ip_address(raw).is_loopback
    except ValueError:
        return False


def ensure_bind_allowed(host: str, allow_remote: bool = False) -> None:
    if allow_remote or is_loopback_bind_host(host):
        return
    target = str(host).strip() or "all addresses"
    raise AppError(
        f"MacRunner will not listen on {target} without --allow-remote. Use 127.0.0.1 for this PC only, "
        "or add --allow-remote to allow other devices to connect.",
        code="non_local_bind_blocked",
    )


def _parse_host_header(value: str) -> tuple[str, int] | None:
    text = str(value or "").strip().lower()
    if not text or any(char in text for char in "/\\@?#") or any(char.isspace() for char in text):
        return None
    if text.startswith("["):
        end = text.find("]")
        if end < 0:
            return None
        hostname = text[1:end]
        suffix = text[end + 1 :]
        if suffix == "":
            port_text = ""
        elif suffix.startswith(":"):
            port_text = suffix[1:]
        else:
            return None
    else:
        if text.count(":") > 1:
            return None
        if ":" in text:
            hostname, port_text = text.rsplit(":", 1)
        else:
            hostname, port_text = text, ""
    if not hostname:
        return None
    if port_text == "":
        port = 80
    elif port_text.isdigit():
        port = int(port_text)
        if not 1 <= port <= 65535:
            return None
    else:
        return None
    return hostname, port


def host_is_allowed(value: str, port: int, *, allow_remote: bool = False, bind_host: str = "") -> bool:
    parsed = _parse_host_header(value)
    if parsed is None:
        return False
    hostname, host_port = parsed
    if host_port != int(port):
        return False
    if is_loopback_bind_host(hostname):
        return True
    if not allow_remote:
        return False
    bind = _strip_host_brackets(bind_host)
    if bind and bind not in ("0.0.0.0", "::"):
        return hostname == bind
    try:
        ipaddress.ip_address(hostname)
        return True
    except ValueError:
        return False


MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".txt": "text/plain; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
}


def _preflight_app_options(library: Any) -> list[dict[str, str]]:
    apps: list[dict[str, str]] = []
    for item in library.list_apps():
        if not isinstance(item, dict) or not item.get("id"):
            continue
        name = str(item.get("name") or item.get("bundle_name") or item.get("id") or "").strip()
        apps.append({"id": str(item["id"]), "name": name or str(item["id"])})
    apps.sort(key=lambda item: item["name"].casefold())
    return apps


def redact_setup_state(
    state: Any,
    *,
    config: dict[str, Any] | None,
    secrets: tuple[str, ...],
) -> Any:
    """Redact setup status text and log lines before they leave the server."""
    if not isinstance(state, dict):
        return state
    clean = dict(state)
    for field in ("message", "error"):
        if isinstance(clean.get(field), str):
            clean[field] = redact_job_text(clean[field], config=config, extra_secrets=secrets)
    logs = clean.get("logs")
    if isinstance(logs, list):
        clean["logs"] = [
            redact_job_text(line, config=config, extra_secrets=secrets)
            if isinstance(line, str)
            else line
            for line in logs
        ]
    return clean


class AppContext:
    def __init__(self, data_dir: Path | None = None, max_upload_bytes: int | None = None):
        self.data_dir = Path(data_dir) if data_dir is not None else default_data_dir()
        ensure_dir(self.data_dir)
        ensure_dir(self.data_dir / "tmp")
        self.config_store = ConfigStore(self.data_dir)
        self.audit_log = AuditLog(self.data_dir)
        self.tray_sync: Callable[[bool, int], None] | None = None
        self.library = Library(self.data_dir)
        self.install_logs = InstallLogStore(self.data_dir)
        self.installer = Installer(self.library, self.data_dir, log_store=self.install_logs)
        self.qemu = QemuManager(self.data_dir, self.config_store)
        self.vm_gate = OperationGate(self.data_dir)
        self.provisioner = VmProvisioner(self.data_dir, self.config_store, qemu=self.qemu, gate=self.vm_gate)
        self.runtime = RuntimeManager(self.config_store, self.library, self.qemu, self.data_dir, provisioner=self.provisioner, gate=self.vm_gate)
        self.backups = VMBackupManager(self.data_dir, self.config_store, self.qemu, provisioner=self.provisioner, gate=self.vm_gate)
        self.uploads = ResumableUploadStore(self.data_dir, max_upload_bytes)
        self.disk = DiskManager(self.data_dir, self.config_store, self.qemu, gate=self.vm_gate)
        self.storage = StorageManager(self.data_dir, gate=self.vm_gate, upload_max_age_hours=self.uploads.max_age_hours, uploads=self.uploads)
        self.transfers = TransferManager(self.data_dir, self.runtime, self.uploads, installer=self.installer)
        self.install_jobs = InstallJobManager(self.uploads, self.installer, self.data_dir)
        self.launch_jobs = LaunchJobManager(self.runtime, self.data_dir)
        self.preflight = PreflightManager(self.data_dir, self.runtime, self.library)
        self.install_queue = InstallQueueManager(
            self.data_dir,
            self.library,
            self.runtime,
            self.preflight,
            install_jobs=self.install_jobs,
            install_logs=self.install_logs,
        )
        try:
            self.backups.cleanup_stale()
            self.library.cleanup_staging()
            self.uploads.cleanup_stale()
            self.transfers.cleanup_stale()
            self.install_jobs.prune()
            self.launch_jobs.prune()
        except (OSError, AppError):
            pass
        try:
            self.qemu.ensure_power_watcher()
        except Exception:
            LOG.warning("MacRunner could not check the VM power watcher.", exc_info=True)

    def vm_setup_payload(self, full: bool = True, state: dict[str, Any] | None = None) -> dict[str, Any]:
        state = state if state is not None else self.provisioner.status()
        if full:
            return state
        keys = ("status", "ready", "running", "current_step", "message", "error", "macos_version", "macos_label", "disk_gb", "current_macos_version", "checks", "preflight", "updated_at", "macos_versions")
        return {key: state.get(key) for key in keys}

    def backups_payload(self) -> dict[str, Any]:
        return self.backups.snapshot()

    def storage_payload(self) -> dict[str, Any]:
        return self.storage.snapshot(setup_active=self.provisioner.is_running())

    def redaction_material(
        self, extra_secrets: tuple[str, ...] | list[str] = ()
    ) -> tuple[dict[str, Any] | None, tuple[str, ...]]:
        """Collect saved config and secrets used to redact job, queue, and log output."""
        config: dict[str, Any] | None = None
        raw = read_json(self.data_dir / "config.json", None)
        if isinstance(raw, dict):
            config = raw
        else:
            try:
                loaded = self.config_store.load()
                config = loaded if isinstance(loaded, dict) else None
            except Exception:
                config = None
        values: list[str] = list(env_secret_values())
        for entry in load_scoped_keys(self.data_dir):
            key = str(entry.get("key") or "")
            if key:
                values.append(key)
        saved_state = read_json(self.data_dir / "server_state.json", None)
        if isinstance(saved_state, dict):
            saved_key = saved_state.get("access_key")
            if isinstance(saved_key, str) and saved_key:
                values.append(saved_key)
        for item in extra_secrets or ():
            if isinstance(item, str) and item:
                values.append(item)
        unique: list[str] = []
        seen: set[str] = set()
        for value in sorted(values, key=len, reverse=True):
            if value and value not in seen:
                seen.add(value)
                unique.append(value)
        return config, tuple(unique)

    def jobs_snapshot(self, extra_secrets: tuple[str, ...] = ()) -> dict[str, Any]:
        config, secrets = self.redaction_material(extra_secrets)
        install = redact_job_json(self.install_jobs.list(), config=config, extra_secrets=secrets)
        launch = redact_job_json(self.launch_jobs.list(), config=config, extra_secrets=secrets)
        queue = redact_queue_json(self.install_queue.snapshot(), config=config, extra_secrets=secrets)
        return {
            "generated_at": now_iso(),
            "install": install if isinstance(install, list) else [],
            "launch": launch if isinstance(launch, list) else [],
            "install_queue": queue if isinstance(queue, dict) else {"items": []},
            "transfers": self.transfers.active_jobs(),
            "active_uploads": self.uploads.active_sessions(),
        }

    def clean_storage(self, ids: list[str] | None = None) -> dict[str, Any]:
        return self.storage.clean(ids, setup_active=self.provisioner.is_running())

    def ssh_key_payload(self) -> dict[str, Any]:
        cfg = self.config_store.load()
        info = inspect_ssh_key(self.data_dir)
        configured = str(cfg["runtime"]["ssh"].get("key_path") or "")
        info["configured_key_path"] = configured
        if configured:
            left = os.path.normcase(os.path.abspath(os.path.expanduser(configured)))
            right = os.path.normcase(os.path.abspath(os.path.expanduser(str(info["key_path"]))))
            info["saved"] = left == right
        else:
            info["saved"] = False
        return info

    def first_boot_payload(self, setup_state: dict[str, Any] | None = None, status: dict[str, Any] | None = None) -> dict[str, Any]:
        cfg = self.config_store.load()
        setup_state = setup_state if setup_state is not None else self.provisioner.status(cfg=cfg)
        status = status if status is not None else self.runtime.status(refresh=False, cfg=cfg, setup=setup_state)
        try:
            key_info = self.ssh_key_payload()
        except AppError as exc:
            key_info = {
                "exists": False,
                "key_path": str(managed_key_path(self.data_dir)),
                "public_key": "",
                "configured_key_path": str(cfg["runtime"]["ssh"].get("key_path") or ""),
                "saved": False,
                "error": exc.message,
            }
        return build_first_boot_state(setup=setup_state, runtime=status, ssh_key=key_info)

    def diagnostics(self, extra_secrets: tuple[str, ...] = ()) -> dict[str, Any]:
        cfg = self.config_store.load()
        redact_config, redact_secrets = self.redaction_material(extra_secrets)
        setup_state = self.provisioner.status(cfg=cfg)
        runtime_state = self.runtime.status(refresh=False, cfg=cfg, setup=setup_state)
        doctor = self.runtime.doctor(refresh=False)
        backup_items = self.backups.list()
        try:
            key_info = inspect_ssh_key(self.data_dir)
        except AppError as exc:
            key_info = {"exists": False, "key_path": str(managed_key_path(self.data_dir)), "public_key": "", "error": exc.message}
        settings = self.config_store.redacted()
        extra_args = settings["runtime"]["qemu"].get("extra_args")
        if isinstance(extra_args, str):
            settings["runtime"]["qemu"]["extra_args"] = OSK_RE.sub(r"\1***", extra_args)
        return {
            "generated_at": now_iso(),
            "version": __version__,
            "redacted": True,
            "note": "The Apple OSK, proxy password, private SSH key, and uploaded files are not included.",
            "platform": {
                "system": platform.system(),
                "release": platform.release(),
                "machine": platform.machine(),
                "python": platform.python_version(),
            },
            "runtime": runtime_state,
            "settings": settings,
            "startup": startup.startup_status(),
            "doctor": doctor,
            "vm_setup": redact_setup_state(setup_state, config=redact_config, secrets=redact_secrets),
            "qemu_command": self.qemu.command_preview(cfg),
            "qemu_log": redact_job_text(
                self.qemu.logs(120), config=redact_config, extra_secrets=redact_secrets
            ),
            "backups": backup_items,
            "ssh_key": key_info,
            "jobs": self.jobs_snapshot(extra_secrets=extra_secrets),
        }

    def support_bundle(self, extra_secrets: tuple[str, ...] = ()) -> tuple[bytes, str]:
        """Build one redacted ZIP with diagnostics, setup, VM, launch, and install logs."""
        redact_config, redact_secrets = self.redaction_material(extra_secrets)
        secrets = [str(item) for item in redact_secrets if item]
        saved_state = read_json(self.data_dir / "server_state.json", None)
        if isinstance(saved_state, dict):
            saved_key = saved_state.get("access_key")
            if isinstance(saved_key, str) and saved_key:
                secrets.append(saved_key)
        diagnostics = self.diagnostics(extra_secrets=tuple(secrets))
        diagnostics["note"] = (
            "The Apple OSK, proxy password, private SSH key, access key, and uploaded files are not included."
        )
        install_logs: list[tuple[str, str]] = []
        for item in self.install_logs.list_logs(RECENT_INSTALL_LOG_LIMIT):
            log_id = str(item.get("id") or "")
            if not log_id:
                continue
            data = self.install_logs.read(log_id)
            if data is None:
                continue
            log_info = data.get("log") if isinstance(data.get("log"), dict) else item
            install_logs.append(
                (str(log_info.get("filename") or f"{log_id}.log"), str(data.get("content") or ""))
            )
        all_apps_history, all_apps_comparison = self.preflight.all_apps_snapshot()
        return build_support_bundle(
            diagnostics=diagnostics,
            setup_log=build_setup_log(diagnostics),
            vm_log=self.qemu.export_log(),
            launch_log=self.runtime.launch_log_text(),
            install_logs=install_logs,
            preflight=self.preflight.last_result(),
            preflight_history=self.preflight.history(),
            all_apps_history=all_apps_history,
            all_apps_comparison=all_apps_comparison,
            clipboard_status=clipboard_status_for_bundle(self.data_dir),
            jobs=self.jobs_snapshot(extra_secrets=tuple(secrets)),
            config=redact_config,
            extra_secrets=tuple(secrets),
        )

    def save_support_bundle(self, extra_secrets: tuple[str, ...] = ()) -> tuple[Path, Path]:
        """Save the latest support bundle ZIP in the support folder and return both paths."""
        data, filename = self.support_bundle(extra_secrets=extra_secrets)
        folder = ensure_dir(self.data_dir / "support")
        target = folder / filename
        target.write_bytes(data)
        return folder, target

    def support_bundle_preview(self, extra_secrets: tuple[str, ...] = ()) -> dict[str, Any]:
        """Return the file list and sizes shown before the support bundle download."""
        data, filename = self.support_bundle(extra_secrets=extra_secrets)
        files = support_bundle_entries(data)
        return {
            "filename": filename,
            "download_url": "/api/support/bundle",
            "note": "Secrets are hidden. The Apple OSK, proxy password, private keys, access key, and URL key values are masked.",
            "files": files,
            "file_count": len(files),
            "total_bytes": sum(item["size_bytes"] for item in files),
        }

    def overview(self, refresh: bool = False) -> dict[str, Any]:
        cfg = self.config_store.load()
        setup_state = self.provisioner.status(cfg=cfg)
        status = self.runtime.status(refresh=refresh, cfg=cfg, setup=setup_state)
        apps = self.library.list_apps()
        running = set(status.get("running_ids") or [])
        for app in apps:
            app["running"] = app["id"] in running
        extractor = dmg_tool_label(data_dir=self.data_dir)
        first_boot = self.first_boot_payload(setup_state=setup_state, status=status)
        all_apps_history, comparison = self.preflight.all_apps_snapshot()
        return {
            "version": __version__,
            "platform": platform.system(),
            "data_dir": str(self.data_dir),
            "apps": apps,
            "counts": {
                "apps": len(apps),
                "running": sum(1 for app in apps if app["running"]),
                "library_bytes": sum(int(app.get("size_bytes") or 0) for app in apps),
            },
            "runtime": status,
            "vm_setup": self.vm_setup_payload(full=False, state=setup_state),
            "first_boot": first_boot,
            "extractor": extractor or "",
            "dmg_reader_ready": bool(extractor),
            "preflight": {
                "latest_all_apps": all_apps_history[0] if all_apps_history else None,
                "comparison": comparison,
            },
        }

    def latest_preflight_failed_count(self) -> int:
        runs = self.preflight.all_apps_history()
        latest = runs[0] if runs else None
        summary = latest.get("app_summary") if isinstance(latest, dict) else None
        try:
            return max(0, int(summary.get("failed") or 0)) if isinstance(summary, dict) else 0
        except (TypeError, ValueError):
            return 0

    def sync_tray(self, enabled: bool) -> None:
        callback = self.tray_sync
        if callback is None:
            return
        try:
            callback(bool(enabled), self.latest_preflight_failed_count())
        except Exception:
            LOG.warning("MacRunner could not update the tray icon.", exc_info=True)

    def refresh_tray(self) -> None:
        cfg = self.config_store.load()
        self.sync_tray(bool(cfg.get("runtime", {}).get("start_at_sign_in")))

    def update_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ConfigError("Settings must be a JSON object.")
        if "runtime" not in payload:
            raise ConfigError("runtime is required.")

        def apply_sign_in(new_config: dict[str, Any], previous: dict[str, Any]) -> None:
            old_enabled = bool(previous["runtime"].get("start_at_sign_in"))
            new_enabled = bool(new_config["runtime"].get("start_at_sign_in"))
            if new_enabled:
                if new_enabled != old_enabled or startup.startup_status().get("supported"):
                    startup.sync_start_at_sign_in(True, strict=True)
            elif old_enabled:
                startup.sync_start_at_sign_in(False, strict=True)

        updated = self.config_store.update(payload, after_save=apply_sign_in)
        self.runtime.config_changed()
        self.sync_tray(bool(updated["runtime"].get("start_at_sign_in")))
        return self.settings_payload()

    def settings_payload(self) -> dict[str, Any]:
        cfg = self.config_store.load()
        redacted = self.config_store.redacted()
        setup_state = self.provisioner.status(cfg=cfg)
        return {
            "runtime": redacted["runtime"],
            "startup": startup.startup_status(),
            "network": redacted["network"],
            "tools": {
                "dmg_reader": dmg_tool_label(data_dir=self.data_dir) or "",
                "sevenzip": find_7zip(self.data_dir) or "",
                "ssh": find_ssh_tool("ssh") or "",
                "scp": find_ssh_tool("scp") or "",
                "qemu": setup_state["checks"].get("qemu_path") or "",
            },
            "paths": {
                "data_dir": str(self.data_dir),
                "library": str(self.library.apps_root),
                "vm_dir": str(self.provisioner.vm_dir),
            },
            "vm_setup": self.vm_setup_payload(full=False, state=setup_state),
            "version": __version__,
        }


    def close(self) -> None:
        """Stop background helpers started by this context."""
        try:
            self.install_queue.close()
        except Exception:
            pass
        try:
            self.runtime.close()
        except Exception:
            pass


class MacRunnerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 64

    def __init__(
        self,
        server_address: tuple[Any, ...],
        handler: type[BaseHTTPRequestHandler],
        app_context: AppContext,
        *,
        access_key: str | None = None,
        allow_remote: bool = False,
        bind_host: str = "",
        max_streams: int | None = None,
        scoped_keys: list[dict[str, Any]] | None = None,
    ):
        self.app = app_context
        self.access_key = access_key or secrets.token_urlsafe(32)
        self.primary_key_fingerprint = key_fingerprint(self.access_key)
        self._access_lock = threading.Lock()
        self._access_path = Path(app_context.data_dir) / KEY_FILE_NAME
        self._access_use_file = scoped_keys is None
        self._access_file_signature: Any = None
        self.access_error = ""
        self._known_secret_keys: set[str] = {self.access_key}
        self.access_grants: dict[str, str] = {}
        self.access_roles: dict[str, str] = {}
        self.access_ids: dict[str, str] = {}
        self.access_fingerprints: dict[str, tuple[str, str, str]] = {}
        self._replace_access_locked([])
        if scoped_keys is not None:
            self._replace_access_locked(list(scoped_keys))
        else:
            self.refresh_access(force=True)
        self.allow_remote = bool(allow_remote)
        self.bind_host = str(bind_host or "").strip()
        self.max_streams = max(1, int(max_streams)) if max_streams is not None else JOB_STREAM_MAX_CONCURRENT
        self.upload_cleanup_stop: threading.Event | None = None
        self.stopping = threading.Event()
        self.stream_lock = threading.Lock()
        self.stream_count = 0
        self.stream_opens_total = 0
        self.stream_closes_total = 0
        self.stream_refused: dict[str, int] = {}
        self._stream_active: dict[str, dict[str, Any]] = {}
        self._stream_history: deque[dict[str, Any]] = deque(maxlen=JOB_STREAM_METRICS_HISTORY)
        self.replay_lock = threading.Lock()
        self.stream_replay: deque[dict[str, Any]] = deque()
        self._stream_replay_by_id: dict[str, dict[str, Any]] = {}
        self._stream_last_events: dict[tuple[str, str], tuple[str, str]] = {}
        self._stream_seq = 0
        self.stream_replay_max: int | None = None
        self.stream_replay_age: float | None = None
        super().__init__(server_address, handler)

    def _build_access_maps(
        self, entries: list[dict[str, Any]]
    ) -> tuple[dict[str, str], dict[str, str], dict[str, str], dict[str, tuple[str, str, str]], set[str]]:
        grants: dict[str, str] = {self.access_key: SCOPE_FULL}
        roles: dict[str, str] = {self.access_key: ROLE_OWNER}
        ids: dict[str, str] = {self.access_key: "primary"}
        fingerprints: dict[str, tuple[str, str, str]] = {
            self.primary_key_fingerprint: (SCOPE_FULL, ROLE_OWNER, "primary")
        }
        known = set(self._known_secret_keys)
        known.add(self.access_key)
        for raw in entries:
            if not isinstance(raw, dict):
                continue
            key = str(raw.get("key") or "").strip()
            if not key or len(key) > 512 or key in grants or key == self.access_key:
                continue
            scope = normalize_scope(raw.get("scope"), default="")
            role = normalize_role(raw.get("role"), default=ROLE_OPERATOR)
            if not scope or scope == SCOPE_FULL or role not in (ROLE_OPERATOR, ROLE_READ_ONLY):
                continue
            key_id = str(raw.get("id") or "").strip() or key_id_for(key)
            grants[key] = scope
            roles[key] = role
            ids[key] = key_id
            fingerprints[key_fingerprint(key)] = (scope, role, key_id)
            known.add(key)
        return grants, roles, ids, fingerprints, known

    def _replace_access_locked(self, entries: list[dict[str, Any]]) -> None:
        grants, roles, ids, fingerprints, known = self._build_access_maps(entries)
        self.access_grants = grants
        self.access_roles = roles
        self.access_ids = ids
        self.access_fingerprints = fingerprints
        self._known_secret_keys = known

    def refresh_access(self, force: bool = False) -> None:
        """Reload the scoped-key file when it changes. Bad files fail closed."""
        if not self._access_use_file:
            return
        with self._access_lock:
            path = self._access_path
            try:
                info = os.lstat(path)
                signature: Any = (
                    info.st_mode,
                    getattr(info, "st_uid", 0),
                    info.st_size,
                    info.st_mtime_ns,
                    info.st_ino,
                    info.st_ctime_ns,
                )
            except FileNotFoundError:
                signature = None
            except OSError:
                signature = ("unreadable",)
            if not force and signature == self._access_file_signature:
                return
            entries: list[dict[str, str]] = []
            error = ""
            if signature is None:
                entries = []
            elif signature == ("unreadable",):
                error = "The access key file could not be read."
            else:
                try:
                    entries = load_key_store(path.parent)
                except KeyFileError as exc:
                    entries = []
                    error = str(exc)
            self._replace_access_locked(entries)
            self._access_file_signature = signature
            changed = error != self.access_error
            self.access_error = error
            if error and changed:
                LOG.warning("MacRunner rejected the access key file: %s", error)

    def match_access_key(self, candidate: Any) -> tuple[str, str, str, str] | None:
        if not isinstance(candidate, str) or not candidate:
            return None
        encoded = candidate.encode("utf-8")
        with self._access_lock:
            for key, scope in self.access_grants.items():
                try:
                    if secrets.compare_digest(encoded, str(key).encode("utf-8")):
                        role = self.access_roles.get(key, ROLE_OPERATOR)
                        key_id = self.access_ids.get(key, "")
                        return (scope, role, key_id, key_fingerprint(key))
                except (TypeError, ValueError):
                    continue
        return None

    def grant_for_fingerprint(self, fingerprint: str) -> tuple[str, str, str] | None:
        if not fingerprint:
            return None
        with self._access_lock:
            return self.access_fingerprints.get(fingerprint)

    def secret_keys(self) -> tuple[str, ...]:
        with self._access_lock:
            return tuple(str(key) for key in self._known_secret_keys if key)

    def begin_stream(self, kind: str = "job") -> str | None:
        """Reserve a stream slot and return a stream id, or None when full."""
        with self.stream_lock:
            if self.stream_count >= self.max_streams:
                return None
            stream_id = secrets.token_hex(6)
            now = time.monotonic()
            self.stream_count += 1
            self.stream_opens_total += 1
            self._stream_active[stream_id] = {
                "id": stream_id,
                "kind": str(kind or "job"),
                "started": now,
                "reason": "",
                "job_count": 0,
                "item_count": 0,
            }
            return stream_id

    def update_stream_counts(
        self,
        stream_id: str | None,
        *,
        job_count: int | None = None,
        item_count: int | None = None,
    ) -> None:
        if stream_id is None:
            return
        with self.stream_lock:
            active = self._stream_active.get(stream_id)
            if active is None:
                return
            if job_count is not None:
                active["job_count"] = max(0, int(job_count))
            if item_count is not None:
                active["item_count"] = max(0, int(item_count))

    def refuse_stream(self, reason: str, kind: str = "job") -> None:
        label = str(reason or "refused")[:60]
        with self.stream_lock:
            self.stream_refused[label] = self.stream_refused.get(label, 0) + 1

    def end_stream(self, stream_id: str | None = None, reason: str = "closed") -> None:
        with self.stream_lock:
            now = time.monotonic()
            if stream_id is not None:
                active = self._stream_active.pop(stream_id, None)
                if active is not None:
                    self._stream_history.append(
                        {
                            "id": stream_id,
                            "kind": str(active.get("kind") or "job"),
                            "active": False,
                            "wait_seconds": round(max(0.0, now - float(active.get("started") or now)), 3),
                            "reason": str(reason or "closed")[:60],
                            "job_count": int(active.get("job_count") or 0),
                            "item_count": int(active.get("item_count") or 0),
                        }
                    )
            self.stream_count = max(0, self.stream_count - 1)
            self.stream_closes_total += 1

    def stream_metrics(self) -> dict[str, Any]:
        with self.stream_lock:
            now = time.monotonic()
            active = [
                {
                    "id": item["id"],
                    "kind": item["kind"],
                    "active": True,
                    "wait_seconds": round(max(0.0, now - float(item["started"])), 3),
                    "reason": "",
                    "job_count": int(item.get("job_count") or 0),
                    "item_count": int(item.get("item_count") or 0),
                }
                for item in self._stream_active.values()
            ]
            recent = [dict(item) for item in self._stream_history]
            refused = dict(self.stream_refused)
            return {
                "active": self.stream_count,
                "max_concurrent": self.max_streams,
                "opened_total": self.stream_opens_total,
                "closed_total": self.stream_closes_total,
                "refused_total": sum(refused.values()),
                "refused_reasons": refused,
                "streams": active + recent,
            }

    def _prune_replay_locked(self, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        max_events = JOB_STREAM_REPLAY_MAX_EVENTS if self.stream_replay_max is None else int(self.stream_replay_max)
        max_age = JOB_STREAM_REPLAY_MAX_AGE_SECONDS if self.stream_replay_age is None else float(self.stream_replay_age)
        while self.stream_replay:
            oldest = self.stream_replay[0]
            if len(self.stream_replay) > max(1, max_events) or now - float(oldest["created"]) > max(0.0, max_age):
                removed = self.stream_replay.popleft()
                self._stream_replay_by_id.pop(str(removed["id"]), None)
                continue
            break

    def record_stream_event(
        self, job_id: str, encoded: str, *, kind: str = "job", scope: str = SCOPE_FULL
    ) -> str:
        """Save one already-redacted job or queue event for Last-Event-ID replay.

        Several streams can watch the same item. One state change gets one
        replay entry and one event id, not one entry per watcher.
        """
        target = str(job_id)
        stream_kind = str(kind or "job")
        entry_scope = record_scope({"scope": scope})
        encoded_text = str(encoded)
        with self.replay_lock:
            now = time.monotonic()
            self._prune_replay_locked(now)
            dedupe_key = (stream_kind, target)
            last = self._stream_last_events.get(dedupe_key)
            if (
                last is not None
                and last[0] == encoded_text
                and last[1] in self._stream_replay_by_id
                and str(self._stream_replay_by_id[last[1]].get("scope") or "") == entry_scope
            ):
                return last[1]
            self._stream_seq += 1
            event_id = f"{self._stream_seq:012x}-{secrets.token_hex(8)}"
            entry = {
                "id": event_id,
                "job_id": target,
                "kind": stream_kind,
                "scope": entry_scope,
                "data": encoded_text,
                "created": now,
            }
            self.stream_replay.append(entry)
            self._stream_replay_by_id[event_id] = entry
            self._stream_last_events[dedupe_key] = (encoded_text, event_id)
            self._prune_replay_locked(now)
            return event_id

    def replay_stream_events(
        self,
        last_event_id: str,
        *,
        ids: list[str],
        all_jobs: bool,
        kind: str = "job",
        grant_scope: str = SCOPE_FULL,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        """Return replay entries after last_event_id for this stream's kind and scope."""
        error = AppError(
            "The replay position is not valid for this stream. Start a new stream.",
            code="invalid_last_event_id",
            status=400,
        )
        if len(last_event_id) > 64 or not JOB_STREAM_EVENT_ID_RE.fullmatch(last_event_id):
            raise error
        with self.replay_lock:
            now = time.monotonic()
            self._prune_replay_locked(now)
            anchor = self._stream_replay_by_id.get(last_event_id)
            if anchor is None:
                raise error
            if str(anchor.get("kind") or "job") != str(kind or "job"):
                raise error
            if not scope_allows(grant_scope, str(anchor.get("scope") or SCOPE_FULL)):
                raise error
            allowed = set(ids)
            if not all_jobs and str(anchor.get("job_id") or "") not in allowed:
                raise error
            entries = list(self.stream_replay)
            start = next((index for index, item in enumerate(entries) if item["id"] == last_event_id), -1)
            if start < 0:
                raise error
            replay = [
                dict(item)
                for item in entries[start + 1 :]
                if str(item.get("kind") or "job") == str(kind or "job")
                and scope_allows(grant_scope, str(item.get("scope") or SCOPE_FULL))
                and (all_jobs or str(item.get("job_id") or "") in allowed)
            ]
            return replay, dict(anchor)

    def stream_replay_entries(self) -> list[dict[str, Any]]:
        """Copy the bounded redacted replay buffer for tests and diagnostics."""
        with self.replay_lock:
            return [dict(entry) for entry in self.stream_replay]

    def shutdown(self) -> None:
        self.stopping.set()
        super().shutdown()

    def server_close(self) -> None:
        self.stopping.set()
        stop = getattr(self, "upload_cleanup_stop", None)
        if stop is not None:
            stop.set()
            self.upload_cleanup_stop = None
        try:
            self.app.close()
        except Exception:
            pass
        super().server_close()


class MacRunnerHTTPServerV6(MacRunnerHTTPServer):
    address_family = socket.AF_INET6


class MacRunnerHandler(BaseHTTPRequestHandler):
    server_version = "MacRunner"
    sys_version = ""
    protocol_version = "HTTP/1.1"
    server: MacRunnerHTTPServer  # type: ignore[assignment]

    # ---- basic response helpers ---------------------------------------

    def log_message(self, fmt: str, *args: Any) -> None:
        message = re.sub(r"(?i)([?&]key=)[^&\s\"]+", r"\1***", fmt % args)
        LOG.debug("%s - %s", self.address_string(), message)

    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        *,
        cache: str = "no-store",
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self._last_status = int(status)
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Connection", "close")
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass
        self.close_connection = True

    def _send_json(self, status: int, payload: Any) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8")

    def _send_error_json(self, status: int, message: str, code: str = "error", detail: str = "", data: Any = None) -> None:
        self._last_error_code = str(code or "error")
        payload: dict[str, Any] = {"error": {"code": code, "message": message}}
        if detail:
            payload["error"]["detail"] = detail
        if isinstance(data, dict) and data:
            payload["error"]["data"] = data
        self._send_json(status, payload)

    def _redaction_material(self) -> tuple[dict[str, Any] | None, tuple[str, ...]]:
        return self.app.redaction_material(extra_secrets=self.server.secret_keys())

    def _redact_job(self, job: Any, material: tuple[dict[str, Any] | None, tuple[str, ...]] | None = None) -> Any:
        config, secrets = material if material is not None else self._redaction_material()
        return redact_job_json(job, config=config, extra_secrets=secrets)

    def _redact_jobs(self, jobs: Any, material: tuple[dict[str, Any] | None, tuple[str, ...]] | None = None) -> Any:
        config, secrets = material if material is not None else self._redaction_material()
        clean = redact_job_json(jobs, config=config, extra_secrets=secrets)
        return clean if isinstance(clean, list) else []

    def _redact_payload_jobs(self, payload: dict[str, Any]) -> dict[str, Any]:
        material = self._redaction_material()
        clean = dict(payload)
        if "job" in clean and clean["job"] is not None:
            clean["job"] = self._redact_job(clean["job"], material)
        if isinstance(clean.get("jobs"), list):
            clean["jobs"] = self._redact_jobs(clean["jobs"], material)
        return clean

    def _scoped_queue_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        clean = dict(payload)
        if not self._is_full_scope():
            if isinstance(clean.get("items"), list):
                clean["items"] = [item for item in clean["items"] if self._can_record(item)]
            if isinstance(clean.get("item"), dict) and not self._can_record(clean["item"]):
                clean.pop("item", None)
        return clean

    def _send_queue_json(self, status: int, payload: dict[str, Any]) -> None:
        config, secrets = self._redaction_material()
        clean = redact_queue_json(self._scoped_queue_payload(payload), config=config, extra_secrets=secrets)
        self._send_json(status, clean if isinstance(clean, dict) else payload)

    def _redact_queue_item(self, item: dict[str, Any]) -> dict[str, Any]:
        config, secrets = self._redaction_material()
        clean = redact_queue_json({"item": item}, config=config, extra_secrets=secrets)
        if isinstance(clean, dict) and isinstance(clean.get("item"), dict):
            return clean["item"]
        return dict(item)

    def _require_queue_item(self, item_id: str) -> dict[str, Any]:
        snapshot = self.app.install_queue.snapshot()
        item = next((entry for entry in snapshot.get("items") or [] if entry.get("id") == item_id), None)
        if item is None or not self._can_record(item):
            raise AppError(
                "This queue item was not found. It may have been removed.",
                code="queue_item_not_found",
                status=404,
            )
        return item

    def _send_file(self, path: Path, *, cache: str = "no-cache", csp: bool = False) -> None:
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            self._send_error_json(404, "File not found.", code="not_found")
            return
        except OSError as exc:
            self._send_error_json(500, f"Could not read the file: {exc}")
            return
        content_type = MIME_TYPES.get(path.suffix.lower(), "application/octet-stream")
        extra: dict[str, str] = {}
        if csp:
            extra["Content-Security-Policy"] = (
                "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data: blob:; font-src 'self'; connect-src 'self' ws: wss:; "
                "frame-ancestors *; base-uri 'self'; form-action 'self'"
            )
        self._send_bytes(200, data, content_type, cache=cache, extra_headers=extra)

    def _read_json(self) -> dict[str, Any]:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            raise AppError("A Content-Length header is required.", code="length_required", status=411)
        try:
            length = int(raw_length)
        except ValueError:
            raise AppError("Content-Length is not valid.", code="bad_request") from None
        if length < 0 or length > MAX_JSON_BYTES:
            raise AppError("The request body is too large.", code="too_large", status=413)
        raw = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise AppError("The request body must be valid JSON.", code="bad_json") from None
        if not isinstance(payload, dict):
            raise AppError("The request body must be a JSON object.", code="bad_json")
        return payload

    def _read_optional_json(self) -> dict[str, Any]:
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            return {}
        try:
            length = int(raw_length)
        except ValueError:
            raise AppError("Content-Length is not valid.", code="bad_request") from None
        if length == 0:
            return {}
        return self._read_json()

    def _require_app(self, app_id: str) -> dict[str, Any]:
        record = self.app.library.get_app(app_id)
        if record is None:
            raise AppError("That app is not in the library.", code="app_not_found", status=404)
        return record

    @property
    def app(self) -> AppContext:
        return self.server.app

    # ---- access scope ---------------------------------------------------

    _request_scope: str = ""
    _request_role: str = ""
    _request_key_id: str = ""
    _request_key_fingerprint: str = ""
    _request_is_owner: bool = False
    _last_status: int = 0
    _last_error_code: str = ""

    def _apply_request_grant(self, grant: tuple[str, str, str, str]) -> None:
        scope, role, key_id, fingerprint = grant
        self._request_scope = scope
        self._request_role = role
        self._request_key_id = key_id
        self._request_key_fingerprint = fingerprint
        self._request_is_owner = bool(scope == SCOPE_FULL and role == ROLE_OWNER)

    def _clear_request_grant(self) -> None:
        self._request_scope = ""
        self._request_role = ""
        self._request_key_id = ""
        self._request_key_fingerprint = ""
        self._request_is_owner = False

    def _scope_for_key(self, candidate: Any) -> str | None:
        grant = self.server.match_access_key(candidate)
        return grant[0] if grant is not None else None

    def _key_matches(self, candidate: Any) -> bool:
        return self._scope_for_key(candidate) is not None

    def _is_full_scope(self) -> bool:
        return self._request_is_owner

    def _can_scope(self, scope: str) -> bool:
        return scope_allows(self._request_scope, scope)

    def _can_record(self, record: Any) -> bool:
        return self._can_scope(record_scope(record))

    def _require_full_scope(self) -> None:
        if self._is_full_scope():
            return
        raise AppError(
            "This access key is not allowed to use this resource.",
            code="access_denied",
            status=403,
        )

    def _scoped_api_allowed(self, method: str, path: str) -> bool:
        if method in ("GET", "HEAD"):
            if path == "/api/health":
                return True
            return any(pattern.fullmatch(path) for pattern in SCOPED_API_GET_PATTERNS)
        if self._request_role != ROLE_OPERATOR:
            return False
        if method == "POST":
            return any(pattern.fullmatch(path) for pattern in SCOPED_API_POST_PATTERNS)
        if method == "DELETE":
            return any(pattern.fullmatch(path) for pattern in SCOPED_API_DELETE_PATTERNS)
        return False

    def _stream_access_reason(self) -> str:
        """Return why an open stream must stop, or '' when its key is still valid."""
        if self._request_is_owner and self._request_key_fingerprint == self.server.primary_key_fingerprint:
            return ""
        self.server.refresh_access()
        grant = self.server.grant_for_fingerprint(self._request_key_fingerprint)
        if grant is None:
            return "key_revoked"
        scope, role, _key_id = grant
        if scope != self._request_scope or role != self._request_role:
            return "key_changed"
        return ""

    def _record_scoped_audit(self, action: str, result: str, status: int = 0) -> None:
        if self._request_role not in (ROLE_OPERATOR, ROLE_READ_ONLY):
            return
        try:
            self.app.audit_log.record(
                scope=self._request_scope,
                role=self._request_role,
                key_id=self._request_key_id,
                action=action,
                result=result,
                status=status,
            )
        except Exception:
            LOG.warning("MacRunner could not write the access audit log.")

    # ---- dispatch -------------------------------------------------------

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_HEAD(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def do_PUT(self) -> None:
        self._dispatch("PUT")

    def do_DELETE(self) -> None:
        self._dispatch("DELETE")

    def _require_allowed_host(self) -> None:
        raw_host = self.headers.get("Host") or ""
        if host_is_allowed(
            raw_host,
            int(self.server.server_address[1]),
            allow_remote=self.server.allow_remote,
            bind_host=self.server.bind_host,
        ):
            return
        LOG.warning("Blocked request with invalid Host header: %r", raw_host)
        raise AppError(
            "MacRunner refused a request with a host name that is not allowed.",
            code="host_not_allowed",
            status=403,
        )

    def _cookie_key(self) -> str | None:
        raw = "; ".join(self.headers.get_all("Cookie") or [])
        if not raw:
            return None
        try:
            jar = SimpleCookie()
            jar.load(raw)
        except CookieError:
            return None
        morsel = jar.get(ACCESS_COOKIE)
        return morsel.value if morsel is not None else None

    def _has_access_key(self) -> bool:
        return self._request_access_grant() is not None

    def _request_access_grant(self) -> tuple[str, str, str, str] | None:
        grant = self.server.match_access_key(self.headers.get(ACCESS_KEY_HEADER))
        if grant is not None:
            return grant
        return self.server.match_access_key(self._cookie_key())

    def _request_access_scope(self) -> str | None:
        grant = self._request_access_grant()
        return grant[0] if grant is not None else None

    def _require_access_key(self) -> None:
        self.server.refresh_access()
        grant = self._request_access_grant()
        if grant is not None:
            self._apply_request_grant(grant)
            return
        self._clear_request_grant()
        LOG.warning("Blocked request without a valid MacRunner access key.")
        raise AppError(
            "MacRunner needs its access key. Open the full link printed in the MacRunner console.",
            code="access_key_required",
            status=401,
        )

    def _send_access_cookie(self, key: str | None = None) -> None:
        value = self.server.access_key if key is None else key
        cookie = f"{ACCESS_COOKIE}={value}; HttpOnly; SameSite=Lax; Path=/"
        self._send_bytes(
            303,
            b"",
            "text/plain; charset=utf-8",
            cache="no-store",
            extra_headers={"Location": "/", "Set-Cookie": cookie},
        )

    def _bootstrap_access(self, path: str, query: dict[str, list[str]]) -> bool:
        if path not in ("/", "/index.html") or ACCESS_KEY_PARAM not in query:
            return False
        candidate = query[ACCESS_KEY_PARAM][0]
        self.server.refresh_access()
        grant = self.server.match_access_key(candidate)
        if grant is None:
            self._clear_request_grant()
            LOG.warning("Rejected a request with a wrong MacRunner access key.")
            raise AppError(
                "The MacRunner access key is not valid. Copy the full link from the MacRunner console.",
                code="access_key_invalid",
                status=403,
            )
        self._apply_request_grant(grant)
        self._send_access_cookie(candidate)
        return True

    def _require_same_origin(self) -> None:
        """Block cross-site browser requests to the local API and WebSocket.

        Non-browser clients (curl, tests, the CLI) send no Origin header and
        still work. Browsers always send Origin on POST/PUT/DELETE and on
        WebSocket upgrades, and send Sec-Fetch-Site on modern versions.
        """
        origin = (self.headers.get("Origin") or "").strip()
        fetch_site = (self.headers.get("Sec-Fetch-Site") or "").strip().lower()
        if fetch_site == "cross-site":
            raise AppError("MacRunner refused a request from another site.", code="cross_origin_blocked", status=403)
        if not origin:
            return
        parsed = urlsplit(origin)
        scheme = (parsed.scheme or "").lower()
        netloc = (parsed.netloc or "").lower()
        if scheme not in ("http", "https") or not netloc:
            raise AppError("MacRunner refused a request from another site.", code="cross_origin_blocked", status=403)
        hostname = (parsed.hostname or "").lower()
        try:
            port = parsed.port
        except ValueError:
            port = None
        if port is None:
            port = 443 if scheme == "https" else 80
        host_header = (self.headers.get("Host") or "").strip().lower()
        host_parts = _parse_host_header(host_header)
        if host_parts is not None and (hostname, port) == host_parts:
            return
        if hostname in ("127.0.0.1", "localhost", "::1") and port == int(self.server.server_address[1]):
            return
        LOG.warning("Blocked cross-origin request: origin=%r host=%r", origin, self.headers.get("Host"))
        raise AppError("MacRunner refused a request that came from another site.", code="cross_origin_blocked", status=403)

    def _dispatch(self, method: str) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)
        self._clear_request_grant()
        self._last_status = 0
        self._last_error_code = ""
        try:
            self._require_allowed_host()
            if method in ("GET", "HEAD") and self._bootstrap_access(path, query):
                return
            self._require_access_key()
            if method not in ("GET", "HEAD"):
                self._require_same_origin()
            if path.startswith("/api/"):
                if not self._is_full_scope() and not self._scoped_api_allowed(method, path):
                    raise AppError(
                        "This access key is not allowed to use this resource.",
                        code="access_denied",
                        status=403,
                    )
                self._handle_api(method, path, query)
            elif path == "/ws/vnc":
                if not self._is_full_scope():
                    raise AppError(
                        "This access key is not allowed to use this resource.",
                        code="access_denied",
                        status=403,
                    )
                if method != "GET":
                    raise AppError("WebSocket connections require GET.", code="method_not_allowed", status=405)
                self._handle_websocket()
            elif method in ("GET", "HEAD"):
                self._handle_static(path)
            else:
                raise AppError("Method not allowed.", code="method_not_allowed", status=405)
        except AppError as exc:
            if path in ("/api/jobs/stream", "/api/queue/stream"):
                kind = "queue" if path.startswith("/api/queue/") else "job"
                self.server.refuse_stream(str(exc.code or "refused"), kind)
            data = getattr(exc, "data", None)
            if isinstance(data, dict) and ("item" in data or "items" in data):
                config, secrets = self._redaction_material()
                data = redact_queue_json(data, config=config, extra_secrets=secrets)
            self._send_error_json(exc.status, exc.message, exc.code, exc.detail, data=data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            self.close_connection = True
        except Exception:
            LOG.error("Unhandled request error for %s %s\n%s", method, path, traceback.format_exc())
            try:
                self._send_error_json(500, "An unexpected error happened inside MacRunner. Check the MacRunner console for details.", code="internal_error")
            except OSError:
                pass
            self.close_connection = True
        finally:
            audit_path = path.startswith("/api/") or path == "/ws/vnc"
            if audit_path and self._request_role in (ROLE_OPERATOR, ROLE_READ_ONLY):
                if method not in ("GET", "HEAD") or self._last_status >= 400:
                    if self._last_status and self._last_status < 400 and not self._last_error_code:
                        result = "ok"
                    else:
                        result = self._last_error_code or f"http_{self._last_status or 500}"
                    self._record_scoped_audit(f"{method} {path}", result, self._last_status)

    # ---- API ------------------------------------------------------------

    def _handle_api(self, method: str, path: str, query: dict[str, list[str]]) -> None:
        app = self.app
        if path in ("/api/jobs/stream", "/api/queue/stream") and method not in ("GET", "HEAD"):
            raise AppError("Streams require GET.", code="method_not_allowed", status=405)
        if handle_clipboard_api(self, method, path, app):
            return
        if method == "GET":
            if path == "/api/health":
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "name": "MacRunner",
                        "version": __version__,
                        "scope": self._request_scope,
                        "role": self._request_role,
                        "read_only": self._request_role == ROLE_READ_ONLY,
                        "streams": self.server.stream_metrics(),
                    },
                )
                return
            if path == "/api/audit":
                try:
                    limit = int(query.get("limit", [str(DEFAULT_AUDIT_LIMIT)])[0])
                except (TypeError, ValueError):
                    limit = DEFAULT_AUDIT_LIMIT
                limit = max(1, min(limit, 1000))
                self._send_json(200, {"ok": True, "entries": app.audit_log.list(limit)})
                return
            if path == "/api/jobs/stream":
                self._handle_stream("job", query)
                return
            if path == "/api/queue/stream":
                self._handle_stream("queue", query)
                return
            if path == "/api/overview":
                refresh = query.get("refresh", ["0"])[0] in ("1", "true", "yes")
                self._send_json(200, app.overview(refresh=refresh))
                return
            if path == "/api/apps":
                self._send_json(200, {"apps": app.library.list_apps()})
                return
            match = re.fullmatch(r"/api/apps/([a-f0-9]{12})/icon", path)
            if match:
                icon = app.library.icon_path(match.group(1))
                if icon is None:
                    raise AppError("This app has no icon.", code="not_found", status=404)
                self._send_file(icon, cache="public, max-age=300")
                return
            if path == "/api/settings":
                self._send_json(200, app.settings_payload())
                return
            if path == "/api/doctor":
                refresh = query.get("refresh", ["0"])[0] in ("1", "true", "yes")
                self._send_json(200, app.runtime.doctor(refresh=refresh))
                return
            if path == "/api/runtime/status":
                refresh = query.get("refresh", ["0"])[0] in ("1", "true", "yes")
                self._send_json(200, {"runtime": app.runtime.status(refresh=refresh)})
                return
            if path == "/api/runtime/qemu/logs":
                try:
                    lines = int(query.get("lines", ["80"])[0])
                except ValueError:
                    lines = 80
                config, secrets = self._redaction_material()
                self._send_json(
                    200,
                    {
                        "logs": redact_job_text(
                            app.qemu.logs(lines), config=config, extra_secrets=secrets
                        )
                    },
                )
                return
            if path == "/api/runtime/qemu/command":
                self._send_json(200, {"command": app.qemu.command_preview()})
                return
            if path == "/api/runtime/vm/setup":
                config, secrets = self._redaction_material()
                self._send_json(
                    200,
                    redact_setup_state(
                        app.vm_setup_payload(full=True), config=config, secrets=secrets
                    ),
                )
                return
            if path == "/api/runtime/vm/backups":
                self._send_json(200, {"ok": True, **app.backups_payload()})
                return
            if path == "/api/runtime/vm/disk":
                self._send_json(200, {"ok": True, "disk": app.disk.info()})
                return
            if path == "/api/runtime/storage":
                self._send_json(200, app.storage_payload())
                return
            if path == "/api/install/logs":
                try:
                    limit = int(query.get("limit", ["20"])[0])
                except ValueError:
                    limit = 20
                config, secrets = self._redaction_material()
                want = max(1, limit)
                logs = []
                for item in app.install_logs.list_logs(10**6):
                    if not self._can_record(item):
                        continue
                    item["export_url"] = f"/api/install/logs/{item['id']}/export"
                    logs.append(redact_log_meta(item, config=config, extra_secrets=secrets))
                    if len(logs) >= want:
                        break
                self._send_json(200, {"ok": True, "logs": logs})
                return
            match = re.fullmatch(r"/api/install/logs/([a-f0-9]{16})/export", path)
            if match:
                self._handle_install_log_export(match.group(1))
                return
            match = re.fullmatch(r"/api/install/logs/([a-f0-9]{16})", path)
            if match:
                item = app.install_logs.read(match.group(1))
                log_meta = item.get("log") if isinstance(item, dict) else None
                if item is None or not self._can_record(log_meta):
                    raise AppError("This install log was not found. It may have been removed.", code="install_log_not_found", status=404)
                config, secrets = self._redaction_material()
                safe_item = redact_install_log(item, config=config, extra_secrets=secrets)
                self._send_json(200, {"ok": True, **(safe_item if isinstance(safe_item, dict) else {})})
                return
            if path == "/api/install/jobs":
                active_only = (query.get("active") or [""])[0].lower() in ("1", "true", "yes")
                material = self._redaction_material()
                raw_jobs = [job for job in app.install_jobs.list(active_only=active_only) if self._can_record(job)]
                jobs = self._redact_jobs(raw_jobs, material)
                self._send_json(200, {"ok": True, "jobs": jobs})
                return
            match = re.fullmatch(r"/api/install/jobs/([a-f0-9]{16})", path)
            if match:
                job = app.install_jobs.status(match.group(1))
                if job is None or not self._can_record(job):
                    raise AppError("This install job was not found. It may have expired.", code="install_job_not_found", status=404)
                self._send_json(200, {"ok": True, "job": self._redact_job(job)})
                return
            if path == "/api/launch/jobs":
                active_only = (query.get("active") or [""])[0].lower() in ("1", "true", "yes")
                material = self._redaction_material()
                raw_jobs = [job for job in app.launch_jobs.list(active_only=active_only) if self._can_record(job)]
                jobs = self._redact_jobs(raw_jobs, material)
                self._send_json(200, {"ok": True, "jobs": jobs})
                return
            match = re.fullmatch(r"/api/launch/jobs/([a-f0-9]{16})", path)
            if match:
                job = app.launch_jobs.status(match.group(1))
                if job is None or not self._can_record(job):
                    raise AppError("This launch job was not found. It may have expired.", code="launch_job_not_found", status=404)
                self._send_json(200, {"ok": True, "job": self._redact_job(job)})
                return
            match = re.fullmatch(r"/api/install/upload/([a-f0-9]{24})", path)
            if match:
                relative = (query.get("path") or [None])[0]
                payload = app.uploads.status(match.group(1), relative)
                self._send_json(200, {"ok": True, **payload})
                return
            match = re.fullmatch(r"/api/transfer/download/([a-f0-9]{24})", path)
            if match:
                self._handle_download(match.group(1))
                return
            if path == "/api/transfer/mac-apps":
                self._send_json(200, app.transfers.list_mac_apps())
                return
            if path == "/api/runtime/ssh-key":
                self._send_json(200, {"ok": True, **app.ssh_key_payload()})
                return
            if path == "/api/runtime/preflight":
                all_apps_history, comparison = app.preflight.all_apps_snapshot()
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "result": app.preflight.last_result(),
                        "history": app.preflight.history(),
                        "all_apps_history": all_apps_history,
                        "comparison": comparison,
                        "apps": _preflight_app_options(app.library),
                    },
                )
                return
            if path == "/api/install/queue":
                self._send_queue_json(200, {"ok": True, **app.install_queue.snapshot()})
                return
            if path == "/api/support/bundle/preview":
                self._send_json(
                    200,
                    {"ok": True, **app.support_bundle_preview(extra_secrets=(self.server.access_key,))},
                )
                return
            if path == "/api/diagnostics":
                self._send_json(200, app.diagnostics(extra_secrets=(str(self.server.access_key),)))
                return
            if path == "/api/support/bundle":
                data, filename = app.support_bundle(extra_secrets=(self.server.access_key,))
                ascii_name = "".join(
                    ch if 32 <= ord(ch) < 127 and ch not in '"\\;' else "_" for ch in filename
                ).strip() or "macrunner-support.zip"
                self._send_bytes(
                    200,
                    data,
                    "application/zip",
                    extra_headers={"Content-Disposition": f'attachment; filename="{ascii_name}"'},
                )
                return
            if path == "/api/display":
                target, reason = app.runtime.display_target()
                self._send_json(200, {"ready": target is not None, "reason": reason, "ws_path": "/ws/vnc"})
                return
            raise AppError("API endpoint not found.", code="not_found", status=404)

        if method == "POST":
            if path == "/api/support/bundle/open-folder":
                folder, target = app.save_support_bundle(extra_secrets=(self.server.access_key,))
                open_folder_in_file_manager(folder)
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "opened": True,
                        "path": str(folder),
                        "bundle_path": str(target),
                        "filename": target.name,
                    },
                )
                return
            if path == "/api/install/begin":
                body = self._read_json()
                created = app.uploads.create(body.get("kind", ""), body.get("filename", ""))
                self._send_json(200, created)
                return
            match = re.fullmatch(r"/api/install/upload/([a-f0-9]{24})/lease", path)
            if match:
                body = self._read_optional_json()
                job_name = body.get("job_name", "")
                if not isinstance(job_name, str):
                    raise AppError("job_name must be text.", code="bad_request")
                result = app.uploads.acquire_lease(match.group(1), job_name)
                self._send_json(200, result)
                return
            match = re.fullmatch(r"/api/runtime/storage/uploads/([a-f0-9]{24})/cancel", path)
            if match:
                session_id = match.group(1)
                canceled = app.transfers.cancel_send(session_id)
                if not canceled:
                    canceled = app.install_jobs.cancel_session(session_id)
                if not canceled:
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "canceled": False,
                            "message": "MacRunner has no running job to cancel for this upload session.",
                            "snapshot": app.storage_payload(),
                        },
                    )
                    return
                self._send_json(200, {"ok": True, "canceled": True, "snapshot": app.storage_payload()})
                return
            if path == "/api/install/jobs/cancel-all":
                result = app.install_jobs.cancel_all()
                payload: dict[str, Any] = {"ok": True, **result, "snapshot": app.storage_payload()}
                if not result.get("canceled"):
                    payload["message"] = "MacRunner has no running install jobs to cancel."
                self._send_json(200, payload)
                return
            if path == "/api/install/jobs/clear":
                result = app.install_jobs.clear_history()
                payload = self._redact_payload_jobs({"ok": True, **result, "jobs": app.install_jobs.list()})
                if not result.get("cleared"):
                    payload["message"] = "MacRunner has no finished install jobs to clear."
                self._send_json(200, payload)
                return
            if path == "/api/launch/jobs/clear":
                result = app.launch_jobs.clear_history()
                payload = self._redact_payload_jobs({"ok": True, **result, "jobs": app.launch_jobs.list()})
                if not result.get("cleared"):
                    payload["message"] = "MacRunner has no finished launch jobs to clear."
                self._send_json(200, payload)
                return
            match = re.fullmatch(r"/api/install/jobs/([a-f0-9]{16})/cancel", path)
            if match:
                job_id = match.group(1)
                found = app.install_jobs.status(job_id)
                if found is None or not self._can_record(found):
                    raise AppError("This install job was not found. It may have expired.", code="install_job_not_found", status=404)
                canceled = app.install_jobs.cancel(job_id)
                payload = self._redact_payload_jobs(
                    {
                        "ok": True,
                        "canceled": canceled,
                        "job": app.install_jobs.status(job_id),
                        "snapshot": app.storage_payload(),
                    }
                )
                if not canceled:
                    payload["message"] = "This install job is not running."
                self._send_json(200, payload)
                return
            match = re.fullmatch(r"/api/install/jobs/([a-f0-9]{16})/retry", path)
            if match:
                found = app.install_jobs.status(match.group(1))
                if found is None or not self._can_record(found):
                    raise AppError("This install job was not found. It may have expired.", code="install_job_not_found", status=404)
                job = app.install_jobs.retry(match.group(1))
                self._send_json(
                    202,
                    self._redact_payload_jobs(
                        {"ok": True, "job": job, "snapshot": app.storage_payload()}
                    ),
                )
                return
            match = re.fullmatch(r"/api/launch/jobs/([a-f0-9]{16})/cancel", path)
            if match:
                job_id = match.group(1)
                found = app.launch_jobs.status(job_id)
                if found is None or not self._can_record(found):
                    raise AppError("This launch job was not found. It may have expired.", code="launch_job_not_found", status=404)
                canceled = app.launch_jobs.cancel(job_id)
                payload = self._redact_payload_jobs(
                    {
                        "ok": True,
                        "canceled": canceled,
                        "job": app.launch_jobs.status(job_id),
                    }
                )
                if not canceled:
                    payload["message"] = "This launch job is not running."
                self._send_json(200, payload)
                return
            match = re.fullmatch(r"/api/launch/jobs/([a-f0-9]{16})/retry", path)
            if match:
                found = app.launch_jobs.status(match.group(1))
                if found is None or not self._can_record(found):
                    raise AppError("This launch job was not found. It may have expired.", code="launch_job_not_found", status=404)
                job = app.launch_jobs.retry(match.group(1))
                self._send_json(202, self._redact_payload_jobs({"ok": True, "job": job}))
                return
            if path == "/api/install/queue/prune":
                body = self._read_optional_json()
                if not isinstance(body, dict):
                    raise AppError("Use a JSON object for the prune request.", code="bad_request")
                finished = body.get("finished", True)
                if finished is not True:
                    raise AppError("finished must be true.", code="bad_request")
                payload = app.install_queue.prune_finished()
                self._send_queue_json(200, {"ok": True, **payload})
                return
            match = re.fullmatch(r"/api/install/queue/([a-f0-9]{16})/cancel", path)
            if match:
                self._require_queue_item(match.group(1))
                canceled = app.install_queue.cancel(match.group(1))
                payload = {"ok": True, "canceled": canceled, **app.install_queue.snapshot()}
                if not canceled:
                    payload["message"] = "This Mac install queue item is not running."
                self._send_queue_json(200, payload)
                return
            match = re.fullmatch(r"/api/install/queue/([a-f0-9]{16})/retry", path)
            if match:
                self._require_queue_item(match.group(1))
                item = app.install_queue.retry(match.group(1))
                self._send_queue_json(202, {"ok": True, "item": item, **app.install_queue.snapshot()})
                return
            match = re.fullmatch(r"/api/install/queue/([a-f0-9]{16})/move", path)
            if match:
                self._require_queue_item(match.group(1))
                body = self._read_json()
                payload = app.install_queue.move(match.group(1), body.get("direction"))
                self._send_queue_json(200, {"ok": True, **payload})
                return
            if path == "/api/install/commit":
                self._handle_install_commit()
                return
            if path == "/api/runtime/preflight":
                body = self._read_optional_json()
                app_id = body.get("app_id")
                if app_id is not None and not isinstance(app_id, str):
                    raise AppError("app_id must be text.", code="bad_request")
                all_apps = body.get("all_apps", False)
                if not isinstance(all_apps, bool):
                    raise AppError("all_apps must be true or false.", code="bad_request")
                recheck_failed = body.get("recheck_failed", False)
                if not isinstance(recheck_failed, bool):
                    raise AppError("recheck_failed must be true or false.", code="bad_request")
                app_ids = body.get("app_ids") if "app_ids" in body else None
                if app_ids is not None:
                    if not isinstance(app_ids, list) or any(not isinstance(item, str) for item in app_ids):
                        raise AppError("app_ids must be a list of app id text.", code="bad_request")
                    if "all_apps" in body and not all_apps:
                        raise AppError("all_apps must be true with app_ids.", code="bad_request")
                if recheck_failed and app_ids is not None:
                    raise AppError("Choose recheck_failed or app_ids, not both.", code="bad_request")
                if recheck_failed and "all_apps" in body and not all_apps:
                    raise AppError("all_apps must be true with recheck_failed.", code="bad_request")
                if app_id and (all_apps or app_ids is not None or recheck_failed):
                    raise AppError("Choose one app or all apps, not both.", code="bad_request")
                result = app.preflight.run(
                    app_id if app_id else None,
                    all_apps=all_apps,
                    app_ids=app_ids,
                    recheck_failed=recheck_failed,
                )
                app.refresh_tray()
                all_apps_history, comparison = app.preflight.all_apps_snapshot()
                self._send_json(
                    200,
                    {
                        "ok": True,
                        "result": result,
                        "history": app.preflight.history(),
                        "all_apps_history": all_apps_history,
                        "comparison": comparison,
                        "apps": _preflight_app_options(app.library),
                    },
                )
                return
            if path == "/api/install/queue/pause":
                body = self._read_json()
                paused = body.get("paused")
                if not isinstance(paused, bool):
                    raise AppError("paused must be true or false.", code="bad_request")
                app.install_queue.set_paused(paused)
                self._send_queue_json(200, {"ok": True, **app.install_queue.snapshot()})
                return
            if path == "/api/install/queue":
                body = self._read_json()
                app_id = body.get("app_id")
                if not isinstance(app_id, str) or not app_id.strip():
                    raise AppError("app_id is required.", code="bad_request")
                item = app.install_queue.add(app_id, scope=self._request_scope)
                self._send_queue_json(202, {"ok": True, "item": item, **app.install_queue.snapshot()})
                return
            if path == "/api/install/pkg-guide":
                body = self._read_json()
                session_id = body.get("session_id")
                if not isinstance(session_id, str):
                    raise AppError("session_id is required.", code="bad_request")
                try:
                    result = app.transfers.send_uploaded(session_id, folder="MacRunner", open_after=True)
                except TransferError as exc:
                    if exc.code == "transfer_canceled":
                        self._send_json(200, {"ok": True, "canceled": True})
                        return
                    raise
                self._send_json(200, {"ok": True, **result})
                return
            match = re.fullmatch(r"/api/apps/([a-f0-9]{12})/launch", path)
            if match:
                self._require_app(match.group(1))
                body = self._read_optional_json()
                background = body.get("background", False)
                if not isinstance(background, bool):
                    raise AppError("background must be true or false.", code="bad_request")
                if background:
                    job = app.launch_jobs.start(match.group(1), scope=self._request_scope)
                    self._send_json(202, {"ok": True, "job": self._redact_job(job)})
                    return
                result = app.runtime.launch(match.group(1))
                self._send_json(200, {"ok": True, **result})
                return
            match = re.fullmatch(r"/api/apps/([a-f0-9]{12})/quit", path)
            if match:
                self._require_app(match.group(1))
                result = app.runtime.quit(match.group(1))
                self._send_json(200, {"ok": True, **result})
                return
            if path == "/api/runtime/test":
                status = app.runtime.test_connection()
                self._send_json(200, {"ok": bool(status["online"]), "runtime": status})
                return
            if path == "/api/runtime/qemu/start":
                result = app.runtime.start_vm()
                self._send_json(200, {"ok": True, **result, "runtime": app.runtime.status(cfg=app.config_store.load())})
                return
            if path == "/api/runtime/qemu/stop":
                body = self._read_optional_json()
                try:
                    timeout = normalize_shutdown_timeout(body.get("timeout_seconds"))
                except ValueError as exc:
                    raise AppError(str(exc), code="bad_request") from None
                result = app.runtime.stop_vm(timeout=timeout)
                self._send_json(200, {"ok": True, **result, "runtime": app.runtime.status(cfg=app.config_store.load())})
                return
            if path == "/api/runtime/vm/setup":
                body = self._read_optional_json()
                cfg = app.config_store.load()
                macos_version = body.get("macos_version")
                if macos_version is None or macos_version == "":
                    stored = cfg["runtime"]["qemu"].get("vm_macos_version") or ""
                    macos_version = stored if stored in MACOS_VERSIONS else DEFAULT_MACOS_VERSION
                if not isinstance(macos_version, str):
                    raise AppError("Choose macOS Sonoma, Sequoia, or Tahoe.", code="invalid_macos_version")
                disk_gb = body.get("disk_gb", DEFAULT_DISK_GB)
                force = body.get("force", False)
                if not isinstance(force, bool):
                    raise AppError("force must be true or false.", code="bad_request")
                state = app.provisioner.start(macos_version, disk_gb, force)
                app.runtime.invalidate()
                self._send_json(202, {"ok": True, "setup": state})
                return
            if path == "/api/runtime/vm/import":
                body = self._read_optional_json()
                folder = body.get("path", body.get("folder"))
                if not isinstance(folder, str):
                    raise AppError("path is required.", code="bad_request")
                macos_version = body.get("macos_version")
                if macos_version is not None and not isinstance(macos_version, str):
                    raise AppError("Choose macOS Sonoma, Sequoia, or Tahoe.", code="invalid_macos_version")
                state = app.provisioner.import_existing(folder, macos_version=macos_version or None)
                app.runtime.invalidate()
                self._send_json(200, {"ok": True, "setup": state})
                return
            if path == "/api/runtime/vm/setup/cancel":
                state = app.provisioner.cancel()
                app.runtime.invalidate()
                self._send_json(200, {"ok": True, "setup": state})
                return
            if path == "/api/runtime/ssh-key":
                result = ensure_ssh_key(app.data_dir)
                app.config_store.update({"runtime": {"ssh": {"key_path": result["key_path"]}}})
                app.runtime.config_changed()
                self._send_json(200, {"ok": True, **result, "saved": True})
                return
            if path == "/api/runtime/vm/backups":
                body = self._read_optional_json()
                background = body.get("background", False)
                if not isinstance(background, bool):
                    raise AppError("background must be true or false.", code="bad_request")
                if background:
                    app.backups.start_create(body.get("label"))
                    self._send_json(202, {"ok": True, **app.backups_payload()})
                    return
                backup = app.backups.create(body.get("label"))
                self._send_json(200, {"ok": True, "backup": backup, **app.backups_payload()})
                return
            if path == "/api/runtime/vm/backups/cancel":
                before_active = app.backups.operation_active()
                app.backups.cancel()
                payload = app.backups_payload()
                operation = payload.get("operation")
                canceled = bool(before_active and operation and operation.get("status") in ("canceling", "canceled"))
                self._send_json(200, {"ok": True, "canceled": canceled, **payload})
                return
            match = re.fullmatch(rf"/api/runtime/vm/backups/({BACKUP_ID_RE.pattern})/restore", path)
            if match:
                body = self._read_optional_json()
                background = body.get("background", False)
                if not isinstance(background, bool):
                    raise AppError("background must be true or false.", code="bad_request")
                if background:
                    app.backups.start_restore(match.group(1))
                    app.runtime.invalidate()
                    self._send_json(202, {"ok": True, **app.backups_payload()})
                    return
                result = app.backups.restore(match.group(1))
                app.runtime.invalidate()
                self._send_json(200, {"ok": True, **result, **app.backups_payload()})
                return
            if path == "/api/runtime/vm/disk/check":
                self._read_optional_json()
                result = app.disk.check()
                self._send_json(200, {"ok": True, "check": result, "disk": app.disk.info()})
                return
            if path == "/api/runtime/vm/disk/compact":
                self._read_optional_json()
                result = app.disk.compact()
                app.runtime.invalidate()
                self._send_json(200, {"ok": True, "compact": result, "disk": app.disk.info()})
                return
            if path == "/api/runtime/vm/disk/resize":
                body = self._read_json()
                result = app.disk.resize(body.get("size_gb"))
                app.runtime.invalidate()
                self._send_json(200, {"ok": True, "resize": result, "disk": app.disk.info()})
                return
            if path == "/api/runtime/storage/clean":
                body = self._read_optional_json()
                ids = body.get("ids")
                if ids is not None and (not isinstance(ids, list) or any(not isinstance(item, str) for item in ids)):
                    raise AppError("ids must be a list of cleanup item names.", code="bad_request")
                result = app.clean_storage(ids)
                self._send_json(200, result)
                return
            if path == "/api/transfer/send":
                body = self._read_json()
                session_id = body.get("session_id")
                if not isinstance(session_id, str):
                    raise AppError("session_id is required.", code="bad_request")
                folder = body.get("folder", "MacRunner")
                if not isinstance(folder, str):
                    raise AppError("folder must be text.", code="bad_request")
                try:
                    result = app.transfers.send_uploaded(session_id, folder)
                except TransferError as exc:
                    if exc.code == "transfer_canceled":
                        self._send_json(200, {"ok": True, "canceled": True, "snapshot": app.storage_payload()})
                        return
                    raise
                self._send_json(200, result)
                return
            if path == "/api/transfer/prepare-download":
                body = self._read_json()
                remote_path = body.get("path")
                if not isinstance(remote_path, str):
                    raise AppError("Enter a file path on the Mac.", code="bad_request")
                result = app.transfers.prepare_download(remote_path)
                self._send_json(200, result)
                return
            if path == "/api/transfer/mac-app":
                body = self._read_json()
                remote_path = body.get("path")
                if not isinstance(remote_path, str) or not remote_path.strip():
                    raise AppError("Choose an app from the Mac.", code="bad_request")
                try:
                    result = app.transfers.import_mac_app(remote_path)
                except AppError as exc:
                    log_id = str(getattr(exc, "log_id", "") or "")
                    if log_id:
                        data = dict(getattr(exc, "data", None) or {})
                        data["log_id"] = log_id
                        raise AppError(
                            exc.message, code=exc.code, status=exc.status, detail=exc.detail, data=data
                        ) from None
                    raise
                self._send_json(200, result)
                return
            raise AppError("API endpoint not found.", code="not_found", status=404)

        if method == "PUT":
            match = re.fullmatch(r"/api/install/upload/([a-f0-9]{24})", path)
            if match:
                self._handle_upload(match.group(1), query)
                return
            if path == "/api/settings":
                self._send_json(200, app.update_settings(self._read_json()))
                return
            raise AppError("API endpoint not found.", code="not_found", status=404)

        if method == "DELETE":
            match = re.fullmatch(r"/api/install/upload/([a-f0-9]{24})/lease", path)
            if match:
                released = app.uploads.release_lease(match.group(1))
                self._send_json(200, {"ok": True, "released": released})
                return
            match = re.fullmatch(r"/api/runtime/storage/uploads/([a-f0-9]{24})", path)
            if match:
                removed = app.uploads.remove_session(match.group(1))
                self._send_json(200, {"ok": True, **removed, "snapshot": app.storage_payload()})
                return
            match = re.fullmatch(r"/api/install/upload/([a-f0-9]{24})", path)
            if match:
                try:
                    app.uploads.remove_session(match.group(1))
                except AppError as exc:
                    if exc.code != "upload_not_found":
                        raise
                self._send_json(200, {"ok": True, "canceled": True})
                return
            match = re.fullmatch(r"/api/install/queue/([a-f0-9]{16})", path)
            if match:
                self._require_queue_item(match.group(1))
                removed = app.install_queue.remove(match.group(1))
                self._send_queue_json(200, {"ok": True, "removed": removed["id"], **app.install_queue.snapshot()})
                return
            match = re.fullmatch(r"/api/apps/([a-f0-9]{12})", path)
            if match:
                app_id = match.group(1)
                self._require_app(app_id)
                app.library.remove_app(app_id)
                remote = app.runtime.remove_remote(app_id)
                self._send_json(200, {"ok": True, "removed": True, **remote})
                return
            match = re.fullmatch(rf"/api/runtime/vm/backups/({BACKUP_ID_RE.pattern})", path)
            if match:
                removed = app.backups.remove(match.group(1))
                self._send_json(200, {"ok": True, "removed_backup": removed, **app.backups_payload()})
                return
            raise AppError("API endpoint not found.", code="not_found", status=404)

        raise AppError("Method not allowed.", code="method_not_allowed", status=405)

    @staticmethod
    def _upload_int(value: Any, label: str) -> int:
        if not isinstance(value, str) or not re.fullmatch(r"\d+", value.strip()):
            raise AppError(f"The upload {label} is not a valid whole number.", code="invalid_offset", status=400)
        return int(value.strip())

    def _handle_upload(self, session_id: str, query: dict[str, list[str]]) -> None:
        app = self.app
        # Look up the session first so we can give useful errors before reading the body.
        _dir, meta = app.uploads._meta(session_id)
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            raise AppError("A Content-Length header is required for uploads.", code="length_required", status=411)
        try:
            length = int(raw_length)
        except ValueError:
            raise AppError("Content-Length is not valid.", code="bad_request") from None
        if length < 0:
            raise AppError("Content-Length is not valid.", code="bad_request")
        relative = None
        if meta["kind"] == "folder":
            values = query.get("path", [])
            if not values or not values[0]:
                raise AppError("A relative file path is required for folder uploads.", code="invalid_path")
            relative = values[0]

        content_range = (self.headers.get("Content-Range") or "").strip()
        offset_raw = (query.get("offset") or [None])[0]
        total_raw = (query.get("total") or [None])[0]

        # Older clients send the whole file in one PUT without offset or total.
        if not content_range and offset_raw is None and total_raw is None:
            written = app.uploads.write_file(session_id, relative, self.rfile, length)
            self._send_json(200, {"ok": True, "received": written})
            return

        if content_range:
            match = re.fullmatch(r"bytes\s+(\d+)-(\d+)/(\d+|\*)", content_range)
            if match is None:
                raise AppError("The Content-Range header is not valid.", code="invalid_offset", status=400)
            start = int(match.group(1))
            end = int(match.group(2))
            if end < start or end - start + 1 != length:
                raise AppError("The Content-Range header does not match the chunk size.", code="invalid_offset", status=400)
            offset = start
            total = None if match.group(3) == "*" else int(match.group(3))
            if total is not None and end + 1 > total:
                raise AppError("The upload chunk goes past the declared file size.", code="upload_size_mismatch", status=400)
        else:
            offset = self._upload_int(offset_raw, "offset") if offset_raw is not None else 0
            total = self._upload_int(total_raw, "size") if total_raw is not None else None
            if total is not None and offset + length > total:
                raise AppError("The upload chunk goes past the declared file size.", code="upload_size_mismatch", status=400)

        try:
            payload = app.uploads.write_chunk(session_id, relative, offset, self.rfile, length, total=total)
        except AppError as exc:
            uploaded = getattr(exc, "uploaded", None)
            if uploaded is not None:
                self._send_json(
                    exc.status,
                    {
                        "error": {"code": exc.code, "message": exc.message, "uploaded": uploaded},
                        "uploaded": uploaded,
                    },
                )
                return
            raise
        self._send_json(200, payload)

    def _handle_install_commit(self) -> None:
        app = self.app
        body = self._read_json()
        session_id = body.get("session_id")
        if not isinstance(session_id, str):
            raise AppError("session_id is required.", code="bad_request")
        background = body.get("background", False)
        if not isinstance(background, bool):
            raise AppError("background must be true or false.", code="bad_request")
        if background:
            job = app.install_jobs.start(session_id, scope=self._request_scope)
            self._send_json(202, {"ok": True, "job": self._redact_job(job)})
            return
        meta, source, _directory = app.uploads.prepare_commit(session_id)
        claim = getattr(app.uploads, "claim_owner", None)
        release = getattr(app.uploads, "release_owner", None)
        if callable(claim):
            claim(session_id, str(meta.get("filename") or "Install job"), kind="install")
        keep_upload = False
        try:
            if meta["kind"] == "file":
                result = app.installer.install_path(
                    source, move_source=True, scope=self._request_scope
                )
            else:
                candidate = source / meta["filename"]
                if meta["filename"].lower().endswith(".app") and candidate.is_dir():
                    target = candidate
                elif candidate.is_dir() and (candidate / "Contents" / "Info.plist").is_file():
                    target = candidate
                else:
                    target = source
                result = app.installer.install_path(
                    target, move_source=False, scope=self._request_scope
                )
            self._send_json(200, {"ok": True, **result})
        except AppError as exc:
            if exc.code == "pkg_only_dmg":
                keep_upload = True
                data = dict(getattr(exc, "data", None) or {})
                data["session_id"] = session_id
                log_id = str(getattr(exc, "log_id", "") or "")
                if log_id:
                    data["log_id"] = log_id
                raise AppError(exc.message, code=exc.code, status=exc.status, detail=exc.detail, data=data) from None
            raise
        finally:
            if not keep_upload:
                app.uploads.discard(session_id)
            if callable(release):
                release(session_id)

    def _handle_stream(self, kind: str, query: dict[str, list[str]]) -> None:
        stream_kind = "queue" if kind == "queue" else "job"
        noun = "Queue item" if stream_kind == "queue" else "Job"
        plural_noun = "queue item" if stream_kind == "queue" else "job"
        endpoint = "/api/queue/stream" if stream_kind == "queue" else "/api/jobs/stream"
        if self.command != "GET":
            raise AppError(f"{noun} streams require GET.", code="method_not_allowed", status=405)
        self._require_same_origin()
        app = self.app
        config, secrets = self._redaction_material()
        raw_all = (query.get("all") or [""])[0].strip().lower()
        all_selected = raw_all in ("1", "true", "yes")
        requested: list[str] = []
        for chunk in query.get("ids") or []:
            for part in str(chunk).split(","):
                text = part.strip()
                if text:
                    requested.append(text)
        if all_selected and requested:
            raise AppError(f"Choose {plural_noun} ids or all, not both.", code="bad_request", status=400)
        if not all_selected and not requested:
            raise AppError(f"Choose one or more {plural_noun} ids, or all.", code="bad_request", status=400)
        if len(requested) > JOB_STREAM_MAX_IDS:
            raise AppError(f"Too many {plural_noun} ids for one stream.", code="bad_request", status=400)
        ids: list[str] = []
        for value in requested:
            if not JOB_ID_RE.fullmatch(value):
                raise AppError(f"{noun} ids must be 16 lowercase hex characters.", code="bad_request", status=400)
            if value not in ids:
                ids.append(value)

        if stream_kind == "job":
            def fetch_all() -> list[tuple[str, dict[str, Any]]]:
                entries: list[tuple[str, dict[str, Any]]] = []
                for job in app.install_jobs.list():
                    if isinstance(job, dict) and job.get("id") and self._can_record(job):
                        entries.append((str(job["id"]), job))
                for job in app.launch_jobs.list():
                    if isinstance(job, dict) and job.get("id") and self._can_record(job):
                        entries.append((str(job["id"]), job))
                return entries

            def fetch_one(identifier: str) -> dict[str, Any] | None:
                job = app.install_jobs.status(identifier)
                if job is None:
                    job = app.launch_jobs.status(identifier)
                if job is not None and not self._can_record(job):
                    return None
                return job

            def clean_record(raw: Any) -> dict[str, Any] | None:
                clean = redact_job_json(raw, config=config, extra_secrets=secrets)
                return clean if isinstance(clean, dict) else None

            def is_active(current: list[tuple[str, dict[str, Any]]]) -> bool:
                return any(str(record.get("status") or "") == "running" for _id, record in current)

            missing_code = "job_not_found"
            missing_message = "This job was not found. It may have expired."
            too_many_message = "Too many job streams are open. Close a stream and try again."
        else:
            def snapshot_items() -> list[tuple[str, dict[str, Any]]]:
                items = app.install_queue.snapshot().get("items") or []
                return [
                    (str(item["id"]), item)
                    for item in items
                    if isinstance(item, dict) and item.get("id") and self._can_record(item)
                ]

            fetch_all = snapshot_items

            def fetch_one(identifier: str) -> dict[str, Any] | None:
                for item_id, item in snapshot_items():
                    if item_id == identifier:
                        return item
                return None

            def clean_record(raw: Any) -> dict[str, Any] | None:
                clean = redact_queue_json({"item": raw}, config=config, extra_secrets=secrets)
                item = clean.get("item") if isinstance(clean, dict) else None
                return item if isinstance(item, dict) else None

            def is_active(current: list[tuple[str, dict[str, Any]]]) -> bool:
                return any(str(record.get("status") or "") in ("waiting", "running") for _id, record in current)

            missing_code = "queue_item_not_found"
            missing_message = "This queue item was not found. It may have been removed."
            too_many_message = "Too many streams are open. Close a stream and try again."

        if not all_selected:
            for identifier in ids:
                if fetch_one(identifier) is None:
                    raise AppError(missing_message, code=missing_code, status=404)

        last_event_id = (self.headers.get("Last-Event-ID") or "").strip()
        replay: list[dict[str, Any]] = []
        anchor: dict[str, Any] | None = None
        if last_event_id:
            replay, anchor = self.server.replay_stream_events(
                last_event_id,
                ids=ids,
                all_jobs=all_selected,
                kind=stream_kind,
                grant_scope=self._request_scope,
            )
        stream_id = self.server.begin_stream(stream_kind)
        if stream_id is None:
            raise AppError(too_many_message, code="too_many_streams", status=429)
        reason = "closed"
        try:
            try:
                self.connection.settimeout(JOB_STREAM_WRITE_TIMEOUT_SECONDS)
                self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, JOB_STREAM_SEND_BUFFER_BYTES)
            except OSError:
                pass
            try:
                self._last_status = 200
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Referrer-Policy", "no-referrer")
                self.send_header("X-Accel-Buffering", "no")
                self.send_header("Connection", "close")
                self.end_headers()
                self.close_connection = True
                self.wfile.flush()
            except OSError:
                reason = "client_closed"
                return
            try:
                reason = self._stream_events(
                    stream_id,
                    stream_kind,
                    ids,
                    all_selected,
                    fetch_all,
                    fetch_one,
                    clean_record,
                    is_active,
                    replay=replay,
                    anchor=anchor,
                )
            except (TimeoutError, socket.timeout):
                reason = "slow_reader"
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                reason = "client_closed"
            except OSError:
                reason = "client_closed"
        finally:
            self.server.end_stream(stream_id, reason)
            self.close_connection = True
            self._record_scoped_audit(f"GET {endpoint}", reason, 200)

    def _stream_client_gone(self) -> bool:
        try:
            readable, _writable, _errors = select.select([self.connection], [], [], 0)
            if not readable:
                return False
            return not self.connection.recv(1, socket.MSG_PEEK)
        except (OSError, ValueError):
            return True

    def _stream_events(
        self,
        stream_id: str,
        kind: str,
        ids: list[str],
        all_selected: bool,
        fetch_all: Callable[[], list[tuple[str, dict[str, Any]]]],
        fetch_one: Callable[[str], dict[str, Any] | None],
        clean_record: Callable[[Any], dict[str, Any] | None],
        is_active: Callable[[list[tuple[str, dict[str, Any]]]], bool],
        *,
        replay: list[dict[str, Any]] | None = None,
        anchor: dict[str, Any] | None = None,
    ) -> str:
        event_name = "queue" if kind == "queue" else "job"

        def emit(event: str, data: Any) -> None:
            text = (
                f"event: {event}\n"
                f"data: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"
            )
            self.wfile.write(text.encode("utf-8"))
            self.wfile.flush()

        def emit_record(event_id: str, encoded: str) -> None:
            text = f"id: {event_id}\nevent: {event_name}\ndata: {encoded}\n\n"
            self.wfile.write(text.encode("utf-8"))
            self.wfile.flush()

        def clean_replay_data(raw_text: str) -> str:
            try:
                parsed = json.loads(raw_text)
            except (TypeError, ValueError):
                return ""
            safe = clean_record(parsed)
            if not isinstance(safe, dict):
                return ""
            return json.dumps(safe, sort_keys=True, ensure_ascii=False, separators=(",", ":"))

        sent: dict[str, str] = {}
        started = time.monotonic()
        last_write = started
        if self._stream_client_gone():
            return "client_closed"
        access_reason = self._stream_access_reason()
        if access_reason:
            emit("closed", {"ok": True, "reason": access_reason})
            return access_reason
        if isinstance(anchor, dict):
            anchor_id = str(anchor.get("job_id") or "")
            anchor_data = clean_replay_data(str(anchor.get("data") or ""))
            if anchor_id and anchor_data:
                sent[anchor_id] = anchor_data
        for entry in replay or []:
            replay_id = str(entry.get("job_id") or "")
            replay_data = clean_replay_data(str(entry.get("data") or ""))
            replay_event_id = str(entry.get("id") or "")
            if not replay_id or not replay_data or not replay_event_id:
                continue
            emit_record(replay_event_id, replay_data)
            sent[replay_id] = replay_data
            last_write = time.monotonic()
        while True:
            if self._stream_client_gone():
                return "client_closed"
            access_reason = self._stream_access_reason()
            if access_reason:
                emit("closed", {"ok": True, "reason": access_reason})
                return access_reason
            if self.server.stopping.is_set():
                return "server_stopping"
            if all_selected:
                current = fetch_all()
            else:
                current = []
                for identifier in ids:
                    record = fetch_one(identifier)
                    if record is None:
                        emit("missing", {"id": identifier})
                        return "missing"
                    current.append((identifier, record))
            if kind == "queue":
                self.server.update_stream_counts(stream_id, job_count=0, item_count=len(current))
            else:
                self.server.update_stream_counts(stream_id, job_count=len(current), item_count=0)
            for identifier, record in current:
                safe = clean_record(record)
                if not isinstance(safe, dict):
                    continue
                encoded = json.dumps(
                    safe, sort_keys=True, ensure_ascii=False, separators=(",", ":")
                )
                if sent.get(identifier) == encoded:
                    continue
                event_id = self.server.record_stream_event(
                    identifier, encoded, kind=kind, scope=record_scope(record)
                )
                emit_record(event_id, encoded)
                sent[identifier] = encoded
                last_write = time.monotonic()
            if not is_active(current):
                emit("end", {"ok": True})
                return "done"
            now = time.monotonic()
            if now - started >= JOB_STREAM_MAX_SECONDS:
                emit("closed", {"ok": True, "reason": "stream_limit"})
                return "stream_limit"
            if self.server.stopping.is_set():
                return "server_stopping"
            if now - last_write >= JOB_STREAM_HEARTBEAT_SECONDS:
                self.wfile.write(b": keepalive\n\n")
                self.wfile.flush()
                last_write = time.monotonic()
            time.sleep(JOB_STREAM_POLL_SECONDS)
            if self.server.stopping.is_set():
                return "server_stopping"
            if self._stream_client_gone():
                return "client_closed"

    def _handle_install_log_export(self, log_id: str) -> None:
        info = self.app.install_logs.get(log_id)
        if info is None or not self._can_record(info):
            raise AppError("This install log was not found. It may have been removed.", code="install_log_not_found", status=404)
        item = self.app.install_logs.export_path(log_id)
        if item is None:
            raise AppError("This install log was not found. It may have been removed.", code="install_log_not_found", status=404)
        path, filename = item
        try:
            raw = path.read_bytes()
        except OSError:
            raise AppError("This install log could not be read.", code="install_log_not_found", status=404) from None
        config, secrets = self._redaction_material()
        text = redact_job_text(raw.decode("utf-8", errors="replace"), config=config, extra_secrets=secrets)
        data = text.encode("utf-8")
        ascii_name = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\;' else "_" for ch in filename).strip() or "macrunner-install.log"
        self._send_bytes(
            200,
            data,
            "text/plain; charset=utf-8",
            extra_headers={"Content-Disposition": f'attachment; filename="{ascii_name}"'},
        )

    def _handle_download(self, token: str) -> None:
        app = self.app
        path, meta = app.transfers.download_path(token)
        try:
            self._send_download_file(path, str(meta.get("filename") or "download"))
        finally:
            app.transfers.discard_download(token)

    def _send_download_file(self, path: Path, filename: str) -> None:
        try:
            handle = path.open("rb")
        except OSError:
            raise AppError("This download expired. Prepare it again.", code="transfer_not_found", status=404) from None
        with handle:
            size = path.stat().st_size
            ascii_name = "".join(ch if 32 <= ord(ch) < 127 and ch not in '"\\;' else "_" for ch in filename).strip() or "download"
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename, safe='')}")
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                try:
                    shutil.copyfileobj(handle, self.wfile, length=1024 * 1024)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    pass
            self.close_connection = True

    # ---- static files ---------------------------------------------------

    def _handle_static(self, path: str) -> None:
        if path in ("/", "/index.html"):
            self._send_file(STATIC_DIR / "index.html", cache="no-cache", csp=True)
            return
        if path == "/favicon.ico":
            favicon = STATIC_DIR / "favicon.ico"
            if favicon.is_file():
                self._send_file(favicon, cache="public, max-age=3600")
            else:
                raise AppError("File not found.", code="not_found", status=404)
            return
        if path == "/favicon.svg":
            self._send_file(STATIC_DIR / "favicon.svg", cache="public, max-age=3600")
            return
        if path.startswith("/static/"):
            relative = unquote(path[len("/static/"):])
            try:
                safe = safe_relative_path(relative)
            except AppError:
                raise AppError("File not found.", code="not_found", status=404) from None
            target = (STATIC_DIR / safe).resolve()
            static_root = STATIC_DIR.resolve()
            if static_root not in target.parents or not target.is_file():
                raise AppError("File not found.", code="not_found", status=404)
            cache = "no-cache" if target.suffix.lower() in (".html", ".css", ".js") else "public, max-age=3600"
            self._send_file(target, cache=cache)
            return
        raise AppError("File not found.", code="not_found", status=404)

    # ---- WebSocket VNC bridge -------------------------------------------

    def _handle_websocket(self) -> None:
        self._require_same_origin()
        headers = self.headers
        upgrade = (headers.get("Upgrade") or "").strip().lower()
        connection = (headers.get("Connection") or "").lower()
        key = headers.get("Sec-WebSocket-Key") or ""
        version = (headers.get("Sec-WebSocket-Version") or "").strip()
        if upgrade != "websocket" or "upgrade" not in connection or not key:
            raise AppError("This endpoint needs a WebSocket upgrade.", code="bad_websocket", status=400)
        if version and version != "13":
            raise AppError("Only WebSocket version 13 is supported.", code="bad_websocket", status=426)
        target, reason = self.app.runtime.display_target()
        if target is None:
            raise AppError(reason or "The VNC display is not ready.", code="display_unavailable", status=503)
        try:
            upstream = socket.create_connection(target, timeout=3.0)
        except OSError:
            raise AppError("MacRunner could not connect to the VNC display.", code="display_unavailable", status=503) from None
        upstream.settimeout(None)
        requested = [part.strip() for part in (headers.get("Sec-WebSocket-Protocol") or "").split(",") if part.strip()]
        selected = "binary" if "binary" in requested else ""
        response_lines = [
            "HTTP/1.1 101 Switching Protocols",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Sec-WebSocket-Accept: {accept_key(key)}",
        ]
        if selected:
            response_lines.append(f"Sec-WebSocket-Protocol: {selected}")
        LOG.info("VNC WebSocket bridge opened to %s:%s", target[0], target[1])
        try:
            self.connection.sendall(("\r\n".join(response_lines) + "\r\n\r\n").encode("ascii"))
        except OSError:
            upstream.close()
            self.close_connection = True
            return
        self.close_connection = True
        bridge_websocket(self.connection, self.rfile, upstream)
        LOG.info("VNC WebSocket bridge closed")


def make_server(
    host: str,
    port: int,
    app_context: AppContext | None = None,
    data_dir: Path | None = None,
    *,
    access_key: str | None = None,
    allow_remote: bool = False,
    max_streams: int | None = None,
    scoped_keys: list[dict[str, Any]] | None = None,
) -> MacRunnerHTTPServer:
    host_text = str(host).strip() if host is not None else ""
    ensure_bind_allowed(host_text, allow_remote)
    key = secrets.token_urlsafe(32) if access_key is None else str(access_key)
    if not key:
        raise ValueError("access_key must not be empty")
    bind_host = host_text[1:-1] if host_text.startswith("[") and host_text.endswith("]") else host_text
    context = app_context or AppContext(data_dir)
    server_class = MacRunnerHTTPServerV6 if ":" in bind_host else MacRunnerHTTPServer
    address: tuple[Any, ...] = (bind_host, int(port), 0, 0) if ":" in bind_host else (bind_host, int(port))
    server = server_class(
        address,
        MacRunnerHandler,
        context,
        access_key=key,
        allow_remote=allow_remote,
        bind_host=bind_host,
        max_streams=max_streams,
        scoped_keys=scoped_keys,
    )
    context.install_queue.start()
    server.upload_cleanup_stop = context.uploads.start_cleanup_timer()
    return server
