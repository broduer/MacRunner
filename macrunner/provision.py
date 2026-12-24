"""One-click setup for the local QEMU macOS virtual machine.

Steps: find or download QEMU, build the OpenCore boot disk, download and
convert Apple's recovery image, create the macOS disk, and save working VM
settings (including a default Apple SMC OSK when none is set).
"""

from __future__ import annotations

import copy
import hashlib
import os
import platform
import re
import shutil
import struct
import subprocess
import threading
import time
import traceback
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

from . import __version__, power
from .config import ConfigError, ConfigStore, DEFAULT_CPU_MODEL
from .dmg import find_7zip, managed_7zip_dir
from .macrecovery import RecoveryError, fetch_recovery_image, request_image_info
from .net import open_url_with_network
from .opencore import build_opencore_image, build_ovmf_vars
from .qemu import find_qemu, inspect_vm_files
from .util import AppError, atomic_write_json, disk_free_bytes, format_bytes, is_windows, now_iso, read_json, total_memory_bytes, truncate

DEFAULT_MACOS_VERSION = "sonoma"
DEFAULT_DISK_GB = 80
MIN_DISK_GB = 32
MAX_DISK_GB = 1024
DEFAULT_OSK = "ourhardworkbythesewordsguardedpleasedontsteal(c)AppleComputerInc"
ACTIVE_STATUSES = ("running", "canceling")
PREFLIGHT_BLOCK_FREE_BYTES = 512 * 1024 * 1024
PREFLIGHT_WARN_FREE_BYTES = 6 * 1024 * 1024 * 1024

MACOS_VERSIONS: dict[str, dict[str, Any]] = {
    "sonoma": {"id": "sonoma", "label": "macOS Sonoma", "version": "14", "board": "Mac-827FAC58A8FDFA22", "os_type": "default", "recommended": True},
    "sequoia": {"id": "sequoia", "label": "macOS Sequoia", "version": "15", "board": "Mac-7BA5B2D9E42DDD94", "os_type": "default", "recommended": False},
    "tahoe": {"id": "tahoe", "label": "macOS Tahoe", "version": "26", "board": "Mac-CFF7D910A743CAAF", "os_type": "latest", "recommended": False},
}

QEMU_INDEX_URL = "https://qemu.weilnetz.de/w64/"
QEMU_FALLBACK = {
    "filename": "qemu-w64-setup-20261218.exe",
    "url": "https://qemu.weilnetz.de/w64/qemu-w64-setup-20261218.exe",
    "sha512": "ce9e978ccf715a9cb987c7097ce7e99eb60567af771672eb215895943e89e3e0fa86dafa21394cd4dcfcb9b3f796515c43daa3dd1bef8983917bcc0466a6d2c8",
    "size": 199224856,
    "label": "QEMU for Windows (build 20261218)",
}
QEMU_EXTRACT_PATTERNS = ("qemu-system-x86_64.exe", "qemu-img.exe", "*.dll", "share/*")
SEVENZIP_RELEASE = {
    "version": "26.06",
    "filename": "7z2606-x64.msi",
    "url": "https://github.com/ip7z/7zip/releases/download/26.06/7z2606-x64.msi",
    "fallback_url": "https://www.7-zip.org/a/7z2606-x64.msi",
    "sha256": "6dc822569e777d9a3ecd5ffcbc22b55600af87e6c5d9810a64e8566cf5a4af9f",
    "size": 2003456,
    "label": "7-Zip 26.06 (64-bit)",
}
OPENCORE_VERSION = "1.0.8"

ARTIFACTS: tuple[dict[str, str], ...] = (
    {
        "filename": "OpenCore-1.0.8-RELEASE.zip",
        "url": "https://github.com/acidanthera/OpenCorePkg/releases/download/1.0.8/OpenCore-1.0.8-RELEASE.zip",
        "sha256": "2011e8b7216ecb2645d97ea710df965947edd406846e92050b9bc4190be6d27b",
        "label": "OpenCore 1.0.8",
    },
    {
        "filename": "Lilu-1.7.2-RELEASE.zip",
        "url": "https://github.com/acidanthera/Lilu/releases/download/1.7.2/Lilu-1.7.2-RELEASE.zip",
        "sha256": "53967d7dcfaab01023a33df2e969a89522f13d6654a6a56ac4711b62dabf3ab8",
        "label": "Lilu 1.7.2",
    },
    {
        "filename": "VirtualSMC-1.3.8-RELEASE.zip",
        "url": "https://github.com/acidanthera/VirtualSMC/releases/download/1.3.8/VirtualSMC-1.3.8-RELEASE.zip",
        "sha256": "2e29a8aaf91b4eb0bcdf5913ed17e70f5cf76531122acd4132eff7813a54de8b",
        "label": "VirtualSMC 1.3.8",
    },
    {
        "filename": "WhateverGreen-1.7.1-RELEASE.zip",
        "url": "https://github.com/acidanthera/WhateverGreen/releases/download/1.7.1/WhateverGreen-1.7.1-RELEASE.zip",
        "sha256": "1bfdd2d40290ecce237606db121cbc01d7041179f03394bd59660a2ed52e5c95",
        "label": "WhateverGreen 1.7.1",
    },
)

STEP_DEFS = (
    ("qemu", "QEMU emulator"),
    ("opencore", "OpenCore boot files"),
    ("recovery", "macOS recovery image"),
    ("disk", "macOS disk"),
    ("configure", "VM settings"),
)


class VmProvisionError(AppError):
    code = "vm_setup_error"
    status = 409


class SetupCanceled(Exception):
    pass


def _fresh_steps() -> list[dict[str, Any]]:
    return [
        {"id": step_id, "label": label, "status": "pending", "message": "", "detail": "", "progress": None}
        for step_id, label in STEP_DEFS
    ]


def _empty_state() -> dict[str, Any]:
    return {
        "status": "idle",
        "started_at": None,
        "updated_at": now_iso(),
        "finished_at": None,
        "macos_version": DEFAULT_MACOS_VERSION,
        "macos_label": "",
        "disk_gb": DEFAULT_DISK_GB,
        "current_step": None,
        "message": "",
        "steps": _fresh_steps(),
        "error": None,
        "logs": [],
    }


def _hash_file(path: Path, algorithm: str) -> str:
    digest = hashlib.new(algorithm)
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _fetch_text(url: str, opener: Callable[..., Any] = urllib.request.urlopen, timeout: float = 20.0) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": f"MacRunner/{__version__}"})
    response = opener(request, timeout=timeout)
    try:
        return response.read().decode("utf-8", "replace")
    finally:
        close = getattr(response, "close", None)
        if callable(close):
            close()


def resolve_qemu_release(opener: Callable[..., Any] = urllib.request.urlopen, timeout: float = 20.0) -> dict[str, Any]:
    """Find the newest QEMU Windows installer, with a pinned fallback."""
    try:
        html = _fetch_text(QEMU_INDEX_URL, opener, timeout)
        names = sorted(set(re.findall(r"(qemu-w64-setup-(\d{8})\.exe)", html)), key=lambda item: item[1])
        if names:
            filename = names[-1][0]
            sha_text = _fetch_text(QEMU_INDEX_URL + filename + ".sha512", opener, timeout)
            match = re.search(r"\b([0-9a-fA-F]{128})\b", sha_text)
            if match:
                return {
                    "filename": filename,
                    "url": QEMU_INDEX_URL + filename,
                    "sha512": match.group(1).lower(),
                    "size": 0,
                    "label": f"QEMU for Windows (build {names[-1][1]})",
                }
    except Exception:
        pass
    return dict(QEMU_FALLBACK)


def find_qemu_img(qemu_exe: str | Path | None) -> str | None:
    if qemu_exe:
        base = Path(qemu_exe).parent
        for name in ("qemu-img.exe", "qemu-img"):
            candidate = base / name
            if candidate.is_file():
                return str(candidate)
    return shutil.which("qemu-img")


def _qcow2_disk_gb(path: Path) -> int:
    try:
        with path.open("rb") as handle:
            header = handle.read(32)
    except OSError:
        return DEFAULT_DISK_GB
    if len(header) < 32 or header[:4] != b"QFI\xfb":
        return DEFAULT_DISK_GB
    virtual_bytes = struct.unpack(">Q", header[24:32])[0]
    if not virtual_bytes:
        return DEFAULT_DISK_GB
    gb = int(round(virtual_bytes / (1024 ** 3)))
    return gb if gb >= 1 else DEFAULT_DISK_GB


def _qemu_image_name() -> str:
    return "qemu-system-x86_64.exe" if is_windows() else "qemu-system-x86_64"


