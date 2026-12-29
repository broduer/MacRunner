"""Safe archive handling and app bundle helpers."""

from __future__ import annotations

import hashlib
import os
import posixpath
import re
import shutil
import stat
import tarfile
import zipfile
from pathlib import Path
from typing import Any, Callable

from .util import AppError, safe_relative_path

MAX_ZIP_TOTAL_BYTES = 32 * 1024**3
MAX_ZIP_FILES = 250_000
MAX_TAR_TOTAL_BYTES = 64 * 1024**3
MAX_TAR_FILES = 300_000
MAX_TAR_LINK_TARGET = 4096
ZIP_MAGIC = b"PK\x03\x04"


def _check_cancel(cancel: Callable[[], None] | None) -> None:
    if callable(cancel):
        cancel()


def has_zip_magic(path: Path) -> bool:
    try:
        with path.open("rb") as handle:
            head = handle.read(4)
        return head.startswith(ZIP_MAGIC) or head.startswith(b"PK\x05\x06")
    except OSError:
        return False


def is_app_bundle_dir(path: Path) -> bool:
    try:
        return path.is_dir() and path.name.lower().endswith(".app") and (path / "Contents" / "Info.plist").is_file()
    except OSError:
        return False


def find_app_bundles(root: Path, max_depth: int = 4) -> list[Path]:
    """Find .app directories below root without descending into a bundle."""
    root = Path(root)
    found: list[Path] = []
    if is_app_bundle_dir(root):
        return [root]

    def walk(directory: Path, depth: int) -> None:
        if depth > max_depth:
            return
        try:
            entries = sorted(os.scandir(directory), key=lambda entry: entry.name.lower())
        except OSError:
            return
        for entry in entries:
            name = entry.name
            if name in ("__MACOSX", ".Trash", ".Trashes", ".Spotlight-V100", ".fseventsd"):
                continue
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            child = Path(entry.path)
            if name.lower().endswith(".app"):
                if (child / "Contents" / "Info.plist").is_file():
                    found.append(child)
                continue
            if name in (".background", "Contents", "Resources"):
                continue
            walk(child, depth + 1)

    walk(root, 1)
    # Shallow bundles first, then alphabetical.
    found.sort(key=lambda p: (len(p.relative_to(root).parts), p.name.lower()))
    return found


def _normalize_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.lower())


def choose_bundle_name(bundle_names: list[str], hint: str = "") -> str | None:
    """Pick the most likely main app from a list of .app bundle names."""
    if not bundle_names:
        return None
    cleaned: list[str] = []
    for name in bundle_names:
        normalized = name.replace("\\", "/").strip("/")
        parts = normalized.split("/")
        if not normalized or "\x00" in normalized or any(part in ("", ".", "..") for part in parts):
            continue
        if not parts[-1].lower().endswith(".app"):
            continue
        if normalized not in cleaned:
            cleaned.append(normalized)
    if not cleaned:
        return None
    hint_norm = _normalize_name(hint)
    scored = []
    for name in cleaned:
        basename = name.split("/")[-1]
        stem_norm = _normalize_name(basename[:-4] if basename.lower().endswith(".app") else basename)
        match = bool(stem_norm and hint_norm and stem_norm in hint_norm)
        depth = name.count("/")
        if match:
            scored.append((0, -len(stem_norm), depth, name.lower(), name))
        else:
            scored.append((1, depth, len(name), name.lower(), name))
    scored.sort(key=lambda item: (item[0], item[1], item[2], item[3]))
    return scored[0][4]


def bundle_names_from_paths(paths: list[str], max_depth: int = 4) -> list[str]:
    """Find first .app path components in archive entry paths."""
    found: list[str] = []
    for raw in paths:
        path = raw.replace("\\", "/")
        if "\x00" in path or path.startswith("/"):
            continue
        parts = [part for part in path.split("/") if part not in ("",)]
        if not parts or parts[0] == "__MACOSX":
            continue
        for index, part in enumerate(parts):
            if index > max_depth:
                break
            if part.lower().endswith(".app"):
                candidate = "/".join(parts[: index + 1])
                if candidate not in found:
                    found.append(candidate)
                break
    # Prefer bundles closer to the root, then alphabetical.
    found.sort(key=lambda item: (item.count("/"), item.lower()))
    return found


def _safe_zip_mode(info: zipfile.ZipInfo) -> int:
    return (info.external_attr >> 16) & 0xFFFF


