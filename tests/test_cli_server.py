"""Tests for CLI commands that use the running MacRunner server."""

from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from macrunner import cli
from macrunner.installer import InstallError
from macrunner.server import AppContext, make_server
from macrunner.util import AppError


def make_record(app_id: str = "aaaaaaaaaaaa", name: str = "App One", **overrides) -> dict:
    record = {
        "id": app_id,
        "name": name,
        "bundle_name": f"{name}.app",
        "bundle_id": f"com.example.{app_id}",
        "version": "1.0",
        "architectures": ["arm64"],
        "min_macos": "13.0",
        "size_bytes": 1024,
        "fingerprint": "a" * 64,
        "app_dir": "app",
    }
    record.update(overrides)
    return record


class FakeLibrary:
    def __init__(self, records: list[dict]):
        self.records = {record["id"]: dict(record) for record in records}
        self.removed: list[str] = []
        self.apps_root = Path("/data/apps")

    def list_apps(self) -> list[dict]:
        return [dict(record) for record in self.records.values()]

    def get_app(self, app_id: str) -> dict | None:
        record = self.records.get(app_id)
        return dict(record) if record else None

    def find_app(self, identifier: str) -> dict | None:
        wanted = identifier.strip().lower()
        for record in self.records.values():
            if identifier == record["id"]:
                return dict(record)
        for record in self.records.values():
            if str(record.get("bundle_id") or "").lower() == wanted:
                return dict(record)
        for record in self.records.values():
            if str(record.get("name") or "").lower() == wanted:
                return dict(record)
        for record in self.records.values():
            if str(record.get("bundle_name") or "").lower() in (wanted, wanted + ".app"):
                return dict(record)
        return None

    def remove_app(self, app_id: str) -> None:
        self.removed.append(app_id)
        self.records.pop(app_id, None)


class FakeRuntime:
    def __init__(self, library: FakeLibrary):
        self.library = library
        self.launch_calls: list[str] = []
        self.quit_calls: list[str] = []
        self.remove_calls: list[str] = []
        self.launch_error: Exception | None = None
        self.step_delay = 0.0
        self.config_changes = 0
        self.start_vm_calls = 0
        self.stop_vm_calls: list[float | None] = []
        self.start_vm_result = {"pid": 4321, "already_running": False, "log_path": "/data/logs/qemu.log"}
        self.stop_vm_result = {
            "was_running": True,
            "forced": False,
            "shutdown": "cleanly",
            "timeout_seconds": 30,
        }
        self.connection_status: dict = {
            "online": True,
            "macos": {"version": "14.5", "arch": "arm64", "hostname": "mac-test"},
            "ssh": {"user": "tester", "host": "mac-test", "port": 22},
            "vm": {"running": True, "pid": 4321, "started_at": "2026-12-30T00:00:00Z"},
        }
        self.doctor_report: dict = {
            "checks": [{"id": "vm", "label": "VM", "detail": "Running", "status": "ok"}],
            "summary": {"ok": 1, "warns": 0, "fails": 0},
        }

    def launch(self, app_id: str, *, progress=None, cancel_event=None) -> dict:
        self.launch_calls.append(app_id)
        if self.launch_error is not None:
            raise self.launch_error
        record = self.library.get_app(app_id) or {"id": app_id, "name": "App"}
        events = [
            {"phase": "starting_vm", "message": "Starting the macOS VM…"},
            {"phase": "copying", "message": "Copying App to the Mac…", "bytes_done": 0, "bytes_total": 10 * 1024 * 1024},
            {"phase": "copying", "message": "Copying App to the Mac…", "bytes_done": 5 * 1024 * 1024, "bytes_total": 10 * 1024 * 1024},
            {"phase": "copying", "message": "Copying App to the Mac…", "bytes_done": 10 * 1024 * 1024, "bytes_total": 10 * 1024 * 1024},
            {"phase": "launching", "message": "Opening App on the Mac…"},
        ]
        if callable(progress):
            for event in events:
                progress(event)
                if self.step_delay:
                    time.sleep(self.step_delay)
        return {
            "app": record,
            "installed_now": True,
            "started_vm": True,
            "compatibility": {"level": "ok", "message": ""},
        }

    def quit(self, app_id: str) -> dict:
        self.quit_calls.append(app_id)
        return {}

    def remove_remote(self, app_id: str) -> dict:
        self.remove_calls.append(app_id)
        return {"remote_removed": True}

    def test_connection(self) -> dict:
        return dict(self.connection_status)

    def status(self, refresh: bool = False, cfg=None, setup=None) -> dict:
        return dict(self.connection_status)

    def doctor(self, refresh: bool = False) -> dict:
        return dict(self.doctor_report)

    def config_changed(self) -> None:
        self.config_changes += 1

    def start_vm(self) -> dict:
        self.start_vm_calls += 1
        return dict(self.start_vm_result)

    def stop_vm(self, timeout=None) -> dict:
        self.stop_vm_calls.append(timeout)
        return dict(self.stop_vm_result)

    def invalidate(self) -> None:
        pass

    def close(self) -> None:
        pass


class FakeTransfers:
    def __init__(self):
        self.apps = [
            {
                "name": "Mac App.app",
                "path": "/Applications/Mac App.app",
                "folder": "/Applications",
                "modified_at": "2026-12-29T10:00:00Z",
            }
        ]
        self.list_calls = 0
        self.import_calls: list[str] = []
        self.import_error: Exception | None = None
        self.uploads = None
        self.download_root: Path | None = None
        self.send_calls: list[dict] = []
        self.send_error: Exception | None = None
        self.download_files: dict[str, tuple[str, bytes]] = {}
        self.prepare_calls: list[str] = []
        self.prepare_error: Exception | None = None
        self.downloads: dict[str, tuple[str, bytes]] = {}

    def list_mac_apps(self) -> dict:
        self.list_calls += 1
        return {"apps": [dict(item) for item in self.apps], "truncated": False}

    def import_mac_app(self, remote_path: str) -> dict:
        self.import_calls.append(remote_path)
        if self.import_error is not None:
            raise self.import_error
        return {
            "app": make_record("eeeeeeeeeeee", "Mac App", version="2.0"),
            "remote_path": remote_path,
            "log_id": "aaaaaaaaaaaaaaaa",
            "warnings": ["Sample note"],
        }

    def send_uploaded(self, session_id: str, folder: str = "MacRunner") -> dict:
        meta, source, _directory = self.uploads.prepare_commit(session_id)
        content = source.read_bytes()
        filename = str(meta.get("filename") or source.name or "file")
        self.send_calls.append(
            {"session_id": session_id, "folder": folder, "filename": filename, "content": content}
        )
        if self.send_error is not None:
            raise self.send_error
        self.uploads.discard(session_id)
        return {
            "ok": True,
            "filename": filename,
            "size_bytes": len(content),
            "remote_path": f"~/{folder}/{filename}",
            "folder": folder,
        }

    def prepare_download(self, remote_path: str) -> dict:
        self.prepare_calls.append(remote_path)
        if self.prepare_error is not None:
            raise self.prepare_error
        entry = self.download_files.get(remote_path)
        if entry is None:
            raise AppError("This file was not found on the Mac.", code="transfer_not_found", status=404)
        filename, data = entry
        token = "a" * 24
        self.downloads[token] = (filename, data)
        return {"ok": True, "token": token, "filename": filename, "size_bytes": len(data)}

    def download_path(self, token: str):
        entry = self.downloads.get(token)
        if entry is None:
            raise AppError("This download expired. Prepare it again.", code="transfer_not_found", status=404)
        filename, data = entry
        assert self.download_root is not None
        self.download_root.mkdir(parents=True, exist_ok=True)
        path = self.download_root / f"{token}.bin"
        path.write_bytes(data)
        return path, {"filename": filename, "size_bytes": len(data)}

    def discard_download(self, token: str) -> None:
        self.downloads.pop(token, None)


class FakeStorage:
    def __init__(self):
        self.cleaned: list[list[str] | None] = []
        self.payload = {
            "items": [{"id": "tmp", "bytes": 2048, "safe_to_remove": True, "label": "Temp files"}],
            "total_reclaimable_bytes": 2048,
        }
        self.clean_result = {
            "removed_bytes": 2048,
            "removed_files": 2,
            "removed_ids": ["tmp"],
            "failed": [],
            "snapshot": {"total_reclaimable_bytes": 0},
        }

    def snapshot(self, setup_active: bool = False) -> dict:
        return dict(self.payload)

    def clean(self, ids=None, setup_active: bool = False) -> dict:
        self.cleaned.append(ids)
        return dict(self.clean_result)


class FakePreflight:
    def __init__(self):
        self.calls: list[dict] = []
        self.next_result: dict | None = None
        self.next_error: Exception | None = None

    def run(self, app_id=None, *, all_apps=False, recheck_failed=False, app_ids=None) -> dict:
        self.calls.append(
            {"app_id": app_id, "all_apps": all_apps, "recheck_failed": recheck_failed, "app_ids": app_ids}
        )
        if self.next_error is not None:
            raise self.next_error
        if self.next_result is not None:
            return self.next_result
        result: dict = {"ok": True, "lines": ["PASS Host reachable: mac answered."], "summary": {"passed": 1, "failed": 0}}
        if all_apps or recheck_failed:
            result["app_summary"] = {"total": 1, "passed": 1, "failed": 0}
        return result

    def all_apps_snapshot(self):
        return [], None

    def all_apps_history(self):
        return []

    def history(self):
        return []

    def last_result(self):
        return None


class FakeInstaller:
    def __init__(self, record: dict):
        self.record = record
        self.calls: list[dict] = []
        self.fail_mode = ""
        self.step_delay = 0.0

    def install_path(self, path, *, move_source=False, log=None, progress=None, cancel=None, **_kwargs) -> dict:
        path = Path(path)
        snapshot: dict = {"path": path, "move_source": move_source, "is_dir": path.is_dir(), "files": {}}
        if path.is_file():
            snapshot["files"][path.name] = path.read_bytes()
        elif path.is_dir():
            for item in sorted(path.rglob("*")):
                if item.is_file():
                    snapshot["files"][item.relative_to(path).as_posix()] = item.read_bytes()
        self.calls.append(snapshot)
        if callable(log):
            log(f"Checking {path.name}…")
        if self.step_delay:
            time.sleep(self.step_delay)
        if callable(progress):
            progress(0.5, "Installing Demo App…")
        if self.step_delay:
            time.sleep(self.step_delay)
        if callable(cancel):
            cancel()
        if self.fail_mode == "pkg":
            error = InstallError(
                "This DMG contains a .pkg installer (Install Demo.pkg), not an .app bundle.",
                code="pkg_only_dmg",
                data={"packages": ["Install Demo.pkg"]},
            )
            error.log_id = "fedcba9876543210"  # type: ignore[attr-defined]
            raise error
        return {"app": dict(self.record), "warnings": ["Sample warning"], "log_id": "0123456789abcdef"}


class FakeQemu:
    def __init__(self):
        self.lines_calls: list[int] = []
        self.command = "qemu-system-x86_64 -machine q35"
        self.log_text = "qemu log line\n"

    def logs(self, lines: int = 80) -> str:
        self.lines_calls.append(lines)
        return self.log_text

    def command_preview(self) -> str:
        return self.command


class FakeProvisioner:
    LABELS = {"sonoma": "macOS Sonoma (14)", "sequoia": "macOS Sequoia (15)", "tahoe": "macOS Tahoe (26)"}

    def __init__(self):
        self.status_state = {
            "status": "done",
            "ready": True,
            "running": False,
            "macos_version": "sonoma",
            "macos_label": "macOS Sonoma (14)",
            "disk_gb": 80,
            "message": "The local macOS VM is ready.",
            "steps": [],
            "error": None,
            "current_step": None,
            "current_macos_version": "sonoma",
            "checks": {},
            "preflight": {},
            "updated_at": "2026-12-30T00:00:00Z",
            "macos_versions": [],
        }
        self.start_calls: list[tuple] = []
        self.import_calls: list[tuple] = []
        self.cancel_calls = 0
        self.finish_after_polls = 0
        self.import_error: Exception | None = None
        self.vm_dir = Path("/data/vm")

    def status(self, cfg=None) -> dict:
        state = dict(self.status_state)
        if state.get("running") and self.finish_after_polls:
            self.finish_after_polls -= 1
            if self.finish_after_polls == 0:
                self.status_state = {
                    **self.status_state,
                    "status": "done",
                    "ready": True,
                    "running": False,
                    "message": "The local macOS VM is ready.",
                    "steps": [
                        {"id": "prepare", "label": "Prepare tools", "status": "done", "message": "Tools ready."},
                        {"id": "download", "label": "Download macOS", "status": "done", "message": "Downloaded."},
                    ],
                }
                state = dict(self.status_state)
        return state

    def start(self, version: str, disk_gb: int, force: bool = False) -> dict:
        self.start_calls.append((version, disk_gb, force))
        self.finish_after_polls = 2
        self.status_state = {
            **self.status_state,
            "status": "running",
            "ready": False,
            "running": True,
            "macos_version": version,
            "macos_label": self.LABELS.get(version, version),
            "disk_gb": disk_gb,
            "message": "Preparing…",
            "steps": [
                {"id": "prepare", "label": "Prepare tools", "status": "done", "message": "Tools ready."},
                {"id": "download", "label": "Download macOS", "status": "active", "message": "Downloading", "progress": {"done": 5, "total": 10}},
            ],
        }
        return dict(self.status_state)

    def import_existing(self, folder: str, macos_version: str | None = None) -> dict:
        self.import_calls.append((folder, macos_version))
        if self.import_error is not None:
            raise self.import_error
        self.status_state = {
            **self.status_state,
            "status": "done",
            "ready": True,
            "running": False,
            "macos_version": macos_version or "sequoia",
            "macos_label": self.LABELS.get(macos_version or "sequoia", "macOS Sequoia (15)"),
            "disk_gb": 96,
            "message": "Your macOS VM is ready from imported files.",
            "steps": [],
        }
        return dict(self.status_state)

    def cancel(self) -> dict:
        self.cancel_calls += 1
        self.finish_after_polls = 0
        self.status_state = {**self.status_state, "status": "canceled", "ready": False, "running": False, "message": "Setup canceled."}
        return dict(self.status_state)

    def is_running(self) -> bool:
        return bool(self.status_state.get("running"))


