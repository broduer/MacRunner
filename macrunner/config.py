"""Configuration store and validation."""

from __future__ import annotations

import copy
import json
import math
import os
import re
import shlex
import threading
from pathlib import Path
from typing import Any, Callable

from .net import normalize_no_proxy, normalize_proxy_url
from .util import AppError, HOST_RE, SSH_USER_RE, atomic_write_json, read_json

DEFAULT_CPU_MODEL = "Skylake-Client,-hle,-rtm,vendor=GenuineIntel,+invtsc,vmware-cpuid-freq=on,+ssse3,+sse4.2,+popcnt,+avx,+aes,+xsave,+xsaveopt,check"
ACCELERATORS = ("whpx", "kvm", "hvf", "tcg")
DISK_FORMATS = ("qcow2", "raw")
MODES = ("qemu", "remote")
VM_MACOS_VERSIONS = ("", "sonoma", "sequoia", "tahoe")
DEFAULT_BACKUP_KEEP = 5
MAX_BACKUP_KEEP = 100
MAX_BACKUP_MAX_GB = 4096.0
GB_BYTES = 1024 ** 3

DEFAULT_CONFIG: dict[str, Any] = {
    "version": 1,
    "runtime": {
        "mode": "qemu",
        "auto_start_vm": False,
        "auto_connect_display": False,
        "stop_vm_on_exit": False,
        "start_at_sign_in": False,
        "ssh": {
            "host": "",
            "port": 22,
            "user": "macrunner",
            "key_path": "",
        },
        "remote_vnc": {
            "host": "",
            "port": 5900,
        },
        "qemu": {
            "qemu_dir": "",
            "accelerator": "whpx",
            "disk_image": "",
            "disk_format": "qcow2",
            "opencore_image": "",
            "ovmf_code": "",
            "ovmf_vars": "",
            "installer_image": "",
            "vm_macos_version": "",
            "osk": "",
            "memory_mb": 8192,
            "cpu_cores": 4,
            "cpu_model": DEFAULT_CPU_MODEL,
            "vnc_port": 5905,
            "ssh_port": 2222,
            "qmp_port": 4444,
            "extra_args": "",
            "backup_keep": DEFAULT_BACKUP_KEEP,
            "backup_max_gb": 0,
        },
    },
    "network": {
        "proxy_url": "",
        "proxy_username": "",
        "proxy_password": "",
        "no_proxy": "",
    },
}


class ConfigError(AppError):
    code = "invalid_settings"