class VmProvisioner:
    def __init__(self, data_dir: Path, config_store: ConfigStore, *, qemu: Any = None, gate: Any = None):
        self.data_dir = Path(data_dir)
        self.config_store = config_store
        self.qemu = qemu
        self.gate = gate
        self.vm_dir = self.data_dir / "vm"
        self.tools_dir = self.data_dir / "tools"
        self.qemu_dir = self.tools_dir / "qemu"
        self.cache_dir = self.tools_dir / "cache"
        self.state_path = self.vm_dir / "setup_state.json"
        self._lock = threading.RLock()
        self._cancel = threading.Event()
        self._cancel.clear()
        self._thread: threading.Thread | None = None
        self._last_save = 0.0
        self._state = _empty_state()
        self._load_state()

    # ---- state helpers -------------------------------------------------

    def _load_state(self) -> None:
        stored = read_json(self.state_path, None)
        if not isinstance(stored, dict):
            return
        state = _empty_state()
        for key in state:
            if key in stored:
                state[key] = stored[key]
        if not isinstance(state.get("steps"), list) or len(state["steps"]) != len(STEP_DEFS):
            state["steps"] = _fresh_steps()
        if not isinstance(state.get("logs"), list):
            state["logs"] = []
        if state.get("status") in ACTIVE_STATUSES:
            state["status"] = "error"
            state["current_step"] = None
            state["finished_at"] = now_iso()
            state["message"] = "The last VM setup stopped before it finished. Run the setup again."
            state["error"] = {"code": "interrupted", "message": state["message"], "step": ""}
            for step in state["steps"]:
                if step.get("status") == "active":
                    step["status"] = "pending"
                    step["message"] = ""
                    step["progress"] = None
        self._state = state

    def _save(self, force: bool = True) -> None:
        now = time.monotonic()
        if not force and (now - self._last_save) < 0.4:
            return
        self._last_save = now
        self._state["updated_at"] = now_iso()
        try:
            atomic_write_json(self.state_path, self._state)
        except OSError:
            pass

    def _log(self, message: str) -> None:
        stamp = time.strftime("%H:%M:%S")
        with self._lock:
            logs = self._state.setdefault("logs", [])
            logs.append(f"{stamp} {message}")
            del logs[:-80]
            self._save()

    def _step(self, step_id: str) -> dict[str, Any]:
        for step in self._state["steps"]:
            if step["id"] == step_id:
                return step
        raise KeyError(step_id)

    def _set_step(self, step_id: str, status: str, message: str = "", *, detail: str | None = None, progress: Any = "keep") -> None:
        with self._lock:
            step = self._step(step_id)
            if status == "active":
                self._state["current_step"] = step_id
                if message:
                    self._state["message"] = message
            step["status"] = status
            if message or status != "active":
                step["message"] = message
            if detail is not None:
                step["detail"] = detail
            if progress != "keep":
                step["progress"] = progress
            if status == "pending":
                step["progress"] = None
            self._save()

    def _check_cancel(self) -> None:
        if self._cancel.is_set():
            raise SetupCanceled()

    def _inspect(self, cfg: dict[str, Any]) -> dict[str, Any]:
        q = cfg["runtime"]["qemu"]
        files = inspect_vm_files(q, self.data_dir)
        disk_path = files["disk_path"]
        installer_path = files["installer_path"]
        checks = {
            "qemu_installed": files["qemu_installed"],
            "qemu_path": files["qemu_path"] or "",
            "qemu_dir": files["qemu_dir"],
            "opencore_image": q.get("opencore_image", ""),
            "opencore_exists": files["opencore_exists"],
            "disk_image": q.get("disk_image", ""),
            "disk_exists": files["disk_exists"],
            "disk_bytes": disk_path.stat().st_size if disk_path and files["disk_exists"] else 0,
            "installer_image": q.get("installer_image", ""),
            "installer_exists": files["installer_exists"],
            "installer_bytes": installer_path.stat().st_size if installer_path and files["installer_exists"] else 0,
            "ovmf_code": q.get("ovmf_code", ""),
            "ovmf_code_exists": files["ovmf_code_exists"],
            "ovmf_vars": q.get("ovmf_vars", ""),
            "ovmf_vars_exists": files["ovmf_vars_exists"],
            "osk_configured": files["osk_configured"],
        }
        checks["ready"] = bool(
            checks["qemu_installed"]
            and checks["opencore_exists"]
            and checks["disk_exists"]
            and checks["installer_exists"]
            and checks["ovmf_code_exists"]
            and checks["ovmf_vars_exists"]
            and checks["osk_configured"]
        )
        return checks

    def _preflight(self, cfg: dict[str, Any]) -> dict[str, Any]:
        q = cfg["runtime"]["qemu"]
        checks: list[dict[str, Any]] = []

        def add(check_id: str, label: str, status: str, detail: str, fix: str = "") -> None:
            checks.append({"id": check_id, "label": label, "status": status, "detail": detail, "fix": fix})

        free = disk_free_bytes(self.data_dir)
        if free is None:
            add("disk_space", "Free disk space", "info", "MacRunner could not read the free space on the drive for its data folder.")
        elif free < PREFLIGHT_BLOCK_FREE_BYTES:
            add(
                "disk_space",
                "Free disk space",
                "fail",
                f"Only {format_bytes(free)} is free on the drive for {self.data_dir}. Setup needs room for downloads, the recovery image, and the macOS disk.",
                "Free at least 6 GB on the drive that holds the MacRunner data folder, then run setup again.",
            )
        elif free < PREFLIGHT_WARN_FREE_BYTES:
            add(
                "disk_space",
                "Free disk space",
                "warn",
                f"{format_bytes(free)} is free on the drive for {self.data_dir}.",
                "Keep at least 6 GB free so the downloads and recovery image have room.",
            )
        else:
            add("disk_space", "Free disk space", "ok", f"{format_bytes(free)} free on the drive for {self.data_dir}.")

        total = total_memory_bytes()
        vm_mb = int(q.get("memory_mb") or 8192)
        if not total or total <= 0:
            add("memory", "Memory", "info", f"The VM is set to {vm_mb} MB. MacRunner could not read this PC's memory size.")
        else:
            total_mb = max(1, int(total) // (1024 * 1024))
            if vm_mb > total_mb or vm_mb * 4 >= total_mb * 3:
                add(
                    "memory",
                    "Memory",
                    "warn",
                    f"The VM is set to {vm_mb} MB, and this PC has about {total_mb} MB.",
                    "Lower Memory (MB) in Runtime settings to leave at least 2 GB for Windows and other apps.",
                )
            else:
                add("memory", "Memory", "ok", f"{vm_mb} MB for the VM; this PC has about {total_mb} MB.")

        host_cores = os.cpu_count() or 0
        vm_cores = int(q.get("cpu_cores") or 4)
        if host_cores <= 0:
            add("cpu", "CPU cores", "info", f"The VM is set to {vm_cores} CPU cores. MacRunner could not read this PC's CPU count.")
        elif host_cores - vm_cores < 2 and vm_cores > 1:
            add(
                "cpu",
                "CPU cores",
                "warn",
                f"The VM is set to {vm_cores} CPU cores, and this PC has {host_cores}.",
                "Lower CPU cores in Runtime settings to leave at least two cores for Windows and other apps.",
            )
        else:
            add("cpu", "CPU cores", "ok", f"{vm_cores} {'core' if vm_cores == 1 else 'cores'} for the VM; this PC has {host_cores}.")

        accel = q.get("accelerator") or "whpx"
        if accel == "tcg":
            add("accelerator", "Accelerator", "ok", "TCG software emulation works without hardware virtualization, but macOS runs slowly.")
        elif accel == "whpx":
            if is_windows():
                dll = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "WinHvPlatform.dll"
                if dll.is_file():
                    add("accelerator", "Accelerator", "ok", "WHPX (Windows Hypervisor Platform) is available.")
                else:
                    add(
                        "accelerator",
                        "Accelerator",
                        "warn",
                        "WHPX (Windows Hypervisor Platform) was not found on this PC.",
                        "Open Windows Features and turn on Windows Hypervisor Platform, restart the PC, then try again. Or set Accelerator to TCG in Runtime settings for slow software emulation.",
                    )
            else:
                add(
                    "accelerator",
                    "Accelerator",
                    "warn",
                    f"WHPX is for Windows. This PC runs {platform.system() or 'another system'}.",
                    "Set Accelerator in Runtime settings to KVM on Linux, HVF on macOS, or TCG for software emulation.",
                )
        elif accel == "kvm":
            if platform.system() == "Linux" and Path("/dev/kvm").exists() and os.access("/dev/kvm", os.R_OK | os.W_OK):
                add("accelerator", "Accelerator", "ok", "KVM is available at /dev/kvm.")
            else:
                add(
                    "accelerator",
                    "Accelerator",
                    "warn",
                    "KVM is not available on this PC.",
                    "Use a Linux PC with KVM access, or set Accelerator to TCG for slow software emulation.",
                )
        elif accel == "hvf":
            if platform.system() == "Darwin":
                add("accelerator", "Accelerator", "ok", "HVF is available on this Mac.")
            else:
                add(
                    "accelerator",
                    "Accelerator",
                    "warn",
                    "HVF is for macOS hosts.",
                    "Set Accelerator in Runtime settings to match this PC, or use a Remote Mac instead.",
                )

        sevenzip = find_7zip(self.data_dir)
        if sevenzip:
            add("sevenzip", "7-Zip", "ok", sevenzip)
        elif is_windows():
            add(
                "sevenzip",
                "7-Zip",
                "ok",
                f"{SEVENZIP_RELEASE['label']} will be downloaded automatically during setup.",
            )
        else:
            add(
                "sevenzip",
                "7-Zip",
                "warn",
                "7-Zip was not found. MacRunner needs it to unpack QEMU and read DMG files on Windows.",
                "Install 7-Zip with your package manager, then reopen MacRunner.",
            )

        blockers = sum(1 for check in checks if check["status"] == "fail")
        warnings = sum(1 for check in checks if check["status"] == "warn")
        return {"ok": blockers == 0, "blockers": blockers, "warnings": warnings, "checks": checks}

    def status(self, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
        with self._lock:
            state = copy.deepcopy(self._state)
        cfg = cfg or self.config_store.load()
        inspect = self._inspect(cfg)
        state["ready"] = inspect["ready"]
        state["checks"] = inspect
        state["preflight"] = self._preflight(cfg)
        state["running"] = state["status"] in ACTIVE_STATUSES
        state["current_macos_version"] = cfg["runtime"]["qemu"].get("vm_macos_version", "")
        state["macos_versions"] = [dict(item) for item in MACOS_VERSIONS.values()]
        state["default_macos_version"] = DEFAULT_MACOS_VERSION
        state["default_disk_gb"] = DEFAULT_DISK_GB
        state["disk_gb_range"] = {"min": MIN_DISK_GB, "max": MAX_DISK_GB}
        return state

    def is_running(self) -> bool:
        with self._lock:
            return self._state.get("status") in ACTIVE_STATUSES

    def _import_qemu(self, source: Path, vm_dir: Path) -> dict[str, Any] | None:
        candidates: list[Path] = []
        bases: list[Path] = []
        for base in (source, vm_dir.parent, vm_dir):
            if base not in bases:
                bases.append(base)
        for base in bases:
            for parts in (("tools", "qemu"), ("qemu",)):
                candidate = base.joinpath(*parts)
                if candidate.is_dir() and candidate not in candidates:
                    candidates.append(candidate)
        if any((source / name).is_file() for name in ("qemu-system-x86_64.exe", "qemu-system-x86_64", "qemu-system-x86_64w.exe")):
            if source not in candidates:
                candidates.append(source)
        for candidate in candidates:
            exe = find_qemu(str(candidate))
            if not exe:
                continue
            base = Path(exe).parent
            if self._qemu_ready(base, exe):
                return {
                    "qemu_dir": str(base),
                    "qemu_path": str(exe),
                    "qemu_img": find_qemu_img(exe) or "",
                    "package": "imported",
                    "message": f"Using imported QEMU from {base}.",
                }
        return None

    def import_existing(self, folder: str | Path, *, macos_version: str | None = None) -> dict[str, Any]:
        """Use an existing MacRunner data folder or VM folder in place, without downloading."""
        if not isinstance(folder, (str, Path)) or not str(folder).strip():
            raise VmProvisionError("Enter the folder that holds the existing VM files.", code="import_path_required", status=400)
        requested_version = str(macos_version or "").strip()
        if requested_version and requested_version not in MACOS_VERSIONS:
            raise VmProvisionError("The macOS version must be sonoma, sequoia, or tahoe.", code="invalid_macos_version", status=400)
        acquired = False
        with self._lock:
            if self._state.get("status") in ACTIVE_STATUSES:
                raise VmProvisionError("The macOS VM setup is already running. Wait for it to finish, then import the VM files.", code="vm_setup_busy", status=409)
            if self.gate is not None and not self.gate.acquire("setup"):
                owner = self.gate.owner()
                if owner in ("backup", "restore"):
                    message = "A VM disk backup or restore is running. Wait for it to finish, then import the VM files."
                elif owner == "vm-start":
                    message = "The VM is starting. Wait for it to finish, then import the VM files."
                elif owner == "vm-stop":
                    message = "The macOS VM is stopping. Wait for it to finish, then import the VM files."
                else:
                    message = "The VM is busy with another action in MacRunner or a terminal. Wait for it to finish, then import the VM files."
                raise VmProvisionError(message, code="vm_busy", status=409)
            acquired = True
        try:
            if self.qemu is not None and self.qemu.status().get("running"):
                raise VmProvisionError(
                    "The macOS VM is running. Stop the VM first, then import the VM files. MacRunner never changes VM files while macOS is using them.",
                    code="vm_running",
                    status=409,
                )
            source = Path(str(folder)).expanduser()
            try:
                source = source.resolve()
            except OSError:
                source = source.absolute()
            if not source.is_dir():
                raise VmProvisionError(f"The VM import folder was not found: {source}", code="import_source_missing", status=400)
            vm_dir = source / "vm" if (source / "vm").is_dir() else source

            def first_file(*candidates: Path | None) -> Path | None:
                for candidate in candidates:
                    if candidate is not None and candidate.is_file():
                        return candidate
                return None

            disk = first_file(vm_dir / "macOS.qcow2")
            opencore = first_file(vm_dir / "OpenCore.img")
            installer = first_file(vm_dir / "BaseSystem.img")
            missing = []
            if disk is None:
                missing.append("macOS.qcow2")
            if opencore is None:
                missing.append("OpenCore.img")
            if installer is None:
                missing.append("BaseSystem.img")
            if missing:
                raise VmProvisionError(
                    "The import folder is missing required VM files: "
                    + ", ".join(missing)
                    + ". Use a MacRunner data folder (with vm/ and tools/qemu/) or a folder with macOS.qcow2, OpenCore.img, BaseSystem.img, and QEMU/OVMF files.",
                    code="import_incomplete",
                    status=400,
                )
            assert disk is not None and opencore is not None and installer is not None
            try:
                with disk.open("rb") as handle:
                    magic = handle.read(4)
            except OSError as exc:
                raise VmProvisionError(f"MacRunner could not read the imported disk: {exc}", code="import_failed", status=400) from None
            if magic != b"QFI\xfb":
                raise VmProvisionError(
                    f"The imported disk is not a qcow2 disk: {disk}. MacRunner can only import a macOS.qcow2 disk.",
                    code="disk_invalid",
                    status=400,
                )
            for path, name in ((opencore, "OpenCore.img"), (installer, "BaseSystem.img")):
                try:
                    size = path.stat().st_size
                except OSError as exc:
                    raise VmProvisionError(f"MacRunner could not read the imported {name}: {exc}", code="import_failed", status=400) from None
                if size <= 0:
                    raise VmProvisionError(f"The imported {name} is empty: {path}", code="import_incomplete", status=400)

            qemu_info = self._import_qemu(source, vm_dir)
            if qemu_info is None:
                qemu_info = self._external_qemu()
            if qemu_info is None:
                raise VmProvisionError(
                    "The import folder does not contain a usable QEMU folder (tools/qemu with qemu-system-x86_64, qemu-img, and share/edk2-x86_64-code.fd), and MacRunner did not find QEMU installed on this PC.",
                    code="import_qemu_missing",
                    status=400,
                )
            qemu_dir = Path(qemu_info["qemu_dir"])
            ovmf_code = first_file(vm_dir / "OVMF_CODE.fd", source / "OVMF_CODE.fd", qemu_dir / "share" / "edk2-x86_64-code.fd")
            if ovmf_code is None:
                raise VmProvisionError(
                    "The imported VM files are missing OVMF firmware. Add OVMF_CODE.fd or a QEMU folder with share/edk2-x86_64-code.fd.",
                    code="import_incomplete",
                    status=400,
                )
            ovmf_vars = first_file(vm_dir / "OVMF_VARS.fd", source / "OVMF_VARS.fd", self.vm_dir / "OVMF_VARS.fd")
            generate_vars = ovmf_vars is None
            if ovmf_vars is None:
                ovmf_vars = self.vm_dir / "OVMF_VARS.fd"

            version = requested_version
            if not version:
                meta = read_json(vm_dir / "recovery.json", {})
                candidate_version = str(meta.get("macos_version") or "") if isinstance(meta, dict) else ""
                if candidate_version in MACOS_VERSIONS:
                    version = candidate_version
            if not version:
                current_version = str(self.config_store.load()["runtime"]["qemu"].get("vm_macos_version") or "")
                version = current_version if current_version in MACOS_VERSIONS else DEFAULT_MACOS_VERSION
            disk_gb = _qcow2_disk_gb(disk)

            if generate_vars:
                try:
                    self.vm_dir.mkdir(parents=True, exist_ok=True)
                    ovmf_vars.write_bytes(build_ovmf_vars())
                except OSError as exc:
                    raise VmProvisionError(
                        f"MacRunner could not create OVMF_VARS.fd for the imported VM: {exc}", code="import_failed", status=400
                    ) from None

            current = self.config_store.load()
            runtime = copy.deepcopy(current["runtime"])
            qemu_cfg = runtime["qemu"]
            runtime["mode"] = "qemu"
            if not qemu_cfg.get("osk"):
                qemu_cfg["osk"] = DEFAULT_OSK
            if not qemu_cfg.get("cpu_model") or "Penryn" in str(qemu_cfg.get("cpu_model")):
                qemu_cfg["cpu_model"] = DEFAULT_CPU_MODEL
            qemu_cfg.update(
                {
                    "qemu_dir": str(qemu_dir),
                    "disk_image": str(disk),
                    "disk_format": "qcow2",
                    "opencore_image": str(opencore),
                    "ovmf_code": str(ovmf_code),
                    "ovmf_vars": str(ovmf_vars),
                    "installer_image": str(installer),
                    "vm_macos_version": version,
                }
            )
            try:
                self.config_store.update({"runtime": runtime})
            except ConfigError as exc:
                raise VmProvisionError(f"MacRunner could not save the imported VM settings: {exc.message}", code="config_failed", status=400) from None
            except OSError as exc:
                raise VmProvisionError(f"MacRunner could not save the imported VM settings: {exc}", code="config_failed", status=400) from None

            info = MACOS_VERSIONS[version]
            label = f"{info['label']} ({info['version']})"
            stamp = time.strftime("%H:%M:%S")
            state = _empty_state()
            state.update(
                {
                    "status": "done",
                    "started_at": now_iso(),
                    "finished_at": now_iso(),
                    "macos_version": version,
                    "macos_label": label,
                    "disk_gb": disk_gb,
                    "current_step": None,
                    "message": "Your macOS VM is ready from imported files. Click Start VM, then connect to the display.",
                    "logs": [
                        f"{stamp} Imported existing VM files from {source}."
                        + (" Created OVMF_VARS.fd." if generate_vars else "")
                    ],
                }
            )
            messages = {
                "qemu": f"Using imported QEMU from {qemu_dir}.",
                "opencore": "Using the imported OpenCore boot image.",
                "recovery": "Using the imported macOS recovery image.",
                "disk": "Using the imported macOS disk.",
                "configure": "Imported VM settings saved.",
            }
            details = {
                "qemu": str(qemu_info.get("qemu_path") or qemu_dir),
                "opencore": str(opencore),
                "recovery": str(installer),
                "disk": str(disk),
                "configure": "",
            }
            for step in state["steps"]:
                step["status"] = "done"
                step["message"] = messages.get(step["id"], "Done.")
                step["detail"] = details.get(step["id"], "")
            with self._lock:
                self._state = state
                self._last_save = 0.0
                self._save()
            self._log("Imported VM files are ready to start.")
            return self.status()
        finally:
            if acquired:
                self._release_setup_gate()

    # ---- public control ------------------------------------------------

    def _validate(self, macos_version: str, disk_gb: Any) -> tuple[str, int]:
        if macos_version not in MACOS_VERSIONS:
            raise VmProvisionError("Choose macOS Sonoma, Sequoia, or Tahoe.", code="invalid_macos_version", status=400)
        if isinstance(disk_gb, bool):
            raise VmProvisionError("Disk size must be a whole number.", code="invalid_disk_size", status=400)
        try:
            disk = int(disk_gb)
        except (TypeError, ValueError):
            raise VmProvisionError("Disk size must be a whole number.", code="invalid_disk_size", status=400) from None
        if isinstance(disk_gb, float) and not disk_gb.is_integer():
            raise VmProvisionError("Disk size must be a whole number.", code="invalid_disk_size", status=400)
        if not MIN_DISK_GB <= disk <= MAX_DISK_GB:
            raise VmProvisionError(f"Disk size must be between {MIN_DISK_GB} GB and {MAX_DISK_GB} GB.", code="invalid_disk_size", status=400)
        return macos_version, disk

    def _prepare(self, macos_version: str, disk_gb: Any, force: bool) -> dict[str, Any]:
        with self._lock:
            if self._state.get("status") in ACTIVE_STATUSES:
                raise VmProvisionError("The macOS VM setup is already running.", code="vm_setup_busy", status=409)
            version, disk = self._validate(macos_version, disk_gb)
            if self.gate is not None and not self.gate.acquire("setup"):
                owner = self.gate.owner()
                if owner in ("backup", "restore"):
                    raise VmProvisionError("A VM disk backup or restore is running. Wait for it to finish, then run setup again.", code="vm_busy", status=409)
                if owner == "vm-start":
                    raise VmProvisionError("The VM is starting. Wait for it to finish, then run setup again.", code="vm_busy", status=409)
                if owner == "vm-stop":
                    raise VmProvisionError("The macOS VM is stopping. Wait for it to finish, then run setup again.", code="vm_busy", status=409)
                if owner == "setup":
                    raise VmProvisionError("VM setup is already running in MacRunner or a terminal. Wait for it to finish.", code="vm_busy", status=409)
                raise VmProvisionError(
                    "The VM is busy with another action in MacRunner or a terminal. Wait for it to finish, then run setup again.",
                    code="vm_busy",
                    status=409,
                )
            try:
                if self.qemu is not None and self.qemu.status().get("running"):
                    raise VmProvisionError(
                        "The macOS VM is running. Stop the VM first, then run setup again. Setup never changes VM files while macOS is using them.",
                        code="vm_running",
                        status=409,
                    )
                preflight = self._preflight(self.config_store.load())
                if not preflight["ok"]:
                    blockers = [f"{check['detail']} {check['fix']}".strip() for check in preflight["checks"] if check["status"] == "fail"]
                    raise VmProvisionError("MacRunner cannot start setup. " + " ".join(blockers), code="preflight_failed", status=409)
                info = MACOS_VERSIONS[version]
                self._cancel = threading.Event()
                state = _empty_state()
                state.update(
                    {
                        "status": "running",
                        "started_at": now_iso(),
                        "macos_version": version,
                        "macos_label": f"{info['label']} ({info['version']})",
                        "disk_gb": disk,
                        "current_step": "qemu",
                        "message": "Starting setup…",
                    }
                )
                state["steps"][0]["status"] = "active"
                state["steps"][0]["message"] = "Checking for QEMU…"
                self._state = state
                self._last_save = 0.0
                self._save()
            except BaseException:
                self._release_setup_gate()
                raise
        return {"macos_version": version, "disk_gb": disk, "force": bool(force)}

    def _release_setup_gate(self) -> None:
        if self.gate is not None:
            self.gate.release("setup")

    def start(self, macos_version: str = DEFAULT_MACOS_VERSION, disk_gb: int = DEFAULT_DISK_GB, force: bool = False) -> dict[str, Any]:
        options = self._prepare(macos_version, disk_gb, force)
        thread = threading.Thread(target=self._run_thread, args=(options,), name="macrunner-vm-setup", daemon=True)
        with self._lock:
            self._thread = thread
        try:
            thread.start()
        except BaseException:
            try:
                with self._lock:
                    if self._thread is thread:
                        self._thread = None
                    self._finish_error("internal_error", "MacRunner could not start the background setup task.")
            finally:
                self._release_setup_gate()
            raise
        return self.status()

    def run_sync(self, macos_version: str = DEFAULT_MACOS_VERSION, disk_gb: int = DEFAULT_DISK_GB, force: bool = False) -> dict[str, Any]:
        options = self._prepare(macos_version, disk_gb, force)
        self._run_thread(options)
        return self.status()

    def wait(self, timeout: float | None = None) -> None:
        thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def cancel(self) -> dict[str, Any]:
        with self._lock:
            if self._state.get("status") not in ACTIVE_STATUSES:
                return self.status()
            self._cancel.set()
            self._state["status"] = "canceling"
            self._state["message"] = "Stopping the setup…"
            self._save()
        return self.status()

    # ---- worker --------------------------------------------------------

    def _run_thread(self, options: dict[str, Any]) -> None:
        with power.keep_awake(power.SETUP_REASON):
            try:
                self._run(options)
            finally:
                with self._lock:
                    if self._thread is threading.current_thread():
                        self._thread = None
                self._release_setup_gate()

    def _run(self, options: dict[str, Any]) -> None:
        macos_version = options["macos_version"]
        disk_gb = options["disk_gb"]
        force = options["force"]
        try:
            self._check_cancel()
            self._log(f"Starting VM setup for {self._state['macos_label']} with a {disk_gb} GB disk.")
            self._set_step("qemu", "active", "Checking for QEMU…", progress=None)
            qemu_info = self._ensure_qemu(force)
            self._set_step("qemu", "done", qemu_info["message"], detail=qemu_info["qemu_dir"], progress=None)
            self._log(qemu_info["message"])
            self._check_cancel()

            self._set_step("opencore", "active", "Preparing the OpenCore boot disk…", progress=None)
            opencore_info = self._ensure_opencore(force)
            self._set_step("opencore", "done", opencore_info["message"], detail=opencore_info["image"], progress=None)
            self._log(opencore_info["message"])
            self._check_cancel()

            self._set_step("recovery", "active", "Contacting Apple's recovery server…", progress=None)
            recovery_info = self._ensure_recovery(macos_version, force, qemu_info)
            self._set_step("recovery", "done", recovery_info["message"], detail=recovery_info["installer_image"], progress=None)
            self._log(recovery_info["message"])
            self._check_cancel()

            self._set_step("disk", "active", "Creating the macOS disk…", progress=None)
            disk_info = self._ensure_disk(disk_gb, force, qemu_info)
            self._set_step("disk", "done", disk_info["message"], detail=disk_info["disk_image"], progress=None)
            self._log(disk_info["message"])
            self._check_cancel()

            self._set_step("configure", "active", "Saving VM settings…", progress=None)
            configure_info = self._configure(qemu_info, opencore_info, recovery_info, disk_info, macos_version, force)
            self._set_step("configure", "done", configure_info["message"], progress=None)
            self._log(configure_info["message"])

            with self._lock:
                self._state.update(
                    {
                        "status": "done",
                        "current_step": None,
                        "message": "Your macOS VM is ready. Click Start VM, then connect to the display.",
                        "finished_at": now_iso(),
                        "error": None,
                    }
                )
                self._save()
        except SetupCanceled:
            self._finish_canceled()
        except AppError as exc:
            self._finish_error(exc.code, exc.message, exc.detail)
        except Exception as exc:  # keep the UI usable even on unexpected errors
            self._log("Unexpected setup error: " + truncate(traceback.format_exc(), 1200))
            self._finish_error("internal_error", f"MacRunner hit an unexpected problem during VM setup: {truncate(str(exc), 240)}")

    def _finish_canceled(self) -> None:
        with self._lock:
            for step in self._state["steps"]:
                if step["status"] == "active":
                    step["status"] = "canceled"
                    step["message"] = "Canceled."
                    step["progress"] = None
            self._state.update(
                {
                    "status": "canceled",
                    "current_step": None,
                    "message": "VM setup was canceled. Click Prepare macOS VM to continue; finished downloads are reused.",
                    "finished_at": now_iso(),
                    "error": None,
                }
            )
            self._save()
        self._log("VM setup canceled.")

    def _finish_error(self, code: str, message: str, detail: str = "") -> None:
        with self._lock:
            step_id = self._state.get("current_step") or ""
            for step in self._state["steps"]:
                if step["status"] == "active":
                    step["status"] = "error"
                    step["message"] = message
                    step["progress"] = None
            self._state.update(
                {
                    "status": "error",
                    "current_step": None,
                    "message": message,
                    "finished_at": now_iso(),
                    "error": {"code": code, "message": message, "step": step_id, "detail": detail},
                }
            )
            self._save()
        self._log("Setup failed: " + message)

    # ---- network helpers -----------------------------------------------

    def _network_config(self) -> dict[str, Any]:
        try:
            network = self.config_store.load().get("network")
            return network if isinstance(network, dict) else {}
        except Exception:
            return {}

    def _url_opener(self) -> Callable[..., Any]:
        network = self._network_config()

        def open_url(request: Any, timeout: float = 30.0) -> Any:
            return open_url_with_network(request, network=network, timeout=timeout)

        return open_url

    def _network_error_hint(self) -> str:
        if str(self._network_config().get("proxy_url") or "").strip():
            return " Check the proxy settings in Runtime settings."
        return ""

    # ---- download helpers ---------------------------------------------

    @staticmethod
    def _hash_matches(path: Path, *, sha256: str = "", sha512: str = "") -> bool:
        try:
            if not path.is_file():
                return False
            if sha256:
                return _hash_file(path, "sha256").lower() == sha256.lower()
            if sha512:
                return _hash_file(path, "sha512").lower() == sha512.lower()
        except OSError:
            return False
        return True

    def _download_file(
        self,
        url: str,
        dest: Path,
        *,
        label: str,
        sha256: str = "",
        sha512: str = "",
        progress: Callable[[int, int], None] | None = None,
    ) -> bool:
        """Download url to dest and verify it. Returns True if an existing file was reused."""
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        if self._hash_matches(dest, sha256=sha256, sha512=sha512):
            return True
        if dest.exists():
            try:
                dest.unlink()
            except OSError as exc:
                raise VmProvisionError(f"MacRunner could not replace {dest.name}: {exc}") from None
        part = dest.with_name(dest.name + ".part")
        attempt = 0
        while True:
            attempt += 1
            self._check_cancel()
            existing = part.stat().st_size if part.is_file() else 0
            headers = {"User-Agent": f"MacRunner/{__version__}", "Accept": "*/*"}
            if existing:
                headers["Range"] = f"bytes={existing}-"
            request = urllib.request.Request(url, headers=headers)
            try:
                response = self._url_opener()(request, timeout=45)
            except urllib.error.HTTPError as exc:
                if exc.code == 416 and existing:
                    try:
                        part.unlink(missing_ok=True)
                    except OSError:
                        pass
                    continue
                raise VmProvisionError(f"Could not download {label}: the server answered HTTP {exc.code}. Try again later.{self._network_error_hint()}") from None
            except Exception as exc:
                reason = getattr(exc, "reason", exc)
                raise VmProvisionError(f"Could not download {label}. Check your Internet connection and try again. ({truncate(str(reason), 140)}){self._network_error_hint()}") from None
            try:
                status = getattr(response, "status", 200) or 200
                append = bool(existing and status == 206)
                length_header = response.headers.get("Content-Length")
                try:
                    content_length = int(length_header) if length_header else 0
                except (TypeError, ValueError):
                    content_length = 0
                total = (existing + content_length) if append else content_length
                done = existing if append else 0
                mode = "ab" if append else "wb"
                if progress is not None:
                    progress(done, total)
                with part.open(mode) as handle:
                    while True:
                        self._check_cancel()
                        try:
                            block = response.read(512 * 1024)
                        except Exception as exc:
                            reason = getattr(exc, "reason", exc)
                            raise VmProvisionError(f"The download of {label} was interrupted. ({truncate(str(reason), 140)}) Click Prepare macOS VM to continue.{self._network_error_hint()}") from None
                        if not block:
                            break
                        handle.write(block)
                        done += len(block)
                        if progress is not None:
                            progress(done, total)
                    handle.flush()
                    try:
                        os.fsync(handle.fileno())
                    except OSError:
                        pass
            finally:
                close = getattr(response, "close", None)
                if callable(close):
                    try:
                        close()
                    except Exception:
                        pass
            self._check_cancel()
            size = part.stat().st_size if part.is_file() else 0
            if total and size != total:
                raise VmProvisionError(f"The download of {label} ended early ({format_bytes(size)} of {format_bytes(total)}). Click Prepare macOS VM to continue.")
            valid = self._hash_matches(part, sha256=sha256, sha512=sha512)
            if not valid:
                try:
                    part.unlink(missing_ok=True)
                except OSError:
                    pass
                raise VmProvisionError(f"The downloaded {label} failed its integrity check. Try again, or download it manually if the problem repeats.")
            os.replace(part, dest)
            if progress is not None:
                progress(size, size)
            return False

    # ---- step: QEMU ----------------------------------------------------

    def _qemu_ready(self, folder: Path, exe: str | None = None) -> bool:
        exe_path = Path(exe) if exe else folder / _qemu_image_name()
        return exe_path.is_file() and (folder / "share" / "edk2-x86_64-code.fd").is_file() and bool(find_qemu_img(exe_path))

    def _managed_qemu_info(self, package: str, message: str, *, version: str | None = None) -> dict[str, Any]:
        qemu_path = str(self.qemu_dir / _qemu_image_name())
        info: dict[str, Any] = {
            "qemu_dir": str(self.qemu_dir),
            "qemu_path": qemu_path,
            "qemu_img": find_qemu_img(qemu_path) or "",
            "package": package,
            "message": message,
        }
        if version is not None:
            info["version"] = version
        return info

    def _external_qemu(self) -> dict[str, Any] | None:
        """Find a usable QEMU that is already installed on this PC."""
        configured = ""
        try:
            configured = str(self.config_store.load()["runtime"]["qemu"].get("qemu_dir") or "")
        except Exception:
            configured = ""
        searches: list[str | None] = []
        if configured:
            searches.append(configured)
        searches.append(None)
        for search in searches:
            exe = find_qemu(search)
            if not exe:
                continue
            base = Path(exe).parent
            try:
                if base.resolve() == self.qemu_dir.resolve():
                    continue
            except OSError:
                pass
            if not self._qemu_ready(base, exe):
                continue
            image_tool = find_qemu_img(exe)
            return {
                "qemu_dir": str(base),
                "qemu_path": str(exe),
                "qemu_img": image_tool or "",
                "package": "detected",
                "message": f"Using the QEMU that is already installed on this PC ({base}).",
            }
        return None

    def _is_managed_7zip(self, path: str) -> bool:
        try:
            return Path(path).resolve().parent == managed_7zip_dir(self.data_dir).resolve()
        except OSError:
            return False

    def _ensure_7zip(self) -> str:
        sevenzip = find_7zip(self.data_dir)
        if sevenzip:
            if is_windows() and self._is_managed_7zip(sevenzip):
                try:
                    self._run_tool([sevenzip, "i"], label="The managed 7-Zip copy could not start", timeout=30.0)
                except VmProvisionError:
                    self._log("The managed 7-Zip copy could not start. Downloading a fresh copy.")
                    return self._install_7zip()
            return sevenzip
        if not is_windows():
            raise VmProvisionError(
                "7-Zip is needed to unpack QEMU. Install 7-Zip, then click Prepare macOS VM again.",
                code="sevenzip_missing",
            )
        return self._install_7zip()

    def _install_7zip(self) -> str:
        release = SEVENZIP_RELEASE
        label = str(release["label"])
        self._log("7-Zip was not found. Downloading a checked copy into MacRunner's tools folder.")
        msi_path = self.cache_dir / release["filename"]
        self._set_step("qemu", "active", f"Downloading {label}…", progress=None)

        def on_progress(done: int, total: int) -> None:
            self._set_step(
                "qemu",
                "active",
                f"Downloading {label}… {format_bytes(done)}" + (f" of {format_bytes(total)}" if total else ""),
                progress={"done": done, "total": total or int(release.get("size") or 0), "unit": "bytes"},
            )

        urls = [str(release.get("url") or ""), str(release.get("fallback_url") or "")]
        urls = [url for url in urls if url]
        last_error: VmProvisionError | None = None
        for index, url in enumerate(urls):
            if index:
                self._log("The first 7-Zip download source failed. Trying the second source.")
            try:
                self._download_file(url, msi_path, label=label, sha256=str(release["sha256"]), progress=on_progress)
                last_error = None
                break
            except VmProvisionError as exc:
                last_error = exc
                if index + 1 < len(urls):
                    try:
                        msi_path.with_name(msi_path.name + ".part").unlink(missing_ok=True)
                    except OSError:
                        pass
        if last_error is not None:
            raise last_error
        if not msi_path.is_file():
            raise VmProvisionError(f"MacRunner could not download {label}. Try again later.", code="sevenzip_download_failed")

        self._check_cancel()
        self._set_step("qemu", "active", f"Unpacking {label}…", progress=None)
        self.tools_dir.mkdir(parents=True, exist_ok=True)
        final_dir = managed_7zip_dir(self.data_dir)
        extract_dir = self.tools_dir / "7zip-extract"
        staging = self.tools_dir / "7zip.new"
        backup = self.tools_dir / "7zip.old"
        for stale in (extract_dir, staging):
            if stale.exists():
                shutil.rmtree(stale, ignore_errors=True)
        extract_dir.mkdir(parents=True, exist_ok=True)
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        msiexec = Path(system_root) / "System32" / "msiexec.exe"
        command = f'"{msiexec}" /a "{msi_path.resolve()}" /qn /norestart TARGETDIR="{extract_dir.resolve()}"'
        try:
            self._run_tool(command, label="Windows Installer could not unpack 7-Zip", timeout=300.0)
            self._check_cancel()
            candidates = [path for path in extract_dir.rglob("7z.exe") if path.is_file()]
            if not candidates:
                raise VmProvisionError(
                    "The downloaded 7-Zip package did not contain 7z.exe. Try setup again.",
                    code="sevenzip_extract_failed",
                )
            candidates.sort(key=lambda path: (len(path.relative_to(extract_dir).parts), str(path).lower()))
            source_dir = candidates[0].parent
            if not (source_dir / "7z.dll").is_file():
                raise VmProvisionError(
                    "The downloaded 7-Zip package did not contain 7z.dll. Try setup again.",
                    code="sevenzip_extract_failed",
                )
            staging.mkdir(parents=True, exist_ok=True)
            for filename in ("7z.exe", "7z.dll", "License.txt", "readme.txt"):
                source = source_dir / filename
                if source.is_file():
                    shutil.copy2(source, staging / filename)
            if not (staging / "7z.exe").is_file() or not (staging / "7z.dll").is_file():
                raise VmProvisionError(
                    "The downloaded 7-Zip package did not contain the files MacRunner needs. Try setup again.",
                    code="sevenzip_extract_failed",
                )
            self._run_tool([str(staging / "7z.exe"), "i"], label="The downloaded 7-Zip could not start", timeout=60.0)
            self._check_cancel()
            if final_dir.exists():
                if backup.exists():
                    shutil.rmtree(backup, ignore_errors=True)
                try:
                    os.replace(final_dir, backup)
                except OSError as exc:
                    raise VmProvisionError(f"MacRunner could not replace its 7-Zip copy. ({exc})") from None
            try:
                os.replace(staging, final_dir)
            except OSError as exc:
                if backup.exists() and not final_dir.exists():
                    try:
                        os.replace(backup, final_dir)
                    except OSError:
                        pass
                raise VmProvisionError(f"MacRunner could not put 7-Zip in its tools folder. ({exc})") from None
            if backup.exists():
                shutil.rmtree(backup, ignore_errors=True)
        finally:
            for stale in (extract_dir, staging):
                if stale.exists():
                    shutil.rmtree(stale, ignore_errors=True)
        try:
            msi_path.unlink(missing_ok=True)
        except OSError:
            pass
        sevenzip = str(final_dir / "7z.exe")
        self._log(f"{label} is ready at {sevenzip}.")
        return sevenzip

    def _ensure_qemu(self, force: bool) -> dict[str, Any]:
        if not force:
            if self._qemu_ready(self.qemu_dir):
                if is_windows():
                    self._ensure_7zip()
                return self._managed_qemu_info("existing", "Using the QEMU copy that MacRunner already prepared.")
            detected = self._external_qemu()
            if detected is not None:
                if is_windows():
                    self._ensure_7zip()
                self._log(detected["message"])
                return detected
        sevenzip = self._ensure_7zip()
        release = resolve_qemu_release(opener=self._url_opener())
        filename = release["filename"]
        self._log(f"QEMU download: {release['label']}.")
        setup_path = self.cache_dir / filename

        def on_progress(done: int, total: int) -> None:
            self._set_step(
                "qemu",
                "active",
                f"Downloading {release['label']}… {format_bytes(done)}" + (f" of {format_bytes(total)}" if total else ""),
                progress={"done": done, "total": total or int(release.get("size") or 0), "unit": "bytes"},
            )

        self._download_file(release["url"], setup_path, label=release["label"], sha512=release["sha512"], progress=on_progress)

        self._check_cancel()
        self._set_step("qemu", "active", f"Unpacking {release['label']}…", progress=None)
        self.tools_dir.mkdir(parents=True, exist_ok=True)
        staging = self.tools_dir / "qemu.new"
        backup = self.tools_dir / "qemu.old"
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
        staging.mkdir(parents=True, exist_ok=True)
        cmd = [sevenzip, "x", "-y", f"-o{staging}", str(setup_path), *QEMU_EXTRACT_PATTERNS]
        try:
            self._run_tool(cmd, label="7-Zip could not unpack QEMU")
            if not self._qemu_ready(staging):
                raise VmProvisionError("The QEMU package did not contain the files MacRunner needs. The download may be damaged; try again.", code="qemu_extract_failed")
            self._check_cancel()
            if self.qemu_dir.exists():
                if backup.exists():
                    shutil.rmtree(backup, ignore_errors=True)
                try:
                    os.replace(self.qemu_dir, backup)
                except OSError as exc:
                    raise VmProvisionError(f"MacRunner could not replace its QEMU copy. Close the running VM and any program using QEMU, then try again. ({exc})") from None
            try:
                os.replace(staging, self.qemu_dir)
            except OSError as exc:
                if backup.exists() and not self.qemu_dir.exists():
                    try:
                        os.replace(backup, self.qemu_dir)
                    except OSError:
                        pass
                raise VmProvisionError(f"MacRunner could not put the new QEMU copy in place. Close the running VM and try again. ({exc})") from None
            if backup.exists():
                shutil.rmtree(backup, ignore_errors=True)
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
        try:
            setup_path.unlink(missing_ok=True)
        except OSError:
            pass
        return self._managed_qemu_info(filename, f"{release['label']} is ready.", version=filename)

    # ---- step: OpenCore -------------------------------------------------

    def _ensure_artifacts(self) -> dict[str, Path]:
        paths: dict[str, Path] = {}
        total_count = len(ARTIFACTS)
        for index, artifact in enumerate(ARTIFACTS):
            self._check_cancel()
            dest = self.cache_dir / artifact["filename"]
            prefix = f"Downloading {artifact['label']} ({index + 1} of {total_count})"

            def on_progress(done: int, total: int, label: str = artifact["label"], head: str = prefix) -> None:
                self._set_step(
                    "opencore",
                    "active",
                    f"{head}… {format_bytes(done)}" + (f" of {format_bytes(total)}" if total else ""),
                    progress={"done": done, "total": total, "unit": "bytes"},
                )

            reused = self._download_file(artifact["url"], dest, label=artifact["label"], sha256=artifact["sha256"], progress=on_progress)
            if reused:
                self._log(f"Using the cached {artifact['label']} download.")
            paths[artifact["filename"]] = dest
        return paths

    def _ensure_opencore(self, force: bool) -> dict[str, Any]:
        image_path = self.vm_dir / "OpenCore.img"
        folder = self.vm_dir / "OpenCore"
        config_path = folder / "EFI" / "OC" / "config.plist"
        if not force and image_path.is_file() and config_path.is_file():
            return {"image": str(image_path), "folder": str(folder), "version": OPENCORE_VERSION, "message": f"Using the existing OpenCore {OPENCORE_VERSION} boot disk."}
        self._set_step("opencore", "active", "Downloading OpenCore and its drivers…", progress=None)
        artifacts = self._ensure_artifacts()
        kext_zips = {
            "Lilu.kext": artifacts["Lilu-1.7.2-RELEASE.zip"],
            "VirtualSMC.kext": artifacts["VirtualSMC-1.3.8-RELEASE.zip"],
            "WhateverGreen.kext": artifacts["WhateverGreen-1.7.1-RELEASE.zip"],
        }
        self._check_cancel()
        self._set_step("opencore", "active", "Building the OpenCore boot disk…", progress=None)
        self.vm_dir.mkdir(parents=True, exist_ok=True)
        staging_folder = self.vm_dir / "OpenCore.new"
        staging_image = self.vm_dir / "OpenCore.img.new"
        if staging_folder.exists():
            shutil.rmtree(staging_folder, ignore_errors=True)
        try:
            staging_image.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            details = build_opencore_image(staging_image, staging_folder, artifacts["OpenCore-1.0.8-RELEASE.zip"], kext_zips)
            self._check_cancel()
            if config_path.exists():
                backup = self.vm_dir / "OpenCore.old"
                if backup.exists():
                    shutil.rmtree(backup, ignore_errors=True)
                try:
                    os.replace(folder, backup)
                except OSError:
                    pass
                try:
                    os.replace(staging_folder, folder)
                except OSError as exc:
                    raise VmProvisionError(f"MacRunner could not replace the OpenCore folder. Close programs using it and try again. ({exc})") from None
                shutil.rmtree(backup, ignore_errors=True)
            else:
                if folder.exists():
                    shutil.rmtree(folder, ignore_errors=True)
                os.replace(staging_folder, folder)
            os.replace(staging_image, image_path)
        finally:
            if staging_folder.exists():
                shutil.rmtree(staging_folder, ignore_errors=True)
            try:
                staging_image.unlink(missing_ok=True)
            except OSError:
                pass
        return {
            "image": str(image_path),
            "folder": str(folder),
            "config": str(config_path),
            "version": OPENCORE_VERSION,
            "kexts": details.get("kexts", []),
            "message": f"OpenCore {OPENCORE_VERSION} with Lilu, VirtualSMC, and WhateverGreen is ready.",
        }

    # ---- step: recovery image ------------------------------------------

    def _ensure_recovery(self, macos_version: str, force: bool, qemu_info: dict[str, Any]) -> dict[str, Any]:
        info = MACOS_VERSIONS[macos_version]
        dmg_path = self.vm_dir / "BaseSystem.dmg"
        part_path = dmg_path.with_name(dmg_path.name + ".part")
        chunklist_path = self.vm_dir / "BaseSystem.chunklist"
        image_path = self.vm_dir / "BaseSystem.img"
        meta_path = self.vm_dir / "recovery.json"
        self.vm_dir.mkdir(parents=True, exist_ok=True)
        meta = read_json(meta_path, {})
        if not isinstance(meta, dict):
            meta = {}

        # The working BaseSystem.img and recovery.json stay in place until a
        # new recovery image has been converted. Download state for the next
        # installer lives in recovery_pending.json so a failed or canceled
        # switch never removes the installer that still works.
        pending_path = self.vm_dir / "recovery_pending.json"
        if force:
            try:
                part_path.unlink(missing_ok=True)
            except OSError:
                pass
        pending = read_json(pending_path, {})
        if not isinstance(pending, dict) or pending.get("macos_version") != macos_version:
            pending = {}
        stored_version = meta.get("macos_version")
        if not force and image_path.is_file() and image_path.stat().st_size > 1024 * 1024 and meta.get("installer_ready") and stored_version == macos_version:
            try:
                part_path.unlink(missing_ok=True)
            except OSError:
                pass
            return {
                "installer_image": str(image_path),
                "product": meta.get("product", ""),
                "bytes": image_path.stat().st_size,
                "reused": True,
                "message": f"Using the existing {meta.get('label') or self._state['macos_label']} recovery image.",
            }
        if not force and stored_version and stored_version != macos_version and image_path.is_file() and meta.get("installer_ready"):
            self._log("Switching macOS version; the current recovery installer stays in place until the new one is ready.")

        product = str(pending.get("product") or "")
        dmg_sha256 = str(pending.get("dmg_sha256") or "")
        reusing_dmg = bool(
            not force
            and pending
            and pending.get("verified")
            and dmg_path.is_file()
            and chunklist_path.is_file()
        )
        if not reusing_dmg:
            for path in (dmg_path, chunklist_path, pending_path):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
            pending = {}
            product = ""
            dmg_sha256 = ""
        if reusing_dmg:
            self._log("Using the macOS recovery download that was already verified.")
            self._set_step("recovery", "active", "Checking the existing macOS recovery download…", progress=None)
        else:
            self._set_step("recovery", "active", "Contacting Apple's recovery server…", progress=None)

            def on_recovery(stage: str, done: int, total: int) -> None:
                if stage == "chunklist":
                    self._set_step("recovery", "active", "Downloading Apple's recovery chunk list…", progress=None)
                else:
                    total_hint = total or 0
                    self._set_step(
                        "recovery",
                        "active",
                        f"Downloading the macOS recovery image… {format_bytes(done)}" + (f" of {format_bytes(total_hint)}" if total_hint else ""),
                        progress={"done": done, "total": total_hint, "unit": "bytes"},
                    )

            try:
                result = fetch_recovery_image(
                    dmg_path,
                    info["board"],
                    "00000000000000000",
                    info["os_type"],
                    progress=on_recovery,
                    cancel_event=self._cancel,
                    opener=self._url_opener(),
                )
            except RecoveryError as exc:
                if self._cancel.is_set():
                    raise SetupCanceled() from None
                raise VmProvisionError(exc.message + self._network_error_hint(), code=exc.code) from None
            product = str(result.get("product") or "")
            dmg_sha256 = str(result.get("sha256") or "")
            pending = {
                "macos_version": macos_version,
                "label": f"{info['label']} ({info['version']})",
                "product": product,
                "bytes": int(result.get("bytes") or dmg_path.stat().st_size),
                "dmg_sha256": dmg_sha256,
                "verified": True,
                "downloaded_at": now_iso(),
                "installer_ready": False,
            }
            try:
                atomic_write_json(pending_path, pending)
            except OSError:
                pass
            self._log(f"Downloaded and verified Apple recovery product {product} ({format_bytes(pending['bytes'])}).")

        self._check_cancel()
        qemu_img = qemu_info.get("qemu_img") or find_qemu_img(qemu_info.get("qemu_path"))
        if not qemu_img:
            raise VmProvisionError("qemu-img was not found next to qemu-system-x86_64. Run the setup again so MacRunner can unpack QEMU.", code="qemu_img_missing")
        self._set_step("recovery", "active", "Converting the macOS recovery image for QEMU (this can take a few minutes)…", progress=None)
        staging = self.vm_dir / "BaseSystem.img.new"
        try:
            staging.unlink(missing_ok=True)
        except OSError:
            pass
        try:
            self._run_tool([qemu_img, "convert", "-f", "dmg", "-O", "raw", str(dmg_path), str(staging)], label="qemu-img could not convert the macOS recovery image", timeout=2400)
            self._check_cancel()
            if not staging.is_file() or staging.stat().st_size < 64 * 1024 * 1024:
                raise VmProvisionError("The converted macOS recovery image is missing or too small. Try the setup again, or choose a different macOS version.", code="recovery_convert_failed")
            os.replace(staging, image_path)
        finally:
            try:
                staging.unlink(missing_ok=True)
            except OSError:
                pass
        final_meta = dict(pending)
        final_meta.update({"installer_ready": True, "installer_bytes": image_path.stat().st_size, "converted_at": now_iso()})
        try:
            atomic_write_json(meta_path, final_meta)
        except OSError as exc:
            raise VmProvisionError(f"MacRunner could not save the recovery image details: {exc}", code="recovery_meta_failed") from None
        for path in (dmg_path, chunklist_path, pending_path, part_path):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
        product_text = f"Apple recovery product {product}, " if product else ""
        return {
            "installer_image": str(image_path),
            "product": product,
            "bytes": image_path.stat().st_size,
            "reused": False,
            "message": f"{self._state['macos_label']} recovery image is ready ({product_text}{format_bytes(image_path.stat().st_size)}).",
        }

    # ---- step: disk -----------------------------------------------------

    def _ensure_disk(self, disk_gb: int, force: bool, qemu_info: dict[str, Any]) -> dict[str, Any]:
        disk_path = self.vm_dir / "macOS.qcow2"
        self.vm_dir.mkdir(parents=True, exist_ok=True)
        if disk_path.is_file() and disk_path.stat().st_size > 0:
            try:
                with disk_path.open("rb") as handle:
                    magic = handle.read(4)
            except OSError as exc:
                raise VmProvisionError(f"MacRunner could not read the existing macOS disk: {exc}", code="disk_missing") from None
            if magic != b"QFI\xfb":
                raise VmProvisionError(
                    f"{disk_path} already exists but is not a qcow2 disk. MacRunner will not delete it. Move or rename that file, then run the setup again.",
                    code="disk_invalid",
                )
            note = "Existing macOS disk kept" + (" (Force did not erase it)." if force else ".")
            return {"disk_image": str(disk_path), "disk_gb": disk_gb, "created": False, "message": note}
        qemu_img = qemu_info.get("qemu_img") or find_qemu_img(qemu_info.get("qemu_path"))
        if not qemu_img:
            raise VmProvisionError("qemu-img was not found next to qemu-system-x86_64. Run the setup again so MacRunner can unpack QEMU.", code="qemu_img_missing")
        staging = self.vm_dir / "macOS.qcow2.new"
        try:
            staging.unlink(missing_ok=True)
        except OSError:
            pass
        self._run_tool([qemu_img, "create", "-f", "qcow2", str(staging), f"{disk_gb}G"], label="qemu-img could not create the macOS disk", timeout=300)
        self._check_cancel()
        try:
            with staging.open("rb") as handle:
                magic = handle.read(4)
        except OSError as exc:
            raise VmProvisionError(f"MacRunner could not read the new macOS disk: {exc}", code="disk_missing") from None
        if magic != b"QFI\xfb":
            try:
                staging.unlink(missing_ok=True)
            except OSError:
                pass
            raise VmProvisionError("qemu-img did not create a valid qcow2 disk. Try the setup again.", code="disk_failed")
        os.replace(staging, disk_path)
        return {"disk_image": str(disk_path), "disk_gb": disk_gb, "created": True, "message": f"Created a {disk_gb} GB macOS disk."}

    # ---- step: configure ------------------------------------------------

    def _configure(
        self,
        qemu_info: dict[str, Any],
        opencore_info: dict[str, Any],
        recovery_info: dict[str, Any],
        disk_info: dict[str, Any],
        macos_version: str,
        force: bool,
    ) -> dict[str, Any]:
        qemu_dir = Path(qemu_info["qemu_dir"])
        ovmf_code = qemu_dir / "share" / "edk2-x86_64-code.fd"
        if not ovmf_code.is_file():
            raise VmProvisionError("The OVMF firmware file is missing from the QEMU folder. Run the setup again so MacRunner can unpack QEMU.", code="ovmf_missing")
        ovmf_vars = self.vm_dir / "OVMF_VARS.fd"
        if force or not ovmf_vars.is_file():
            ovmf_vars.write_bytes(build_ovmf_vars())
        current = self.config_store.load()
        runtime = copy.deepcopy(current["runtime"])
        qemu_cfg = runtime["qemu"]
        runtime["mode"] = "qemu"
        os_configured = bool(qemu_cfg.get("osk"))
        if not os_configured:
            qemu_cfg["osk"] = DEFAULT_OSK
        if not qemu_cfg.get("cpu_model") or "Penryn" in str(qemu_cfg.get("cpu_model")):
            qemu_cfg["cpu_model"] = DEFAULT_CPU_MODEL
        accelerator = qemu_cfg.get("accelerator") or "whpx"
        qemu_cfg.update(
            {
                "qemu_dir": str(qemu_dir),
                "accelerator": accelerator,
                "disk_image": disk_info["disk_image"],
                "disk_format": "qcow2",
                "opencore_image": opencore_info["image"],
                "ovmf_code": str(ovmf_code),
                "ovmf_vars": str(ovmf_vars),
                "installer_image": recovery_info["installer_image"],
                "vm_macos_version": macos_version,
            }
        )
        try:
            self.config_store.update({"runtime": runtime})
        except ConfigError as exc:
            raise VmProvisionError(f"MacRunner could not save the VM settings: {exc.message}", code="config_failed") from None
        except OSError as exc:
            raise VmProvisionError(f"MacRunner could not save the VM settings: {exc}", code="config_failed") from None
        message = "VM settings saved. " + ("A default Apple OSK was configured; replace it in Runtime settings if you have your own." if not os_configured else "Your existing Apple OSK was kept.")
        return {"message": message}

    # ---- subprocess helper ---------------------------------------------

    def _run_tool(self, cmd: list[str] | str, *, label: str, timeout: float = 600.0) -> str:
        self._check_cancel()
        kwargs: dict[str, Any] = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.STDOUT}
        if is_windows():
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            proc = subprocess.Popen(cmd, **kwargs)
        except FileNotFoundError:
            raise VmProvisionError(f"{label}: the program file was not found.", code="tool_missing") from None
        except OSError as exc:
            raise VmProvisionError(f"{label}: {exc}", code="tool_failed") from None
        output_chunks: list[bytes] = []

        def read_output() -> None:
            try:
                if proc.stdout is not None:
                    output_chunks.append(proc.stdout.read())
            except Exception:
                pass

        reader = threading.Thread(target=read_output, name="macrunner-tool-output", daemon=True)
        reader.start()
        deadline = time.monotonic() + timeout
        canceled = False
        timed_out = False
        try:
            while proc.poll() is None:
                if self._cancel.is_set():
                    proc.kill()
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        pass
                    canceled = True
                    break
                if time.monotonic() > deadline:
                    proc.kill()
                    try:
                        proc.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        pass
                    timed_out = True
                    break
                time.sleep(0.1)
            if not canceled and not timed_out:
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    pass
            reader.join(timeout=5)
        finally:
            if proc.stdout is not None:
                try:
                    proc.stdout.close()
                except Exception:
                    pass
        if canceled:
            raise SetupCanceled()
        if timed_out:
            raise VmProvisionError(f"{label}: the action took too long and was stopped.", code="tool_timeout")
        output = output_chunks[0] if output_chunks else b""
        text = output.decode("utf-8", "replace") if isinstance(output, bytes) else str(output)
        text = text.replace("\r\n", "\n")
        if proc.returncode != 0:
            detail = truncate("\n".join(text.strip().splitlines()[-6:]), 500)
            raise VmProvisionError(f"{label}. {detail}" if detail else f"{label}.", code="tool_failed", detail=detail)
        return text
