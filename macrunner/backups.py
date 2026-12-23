"""Disk backup and restore for the managed macOS VM."""

from __future__ import annotations

import copy
import hashlib
import logging
import os
import re
import secrets
import shutil
import threading
import time
from pathlib import Path
from typing import Any, Callable

from . import power
from .config import ConfigStore, backup_limits
from .qemu import QemuManager, resolve_vm_files
from .util import AppError, atomic_write_json, disk_free_bytes, format_bytes, now_iso, read_json, truncate

LOG = logging.getLogger("macrunner.backups")
BACKUP_ID_RE = re.compile(r"[0-9]{8}-[0-9]{6}-[a-f0-9]{6}")
SHA256_RE = re.compile(r"[a-f0-9]{64}")
MAX_LABEL = 80
COPY_CHUNK = 4 * 1024 * 1024
FREE_SPACE_MARGIN = 16 * 1024 * 1024
STAGING_PREFIX = ".tmp-"
RESTORE_SUFFIX = ".restore"
ACTIVE_STATUSES = ("running", "canceling")


class BackupError(AppError):
    code = "vm_backup_error"
    status = 409


class _BackupCanceled(Exception):
    pass


def _file_sha256(
    path: Path,
    *,
    cancel: threading.Event | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> tuple[str, int]:
    digest = hashlib.sha256()
    try:
        total = path.stat().st_size
    except OSError:
        total = 0
    done = 0
    with path.open("rb") as reader:
        while True:
            if cancel is not None and cancel.is_set():
                raise _BackupCanceled()
            block = reader.read(COPY_CHUNK)
            if not block:
                break
            if cancel is not None and cancel.is_set():
                raise _BackupCanceled()
            digest.update(block)
            done += len(block)
            if progress is not None:
                progress(done, total)
    return digest.hexdigest(), done


def _clean_label(value: Any, default: str) -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        raise BackupError("Backup name must be text.", code="invalid_backup_label", status=400)
    if any(ord(ch) < 32 for ch in value):
        raise BackupError("Backup name contains an invalid character.", code="invalid_backup_label", status=400)
    label = value.strip()
    if len(label) > MAX_LABEL:
        raise BackupError(f"Backup name is too long (limit {MAX_LABEL} characters).", code="invalid_backup_label", status=400)
    return label or default


class VMBackupManager:
    def __init__(
        self,
        data_dir: Path,
        config_store: ConfigStore,
        qemu: QemuManager,
        provisioner: Any = None,
        gate: Any = None,
    ):
        self.data_dir = Path(data_dir)
        self.config_store = config_store
        self.qemu = qemu
        self.provisioner = provisioner
        self.gate = gate
        self.vm_dir = self.data_dir / "vm"
        self.backups_dir = self.vm_dir / "backups"
        self._op_lock = threading.Lock()
        self._state_lock = threading.RLock()
        self._cancel = threading.Event()
        self._operation: dict[str, Any] | None = None
        self._thread: threading.Thread | None = None

    # ---- helpers -------------------------------------------------------

    def is_busy(self) -> bool:
        return self._op_lock.locked()

    def operation(self) -> dict[str, Any] | None:
        with self._state_lock:
            return copy.deepcopy(self._operation) if self._operation is not None else None

    def snapshot(self) -> dict[str, Any]:
        """Return the backup list and operation state from one coherent point."""
        with self._state_lock:
            operation = copy.deepcopy(self._operation) if self._operation is not None else None
            items = self.list()
            storage = self._storage_summary(items)
        return {
            "backups": items,
            "total_bytes": storage["used_bytes"],
            "dir": str(self.backups_dir),
            "storage": storage,
            "operation": operation,
        }

    def operation_active(self) -> bool:
        with self._state_lock:
            return bool(self._operation and self._operation.get("status") in ACTIVE_STATUSES)

    def wait(self, timeout: float | None = None) -> None:
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout)

    def cancel(self) -> dict[str, Any] | None:
        with self._state_lock:
            if self._operation is None or self._operation.get("status") not in ACTIVE_STATUSES:
                return copy.deepcopy(self._operation) if self._operation is not None else None
            self._cancel.set()
            action = self._operation.get("action")
            self._operation["status"] = "canceling"
            self._operation["message"] = "Stopping the backup..." if action == "backup" else "Stopping the restore..."
            self._operation["updated_at"] = now_iso()
            return copy.deepcopy(self._operation)

    def _check_cancel(self, cancel: threading.Event | None = None) -> None:
        event = cancel if cancel is not None else self._cancel
        if event.is_set():
            raise _BackupCanceled()

    def _reset_operation(self, action: str, label: str, *, backup_id: str = "", bytes_total: int = 0, message: str) -> None:
        with self._state_lock:
            self._cancel = threading.Event()
            self._thread = None
            self._operation = {
                "id": secrets.token_hex(6),
                "action": action,
                "status": "running",
                "phase": "preparing",
                "message": message,
                "bytes_done": 0,
                "bytes_total": max(0, int(bytes_total)),
                "progress": 0.0,
                "started_at": now_iso(),
                "updated_at": now_iso(),
                "finished_at": None,
                "label": label,
                "backup_id": backup_id,
                "backup": None,
                "restored": None,
                "safety_backup": None,
                "checksum": None,
                "cleanup": None,
                "error": None,
            }

    def _update_operation(self, **fields: Any) -> None:
        with self._state_lock:
            if self._operation is None:
                return
            self._operation.update(fields)
            total = int(self._operation.get("bytes_total") or 0)
            done = int(self._operation.get("bytes_done") or 0)
            if total > 0:
                self._operation["progress"] = max(0.0, min(1.0, done / total))
            self._operation["updated_at"] = now_iso()

    def _set_phase(self, phase: str, message: str) -> None:
        self._update_operation(phase=phase, message=message)

    def _set_progress(self, done: int, total: int | None = None, message: str | None = None) -> None:
        with self._state_lock:
            if self._operation is None:
                return
            if total is not None:
                self._operation["bytes_total"] = max(0, int(total))
            self._operation["bytes_done"] = max(0, int(done))
            if message:
                self._operation["message"] = message
            overall = int(self._operation.get("bytes_total") or 0)
            if overall > 0:
                self._operation["progress"] = max(0.0, min(1.0, self._operation["bytes_done"] / overall))
            self._operation["updated_at"] = now_iso()

    def _finish_done(self, **fields: Any) -> None:
        with self._state_lock:
            if self._operation is None:
                return
            action = self._operation.get("action")
            if action == "backup":
                backup = fields.get("backup") or {}
                message = f"VM disk backup saved: {backup.get('label') or 'Backup'}."
            else:
                restored = fields.get("restored") or {}
                message = f"The macOS disk was restored from {restored.get('label') or restored.get('id') or 'the backup'}."
                if (fields.get("checksum") or {}).get("verified"):
                    message += " The backup checksum matched."
                if fields.get("safety_backup"):
                    message += " The previous disk is saved as a safety backup."
            cleanup = fields.get("cleanup") or {}
            pruned_items = cleanup.get("pruned") or []
            pruned_count = len(pruned_items)
            if pruned_count:
                noun = "backup" if pruned_count == 1 else "backups"
                shown = ", ".join(
                    f"{item.get('label') or 'Backup'} ({item.get('id') or 'unknown'})" for item in pruned_items[:3]
                )
                if pruned_count > 3:
                    shown += f", and {pruned_count - 3} more"
                message += f" Removed {pruned_count} old {noun} to stay within the retention or storage limits: {shown}."
            total = int(self._operation.get("bytes_total") or 0)
            self._operation.update(fields)
            self._operation.update(
                {
                    "status": "done",
                    "phase": "done",
                    "message": message,
                    "bytes_done": total,
                    "bytes_total": total,
                    "progress": 1.0,
                    "error": None,
                    "finished_at": now_iso(),
                    "updated_at": now_iso(),
                }
            )

    def _finish_canceled(self) -> str:
        with self._state_lock:
            if self._operation is None:
                return "The backup or restore was canceled."
            action = self._operation.get("action")
            if action == "backup":
                message = "Backup was canceled. No partial backup was kept."
            elif self._operation.get("safety_backup"):
                message = "Restore was canceled. The current macOS disk was not changed. The safety backup was kept."
            else:
                message = "Restore was canceled. The current macOS disk was not changed."
            self._operation.update(
                {
                    "status": "canceled",
                    "phase": "canceled",
                    "message": message,
                    "error": None,
                    "finished_at": now_iso(),
                    "updated_at": now_iso(),
                }
            )
            return message

    def _finish_error(self, exc: AppError) -> None:
        with self._state_lock:
            if self._operation is None:
                return
            self._operation.update(
                {
                    "status": "error",
                    "phase": "error",
                    "message": exc.message,
                    "error": {"code": exc.code, "message": exc.message, "detail": exc.detail},
                    "finished_at": now_iso(),
                    "updated_at": now_iso(),
                }
            )

    @staticmethod
    def _space_key(path: Path) -> str:
        probe = Path(path)
        try:
            probe = probe.resolve(strict=False)
        except OSError:
            probe = Path(os.path.abspath(str(path)))
        while not probe.exists() and probe != probe.parent:
            probe = probe.parent
        if os.name == "nt":
            drive = os.path.splitdrive(str(probe))[0]
            return "drive:" + drive.lower() if drive else "path:" + os.path.normcase(str(probe))
        try:
            return f"dev:{probe.stat().st_dev}"
        except OSError:
            return "path:" + os.path.normcase(str(probe))

    @staticmethod
    def _retention_settings(cfg: dict[str, Any]) -> tuple[int, int]:
        return backup_limits(cfg)

    def _storage_summary(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        keep, limit = self._retention_settings(self.config_store.load())
        used = sum(int(item.get("bytes") or 0) for item in items)
        return {
            "used_bytes": used,
            "free_bytes": disk_free_bytes(self.backups_dir),
            "limit_bytes": limit,
            "keep_count": keep,
            "over_limit": bool(limit > 0 and used > limit),
        }

    def _prune_after_operation(self, cfg: dict[str, Any], protected_ids: set[str]) -> dict[str, Any]:
        keep, limit = self._retention_settings(cfg)
        items = self.list()
        total = sum(int(item.get("bytes") or 0) for item in items)
        remaining = len(items)
        pruned: list[dict[str, Any]] = []
        removed_bytes = 0
        warnings: list[str] = []
        for item in reversed(items):
            over_count = keep > 0 and remaining > keep
            over_size = limit > 0 and total > limit
            if not (over_count or over_size):
                break
            if item["id"] in protected_ids:
                continue
            folder = self.backups_dir / item["id"]
            try:
                shutil.rmtree(folder)
            except OSError as exc:
                warnings.append(f"MacRunner could not remove old backup {item['id']}: {exc}")
                continue
            size = int(item.get("bytes") or 0)
            pruned.append(item)
            removed_bytes += size
            total -= size
            remaining -= 1
        if limit > 0 and total > limit:
            warnings.append(f"Backup storage is still {format_bytes(total)} after cleanup. The limit is {format_bytes(limit)}.")
        return {
            "pruned": pruned,
            "removed_bytes": removed_bytes,
            "kept": remaining,
            "keep_count": keep,
            "limit_bytes": limit,
            "warning": " ".join(warnings),
        }

    def _cleanup_after_success(self, cfg: dict[str, Any], protected_ids: set[str]) -> dict[str, Any]:
        try:
            return self._prune_after_operation(cfg, protected_ids)
        except Exception as exc:
            LOG.exception("Could not clean up old VM disk backups")
            keep, limit = self._retention_settings(cfg)
            return {
                "pruned": [],
                "removed_bytes": 0,
                "kept": 0,
                "keep_count": keep,
                "limit_bytes": limit,
                "warning": f"Old backup cleanup failed: {truncate(str(exc), 200)}",
            }

    def _check_free_space(self, requirements: list[tuple[str, Path, int]]) -> None:
        groups: dict[str, dict[str, Any]] = {}
        for label, path, size in requirements:
            key = self._space_key(path)
            group = groups.setdefault(key, {"labels": [], "path": Path(path), "bytes": 0})
            if label not in group["labels"]:
                group["labels"].append(label)
            group["bytes"] += max(0, int(size))
        for group in groups.values():
            required = int(group["bytes"]) + FREE_SPACE_MARGIN
            free = disk_free_bytes(group["path"])
            if free is None or free >= required:
                continue
            labels = " and ".join(group["labels"])
            needed_more = max(0, required - free)
            raise BackupError(
                f"Not enough free disk space to {labels} on the drive that holds {group['path']}. "
                f"MacRunner needs at least {format_bytes(required)} and {format_bytes(free)} is free. "
                f"Free at least {format_bytes(needed_more)} more and try again.",
                code="insufficient_space",
                status=409,
            )

    def _busy_error(self, action: str) -> BackupError:
        owner = self.gate.owner() if self.gate is not None else None
        if owner in ("backup", "restore"):
            return BackupError(
                f"A VM disk backup or restore is already running. Wait for it to finish before you {action}.",
                code="backup_busy",
            )
        if owner == "setup":
            return BackupError(f"VM setup is running. Wait for it to finish before you {action}.", code="vm_setup_busy")
        if owner == "vm-start":
            return BackupError(f"The VM is starting. Wait for it to finish before you {action}.", code="vm_busy")
        if owner == "vm-stop":
            return BackupError(f"The macOS VM is stopping. Wait for it to finish before you {action}.", code="vm_busy")
        return BackupError(
            f"The VM is busy with another action in MacRunner or a terminal. Wait for the current VM action to finish before you {action}.",
            code="vm_busy",
        )

    def _begin_operation(self, action: str) -> None:
        if not self._op_lock.acquire(blocking=False):
            raise BackupError(
                f"A VM disk backup or restore is already running. Wait for it to finish before you {action}.",
                code="backup_busy",
            )

    def _end_operation(self) -> None:
        self._op_lock.release()

    def _acquire_gate(self, owner: str, action: str) -> None:
        if self.gate is None:
            return
        if not self.gate.acquire(owner):
            raise self._busy_error(action)

    def _release_gate(self, owner: str) -> None:
        if self.gate is not None:
            self.gate.release(owner)

    def _ensure_stopped(self, cfg: dict[str, Any], action: str) -> None:
        if self.qemu is not None and self.qemu.status(cfg).get("running"):
            raise BackupError(f"Stop the macOS VM before you {action}.", code="vm_running")
        if self.provisioner is not None and self.provisioner.is_running():
            raise BackupError(f"Wait for VM setup to finish before you {action}.", code="vm_setup_busy")

    def _configured_disk(self, cfg: dict[str, Any]) -> tuple[Path, dict[str, Any]]:
        q = cfg["runtime"]["qemu"]
        files = resolve_vm_files(q, self.data_dir)
        disk_path = files["disk_path"]
        if disk_path is None:
            raise BackupError(
                "No macOS disk image is configured. Run VM setup first or set the disk path in Runtime settings.",
                code="disk_missing",
            )
        return disk_path, q

    def _backup_id(self) -> str:
        while True:
            backup_id = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
            if not (self.backups_dir / backup_id).exists():
                return backup_id

    @staticmethod
    def _copy_disk(
        source: Path,
        destination: Path,
        *,
        progress: Callable[[int, int], None] | None = None,
        cancel: threading.Event | None = None,
    ) -> tuple[str, int]:
        try:
            total = source.stat().st_size
        except OSError:
            total = 0
        digest = hashlib.sha256()
        copied = 0
        with source.open("rb") as reader, destination.open("wb") as writer:
            if cancel is not None and cancel.is_set():
                raise _BackupCanceled()
            if progress is not None:
                progress(0, total)
            while True:
                if cancel is not None and cancel.is_set():
                    raise _BackupCanceled()
                block = reader.read(COPY_CHUNK)
                if not block:
                    break
                if cancel is not None and cancel.is_set():
                    raise _BackupCanceled()
                written = writer.write(block)
                if written != len(block):
                    raise OSError(f"Short write to {destination.name}.")
                digest.update(block)
                copied += len(block)
                if progress is not None:
                    progress(copied, total)
            writer.flush()
            try:
                os.fsync(writer.fileno())
            except OSError:
                pass
            if cancel is not None and cancel.is_set():
                raise _BackupCanceled()
        return digest.hexdigest(), copied

    @staticmethod
    def _meta(bundle: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(bundle, dict):
            return None
        backup_id = bundle.get("id")
        if not isinstance(backup_id, str) or not BACKUP_ID_RE.fullmatch(backup_id):
            return None
        label = bundle.get("label")
        if not isinstance(label, str) or not label.strip():
            label = backup_id
        disk_format = bundle.get("disk_format")
        if disk_format not in ("qcow2", "raw"):
            disk_format = "qcow2"
        raw_bytes = bundle.get("bytes")
        size = int(raw_bytes) if isinstance(raw_bytes, int) and not isinstance(raw_bytes, bool) and raw_bytes >= 0 else 0
        created_at = bundle.get("created_at")
        if not isinstance(created_at, str):
            created_at = ""
        disk_name = bundle.get("disk_name")
        if not isinstance(disk_name, str) or not disk_name:
            disk_name = "macOS.qcow2"
        raw_ns = bundle.get("created_ns")
        created_ns = raw_ns if isinstance(raw_ns, int) and not isinstance(raw_ns, bool) and raw_ns >= 0 else 0
        raw_sha = bundle.get("sha256")
        sha256 = raw_sha.lower() if isinstance(raw_sha, str) and SHA256_RE.fullmatch(raw_sha.lower()) else ""
        return {
            "id": backup_id,
            "label": label[:MAX_LABEL],
            "created_at": created_at,
            "created_ns": created_ns,
            "bytes": size,
            "disk_name": disk_name,
            "disk_format": disk_format,
            "automatic": bool(bundle.get("automatic")),
            "sha256": sha256,
        }

    def _load_backup(self, backup_id: str) -> tuple[Path, Path, dict[str, Any]]:
        if not isinstance(backup_id, str) or not BACKUP_ID_RE.fullmatch(backup_id):
            raise BackupError("That VM disk backup was not found.", code="backup_not_found", status=404)
        folder = self.backups_dir / backup_id
        disk = folder / "disk.qcow2"
        meta = self._meta(read_json(folder / "meta.json", None) or {})
        if not folder.is_dir() or not disk.is_file() or meta is None or meta["id"] != backup_id:
            raise BackupError("That VM disk backup was not found.", code="backup_not_found", status=404)
        try:
            meta["bytes"] = disk.stat().st_size
        except OSError:
            pass
        return folder, disk, meta

    def _restore_temp(self, cfg: dict[str, Any]) -> Path | None:
        try:
            disk, _q = self._configured_disk(cfg)
        except BackupError:
            return None
        return disk.with_name(disk.name + RESTORE_SUFFIX)

    def _cleanup_staging(self, cfg: dict[str, Any], *, restore_temp: bool) -> None:
        if self.backups_dir.is_dir():
            try:
                children = list(self.backups_dir.iterdir())
            except OSError:
                children = []
            for child in children:
                if child.name.startswith(STAGING_PREFIX) and child.is_dir():
                    shutil.rmtree(child, ignore_errors=True)
        if restore_temp:
            temp = self._restore_temp(cfg)
            if temp is not None:
                try:
                    temp.unlink(missing_ok=True)
                except OSError:
                    pass

    def cleanup_stale(self) -> None:
        """Remove interrupted backup and restore staging files when it is safe."""
        if not self._op_lock.acquire(blocking=False):
            return
        gate_acquired = False
        try:
            if self.gate is not None:
                if not self.gate.acquire("cleanup"):
                    return
                gate_acquired = True
            cfg = self.config_store.load()
            try:
                vm_running = self.qemu is not None and bool(self.qemu.status(cfg).get("running"))
            except Exception:
                vm_running = True
            setup_running = self.provisioner is not None and bool(self.provisioner.is_running())
            self._cleanup_staging(cfg, restore_temp=not (vm_running or setup_running))
        finally:
            if gate_acquired:
                self._release_gate("cleanup")
            self._end_operation()

    def _create_backup(
        self,
        cfg: dict[str, Any],
        label: str,
        *,
        automatic: bool,
        cancel: threading.Event | None = None,
        progress: Callable[[int, int], None] | None = None,
        base_bytes: int = 0,
        total_bytes: int | None = None,
    ) -> dict[str, Any]:
        disk, q = self._configured_disk(cfg)
        if not disk.is_file():
            raise BackupError(
                "The macOS disk image was not found. Run VM setup first or check the disk path in Runtime settings.",
                code="disk_missing",
            )
        try:
            size = disk.stat().st_size
        except OSError as exc:
            raise BackupError(f"MacRunner could not read the macOS disk: {exc}", code="disk_missing") from None
        overall_total = max(0, int(total_bytes)) if total_bytes is not None else size
        backup_id = self._backup_id()
        staging = self.backups_dir / f"{STAGING_PREFIX}{backup_id}"
        final = self.backups_dir / backup_id
        meta = {
            "id": backup_id,
            "label": label,
            "created_at": now_iso(),
            "created_ns": time.time_ns(),
            "bytes": size,
            "disk_name": disk.name,
            "disk_format": q.get("disk_format") or "qcow2",
            "automatic": automatic,
            "sha256": "",
        }

        def on_copy(done: int, _local_total: int) -> None:
            if progress is not None:
                progress(base_bytes + done, overall_total)

        try:
            self.backups_dir.mkdir(parents=True, exist_ok=True)
            staging.mkdir(parents=True, exist_ok=False)
            staging_disk = staging / "disk.qcow2"
            copy_result = self._copy_disk(disk, staging_disk, progress=on_copy, cancel=cancel)
            self._check_cancel(cancel)
            if (
                isinstance(copy_result, tuple)
                and len(copy_result) == 2
                and isinstance(copy_result[0], str)
                and SHA256_RE.fullmatch(copy_result[0])
                and isinstance(copy_result[1], int)
                and not isinstance(copy_result[1], bool)
            ):
                digest, hashed_bytes = copy_result
            else:
                digest, hashed_bytes = _file_sha256(staging_disk, cancel=cancel)
            self._check_cancel(cancel)
            copied_size = staging_disk.stat().st_size
            if hashed_bytes != size or copied_size != size:
                raise BackupError(
                    f"MacRunner could not verify the new backup: expected {format_bytes(size)} but the copy is {format_bytes(copied_size)}. The backup was not saved.",
                    code="backup_failed",
                    status=500,
                )
            meta["sha256"] = digest
            atomic_write_json(staging / "meta.json", meta)
            self._check_cancel(cancel)
            os.replace(staging, final)
        except OSError as exc:
            shutil.rmtree(staging, ignore_errors=True)
            raise BackupError(f"MacRunner could not create the backup: {exc}", code="backup_failed", status=500) from None
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
        return meta

    def _prepare_create(self, label: Any = None) -> dict[str, Any]:
        self._begin_operation("create a backup")
        gate_acquired = False
        try:
            clean = _clean_label(label, time.strftime("Backup %Y-%m-%d %H:%M"))
            self._acquire_gate("backup", "create a backup")
            gate_acquired = True
            cfg = self.config_store.load()
            self._ensure_stopped(cfg, "create a backup")
            disk, q = self._configured_disk(cfg)
            if not disk.is_file():
                raise BackupError(
                    "The macOS disk image was not found. Run VM setup first or check the disk path in Runtime settings.",
                    code="disk_missing",
                )
            try:
                size = disk.stat().st_size
            except OSError as exc:
                raise BackupError(f"MacRunner could not read the macOS disk: {exc}", code="disk_missing") from None
            self._cleanup_staging(cfg, restore_temp=True)
            _keep, limit = self._retention_settings(cfg)
            if limit > 0 and size > limit:
                raise BackupError(
                    f"This backup needs {format_bytes(size)}, but the VM backup storage limit is {format_bytes(limit)}. "
                    "Raise Backup storage limit in Runtime settings, then try again.",
                    code="backup_limit_exceeded",
                    status=409,
                )
            self._check_free_space([("create this backup", self.backups_dir, size)])
            self._reset_operation("backup", clean, bytes_total=size, message="Preparing the backup...")
            return {
                "action": "backup",
                "owner": "backup",
                "cfg": cfg,
                "label": clean,
                "disk": disk,
                "q": q,
                "size": size,
                "cancel": self._cancel,
            }
        except BaseException:
            if gate_acquired:
                self._release_gate("backup")
            self._end_operation()
            raise

    def _prepare_restore(self, backup_id: str) -> dict[str, Any]:
        self._begin_operation("restore a backup")
        gate_acquired = False
        try:
            self._acquire_gate("restore", "restore a backup")
            gate_acquired = True
            cfg = self.config_store.load()
            self._ensure_stopped(cfg, "restore a backup")
            _folder, source_disk, meta = self._load_backup(backup_id)
            if not meta.get("sha256"):
                raise BackupError(
                    "This backup was made by an older MacRunner version and has no saved SHA-256 checksum, so MacRunner cannot verify it. Create a new backup before you change the disk.",
                    code="backup_checksum_missing",
                    status=409,
                )
            target, q = self._configured_disk(cfg)
            current_format = q.get("disk_format") or "qcow2"
            if meta["disk_format"] != current_format:
                raise BackupError(
                    f"This backup uses {meta['disk_format']} format, but Runtime settings use {current_format}. Change Disk format to {meta['disk_format']} before you restore this backup.",
                    code="disk_format_mismatch",
                )
            self._cleanup_staging(cfg, restore_temp=True)
            target_exists = target.is_file()
            safety_size = 0
            if target_exists:
                try:
                    safety_size = target.stat().st_size
                except OSError as exc:
                    raise BackupError(f"MacRunner could not read the macOS disk: {exc}", code="disk_missing") from None
            try:
                source_size = source_disk.stat().st_size
            except OSError as exc:
                raise BackupError(f"MacRunner could not read the backup disk: {exc}", code="backup_not_found", status=404) from None
            requirements = [("restore this backup", target.parent, source_size)]
            if target_exists:
                requirements.append(("save a safety backup", self.backups_dir, safety_size))
            _keep, limit = self._retention_settings(cfg)
            if target_exists and limit > 0 and source_size + safety_size > limit:
                raise BackupError(
                    f"Restoring this backup and saving a safety backup needs {format_bytes(source_size + safety_size)} of backup storage, "
                    f"but the VM backup storage limit is {format_bytes(limit)}. "
                    "Raise Backup storage limit in Runtime settings, then try again.",
                    code="backup_limit_exceeded",
                    status=409,
                )
            self._check_free_space(requirements)
            total = source_size + (safety_size if target_exists else 0) + source_size
            self._reset_operation(
                "restore",
                meta["label"],
                backup_id=backup_id,
                bytes_total=total,
                message="Preparing the restore...",
            )
            return {
                "action": "restore",
                "owner": "restore",
                "cfg": cfg,
                "meta": meta,
                "source_disk": source_disk,
                "source_size": source_size,
                "target": target,
                "target_exists": target_exists,
                "safety_size": safety_size,
                "total_bytes": total,
                "backup_id": backup_id,
                "cancel": self._cancel,
            }
        except BaseException:
            if gate_acquired:
                self._release_gate("restore")
            self._end_operation()
            raise

    def _run_create(self, prepared: dict[str, Any]) -> dict[str, Any]:
        cancel = prepared["cancel"]
        size = prepared["size"]
        self._check_cancel(cancel)
        self._set_phase("copying", "Copying the macOS disk...")
        return self._create_backup(
            prepared["cfg"],
            prepared["label"],
            automatic=False,
            cancel=cancel,
            progress=lambda done, _total: self._set_progress(done, size),
            base_bytes=0,
            total_bytes=size,
        )

    def _run_restore(self, prepared: dict[str, Any]) -> dict[str, Any]:
        cancel = prepared["cancel"]
        cfg = prepared["cfg"]
        target = prepared["target"]
        source_disk = prepared["source_disk"]
        total = prepared["total_bytes"]
        source_size = prepared["source_size"]
        expected = str(prepared["meta"].get("sha256") or "")
        self._check_cancel(cancel)
        if not expected:
            raise BackupError(
                "This backup has no saved SHA-256 checksum, so MacRunner cannot verify it. Create a new backup before you change the disk.",
                code="backup_checksum_missing",
                status=409,
            )
        self._set_phase("verifying", "Checking the backup checksum before restore...")
        self._set_progress(0, total)
        actual, _hashed_bytes = _file_sha256(
            source_disk,
            cancel=cancel,
            progress=lambda done, _local_total: self._set_progress(done, total),
        )
        self._check_cancel(cancel)
        if actual.lower() != expected.lower():
            raise BackupError(
                "The backup file did not match its saved SHA-256 checksum. The backup may be damaged. Restore stopped before the macOS disk was changed.",
                code="backup_checksum_mismatch",
                status=409,
            )
        verification = {"algorithm": "sha256", "sha256": actual, "verified": True}
        safety = None
        if prepared["target_exists"]:
            self._set_phase("safety_backup", "Saving a safety backup of the current disk...")
            safety = self._create_backup(
                cfg,
                _clean_label(f"Before restore {prepared['backup_id']}", prepared["backup_id"]),
                automatic=True,
                cancel=cancel,
                progress=lambda done, _total: self._set_progress(done, total),
                base_bytes=source_size,
                total_bytes=total,
            )
            self._update_operation(safety_backup=safety, bytes_done=source_size + prepared["safety_size"])
        self._check_cancel(cancel)
        self._set_phase("restoring", "Restoring the macOS disk from the backup...")
        base = source_size + (prepared["safety_size"] if safety is not None else 0)
        self._set_progress(base, total)
        staging = target.with_name(target.name + RESTORE_SUFFIX)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            self._check_cancel(cancel)
            self._copy_disk(
                source_disk,
                staging,
                progress=lambda done, _local_total: self._set_progress(base + done, total),
                cancel=cancel,
            )
            self._check_cancel(cancel)
            self._set_phase("finishing", "Finishing the restore...")
            os.replace(staging, target)
        except OSError as exc:
            try:
                staging.unlink(missing_ok=True)
            except OSError:
                pass
            raise BackupError(f"MacRunner could not restore the backup: {exc}", code="restore_failed", status=500) from None
        except BaseException:
            try:
                staging.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return {"restored": prepared["meta"], "safety_backup": safety, "checksum": verification}

    def _worker(self, prepared: dict[str, Any]) -> None:
        action = prepared["action"]
        owner = prepared["owner"]
        outcome = prepared.setdefault("outcome", {})
        result_fields: dict[str, Any] = {}
        error: AppError | None = None
        canceled = False
        reason = power.BACKUP_REASON if action == "backup" else power.RESTORE_REASON
        with power.keep_awake(reason):
            try:
                try:
                    self._check_cancel(prepared["cancel"])
                    if action == "backup":
                        backup = self._run_create(prepared)
                        cleanup = self._cleanup_after_success(prepared["cfg"], {backup["id"]})
                        result_fields = {"backup": backup, "cleanup": cleanup}
                    else:
                        result = self._run_restore(prepared)
                        protected = {result["restored"]["id"]}
                        if result.get("safety_backup"):
                            protected.add(result["safety_backup"]["id"])
                        cleanup = self._cleanup_after_success(prepared["cfg"], protected)
                        result_fields = {
                            "restored": result["restored"],
                            "safety_backup": result["safety_backup"],
                            "checksum": result.get("checksum"),
                            "cleanup": cleanup,
                        }
                except _BackupCanceled:
                    canceled = True
                except AppError as exc:
                    error = exc
                except OSError as exc:
                    code = "backup_failed" if action == "backup" else "restore_failed"
                    verb = "create the backup" if action == "backup" else "restore the backup"
                    error = BackupError(f"MacRunner could not {verb}: {exc}", code=code, status=500)
                except Exception as exc:
                    LOG.exception("Unexpected VM disk %s error", action)
                    code = "backup_failed" if action == "backup" else "restore_failed"
                    error = BackupError(
                        f"MacRunner hit an unexpected problem during the VM disk {action}: {truncate(str(exc), 240)}",
                        code=code,
                        status=500,
                    )
                if canceled:
                    message = self._finish_canceled()
                    outcome.update({"status": "canceled", "message": message, "error": None, "fields": {}})
                elif error is not None:
                    self._finish_error(error)
                    outcome.update(
                        {
                            "status": "error",
                            "error": {
                                "code": error.code,
                                "message": error.message,
                                "detail": error.detail,
                                "http_status": error.status,
                            },
                            "fields": {},
                        }
                    )
                else:
                    self._finish_done(**result_fields)
                    outcome.update({"status": "done", "error": None, "fields": result_fields})
            finally:
                self._release_gate(owner)
                self._end_operation()

    def _launch(self, prepared: dict[str, Any]) -> threading.Thread:
        action = prepared["action"]
        thread = threading.Thread(target=self._worker, args=(prepared,), name=f"macrunner-vm-{action}", daemon=True)
        with self._state_lock:
            self._thread = thread
        try:
            thread.start()
        except BaseException:
            code = "backup_failed" if action == "backup" else "restore_failed"
            try:
                with self._state_lock:
                    if self._thread is thread:
                        self._thread = None
                    self._finish_error(BackupError("MacRunner could not start the background task.", code=code, status=500))
            finally:
                self._release_gate(prepared["owner"])
                self._end_operation()
            raise
        return thread

    # ---- public API ----------------------------------------------------

    def list(self) -> list[dict[str, Any]]:
        if not self.backups_dir.is_dir():
            return []
        try:
            children = list(self.backups_dir.iterdir())
        except OSError:
            return []
        items: list[dict[str, Any]] = []
        for child in children:
            if not child.is_dir() or child.name.startswith(".") or not BACKUP_ID_RE.fullmatch(child.name):
                continue
            try:
                _folder, _disk, meta = self._load_backup(child.name)
            except AppError:
                continue
            items.append(meta)
        items.sort(
            key=lambda item: (item.get("created_at") or "", int(item.get("created_ns") or 0), item["id"]),
            reverse=True,
        )
        return items

    def _begin_create(self, label: Any = None) -> tuple[threading.Thread, dict[str, Any]]:
        prepared = self._prepare_create(label)
        outcome: dict[str, Any] = {}
        prepared["outcome"] = outcome
        return self._launch(prepared), outcome

    def _begin_restore(self, backup_id: str) -> tuple[threading.Thread, dict[str, Any]]:
        prepared = self._prepare_restore(backup_id)
        outcome: dict[str, Any] = {}
        prepared["outcome"] = outcome
        return self._launch(prepared), outcome

    def start_create(self, label: Any = None) -> dict[str, Any]:
        self._begin_create(label)
        return self.operation() or {"status": "running"}

    def create(self, label: Any = None) -> dict[str, Any]:
        thread, outcome = self._begin_create(label)
        thread.join()
        if outcome.get("status") == "done":
            return (outcome.get("fields") or {})["backup"]
        if outcome.get("status") == "canceled":
            raise BackupError(outcome.get("message") or "The VM disk backup was canceled.", code="backup_canceled", status=409)
        error = outcome.get("error") or {}
        raise BackupError(
            error.get("message") or "MacRunner could not create the backup.",
            code=error.get("code") or "backup_failed",
            status=int(error.get("http_status") or 500),
            detail=error.get("detail") or "",
        )

    def start_restore(self, backup_id: str) -> dict[str, Any]:
        self._begin_restore(backup_id)
        return self.operation() or {"status": "running"}

    def restore(self, backup_id: str) -> dict[str, Any]:
        thread, outcome = self._begin_restore(backup_id)
        thread.join()
        if outcome.get("status") == "done":
            fields = outcome.get("fields") or {}
            return {
                "restored": fields.get("restored"),
                "safety_backup": fields.get("safety_backup"),
                "checksum": fields.get("checksum"),
            }
        if outcome.get("status") == "canceled":
            raise BackupError(outcome.get("message") or "The VM disk restore was canceled.", code="restore_canceled", status=409)
        error = outcome.get("error") or {}
        raise BackupError(
            error.get("message") or "MacRunner could not restore the backup.",
            code=error.get("code") or "restore_failed",
            status=int(error.get("http_status") or 500),
            detail=error.get("detail") or "",
        )

    def remove(self, backup_id: str) -> dict[str, Any]:
        if not self._op_lock.acquire(blocking=False):
            raise BackupError(
                "A VM disk backup or restore is already running. Wait for it to finish before you delete a backup.",
                code="backup_busy",
            )
        gate_acquired = False
        try:
            if self.gate is not None:
                if not self.gate.acquire("backup"):
                    raise self._busy_error("delete a backup")
                gate_acquired = True
            folder, _disk, meta = self._load_backup(backup_id)
            try:
                shutil.rmtree(folder)
            except OSError as exc:
                raise BackupError(f"MacRunner could not delete the backup: {exc}", code="backup_delete_failed", status=500) from None
            return meta
        finally:
            if gate_acquired:
                self._release_gate("backup")
            self._end_operation()

    def total_bytes(self) -> int:
        return sum(int(item.get("bytes") or 0) for item in self.list())