def _merge(base: dict[str, Any], changes: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(base)
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(result.get(key), dict):
            result[key] = _merge(result[key], value)
        else:
            result[key] = value
    return result


def _text(value: Any, field: str, *, limit: int = 4096, strip: bool = True) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ConfigError(f"{field} must be text.")
    value = value.strip() if strip else value
    if "\x00" in value:
        raise ConfigError(f"{field} contains an invalid character.")
    if len(value) > limit:
        raise ConfigError(f"{field} is too long (limit {limit} characters).")
    return value


def _int(value: Any, field: str, low: int, high: int) -> int:
    if isinstance(value, bool):
        raise ConfigError(f"{field} must be a whole number.")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{field} must be a whole number.") from None
    if isinstance(value, float) and not value.is_integer():
        raise ConfigError(f"{field} must be a whole number.")
    if not low <= number <= high:
        raise ConfigError(f"{field} must be between {low} and {high}.")
    return number


def _float(value: Any, field: str, low: float, high: float) -> float:
    if isinstance(value, bool):
        raise ConfigError(f"{field} must be a number.")
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{field} must be a number.") from None
    if not math.isfinite(number):
        raise ConfigError(f"{field} must be a number.")
    if not low <= number <= high:
        raise ConfigError(f"{field} must be between {low:g} and {high:g}.")
    return number


def _choice(value: Any, field: str, options: tuple[str, ...]) -> str:
    if value not in options:
        raise ConfigError(f"{field} must be one of: {', '.join(options)}.")
    return str(value)


def _bool(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{field} must be true or false.")
    return value


def _host(value: Any, field: str) -> str:
    value = _text(value, field, limit=253)
    if value and not HOST_RE.fullmatch(value):
        raise ConfigError(f"{field} must be a hostname or IPv4 address, with no spaces or symbols.")
    return value


def _proxy_credential(value: Any, field: str, *, limit: int, strip: bool) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ConfigError(f"{field} must be text.")
    text = value.strip() if strip else value
    if any(ord(char) < 32 or ord(char) == 127 for char in text):
        raise ConfigError(f"{field} contains an invalid character.")
    if len(text) > limit:
        raise ConfigError(f"{field} is too long (limit {limit} characters).")
    return text


def normalize_config(raw: Any, previous: dict[str, Any] | None = None, *, clear_osk: bool = False, clear_proxy_password: bool = False) -> dict[str, Any]:
    """Validate a full or partial config and merge it with previous values."""
    if not isinstance(raw, dict):
        raise ConfigError("Settings must be a JSON object.")
    base = previous or DEFAULT_CONFIG
    merged = _merge(copy.deepcopy(base), raw)
    runtime_in = merged.get("runtime")
    if not isinstance(runtime_in, dict):
        raise ConfigError("runtime must be an object.")
    ssh_in = runtime_in.get("ssh") if isinstance(runtime_in.get("ssh"), dict) else {}
    vnc_in = runtime_in.get("remote_vnc") if isinstance(runtime_in.get("remote_vnc"), dict) else {}
    qemu_in = runtime_in.get("qemu") if isinstance(runtime_in.get("qemu"), dict) else {}

    prev_qemu = base.get("runtime", {}).get("qemu", {})
    network_in = merged.get("network") if isinstance(merged.get("network"), dict) else {}
    prev_network = base.get("network") if isinstance(base.get("network"), dict) else {}
    try:
        proxy_url = normalize_proxy_url(network_in.get("proxy_url", ""))
        no_proxy = normalize_no_proxy(network_in.get("no_proxy", ""))
    except ValueError as exc:
        raise ConfigError(str(exc)) from None
    proxy_username = _proxy_credential(network_in.get("proxy_username", ""), "Proxy user name", limit=256, strip=True)
    raw_password = network_in.get("proxy_password", "")
    if clear_proxy_password:
        proxy_username = ""
        proxy_password = ""
    elif raw_password is None:
        proxy_password = str(prev_network.get("proxy_password") or "")
    elif not isinstance(raw_password, str):
        raise ConfigError("Proxy password must be text.")
    elif raw_password.strip():
        proxy_password = _proxy_credential(raw_password, "Proxy password", limit=512, strip=False)
    else:
        proxy_password = str(prev_network.get("proxy_password") or "")
    if not proxy_url:
        proxy_username = ""
        proxy_password = ""
    elif bool(proxy_username) != bool(proxy_password):
        raise ConfigError("Set both the proxy user name and password, or leave both empty.")
    osk = qemu_in.get("osk", "")
    if clear_osk:
        osk_value = ""
    elif osk is None:
        osk_value = str(prev_qemu.get("osk", ""))
    elif not isinstance(osk, str):
        raise ConfigError("The Apple OSK must be text.")
    elif osk.strip():
        osk_value = "".join(osk.split())
        if len(osk_value) > 256:
            raise ConfigError("qemu.osk is too long.")
    else:
        osk_value = str(prev_qemu.get("osk", ""))

    ssh_user = _text(ssh_in.get("user"), "SSH user", limit=64)
    if ssh_user and not SSH_USER_RE.fullmatch(ssh_user):
        raise ConfigError("SSH user contains unsupported characters.")

    mode = _choice(runtime_in.get("mode", "qemu"), "Runtime mode", MODES)
    auto_start_vm = _bool(runtime_in.get("auto_start_vm", False), "Auto-start VM")
    auto_connect_display = _bool(runtime_in.get("auto_connect_display", False), "Auto-connect display")
    stop_vm_on_exit = _bool(runtime_in.get("stop_vm_on_exit", False), "Stop VM on exit")
    start_at_sign_in = _bool(runtime_in.get("start_at_sign_in", False), "Start at sign-in")
    vnc_port = _int(qemu_in.get("vnc_port", 5905), "VNC display port", 5900, 5999)
    ssh_port = _int(qemu_in.get("ssh_port", 2222), "VM SSH port", 1, 65535)
    qmp_port = _int(qemu_in.get("qmp_port", 4444), "QMP port", 1, 65535)
    if len({vnc_port, ssh_port, qmp_port}) != 3:
        raise ConfigError("VNC, SSH, and QMP ports must all be different.")

    extra_args = _text(qemu_in.get("extra_args", ""), "Extra QEMU arguments", limit=4000)
    try:
        shlex.split(extra_args, posix=(os.name != "nt"))
    except ValueError as exc:
        raise ConfigError(f"Extra QEMU arguments are not valid: {exc}") from None

    ovmf_code = _text(qemu_in.get("ovmf_code", ""), "OVMF code path", limit=1024)
    ovmf_vars = _text(qemu_in.get("ovmf_vars", ""), "OVMF vars path", limit=1024)
    if bool(ovmf_code) != bool(ovmf_vars):
        raise ConfigError("Set both OVMF code and OVMF vars, or leave both empty.")

    normalized = {
        "version": 1,
        "runtime": {
            "mode": mode,
            "auto_start_vm": auto_start_vm,
            "auto_connect_display": auto_connect_display,
            "stop_vm_on_exit": stop_vm_on_exit,
            "start_at_sign_in": start_at_sign_in,
            "ssh": {
                "host": _host(ssh_in.get("host", ""), "Mac host"),
                "port": _int(ssh_in.get("port", 22), "SSH port", 1, 65535),
                "user": ssh_user,
                "key_path": _text(ssh_in.get("key_path", ""), "SSH key path", limit=1024),
            },
            "remote_vnc": {
                "host": _host(vnc_in.get("host", ""), "VNC host"),
                "port": _int(vnc_in.get("port", 5900), "VNC port", 1, 65535),
            },
            "qemu": {
                "qemu_dir": _text(qemu_in.get("qemu_dir", ""), "QEMU folder", limit=1024),
                "accelerator": _choice(qemu_in.get("accelerator", "whpx"), "Accelerator", ACCELERATORS),
                "disk_image": _text(qemu_in.get("disk_image", ""), "Disk image path", limit=1024),
                "disk_format": _choice(qemu_in.get("disk_format", "qcow2"), "Disk format", DISK_FORMATS),
                "opencore_image": _text(qemu_in.get("opencore_image", ""), "OpenCore image path", limit=1024),
                "ovmf_code": ovmf_code,
                "ovmf_vars": ovmf_vars,
                "installer_image": _text(qemu_in.get("installer_image", ""), "macOS installer image path", limit=1024),
                "vm_macos_version": _choice(qemu_in.get("vm_macos_version") or "", "macOS version", VM_MACOS_VERSIONS),
                "osk": osk_value,
                "memory_mb": _int(qemu_in.get("memory_mb", 8192), "Memory", 2048, 262144),
                "cpu_cores": _int(qemu_in.get("cpu_cores", 4), "CPU cores", 1, 64),
                "cpu_model": _text(qemu_in.get("cpu_model", DEFAULT_CPU_MODEL), "CPU model", limit=500),
                "vnc_port": vnc_port,
                "ssh_port": ssh_port,
                "qmp_port": qmp_port,
                "extra_args": extra_args,
                "backup_keep": _int(qemu_in.get("backup_keep", DEFAULT_BACKUP_KEEP), "Backups to keep", 0, MAX_BACKUP_KEEP),
                "backup_max_gb": _float(qemu_in.get("backup_max_gb", 0), "Backup storage limit", 0, MAX_BACKUP_MAX_GB),
            },
        },
        "network": {
            "proxy_url": proxy_url,
            "proxy_username": proxy_username,
            "proxy_password": proxy_password,
            "no_proxy": no_proxy,
        },
    }
    return normalized


def backup_limits(config: dict[str, Any]) -> tuple[int, int]:
    """Return validated (keep_count, limit_bytes) from a config mapping."""
    runtime = config.get("runtime") if isinstance(config, dict) else None
    qemu = runtime.get("qemu") if isinstance(runtime, dict) else None
    qemu = qemu if isinstance(qemu, dict) else {}
    raw_keep = qemu.get("backup_keep", DEFAULT_BACKUP_KEEP)
    keep_value = DEFAULT_BACKUP_KEEP if isinstance(raw_keep, bool) else raw_keep
    try:
        keep = int(keep_value)
    except (TypeError, ValueError):
        keep = DEFAULT_BACKUP_KEEP
    keep = max(0, min(MAX_BACKUP_KEEP, keep))
    raw_gb = qemu.get("backup_max_gb", 0)
    max_gb = 0.0 if isinstance(raw_gb, bool) else raw_gb
    try:
        max_gb = float(max_gb)
    except (TypeError, ValueError):
        max_gb = 0.0
    if not math.isfinite(max_gb) or max_gb <= 0:
        limit = 0
    else:
        limit = max(1, int(round(min(MAX_BACKUP_MAX_GB, max_gb) * GB_BYTES)))
    return keep, limit


def redact_config(config: dict[str, Any]) -> dict[str, Any]:
    result = copy.deepcopy(config)
    qemu = result["runtime"]["qemu"]
    qemu["osk"] = ""
    qemu["osk_configured"] = bool(config["runtime"]["qemu"].get("osk"))
    network = result.setdefault("network", {})
    raw_network = config.get("network") if isinstance(config, dict) else {}
    raw_network = raw_network if isinstance(raw_network, dict) else {}
    network["proxy_password"] = ""
    network["proxy_password_configured"] = bool(raw_network.get("proxy_password"))
    return result


class ConfigStore:
    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / "config.json"
        self._lock = threading.RLock()
        self._config: dict[str, Any] | None = None

    def load(self) -> dict[str, Any]:
        with self._lock:
            if self._config is None:
                stored = read_json(self.path, None)
                try:
                    self._config = normalize_config(stored if isinstance(stored, dict) else {})
                except ConfigError:
                    self._config = normalize_config({})
            return copy.deepcopy(self._config)

    def load_strict(self) -> dict[str, Any]:
        """Load saved settings, but report a damaged config file instead of using defaults."""
        with self._lock:
            if not self.path.exists():
                self._config = normalize_config({})
                return copy.deepcopy(self._config)
            try:
                with self.path.open("r", encoding="utf-8") as handle:
                    stored = json.load(handle)
            except (OSError, ValueError) as exc:
                raise ConfigError(f"MacRunner could not read its saved settings: {exc}") from exc
            if not isinstance(stored, dict):
                raise ConfigError("MacRunner could not read its saved settings: config.json must be a JSON object.")
            try:
                saved = normalize_config(stored)
            except ConfigError as exc:
                raise ConfigError(f"MacRunner could not read its saved settings: {exc}") from exc
            self._config = saved
            return copy.deepcopy(saved)

    def update(
        self,
        payload: dict[str, Any],
        *,
        after_save: Callable[[dict[str, Any], dict[str, Any]], None] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise ConfigError("Settings must be a JSON object.")
        with self._lock:
            current = self.load()
            if "runtime" not in payload:
                raise ConfigError("runtime is required.")
            clear_osk = bool(payload.get("clear_osk"))
            clear_proxy_password = bool(payload.get("clear_proxy_password"))
            new_config = normalize_config(payload, current, clear_osk=clear_osk, clear_proxy_password=clear_proxy_password)
            existed = self.path.is_file()
            atomic_write_json(self.path, new_config)
            self._config = new_config
            if after_save is not None:
                try:
                    after_save(copy.deepcopy(new_config), copy.deepcopy(current))
                except Exception:
                    try:
                        if existed:
                            atomic_write_json(self.path, current)
                        else:
                            self.path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    self._config = current
                    raise
            return copy.deepcopy(new_config)

    def redacted(self) -> dict[str, Any]:
        return redact_config(self.load())


def parse_extra_args(extra_args: str) -> list[str]:
    if not extra_args.strip():
        return []
    return shlex.split(extra_args, posix=(os.name != "nt"))
