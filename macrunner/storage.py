"""Safe data-folder cleanup scanner for MacRunner.

Only a small, fixed set of disposable locations can be removed. Callers pass
item ids from ``snapshot()``; they never pass filesystem paths. Installed apps,
VM disks, backups, keys, and settings are outside the allowed roots.
"""

from __future__ import annotations

import os
import re
import stat
import time
from pathlib import Path
from typing import Any

from .uploads import MAX_UPLOAD_TTL_HOURS, MIN_UPLOAD_TTL_HOURS, upload_max_age_hours as _default_upload_max_age_hours
from .util import AppError

STALE_AGE_SECONDS = 24 * 3600
_ITEM_ID_RE = re.compile(r"^[a-z0-9-]+$")
_REPARSE_POINT = 0x400  # FILE_ATTRIBUTE_REPARSE_POINT on Windows

TOOLS_STAGING_NAMES = frozenset(
    {
        "7zip-extract",
        "7zip.new",
        "7zip.old",
        "qemu.new",
        "qemu.old",
    }
)
VM_STAGING_NAMES = frozenset(
    {
        "OpenCore.new",
        "OpenCore.old",
        "OpenCore.img.new",
        "OpenCore.img.old",
        "BaseSystem.img.new",
        "macOS.qcow2.new",
    }
)
TMP_SKIP_NAMES = frozenset({"uploads", "trash", "vm_state.json", "server_state.json", "operation.lock"})


class StorageError(AppError):
    code = "storage_error"
    status = 409


def _is_link_like(st: os.stat_result) -> bool:
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & _REPARSE_POINT)


def _lexists(path: Path) -> bool:
    try:
        path.lstat()
        return True
    except OSError:
        return False


def _tree_stats(path: Path) -> tuple[int, int, float]:
    """Return (bytes, file_count, newest_mtime) without following links."""
    total_bytes = 0
    file_count = 0
    newest = 0.0
    stack = [path]
    while stack:
        current = stack.pop()
        try:
            st = current.lstat()
        except OSError:
            continue
        if _is_link_like(st):
            continue
        newest = max(newest, float(st.st_mtime))
        if stat.S_ISREG(st.st_mode):
            total_bytes += int(st.st_size)
            file_count += 1
        elif stat.S_ISDIR(st.st_mode):
            try:
                with os.scandir(current) as entries:
                    for entry in entries:
                        try:
                            if entry.is_symlink():
                                continue
                            entry_path = Path(entry.path)
                            entry_st = entry_path.lstat()
                        except OSError:
                            continue
                        if _is_link_like(entry_st):
                            continue
                        stack.append(entry_path)
            except OSError:
                continue
    return total_bytes, file_count, newest


def _children(root: Path) -> list[Path]:
    result: list[Path] = []
    try:
        with os.scandir(root) as entries:
            for entry in entries:
                child = Path(entry.path)
                try:
                    st = child.lstat()
                except OSError:
                    continue
                if _is_link_like(st):
                    continue
                result.append(child)
    except OSError:
        return []
    result.sort(key=lambda item: item.name.lower())
    return result


def _safe_delete(path: Path) -> None:
    """Delete a file or tree without following links."""
    try:
        st = path.lstat()
    except FileNotFoundError:
        return
    if _is_link_like(st):
        try:
            os.unlink(path)
        except OSError:
            os.rmdir(path)
        return
    if stat.S_ISDIR(st.st_mode):
        with os.scandir(path) as entries:
            children = [Path(entry.path) for entry in entries]
        for child in children:
            _safe_delete(child)
        os.rmdir(path)
        return
    os.unlink(path)


