"""Tests for bringing an installed app back from the Mac."""

from __future__ import annotations

import http.client
import io
import json
import os
import subprocess
import tarfile
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from macrunner import archive as archive_module
from macrunner import cli
from macrunner.archive import extract_tar_gz_to
from macrunner.installer import InstallError, Installer
from macrunner.library import Library
from macrunner.remote import CommandResult, MacHost, RemoteError, validate_mac_app_path
from macrunner.runtime import RuntimeOffline
from macrunner.server import ACCESS_KEY_HEADER, AppContext, make_server
from macrunner.transfer import TransferManager, TransferError
from macrunner.util import AppError


def app_plist(name: str = "Demo", bundle_id: str = "com.example.demo") -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleIdentifier</key><string>{bundle_id}</string>
  <key>CFBundleName</key><string>{name}</string>
  <key>CFBundleShortVersionString</key><string>1.2.3</string>
  <key>CFBundleExecutable</key><string>{name}</string>
</dict>
</plist>
"""


def make_app_bundle(parent: Path, name: str = "Demo", bundle_id: str = "com.example.demo") -> Path:
    bundle = parent / f"{name}.app"
    contents = bundle / "Contents"
    (contents / "MacOS").mkdir(parents=True)
    (contents / "Resources").mkdir(parents=True)
    (contents / "Info.plist").write_text(app_plist(name, bundle_id), encoding="utf-8")
    exe = contents / "MacOS" / name
    exe.write_text("#!/bin/sh\necho demo\n", encoding="utf-8")
    exe.chmod(0o755)
    (contents / "Resources" / "note.txt").write_text("demo resource", encoding="utf-8")
    return bundle


def tar_bytes_for(bundle: Path) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        archive.add(bundle, arcname=bundle.name)
    return buffer.getvalue()


def tar_single_file(name: str, data: bytes) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        info = tarfile.TarInfo(name)
        info.size = len(data)
        info.mode = 0o644
        archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


class MacReturnHost:
    def __init__(self, archive_bytes: bytes = b"", apps: list[dict] | None = None):
        self.archive_bytes = archive_bytes
        self.apps = list(
            apps
            if apps is not None
            else [
                {
                    "name": "Demo.app",
                    "path": "/Applications/Demo.app",
                    "folder": "/Applications",
                    "modified_at": "2026-12-23T12:00:00Z",
                }
            ]
        )
        self.truncated = False
        self.fail_list: Exception | None = None
        self.fail_download: Exception | None = None
        self.downloaded: list[tuple[str, Path]] = []

    def list_mac_apps(self):
        if self.fail_list:
            raise self.fail_list
        return {"apps": self.apps, "count": len(self.apps), "truncated": self.truncated}

    def download_app(self, remote_path, local_archive):
        if self.fail_download:
            raise self.fail_download
        target = Path(local_archive)
        self.downloaded.append((remote_path, target))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(self.archive_bytes)
        return {"size_bytes": len(self.archive_bytes), "archive_path": str(target), "name": Path(remote_path).name}


class ReturnRuntime:
    def __init__(self, host: MacReturnHost):
        self.host = host
        self.checks = 0
        self.invalidated = 0

    def require_online(self):
        self.checks += 1
        return {"online": True}

    def get_host(self):
        return self.host

    def invalidate(self):
        self.invalidated += 1


class ValidateMacAppPathTests(unittest.TestCase):
    def test_valid_paths_are_canonical(self):
        cases = (
            ("/Applications/Demo.app", "/Applications/Demo.app", "Demo.app"),
            ("/Applications/Demo.app/", "/Applications/Demo.app", "Demo.app"),
            ("  /Applications/My App (2).app  ", "/Applications/My App (2).app", "My App (2).app"),
            ("~/Applications/Tool-1_x.app", "~/Applications/Tool-1_x.app", "Tool-1_x.app"),
            ("/Applications/Café & Co.app", "/Applications/Café & Co.app", "Café & Co.app"),
        )
        for raw, canonical, name in cases:
            with self.subTest(raw=raw):
                self.assertEqual(validate_mac_app_path(raw), (canonical, name))

    def test_invalid_paths_are_rejected(self):
        cases = (
            "",
            "   ",
            None,
            "/Applications",
            "/Applications/",
            "Applications/Demo.app",
            "/Applications/../evil.app",
            "/Applications/sub/Demo.app",
            "/tmp/Demo.app",
            "~/Applications/Demo.txt",
            "/Applications/.app",
            "/Applications/..app",
            "/Applications/Bad:Name.app",
            '/Applications/Bad"Name.app',
            "/Applications/Bad\\Name.app",
            "/Applications/Bad\nName.app",
            "/Applications/-Demo.app",
            "/Applications/CON.app",
            "/Applications/com1.helper.app",
            "/Applications/NUL.app",
            "~/Applications/" + "x" * 250 + ".app",
        )
        for raw in cases:
            with self.subTest(raw=raw):
                with self.assertRaises(RemoteError) as ctx:
                    validate_mac_app_path(raw)
                self.assertEqual(ctx.exception.code, "invalid_app_path")


class MacHostAppTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.host = MacHost(host="192.168.1.20", port=22, user="me", key_path="", tmp_dir=self.root / "tmp")
        self.host.ssh_path = "ssh"

    def tearDown(self):
        self._tmp.cleanup()

    def test_list_mac_apps_parses_sorts_dedupes_and_skips_invalid(self):
        stdout = "\n".join(
            [
                "MACRUNNER_APPS_V1",
                "1700000000\t/Applications/Old.app",
                "1700000100\t~/Applications/New.app/",
                "garbage line",
                "1700000200\t/Applications/../Evil.app",
                "1700000300\t/Applications/Broken:Name.app",
                "1700000400\t/Applications/Old.app",
                "1700000500\t/Applications/Mid.app",
                "MACRUNNER_APPS_END",
            ]
        )
        with mock.patch.object(self.host, "run", return_value=CommandResult(0, stdout, "")) as run:
            result = self.host.list_mac_apps()
        script = run.call_args.args[0]
        self.assertIn("/Applications", script)
        self.assertIn('"$HOME/Applications"', script)
        self.assertIn('"$HOME/Applications/"*', script)
        self.assertIn('APP="~/Applications/${APP#"$HOME/Applications/"}"', script)
        self.assertIn("-iname '*.app'", script)
        self.assertIn("find", script)
        self.assertEqual(run.call_args.kwargs.get("timeout"), 60)
        self.assertFalse(result["truncated"])
        self.assertEqual(result["count"], 3)
        self.assertEqual([item["name"] for item in result["apps"]], ["Mid.app", "Old.app", "New.app"])
        old = next(item for item in result["apps"] if item["name"] == "Old.app")
        self.assertEqual(old["modified_at"], "2023-11-14T22:20:00Z")
        self.assertEqual(old["folder"], "/Applications")
        new = next(item for item in result["apps"] if item["name"] == "New.app")
        self.assertEqual(new["folder"], "~/Applications")
        self.assertTrue(all("modified_ts" not in item for item in result["apps"]))

    def test_list_mac_apps_marks_truncated_at_limit(self):
        stdout = "MACRUNNER_APPS_V1\n" + "\n".join(
            f"{1700000000 + index}\t/Applications/App{index}.app" for index in range(4)
        ) + "\nMACRUNNER_APPS_END"
        with mock.patch.object(self.host, "run", return_value=CommandResult(0, stdout, "")), mock.patch(
            "macrunner.remote.MAX_MAC_APPS", 2
        ):
            result = self.host.list_mac_apps()
        self.assertTrue(result["truncated"])
        self.assertEqual(result["count"], 2)
        self.assertEqual([item["name"] for item in result["apps"]], ["App3.app", "App2.app"])

    def test_list_mac_apps_errors(self):
        cases = (
            (CommandResult(1, "", "MACRUNNER_ERROR:SSH failed"), "SSH failed"),
            (CommandResult(0, "", ""), "did not return an app list"),
            (CommandResult(0, "MACRUNNER_APPS_V1\n1700000000\t/Applications/Demo.app\n", ""), "ended early"),
        )
        for result, expected in cases:
            with self.subTest(expected=expected), mock.patch.object(self.host, "run", return_value=result):
                with self.assertRaises(RemoteError) as ctx:
                    self.host.list_mac_apps()
                self.assertIn(expected, ctx.exception.message)

    def test_download_app_streams_tar_gz(self):
        target = self.root / "out" / "Demo.app.tar.gz"

        def fake_popen(args, **kwargs):
            kwargs["stdout"].write(b"fake-tar-gz")
            proc = mock.Mock()
            proc.returncode = 0
            proc.communicate.return_value = (b"", b"")
            return proc

        with mock.patch("macrunner.remote.subprocess.Popen", side_effect=fake_popen) as popen:
            result = self.host.download_app("/Applications/My App.app", target)
        self.assertEqual(target.read_bytes(), b"fake-tar-gz")
        self.assertEqual(result["name"], "My App.app")
        self.assertEqual(result["size_bytes"], len(b"fake-tar-gz"))
        args = popen.call_args.args[0]
        self.assertEqual(args[0], "ssh")
        self.assertIn("me@192.168.1.20", args)
        script = args[-1]
        self.assertIn("SRC='/Applications/My App.app'", script)
        self.assertIn("Contents/Info.plist", script)
        self.assertIn('COPYFILE_DISABLE=1 tar -C "$PARENT" -czf - -- "$NAME"', script)

    def test_download_app_uses_home_expression(self):
        target = self.root / "tool.tar.gz"

        def fake_popen(args, **kwargs):
            kwargs["stdout"].write(b"tar")
            proc = mock.Mock()
            proc.returncode = 0
            proc.communicate.return_value = (b"", b"")
            return proc

        with mock.patch("macrunner.remote.subprocess.Popen", side_effect=fake_popen) as popen:
            self.host.download_app("~/Applications/Tool.app", target)
        script = popen.call_args.args[0][-1]
        self.assertIn("SRC=\"$HOME\"/'Applications/Tool.app'", script)

    def test_download_app_remote_error_cleans_target(self):
        target = self.root / "Demo.app.tar.gz"
        target.write_bytes(b"old")

        def fake_popen(args, **kwargs):
            kwargs["stdout"].write(b"")
            proc = mock.Mock()
            proc.returncode = 44
            proc.communicate.return_value = (
                b"",
                b"MACRUNNER_ERROR:MacRunner could not find that app in Applications on the Mac.\n",
            )
            return proc

        with mock.patch("macrunner.remote.subprocess.Popen", side_effect=fake_popen):
            with self.assertRaises(RemoteError) as ctx:
                self.host.download_app("/Applications/Demo.app", target)
        self.assertIn("could not find that app", ctx.exception.message)
        self.assertFalse(target.exists())

    def test_download_app_timeout_cleans_target(self):
        target = self.root / "Demo.app.tar.gz"

        procs: list[mock.Mock] = []

        def fake_popen(args, **kwargs):
            kwargs["stdout"].write(b"partial")
            proc = mock.Mock()
            proc.communicate.side_effect = subprocess.TimeoutExpired(cmd="ssh", timeout=1)
            procs.append(proc)
            return proc

        with mock.patch("macrunner.remote.subprocess.Popen", side_effect=fake_popen):
            with self.assertRaises(RemoteError) as ctx:
                self.host.download_app("/Applications/Demo.app", target)
        self.assertIn("timed out", ctx.exception.message)
        self.assertTrue(procs[0].kill.called)
        self.assertFalse(target.exists())

    def test_download_app_empty_output_is_an_error(self):
        target = self.root / "Demo.app.tar.gz"

        def fake_popen(args, **kwargs):
            proc = mock.Mock()
            proc.returncode = 0
            proc.communicate.return_value = (b"", b"")
            return proc

        with mock.patch("macrunner.remote.subprocess.Popen", side_effect=fake_popen):
            with self.assertRaises(RemoteError) as ctx:
                self.host.download_app("/Applications/Demo.app", target)
        self.assertIn("did not send the app files", ctx.exception.message)
        self.assertFalse(target.exists())

    def test_download_app_rejects_invalid_path_before_ssh(self):
        target = self.root / "evil.tar.gz"
        with mock.patch("macrunner.remote.subprocess.Popen") as popen:
            with self.assertRaises(RemoteError) as ctx:
                self.host.download_app("/tmp/Evil.app", target)
        self.assertEqual(ctx.exception.code, "invalid_app_path")
        self.assertFalse(popen.called)
        self.assertFalse(target.exists())


def _add_dir(archive: tarfile.TarFile, name: str) -> None:
    info = tarfile.TarInfo(name.rstrip("/") + "/")
    info.type = tarfile.DIRTYPE
    info.mode = 0o755
    archive.addfile(info)


def _add_file(archive: tarfile.TarFile, name: str, data: bytes, mode: int = 0o644) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = mode
    archive.addfile(info, io.BytesIO(data))


def _add_symlink(archive: tarfile.TarFile, name: str, target: str) -> None:
    info = tarfile.TarInfo(name)
    info.type = tarfile.SYMTYPE
    info.linkname = target
    info.mode = 0o777
    archive.addfile(info)


def _add_hardlink(archive: tarfile.TarFile, name: str, target: str) -> None:
    info = tarfile.TarInfo(name)
    info.type = tarfile.LNKTYPE
    info.linkname = target
    info.mode = 0o644
    archive.addfile(info)


def _add_fifo(archive: tarfile.TarFile, name: str) -> None:
    info = tarfile.TarInfo(name)
    info.type = tarfile.FIFOTYPE
    info.mode = 0o600
    archive.addfile(info)


class ExtractTarGzTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.counter = 0

    def tearDown(self):
        self._tmp.cleanup()

    def make_tar(self, populate) -> Path:
        self.counter += 1
        path = self.root / f"archive-{self.counter}.tar.gz"
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            populate(archive)
        path.write_bytes(buffer.getvalue())
        return path

    def test_extracts_bundle_with_links_modes_and_skips_apple_metadata(self):
        def populate(archive):
            _add_dir(archive, "Demo.app/")
            _add_dir(archive, "Demo.app/Contents/")
            _add_file(archive, "Demo.app/Contents/Info.plist", b"<plist/>")
            _add_file(archive, "Demo.app/Contents/MacOS/Demo", b"#!/bin/sh\n", 0o755)
            _add_file(archive, "Demo.app/Contents/Resources/readme.txt", b"hello")
            _add_symlink(archive, "Demo.app/Contents/Resources/alias.txt", "readme.txt")
            _add_hardlink(
                archive,
                "Demo.app/Contents/Resources/hard.txt",
                "Demo.app/Contents/Resources/readme.txt",
            )
            _add_file(archive, "__MACOSX/Demo.app/._Info.plist", b"junk")
            _add_file(archive, "Demo.app/Contents/._Info.plist", b"junk")
            _add_file(archive, "Demo.app/Contents/.DS_Store", b"junk")

        tar_path = self.make_tar(populate)
        dest = self.root / "extract"
        warnings = extract_tar_gz_to(tar_path, dest)
        self.assertIsInstance(warnings, list)
        self.assertEqual((dest / "Demo.app" / "Contents" / "Info.plist").read_bytes(), b"<plist/>")
        self.assertEqual((dest / "Demo.app" / "Contents" / "Resources" / "hard.txt").read_bytes(), b"hello")
        alias = dest / "Demo.app" / "Contents" / "Resources" / "alias.txt"
        if alias.is_symlink():
            self.assertEqual(os.readlink(alias), "readme.txt")
        else:
            self.assertEqual(alias.read_text(encoding="utf-8"), "hello")
        self.assertFalse((dest / "__MACOSX").exists())
        self.assertFalse((dest / "Demo.app" / "Contents" / "._Info.plist").exists())
        self.assertFalse((dest / "Demo.app" / "Contents" / ".DS_Store").exists())
        if os.name != "nt":
            mode = (dest / "Demo.app" / "Contents" / "MacOS" / "Demo").stat().st_mode
            self.assertTrue(mode & 0o111)

    def test_leading_dot_slash_entries_are_accepted(self):
        def populate(archive):
            _add_dir(archive, "./Demo.app/")
            _add_file(archive, "./Demo.app/Contents/Info.plist", b"<plist/>")

        dest = self.root / "dot-slash"
        extract_tar_gz_to(self.make_tar(populate), dest)
        self.assertEqual((dest / "Demo.app" / "Contents" / "Info.plist").read_bytes(), b"<plist/>")

    def test_unsafe_entries_are_rejected(self):
        cases = {
            "parent_file": lambda ar: _add_file(ar, "../evil.txt", b"evil"),
            "parent_dir": lambda ar: _add_dir(ar, "../evil/"),
            "absolute_file": lambda ar: _add_file(ar, "/tmp/evil.txt", b"evil"),
            "embedded_parent": lambda ar: _add_file(ar, "Demo.app/../../evil.txt", b"evil"),
            "backslash_parent": lambda ar: _add_file(ar, "Demo.app\\..\\..\\evil.txt", b"evil"),
            "symlink_parent": lambda ar: _add_symlink(ar, "Demo.app/Contents/Resources/escape", "../../../../evil"),
            "symlink_absolute": lambda ar: _add_symlink(ar, "Demo.app/Contents/Resources/escape", "/etc/passwd"),
            "symlink_self": lambda ar: _add_symlink(ar, "Demo.app/Contents/Resources/self", "."),
            "hardlink_parent": lambda ar: _add_hardlink(
                ar, "Demo.app/Contents/Resources/evil", "../evil.txt"
            ),
            "hardlink_absolute": lambda ar: _add_hardlink(
                ar, "Demo.app/Contents/Resources/evil", "/etc/passwd"
            ),
            "fifo": lambda ar: _add_fifo(ar, "Demo.app/Contents/fifo"),
        }
        for label, populate in cases.items():
            with self.subTest(case=label):
                dest = self.root / f"bad-{label}"
                with self.assertRaises(AppError) as ctx:
                    extract_tar_gz_to(self.make_tar(populate), dest)
                self.assertEqual(ctx.exception.code, "unsafe_archive")
                self.assertFalse((self.root / "evil.txt").exists())
                self.assertFalse((self.root / "evil").exists())

    def test_invalid_archive_is_reported(self):
        path = self.root / "broken.tar.gz"
        path.write_bytes(b"not a gzip archive")
        with self.assertRaises(AppError) as ctx:
            extract_tar_gz_to(path, self.root / "out")
        self.assertEqual(ctx.exception.code, "invalid_archive")

    def test_size_and_entry_limits(self):
        big = self.make_tar(lambda ar: _add_file(ar, "Demo.app/Contents/big.bin", b"x" * 10))
        with mock.patch.object(archive_module, "MAX_TAR_TOTAL_BYTES", 5):
            with self.assertRaises(AppError) as ctx:
                extract_tar_gz_to(big, self.root / "too-big")
        self.assertEqual(ctx.exception.code, "archive_too_large")

        many = self.make_tar(
            lambda ar: (_add_dir(ar, "Demo.app/"), _add_file(ar, "Demo.app/Contents/a.txt", b"a"))
        )
        with mock.patch.object(archive_module, "MAX_TAR_FILES", 1):
            with self.assertRaises(AppError) as ctx:
                extract_tar_gz_to(many, self.root / "too-many")
        self.assertEqual(ctx.exception.code, "archive_too_large")

    def test_symlink_and_hardlink_fallback_on_windows(self):
        def populate(archive):
            _add_dir(archive, "Demo.app/Contents/Resources/")
            _add_file(archive, "Demo.app/Contents/Resources/real.txt", b"data")
            _add_symlink(archive, "Demo.app/Contents/Resources/alias.txt", "real.txt")
            _add_symlink(archive, "Demo.app/Contents/Resources/chain.txt", "alias.txt")
            _add_hardlink(
                archive,
                "Demo.app/Contents/Resources/copy.txt",
                "Demo.app/Contents/Resources/real.txt",
            )

        tar_path = self.make_tar(populate)
        dest = self.root / "fallback"
        with mock.patch("macrunner.archive.os.symlink", side_effect=OSError("denied")), mock.patch(
            "macrunner.archive.os.link", side_effect=OSError("denied")
        ):
            warnings = extract_tar_gz_to(tar_path, dest)
        resources = dest / "Demo.app" / "Contents" / "Resources"
        self.assertEqual((resources / "alias.txt").read_text(encoding="utf-8"), "data")
        self.assertEqual((resources / "chain.txt").read_text(encoding="utf-8"), "data")
        self.assertEqual((resources / "copy.txt").read_text(encoding="utf-8"), "data")
        self.assertEqual(sum(1 for warning in warnings if "Symbolic links" in warning), 1)

    def test_framework_directory_symlink_fallback_materializes_copies(self):
        framework = "Demo.app/Contents/Frameworks/F.framework"

        def populate(archive):
            _add_dir(archive, framework + "/Versions/A/Resources/")
            _add_file(archive, framework + "/Versions/A/F", b"framework binary", 0o755)
            _add_file(archive, framework + "/Versions/A/Resources/info.txt", b"resources")
            _add_symlink(archive, framework + "/Versions/Current", "A")
            _add_symlink(archive, framework + "/F", "Versions/Current/F")
            _add_symlink(archive, framework + "/Resources", "Versions/Current/Resources")

        tar_path = self.make_tar(populate)
        dest = self.root / "framework"
        with mock.patch("macrunner.archive.os.symlink", side_effect=OSError("denied")):
            warnings = extract_tar_gz_to(tar_path, dest)
        base = dest / framework
        self.assertTrue((base / "Versions" / "Current").is_dir())
        self.assertEqual((base / "Versions" / "Current" / "F").read_bytes(), b"framework binary")
        self.assertEqual((base / "F").read_bytes(), b"framework binary")
        self.assertEqual((base / "Resources" / "info.txt").read_text(encoding="utf-8"), "resources")
        self.assertTrue(any("copied the linked files and folders" in warning for warning in warnings))


class TransferManagerReturnTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / "data"
        self.bundle = make_app_bundle(self.root / "source")
        self.archive_bytes = tar_bytes_for(self.bundle)
        self.host = MacReturnHost(self.archive_bytes)
        self.runtime = ReturnRuntime(self.host)
        self.library = Library(self.data_dir)
        self.installer = Installer(self.library, self.data_dir)
        self.manager = TransferManager(self.data_dir, self.runtime, uploads=None, installer=self.installer)

    def tearDown(self):
        self._tmp.cleanup()

    def test_list_mac_apps_delegates_and_filters(self):
        self.host.apps = [
            {"name": "Demo.app", "path": "/Applications/Demo.app", "folder": "/Applications"},
            {"name": "Missing path"},
            "bad",
        ]
        result = self.manager.list_mac_apps()
        self.assertTrue(result["ok"])
        self.assertEqual(result["apps"], [{"name": "Demo.app", "path": "/Applications/Demo.app", "folder": "/Applications"}])
        self.assertEqual(result["count"], 1)
        self.assertEqual(self.runtime.checks, 1)
        self.host.fail_list = RemoteError("offline")
        with self.assertRaises(RemoteError):
            self.manager.list_mac_apps()
        self.assertEqual(self.runtime.invalidated, 1)

    def test_import_mac_app_downloads_extracts_installs_and_cleans_up(self):
        result = self.manager.import_mac_app("/Applications/Demo.app/")
        self.assertTrue(result["ok"])
        self.assertEqual(result["source"], "mac")
        self.assertEqual(result["remote_path"], "/Applications/Demo.app")
        self.assertEqual(result["app"]["name"], "Demo")
        self.assertEqual(result["app"]["bundle_id"], "com.example.demo")
        self.assertEqual(result["app"]["version"], "1.2.3")
        self.assertRegex(result["app"]["id"], r"^[a-f0-9]{12}$")
        self.assertRegex(result["log_id"], r"^[a-f0-9]{16}$")
        self.assertEqual(result["warnings"], [])
        self.assertEqual(self.runtime.checks, 1)
        self.assertEqual(self.host.downloaded[0][0], "/Applications/Demo.app")
        self.assertRegex(self.host.downloaded[0][1].parent.name, r"^return-")
        stored = self.library.list_apps()
        self.assertEqual([item["name"] for item in stored], ["Demo"])
        bundle_dir = self.library.bundle_path(stored[0])
        self.assertIsNotNone(bundle_dir)
        self.assertEqual((bundle_dir / "Contents" / "Resources" / "note.txt").read_text(encoding="utf-8"), "demo resource")
        log = self.installer.logs.read(result["log_id"])
        self.assertIsNotNone(log)
        self.assertEqual(log["log"]["status"], "done")
        self.assertEqual(log["log"]["source_name"], "Demo.app")
        self.assertEqual(log["log"]["app_name"], "Demo")
        self.assertEqual(list((self.data_dir / "tmp" / "transfers").glob("return-*")), [])

    def test_import_mac_app_replaces_existing_app(self):
        first = self.manager.import_mac_app("/Applications/Demo.app")
        second = self.manager.import_mac_app("/Applications/Demo.app")
        self.assertEqual(first["app"]["id"], second["app"]["id"])
        self.assertEqual(len(self.library.list_apps()), 1)

    def test_import_requires_installer(self):
        manager = TransferManager(self.root / "data2", self.runtime, uploads=None)
        with self.assertRaises(TransferError) as ctx:
            manager.import_mac_app("/Applications/Demo.app")
        self.assertEqual(ctx.exception.code, "install_unavailable")
        self.assertEqual(ctx.exception.status, 500)
        self.assertEqual(self.host.downloaded, [])

    def test_import_rejects_invalid_path(self):
        with self.assertRaises(RemoteError) as ctx:
            self.manager.import_mac_app("/tmp/Demo.app")
        self.assertEqual(ctx.exception.code, "invalid_app_path")
        self.assertEqual(self.runtime.checks, 0)
        self.assertEqual(self.host.downloaded, [])

    def test_import_remote_error_invalidates_and_cleans_up(self):
        self.host.fail_download = RemoteError("SSH login was rejected.")
        with self.assertRaises(RemoteError) as ctx:
            self.manager.import_mac_app("/Applications/Demo.app")
        self.assertIn("SSH login was rejected", ctx.exception.message)
        self.assertEqual(self.runtime.invalidated, 1)
        self.assertEqual(self.library.list_apps(), [])
        self.assertEqual(list((self.data_dir / "tmp" / "transfers").glob("return-*")), [])

    def test_import_wrong_archive_is_rejected_and_cleaned_up(self):
        self.host.archive_bytes = tar_single_file("Readme.txt", b"hello")
        with self.assertRaises(TransferError) as ctx:
            self.manager.import_mac_app("/Applications/Demo.app")
        self.assertEqual(ctx.exception.code, "invalid_app_bundle")
        self.assertIn("complete Demo.app bundle", ctx.exception.message)
        self.assertEqual(self.library.list_apps(), [])
        self.assertEqual(list((self.data_dir / "tmp" / "transfers").glob("return-*")), [])

    def test_import_unsafe_archive_is_rejected_and_cleaned_up(self):
        self.host.archive_bytes = tar_single_file("../evil.txt", b"evil")
        with self.assertRaises(TransferError) as ctx:
            self.manager.import_mac_app("/Applications/Demo.app")
        self.assertEqual(ctx.exception.code, "unsafe_archive")
        self.assertEqual(ctx.exception.status, 400)
        self.assertFalse((self.root / "evil.txt").exists())
        self.assertEqual(list((self.data_dir / "tmp" / "transfers").glob("return-*")), [])


class MacReturnApiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / "data"
        self.app = AppContext(self.data_dir)
        self.server = make_server("127.0.0.1", 0, app_context=self.app)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        try:
            self.app.runtime.close()
        finally:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(5)
            self._tmp.cleanup()

    def request(self, method: str, path: str, payload=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            body = json.dumps(payload).encode("utf-8") if payload is not None else None
            headers = {ACCESS_KEY_HEADER: self.server.access_key}
            if body is not None:
                headers["Content-Type"] = "application/json"
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            raw = response.read()
            return response.status, (json.loads(raw.decode("utf-8")) if raw else None)
        finally:
            connection.close()

    def use_host(self, host: MacReturnHost):
        self.app.runtime.require_online = mock.Mock(return_value={"online": True})
        self.app.runtime.get_host = lambda *args, **kwargs: host
        self.invalidate = mock.Mock()
        self.app.runtime.invalidate = self.invalidate

    def test_mac_apps_api_lists_and_returns_app(self):
        bundle = make_app_bundle(self.root / "source")
        host = MacReturnHost(tar_bytes_for(bundle))
        self.use_host(host)

        status, listing = self.request("GET", "/api/transfer/mac-apps")
        self.assertEqual(status, 200, listing)
        self.assertEqual(listing["apps"][0]["path"], "/Applications/Demo.app")
        self.assertEqual(listing["count"], 1)
        self.assertFalse(listing["truncated"])

        status, result = self.request("POST", "/api/transfer/mac-app", {"path": "/Applications/Demo.app"})
        self.assertEqual(status, 200, result)
        self.assertTrue(result["ok"])
        self.assertEqual(result["app"]["name"], "Demo")
        self.assertEqual(result["source"], "mac")
        self.assertRegex(result["log_id"], r"^[a-f0-9]{16}$")
        self.assertEqual(result["warnings"], [])
        self.assertEqual(host.downloaded[0][0], "/Applications/Demo.app")

        status, apps = self.request("GET", "/api/apps")
        self.assertEqual(status, 200)
        self.assertEqual([item["name"] for item in apps["apps"]], ["Demo"])
        status, overview = self.request("GET", "/api/overview")
        self.assertEqual(status, 200)
        self.assertEqual(overview["counts"]["apps"], 1)
        status, log = self.request("GET", f"/api/install/logs/{result['log_id']}")
        self.assertEqual(status, 200)
        self.assertEqual(log["log"]["status"], "done")

    def test_mac_app_api_validates_requests(self):
        host = MacReturnHost()
        self.use_host(host)
        for body in ({}, {"path": ""}, {"path": "   "}, {"path": 5}):
            with self.subTest(body=body):
                status, data = self.request("POST", "/api/transfer/mac-app", body)
                self.assertEqual(status, 400, data)
                self.assertEqual(data["error"]["code"], "bad_request")
        status, data = self.request("POST", "/api/transfer/mac-app", {"path": "/tmp/Evil.app"})
        self.assertEqual(status, 400, data)
        self.assertEqual(data["error"]["code"], "invalid_app_path")
        self.assertEqual(host.downloaded, [])

    def test_mac_apps_endpoints_report_offline_runtime(self):
        self.app.runtime.require_online = mock.Mock(
            side_effect=RuntimeOffline("The macOS VM is stopped.")
        )
        for method, path, body in (
            ("GET", "/api/transfer/mac-apps", None),
            ("POST", "/api/transfer/mac-app", {"path": "/Applications/Demo.app"}),
        ):
            with self.subTest(path=path):
                status, data = self.request(method, path, body)
                self.assertGreaterEqual(status, 400)
                self.assertEqual(data["error"]["code"], "runtime_offline")
                self.assertIn("macOS VM is stopped", data["error"]["message"])

    def test_mac_app_api_remote_error_invalidates_runtime(self):
        host = MacReturnHost()
        host.fail_download = RemoteError("SSH login was rejected.")
        self.use_host(host)
        status, data = self.request("POST", "/api/transfer/mac-app", {"path": "/Applications/Demo.app"})
        self.assertGreaterEqual(status, 400)
        self.assertEqual(data["error"]["code"], "remote_error")
        self.assertIn("SSH login was rejected", data["error"]["message"])
        self.assertTrue(self.invalidate.called)
        self.assertEqual(list((self.data_dir / "tmp" / "transfers").glob("return-*")), [])

    def test_mac_app_api_install_failure_includes_log_id(self):
        bundle = make_app_bundle(self.root / "source")
        host = MacReturnHost(tar_bytes_for(bundle))
        self.use_host(host)
        log_id = self.app.install_logs.start(source_name="Demo.app", kind="folder")
        self.app.install_logs.finish(
            log_id, status="error", error_code="invalid_bundle", error_message="Demo bundle is not valid."
        )
        error = InstallError("Demo bundle is not valid.", code="invalid_bundle")
        error.log_id = log_id  # type: ignore[attr-defined]
        with mock.patch.object(self.app.installer, "install_path", side_effect=error):
            status, data = self.request("POST", "/api/transfer/mac-app", {"path": "/Applications/Demo.app"})
        self.assertEqual(status, 400, data)
        self.assertEqual(data["error"]["code"], "invalid_bundle")
        self.assertEqual(data["error"]["data"]["log_id"], log_id)
        status, log = self.request("GET", f"/api/install/logs/{log_id}")
        self.assertEqual(status, 200)
        self.assertEqual(log["log"]["status"], "error")
        self.assertEqual(list((self.data_dir / "tmp" / "transfers").glob("return-*")), [])

    def test_static_ui_has_mac_app_picker_hooks(self):
        for path, markers in (
                (
                    "/static/app.js",
                    (
                        "./mac-picker.js",
                        "open-mac-app-picker",
                        "restoreInstallModal",
                    ),
                ),
                (
                    "/static/mac-picker.js",
                    (
                        "createMacPickerController",
                        "openMacAppPicker",
                        "return-mac-app",
                        "mac-app-list",
                        "/api/transfer/mac-apps",
                        "/api/transfer/mac-app",
                        "Get an app from the Mac",
                        "Bring app to library",
                        "mac-app-search",
                        "mac-app-return-error",
                        "error.logId",
                    ),
                ),
                ("/static/styles.css", (".mac-app-list", ".mac-app-row", ".transfer-mac-row", ".mac-app-return-error")),
            ):
            with self.subTest(path=path):
                connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
                try:
                    connection.request("GET", path, headers={ACCESS_KEY_HEADER: self.server.access_key})
                    response = connection.getresponse()
                    body = response.read().decode("utf-8")
                finally:
                    connection.close()
                self.assertEqual(response.status, 200)
                for marker in markers:
                    self.assertIn(marker, body)


class FakeTransfers:
    def __init__(self, apps=None, result=None, error=None):
        self.apps = list(apps or [])
        self.result = result or {
            "ok": True,
            "app": {"id": "abc123def456", "name": "Demo", "version": "1.2.3"},
            "log_id": "0123456789abcdef",
            "remote_path": "/Applications/Demo.app",
            "source": "mac",
            "warnings": [],
        }
        self.error = error
        self.list_calls = 0
        self.imported: list[str] = []

    def list_mac_apps(self):
        self.list_calls += 1
        return {"ok": True, "apps": self.apps, "count": len(self.apps), "truncated": False}

    def import_mac_app(self, remote_path):
        self.imported.append(remote_path)
        if self.error:
            raise self.error
        return self.result


class FakeCliContext:
    def __init__(self, transfers: FakeTransfers):
        self.transfers = transfers
        self.closed = 0

    def close(self):
        self.closed += 1


class MacReturnCliTests(unittest.TestCase):
    def make_context(self, apps=None, result=None, error=None):
        transfers = FakeTransfers(apps=apps, result=result, error=error)
        context = FakeCliContext(transfers)
        return context, transfers

    def test_parser_exposes_mac_apps_and_return_app(self):
        parser = cli.build_parser()
        self.assertEqual(parser.parse_args(["mac-apps", "--json"]).func, cli.cmd_mac_apps)
        parsed = parser.parse_args(["return-app", "Demo.app", "--json"])
        self.assertEqual(parsed.app, "Demo.app")
        self.assertTrue(parsed.json)
        self.assertEqual(parsed.func, cli.cmd_return_app)

    def test_mac_apps_table_and_json(self):
        apps = [
            {
                "name": "Demo.app",
                "path": "/Applications/Demo.app",
                "folder": "/Applications",
                "modified_at": "2026-12-23T12:30:00Z",
            },
            {"name": "Tool.app", "path": "~/Applications/Tool.app", "folder": "~/Applications", "modified_at": ""},
        ]
        context, _transfers = self.make_context(apps=apps)
        out = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=context), redirect_stdout(out):
            code = cli.main(["mac-apps"])
        self.assertEqual(code, 0)
        text = out.getvalue()
        self.assertIn("Demo.app", text)
        self.assertIn("Tool.app", text)
        self.assertIn("return-app", text)

        context, _transfers = self.make_context(apps=apps)
        out = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=context), redirect_stdout(out):
            code = cli.main(["mac-apps", "--json"])
        self.assertEqual(code, 0)
        data = json.loads(out.getvalue())
        self.assertEqual([item["name"] for item in data["apps"]], ["Demo.app", "Tool.app"])

    def test_mac_apps_empty_and_truncated_note(self):
        context, transfers = self.make_context(apps=[])
        out = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=context), redirect_stdout(out):
            self.assertEqual(cli.main(["mac-apps"]), 0)
        self.assertIn("No apps found", out.getvalue())

        transfers.apps = [{"name": "Demo.app", "path": "/Applications/Demo.app", "folder": "/Applications"}]
        with mock.patch.object(transfers, "list_mac_apps", return_value={"apps": transfers.apps, "truncated": True}):
            out = io.StringIO()
            with mock.patch("macrunner.cli._context", return_value=context), redirect_stdout(out):
                self.assertEqual(cli.main(["mac-apps"]), 0)
        self.assertIn("Showing the 300 newest apps", out.getvalue())

    def test_return_app_resolves_name_and_prints_result(self):
        apps = [
            {"name": "Other.app", "path": "/Applications/Other.app", "folder": "/Applications"},
            {"name": "Demo.app", "path": "/Applications/Demo.app", "folder": "/Applications"},
        ]
        context, transfers = self.make_context(apps=apps)
        out = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=context), redirect_stdout(out):
            code = cli.main(["return-app", "demo"])
        self.assertEqual(code, 0)
        text = out.getvalue()
        self.assertEqual(transfers.imported, ["/Applications/Demo.app"])
        self.assertEqual(transfers.list_calls, 1)
        self.assertIn("Added Demo 1.2.3 to the library.", text)
        self.assertIn("ID: abc123def456", text)
        self.assertIn("Copied from: /Applications/Demo.app", text)
        self.assertIn("Install log: 0123456789abcdef", text)

    def test_return_app_accepts_path_and_json_without_listing(self):
        context, transfers = self.make_context()
        context.transfers.result = {
            "ok": True,
            "app": {"id": "abc123def456", "name": "Custom", "version": ""},
            "log_id": "",
            "remote_path": "/Applications/Custom.app",
            "source": "mac",
            "warnings": ["Some app features may not work."],
        }
        out = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=context), redirect_stdout(out):
            code = cli.main(["return-app", "/Applications/Custom.app/", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(transfers.list_calls, 0)
        self.assertEqual(transfers.imported, ["/Applications/Custom.app/"])
        self.assertEqual(json.loads(out.getvalue())["remote_path"], "/Applications/Custom.app")

        out = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=context), redirect_stdout(out):
            self.assertEqual(cli.main(["return-app", "/Applications/Custom.app"]), 0)
        self.assertIn("Added Custom to the library.", out.getvalue())
        self.assertIn("Note: Some app features may not work.", out.getvalue())

    def test_return_app_reports_missing_and_ambiguous_matches(self):
        context, transfers = self.make_context(apps=[])
        err = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=context), redirect_stderr(err):
            self.assertEqual(cli.main(["return-app", "Nope"]), 1)
        self.assertIn("No app on the Mac matches", err.getvalue())
        self.assertEqual(transfers.imported, [])

        apps = [
            {"name": "Demo Pro.app", "path": "/Applications/Demo Pro.app", "folder": "/Applications"},
            {"name": "Demo Lite.app", "path": "/Applications/Demo Lite.app", "folder": "/Applications"},
        ]
        context, transfers = self.make_context(apps=apps)
        err = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=context), redirect_stderr(err):
            self.assertEqual(cli.main(["return-app", "Demo"]), 1)
        self.assertIn("More than one app on the Mac matches", err.getvalue())
        self.assertIn("Demo Lite.app", err.getvalue())
        self.assertEqual(transfers.imported, [])

    def test_return_app_reports_transfer_error(self):
        context, _transfers = self.make_context(error=AppError("MacRunner could not unpack Demo.app.", code="invalid_app_archive"))
        err = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=context), redirect_stderr(err):
            self.assertEqual(cli.main(["return-app", "/Applications/Demo.app"]), 1)
        self.assertIn("MacRunner could not unpack Demo.app.", err.getvalue())

    def test_pkg_only_guide_mentions_get_app_from_mac_and_return_app(self):
        err = io.StringIO()
        with redirect_stderr(err):
            cli._print_pkg_only_guide({"packages": ["Install Demo.pkg"]})
        text = err.getvalue()
        self.assertIn("Get app from Mac", text)
        self.assertIn("macrunner return-app <App>", text)


if __name__ == "__main__":
    unittest.main()
