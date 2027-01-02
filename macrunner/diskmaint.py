"""Disk maintenance for the managed local macOS VM disk (check, compact, resize)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from .config import ConfigStore
from .qemu import QemuManager, resolve_vm_files
from .util import AppError, disk_free_bytes, format_bytes, truncate

MIN_DISK_GB = 32
MAX_DISK_GB = 1024
GB_BYTES = 1024 ** 3
INFO_TIMEOUT = 30
CHECK_TIMEOUT = 1800
COMPACT_TIMEOUT = 3600
RESIZE_TIMEOUT = 600
COMPACT_FREE_MARGIN = 512 * 1024 * 1024
QEMU_IMG_NAMES = ("qemu-img.exe", "qemu-img")


class DiskError(AppError):
    code = "disk_error"
    status = 409


def _creation_flags() -> int:
    return getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _combined_output(result: Any) -> str:
    stdout = result.stdout if isinstance(result.stdout, str) else ""
    stderr = result.stderr if isinstance(result.stderr, str) else ""
    text = "\n".join(part.strip() for part in (stdout, stderr) if part and part.strip())
    return truncate(text, 1600)


class DiskManager:
    """Check, compact, and grow the configured macOS disk with qemu-img.

    All mutating operations run only while the VM is stopped and hold the
    shared VM operation gate, so a start, backup, restore, or setup cannot
    touch the disk at the same time.
    """

    min_gb = MIN_DISK_GB
    max_gb = MAX_DISK_GB

    def __init__(self, data_dir: Path, config_store: ConfigStore, qemu: QemuManager, gate: Any = None):
        self.data_dir = Path(data_dir)
        self.config_store = config_store
        self.qemu = qemu
        self.gate = gate

    # ---- discovery and validation --------------------------------------

    def _qemu_img(self, q: dict[str, Any], qemu_path: str | Path | None) -> str | None:
        candidates: list[Path] = []
        if qemu_path:
            base = Path(qemu_path).parent
            candidates.extend(base / name for name in QEMU_IMG_NAMES)
        qemu_dir = q.get("qemu_dir") or ""
        if qemu_dir:
            raw = os.path.expandvars(os.path.expanduser(str(qemu_dir)))
            base = Path(raw)
            if base.is_dir():
                candidates.extend(base / name for name in QEMU_IMG_NAMES)
                for name in QEMU_IMG_NAMES:
                    try:
                        candidates.extend(sorted(base.rglob(name)))
                    except OSError:
                        pass
            elif base.is_file():
                candidates.extend(base.parent / name for name in QEMU_IMG_NAMES)
        managed = self.data_dir / "tools" / "qemu"
        if managed.is_dir():
            candidates.extend(managed / name for name in QEMU_IMG_NAMES)
            for name in QEMU_IMG_NAMES:
                try:
                    candidates.extend(sorted(managed.rglob(name)))
                except OSError:
                    pass
        seen: set[str] = set()
        for candidate in candidates:
            key = os.path.normcase(os.path.abspath(str(candidate)))
            if key in seen:
                continue
            seen.add(key)
            if candidate.is_file():
                return str(candidate)
        found = shutil.which("qemu-img")
        return str(found) if found else None

    def _context(self) -> dict[str, Any]:
        cfg = self.config_store.load()
        q = cfg["runtime"]["qemu"]
        files = resolve_vm_files(q, self.data_dir)
        qemu_img = self._qemu_img(q, files.get("qemu_path"))
        disk_path = files.get("disk_path")
        disk_exists = bool(disk_path and Path(disk_path).is_file())
        disk_format = str(q.get("disk_format") or "qcow2").lower()
        try:
            vm_running = bool(self.qemu.status(cfg).get("running"))
        except Exception:
            vm_running = False
        return {
            "cfg": cfg,
            "q": q,
            "disk_path": Path(disk_path) if disk_path else None,
            "disk_exists": disk_exists,
            "disk_format": disk_format,
            "qemu_img": qemu_img or "",
            "vm_running": vm_running,
        }

    def _status_reason(self, ctx: dict[str, Any]) -> str:
        if not ctx["q"]["disk_image"] or ctx["disk_path"] is None:
            return "No macOS disk is configured. Use Prepare macOS VM to create one."
        if not ctx["disk_exists"]:
            return "The macOS disk image was not found. Check the disk image path or run Prepare macOS VM again."
        if ctx["vm_running"]:
            return "Stop the macOS VM before checking, compacting, or resizing its disk."
        if not ctx["qemu_img"]:
            return "qemu-img was not found. Run Prepare macOS VM again to restore the QEMU tools."
        if ctx["disk_format"] != "qcow2":
            return "Check and compact need a qcow2 disk. Resize still works for raw disks."
        return ""

    def info(self) -> dict[str, Any]:
        ctx = self._context()
        disk_path: Path | None = ctx["disk_path"]
        actual_size = 0
        if ctx["disk_exists"] and disk_path is not None:
            try:
                actual_size = int(disk_path.stat().st_size)
            except OSError:
                actual_size = 0
        virtual_size = 0
        if ctx["disk_exists"] and ctx["qemu_img"] and disk_path is not None:
            virtual_size = self._query_virtual_size(ctx["qemu_img"], disk_path) or 0
        if not virtual_size:
            virtual_size = actual_size
        ready = bool(ctx["disk_exists"] and ctx["qemu_img"] and not ctx["vm_running"])
        can_qcow2 = ready and ctx["disk_format"] == "qcow2"
        can_resize = ready and ctx["disk_format"] in ("qcow2", "raw")
        return {
            "qemu_img": ctx["qemu_img"],
            "available": ready,
            "disk_format": ctx["disk_format"],
            "disk_path": str(disk_path) if disk_path is not None else "",
            "disk_exists": bool(ctx["disk_exists"]),
            "vm_running": bool(ctx["vm_running"]),
            "virtual_size_bytes": int(virtual_size),
            "actual_size_bytes": int(actual_size),
            "min_gb": self.min_gb,
            "max_gb": self.max_gb,
            "can_check": bool(can_qcow2),
            "can_compact": bool(can_qcow2),
            "can_resize": bool(can_resize),
            "reason": self._status_reason(ctx),
        }

    def _require_disk(self, ctx: dict[str, Any], *, need_qemu_img: bool = True) -> tuple[Path, str]:
        disk_path: Path | None = ctx["disk_path"]
        if not ctx["q"]["disk_image"] or disk_path is None:
            raise DiskError("No macOS disk is configured. Use Prepare macOS VM to create one.", code="disk_missing")
        if not ctx["disk_exists"] or not disk_path.is_file():
            raise DiskError(
                f"The macOS disk image was not found: {disk_path}. Check the disk image path or run Prepare macOS VM again.",
                code="disk_missing",
            )
        qemu_img = str(ctx["qemu_img"] or "")
        if need_qemu_img and not qemu_img:
            raise DiskError(
                "qemu-img was not found next to QEMU. Run Prepare macOS VM again to restore the QEMU tools.",
                code="qemu_img_missing",
            )
        return disk_path, qemu_img

    def _require_stopped(self, ctx: dict[str, Any], action: str) -> None:
        # Read status again after acquiring the gate so a start that just
        # finished cannot race with a disk change.
        if ctx["vm_running"] or bool(self.qemu.status(ctx["cfg"]).get("running")):
            raise DiskError(
                f"Stop the macOS VM before you {action} its disk. A running VM can damage the disk image.",
                code="vm_running",
            )

    @contextmanager
    def _locked(self, owner: str, action: str) -> Iterator[None]:
        if self.gate is None:
            yield
            return
        if not self.gate.acquire(owner):
            try:
                current = self.gate.owner() or ""
            except Exception:
                current = ""
            detail = f" ({current})" if current else ""
            raise DiskError(
                f"The VM is busy with another action{detail}. Wait for it to finish, then try to {action} the disk.",
                code="vm_busy",
                status=409,
            )
        try:
            yield
        finally:
            self.gate.release(owner)

    def _run(self, args: list[str], *, timeout: int, label: str) -> Any:
        try:
            return subprocess.run(
                args,
                capture_output=True,
                text=True,
                timeout=timeout,
                creationflags=_creation_flags(),
            )
        except subprocess.TimeoutExpired:
            raise DiskError(f"{label} timed out after {timeout} seconds.", code="disk_timeout") from None
        except OSError as exc:
            raise DiskError(f"{label} could not start qemu-img: {exc}", code="disk_error") from None

    def _query_virtual_size(self, qemu_img: str, disk_path: Path) -> int | None:
        try:
            result = self._run(
                [qemu_img, "info", "--output=json", str(disk_path)],
                timeout=INFO_TIMEOUT,
                label="Reading the disk image size",
            )
        except DiskError:
            return None
        if result.returncode != 0:
            return None
        try:
            data = json.loads(result.stdout or "")
            value = int(data.get("virtual-size") or 0)
        except (TypeError, ValueError, AttributeError):
            return None
        return value if value > 0 else None

    # ---- check ----------------------------------------------------------

    def check(self) -> dict[str, Any]:
        ctx = self._context()
        disk_path, qemu_img = self._require_disk(ctx)
        if ctx["disk_format"] != "qcow2":
            raise DiskError(
                "Disk check needs a qcow2 disk. Change Disk format to raw for a raw disk image, or use Prepare macOS VM.",
                code="disk_format",
            )
        self._require_stopped(ctx, "check")
        with self._locked("disk-check", "check"):
            self._require_stopped(ctx, "check")
            result = self._run(
                [qemu_img, "check", str(disk_path)],
                timeout=CHECK_TIMEOUT,
                label="Checking the macOS disk",
            )
            output = _combined_output(result)
            returncode = int(result.returncode)
            if returncode in (0, 2, 3):
                try:
                    actual_size = int(disk_path.stat().st_size)
                except OSError:
                    actual_size = 0
                return {
                    "ok": returncode == 0,
                    "output": output,
                    "disk_path": str(disk_path),
                    "actual_size_bytes": actual_size,
                }
            detail = f": {output}" if output else f" (exit code {returncode})"
            raise DiskError(f"qemu-img could not check the disk{detail}", code="check_failed")

    # ---- compact --------------------------------------------------------

    def compact(self) -> dict[str, Any]:
        ctx = self._context()
        disk_path, qemu_img = self._require_disk(ctx)
        if ctx["disk_format"] != "qcow2":
            raise DiskError(
                "Disk compact needs a qcow2 disk. A raw disk uses its full size and cannot be compacted.",
                code="disk_format",
            )
        self._require_stopped(ctx, "compact")
        with self._locked("disk-compact", "compact"):
            self._require_stopped(ctx, "compact")
            before_bytes = int(disk_path.stat().st_size)
            free = disk_free_bytes(disk_path.parent)
            required = before_bytes + COMPACT_FREE_MARGIN
            if free is None:
                raise DiskError(
                    "MacRunner could not check free space on the disk's drive before compacting.",
                    code="disk_space",
                )
            if free < required:
                raise DiskError(
                    f"Compacting needs at least {format_bytes(required)} of free space next to the disk. "
                    f"Only {format_bytes(free)} is free. Free some space or delete old backups, then try again.",
                    code="disk_space",
                )
            temp = disk_path.with_name(f"{disk_path.name}.compact-{uuid.uuid4().hex[:8]}")
            try:
                result = self._run(
                    [qemu_img, "convert", "-O", "qcow2", str(disk_path), str(temp)],
                    timeout=COMPACT_TIMEOUT,
                    label="Compacting the macOS disk",
                )
                output = _combined_output(result)
                if result.returncode != 0:
                    detail = f": {output}" if output else f" (exit code {result.returncode})"
                    raise DiskError(f"qemu-img could not compact the disk{detail}", code="compact_failed")
                if not temp.is_file():
                    raise DiskError("qemu-img finished without creating the compacted disk. The original disk was kept.", code="compact_failed")
                if temp.stat().st_size <= 0:
                    raise DiskError("The compacted disk is empty. The original disk was kept.", code="compact_failed")
                if self._query_virtual_size(qemu_img, temp) is None:
                    raise DiskError(
                        "The compacted disk did not pass its size check. The original disk was kept.",
                        code="compact_failed",
                    )
                try:
                    os.replace(temp, disk_path)
                except OSError as exc:
                    raise DiskError(
                        f"MacRunner could not replace the disk with the compacted copy: {exc}. The original disk was kept.",
                        code="compact_failed",
                    ) from None
                try:
                    after_bytes = int(disk_path.stat().st_size)
                except OSError:
                    after_bytes = 0
                return {
                    "ok": True,
                    "before_bytes": before_bytes,
                    "after_bytes": after_bytes,
                    "reclaimed_bytes": max(0, before_bytes - after_bytes),
                    "output": output,
                }
            finally:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass

    # ---- resize ---------------------------------------------------------

    def resize(self, size_gb: int) -> dict[str, Any]:
        if isinstance(size_gb, bool) or not isinstance(size_gb, int):
            raise DiskError("New disk size must be a whole number of GB.", code="invalid_size")
        if not self.min_gb <= size_gb <= self.max_gb:
            raise DiskError(
                f"Disk size must be between {self.min_gb} and {self.max_gb} GB.",
                code="invalid_size",
            )
        ctx = self._context()
        disk_path, qemu_img = self._require_disk(ctx)
        if ctx["disk_format"] not in ("qcow2", "raw"):
            raise DiskError("MacRunner cannot resize this disk format.", code="disk_format")
        self._require_stopped(ctx, "resize")
        with self._locked("disk-resize", "resize"):
            self._require_stopped(ctx, "resize")
            old_virtual = self._query_virtual_size(qemu_img, disk_path)
            if old_virtual is None:
                raise DiskError("MacRunner could not read the current disk size with qemu-img.", code="disk_info_failed")
            new_bytes = size_gb * GB_BYTES
            if new_bytes < old_virtual:
                raise DiskError(
                    "MacRunner cannot shrink a macOS disk. Choose a larger size.",
                    code="disk_shrink",
                )
            if new_bytes == old_virtual:
                raise DiskError(
                    f"The disk is already {size_gb} GB. Choose a larger size.",
                    code="disk_size_same",
                )
            result = self._run(
                [qemu_img, "resize", str(disk_path), f"{size_gb}G"],
                timeout=RESIZE_TIMEOUT,
                label="Resizing the macOS disk",
            )
            output = _combined_output(result)
            if result.returncode != 0:
                detail = f": {output}" if output else f" (exit code {result.returncode})"
                raise DiskError(f"qemu-img could not resize the disk{detail}", code="resize_failed")
            verified = self._query_virtual_size(qemu_img, disk_path)
            return {
                "ok": True,
                "old_virtual_size_bytes": int(old_virtual),
                "new_virtual_size_bytes": int(verified if verified is not None else new_bytes),
                "size_gb": size_gb,
                "verified": verified is not None,
                "output": output,
                "note": "The macOS partition may still need to be expanded in Disk Utility after the VM boots.",
            }