class StorageManager:
    def __init__(self, data_dir: Path, gate: Any = None, upload_max_age_hours: float | None = None, uploads: Any = None):
        self.data_dir = Path(data_dir)
        self.gate = gate
        self.uploads = uploads
        default_ttl = _default_upload_max_age_hours()
        self.upload_max_age_hours = default_ttl if upload_max_age_hours is None else max(MIN_UPLOAD_TTL_HOURS, min(float(upload_max_age_hours), MAX_UPLOAD_TTL_HOURS))
        self.tools_dir = self.data_dir / "tools"
        self.tools_cache_root = self.tools_dir / "cache"
        self.vm_dir = self.data_dir / "vm"
        self.tmp_dir = self.data_dir / "tmp"
        self.uploads_root = self.tmp_dir / "uploads"
        self.trash_root = self.tmp_dir / "trash"
        self.staging_root = self.data_dir / "apps" / ".staging"
        self._protected = {
            self._normalized(self.vm_dir / "macOS.qcow2"),
            self._normalized(self.vm_dir / "BaseSystem.img"),
            self._normalized(self.vm_dir / "BaseSystem.dmg"),
            self._normalized(self.vm_dir / "OpenCore.img"),
            self._normalized(self.vm_dir / "OpenCore"),
            self._normalized(self.data_dir / "library.json"),
            self._normalized(self.data_dir / "server_state.json"),
            self._normalized(self.data_dir / "backups"),
        }

    @staticmethod
    def _normalized(path: Path) -> str:
        return os.path.normcase(os.path.abspath(str(path)))

    def _upload_owner(self, name: str) -> str:
        owner_of = getattr(self.uploads, "owner_of", None)
        if not callable(owner_of):
            return ""
        try:
            return str(owner_of(name) or "")
        except Exception:
            return "Upload job"

    def _upload_is_owned(self, name: str) -> bool:
        return bool(self._upload_owner(name))

    def _stale_in_use_uploads(self, cutoff: float) -> dict[str, str]:
        owned: dict[str, str] = {}
        for child in _children(self.uploads_root):
            if child.name.endswith(".lock") or not self._valid_target("stale-uploads", child):
                continue
            _size, _files, newest = _tree_stats(child)
            if newest and newest < cutoff:
                owner = self._upload_owner(child.name)
                if owner:
                    owned[child.name] = owner
        return owned

    def _allowed_parent(self, item_id: str, target: Path) -> Path | None:
        name = target.name
        if item_id == "tools-cache":
            return self.tools_cache_root
        if item_id == "tools-staging":
            return self.tools_dir if name in TOOLS_STAGING_NAMES else None
        if item_id == "vm-staging":
            if name in VM_STAGING_NAMES or name.endswith(".new"):
                return self.vm_dir
            return None
        if item_id == "stale-uploads":
            return self.uploads_root
        if item_id == "library-staging":
            return self.staging_root
        if item_id == "tmp-trash":
            return self.trash_root
        if item_id == "stale-tmp":
            if name in ("uploads", "trash") or name.endswith(".lock") or name in TMP_SKIP_NAMES:
                return None
            return self.tmp_dir
        return None

    def _valid_target(self, item_id: str, target: Path) -> bool:
        try:
            st = target.lstat()
        except OSError:
            return False
        if _is_link_like(st):
            return False
        parent = self._allowed_parent(item_id, target)
        if parent is None:
            return False
        if self._normalized(target.parent) != self._normalized(parent):
            return False
        resolved = self._normalized(target.resolve(strict=False))
        resolved_parent = self._normalized(parent.resolve(strict=False))
        if not resolved.startswith(resolved_parent + os.sep):
            return False
        protected = self._protected | {self._normalized(item) for item in self._protected}
        return resolved not in protected

    def _item(
        self,
        item_id: str,
        label: str,
        description: str,
        path: Path,
        targets: list[Path],
        *,
        safe: bool,
        active: bool,
        reason: str,
    ) -> dict[str, Any] | None:
        if not _ITEM_ID_RE.fullmatch(item_id):
            return None
        total_bytes = 0
        file_count = 0
        kept: list[Path] = []
        for target in targets:
            if not self._valid_target(item_id, target):
                continue
            size, files, _newest = _tree_stats(target)
            if size <= 0 and files <= 0:
                continue
            kept.append(target)
            total_bytes += size
            file_count += files
        if not kept:
            return None
        return {
            "id": item_id,
            "label": label,
            "description": description,
            "path": str(path),
            "bytes": total_bytes,
            "file_count": file_count,
            "safe_to_remove": bool(safe),
            "reason": reason,
            "active": bool(active),
            "_targets": kept,
        }

    @staticmethod
    def _public(item: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in item.items() if not key.startswith("_")}

    def _scan(self, setup_active: bool = False) -> list[dict[str, Any]]:
        cutoff = time.time() - STALE_AGE_SECONDS
        upload_cutoff = time.time() - self.upload_max_age_hours * 3600
        upload_hours = f"{self.upload_max_age_hours:g}"
        items: list[dict[str, Any] | None] = []

        items.append(
            self._item(
                "tools-cache",
                "Setup download cache",
                "QEMU, 7-Zip, OpenCore, and helper archives. MacRunner downloads them again when setup needs them.",
                self.tools_cache_root,
                _children(self.tools_cache_root),
                safe=not setup_active,
                active=setup_active,
                reason=(
                    "VM setup is using the download cache."
                    if setup_active
                    else "Old setup downloads that can be downloaded again."
                ),
            )
        )

        tools_staging = [self.tools_dir / name for name in sorted(TOOLS_STAGING_NAMES)]
        tools_staging = [target for target in tools_staging if _lexists(target)]
        items.append(
            self._item(
                "tools-staging",
                "Unfinished tool staging",
                "Leftover QEMU or 7-Zip extraction folders from an interrupted or finished setup.",
                self.tools_dir,
                tools_staging,
                safe=not setup_active,
                active=setup_active,
                reason=(
                    "VM setup is using the tool staging files."
                    if setup_active
                    else "Temporary setup files that are no longer needed."
                ),
            )
        )

        vm_staging = [self.vm_dir / name for name in sorted(VM_STAGING_NAMES)]
        try:
            with os.scandir(self.vm_dir) as entries:
                for entry in entries:
                    child = Path(entry.path)
                    if child.name.endswith(".new") and child not in vm_staging:
                        vm_staging.append(child)
        except OSError:
            pass
        vm_staging = [target for target in vm_staging if _lexists(target)]
        items.append(
            self._item(
                "vm-staging",
                "Interrupted setup disk staging",
                "Temporary OpenCore or macOS disk files created while VM setup was running.",
                self.vm_dir,
                vm_staging,
                safe=not setup_active,
                active=setup_active,
                reason=(
                    "VM setup is using the VM staging files."
                    if setup_active
                    else "Temporary setup files that are no longer needed."
                ),
            )
        )

        def stale_direct(
            root: Path,
            *,
            cutoff: float = cutoff,
            skip: set[str] | frozenset[str] = frozenset(),
        ) -> list[Path]:
            stale: list[Path] = []
            for child in _children(root):
                if child.name in skip or child.name.endswith(".lock"):
                    continue
                _size, _files, newest = _tree_stats(child)
                if newest and newest < cutoff:
                    stale.append(child)
            return stale

        stale_uploads = [
            target for target in stale_direct(self.uploads_root, cutoff=upload_cutoff)
            if not self._upload_is_owned(target.name)
        ]
        items.append(
            self._item(
                "stale-uploads",
                "Abandoned upload sessions",
                f"Incomplete app uploads older than {upload_hours} hours.",
                self.uploads_root,
                stale_uploads,
                safe=True,
                active=False,
                reason=f"Upload sessions older than {upload_hours} hours. Delete them to free disk space.",
            )
        )
        items.append(
            self._item(
                "library-staging",
                "Abandoned app install staging",
                "Temporary app folders from installs that stopped more than 24 hours ago.",
                self.staging_root,
                stale_direct(self.staging_root),
                safe=True,
                active=False,
                reason="Old install staging folders that are no longer needed.",
            )
        )
        items.append(
            self._item(
                "tmp-trash",
                "Old app removal trash",
                "Deleted app folders waiting in the trash for more than 24 hours.",
                self.trash_root,
                stale_direct(self.trash_root),
                safe=True,
                active=False,
                reason="Old trash items that are no longer needed.",
            )
        )
        items.append(
            self._item(
                "stale-tmp",
                "Old temporary files",
                "Temporary files in the data folder older than 24 hours.",
                self.tmp_dir,
                stale_direct(self.tmp_dir, skip=TMP_SKIP_NAMES),
                safe=True,
                active=False,
                reason="Old temporary files that are no longer needed.",
            )
        )

        present = [item for item in items if item is not None]
        present.sort(key=lambda item: (-int(item["bytes"]), str(item["id"])))
        return present

    def _snapshot_unlocked(self, setup_active: bool = False) -> dict[str, Any]:
        items = self._scan(setup_active=setup_active)
        reclaimable = sum(int(item["bytes"]) for item in items if item["safe_to_remove"])
        active_uploads = self.uploads.active_sessions() if self.uploads is not None else []
        return {
            "ok": True,
            "data_dir": str(self.data_dir),
            "total_reclaimable_bytes": reclaimable,
            "items": [self._public(item) for item in items],
            "active_uploads": active_uploads,
            "active_uploads_bytes": sum(int(item.get("bytes") or 0) for item in active_uploads),
        }

    def snapshot(self, setup_active: bool = False) -> dict[str, Any]:
        return self._snapshot_unlocked(setup_active=setup_active)

    def clean(self, item_ids: list[str] | None = None, *, setup_active: bool = False) -> dict[str, Any]:
        if item_ids is not None:
            if not isinstance(item_ids, (list, tuple, set)) or any(not isinstance(item, str) for item in item_ids):
                raise StorageError("Cleanup item ids must be a list of text values.")
            requested = list(dict.fromkeys(item_ids))
        else:
            requested = None

        gate_acquired = False
        if self.gate is not None:
            if not self.gate.acquire("cleanup"):
                raise AppError(
                    "Another VM operation is running. Wait for it to finish before cleaning old files.",
                    code="vm_busy",
                    status=409,
                )
            gate_acquired = True
        try:
            scanned = self._scan(setup_active=setup_active)
            by_id = {str(item["id"]): item for item in scanned}
            selected_ids = requested if requested is not None else list(by_id.keys())
            removed_ids: list[str] = []
            failed: list[dict[str, str]] = []
            removed_bytes = 0
            removed_files = 0
            upload_cutoff = time.time() - self.upload_max_age_hours * 3600
            report_stale_skips = requested is None or "stale-uploads" in selected_ids
            skipped_in_use: dict[str, str] = (
                self._stale_in_use_uploads(upload_cutoff) if report_stale_skips else {}
            )

            for item_id in selected_ids:
                item = by_id.get(item_id)
                if item is None or not item.get("safe_to_remove"):
                    continue
                removed_any = False
                for target in list(item.get("_targets") or []):
                    if item_id == "stale-uploads":
                        owner = self._upload_owner(target.name)
                        if owner:
                            skipped_in_use.setdefault(target.name, owner or "Upload job")
                            continue
                        remover = getattr(self.uploads, "remove_session", None)
                        if callable(remover) and (target / "meta.json").is_file():
                            if not self._valid_target(item_id, target):
                                continue
                            try:
                                removed = remover(target.name)
                            except AppError as exc:
                                if exc.code == "upload_in_use":
                                    skipped_in_use[target.name] = self._upload_owner(target.name) or "Upload job"
                                    continue
                                if exc.code == "upload_not_found":
                                    continue
                                failed.append({"id": item_id, "path": str(target), "error": exc.message})
                                continue
                            except OSError as exc:
                                failed.append({"id": item_id, "path": str(target), "error": str(exc)})
                                continue
                            removed_bytes += max(0, int(removed.get("removed_bytes") or 0))
                            removed_files += max(0, int(removed.get("removed_files") or 0))
                            removed_any = True
                            continue
                    if not self._valid_target(item_id, target):
                        continue
                    before_bytes, before_files, _newest = _tree_stats(target)
                    try:
                        _safe_delete(target)
                    except OSError as exc:
                        failed.append({"id": item_id, "path": str(target), "error": str(exc)})
                        continue
                    after_bytes, after_files, _newest = _tree_stats(target) if _lexists(target) else (0, 0, 0.0)
                    delta_bytes = max(0, before_bytes - after_bytes)
                    delta_files = max(0, before_files - after_files)
                    removed_bytes += delta_bytes
                    removed_files += delta_files
                    if not _lexists(target) or delta_bytes > 0 or delta_files > 0:
                        removed_any = True
                    if _lexists(target):
                        failed.append(
                            {
                                "id": item_id,
                                "path": str(target),
                                "error": "MacRunner could not remove all files in this item.",
                            }
                        )
                if removed_any:
                    removed_ids.append(item_id)

            return {
                "ok": True,
                "removed_ids": removed_ids,
                "removed_bytes": removed_bytes,
                "removed_files": removed_files,
                "skipped_in_use": len(skipped_in_use),
                "skipped_in_use_names": list(skipped_in_use.values()),
                "failed": failed,
                "snapshot": self._snapshot_unlocked(setup_active=setup_active),
            }
        finally:
            if gate_acquired:
                self.gate.release("cleanup")