class FakeBackups:
    def __init__(self, backups_dir: Path):
        self.dir = Path(backups_dir)
        self.backups: list[dict] = []
        self.operation_state: dict | None = None
        self.polls = 0
        self._pending: dict | None = None
        self.fail_message = ""
        self.create_calls: list[str | None] = []
        self.restore_calls: list[str] = []
        self.remove_calls: list[str] = []
        self.cancel_calls = 0

    def snapshot(self) -> dict:
        if self.operation_state and self.operation_state.get("status") == "running":
            self.polls += 1
            if self.polls >= 2:
                self._finish()
        return {
            "backups": [dict(item) for item in self.backups],
            "total_bytes": sum(int(item.get("bytes") or 0) for item in self.backups),
            "dir": str(self.dir),
            "storage": {
                "used_bytes": 2048,
                "free_bytes": 1024 ** 3,
                "keep_count": 0,
                "limit_bytes": 0,
                "over_limit": False,
            },
            "operation": dict(self.operation_state) if self.operation_state else None,
        }

    def _finish(self) -> None:
        pending = self._pending or {}
        if self.fail_message:
            self.operation_state = {
                "action": pending.get("action", "backup"),
                "status": "error",
                "error": {"code": "backup_failed", "message": self.fail_message},
            }
            return
        if pending.get("action") == "restore":
            self.operation_state = {
                "action": "restore",
                "status": "done",
                "message": "Restored.",
                "restored": {"id": pending["id"], "label": "Before update", "bytes": 2048},
                "safety_backup": {"id": "20261230-120000-aaaaaa", "label": "Safety backup", "bytes": 2048},
                "checksum": {"verified": True, "algorithm": "sha256"},
                "cleanup": {"pruned": [], "warning": ""},
            }
            return
        backup = {
            "id": "20261230-120000-abcdef",
            "label": pending.get("label") or "Backup 1",
            "bytes": 2048,
            "sha256": "abc123",
            "created_at": "2026-12-30T00:00:00Z",
        }
        self.backups = [backup]
        self.operation_state = {
            "action": "backup",
            "status": "done",
            "message": "Backup created.",
            "backup": dict(backup),
            "cleanup": {"pruned": [{"id": "old", "label": "Old", "bytes": 512}], "warning": "Tight space."},
        }

    def start_create(self, label=None) -> dict:
        self.create_calls.append(label)
        self.polls = 0
        self._pending = {"action": "backup", "label": label}
        self.operation_state = {
            "action": "backup",
            "status": "running",
            "phase": "copying",
            "message": "Copying VM disk",
            "bytes_done": 1024,
            "bytes_total": 2048,
            "progress": 0.5,
        }
        return dict(self.operation_state)

    def start_restore(self, backup_id: str) -> dict:
        self.restore_calls.append(backup_id)
        self.polls = 0
        self._pending = {"action": "restore", "id": backup_id}
        self.operation_state = {
            "action": "restore",
            "status": "running",
            "phase": "verify",
            "message": "Restoring VM disk",
            "progress": 0.25,
        }
        return dict(self.operation_state)

    def remove(self, backup_id: str) -> dict:
        self.remove_calls.append(backup_id)
        removed = next(
            (item for item in self.backups if item["id"] == backup_id),
            {"id": backup_id, "label": "Backup", "bytes": 0},
        )
        self.backups = [item for item in self.backups if item["id"] != backup_id]
        return dict(removed)

    def cancel(self) -> dict:
        self.cancel_calls += 1
        if self.operation_state and self.operation_state.get("status") == "running":
            self.operation_state = {**self.operation_state, "status": "canceled", "message": "Canceled."}
        return self.operation_state or {}

    def operation_active(self) -> bool:
        return bool(self.operation_state and self.operation_state.get("status") in ("running", "canceling"))


class FakeDisk:
    def __init__(self):
        self.resize_calls: list[int] = []
        self.info_state = {
            "disk_path": "/data/vm/macOS.qcow2",
            "disk_format": "qcow2",
            "virtual_size_bytes": 80 * 1024 ** 3,
            "actual_size_bytes": 10 * 1024 ** 3,
            "vm_running": False,
            "available": True,
            "reason": "",
        }
        self.check_result = {"ok": True, "output": "No errors were found."}
        self.compact_result = {"before_bytes": 1024, "after_bytes": 512, "reclaimed_bytes": 512}
        self.resize_result = {
            "old_virtual_size_bytes": 80 * 1024 ** 3,
            "new_virtual_size_bytes": 120 * 1024 ** 3,
            "note": "Restart the VM after resizing.",
        }

    def info(self) -> dict:
        return dict(self.info_state)

    def check(self) -> dict:
        return dict(self.check_result)

    def compact(self) -> dict:
        return dict(self.compact_result)

    def resize(self, size_gb: int) -> dict:
        self.resize_calls.append(size_gb)
        return dict(self.resize_result)


class CliServerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.records = [make_record("aaaaaaaaaaaa", "App One"), make_record("bbbbbbbbbbbb", "App Two")]
        self.library = FakeLibrary(self.records)
        self.runtime = FakeRuntime(self.library)
        self.preflight = FakePreflight()
        self.installer = FakeInstaller(make_record("abcdef012345", "Demo App"))
        self.transfers = FakeTransfers()
        self.storage = FakeStorage()
        self._env = mock.patch.dict(os.environ, {"MACRUNNER_HOME": str(self.data_dir)})
        self._env.start()
        self.app = AppContext(self.data_dir)
        self.app.library = self.library
        self.app.runtime = self.runtime
        self.app.launch_jobs.runtime = self.runtime
        self.app.preflight = self.preflight
        self.app.install_jobs.installer = self.installer
        self.app.transfers = self.transfers
        self.transfers.uploads = self.app.uploads
        self.transfers.download_root = self.data_dir / "fake-downloads"
        self.app.storage = self.storage
        self.qemu = FakeQemu()
        self.provisioner = FakeProvisioner()
        self.backups = FakeBackups(self.data_dir / "vm" / "backups")
        self.disk = FakeDisk()
        self.app.qemu = self.qemu
        self.app.provisioner = self.provisioner
        self.app.backups = self.backups
        self.app.disk = self.disk
        self.server = make_server("127.0.0.1", 0, app_context=self.app)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        (self.data_dir / "server_state.json").write_text(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "port": self.port,
                    "host": "127.0.0.1",
                    "url": f"http://127.0.0.1:{self.port}/",
                    "access_key": self.server.access_key,
                }
            ),
            encoding="utf-8",
        )

    def tearDown(self):
        try:
            self.app.close()
        finally:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(5)
            self._env.stop()
            time.sleep(0.05)
            self._tmp.cleanup()

    def _run(self, argv: list[str]) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(argv)
        return code, out.getvalue(), err.getvalue()

    def _server(self) -> dict[str, str]:
        server = cli._live_server()
        self.assertIsNotNone(server)
        return server  # type: ignore[return-value]

    def _get(self, path: str) -> dict:
        return cli._server_api(self._server(), "GET", path)

    def _upload_session(self, name: str, data: bytes = b"payload") -> str:
        session = self.app.uploads.create("file", name)
        session_id = str(session["session_id"])
        self.app.uploads.write_chunk(session_id, None, 0, io.BytesIO(data), len(data), total=len(data))
        return session_id

    def test_help_mentions_the_running_server(self):
        parser = cli.build_parser()
        help_text = parser.format_help()
        self.assertIn("use the running server", help_text)
        for command in (
            "install", "logs", "list", "launch", "quit", "remove", "preflight", "doctor", "diagnostics",
            "support-bundle", "runtime", "vm", "send", "receive", "jobs", "cleanup", "mac-apps", "return-app", "queue",
        ):
            self.assertIn(command, help_text)
        for command in (
            "install", "logs", "list", "launch", "quit", "remove", "preflight", "doctor", "diagnostics",
            "support-bundle", "runtime", "vm", "send", "receive", "jobs", "cleanup", "mac-apps", "return-app",
        ):
            help_out = io.StringIO()
            with redirect_stdout(help_out), self.assertRaises(SystemExit) as caught:
                parser.parse_args([command, "--help"])
            self.assertEqual(caught.exception.code, 0)
            self.assertIn("Uses the running MacRunner server when it is up.", help_out.getvalue())

    def test_list_uses_the_running_server(self):
        with mock.patch("macrunner.cli._context", side_effect=AssertionError("local context must not open")):
            code, out, err = self._run(["list", "--json"])
        self.assertEqual(code, 0, err)
        self.assertEqual([app["name"] for app in json.loads(out)["apps"]], ["App One", "App Two"])

        code, out, err = self._run(["list"])
        self.assertEqual(code, 0, err)
        self.assertIn("App One", out)
        self.assertIn("App Two", out)

        self.library.records["cccccccccccc"] = make_record("cccccccccccc", "App Three")
        code, out, err = self._run(["list", "--json"])
        self.assertEqual(code, 0, err)
        self.assertEqual([app["name"] for app in json.loads(out)["apps"]], ["App One", "App Two", "App Three"])

    def test_install_uploads_file_and_runs_server_job(self):
        self.installer.step_delay = 0.3
        source = self.data_dir / "Demo.dmg"
        source.write_bytes(b"dmg-payload-" * 100)
        lease_calls: list[tuple] = []
        original_acquire = self.app.uploads.acquire_lease
        original_release = self.app.uploads.release_lease

        def acquire(session_id, job_name=""):
            lease_calls.append(("acquire", session_id, job_name))
            return original_acquire(session_id, job_name)

        def release(session_id):
            lease_calls.append(("release", session_id))
            return original_release(session_id)

        with mock.patch.object(self.app.uploads, "acquire_lease", side_effect=acquire), mock.patch.object(
            self.app.uploads, "release_lease", side_effect=release
        ):
            code, out, err = self._run(["install", str(source)])
        self.assertEqual(code, 0, err)
        self.assertEqual([call[0] for call in lease_calls], ["acquire", "release"])
        self.assertEqual(lease_calls[0][1], lease_calls[1][1])
        self.assertEqual(lease_calls[0][2], "Demo.dmg")
        self.assertIn("Installed Demo App 1.0", out)
        self.assertIn("Bundle ID: com.example.abcdef012345", out)
        self.assertIn("Warnings:", out)
        self.assertIn("Sample warning", out)
        self.assertIn("Install log: 0123456789abcdef", out)
        self.assertIn(f"Library folder: {self.data_dir / 'apps' / 'abcdef012345'}", out)
        self.assertIn("Uploading Demo.dmg:", err)
        self.assertIn("Checking ", err)
        self.assertIn("Installing Demo App…", err)
        self.assertEqual(len(self.installer.calls), 1)
        call = self.installer.calls[0]
        self.assertFalse(call["move_source"])
        self.assertEqual(call["files"], {"Demo.dmg": b"dmg-payload-" * 100})
        jobs = self._get("/api/install/jobs")["jobs"]
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["status"], "done")
        self.assertEqual(jobs[0]["name"], "Demo.dmg")
        self.assertEqual(jobs[0]["app"]["name"], "Demo App")
        self.assertEqual(list((self.data_dir / "tmp" / "uploads").iterdir()), [])

        self.installer.step_delay = 0.0
        second = self.data_dir / "Second.zip"
        second.write_bytes(b"zip-payload")
        code, out, err = self._run(["install", str(second), "--json"])
        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        payload = json.loads(out)
        self.assertEqual(payload["app"]["name"], "Demo App")
        self.assertEqual(payload["warnings"], ["Sample warning"])
        self.assertEqual(payload["log_id"], "0123456789abcdef")
        self.assertIn("Checking Second.zip…", payload["steps"])
        self.assertIn("Installing Demo App…", payload["steps"])

    def test_install_folder_uploads_nested_files(self):
        bundle = self.data_dir / "Demo.app"
        (bundle / "Contents" / "MacOS").mkdir(parents=True)
        (bundle / "Contents" / "Info.plist").write_bytes(b"<plist/>")
        (bundle / "Contents" / "MacOS" / "Demo").write_bytes(b"binary")
        code, out, err = self._run(["install", str(bundle)])
        self.assertEqual(code, 0, err)
        self.assertIn("Installed Demo App 1.0", out)
        self.assertEqual(len(self.installer.calls), 1)
        call = self.installer.calls[0]
        self.assertTrue(call["is_dir"])
        self.assertEqual(call["path"].name, "Demo.app")
        self.assertEqual(
            call["files"],
            {"Contents/Info.plist": b"<plist/>", "Contents/MacOS/Demo": b"binary"},
        )

    def test_install_dot_uses_resolved_folder_name(self):
        bundle = self.data_dir / "Dot App.app"
        (bundle / "Contents").mkdir(parents=True)
        (bundle / "Contents" / "Info.plist").write_bytes(b"<plist/>")
        previous = os.getcwd()
        os.chdir(bundle)
        try:
            code, out, err = self._run(["install", "."])
        finally:
            os.chdir(previous)
        self.assertEqual(code, 0, err)
        self.assertIn("Installed Demo App 1.0", out)
        self.assertEqual(len(self.installer.calls), 1)
        call = self.installer.calls[0]
        self.assertTrue(call["is_dir"])
        self.assertEqual(call["path"].name, "Dot App.app")
        self.assertEqual(call["files"], {"Contents/Info.plist": b"<plist/>"})
        jobs = self._get("/api/install/jobs")["jobs"]
        self.assertEqual(jobs[0]["name"], "Dot App.app")

    def test_install_interrupt_cancels_server_job(self):
        self.installer.step_delay = 0.4
        source = self.data_dir / "Slow.dmg"
        source.write_bytes(b"slow")
        with mock.patch("macrunner.cli._wait_install_job", side_effect=KeyboardInterrupt):
            code, _out, _err = self._run(["install", str(source)])
        self.assertEqual(code, 130)
        deadline = time.monotonic() + 5.0
        job: dict = {}
        while time.monotonic() < deadline:
            jobs = self._get("/api/install/jobs")["jobs"]
            job = jobs[0] if jobs else {}
            if job and job.get("status") != "running":
                break
            time.sleep(0.05)
        self.assertEqual(job.get("status"), "canceled")

    def test_install_upload_failure_releases_lease_and_cleans_session(self):
        source = self.data_dir / "Broken.dmg"
        source.write_bytes(b"broken")
        lease_calls: list[tuple] = []
        original_acquire = self.app.uploads.acquire_lease
        original_release = self.app.uploads.release_lease

        def acquire(session_id, job_name=""):
            lease_calls.append(("acquire", session_id))
            return original_acquire(session_id, job_name)

        def release(session_id):
            lease_calls.append(("release", session_id))
            return original_release(session_id)

        with mock.patch.object(self.app.uploads, "acquire_lease", side_effect=acquire), mock.patch.object(
            self.app.uploads, "release_lease", side_effect=release
        ), mock.patch(
            "macrunner.cli._upload_file_to_session",
            side_effect=AppError("Upload broke.", code="upload_failed", status=500),
        ):
            code, _out, err = self._run(["install", str(source)])
        self.assertEqual(code, 1)
        self.assertIn("Upload broke.", err)
        self.assertEqual([call[0] for call in lease_calls], ["acquire", "release"])
        self.assertEqual(self.app.uploads.active_sessions(), [])
        self.assertEqual(self.app.uploads.lease_of(lease_calls[0][1]), "")

    def test_install_pkg_only_guide_keeps_upload_for_web_ui(self):
        self.installer.fail_mode = "pkg"
        source = self.data_dir / "Install Demo.dmg"
        source.write_bytes(b"pkg-only")
        code, _out, err = self._run(["install", str(source)])
        self.assertEqual(code, 1)
        self.assertIn("Installer package: Install Demo.pkg", err)
        self.assertIn("Next steps:", err)
        self.assertIn("Install log: fedcba9876543210", err)
        jobs = self._get("/api/install/jobs")["jobs"]
        self.assertEqual(jobs[0]["status"], "error")
        self.assertEqual(jobs[0]["error"]["code"], "pkg_only_dmg")
        self.assertEqual(jobs[0]["error"]["data"]["packages"], ["Install Demo.pkg"])
        session_id = jobs[0]["error"]["data"]["session_id"]
        self.assertTrue((self.data_dir / "tmp" / "uploads" / session_id).is_dir())
        self.assertFalse(jobs[0]["retryable"])

    def test_logs_list_and_export_use_running_server(self):
        first = self.app.install_logs.start(source_name="First.dmg", kind="dmg")
        self.app.install_logs.append(first, "Reading First.dmg")
        self.app.install_logs.finish(first, status="error", error_code="bad_app", error_message="Broken app")
        second = self.app.install_logs.start(source_name="Second.zip", kind="zip")
        self.app.install_logs.append(second, "Extracting Second.zip marker")
        self.app.install_logs.finish(second, status="done", app={"id": "abcdef012345", "name": "Second"})

        code, out, err = self._run(["logs", "--json"])
        self.assertEqual(code, 0, err)
        data = json.loads(out)
        self.assertEqual({item["id"] for item in data["logs"]}, {first, second})
        self.assertTrue(all("export_url" not in item for item in data["logs"]))

        code, out, err = self._run(["logs"])
        self.assertEqual(code, 0, err)
        self.assertIn(first, out)
        self.assertIn("Second.zip", out)

        code, out, err = self._run(["logs", "--export", second, "-o", "-"])
        self.assertEqual(code, 0, err)
        self.assertIn("Extracting Second.zip marker", out)

        target = self.data_dir / "exported.log"
        code, out, err = self._run(["logs", "--export", "latest", "-o", str(target)])
        self.assertEqual(code, 0, err)
        self.assertTrue(target.is_file())
        self.assertIn("Extracting Second.zip marker", target.read_text(encoding="utf-8"))
        self.assertIn("Exported install log to", out)

        code, _out, err = self._run(["logs", "--export", "0123456789abcdef"])
        self.assertEqual(code, 1)
        self.assertIn("not found", err)

        code, _out, err = self._run(["logs", "--output", str(target)])
        self.assertEqual(code, 1)
        self.assertIn("Use --output with --export", err)

    def test_logs_export_latest_without_logs_reports_error(self):
        with mock.patch("macrunner.cli._context", side_effect=AssertionError("local context must not open")):
            code, _out, err = self._run(["logs", "--export", "latest"])
        self.assertEqual(code, 1)
        self.assertIn("No install logs are saved yet.", err)

    def test_remove_non_interactive_requires_yes(self):
        with mock.patch("sys.stdin.isatty", return_value=False):
            code, _out, err = self._run(["remove", "App One"])
        self.assertEqual(code, 1)
        self.assertIn("Use --yes to remove an app in a non-interactive session.", err)
        self.assertEqual(self.library.removed, [])
        self.assertEqual(self.runtime.remove_calls, [])

    def test_launch_quit_and_remove_use_server_jobs(self):
        self.runtime.step_delay = 0.25
        code, out, err = self._run(["launch", "App One"])
        self.assertEqual(code, 0, err)
        self.assertIn("Launching App One on the Mac…", out)
        self.assertIn("Starting the macOS VM…", out)
        self.assertIn("Copying App to the Mac…", out)
        self.assertIn("Copying to the Mac: 50%", out)
        self.assertIn("The macOS VM was started first.", out)
        self.assertIn("The app was copied to the Mac first.", out)
        self.assertIn("Launch request accepted for App One.", out)
        self.assertEqual(self.runtime.launch_calls, ["aaaaaaaaaaaa"])
        jobs = self._get("/api/launch/jobs")["jobs"]
        self.assertEqual(len(jobs), 1)
        self.assertEqual(jobs[0]["status"], "done")
        self.assertEqual(jobs[0]["app_id"], "aaaaaaaaaaaa")
        self.assertTrue(jobs[0]["result"]["installed_now"])

        code, out, err = self._run(["quit", "App One"])
        self.assertEqual(code, 0, err)
        self.assertIn("Quit request sent for App One.", out)
        self.assertEqual(self.runtime.quit_calls, ["aaaaaaaaaaaa"])

        code, out, err = self._run(["remove", "App One", "--yes"])
        self.assertEqual(code, 0, err)
        self.assertIn("Removed App One from the library.", out)
        self.assertIn("Removed the Mac copy too.", out)
        self.assertEqual(self.runtime.remove_calls, ["aaaaaaaaaaaa"])
        self.assertEqual(self.library.removed, ["aaaaaaaaaaaa"])
        self.assertEqual([app["id"] for app in self._get("/api/apps")["apps"]], ["bbbbbbbbbbbb"])

    def test_launch_failure_and_unknown_app_report_errors(self):
        self.runtime.launch_error = AppError("The Mac did not answer.", code="launch_failed", status=502)
        code, _out, err = self._run(["launch", "App One"])
        self.assertEqual(code, 1)
        self.assertIn("The Mac did not answer.", err)
        job = self._get("/api/launch/jobs")["jobs"][0]
        self.assertEqual(job["status"], "error")
        self.assertEqual(job["error"]["code"], "launch_failed")

        code, _out, err = self._run(["quit", "Missing App"])
        self.assertEqual(code, 1)
        self.assertIn("No installed app matches", err)
        self.assertEqual(self.runtime.quit_calls, [])

        code, _out, err = self._run(["remove", "Missing App", "--yes"])
        self.assertEqual(code, 1)
        self.assertIn("No installed app matches", err)
        self.assertEqual(self.library.removed, [])

    def test_preflight_uses_the_running_server_for_each_mode(self):
        code, out, err = self._run(["preflight", "App One"])
        self.assertEqual(code, 0, err)
        self.assertIn("PASS Host reachable: mac answered.", out)
        self.assertIn("1 checks passed, 0 failed.", out)
        self.assertEqual(
            self.preflight.calls[-1],
            {"app_id": "aaaaaaaaaaaa", "all_apps": False, "recheck_failed": False, "app_ids": None},
        )

        code, out, err = self._run(["preflight", "--all", "--json"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["app_summary"], {"total": 1, "passed": 1, "failed": 0})
        self.assertTrue(self.preflight.calls[-1]["all_apps"])
        self.assertFalse(self.preflight.calls[-1]["recheck_failed"])

        code, out, err = self._run(["preflight", "--recheck-failed"])
        self.assertEqual(code, 0, err)
        self.assertIn("Apps: 1 checked, 1 passed, 0 failed.", out)
        self.assertTrue(self.preflight.calls[-1]["recheck_failed"])
        self.assertFalse(self.preflight.calls[-1]["all_apps"])

        self.preflight.next_result = {
            "ok": False,
            "lines": ["FAIL SSH login: no key."],
            "summary": {"passed": 0, "failed": 1},
        }
        code, out, err = self._run(["preflight"])
        self.assertEqual(code, 1)
        self.assertIn("FAIL SSH login: no key.", out)
        self.assertEqual(
            self.preflight.calls[-1],
            {"app_id": None, "all_apps": False, "recheck_failed": False, "app_ids": None},
        )
        self.preflight.next_result = None

        calls_before = len(self.preflight.calls)
        code, _out, err = self._run(["preflight", "Missing App"])
        self.assertEqual(code, 1)
        self.assertIn("No installed app matches", err)
        code, _out, err = self._run(["preflight", "--all", "--recheck-failed"])
        self.assertEqual(code, 1)
        self.assertIn("Choose one app, --all, or --recheck-failed.", err)
        code, _out, err = self._run(["preflight", "App One", "--all"])
        self.assertEqual(code, 1)
        self.assertIn("Choose one app or --all, not both.", err)
        self.assertEqual(len(self.preflight.calls), calls_before)

    def test_preflight_server_errors_pass_through(self):
        self.preflight.next_error = AppError(
            "Run Check all apps first, then recheck failed apps.",
            code="no_all_apps_report",
            status=409,
        )
        code, _out, err = self._run(["preflight", "--recheck-failed"])
        self.assertEqual(code, 1)
        self.assertIn("Run Check all apps first, then recheck failed apps.", err)

    def test_doctor_diagnostics_and_support_bundle_use_server(self):
        self.runtime.doctor_report = {
            "checks": [
                {"id": "vm", "label": "VM", "detail": "Running", "status": "ok"},
                {"id": "ssh", "label": "SSH", "detail": "Offline", "status": "fail", "fix": "Start the VM."},
            ],
            "summary": {"ok": 1, "warns": 0, "fails": 1},
        }
        code, out, err = self._run(["doctor"])
        self.assertEqual(code, 1, err)
        self.assertIn("[OK]   VM: Running", out)
        self.assertIn("[FAIL] SSH: Offline", out)
        self.assertIn("Fix: Start the VM.", out)
        self.assertIn("1 checks passed, 0 warnings, 1 failures.", out)

        self.runtime.doctor_report = {
            "checks": [{"id": "vm", "label": "VM", "detail": "Running", "status": "ok"}],
            "summary": {"ok": 1, "warns": 0, "fails": 0},
        }
        code, out, err = self._run(["doctor", "--json"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["summary"]["ok"], 1)

        self.app.diagnostics = lambda extra_secrets=(): {"version": "9.9", "marker": "from-server"}
        code, out, err = self._run(["diagnostics"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), {"version": "9.9", "marker": "from-server"})

        self.app.support_bundle = lambda extra_secrets=(): (b"bundle-bytes", "macrunner-support-test.zip")
        target = self.data_dir / "out"
        target.mkdir()
        code, out, err = self._run(["support-bundle", "-o", str(target)])
        self.assertEqual(code, 0, err)
        bundle = target / "macrunner-support-test.zip"
        self.assertTrue(bundle.is_file())
        self.assertEqual(bundle.read_bytes(), b"bundle-bytes")
        self.assertIn("Saved support bundle (12 B)", out)

    def test_runtime_commands_use_server(self):
        code, out, err = self._run(["runtime", "status"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["online"])
        self.assertEqual(payload["macos"]["hostname"], "mac-test")

        self.runtime.connection_status = {"online": False, "reason": "SSH offline"}
        code, out, err = self._run(["runtime", "status"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["reason"], "SSH offline")

        self.runtime.connection_status = {
            "online": True,
            "macos": {"version": "14.5", "arch": "arm64", "hostname": "mac-test"},
            "ssh": {"user": "tester", "host": "mac-test", "port": 22},
        }
        code, out, err = self._run(["runtime", "test"])
        self.assertEqual(code, 0, err)
        self.assertIn("Connected to macOS 14.5 (arm64) on mac-test.", out)
        self.assertIn("SSH: tester@mac-test:22", out)

        self.runtime.connection_status = {"online": False, "reason": "No route"}
        code, out, err = self._run(["runtime", "test"])
        self.assertEqual(code, 1)
        self.assertIn("Not connected: No route", out)

        key_path = str(self.data_dir / "ssh" / "macrunner_ed25519")
        with mock.patch(
            "macrunner.server.ensure_ssh_key",
            return_value={"created": True, "key_path": key_path, "public_key": "ssh-ed25519 AAAA test"},
        ):
            code, out, err = self._run(["runtime", "ssh-key"])
        self.assertEqual(code, 0, err)
        self.assertIn(f"Created SSH key: {key_path}", out)
        self.assertIn("ssh-ed25519 AAAA test", out)
        self.assertIn("Saved this private key path in Runtime settings.", out)
        self.assertEqual(self.runtime.config_changes, 1)
        self.assertEqual(self.app.config_store.load()["runtime"]["ssh"]["key_path"], key_path)

        with mock.patch(
            "macrunner.server.ensure_ssh_key",
            return_value={"created": False, "key_path": key_path, "public_key": "ssh-ed25519 AAAA test"},
        ):
            code, out, err = self._run(["runtime", "ssh-key", "--json"])
        self.assertEqual(code, 0, err)
        result = json.loads(out)
        self.assertFalse(result["created"])
        self.assertTrue(result["saved"])
        self.assertNotIn("ok", result)

    def test_cleanup_uses_server_storage(self):
        code, out, err = self._run(["cleanup"])
        self.assertEqual(code, 0, err)
        self.assertIn("Reclaimable: 2.0 KB", out)
        self.assertIn("tmp", out)
        self.assertIn("ready", out)
        self.assertIn("Run `macrunner cleanup --clean` to remove the safe items.", out)
        self.assertEqual(self.storage.cleaned, [])

        code, out, err = self._run(["cleanup", "--clean", "--ids", "tmp", "--json"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["removed_ids"], ["tmp"])
        self.assertEqual(self.storage.cleaned, [["tmp"]])

        code, out, err = self._run(["cleanup", "--clean"])
        self.assertEqual(code, 0, err)
        self.assertIn("Removed 2.0 KB in 2 files (1 item groups).", out)
        self.assertEqual(self.storage.cleaned, [["tmp"], None])

    def test_mac_apps_and_return_app_use_server(self):
        code, out, err = self._run(["mac-apps"])
        self.assertEqual(code, 0, err)
        self.assertIn("Mac App.app", out)
        self.assertIn("Bring one back: macrunner return-app", out)
        self.assertEqual(self.transfers.list_calls, 1)

        code, out, err = self._run(["mac-apps", "--json"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["apps"][0]["name"], "Mac App.app")
        self.assertEqual(self.transfers.list_calls, 2)

        code, out, err = self._run(["return-app", "Mac App"])
        self.assertEqual(code, 0, err)
        self.assertIn("Added Mac App 2.0 to the library.", out)
        self.assertIn("ID: eeeeeeeeeeee", out)
        self.assertIn("Copied from: /Applications/Mac App.app", out)
        self.assertIn("Install log: aaaaaaaaaaaaaaaa", out)
        self.assertIn("Note: Sample note", out)
        self.assertEqual(self.transfers.import_calls, ["/Applications/Mac App.app"])
        self.assertEqual(self.transfers.list_calls, 3)

        code, out, err = self._run(["return-app", "/Applications/Other.app", "--json"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["remote_path"], "/Applications/Other.app")
        self.assertEqual(self.transfers.import_calls, ["/Applications/Mac App.app", "/Applications/Other.app"])
        self.assertEqual(self.transfers.list_calls, 3)

        code, _out, err = self._run(["return-app", "Missing"])
        self.assertEqual(code, 1)
        self.assertIn("No app on the Mac matches", err)
        self.assertEqual(len(self.transfers.import_calls), 2)

        error = AppError("The app could not be copied.", code="transfer_failed", status=502)
        error.log_id = "bbbbbbbbbbbbbbbb"  # type: ignore[attr-defined]
        self.transfers.import_error = error
        code, _out, err = self._run(["return-app", "/Applications/Other.app"])
        self.assertEqual(code, 1)
        self.assertIn("The app could not be copied.", err)
        self.assertIn("Install log: bbbbbbbbbbbbbbbb", err)

    def test_vm_start_stop_status_logs_and_command_use_server(self):
        with mock.patch("macrunner.cli._context", side_effect=AssertionError("local context must not open")):
            code, out, err = self._run(["vm", "start"])
            self.assertEqual(code, 0, err)
            self.assertIn("Started the macOS VM (process 4321). Log: /data/logs/qemu.log", out)
            self.assertEqual(self.runtime.start_vm_calls, 1)

            self.runtime.start_vm_result = {"pid": 4321, "already_running": True, "log_path": "/data/logs/qemu.log"}
            code, out, err = self._run(["vm", "start"])
            self.assertEqual(code, 0, err)
            self.assertIn("The VM is already running (process 4321).", out)

            self.runtime.stop_vm_result = {
                "was_running": True,
                "forced": True,
                "shutdown": "forced",
                "timeout_seconds": 12.5,
            }
            code, out, err = self._run(["vm", "stop", "--timeout", "12.5"])
            self.assertEqual(code, 0, err)
            self.assertIn("macOS did not shut down within 12.5 seconds. Forced the macOS VM to stop.", out)
            self.assertEqual(self.runtime.stop_vm_calls, [12.5])

            self.runtime.stop_vm_result = {"was_running": False}
            code, out, err = self._run(["vm", "stop"])
            self.assertEqual(code, 0, err)
            self.assertIn("The VM was not running.", out)
            self.assertEqual(self.runtime.stop_vm_calls, [12.5, 30.0])

            code, out, err = self._run(["vm", "status"])
            self.assertEqual(code, 0, err)
            self.assertIn("running", out)
            self.assertIn("pid: 4321", out)
            self.assertIn("started: 2026-12-30T00:00:00Z", out)
            self.assertIn(f"log: {self.data_dir / 'logs' / 'qemu.log'}", out)

            self.runtime.connection_status = {"online": False, "reason": "offline", "vm": {"running": False}}
            code, out, err = self._run(["vm", "status"])
            self.assertEqual(code, 0, err)
            self.assertIn("stopped", out)
            self.assertNotIn("pid:", out)

            code, out, err = self._run(["vm", "logs", "--lines", "25"])
            self.assertEqual(code, 0, err)
            self.assertEqual(self.qemu.lines_calls, [25])
            self.assertIn("qemu log line", out)

            code, out, err = self._run(["vm", "command"])
            self.assertEqual(code, 0, err)
            self.assertIn("qemu-system-x86_64 -machine q35", out)

    def test_vm_disk_commands_use_server(self):
        with mock.patch("macrunner.cli._context", side_effect=AssertionError("local context must not open")):
            code, out, err = self._run(["vm", "disk-info"])
            self.assertEqual(code, 0, err)
            self.assertIn("Disk: /data/vm/macOS.qcow2", out)
            self.assertIn("Format: qcow2", out)
            self.assertIn("VM running: no", out)

            code, out, err = self._run(["vm", "disk-info", "--json"])
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(out)["disk"]["disk_path"], "/data/vm/macOS.qcow2")

            code, out, err = self._run(["vm", "disk-check"])
            self.assertEqual(code, 0, err)
            self.assertIn("Disk check passed. No errors were found.", out)

            self.disk.check_result = {"ok": False, "output": "bad clusters"}
            code, out, err = self._run(["vm", "disk-check"])
            self.assertEqual(code, 1)
            self.assertIn("Disk check found errors:", out)
            self.assertIn("bad clusters", out)

            self.disk.check_result = {"ok": True, "output": ""}
            code, out, err = self._run(["vm", "disk-check", "--json"])
            self.assertEqual(code, 0, err)
            payload = json.loads(out)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["output"], "")
            self.assertEqual(payload["disk"]["disk_format"], "qcow2")

            code, out, err = self._run(["vm", "disk-compact"])
            self.assertEqual(code, 0, err)
            self.assertIn("Disk compacted:", out)
            self.assertIn("reclaimed", out)

            code, out, err = self._run(["vm", "disk-compact", "--json"])
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(out)["compact"]["reclaimed_bytes"], 512)

            code, out, err = self._run(["vm", "disk-resize", "120"])
            self.assertEqual(code, 0, err)
            self.assertEqual(self.disk.resize_calls, [120])
            self.assertIn("Restart the VM after resizing.", out)

            code, out, err = self._run(["vm", "disk-resize", "120", "--json"])
            self.assertEqual(code, 0, err)
            self.assertEqual(json.loads(out)["resize"]["old_virtual_size_bytes"], 80 * 1024 ** 3)

    def test_vm_setup_status_setup_cancel_and_import_use_server(self):
        self.provisioner.status_state["steps"] = [
            {"id": "tools", "label": "Tools", "status": "done", "message": "Ready."}
        ]
        with mock.patch("macrunner.cli._context", side_effect=AssertionError("local context must not open")):
            code, out, err = self._run(["vm", "setup-status"])
            self.assertEqual(code, 0, err)
            self.assertIn("VM setup: done — The local macOS VM is ready.", out)
            self.assertIn("[OK] Tools: Ready.", out)
            self.assertIn("Ready to start: yes", out)

            code, out, err = self._run(["vm", "setup-status", "--json"])
            self.assertEqual(code, 0, err)
            self.assertTrue(json.loads(out)["ready"])

            code, out, err = self._run(
                ["vm", "setup", "--macos", "sequoia", "--disk-gb", "96", "--force", "--json"]
            )
            self.assertEqual(code, 0, err)
            self.assertEqual(self.provisioner.start_calls, [("sequoia", 96, True)])
            self.assertEqual(json.loads(out)["status"], "done")

            self.provisioner.start_calls.clear()
            code, out, err = self._run(["vm", "setup", "--macos", "sonoma", "--disk-gb", "80"])
            self.assertEqual(code, 0, err)
            self.assertEqual(self.provisioner.start_calls, [("sonoma", 80, False)])
            self.assertIn("Preparing the local macOS VM (macOS Sonoma (14), 80 GB disk)…", out)
            self.assertIn("[OK] Prepare tools: Tools ready.", out)
            self.assertIn("... Downloading (50%)", out)
            self.assertIn("[OK] Download macOS: Downloaded.", out)

            with mock.patch("macrunner.cli.time.sleep", side_effect=KeyboardInterrupt):
                code, out, err = self._run(["vm", "setup", "--macos", "sonoma", "--disk-gb", "80"])
            self.assertEqual(code, 130)
            self.assertEqual(self.provisioner.cancel_calls, 1)
            self.assertIn("Stopping the VM setup…", out)
            self.assertIn("VM setup was canceled.", out)

            self.app.config_store.update(
                {"runtime": {"qemu": {"disk_image": "/data/vm/macOS.qcow2", "qemu_dir": "/data/tools/qemu"}}}
            )
            code, out, err = self._run(["vm", "import", "/data/imported", "--macos", "sequoia"])
            self.assertEqual(code, 0, err)
            self.assertIn(("/data/imported", "sequoia"), self.provisioner.import_calls)
            self.assertIn("Imported VM files: macOS Sequoia (15) (96 GB disk).", out)
            self.assertIn("Disk: /data/vm/macOS.qcow2", out)
            self.assertIn("QEMU: /data/tools/qemu", out)
            self.assertIn("Your macOS VM is ready from imported files.", out)

            self.provisioner.import_error = AppError(
                "The import folder is missing required VM files: OpenCore.img.", code="import_incomplete", status=400
            )
            code, out, err = self._run(["vm", "import", "/data/bad", "--json"])
            self.assertEqual(code, 1)
            payload = json.loads(out)
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["error"]["code"], "import_incomplete")
            self.assertIn("OpenCore.img", payload["error"]["message"])

            code, _out, err = self._run(["vm", "import", "/data/bad"])
            self.assertEqual(code, 1)
            self.assertIn("OpenCore.img", err)

    def test_vm_backup_commands_use_server(self):
        with mock.patch("macrunner.cli._context", side_effect=AssertionError("local context must not open")):
            code, out, err = self._run(["vm", "backup", "list"])
            self.assertEqual(code, 0, err)
            self.assertIn("No VM disk backups yet. Run: macrunner vm backup create", out)
            self.assertIn("Backup storage: 2.0 KB used", out)

            code, out, err = self._run(["vm", "backup", "create", "--label", "Before update"])
            self.assertEqual(code, 0, err)
            self.assertEqual(self.backups.create_calls, ["Before update"])
            self.assertIn("Copying VM disk 50%", out)
            self.assertIn("Created VM disk backup 20261230-120000-abcdef: Before update (2.0 KB).", out)
            self.assertIn("Recorded SHA-256 checksum: abc123", out)
            self.assertIn(f"Folder: {self.data_dir / 'vm' / 'backups' / '20261230-120000-abcdef'}", out)
            self.assertIn("Removed 1 old backup", out)
            self.assertIn("Warning: Tight space.", out)

            code, out, err = self._run(["vm", "backup", "list", "--json"])
            self.assertEqual(code, 0, err)
            payload = json.loads(out)
            self.assertEqual(payload["backups"][0]["id"], "20261230-120000-abcdef")
            self.assertEqual(payload["dir"], str(self.data_dir / "vm" / "backups"))

            code, out, err = self._run(["vm", "backup", "restore", "20261230-120000-abcdef"])
            self.assertEqual(code, 0, err)
            self.assertEqual(self.backups.restore_calls, ["20261230-120000-abcdef"])
            self.assertIn("Verified the backup checksum (SHA-256).", out)
            self.assertIn("Restored the macOS disk from backup 20261230-120000-abcdef (Before update).", out)
            self.assertIn("Saved the previous disk as safety backup 20261230-120000-aaaaaa.", out)

            code, out, err = self._run(["vm", "backup", "restore", "20261230-120000-abcdef", "--json"])
            self.assertEqual(code, 0, err)
            payload = json.loads(out)
            self.assertEqual(payload["restored"]["id"], "20261230-120000-abcdef")
            self.assertEqual(payload["safety_backup"]["id"], "20261230-120000-aaaaaa")
            self.assertTrue(payload["checksum"]["verified"])

            self.backups.fail_message = "Disk full."
            code, _out, err = self._run(["vm", "backup", "create", "--label", "Bad"])
            self.assertEqual(code, 1)
            self.assertIn("Disk full.", err)
            self.backups.fail_message = ""

            code, out, err = self._run(["vm", "backup", "remove", "20261230-120000-abcdef"])
            self.assertEqual(code, 0, err)
            self.assertEqual(self.backups.remove_calls, ["20261230-120000-abcdef"])
            self.assertIn("Removed VM disk backup 20261230-120000-abcdef (Before update).", out)

            self.backups.backups = [{"id": "20261230-130000-bbbbbb", "label": "Second", "bytes": 2048}]
            code, out, err = self._run(["vm", "backup", "remove", "20261230-130000-bbbbbb", "--json"])
            self.assertEqual(code, 0, err)
            payload = json.loads(out)
            self.assertEqual(payload["removed_backup"]["id"], "20261230-130000-bbbbbb")
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["dir"], str(self.data_dir / "vm" / "backups"))

    def test_jobs_list_and_clear_use_server(self):
        install_jobs = [
            {
                "id": "1111111111111111",
                "kind": "install",
                "name": "First.dmg",
                "status": "done",
                "started_at": "2026-12-30T01:00:00Z",
                "message": "Installed",
                "app": {"name": "First App"},
                "error": None,
            },
            {
                "id": "2222222222222222",
                "kind": "install",
                "name": "Second.zip",
                "status": "error",
                "started_at": "2026-12-30T03:00:00Z",
                "message": "Failed",
                "error": {"message": "Broken archive"},
            },
        ]
        launch_jobs = [
            {
                "id": "3333333333333333",
                "kind": "launch",
                "app_id": "aaaaaaaaaaaa",
                "status": "running",
                "started_at": "2026-12-30T02:00:00Z",
                "message": "Copying to Mac",
                "result": None,
                "error": None,
            },
            {
                "id": "4444444444444444",
                "kind": "launch",
                "app_id": "bbbbbbbbbbbb",
                "status": "done",
                "started_at": "2026-12-30T00:30:00Z",
                "message": "Opened",
                "result": {"app": {"name": "App Two"}},
                "error": None,
            },
        ]
        with mock.patch.object(
            self.app.install_jobs, "list", return_value=[dict(job) for job in install_jobs]
        ) as install_list, mock.patch.object(
            self.app.launch_jobs, "list", return_value=[dict(job) for job in launch_jobs]
        ) as launch_list, mock.patch("macrunner.cli._context", side_effect=AssertionError("local context must not open")):
            code, out, err = self._run(["jobs", "list"])
            self.assertEqual(code, 0, err)
            install_list.assert_called_with(active_only=False)
            launch_list.assert_called_with(active_only=False)
            for marker in ("Second.zip", "Broken archive", "App One", "First.dmg", "App Two", "install", "launch"):
                self.assertIn(marker, out)
            self.assertLess(out.index("Second.zip"), out.index("App One"))
            self.assertLess(out.index("App One"), out.index("First.dmg"))
            self.assertLess(out.index("First.dmg"), out.index("App Two"))

            code, out, err = self._run(["jobs", "list", "--kind", "install", "--json"])
            self.assertEqual(code, 0, err)
            payload = json.loads(out)
            self.assertTrue(payload["ok"])
            self.assertEqual([job["id"] for job in payload["jobs"]], ["2222222222222222", "1111111111111111"])
            self.assertTrue(all(job["kind"] == "install" for job in payload["jobs"]))

            launch_list.reset_mock()
            code, out, err = self._run(["jobs", "list", "--kind", "launch", "--json"])
            self.assertEqual(code, 0, err)
            self.assertEqual(
                [job["id"] for job in json.loads(out)["jobs"]], ["3333333333333333", "4444444444444444"]
            )
            launch_list.assert_called_with(active_only=False)

        running_job = {
            "id": "2222222222222222",
            "kind": "install",
            "name": "Running.zip",
            "status": "running",
            "started_at": "2026-12-30T03:00:00Z",
        }
        with mock.patch.object(
            self.app.install_jobs, "clear_history", return_value={"cleared": 1, "kept": 1}
        ) as install_clear, mock.patch.object(
            self.app.launch_jobs, "clear_history", return_value={"cleared": 2, "kept": 0}
        ) as launch_clear, mock.patch.object(
            self.app.install_jobs, "list", return_value=[dict(running_job)]
        ), mock.patch.object(self.app.launch_jobs, "list", return_value=[]), mock.patch(
            "macrunner.cli._context", side_effect=AssertionError("local context must not open")
        ):
            code, _out, err = self._run(["jobs", "clear"])
            self.assertEqual(code, 1)
            self.assertIn("Use --yes", err)
            install_clear.assert_not_called()
            launch_clear.assert_not_called()

            code, out, err = self._run(["jobs", "clear", "--json"])
            self.assertEqual(code, 1)
            payload = json.loads(out)
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["error"]["code"], "confirmation_required")
            install_clear.assert_not_called()
            launch_clear.assert_not_called()

            code, out, err = self._run(["jobs", "clear", "--yes"])
            self.assertEqual(code, 0, err)
            self.assertIn("Cleared 3 finished jobs.", out)
            self.assertIn("Kept 1 running job.", out)
            self.assertEqual(install_clear.call_count, 1)
            self.assertEqual(launch_clear.call_count, 1)

            code, out, err = self._run(["jobs", "clear", "--yes", "--kind", "install", "--json"])
            self.assertEqual(code, 0, err)
            payload = json.loads(out)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["cleared"], 1)
            self.assertEqual(payload["kept"], 1)
            self.assertEqual([job["id"] for job in payload["jobs"]], ["2222222222222222"])
            self.assertEqual(install_clear.call_count, 2)
            self.assertEqual(launch_clear.call_count, 1)

    def test_jobs_retry_uses_server_and_refuses_running_install(self):
        calls: list[Path] = []

        def flaky(path, **kwargs):
            calls.append(Path(path))
            if len(calls) == 1:
                raise InstallError("Temporary install error.", code="install_failed")
            return {"app": dict(self.installer.record), "warnings": [], "log_id": "a" * 16}

        with mock.patch("macrunner.cli._context", side_effect=AssertionError("local context must not open")):
            with mock.patch.object(self.installer, "install_path", side_effect=flaky):
                session_id = self._upload_session("Retry.dmg", b"retry-data")
                failed = self.app.install_jobs.wait(self.app.install_jobs.start(session_id)["id"], 5)
                self.assertEqual(failed["status"], "error")
                self.assertTrue(failed["retryable"])
                code, out, err = self._run(["jobs", "retry", failed["id"], "--json"])
                self.assertEqual(code, 0, err)
                payload = json.loads(out)
                self.assertTrue(payload["ok"])
                self.assertEqual(payload["job"]["kind"], "install")
                self.assertNotEqual(payload["job"]["id"], failed["id"])
                done = self.app.install_jobs.wait(payload["job"]["id"], 5)
                self.assertEqual(done["status"], "done")
                self.assertEqual(len(calls), 2)

            gate = threading.Event()
            reached = threading.Event()
            blocked_calls: list[Path] = []

            def blocked(path, **kwargs):
                blocked_calls.append(Path(path))
                reached.set()
                gate.wait(5)
                return {"app": dict(self.installer.record), "warnings": [], "log_id": "b" * 16}

            running_id = ""
            try:
                with mock.patch.object(self.installer, "install_path", side_effect=blocked):
                    session_id = self._upload_session("Running.dmg", b"running-data")
                    running = self.app.install_jobs.start(session_id)
                    running_id = running["id"]
                    self.assertTrue(reached.wait(3))
                    code, out, err = self._run(["jobs", "retry", running_id, "--json"])
                    self.assertEqual(code, 1)
                    payload = json.loads(out)
                    self.assertEqual(payload["error"]["code"], "job_running")
                    self.assertIn("running now", payload["error"]["message"])
                    self.assertEqual(len(blocked_calls), 1)
                    self.assertEqual(self.app.install_jobs.status(running_id)["status"], "running")
            finally:
                gate.set()
            finished = self.app.install_jobs.wait(running_id, 5)
            self.assertEqual(finished["status"], "done")

            launch = self.app.launch_jobs.wait(self.app.launch_jobs.start("aaaaaaaaaaaa")["id"], 5)
            self.assertEqual(launch["status"], "done")
            code, out, err = self._run(["jobs", "retry", launch["id"], "--json"])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)["error"]["code"], "job_not_retryable")
            code, out, err = self._run(["jobs", "retry", "0000000000000000", "--json"])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)["error"]["code"], "job_not_found")

    def test_jobs_cancel_uses_server_and_refuses_finished_jobs(self):
        reached = threading.Event()
        gate = threading.Event()

        def blocked(path, *, cancel=None, **kwargs):
            reached.set()
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not gate.is_set():
                if callable(cancel):
                    cancel()
                time.sleep(0.01)
            if callable(cancel):
                cancel()
            return {"app": dict(self.installer.record), "warnings": [], "log_id": "c" * 16}

        with mock.patch("macrunner.cli._context", side_effect=AssertionError("local context must not open")):
            try:
                with mock.patch.object(self.installer, "install_path", side_effect=blocked):
                    session_id = self._upload_session("Running.dmg", b"running-data")
                    running = self.app.install_jobs.start(session_id)
                    self.assertTrue(reached.wait(3))
                    code, _out, err = self._run(["jobs", "cancel", running["id"]])
                    self.assertEqual(code, 1)
                    self.assertIn("Use --yes", err)
                    code, out, err = self._run(["jobs", "cancel", running["id"], "--json"])
                    self.assertEqual(code, 1)
                    self.assertEqual(json.loads(out)["error"]["code"], "confirmation_required")
                    self.assertFalse(self.app.install_jobs.status(running["id"])["cancel_requested"])
                    code, out, err = self._run(["jobs", "cancel", running["id"], "--yes", "--json"])
                    self.assertEqual(code, 0, err)
                    payload = json.loads(out)
                    self.assertTrue(payload["ok"])
                    self.assertTrue(payload["canceled"])
                    self.assertEqual(payload["job"]["id"], running["id"])
                    finished = self.app.install_jobs.wait(running["id"], 5)
                    self.assertEqual(finished["status"], "canceled")
            finally:
                gate.set()

            session_id = self._upload_session("Finished.dmg", b"done-data")
            done_install = self.app.install_jobs.wait(self.app.install_jobs.start(session_id)["id"], 5)
            self.assertEqual(done_install["status"], "done")
            code, out, err = self._run(["jobs", "cancel", done_install["id"], "--yes", "--json"])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)["error"]["code"], "job_not_running")
            self.assertEqual(self.app.install_jobs.status(done_install["id"])["status"], "done")

            done_launch = self.app.launch_jobs.wait(self.app.launch_jobs.start("aaaaaaaaaaaa")["id"], 5)
            self.assertEqual(done_launch["status"], "done")
            code, _out, err = self._run(["jobs", "cancel", done_launch["id"], "--yes"])
            self.assertEqual(code, 1)
            self.assertIn("Only a running job can be canceled", err)
            self.assertEqual(self.app.launch_jobs.status(done_launch["id"])["status"], "done")

            launch_reached = threading.Event()

            def blocked_launch(app_id, *, progress=None, cancel_event=None):
                launch_reached.set()
                if cancel_event is not None and cancel_event.wait(3):
                    raise AppError("The launch was canceled.", code="launch_canceled", status=409)
                return {"app": dict(self.records[1]), "installed_now": False, "started_vm": False}

            with mock.patch.object(self.runtime, "launch", blocked_launch):
                launch = self.app.launch_jobs.start("bbbbbbbbbbbb")
                self.assertTrue(launch_reached.wait(3))
                code, out, err = self._run(["jobs", "cancel", launch["id"], "--yes"])
                self.assertEqual(code, 0, err)
                self.assertIn("Cancel requested for", out)
                finished = self.app.launch_jobs.wait(launch["id"], 5)
                self.assertEqual(finished["status"], "canceled")

            code, out, err = self._run(["jobs", "cancel", "0000000000000000", "--yes", "--json"])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)["error"]["code"], "job_not_found")

    def test_jobs_retry_launch_uses_server_and_refuses_running(self):
        calls: list[str] = []
        gate = threading.Event()
        reached = threading.Event()

        def fake_launch(app_id, *, progress=None, cancel_event=None):
            calls.append(app_id)
            progress({"phase": "checking", "message": "Checking the Mac connection…"})
            if len(calls) == 1:
                raise AppError("The Mac did not answer.", code="launch_failed", status=502)
            if len(calls) == 2:
                reached.set()
                gate.wait(5)
            return {"app": dict(self.records[0]), "installed_now": False, "started_vm": False}

        with mock.patch("macrunner.cli._context", side_effect=AssertionError("local context must not open")), mock.patch.object(
            self.runtime, "launch", side_effect=fake_launch
        ):
            failed = self.app.launch_jobs.wait(self.app.launch_jobs.start("aaaaaaaaaaaa")["id"], 5)
            self.assertEqual(failed["status"], "error")
            self.assertEqual(failed["steps"], ["Checking the Mac connection…"])
            code, out, err = self._run(["jobs", "retry", failed["id"], "--json"])
            self.assertEqual(code, 0, err)
            payload = json.loads(out)
            self.assertTrue(payload["ok"])
            retried = payload["job"]
            self.assertEqual(retried["kind"], "launch")
            self.assertEqual(retried["app_id"], "aaaaaaaaaaaa")
            self.assertNotEqual(retried["id"], failed["id"])
            self.assertTrue(reached.wait(3))
            code, out, err = self._run(["jobs", "retry", retried["id"], "--json"])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)["error"]["code"], "job_running")
            self.assertEqual(calls, ["aaaaaaaaaaaa", "aaaaaaaaaaaa"])
            try:
                gate.set()
                done = self.app.launch_jobs.wait(retried["id"], 5)
                self.assertEqual(done["status"], "done")
                self.assertEqual(done["app_id"], "aaaaaaaaaaaa")
                self.assertEqual(done["result"]["app"]["id"], "aaaaaaaaaaaa")
                self.assertIn("Checking the Mac connection…", done["steps"])
                code, out, err = self._run(["jobs", "retry", done["id"], "--json"])
                self.assertEqual(code, 1)
                self.assertEqual(json.loads(out)["error"]["code"], "job_not_retryable")
            finally:
                gate.set()

    def test_jobs_wait_server_all_timeout_before_first_event_reports_jobs_and_timeout(self):
        def wait_launch(app_id, *, progress=None, cancel_event=None):
            return {"app": dict(self.records[0]), "installed_now": False, "started_vm": False}

        with mock.patch.object(self.runtime, "launch", side_effect=wait_launch):
            done = self.app.launch_jobs.wait(self.app.launch_jobs.start("aaaaaaaaaaaa")["id"], 5)
        self.assertEqual(done["status"], "done")

        def late_stream(*_args, **_kwargs):
            time.sleep(0.02)
            raise AppError("MacRunner did not answer: timed out", code="server_unreachable", status=503)

        with mock.patch("macrunner.cli._open_job_event_stream", side_effect=late_stream):
            code, out, err = self._run(["jobs", "wait", "--all", "--timeout", "0.001", "--json"])
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "job_wait_timeout")
        self.assertEqual([job["id"] for job in payload["jobs"]], [done["id"]])
        self.assertEqual(payload["failures"], [])

        with mock.patch("macrunner.cli._open_job_event_stream", side_effect=late_stream):
            code, out, err = self._run(["jobs", "wait", "--all", "--timeout", "0.001"])
        self.assertEqual(code, 1)
        lines = [line for line in out.splitlines() if line.strip()]
        self.assertEqual(len(lines), 1, out)
        self.assertIn(f"Job {done['id']} done:", out)
        self.assertIn("Stopped waiting after 0.001 seconds.", err)

    def test_jobs_wait_server_multi_handles_missing_job_and_polling_fallback(self):
        with mock.patch.object(
            self.runtime, "launch", return_value={"app": dict(self.records[0]), "installed_now": False, "started_vm": False}
        ):
            done = self.app.launch_jobs.wait(self.app.launch_jobs.start("aaaaaaaaaaaa")["id"], 5)
        self.assertEqual(done["status"], "done")

        def no_stream(*_args, **_kwargs):
            raise AppError("API endpoint not found.", code="not_found", status=404)

        unknown = "abcdefabcdefabcd"
        for patch_stream in (True, False):
            context = (
                mock.patch("macrunner.cli._open_job_event_stream", side_effect=no_stream)
                if patch_stream
                else mock.patch("macrunner.cli._open_job_event_stream", wraps=cli._open_job_event_stream)
            )
            with context:
                code, out, err = self._run(["jobs", "wait", done["id"], unknown, "--json"])
            self.assertEqual(code, 1)
            payload = json.loads(out)
            self.assertFalse(payload["ok"])
            self.assertEqual([job["id"] for job in payload["jobs"]], [done["id"]])
            self.assertEqual(
                [(entry["id"], entry["code"]) for entry in payload["failures"]],
                [(unknown, "job_not_found")],
            )

        with mock.patch("macrunner.cli._open_job_event_stream", side_effect=no_stream):
            code, out, err = self._run(["jobs", "wait", "--all", "--json"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertEqual([job["id"] for job in payload["jobs"]], [done["id"]])

    def test_jobs_wait_server_multi_and_all_stream_in_parallel(self):
        def wait_launch(app_id, *, progress=None, cancel_event=None):
            progress({"phase": "launching", "message": f"Opening {app_id} on the Mac…"})
            return {"app": dict(self.records[0] if app_id == "aaaaaaaaaaaa" else self.records[1]), "installed_now": False, "started_vm": False}

        with mock.patch.object(self.runtime, "launch", side_effect=wait_launch):
            done_launch = self.app.launch_jobs.wait(self.app.launch_jobs.start("aaaaaaaaaaaa")["id"], 5)
            self.assertEqual(done_launch["status"], "done")
        with mock.patch.object(
            self.runtime, "launch", side_effect=AppError("The Mac did not answer.", code="launch_failed", status=502)
        ):
            failed_launch = self.app.launch_jobs.wait(self.app.launch_jobs.start("bbbbbbbbbbbb")["id"], 5)
            self.assertEqual(failed_launch["status"], "error")

        gate = threading.Event()
        reached = threading.Event()

        def slow_install(path, *, log=None, progress=None, cancel=None, **kwargs):
            if callable(log):
                log("Working on Slow.dmg…")
            reached.set()
            gate.wait(10)
            return {"app": dict(self.installer.record), "warnings": [], "log_id": "a" * 16}

        try:
            with mock.patch.object(self.installer, "install_path", side_effect=slow_install), mock.patch(
                "macrunner.cli._context", side_effect=AssertionError("local context must not open")
            ):
                slow = self.app.install_jobs.start(self._upload_session("Slow.dmg", b"slow"))
                self.assertTrue(reached.wait(5))
                opened: list[tuple[list[str], bool]] = []
                original_open = cli._open_job_event_stream

                def recording_open(server, ids, all_jobs, **kwargs):
                    opened.append((list(ids), bool(all_jobs)))
                    return original_open(server, ids, all_jobs, **kwargs)

                with mock.patch("macrunner.cli._open_job_event_stream", side_effect=recording_open):
                    code, out, err = self._run(
                        [
                            "jobs",
                            "wait",
                            done_launch["id"],
                            failed_launch["id"],
                            slow["id"],
                            "--timeout",
                            "0.15",
                            "--json",
                        ]
                    )
                    self.assertEqual(code, 1)
                    payload = json.loads(out)
                    self.assertEqual(payload["error"]["code"], "job_wait_timeout")
                    self.assertEqual(
                        [job["id"] for job in payload["jobs"]],
                        [done_launch["id"], failed_launch["id"], slow["id"]],
                    )
                    self.assertEqual([job["status"] for job in payload["jobs"]], ["done", "error", "running"])
                    self.assertEqual(
                        {(entry["id"], entry["code"]) for entry in payload["failures"]},
                        {(failed_launch["id"], "launch_failed"), (slow["id"], "job_wait_timeout")},
                    )
                    self.assertEqual(opened, [([done_launch["id"], failed_launch["id"], slow["id"]], False)])
                    self.assertIn(f"[{slow['id']}] Working on Slow.dmg…", err)
                    self.assertNotIn(f"[{slow['id']}]", out)
                    self.assertTrue(out.lstrip().startswith("{"))
                    deadline = time.monotonic() + 2.0
                    while time.monotonic() < deadline and self.server.stream_count > 0:
                        time.sleep(0.02)
                    self.assertEqual(self.server.stream_count, 0)

                    opened.clear()
                    code, out, err = self._run(["jobs", "wait", "--all", "--timeout", "0.15", "--json"])
                    self.assertEqual(code, 1)
                    all_payload = json.loads(out)
                    self.assertEqual(opened, [([], True)])
                    self.assertEqual(
                        {job["id"] for job in all_payload["jobs"]},
                        {done_launch["id"], failed_launch["id"], slow["id"]},
                    )
                    self.assertEqual(all_payload["error"]["code"], "job_wait_timeout")
        finally:
            gate.set()
        finished = self.app.install_jobs.wait(slow["id"], 5)
        self.assertEqual(finished["status"], "done")

    def test_install_and_launch_fall_back_to_polling_when_stream_is_unavailable(self):
        def no_stream(*_args, **_kwargs):
            raise AppError("API endpoint not found.", code="not_found", status=404)

        self.installer.step_delay = 0.2
        source = self.data_dir / "Fallback.dmg"
        source.write_bytes(b"fallback")
        with mock.patch("macrunner.cli._open_job_event_stream", side_effect=no_stream):
            code, out, err = self._run(["install", str(source)])
        self.assertEqual(code, 0, err)
        self.assertIn("Installed Demo App 1.0", out)
        self.assertIn("Checking Fallback.dmg", err)

        self.runtime.step_delay = 0.2
        with mock.patch("macrunner.cli._open_job_event_stream", side_effect=no_stream):
            code, out, err = self._run(["launch", "App One"])
        self.assertEqual(code, 0, err)
        self.assertIn("Launching App One on the Mac…", out)
        self.assertIn("Launch request accepted for App One.", out)
        self.assertIn("Copying App to the Mac…", out)

    def test_jobs_wait_uses_server_streams_and_reports_results(self):
        (self.data_dir / "config.json").write_text(
            json.dumps(
                {
                    "network": {
                        "proxy_url": "http://proxy.example:8080",
                        "proxy_username": "alice",
                        "proxy_password": "WAIT-SERVER-PROXY",
                    }
                }
            ),
            encoding="utf-8",
        )
        access_key = self.server.access_key

        def wait_install(path, *, log=None, progress=None, cancel=None, **kwargs):
            if callable(log):
                log(f"Checking {Path(path).name}…")
                log(f"Key {access_key} proxy_password=WAIT-SERVER-PROXY path={Path(path)}")
            if callable(progress):
                progress(0.5, "Installing Demo App…")
            return {"app": dict(self.installer.record), "warnings": ["Sample warning"], "log_id": "e" * 16}

        with mock.patch("macrunner.cli._context", side_effect=AssertionError("local context must not open")):
            with mock.patch.object(self.installer, "install_path", side_effect=wait_install):
                session_id = self._upload_session("Wait.dmg", b"wait-data")
                done_install = self.app.install_jobs.wait(self.app.install_jobs.start(session_id)["id"], 5)
                self.assertEqual(done_install["status"], "done")
                code, out, err = self._run(["jobs", "wait", done_install["id"]])
                self.assertEqual(code, 0, err)
                for marker in ("Checking Wait.dmg…", "Installing Demo App…"):
                    self.assertEqual(err.count(marker), 1, marker)
                self.assertIn("[local path]", err)
                for marker in (
                    f"Job {done_install['id']} done: Wait.dmg",
                    "Installed: Demo App 1.0",
                    "Warning: Sample warning",
                    f"Log export: macrunner logs --export {'e' * 16} -o install.log",
                ):
                    self.assertIn(marker, out)
                for secret in (access_key, "WAIT-SERVER-PROXY", str(self.data_dir)):
                    self.assertNotIn(secret, out + err)

                code, out, err = self._run(["jobs", "wait", done_install["id"], "--json"])
                self.assertEqual(code, 0, err)
                payload = json.loads(out)
                self.assertTrue(payload["ok"])
                job = payload["job"]
                self.assertEqual(job["kind"], "install")
                self.assertEqual(job["result"]["app"]["name"], "Demo App")
                self.assertEqual(job["result"]["warnings"], ["Sample warning"])
                self.assertIn("Installing Demo App…", job["steps"])
                self.assertTrue(any("[local path]" in step for step in job["steps"]))
                self.assertEqual(err.count("Installing Demo App…"), 1)
                for secret in (access_key, "WAIT-SERVER-PROXY", str(self.data_dir)):
                    self.assertNotIn(secret, out + err)

            def wait_launch(app_id, *, progress=None, cancel_event=None):
                progress({"phase": "checking", "message": "Checking the Mac connection…"})
                progress({"phase": "launching", "message": "Opening App One on the Mac…"})
                return {"app": dict(self.records[0]), "installed_now": False, "started_vm": False}

            with mock.patch.object(self.runtime, "launch", side_effect=wait_launch):
                done_launch = self.app.launch_jobs.wait(self.app.launch_jobs.start("aaaaaaaaaaaa")["id"], 5)
                self.assertEqual(done_launch["status"], "done")
            code, out, err = self._run(["jobs", "wait", done_launch["id"]])
            self.assertEqual(code, 0, err)
            self.assertEqual(err.count("Checking the Mac connection…"), 1)
            self.assertEqual(err.count("Opening App One on the Mac…"), 1)
            self.assertIn("done: App One", out)
            self.assertIn("Launch request accepted for App One.", out)
            code, out, err = self._run(["jobs", "wait", done_launch["id"], "--json"])
            self.assertEqual(code, 0, err)
            job = json.loads(out)["job"]
            self.assertEqual(job["kind"], "launch")
            self.assertEqual(job["result"]["app"]["id"], "aaaaaaaaaaaa")
            self.assertEqual(job["steps"], ["Checking the Mac connection…", "Opening App One on the Mac…"])

            def failing_launch(app_id, *, progress=None, cancel_event=None):
                progress({"phase": "checking", "message": "Checking the Mac connection…"})
                raise AppError(
                    f"Failed with key={access_key} at C:\\Users\\Alice\\Secret.dmg token=WAIT-LAUNCH-TOKEN",
                    code="launch_failed",
                    status=502,
                )

            with mock.patch.object(self.runtime, "launch", side_effect=failing_launch):
                failed = self.app.launch_jobs.wait(self.app.launch_jobs.start("aaaaaaaaaaaa")["id"], 5)
                self.assertEqual(failed["status"], "error")
            code, out, err = self._run(["jobs", "wait", failed["id"]])
            self.assertEqual(code, 1)
            self.assertEqual(out, "")
            self.assertIn("Checking the Mac connection…", err)
            self.assertIn("Error:", err)
            self.assertIn("key=***", err)
            for secret in (access_key, "C:\\Users\\Alice\\Secret.dmg", "WAIT-LAUNCH-TOKEN"):
                self.assertNotIn(secret, out + err)
            code, out, err = self._run(["jobs", "wait", failed["id"], "--json"])
            self.assertEqual(code, 1)
            payload = json.loads(out)
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["error"]["code"], "launch_failed")
            for secret in (access_key, "C:\\Users\\Alice\\Secret.dmg", "WAIT-LAUNCH-TOKEN"):
                self.assertNotIn(secret, out + err)

            reached = threading.Event()

            def cancelable(path, *, log=None, progress=None, cancel=None, **kwargs):
                if callable(log):
                    log("Working on the install…")
                reached.set()
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    if callable(cancel):
                        cancel()
                    time.sleep(0.01)
                return {"app": dict(self.installer.record), "warnings": [], "log_id": "f" * 16}

            with mock.patch.object(self.installer, "install_path", side_effect=cancelable):
                cancel_session = self._upload_session("Cancel.dmg", b"cancel-data")
                cancel_job = self.app.install_jobs.start(cancel_session)
                self.assertTrue(reached.wait(3))
                self.assertTrue(self.app.install_jobs.cancel(cancel_job["id"]))
                canceled = self.app.install_jobs.wait(cancel_job["id"], 5)
            self.assertEqual(canceled["status"], "canceled")
            code, out, err = self._run(["jobs", "wait", cancel_job["id"], "--json"])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)["error"]["code"], "install_canceled")
            self.assertIn("Working on the install…", err)

            launch_reached = threading.Event()
            launch_gate = threading.Event()

            def slow_launch(app_id, *, progress=None, cancel_event=None):
                progress({"phase": "checking", "message": "Checking the Mac connection…"})
                launch_reached.set()
                launch_gate.wait(5)
                progress({"phase": "launching", "message": "Opening App One on the Mac…"})
                return {"app": dict(self.records[0]), "installed_now": False, "started_vm": False}

            slow_id = ""
            try:
                with mock.patch.object(self.runtime, "launch", side_effect=slow_launch):
                    slow = self.app.launch_jobs.start("bbbbbbbbbbbb")
                    slow_id = slow["id"]
                    self.assertTrue(launch_reached.wait(3))
                    code, out, err = self._run(["jobs", "wait", slow_id, "--timeout", "0.1", "--json"])
                    self.assertEqual(code, 1)
                    payload = json.loads(out)
                    self.assertEqual(payload["error"]["code"], "job_wait_timeout")
                    self.assertIn("still running", payload["error"]["message"])
                    self.assertIn("Checking the Mac connection…", err)
                    still = self.app.launch_jobs.status(slow_id)
                    self.assertEqual(still["status"], "running")
                    self.assertFalse(still["cancel_requested"])
            finally:
                launch_gate.set()
            finished = self.app.launch_jobs.wait(slow_id, 5)
            self.assertEqual(finished["status"], "done")

            code, out, err = self._run(["jobs", "wait", "0000000000000000", "--json"])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)["error"]["code"], "job_not_found")

    def test_jobs_wait_server_polls_and_streams_new_steps(self):
        snapshots = [
            {
                "id": "abababababababab",
                "kind": "install",
                "name": "Scripted.dmg",
                "status": "running",
                "message": "Step one",
                "steps": ["Step one"],
            },
            {
                "id": "abababababababab",
                "kind": "install",
                "name": "Scripted.dmg",
                "status": "running",
                "message": "Step two",
                "steps": ["Step one", "Step two"],
            },
            {
                "id": "abababababababab",
                "kind": "install",
                "name": "Scripted.dmg",
                "status": "done",
                "message": "Installed",
                "steps": ["Step one", "Step two", "Step three"],
                "app": {"id": "abcdef012345", "name": "Demo App", "version": "1.0"},
                "warnings": [],
                "log_id": "a" * 16,
            },
        ]
        calls: list[str] = []

        def scripted(server, method, path, body=None, *, timeout=15.0):
            calls.append(path)
            index = min(len(calls) - 1, len(snapshots) - 1)
            return {"ok": True, "job": dict(snapshots[index])}

        def no_stream(*_args, **_kwargs):
            raise AppError("API endpoint not found.", code="not_found", status=404)

        with mock.patch("macrunner.cli._context", side_effect=AssertionError("local context must not open")), mock.patch(
            "macrunner.cli._open_job_event_stream", side_effect=no_stream
        ), mock.patch("macrunner.cli._server_api", side_effect=scripted), mock.patch(
            "macrunner.cli.time.sleep", return_value=None
        ):
            code, out, err = self._run(["jobs", "wait", "abababababababab"])
        self.assertEqual(code, 0, err)
        self.assertEqual(calls, ["/api/install/jobs/abababababababab"] * 3)
        for step in ("Step one", "Step two", "Step three"):
            self.assertEqual(err.count(step), 1, step)
        self.assertLess(err.index("Step one"), err.index("Step two"))
        self.assertLess(err.index("Step two"), err.index("Step three"))
        self.assertIn("Job abababababababab done: Scripted.dmg", out)
        self.assertIn("Installed: Demo App 1.0", out)

    def test_jobs_wait_server_timeout_caps_slow_polls(self):
        calls: list[float] = []

        def slow_poll(server, method, path, body=None, *, timeout=15.0):
            calls.append(timeout)
            if len(calls) == 1:
                return {
                    "ok": True,
                    "job": {
                        "id": "cdcdcdcdcdcdcdcd",
                        "kind": "install",
                        "name": "Slow.dmg",
                        "status": "running",
                        "steps": ["First step"],
                        "message": "First step",
                    },
                }
            time.sleep(timeout + 0.01)
            raise AppError("MacRunner did not answer: timed out", code="server_unreachable", status=503)

        def no_stream(*_args, **_kwargs):
            raise AppError("API endpoint not found.", code="not_found", status=404)

        with mock.patch("macrunner.cli._context", side_effect=AssertionError("local context must not open")), mock.patch(
            "macrunner.cli._open_job_event_stream", side_effect=no_stream
        ), mock.patch("macrunner.cli._server_api", side_effect=slow_poll):
            started = time.monotonic()
            code, out, err = self._run(["jobs", "wait", "cdcdcdcdcdcdcdcd", "--timeout", "1", "--json"])
            elapsed = time.monotonic() - started
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["error"]["code"], "job_wait_timeout")
        self.assertIn("Stopped waiting after 1 second.", json.loads(out)["error"]["message"])
        self.assertIn("First step", err)
        self.assertEqual(len(calls), 2)
        self.assertLessEqual(calls[0], 1.0)
        self.assertLess(calls[1], 1.5)
        self.assertLess(elapsed, 3.0)

        hang_calls: list[float] = []

        def hang(server, method, path, body=None, *, timeout=15.0):
            hang_calls.append(timeout)
            time.sleep(timeout + 0.01)
            raise AppError("MacRunner did not answer: timed out", code="server_unreachable", status=503)

        with mock.patch("macrunner.cli._context", side_effect=AssertionError("local context must not open")), mock.patch(
            "macrunner.cli._open_job_event_stream", side_effect=no_stream
        ), mock.patch("macrunner.cli._server_api", side_effect=hang):
            started = time.monotonic()
            code, out, err = self._run(["jobs", "wait", "0000000000000000", "--timeout", "0.2", "--json"])
            elapsed = time.monotonic() - started
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["error"]["code"], "job_wait_timeout")
        self.assertEqual(len(hang_calls), 1)
        self.assertLessEqual(hang_calls[0], 0.25)
        self.assertLess(elapsed, 2.0)

    def test_jobs_show_uses_server_redacts_and_shows_details(self):
        (self.data_dir / "config.json").write_text(
            json.dumps(
                {
                    "runtime": {"qemu": {"osk": "SERVER-OSK-SECRET"}},
                    "network": {
                        "proxy_url": "http://proxy.example:8080",
                        "proxy_username": "alice",
                        "proxy_password": "SERVER-PROXY-SECRET",
                    },
                }
            ),
            encoding="utf-8",
        )
        access_key = self.server.access_key
        calls: list[Path] = []

        def flaky(path, *, log=None, progress=None, cancel=None, **kwargs):
            calls.append(Path(path))
            if log:
                log(f"Checking {Path(path).name}…")
            if progress:
                progress(0.5, "Installing Demo App…")
            if len(calls) == 1:
                error = InstallError(
                    (
                        f"Failed at C:\\Users\\Alice\\Demo.dmg token=LOCAL-TOKEN-2 key={access_key} "
                        "password=LOCAL-PASSWORD-1 osk=SERVER-OSK-SECRET proxy=SERVER-PROXY-SECRET "
                        "Authorization: Bearer SERVER-AUTH-LEAK access_token=SERVER-ACCESS-LEAK "
                        "client_secret=SERVER-CLIENT-LEAK C:/Users/Alice/Forward.dmg "
                        "/tmp/My Folder/Server.dmg"
                    ),
                    code="install_failed",
                )
                error.log_id = "c" * 16  # type: ignore[attr-defined]
                raise error
            return {"app": dict(self.installer.record), "warnings": ["Sample warning"], "log_id": "d" * 16}

        secrets = (
            access_key,
            "LOCAL-TOKEN-2",
            "LOCAL-PASSWORD-1",
            "SERVER-OSK-SECRET",
            "SERVER-PROXY-SECRET",
            "SERVER-AUTH-LEAK",
            "SERVER-ACCESS-LEAK",
            "SERVER-CLIENT-LEAK",
            "C:\\Users\\Alice\\Demo.dmg",
            "C:/Users/Alice/Forward.dmg",
            "/tmp/My Folder/Server.dmg",
            str(self.data_dir),
        )
        with mock.patch("macrunner.cli._context", side_effect=AssertionError("local context must not open")):
            with mock.patch.object(self.installer, "install_path", side_effect=flaky):
                session_id = self._upload_session("Failed.dmg", b"failed")
                failed = self.app.install_jobs.wait(self.app.install_jobs.start(session_id)["id"], 5)
                self.assertEqual(failed["status"], "error")
                code, out, err = self._run(["jobs", "show", failed["id"], "--json"])
                self.assertEqual(code, 0, err)
                payload = json.loads(out)
                job = payload["job"]
                self.assertEqual(job["kind"], "install")
                self.assertEqual(job["error"]["code"], "install_failed")
                self.assertEqual(job["steps"], ["Checking Failed.dmg…", "Installing Demo App…"])
                self.assertEqual(job["log_export"]["log_id"], "c" * 16)
                self.assertEqual(job["log_export"]["url"], f"/api/install/logs/{'c' * 16}/export")
                self.assertEqual(job["log_export"]["command"], f"macrunner logs --export {'c' * 16} -o install.log")
                self.assertEqual(job["session_id"], "***")
                for secret in secrets:
                    self.assertNotIn(secret, out)

                code, out, err = self._run(["jobs", "show", failed["id"]])
                self.assertEqual(code, 0, err)
                for marker in (
                    "Steps:",
                    "Checking Failed.dmg…",
                    "Result:",
                    "Error:",
                    "install_failed",
                    "Log export:",
                    f"macrunner logs --export {'c' * 16} -o install.log",
                    f"/api/install/logs/{'c' * 16}/export",
                ):
                    self.assertIn(marker, out)
                for secret in secrets:
                    self.assertNotIn(secret, out)

                session_id = self._upload_session("Done.dmg", b"done-data")
                done = self.app.install_jobs.wait(self.app.install_jobs.start(session_id)["id"], 5)
                self.assertEqual(done["status"], "done")
                code, out, err = self._run(["jobs", "show", done["id"], "--json"])
                self.assertEqual(code, 0, err)
                job = json.loads(out)["job"]
                self.assertEqual(job["result"]["app"]["name"], "Demo App")
                self.assertEqual(job["result"]["warnings"], ["Sample warning"])
                self.assertEqual(job["steps"], ["Checking Done.dmg…", "Installing Demo App…"])
                self.assertEqual(job["log_export"]["command"], f"macrunner logs --export {'d' * 16} -o install.log")
                for secret in secrets:
                    self.assertNotIn(secret, out)

            def fake_launch(app_id, *, progress=None, cancel_event=None):
                progress({"phase": "checking", "message": "Checking the Mac connection…"})
                progress({"phase": "launching", "message": "Opening App One on the Mac…"})
                return {"app": dict(self.records[0]), "installed_now": False, "started_vm": False}

            with mock.patch.object(self.runtime, "launch", side_effect=fake_launch):
                launch = self.app.launch_jobs.wait(self.app.launch_jobs.start("aaaaaaaaaaaa")["id"], 5)
                self.assertEqual(launch["status"], "done")
            code, out, err = self._run(["jobs", "show", launch["id"]])
            self.assertEqual(code, 0, err)
            for marker in (
                "Kind: launch",
                "Name: App One",
                "Checking the Mac connection…",
                "Opening App One on the Mac…",
                "Result:",
                "started_vm",
                "Log export: none",
            ):
                self.assertIn(marker, out)
            code, out, err = self._run(["jobs", "show", launch["id"], "--json"])
            self.assertEqual(code, 0, err)
            job = json.loads(out)["job"]
            self.assertEqual(job["kind"], "launch")
            self.assertEqual(job["result"]["app"]["id"], "aaaaaaaaaaaa")
            self.assertEqual(job["steps"], ["Checking the Mac connection…", "Opening App One on the Mac…"])
            self.assertIsNone(job["log_export"])
            code, out, err = self._run(["jobs", "show", "0000000000000000", "--json"])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)["error"]["code"], "job_not_found")

    def test_send_and_receive_use_server(self):
        with mock.patch("macrunner.cli._context", side_effect=AssertionError("local context must not open")):
            source = self.data_dir / "Report.pdf"
            source.write_bytes(b"pdf-bytes")
            code, out, err = self._run(["send", str(source), "--folder", "Downloads"])
            self.assertEqual(code, 0, err)
            self.assertIn("Sent Report.pdf (9 B) to ~/Downloads/Report.pdf on the Mac.", out)
            self.assertEqual(self.transfers.send_calls[0]["folder"], "Downloads")
            self.assertEqual(self.transfers.send_calls[0]["content"], b"pdf-bytes")
            self.assertEqual(list((self.data_dir / "tmp" / "uploads").iterdir()), [])

            second = self.data_dir / "Two.zip"
            second.write_bytes(b"zip")
            code, out, err = self._run(["send", str(second), "--json"])
            self.assertEqual(code, 0, err)
            payload = json.loads(out)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["filename"], "Two.zip")
            self.assertEqual(payload["remote_path"], "~/MacRunner/Two.zip")
            self.assertEqual(self.transfers.send_calls[1]["content"], b"zip")

            self.transfers.send_error = AppError("The Mac did not answer.", code="transfer_failed", status=502)
            third = self.data_dir / "Fail.txt"
            third.write_bytes(b"x")
            code, _out, err = self._run(["send", str(third)])
            self.assertEqual(code, 1)
            self.assertIn("The Mac did not answer.", err)
            self.assertEqual(list((self.data_dir / "tmp" / "uploads").iterdir()), [])
            self.transfers.send_error = None

            self.transfers.download_files["~/Documents/Remote Report.pdf"] = (
                "Remote Report.pdf",
                b"remote-data",
            )
            outdir = self.data_dir / "recv"
            outdir.mkdir()
            code, out, err = self._run(["receive", "~/Documents/Remote Report.pdf", "-o", str(outdir)])
            self.assertEqual(code, 0, err)
            target = outdir / "Remote Report.pdf"
            self.assertEqual(target.read_bytes(), b"remote-data")
            self.assertIn(f"Saved Remote Report.pdf (11 B) to {target}.", out)
            self.assertEqual(self.transfers.discard_download is not None, True)
            self.assertEqual(self.transfers.downloads, {})

            self.transfers.download_files["~/Two.bin"] = ("Two.bin", b"12345")
            explicit = self.data_dir / "two.bin"
            code, out, err = self._run(["receive", "~/Two.bin", "-o", str(explicit), "--json"])
            self.assertEqual(code, 0, err)
            payload = json.loads(out)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["filename"], "Two.bin")
            self.assertEqual(payload["path"], str(explicit))
            self.assertEqual(payload["size_bytes"], 5)
            self.assertEqual(explicit.read_bytes(), b"12345")

            code, _out, err = self._run(["receive", "~/Missing.bin", "-o", str(self.data_dir / "missing.bin")])
            self.assertEqual(code, 1)
            self.assertIn("not found", err)

    def test_cli_falls_back_when_no_healthy_server_runs(self):
        with tempfile.TemporaryDirectory() as other, mock.patch.dict(os.environ, {"MACRUNNER_HOME": other}):
            local = SimpleNamespace(library=SimpleNamespace(list_apps=lambda: [make_record("cccccccccccc", "Local App")]))
            self.assertIsNone(cli._live_server())
            with mock.patch("macrunner.cli._context", return_value=local):
                code, out, err = self._run(["list", "--json"])
            self.assertEqual(code, 0, err)
            self.assertEqual([app["name"] for app in json.loads(out)["apps"]], ["Local App"])

            state = Path(other) / "server_state.json"
            state.write_text(
                json.dumps(
                    {
                        "pid": os.getpid(),
                        "port": self.port,
                        "url": f"http://127.0.0.1:{self.port}/",
                        "access_key": "wrong-key",
                    }
                ),
                encoding="utf-8",
            )
            self.assertIsNone(cli._live_server())
            with mock.patch("macrunner.cli._context", return_value=local):
                code, out, err = self._run(["list", "--json"])
            self.assertEqual(code, 0, err)
            self.assertEqual([app["name"] for app in json.loads(out)["apps"]], ["Local App"])
    def test_jobs_wait_server_and_local_paths_give_same_result_for_same_job(self):
        def finish_same(path, *, log=None, progress=None, cancel=None, **kwargs):
            if callable(log):
                log("Checking Same.dmg…")
            if callable(progress):
                progress(0.5, "Installing Demo App…")
            return {"app": dict(self.installer.record), "warnings": [], "log_id": "e" * 16}

        with mock.patch.object(self.installer, "install_path", side_effect=finish_same):
            session = self._upload_session("Same.dmg", b"same-bytes")
            job = self.app.install_jobs.wait(self.app.install_jobs.start(session)["id"], 5)
        self.assertEqual(job["status"], "done")
        context = SimpleNamespace(
            install_jobs=self.app.install_jobs,
            launch_jobs=self.app.launch_jobs,
            library=self.library,
            data_dir=self.data_dir,
            config_store=self.app.config_store,
            close=lambda: None,
        )
        for argv in (["jobs", "wait", job["id"], "--json"], ["jobs", "wait", job["id"]]):
            code_server, out_server, err_server = self._run(argv)
            with mock.patch("macrunner.cli._live_server", return_value=None), mock.patch(
                "macrunner.cli._context", return_value=context
            ):
                code_local, out_local, err_local = self._run(argv)
            self.assertEqual(code_local, code_server, argv)
            self.assertEqual(code_server, 0, err_server)
            if "--json" in argv:
                self.assertEqual(json.loads(out_local), json.loads(out_server), argv)
            else:
                self.assertEqual(out_local, out_server, argv)
            self.assertEqual(err_local, err_server, argv)
            self.assertIn("Checking Same.dmg…", err_server)
            self.assertIn("Installing Demo App…", err_server)

        with mock.patch.object(self.installer, "install_path", side_effect=InstallError("The disk is full.")):
            failed_session = self._upload_session("Fail.dmg", b"fail-bytes")
            failed_job = self.app.install_jobs.wait(self.app.install_jobs.start(failed_session)["id"], 5)
        self.assertEqual(failed_job["status"], "error")
        for argv in (["jobs", "wait", failed_job["id"], "--json"], ["jobs", "wait", failed_job["id"]]):
            code_server, out_server, err_server = self._run(argv)
            with mock.patch("macrunner.cli._live_server", return_value=None), mock.patch(
                "macrunner.cli._context", return_value=context
            ):
                code_local, out_local, err_local = self._run(argv)
            self.assertEqual(code_local, code_server, argv)
            self.assertEqual(code_server, 1, err_server)
            if "--json" in argv:
                self.assertEqual(json.loads(out_local), json.loads(out_server), argv)
            else:
                self.assertEqual(out_local, out_server, argv)
            self.assertEqual(err_local, err_server, argv)
            if "--json" in argv:
                self.assertIn("The disk is full.", out_server)
            else:
                self.assertIn("Not installed", err_server)

    def test_jobs_wait_reconnects_with_last_event_id_and_redacts_replayed_steps(self):
        secret = "RECONNECT-PLAIN-SECRET-91B"
        (self.data_dir / "config.json").write_text(
            json.dumps({"secrets": {"opaque_identifier": secret}}),
            encoding="utf-8",
        )
        first_id = "000000000001-aaaaaaaaaaaaaaaa"
        second_id = "000000000002-bbbbbbbbbbbbbbbb"
        third_id = "000000000003-cccccccccccccccc"
        base = {
            "id": "abababababababab",
            "kind": "install",
            "name": "Reconnect.dmg",
            "app": None,
        }

        def frame(event: str, data: dict, event_id: str = "") -> bytes:
            prefix = f"id: {event_id}\n" if event_id else ""
            return (prefix + f"event: {event}\ndata: {json.dumps(data)}\n\n").encode("utf-8")

        calls: list[dict] = []

        def fake_open(server, ids, all_jobs, *, timeout=15.0, last_event_id=""):
            calls.append({"ids": list(ids), "all": bool(all_jobs), "last_event_id": last_event_id})
            if len(calls) == 1:
                return io.BytesIO(
                    frame(
                        "job",
                        {
                            **base,
                            "status": "running",
                            "message": "Step one",
                            "steps": ["Step one"],
                        },
                        first_id,
                    )
                )
            self.assertEqual(last_event_id, first_id)
            return io.BytesIO(
                frame(
                    "job",
                    {
                        **base,
                        "status": "running",
                        "message": f"Step two {secret}",
                        "steps": ["Step one", f"Step two {secret}"],
                    },
                    second_id,
                )
                + frame(
                    "job",
                    {
                        **base,
                        "status": "done",
                        "message": "Installed",
                        "steps": ["Step one", f"Step two {secret}", "Step three"],
                        "app": {"id": "abcdef012345", "name": "Demo App", "version": "1.0"},
                        "warnings": [],
                        "log_id": "a" * 16,
                    },
                    third_id,
                )
                + frame("end", {"ok": True})
            )

        with mock.patch("macrunner.cli._open_job_event_stream", side_effect=fake_open):
            code, out, err = self._run(["jobs", "wait", "abababababababab", "--json"])
        self.assertEqual(code, 0, err)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], {"ids": ["abababababababab"], "all": False, "last_event_id": ""})
        self.assertEqual(calls[1]["last_event_id"], first_id)
        payload = json.loads(out)
        self.assertEqual(payload["job"]["status"], "done")
        self.assertNotIn(secret, out)
        self.assertNotIn(secret, err)
        self.assertIn("Step one", err)
        self.assertIn("Step two", err)
        self.assertIn("Step three", err)
        self.assertIn("***", err)
        for step in ("Step one", "Step two", "Step three"):
            self.assertEqual(err.count(step), 1, step)


if __name__ == "__main__":
    unittest.main()
