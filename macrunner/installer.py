"""Install .dmg, .zip and .app sources into the MacRunner library."""

from __future__ import annotations

import os
import shutil
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Any, Callable

from .archive import (
    choose_bundle_name,
    copy_app_bundle,
    extract_zip_to,
    find_app_bundles,
    is_app_bundle_dir,
    validate_bundle_basename,
)
from .bundle import BundleError, BundleInfo, inspect_bundle
from .dmg import DmgError, inspect_dmg
from .installlogs import InstallLogStore
from .library import Library
from .util import MIN_FREE_SPACE_RESERVE_BYTES, AppError, disk_free_bytes, format_bytes, now_iso

LogFn = Callable[[str], None] | None
ProgressFn = Callable[[float, str], None] | None


class InstallError(AppError):
    code = "install_failed"


def _check_cancel(cancel: Callable[[], None] | None) -> None:
    if callable(cancel):
        cancel()


class Installer:
    def __init__(
        self,
        library: Library,
        data_dir: Path,
        log_store: InstallLogStore | None = None,
        free_space_reserve: int | None = None,
    ):
        self.library = library
        self.data_dir = Path(data_dir)
        self.tmp_root = self.data_dir / "tmp"
        self.tmp_root.mkdir(parents=True, exist_ok=True)
        self.logs = log_store if log_store is not None else InstallLogStore(self.data_dir)
        self.free_space_reserve = (
            MIN_FREE_SPACE_RESERVE_BYTES if free_space_reserve is None else max(0, int(free_space_reserve))
        )

    def _check_free_space(self, extra_bytes: int = 0) -> None:
        free = disk_free_bytes(self.data_dir)
        if free is None:
            return
        needed = max(0, int(extra_bytes)) + self.free_space_reserve
        if free < needed:
            raise InstallError(
                f"There is not enough free disk space to install this app. {format_bytes(free)} is free. "
                f"MacRunner needs about {format_bytes(needed)} free, including a small safety margin.",
                code="insufficient_space",
                status=507,
            )

    def _install_space_needed(
        self,
        path: Path,
        move_source: bool = False,
        cancel: Callable[[], None] | None = None,
    ) -> int:
        _check_cancel(cancel)
        try:
            if path.is_dir():
                total = 0
                for root, _dirs, names in os.walk(path, followlinks=False):
                    _check_cancel(cancel)
                    for name in names:
                        candidate = Path(root) / name
                        try:
                            if not candidate.is_symlink() and candidate.is_file():
                                total += candidate.stat().st_size
                        except OSError:
                            continue
                return total
            suffix = path.suffix.lower()
            if suffix == ".zip":
                try:
                    with zipfile.ZipFile(path) as archive:
                        unpacked = sum(
                            max(0, int(info.file_size))
                            for info in archive.infolist()
                            if not info.is_dir()
                        )
                except (OSError, zipfile.BadZipFile):
                    unpacked = path.stat().st_size
                return unpacked * 2
            if suffix == ".dmg":
                return 0 if move_source else path.stat().st_size
        except OSError:
            return 0
        return 0

    def install_path(
        self,
        path: Path,
        *,
        move_source: bool = False,
        log: LogFn = None,
        progress: ProgressFn = None,
        cancel: Callable[[], None] | None = None,
        scope: str = "*",
    ) -> dict[str, Any]:
        _check_cancel(cancel)
        path = Path(path)
        source_name = path.name or "Install"
        kind = "folder" if path.is_dir() else (path.suffix.lower().lstrip(".") or "file")
        log_id = self.logs.start(source_name=source_name, kind=kind, scope=scope)
        self.logs.append(log_id, "Starting install")

        def write_log(message: str) -> None:
            self.logs.append(log_id, message)
            if log:
                log(message)

        try:
            result = self._install_path(path, move_source=move_source, log=write_log, progress=progress, cancel=cancel)
            self.logs.finish(log_id, status="done", app=result.get("app"))
            result["log_id"] = log_id
            return result
        except AppError as exc:
            self.logs.finish(log_id, status="error", error_code=exc.code, error_message=exc.message)
            exc.log_id = log_id  # type: ignore[attr-defined]
            raise
        except Exception as exc:
            self.logs.finish(log_id, status="error", error_code="install_failed", error_message=str(exc) or "Unexpected error")
            raise

    def _install_path(
        self,
        path: Path,
        *,
        move_source: bool,
        log: LogFn = None,
        progress: ProgressFn = None,
        cancel: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        _check_cancel(cancel)
        if not path.exists():
            raise InstallError("The selected file or folder does not exist.")
        needed = self._install_space_needed(path, move_source, cancel)
        if needed > 0:
            self._check_free_space(needed)
        self._progress(progress, 0.05, "Checking the uploaded app…")
        if path.is_dir():
            return self._install_app_directory(path, log=log, progress=progress, cancel=cancel)
        suffix = path.suffix.lower()
        if suffix == ".dmg":
            return self._install_dmg(path, move_source=move_source, log=log, progress=progress, cancel=cancel)
        if suffix == ".zip":
            return self._install_zip(path, log=log, progress=progress, cancel=cancel)
        if suffix == ".app":
            raise InstallError("A .app bundle is a folder. Select the whole .app folder (or upload a DMG or ZIP), not a single file inside it.")
        raise InstallError("Unsupported file type. Choose a .dmg file, a .zip archive, or an .app folder.")

    def _log(self, log: LogFn, message: str) -> None:
        if log:
            log(message)

    def _progress(self, progress: ProgressFn, value: float, message: str) -> None:
        if progress:
            progress(value, message)

    def _new_staging(self) -> Path:
        staging = self.library.staging_root / uuid.uuid4().hex
        staging.mkdir(parents=True, exist_ok=True)
        return staging

    def _identity(self, info: BundleInfo) -> str:
        return info.bundle_id or f"{info.bundle_name}|{info.name}"

    def _finalize(
        self,
        *,
        staging: Path,
        info: BundleInfo,
        source_type: str,
        source_name: str,
        source_file: str | None,
        app_dir: str | None,
        steps: list[str],
        extra_warnings: list[str] | None = None,
        log: LogFn = None,
        progress: ProgressFn = None,
        cancel: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        _check_cancel(cancel)
        bundle_name = validate_bundle_basename(info.bundle_name)
        identity = self._identity(info)
        app_id = self.library.allocate_id(identity, bundle_name, info.bundle_id)
        existing = self.library.get_app(app_id)
        icon_png = info.icon_png
        icon_file = None
        if icon_png and icon_png.startswith(b"\x89PNG\r\n\x1a\n"):
            (staging / "icon.png").write_bytes(icon_png)
            icon_file = "icon.png"
            steps.append("Saved app icon")
        warnings: list[str] = []
        for warning in list(extra_warnings or []) + list(info.warnings):
            if warning not in warnings:
                warnings.append(warning)
        now = now_iso()
        record: dict[str, Any] = {
            "id": app_id,
            "name": info.name,
            "bundle_name": bundle_name,
            "bundle_id": info.bundle_id,
            "version": info.version,
            "build": info.build,
            "min_macos": info.min_macos,
            "executable": info.executable,
            "architectures": list(info.architectures),
            "signed": bool(info.signed),
            "package_type": info.package_type,
            "category": info.category,
            "format": info.format,
            "size_bytes": int(info.size_bytes),
            "file_count": int(info.file_count),
            "dylib_count": len(info.dylibs),
            "fingerprint": info.fingerprint,
            "warnings": warnings,
            "source_type": source_type,
            "source_name": source_name,
            "source_file": source_file,
            "app_dir": app_dir,
            "icon_file": icon_file,
            "added_at": (existing or {}).get("added_at") or now,
            "updated_at": now,
            "last_launched_at": (existing or {}).get("last_launched_at"),
            "run_count": int((existing or {}).get("run_count") or 0),
        }
        self._progress(progress, 0.9, f"Saving {info.name} to the library…")
        _check_cancel(cancel)
        saved = self.library.finalize_install(app_id, staging, record, cancel=cancel)
        # The library save is the last step. A late cancel request must not
        # report a canceled job when the app is already installed.
        steps.append("Added to library")
        try:
            self._progress(progress, 0.98, f"Installed {saved['name']}")
            self._log(log, f"Installed {saved['name']} ({app_id})")
        except Exception:
            pass
        return {"app": saved, "steps": steps, "warnings": warnings}

    def _install_dmg(
        self,
        path: Path,
        *,
        move_source: bool,
        log: LogFn = None,
        progress: ProgressFn = None,
        cancel: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        _check_cancel(cancel)
        path = path.resolve()
        if not path.is_file():
            raise InstallError("The DMG file could not be found.")
        steps = [f"Reading {path.name}"]
        self._log(log, steps[-1])
        self._progress(progress, 0.12, "Reading the DMG and app metadata…")
        inspect_dir = Path(tempfile.mkdtemp(prefix="inspect-", dir=str(self.tmp_root)))
        staging: Path | None = None
        finalized = False
        try:
            try:
                _check_cancel(cancel)
                info, extractor = inspect_dmg(path, workdir=inspect_dir, data_dir=self.data_dir, cancel=cancel)
                _check_cancel(cancel)
            except DmgError as exc:
                if exc.code == "pkg_only_dmg":
                    data = dict(getattr(exc, "data", None) or {})
                    data.update({"source_name": path.name, "source_size": path.stat().st_size})
                    raise InstallError(exc.message, code="pkg_only_dmg", status=exc.status, data=data) from None
                raise
            except BundleError as exc:
                raise InstallError(exc.message, code=exc.code) from None
            steps.append(f"Inspected app bundle with {extractor}")
            steps.append("Read version, architectures, and minimum macOS")
            if not info.bundle_id:
                steps.append("No bundle identifier in Info.plist; using app name as identity")
            self._progress(progress, 0.3, "Read the app metadata. Saving the original DMG…")
            staging = self._new_staging()
            destination = staging / "source.dmg"
            _check_cancel(cancel)
            if move_source:
                try:
                    shutil.move(str(path), str(destination))
                except OSError as exc:
                    raise InstallError(f"MacRunner could not store the uploaded DMG: {exc}", code="copy_failed") from None
            else:
                try:
                    shutil.copy2(path, destination)
                except OSError as exc:
                    raise InstallError(f"MacRunner could not copy the DMG into the library: {exc}", code="copy_failed") from None
            _check_cancel(cancel)
            steps.append("Kept the original DMG for the Mac")
            self._progress(progress, 0.6, "Saved the DMG. Adding the app to the library…")
            result = self._finalize(
                staging=staging,
                info=info,
                source_type="dmg",
                source_name=path.name,
                source_file="source.dmg",
                app_dir=None,
                steps=steps,
                log=log,
                progress=progress,
                cancel=cancel,
            )
            finalized = True
            return result
        finally:
            shutil.rmtree(inspect_dir, ignore_errors=True)
            if not finalized and staging is not None:
                shutil.rmtree(staging, ignore_errors=True)

    def _install_zip(
        self,
        path: Path,
        *,
        log: LogFn = None,
        progress: ProgressFn = None,
        cancel: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        _check_cancel(cancel)
        path = path.resolve()
        try:
            is_zip = zipfile.is_zipfile(path)
        except OSError:
            is_zip = False
        if not is_zip:
            raise InstallError("This file is not a valid ZIP archive.", code="invalid_zip")
        steps = [f"Extracting {path.name}"]
        self._log(log, steps[-1])
        self._progress(progress, 0.15, "Extracting the ZIP archive…")
        staging = self._new_staging()
        finalized = False
        try:
            extracted = staging / "extracted"
            warnings = extract_zip_to(path, extracted, log=log, cancel=cancel)
            _check_cancel(cancel)
            bundles = find_app_bundles(extracted)
            if not bundles:
                raise InstallError(
                    "No .app bundle with a Contents/Info.plist was found in this ZIP archive.",
                    code="no_app_in_archive",
                )
            chosen = bundles[0]
            bundle_name = validate_bundle_basename(chosen.name)
            if len(bundles) > 1:
                wanted = choose_bundle_name([b.name for b in bundles], path.stem)
                for bundle in bundles:
                    if bundle.name == wanted:
                        chosen = bundle
                        bundle_name = chosen.name
                        break
                others = [b.name for b in bundles if b != chosen]
                warnings.append(
                    "This archive contains other apps that MacRunner did not install: " + ", ".join(others[:4])
                )
            steps.append(f"Found {bundle_name}")
            self._progress(progress, 0.35, f"Copying {bundle_name}…")
            _check_cancel(cancel)
            dest_bundle = copy_app_bundle(chosen, staging / "App", bundle_name, cancel=cancel)
            _check_cancel(cancel)
            shutil.rmtree(extracted, ignore_errors=True)
            _check_cancel(cancel)
            info = inspect_bundle(dest_bundle, cancel=cancel)
            _check_cancel(cancel)
            steps.append("Read version, architectures, and minimum macOS")
            self._progress(progress, 0.65, "Read the app metadata. Adding to the library…")
            result = self._finalize(
                staging=staging,
                info=info,
                source_type="zip",
                source_name=path.name,
                source_file=None,
                app_dir="App",
                steps=steps,
                extra_warnings=warnings,
                log=log,
                progress=progress,
                cancel=cancel,
            )
            finalized = True
            return result
        finally:
            if not finalized:
                shutil.rmtree(staging, ignore_errors=True)

    def _install_app_directory(
        self,
        path: Path,
        *,
        log: LogFn = None,
        progress: ProgressFn = None,
        cancel: Callable[[], None] | None = None,
    ) -> dict[str, Any]:
        _check_cancel(cancel)
        path = path.resolve()
        steps: list[str] = []
        if is_app_bundle_dir(path):
            chosen = path
        elif path.name.lower().endswith(".app"):
            raise InstallError("This .app folder has no Contents/Info.plist, so it is not a valid macOS app bundle.", code="invalid_bundle")
        else:
            bundles = find_app_bundles(path, max_depth=3)
            if not bundles:
                raise InstallError(
                    "No .app bundle with a Contents/Info.plist was found in this folder. Select the .app folder itself, a DMG, or a ZIP.",
                    code="no_app_in_folder",
                )
            chosen = bundles[0]
            if len(bundles) > 1:
                wanted = choose_bundle_name([b.name for b in bundles], path.name)
                for bundle in bundles:
                    if bundle.name == wanted:
                        chosen = bundle
                        break
        bundle_name = validate_bundle_basename(chosen.name)
        steps.append(f"Copying {bundle_name}")
        self._log(log, steps[-1])
        self._progress(progress, 0.2, f"Copying {bundle_name}…")
        staging = self._new_staging()
        finalized = False
        try:
            _check_cancel(cancel)
            dest_bundle = copy_app_bundle(chosen, staging / "App", bundle_name, cancel=cancel)
            _check_cancel(cancel)
            self._progress(progress, 0.55, "Reading Info.plist, CPU types, and icon…")
            info = inspect_bundle(dest_bundle, cancel=cancel)
            _check_cancel(cancel)
            steps.append("Read version, architectures, and minimum macOS")
            self._progress(progress, 0.75, "Adding the app to the library…")
            result = self._finalize(
                staging=staging,
                info=info,
                source_type="app",
                source_name=chosen.name,
                source_file=None,
                app_dir="App",
                steps=steps,
                log=log,
                progress=progress,
                cancel=cancel,
            )
            finalized = True
            return result
        finally:
            if not finalized:
                shutil.rmtree(staging, ignore_errors=True)