def extract_zip_to(
    zip_path: Path,
    dest: Path,
    log: Callable[[str], None] | None = None,
    cancel: Callable[[], None] | None = None,
) -> list[str]:
    """Extract a zip file into dest with path, size, mode and symlink checks."""
    _check_cancel(cancel)
    warnings: list[str] = []
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest.resolve()
    total_bytes = 0
    file_count = 0
    try:
        archive = zipfile.ZipFile(zip_path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise AppError(f"This ZIP file cannot be opened: {exc}", code="invalid_zip") from None
    with archive:
        infos = archive.infolist()
        if len(infos) > MAX_ZIP_FILES:
            raise AppError("This ZIP file contains too many entries (limit 250,000).", code="zip_too_large")
        for info in infos:
            _check_cancel(cancel)
            name = info.filename
            if not name or name.endswith("/"):
                continue
            try:
                relative = safe_relative_path(name)
            except AppError:
                raise AppError("This ZIP file contains an unsafe path.", code="unsafe_zip") from None
            target = (dest / relative).resolve()
            if target != dest_resolved and dest_resolved not in target.parents:
                raise AppError("This ZIP file contains an unsafe path.", code="unsafe_zip")
            mode = _safe_zip_mode(info)
            file_type = stat.S_IFMT(mode)
            is_symlink = file_type == stat.S_IFLNK
            is_dir = file_type == stat.S_IFDIR
            if info.flag_bits & 0x1:
                raise AppError("Password-protected ZIP files are not supported. Use the original DMG instead.", code="encrypted_zip")
            total_bytes += max(0, info.file_size)
            if total_bytes > MAX_ZIP_TOTAL_BYTES:
                raise AppError("This ZIP file expands beyond the 32 GB safety limit.", code="zip_too_large")
            file_count += 1
            if is_dir:
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            if is_symlink:
                link_target = archive.read(info).decode("utf-8", "replace").strip()
                if not link_target or "\x00" in link_target:
                    warnings.append(f"Skipped an invalid symbolic link: {name}")
                    continue
                try:
                    if target.exists() or target.is_symlink():
                        if target.is_dir() and not target.is_symlink():
                            shutil.rmtree(target)
                        else:
                            target.unlink()
                    os.symlink(link_target, target)
                except OSError:
                    # Windows usually needs developer mode for symlinks. Keep a best-effort copy.
                    try:
                        resolved_link = (target.parent / link_target).resolve()
                        if resolved_link.is_file() and dest_resolved in resolved_link.parents:
                            shutil.copyfile(resolved_link, target)
                        else:
                            target.write_text(link_target, encoding="utf-8")
                    except OSError:
                        pass
                    warnings.append(
                        "Symbolic links in this archive could not be preserved on Windows. "
                        "For complex apps, install from the original DMG instead."
                    )
                continue
            try:
                with archive.open(info) as source, target.open("wb") as output:
                    while True:
                        _check_cancel(cancel)
                        chunk = source.read(1024 * 1024)
                        if not chunk:
                            break
                        output.write(chunk)
            except AppError:
                raise
            except (OSError, zipfile.BadZipFile, RuntimeError) as exc:
                raise AppError(f"The ZIP file could not be extracted: {exc}", code="invalid_zip") from None
            _check_cancel(cancel)
            permissions = mode & 0o777
            if permissions:
                try:
                    os.chmod(target, permissions)
                except OSError:
                    pass
            elif target.suffix.lower() in (".sh", ".command"):
                try:
                    os.chmod(target, 0o755)
                except OSError:
                    pass
            if log and file_count % 250 == 0:
                log(f"Extracted {file_count} files…")
    # Deduplicate warnings while keeping order.
    seen: set[str] = set()
    unique = []
    for warning in warnings:
        if warning not in seen:
            seen.add(warning)
            unique.append(warning)
    return unique


def _safe_symlink_target(base_dir: Path, linkname: str) -> str | None:
    value = str(linkname or "").replace("\\", "/")
    if not value or len(value) > MAX_TAR_LINK_TARGET or "\x00" in value:
        return None
    if value.startswith("/") or re.match(r"^[A-Za-z]:", value):
        return None
    base = base_dir.as_posix()
    normalized = posixpath.normpath(posixpath.join("" if base == "." else base, value))
    if normalized in ("", ".", "..") or normalized.startswith("../") or normalized.startswith("/"):
        return None
    if normalized == base:
        return None
    return normalized


def _safe_hardlink_source(linkname: str) -> Path | None:
    value = str(linkname or "").replace("\\", "/")
    if not value or len(value) > MAX_TAR_LINK_TARGET or "\x00" in value:
        return None
    if value.startswith("/") or re.match(r"^[A-Za-z]:", value):
        return None
    normalized = posixpath.normpath(value)
    if normalized in ("", ".", "..") or normalized.startswith("../"):
        return None
    try:
        return safe_relative_path(normalized)
    except AppError:
        return None


def _resolve_symlink_fallback(normalized: str, link_map: dict[str, str]) -> str:
    """Resolve deferred links in every path component; return '' for a loop."""
    current = normalized
    for _ in range(48):
        parts = current.split("/")
        replaced = False
        for index in range(len(parts), 0, -1):
            prefix = "/".join(parts[:index])
            mapped = link_map.get(prefix)
            if mapped is None:
                continue
            suffix = parts[index:]
            candidate = mapped + (("/" + "/".join(suffix)) if suffix else "")
            candidate = posixpath.normpath(candidate)
            if candidate in ("", ".", "..") or candidate.startswith("../") or candidate.startswith("/"):
                return ""
            if candidate == current:
                return ""
            current = candidate
            replaced = True
            break
        if not replaced:
            return current
    return ""


def _remove_target(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _materialize_path(dest: Path, source_rel: Path, target: Path, link_map: dict[str, str], active: set[str]) -> bool:
    """Copy a file or folder, resolving deferred symlinks inside it without following cycles."""
    original_key = source_rel.as_posix()
    key = original_key
    if key in link_map:
        resolved = _resolve_symlink_fallback(link_map[key], link_map)
        if not resolved:
            return False
        source_rel = Path(*resolved.split("/"))
        key = source_rel.as_posix()
        if key == original_key or key in active:
            return False
    if key in active:
        return False
    source = dest / source_rel
    next_active = active | {original_key, key}
    if source.is_dir():
        target.mkdir(parents=True, exist_ok=True)
        try:
            entries = sorted(source.iterdir(), key=lambda item: item.name)
        except OSError:
            return False
        for entry in entries:
            name = entry.name
            if name in ("__MACOSX", ".DS_Store") or name.startswith("._"):
                continue
            child_rel = source_rel / name
            if child_rel.as_posix() in link_map or entry.is_dir():
                _materialize_path(dest, child_rel, target / name, link_map, next_active)
            elif entry.is_file():
                try:
                    shutil.copyfile(entry, target / name)
                    shutil.copymode(entry, target / name)
                except OSError:
                    pass
        prefix = key + "/"
        for link_key in sorted(link_map):
            if not link_key.startswith(prefix):
                continue
            rest = link_key[len(prefix) :]
            if not rest or "/" in rest:
                continue
            if (source / rest).exists() or (source / rest).is_symlink():
                continue
            _materialize_path(dest, Path(link_key), target / rest, link_map, next_active)
        return True
    if source.is_file():
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copyfile(source, target)
            shutil.copymode(source, target)
        except OSError:
            return False
        return True
    return False


def extract_tar_gz_to(tar_path: Path, dest: Path, log: Callable[[str], None] | None = None) -> list[str]:
    """Extract an app tar.gz into dest with path, size, mode and link checks."""
    warnings: list[str] = []
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    dest_resolved = dest.resolve()
    total_bytes = 0
    file_count = 0
    symlinks: list[tuple[Path, str, str]] = []
    hardlinks: list[tuple[Path, Path]] = []

    def unsafe() -> AppError:
        return AppError("This app archive from the Mac contains an unsafe path or link.", code="unsafe_archive")

    try:
        archive = tarfile.open(tar_path, "r:gz")
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise AppError(f"This app archive from the Mac cannot be opened: {exc}", code="invalid_archive") from None
    try:
        with archive:
            for info in archive:
                file_count += 1
                if file_count > MAX_TAR_FILES:
                    raise AppError("This app archive contains too many entries (limit 300,000).", code="archive_too_large")
                raw_name = str(info.name or "").replace("\\", "/")
                while raw_name.startswith("./"):
                    raw_name = raw_name[2:]
                while raw_name.endswith("/"):
                    raw_name = raw_name[:-1]
                if not raw_name or raw_name == ".":
                    continue
                try:
                    relative = safe_relative_path(raw_name)
                except AppError:
                    raise unsafe() from None
                parts = relative.parts
                if any(part == "__MACOSX" or part.startswith("._") for part in parts) or parts[-1] == ".DS_Store":
                    continue
                target = dest / relative
                resolved = target.resolve()
                if resolved != dest_resolved and dest_resolved not in resolved.parents:
                    raise unsafe()
                if info.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                if info.issym():
                    linkname = str(info.linkname or "")
                    normalized = _safe_symlink_target(relative.parent, linkname)
                    if normalized is None:
                        raise unsafe()
                    symlinks.append((relative, linkname, normalized))
                    continue
                if info.islnk():
                    source_rel = _safe_hardlink_source(info.linkname)
                    if source_rel is None:
                        raise unsafe()
                    hardlinks.append((relative, source_rel))
                    continue
                if not info.isfile():
                    raise AppError("This app archive contains an unsupported special file.", code="unsafe_archive")
                total_bytes += max(0, int(info.size or 0))
                if total_bytes > MAX_TAR_TOTAL_BYTES:
                    raise AppError("This app archive expands beyond the 64 GB safety limit.", code="archive_too_large")
                target.parent.mkdir(parents=True, exist_ok=True)
                source = archive.extractfile(info)
                if source is None:
                    raise AppError("This app archive from the Mac is damaged.", code="invalid_archive")
                with source, target.open("wb") as output:
                    shutil.copyfileobj(source, output, length=1024 * 1024)
                permissions = 0o755 if (info.mode & 0o111) else 0o644
                try:
                    os.chmod(target, permissions)
                except OSError:
                    pass
                if log and file_count % 250 == 0:
                    log(f"Extracted {file_count} files…")
    except AppError:
        raise
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise AppError(f"The app archive from the Mac could not be extracted: {exc}", code="invalid_archive") from None

    link_map = {relative.as_posix(): normalized for relative, _linkname, normalized in symlinks}
    failed_symlinks: list[tuple[Path, str]] = []
    for relative, linkname, _normalized in symlinks:
        target = dest / relative
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            _remove_target(target)
            os.symlink(linkname, target)
        except OSError:
            failed_symlinks.append((relative, linkname))
    if failed_symlinks:
        for relative, linkname in sorted(
            failed_symlinks, key=lambda item: (len(item[0].parts), item[0].as_posix())
        ):
            target = dest / relative
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                _remove_target(target)
                if not _materialize_path(dest, relative, target, link_map, set()):
                    target.write_text(linkname, encoding="utf-8")
            except OSError:
                pass
        warnings.append(
            "Symbolic links in this app could not be preserved as links on Windows. "
            "MacRunner copied the linked files and folders instead. Some app features may not work."
        )
    for relative, source_rel in hardlinks:
        target = dest / relative
        source = dest / source_rel
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() and target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            elif target.exists() or target.is_symlink():
                target.unlink()
            if not source.is_file():
                warnings.append(f"Skipped a hard link with a missing target: {relative.as_posix()}")
                continue
            try:
                os.link(source, target)
            except OSError:
                shutil.copyfile(source, target)
            permissions = 0o755 if (source.stat().st_mode & 0o111) else 0o644
            try:
                os.chmod(target, permissions)
            except OSError:
                pass
        except OSError:
            warnings.append(f"Skipped a hard link that could not be created: {relative.as_posix()}")

    seen: set[str] = set()
    unique: list[str] = []
    for warning in warnings:
        if warning not in seen:
            seen.add(warning)
            unique.append(warning)
    return unique


def directory_fingerprint(app_dir: Path, cancel: Callable[[], None] | None = None) -> str:
    """A fast, stable fingerprint for an app bundle directory."""
    _check_cancel(cancel)
    app_dir = Path(app_dir)
    digest = hashlib.sha256()
    digest.update(b"macrunner-bundle-v1\0")
    try:
        entries: list[tuple[str, os.stat_result | None, str]] = []
        for root, dirs, files in os.walk(app_dir, followlinks=False):
            _check_cancel(cancel)
            dirs.sort()
            files.sort()
            root_path = Path(root)
            for name in dirs + files:
                _check_cancel(cancel)
                full = root_path / name
                rel = full.relative_to(app_dir).as_posix()
                try:
                    if full.is_symlink():
                        entries.append((rel, None, os.readlink(full)))
                    else:
                        stat_result = full.lstat()
                        entries.append((rel, stat_result, ""))
                except OSError:
                    continue
        entries.sort(key=lambda item: item[0])
        for rel, stat_result, link_target in entries:
            _check_cancel(cancel)
            if stat_result is None:
                digest.update(f"L\0{rel}\0{link_target}\0".encode("utf-8", "surrogateescape"))
            elif stat.S_ISDIR(stat_result.st_mode):
                digest.update(f"D\0{rel}\0".encode("utf-8", "surrogateescape"))
            else:
                digest.update(f"F\0{rel}\0{stat_result.st_size}\0".encode("utf-8", "surrogateescape"))
        exe = app_dir / "Contents" / "MacOS"
        if exe.is_dir():
            for item in sorted(exe.iterdir()):
                if item.is_file() and not item.is_symlink():
                    digest.update(b"E\0" + item.name.encode("utf-8", "surrogateescape") + b"\0")
                    with item.open("rb") as handle:
                        while True:
                            _check_cancel(cancel)
                            chunk = handle.read(1024 * 1024)
                            if not chunk:
                                break
                            digest.update(chunk)
        _check_cancel(cancel)
    except AppError:
        raise
    except OSError as exc:
        raise AppError(f"MacRunner could not read the app bundle: {exc}", code="bundle_unreadable") from None
    return digest.hexdigest()


def bundle_size(app_dir: Path, cancel: Callable[[], None] | None = None) -> tuple[int, int]:
    _check_cancel(cancel)
    total = 0
    count = 0
    for root, dirs, files in os.walk(app_dir, followlinks=False):
        _check_cancel(cancel)
        for name in files:
            _check_cancel(cancel)
            try:
                full = Path(root) / name
                if full.is_symlink():
                    continue
                total += full.lstat().st_size
                count += 1
            except OSError:
                continue
        count += len(dirs)
    return total, count


def copy_app_bundle(
    src: Path,
    dest_parent: Path,
    bundle_name: str,
    *,
    move: bool = False,
    cancel: Callable[[], None] | None = None,
) -> Path:
    """Copy or move an app bundle to dest_parent/bundle_name."""
    _check_cancel(cancel)
    src = Path(src)
    dest_parent = Path(dest_parent)
    dest_parent.mkdir(parents=True, exist_ok=True)
    dest = dest_parent / bundle_name
    if dest.exists():
        raise AppError(f"A bundle named {bundle_name} already exists in the staging folder.", code="staging_conflict")
    ignore = shutil.ignore_patterns(".DS_Store", "._*")
    if move:
        try:
            _check_cancel(cancel)
            shutil.move(str(src), str(dest))
            _check_cancel(cancel)
            return dest
        except AppError:
            raise
        except OSError:
            pass

    def checked_copy(source: Any, target: Any, *args: Any, **kwargs: Any) -> Any:
        _check_cancel(cancel)
        result = shutil.copy2(source, target, *args, **kwargs)
        _check_cancel(cancel)
        return result

    try:
        shutil.copytree(src, dest, symlinks=True, ignore=ignore, copy_function=checked_copy)
    except AppError:
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        raise
    except (OSError, shutil.Error) as exc:
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        raise AppError(f"MacRunner could not copy the app bundle: {exc}", code="copy_failed") from None
    _check_cancel(cancel)
    return dest


def _archive_filter(info: tarfile.TarInfo) -> tarfile.TarInfo:
    if info.isdir():
        info.mode = 0o755
    elif info.issym() or info.islnk():
        info.mode = 0o777
    elif info.isfile():
        mode = info.mode & 0o777
        if mode & 0o111:
            info.mode = 0o755
        else:
            info.mode = 0o644
        # PNG and ICNS are the only files tiny enough to inspect cheaply for shebangs/Mach-O later.
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    return info


def _mark_macho_and_scripts(source: Path, tarinfo: tarfile.TarInfo) -> tarfile.TarInfo:
    info = _archive_filter(tarinfo)
    if not info.isfile():
        return info
    try:
        if info.size <= 64 * 1024 * 1024:
            with source.open("rb") as handle:
                head = handle.read(1024)
            if len(head) >= 4:
                magic_be = int.from_bytes(head[:4], "big")
                magic_le = int.from_bytes(head[:4], "little")
                if magic_be in (0xCAFEBABE, 0xCAFEBABF, 0xBEBAFECA, 0xBFBAFECA):
                    info.mode = 0o755
                elif magic_le in (0xFEEDFACE, 0xFEEDFACF, 0xCEFAEDFE, 0xCFFAEDFE):
                    info.mode = 0o755
                elif head.startswith(b"#!"):
                    info.mode = 0o755
        # Frameworks and helpers often hold executable binaries with no file extension.
        parts = Path(tarinfo.name).parts
        if "MacOS" in parts or "Helpers" in parts or "Helper" in parts or "XPCServices" in parts or "Frameworks" in parts:
            lower_name = Path(tarinfo.name).name.lower()
            if "." not in lower_name and info.mode == 0o644:
                info.mode = 0o755
    except OSError:
        pass
    return info


def make_app_archive(
    app_dir: Path,
    bundle_name: str,
    tar_path: Path,
    cancel: Callable[[], None] | None = None,
) -> Path:
    # The cancel callback may raise when stopping an archive job.
    """Create a tar.gz of an app bundle for upload to a Mac, keeping modes and symlinks."""
    app_dir = Path(app_dir)
    tar_path = Path(tar_path)
    tar_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        _check_cancel(cancel)
        with tarfile.open(tar_path, "w:gz", compresslevel=6) as archive:
            for root, dirs, files in os.walk(app_dir, followlinks=False):
                _check_cancel(cancel)
                dirs.sort()
                files.sort()
                root_path = Path(root)
                rel_root = root_path.relative_to(app_dir)
                if rel_root == Path("."):
                    arc_root = bundle_name
                else:
                    arc_root = f"{bundle_name}/{rel_root.as_posix()}"
                archive.add(root_path, arcname=arc_root, recursive=False, filter=_archive_filter)
                for name in files:
                    _check_cancel(cancel)
                    source = root_path / name
                    arcname = f"{bundle_name}/{rel_root.as_posix()}/{name}" if rel_root != Path(".") else f"{bundle_name}/{name}"
                    archive.add(source, arcname=arcname, recursive=False, filter=lambda ti, src=source: _mark_macho_and_scripts(src, ti))
                    _check_cancel(cancel)
                # Symbolic links to directories appear in dirs with os.walk when followlinks=False.
                for name in list(dirs):
                    source = root_path / name
                    if source.is_symlink():
                        target = os.readlink(source)
                        arcname = f"{bundle_name}/{rel_root.as_posix()}/{name}" if rel_root != Path(".") else f"{bundle_name}/{name}"
                        info = tarfile.TarInfo(arcname)
                        info.type = tarfile.SYMTYPE
                        info.linkname = target
                        info.mode = 0o777
                        info.mtime = int(source.lstat().st_mtime)
                        archive.addfile(info)
                        dirs.remove(name)
        _check_cancel(cancel)
    except AppError:
        try:
            tar_path.unlink()
        except OSError:
            pass
        raise
    except OSError as exc:
        try:
            tar_path.unlink()
        except OSError:
            pass
        raise AppError(f"MacRunner could not archive the app for upload: {exc}", code="archive_failed") from None
    return tar_path


def validate_bundle_basename(name: str) -> str:
    """Bundle names are used in shell scripts on the Mac; keep them strict and safe."""
    if (
        not isinstance(name, str)
        or not name.lower().endswith(".app")
        or "/" in name
        or "\\" in name
        or "\x00" in name
        or any(ord(ch) < 32 for ch in name)
        or name in (".app", "..app")
        or len(name) > 200
    ):
        raise AppError("The app bundle has an unsupported name.", code="invalid_bundle_name")
    return name


def app_arch_compatibility(app_architectures: list[str], mac_arch: str | None) -> dict[str, Any]:
    """Describe whether an app's architectures fit the connected Mac."""
    archs = [str(a) for a in (app_architectures or []) if a]
    mac = (mac_arch or "").strip().lower()
    if not archs or mac not in ("arm64", "x86_64"):
        return {"compatible": True, "level": "unknown", "message": ""}
    if mac == "x86_64":
        if any(a in ("x86_64", "i386") for a in archs):
            return {"compatible": True, "level": "ok", "message": ""}
        return {
            "compatible": False,
            "level": "error",
            "message": "This app is built for Apple Silicon only. The connected Mac has an Intel CPU.",
        }
    # Apple Silicon host.
    if any(a in ("arm64", "arm64e", "universal") for a in archs):
        return {"compatible": True, "level": "ok", "message": ""}
    if any(a in ("x86_64", "i386") for a in archs):
        return {
            "compatible": True,
            "level": "warn",
            "message": "This is an Intel app. It needs Rosetta 2 on an Apple Silicon Mac.",
        }
    return {"compatible": True, "level": "unknown", "message": ""}
