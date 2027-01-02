"""Tests for launch progress, local VM auto-start, SSH wait, and background launch jobs."""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from macrunner import cli
from macrunner.config import ConfigStore
from macrunner.launchjobs import LaunchJobManager
from macrunner.library import Library
from macrunner.remote import CommandResult, MacHost, RemoteError
from macrunner.runtime import RuntimeManager, RuntimeOffline
from macrunner.server import ACCESS_KEY_HEADER, AppContext, make_server
from macrunner.util import AppError, now_iso


APP_ID = "abcdef012345"
FINGERPRINT = "a" * 64


def make_record(**overrides):
    record = {
        "id": APP_ID,
        "name": "Test App",
        "bundle_id": "com.example.test",
        "bundle_name": "Test App.app",
        "executable": "Test",
        "fingerprint": FINGERPRINT,
        "architectures": ["arm64"],
        "min_macos": "13.0",
        "size_bytes": 1024,
        "version": "1.0",
        "added_at": now_iso(),
    }
    record.update(overrides)
    return record


def seed_installed_app(app: AppContext, record: dict | None = None) -> dict:
    record = dict(record or make_record())
    app_id = record["id"]
    staging = app.data_dir / "tmp" / f"seed-{app_id}"
    (staging / "Contents" / "MacOS").mkdir(parents=True, exist_ok=True)
    (staging / "Contents" / "Info.plist").write_text("<plist version=\"1.0\"/>", encoding="utf-8")
    (staging / "Contents" / "MacOS" / str(record.get("executable") or "Test")).write_text("#!/bin/sh\n", encoding="utf-8")
    record.setdefault("app_dir", "app")
    return app.library.finalize_install(app_id, staging, record)


class FakeProcess:
    def __init__(self, *, returncode: int = 0, stderr: bytes = b"", wait_raises: bool = False):
        self.returncode = returncode
        self.stderr = io.BytesIO(stderr)
        self.data = bytearray()
        self.stdin = self
        self.flushed = 0
        self.stdin_closed = False
        self.stderr_closed = False
        self.killed = False
        self.wait_raises = wait_raises
        self.wait_calls: list = []

    @property
    def closed(self) -> bool:
        return self.stdin_closed

    def write(self, data: bytes) -> int:
        self.data.extend(data)
        return len(data)

    def flush(self) -> None:
        self.flushed += 1

    def close(self) -> None:
        self.stdin_closed = True

    def wait(self, timeout=None) -> int:
        self.wait_calls.append(timeout)
        if self.wait_raises:
            self.wait_raises = False
            raise subprocess.TimeoutExpired("ssh", timeout)
        return self.returncode

    def kill(self) -> None:
        self.killed = True


class MacHostUploadTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.host = MacHost(host="192.168.1.20", port=22, user="me", key_path="", tmp_dir=self.root / "tmp")
        self.host.ssh_path = "/usr/bin/ssh"
        self.host.scp_path = "/usr/bin/scp"

    def tearDown(self):
        self._tmp.cleanup()

    def test_upload_streams_over_ssh_and_reports_progress(self):
        source = self.root / "Large App.dmg"
        data = b"x" * (300 * 1024 + 17)
        source.write_bytes(data)
        proc = FakeProcess()
        calls = []
        with mock.patch.object(self.host, "validate") as validate, mock.patch(
            "macrunner.remote.subprocess.Popen", return_value=proc
        ) as popen:
            self.host.upload(
                source,
                ".macrunner/incoming/abcdef012345.dmg",
                progress=lambda done, total: calls.append((done, total)),
            )
        validate.assert_called_once_with(need_upload=True)
        args = popen.call_args.args[0]
        self.assertEqual(args[0], "/usr/bin/ssh")
        self.assertIn("-T", args)
        self.assertIn("me@192.168.1.20", args)
        self.assertEqual(
            args[-1],
            "TARGET=\"$HOME\"/'.macrunner/incoming/abcdef012345.dmg'; mkdir -p \"$(dirname \"$TARGET\")\" && cat > \"$TARGET\"",
        )
        self.assertEqual(popen.call_args.kwargs["stdin"], subprocess.PIPE)
        self.assertEqual(bytes(proc.data), data)
        self.assertTrue(proc.stdin_closed)
        self.assertEqual(calls[0], (0, len(data)))
        self.assertEqual(calls[-1], (len(data), len(data)))
        self.assertTrue(any(0 < done < len(data) for done, _total in calls))

    def test_upload_reports_friendly_remote_error(self):
        source = self.root / "app.zip"
        source.write_bytes(b"zip")
        proc = FakeProcess(returncode=1, stderr=b"Permission denied (publickey).\n")
        with mock.patch.object(self.host, "validate"), mock.patch(
            "macrunner.remote.subprocess.Popen", return_value=proc
        ):
            with self.assertRaises(RemoteError) as ctx:
                self.host.upload(source, ".macrunner/incoming/app.zip")
        self.assertIn("SSH login was rejected", ctx.exception.message)

    def test_upload_timeout_kills_ssh(self):
        source = self.root / "app.dmg"
        source.write_bytes(b"dmg")
        proc = FakeProcess(wait_raises=True)
        with mock.patch.object(self.host, "validate"), mock.patch(
            "macrunner.remote.subprocess.Popen", return_value=proc
        ):
            with self.assertRaises(RemoteError) as ctx:
                self.host.upload(source, ".macrunner/incoming/app.dmg", timeout=120)
        self.assertIn("timed out", ctx.exception.message)
        self.assertTrue(proc.killed)

    def test_ensure_installed_reports_copy_progress_for_dmg(self):
        source = self.root / "source.dmg"
        payload = b"dmg-bytes"
        source.write_bytes(payload)
        library = mock.Mock()
        library.source_path.return_value = source
        app = make_record(source_file="source.dmg")
        events = []

        def fake_upload(path, remote_rel, progress=None, cancel_event=None):
            self.assertEqual(remote_rel, f".macrunner/incoming/{APP_ID}.dmg")
            progress(0, len(payload))
            progress(len(payload), len(payload))

        with mock.patch.object(
            self.host,
            "run",
            side_effect=[CommandResult(0, "", ""), CommandResult(0, "MACRUNNER_INSTALLED", "")],
        ), mock.patch.object(self.host, "upload", side_effect=fake_upload) as upload:
            installed = self.host.ensure_installed(app, library, progress=events.append)

        self.assertTrue(installed)
        upload.assert_called_once()
        phases = [event["phase"] for event in events]
        self.assertEqual(phases, ["checking", "copying", "copying", "copying", "installing"])
        copying = [event for event in events if event["phase"] == "copying"]
        self.assertEqual(copying[0]["bytes_done"], 0)
        self.assertEqual(copying[0]["bytes_total"], len(payload))
        self.assertEqual(copying[-1]["bytes_done"], len(payload))
        self.assertEqual(copying[-1]["bytes_total"], len(payload))
        self.assertIn("Copying Test App to the Mac", copying[0]["message"])
        self.assertIn("Installing Test App on the Mac", events[-1]["message"])

    def test_ensure_installed_reports_packing_and_copy_progress_for_bundle(self):
        bundle = self.root / "Test App.app"
        (bundle / "Contents" / "MacOS").mkdir(parents=True)
        (bundle / "Contents" / "Info.plist").write_text("<plist/>", encoding="utf-8")
        (bundle / "Contents" / "MacOS" / "Test").write_text("#!/bin/sh\n", encoding="utf-8")
        library = mock.Mock()
        library.bundle_path.return_value = bundle
        app = make_record()
        events = []
        uploads = []

        def fake_upload(path, remote_rel, progress=None, cancel_event=None):
            uploads.append((Path(path), remote_rel))
            total = Path(path).stat().st_size
            progress(0, total)
            progress(total, total)

        with mock.patch.object(
            self.host,
            "run",
            side_effect=[CommandResult(0, "", ""), CommandResult(0, "MACRUNNER_INSTALLED", "")],
        ), mock.patch.object(self.host, "upload", side_effect=fake_upload):
            installed = self.host.ensure_installed(app, library, progress=events.append)

        self.assertTrue(installed)
        self.assertEqual(uploads[0][1], f".macrunner/incoming/{APP_ID}.tar.gz")
        self.assertTrue(uploads[0][0].name.endswith(".tar.gz"))
        phases = [event["phase"] for event in events]
        self.assertIn("packing", phases)
        self.assertIn("installing", phases)
        self.assertEqual(phases.count("copying"), 3)
        self.assertLess(phases.index("packing"), phases.index("copying"))

    def test_ensure_installed_skips_copy_when_fingerprint_matches(self):
        library = mock.Mock()
        app = make_record()
        events = []
        with mock.patch.object(
            self.host, "run", return_value=CommandResult(0, FINGERPRINT + "\n", "")
        ), mock.patch.object(self.host, "upload") as upload:
            installed = self.host.ensure_installed(app, library, progress=events.append)
        self.assertFalse(installed)
        upload.assert_not_called()
        self.assertEqual([event["phase"] for event in events], ["checking"])


class RuntimeLaunchFlowTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.store = ConfigStore(self.root)
        self.store.update({"runtime": {"mode": "qemu"}})
        self.library = mock.Mock()
        self.qemu = mock.Mock()
        self.runtime = RuntimeManager(self.store, self.library, self.qemu, self.root)
        self.record = make_record()
        self.library.get_app.return_value = self.record
        self.library.mark_launched.return_value = {**self.record, "last_launched_at": "2026-12-23T00:00:00Z"}
        self.host = mock.Mock()
        self.host.ensure_installed.return_value = False
        self.runtime.get_host = mock.Mock(return_value=self.host)

    def tearDown(self):
        self.runtime.close()
        self._tmp.cleanup()

    def test_launch_starts_stopped_vm_waits_for_ssh_and_reports_progress(self):
        state = {"running": False}
        self.qemu.status.side_effect = lambda cfg: {"running": state["running"]}

        def fake_start():
            state["running"] = True
            return {"already_running": False, "pid": 4321}

        self.runtime.start_vm = mock.Mock(side_effect=fake_start)
        self.runtime.status = mock.Mock(
            side_effect=[
                {"online": False, "reason": "SSH connection refused on 127.0.0.1:2222."},
                {"online": True, "macos": {"version": "14.6.1", "arch": "arm64"}},
            ]
        )
        self.runtime.LAUNCH_SSH_POLL_INTERVAL = 0.001

        def fake_ensure(record, library, progress=None):
            self.assertIsNotNone(progress)
            progress({"phase": "copying", "message": "Copying Test App to the Mac…", "bytes_done": 5, "bytes_total": 10})
            progress({"phase": "copying", "message": "Copying Test App to the Mac…", "bytes_done": 10, "bytes_total": 10})
            progress({"phase": "installing", "message": "Installing Test App on the Mac…"})
            return True

        self.host.ensure_installed.side_effect = fake_ensure
        events = []
        result = self.runtime.launch(APP_ID, progress=events.append)

        self.runtime.start_vm.assert_called_once_with()
        self.assertEqual(self.runtime.status.call_count, 2)
        self.assertTrue(result["started_vm"])
        self.assertTrue(result["installed_now"])
        self.assertEqual(result["app"]["last_launched_at"], "2026-12-23T00:00:00Z")
        self.host.ensure_installed.assert_called_once()
        self.assertTrue(callable(self.host.ensure_installed.call_args.kwargs["progress"]))
        self.host.launch.assert_called_once_with(self.record)
        self.library.mark_launched.assert_called_once_with(APP_ID)
        phases = [event["phase"] for event in events]
        self.assertEqual(
            phases,
            ["checking", "starting_vm", "waiting_ssh", "copying", "copying", "installing", "launching"],
        )

    def test_launch_waits_for_ssh_when_vm_is_already_running(self):
        self.qemu.status.return_value = {"running": True}
        self.runtime.start_vm = mock.Mock()
        self.runtime.status = mock.Mock(
            side_effect=[
                {"online": False, "reason": "SSH connection refused on 127.0.0.1:2222."},
                {"online": True, "macos": {"version": "14.6.1", "arch": "arm64"}},
            ]
        )
        self.runtime.LAUNCH_SSH_POLL_INTERVAL = 0.001
        events = []
        result = self.runtime.launch(APP_ID, progress=events.append)
        self.runtime.start_vm.assert_not_called()
        self.assertFalse(result["started_vm"])
        self.assertFalse(result["installed_now"])
        self.assertEqual(self.runtime.status.call_count, 2)
        self.assertIn("waiting_ssh", [event["phase"] for event in events])
        self.host.launch.assert_called_once_with(self.record)

    def test_launch_fails_early_when_ssh_rejects_login(self):
        self.qemu.status.return_value = {"running": True}
        self.runtime.start_vm = mock.Mock()
        self.runtime.status = mock.Mock(
            return_value={"online": False, "reason": "SSH login was rejected. Check the user name."}
        )
        self.runtime.LAUNCH_SSH_TIMEOUT = 30.0
        started = time.monotonic()
        with self.assertRaises(RuntimeOffline) as ctx:
            self.runtime.launch(APP_ID, progress=[].append)
        self.assertLess(time.monotonic() - started, 2.0)
        self.assertIn("login was rejected", ctx.exception.message)
        self.assertEqual(self.runtime.status.call_count, 1)
        self.host.ensure_installed.assert_not_called()
        self.library.mark_launched.assert_not_called()

    def test_launch_times_out_waiting_for_ssh(self):
        self.qemu.status.return_value = {"running": True}
        self.runtime.start_vm = mock.Mock()
        self.runtime.status = mock.Mock(
            return_value={"online": False, "reason": "SSH connection refused on 127.0.0.1:2222."}
        )
        self.runtime.LAUNCH_SSH_TIMEOUT = 0.025
        self.runtime.LAUNCH_SSH_POLL_INTERVAL = 0.005
        events = []
        with self.assertRaises(AppError) as ctx:
            self.runtime.launch(APP_ID, progress=events.append)
        self.assertEqual(ctx.exception.code, "ssh_timeout")
        self.assertEqual(ctx.exception.status, 504)
        self.assertIn("SSH did not answer", ctx.exception.message)
        self.assertIn("Remote Login", ctx.exception.message)
        self.assertIn("waiting_ssh", [event["phase"] for event in events])
        self.host.ensure_installed.assert_not_called()

    def test_launch_fails_if_vm_stops_while_waiting_for_ssh(self):
        self.qemu.status.return_value = {"running": False}
        self.runtime.start_vm = mock.Mock(return_value={"already_running": False})
        self.runtime.status = mock.Mock(
            return_value={"online": False, "reason": "SSH connection refused on 127.0.0.1:2222."}
        )
        with self.assertRaises(RuntimeOffline) as ctx:
            self.runtime.launch(APP_ID)
        self.assertIn("stopped before SSH became ready", ctx.exception.message)
        self.runtime.start_vm.assert_called_once_with()
        self.host.ensure_installed.assert_not_called()

    def test_launch_propagates_vm_start_error(self):
        self.qemu.status.return_value = {"running": False}
        self.runtime.start_vm = mock.Mock(
            side_effect=AppError("The macOS disk is not ready. Finish VM setup first.", code="vm_not_ready")
        )
        self.runtime.status = mock.Mock()
        with self.assertRaises(AppError) as ctx:
            self.runtime.launch(APP_ID)
        self.assertEqual(ctx.exception.code, "vm_not_ready")
        self.runtime.status.assert_not_called()
        self.host.ensure_installed.assert_not_called()
        self.host.launch.assert_not_called()

    def test_launch_writes_phases_and_copy_progress_to_launch_log(self):
        state = {"running": False}
        self.qemu.status.side_effect = lambda cfg: {"running": state["running"]}

        def fake_start():
            state["running"] = True
            return {"already_running": False, "pid": 4321}

        self.runtime.start_vm = mock.Mock(side_effect=fake_start)
        self.runtime.status = mock.Mock(
            return_value={"online": True, "macos": {"version": "14.6.1", "arch": "arm64"}}
        )

        def fake_ensure(record, library, progress=None):
            progress({"phase": "copying", "message": "Copying Test App to the Mac…", "bytes_done": 5, "bytes_total": 100})
            progress({"phase": "copying", "message": "Copying Test App to the Mac…", "bytes_done": 15, "bytes_total": 100})
            progress({"phase": "copying", "message": "Copying Test App to the Mac…", "bytes_done": 100, "bytes_total": 100})
            progress({"phase": "installing", "message": "Installing Test App on the Mac…"})
            return True

        self.host.ensure_installed.side_effect = fake_ensure
        self.runtime.launch(APP_ID, progress=[].append)

        text = self.runtime.launch_log_path.read_text(encoding="utf-8")
        self.assertIn("Launch started for Test App (abcdef012345).", text)
        self.assertIn("checking: Checking the macOS VM…", text)
        self.assertIn("starting_vm: Starting the macOS VM…", text)
        self.assertIn("copying: Copying Test App to the Mac…", text)
        self.assertIn("copying: 15%", text)
        self.assertIn("copying: 100%", text)
        self.assertIn("installing: Installing Test App on the Mac…", text)
        self.assertIn("launching: Opening Test App on the Mac…", text)
        self.assertIn("Launch finished for Test App (abcdef012345): started the VM, copied the app.", text)

    def test_launch_logs_failures_and_stays_bounded(self):
        self.qemu.status.return_value = {"running": True}
        self.runtime.status = mock.Mock(
            return_value={"online": False, "reason": "SSH login was rejected. Check the user name."}
        )
        with self.assertRaises(RuntimeOffline):
            self.runtime.launch(APP_ID)
        text = self.runtime.launch_log_text()
        self.assertIn("Launch failed for Test App (abcdef012345): runtime_offline:", text)
        self.assertIn("login was rejected", text)

        self.runtime.MAX_LAUNCH_LOG_BYTES = 4096
        for index in range(100):
            self.runtime._write_launch_log(f"line {index} " + "X" * 600)
        raw = self.runtime.launch_log_path.read_bytes()
        self.assertLessEqual(len(raw), self.runtime.MAX_LAUNCH_LOG_BYTES + 700)
        self.assertTrue(raw.startswith(b"[Earlier launch log lines were removed.]\n"))
        self.assertIn(b"line 99", raw)
        self.assertNotIn(b"line 0 ", raw)


class LaunchJobManagerTests(unittest.TestCase):
    def test_job_tracks_copy_bytes_and_finishes(self):
        gate = threading.Event()
        reached = threading.Event()

        def fake_launch(app_id, *, progress=None):
            progress({"phase": "starting_vm", "message": "Starting the macOS VM…"})
            progress(
                {
                    "phase": "copying",
                    "message": "Copying Test App to the Mac…",
                    "bytes_done": 50,
                    "bytes_total": 100,
                }
            )
            reached.set()
            gate.wait(5)
            progress({"phase": "installing", "message": "Installing Test App on the Mac…"})
            return {"app": make_record(), "installed_now": True, "started_vm": True}

        manager = LaunchJobManager(SimpleNamespace(launch=fake_launch))
        started = manager.start(APP_ID)
        self.assertTrue(reached.wait(2))
        running = manager.status(started["id"])
        self.assertEqual(running["status"], "running")
        self.assertEqual(running["phase"], "copying")
        self.assertEqual(running["bytes_done"], 50)
        self.assertEqual(running["bytes_total"], 100)
        self.assertAlmostEqual(running["progress"], 0.55)
        self.assertIn("Copying Test App", running["message"])
        self.assertIsNone(running["result"])

        gate.set()
        done = manager.wait(started["id"], 5)
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["phase"], "done")
        self.assertEqual(done["progress"], 1.0)
        self.assertEqual(done["message"], "Launched")
        self.assertTrue(done["result"]["started_vm"])
        self.assertTrue(done["result"]["installed_now"])

    def test_duplicate_running_job_for_app_is_reused(self):
        gate = threading.Event()
        calls = []

        def fake_launch(app_id, *, progress=None):
            calls.append(app_id)
            gate.wait(5)
            return {"app": make_record(), "installed_now": False, "started_vm": False}

        manager = LaunchJobManager(SimpleNamespace(launch=fake_launch))
        first = manager.start(APP_ID)
        second = manager.start(APP_ID)
        self.assertEqual(first["id"], second["id"])
        gate.set()
        done = manager.wait(first["id"], 5)
        self.assertEqual(done["status"], "done")
        self.assertEqual(calls, [APP_ID])
        third = manager.start(APP_ID)
        self.assertNotEqual(third["id"], first["id"])
        manager.wait(third["id"], 5)

    def test_job_stores_app_error(self):
        def fake_launch(app_id, *, progress=None):
            raise AppError("SSH did not answer within 180 seconds.", code="ssh_timeout", status=504)

        manager = LaunchJobManager(SimpleNamespace(launch=fake_launch))
        job = manager.wait(manager.start(APP_ID)["id"], 5)
        self.assertEqual(job["status"], "error")
        self.assertEqual(job["phase"], "error")
        self.assertEqual(job["message"], "Launch failed")
        self.assertEqual(job["error"]["code"], "ssh_timeout")
        self.assertEqual(job["error"]["status"], 504)
        self.assertIn("SSH did not answer", job["error"]["message"])
        self.assertIsNone(job["result"])

    def test_job_hides_unexpected_exception_details(self):
        def fake_launch(app_id, *, progress=None):
            raise RuntimeError("secret stack detail")

        manager = LaunchJobManager(SimpleNamespace(launch=fake_launch))
        job = manager.wait(manager.start(APP_ID)["id"], 5)
        self.assertEqual(job["status"], "error")
        self.assertEqual(job["error"]["code"], "launch_failed")
        self.assertNotIn("secret stack detail", job["error"]["message"])

    def test_clear_history_keeps_running_job_and_saves_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            gate = threading.Event()
            reached = threading.Event()

            def fake_launch(app_id, *, progress=None):
                if app_id != "done-app":
                    reached.set()
                    gate.wait(5)
                return {"app": make_record(id=app_id), "installed_now": False, "started_vm": False}

            manager = LaunchJobManager(SimpleNamespace(launch=fake_launch), data_dir)
            first = manager.wait(manager.start("done-app")["id"], 5)
            self.assertEqual(first["status"], "done")
            second = manager.start("blocked-app")
            try:
                self.assertTrue(reached.wait(2))
                self.assertEqual(manager.clear_history(), {"cleared": 1, "kept": 1})
                self.assertEqual([job["id"] for job in manager.list()], [second["id"]])
                saved = json.loads((data_dir / "launch_jobs.json").read_text(encoding="utf-8"))
                self.assertEqual([job["id"] for job in saved["jobs"]], [second["id"]])
                self.assertIsNone(manager.status(first["id"]))
            finally:
                gate.set()
            done = manager.wait(second["id"], 5)
            self.assertEqual(done["status"], "done")
            self.assertEqual(manager.clear_history(), {"cleared": 1, "kept": 0})
            self.assertEqual(manager.list(), [])
            saved = json.loads((data_dir / "launch_jobs.json").read_text(encoding="utf-8"))
            self.assertEqual(saved["jobs"], [])
            self.assertEqual(manager.clear_history(), {"cleared": 0, "kept": 0})

    def test_unknown_job_returns_none(self):
        manager = LaunchJobManager(SimpleNamespace(launch=lambda app_id, progress=None: {}))
        self.assertIsNone(manager.status("0123456789abcdef"))

    def test_retry_reuses_saved_app_records_steps_and_refuses_running_and_done(self):
        calls: list[str] = []

        def fake_launch(app_id, *, progress=None):
            calls.append(app_id)
            progress({"phase": "checking", "message": "Checking the Mac connection…"})
            if len(calls) == 1:
                raise AppError("Temporary launch error.", code="launch_failed", status=502)
            progress({"phase": "launching", "message": "Opening Test App on the Mac…"})
            return {"app": make_record(), "installed_now": False, "started_vm": False}

        manager = LaunchJobManager(SimpleNamespace(launch=fake_launch))
        failed = manager.wait(manager.start(APP_ID)["id"], 5)
        self.assertEqual(failed["status"], "error")
        self.assertEqual(failed["steps"], ["Checking the Mac connection…"])
        retried = manager.retry(failed["id"])
        self.assertNotEqual(retried["id"], failed["id"])
        self.assertEqual(retried["app_id"], APP_ID)
        done = manager.wait(retried["id"], 5)
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["app_id"], APP_ID)
        self.assertEqual(calls, [APP_ID, APP_ID])
        self.assertEqual(
            done["steps"],
            ["Checking the Mac connection…", "Opening Test App on the Mac…"],
        )
        with self.assertRaises(AppError) as caught:
            manager.retry(done["id"])
        self.assertEqual(caught.exception.code, "job_not_retryable")
        with self.assertRaises(AppError) as caught:
            manager.retry("0000000000000000")
        self.assertEqual(caught.exception.code, "launch_job_not_found")

        gate = threading.Event()
        reached = threading.Event()
        running_calls: list[str] = []

        def blocked_launch(app_id, *, progress=None):
            running_calls.append(app_id)
            reached.set()
            gate.wait(5)
            return {"app": make_record(), "installed_now": False, "started_vm": False}

        running_manager = LaunchJobManager(SimpleNamespace(launch=blocked_launch))
        started = running_manager.start(APP_ID)
        try:
            self.assertTrue(reached.wait(2))
            with self.assertRaises(AppError) as caught:
                running_manager.retry(started["id"])
            self.assertEqual(caught.exception.code, "job_running")
            self.assertEqual(caught.exception.status, 409)
            self.assertEqual(running_calls, [APP_ID])
        finally:
            gate.set()
        self.assertEqual(running_manager.wait(started["id"], 5)["status"], "done")

    def test_retry_rejects_removed_saved_app_and_same_app_already_running(self):
        calls: list[str] = []

        def missing_app_launch(app_id, *, progress=None):
            calls.append(app_id)
            raise AppError("Temporary launch error.", code="launch_failed", status=502)

        removed = SimpleNamespace(launch=missing_app_launch, library=SimpleNamespace(get_app=lambda app_id: None))
        manager = LaunchJobManager(removed)
        failed = manager.wait(manager.start(APP_ID)["id"], 5)
        self.assertEqual(failed["status"], "error")
        with self.assertRaises(AppError) as caught:
            manager.retry(failed["id"])
        self.assertEqual(caught.exception.code, "app_not_found")
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(calls, [APP_ID])

        gate = threading.Event()
        reached = threading.Event()
        running_calls: list[str] = []

        def failed_then_blocking(app_id, *, progress=None):
            running_calls.append(app_id)
            if len(running_calls) == 1:
                raise AppError("Temporary launch error.", code="launch_failed", status=502)
            reached.set()
            gate.wait(5)
            return {"app": make_record(), "installed_now": False, "started_vm": False}

        concurrent = LaunchJobManager(SimpleNamespace(launch=failed_then_blocking))
        old_failed = concurrent.wait(concurrent.start(APP_ID)["id"], 5)
        self.assertEqual(old_failed["status"], "error")
        current = concurrent.start(APP_ID)
        try:
            self.assertTrue(reached.wait(2))
            with self.assertRaises(AppError) as caught:
                concurrent.retry(old_failed["id"])
            self.assertEqual(caught.exception.code, "job_running")
            self.assertEqual(caught.exception.status, 409)
            self.assertEqual(running_calls, [APP_ID, APP_ID])
            self.assertEqual([job["id"] for job in concurrent.list() if job["status"] == "running"], [current["id"]])
        finally:
            gate.set()
        self.assertEqual(concurrent.wait(current["id"], 5)["status"], "done")

    def test_retry_with_real_runtime_reuses_saved_app_and_config_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            (data_dir / "library.json").write_text(
                json.dumps({"version": 1, "apps": {APP_ID: make_record()}}), encoding="utf-8"
            )
            store = ConfigStore(data_dir)
            store.update(
                {
                    "runtime": {"mode": "remote"},
                    "network": {
                        "proxy_url": "http://proxy.example:8080",
                        "proxy_username": "alice",
                        "proxy_password": "saved-proxy-secret",
                    },
                }
            )
            library = Library(data_dir)
            runtime = RuntimeManager(store, library, SimpleNamespace(), data_dir)
            attempts: list[tuple[dict, dict]] = []

            def fake_target(record, cfg, progress, cancel_event=None):
                attempts.append((dict(record), json.loads(json.dumps(cfg))))
                if len(attempts) == 1:
                    raise AppError("The Mac did not answer.", code="launch_failed", status=502)
                progress({"phase": "launching", "message": "Opening Test App on the Mac…"})
                return {"app": record, "installed_now": False, "started_vm": False}

            with mock.patch.object(runtime, "_launch_on_target", side_effect=fake_target):
                jobs = LaunchJobManager(runtime, data_dir)
                failed = jobs.wait(jobs.start(APP_ID)["id"], 5)
                self.assertEqual(failed["status"], "error")
                retried = jobs.retry(failed["id"])
                done = jobs.wait(retried["id"], 5)
                self.assertEqual(done["status"], "done")
            self.assertEqual(len(attempts), 2)
            first_record, first_cfg = attempts[0]
            second_record, second_cfg = attempts[1]
            self.assertEqual(first_record["id"], APP_ID)
            self.assertEqual(second_record["id"], APP_ID)
            self.assertEqual(first_cfg, second_cfg)
            self.assertEqual(second_record["name"], "Test App")
            self.assertEqual(second_cfg["runtime"]["mode"], "remote")
            self.assertEqual(second_cfg["network"]["proxy_url"], "http://proxy.example:8080")
            self.assertEqual(second_cfg["network"]["proxy_password"], "saved-proxy-secret")


class LaunchApiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.app = AppContext(self.data_dir)
        self.record = seed_installed_app(self.app)
        self.server = make_server("127.0.0.1", 0, app_context=self.app)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        try:
            self.app.backups.cancel()
            self.app.backups.wait(10)
            self.app.provisioner.cancel()
            self.app.provisioner.wait(10)
            self.app.runtime.close()
        finally:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(5)
            self._tmp.cleanup()

    def json_request(self, method, path, payload=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            body = json.dumps(payload).encode("utf-8") if payload is not None else None
            headers = {ACCESS_KEY_HEADER: self.server.access_key, "Accept": "application/json"}
            if body is not None:
                headers["Content-Type"] = "application/json"
            connection.request(method, path, body=body, headers=headers)
            response = connection.getresponse()
            raw = response.read()
            try:
                parsed = json.loads(raw.decode("utf-8")) if raw else None
            except ValueError:
                parsed = None
            return response.status, parsed
        finally:
            connection.close()

    def _wait_job(self, job_id: str, predicate, timeout: float = 5.0):
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            status, data = self.json_request("GET", f"/api/launch/jobs/{job_id}")
            self.assertEqual(status, 200, data)
            last = data["job"]
            if predicate(last):
                return last
            time.sleep(0.01)
        self.fail(f"Launch job did not reach the expected state: {last}")

    def test_background_launch_tracks_copy_progress_and_returns_result(self):
        gate = threading.Event()
        reached = threading.Event()

        def fake_launch(app_id, *, progress=None):
            progress({"phase": "starting_vm", "message": "Starting the macOS VM…"})
            progress({"phase": "waiting_ssh", "message": "Waiting for macOS SSH to answer…"})
            progress(
                {
                    "phase": "copying",
                    "message": "Copying Test App to the Mac…",
                    "bytes_done": 5 * 1024 * 1024,
                    "bytes_total": 10 * 1024 * 1024,
                }
            )
            reached.set()
            gate.wait(5)
            progress(
                {
                    "phase": "copying",
                    "message": "Copying Test App to the Mac…",
                    "bytes_done": 10 * 1024 * 1024,
                    "bytes_total": 10 * 1024 * 1024,
                }
            )
            progress({"phase": "installing", "message": "Installing Test App on the Mac…"})
            progress({"phase": "launching", "message": "Opening Test App on the Mac…"})
            return {
                "app": self.record,
                "installed_now": True,
                "started_vm": True,
                "compatibility": {"compatible": True, "message": ""},
                "macos_compatibility": {"compatible": True, "message": ""},
            }

        self.app.runtime.launch = fake_launch
        status, started = self.json_request("POST", f"/api/apps/{APP_ID}/launch", {"background": True})
        self.assertEqual(status, 202, started)
        self.assertTrue(started["ok"])
        job_id = started["job"]["id"]
        self.assertRegex(job_id, r"^[a-f0-9]{16}$")
        self.assertTrue(reached.wait(2))
        running = self._wait_job(job_id, lambda job: job["phase"] == "copying" and job["bytes_done"] > 0)
        self.assertEqual(running["status"], "running")
        self.assertEqual(running["bytes_done"], 5 * 1024 * 1024)
        self.assertEqual(running["bytes_total"], 10 * 1024 * 1024)
        self.assertAlmostEqual(running["progress"], 0.55)
        self.assertIn("Copying Test App", running["message"])

        gate.set()
        done = self._wait_job(job_id, lambda job: job["status"] != "running")
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["phase"], "done")
        self.assertEqual(done["progress"], 1.0)
        self.assertTrue(done["result"]["started_vm"])
        self.assertTrue(done["result"]["installed_now"])
        self.assertEqual(done["result"]["app"]["id"], APP_ID)

    def test_background_launch_reports_job_error(self):
        def fake_launch(app_id, *, progress=None):
            progress({"phase": "waiting_ssh", "message": "Waiting for macOS SSH to answer…"})
            raise AppError("SSH did not answer within 180 seconds.", code="ssh_timeout", status=504)

        self.app.runtime.launch = fake_launch
        status, started = self.json_request("POST", f"/api/apps/{APP_ID}/launch", {"background": True})
        self.assertEqual(status, 202, started)
        job = self._wait_job(started["job"]["id"], lambda item: item["status"] != "running")
        self.assertEqual(job["status"], "error")
        self.assertEqual(job["error"]["code"], "ssh_timeout")
        self.assertIn("SSH did not answer", job["error"]["message"])
        self.assertEqual(job["result"], None)

    def test_sync_launch_still_returns_result_without_background_flag(self):
        returned = {
            "app": self.record,
            "installed_now": False,
            "started_vm": False,
            "compatibility": {"compatible": True, "message": ""},
            "macos_compatibility": {"compatible": True, "message": ""},
        }
        fake = mock.Mock(return_value=returned)
        self.app.runtime.launch = fake
        status, data = self.json_request("POST", f"/api/apps/{APP_ID}/launch")
        self.assertEqual(status, 200, data)
        self.assertTrue(data["ok"])
        self.assertFalse(data["installed_now"])
        fake.assert_called_once_with(APP_ID)

    def test_background_launch_arg_and_job_errors(self):
        status, data = self.json_request("POST", f"/api/apps/{APP_ID}/launch", {"background": "yes"})
        self.assertEqual(status, 400, data)
        self.assertEqual(data["error"]["code"], "bad_request")
        status, data = self.json_request("GET", "/api/launch/jobs/0123456789abcdef")
        self.assertEqual(status, 404, data)
        self.assertEqual(data["error"]["code"], "launch_job_not_found")
        status, data = self.json_request("POST", "/api/apps/ffffffffffff/launch", {"background": True})
        self.assertEqual(status, 404, data)

    def test_retry_launch_job_api_refuses_running_and_reuses_saved_app(self):
        calls: list[str] = []
        gate = threading.Event()
        reached = threading.Event()

        def fake_launch(app_id, *, progress=None, cancel_event=None):
            calls.append(app_id)
            progress({"phase": "checking", "message": "Checking the Mac connection…"})
            if len(calls) == 1:
                raise AppError("Temporary launch error.", code="launch_failed", status=502)
            if len(calls) == 2:
                reached.set()
                gate.wait(5)
            return {"app": self.record, "installed_now": False, "started_vm": False}

        self.app.runtime.launch = fake_launch
        try:
            status, started = self.json_request("POST", f"/api/apps/{APP_ID}/launch", {"background": True})
            self.assertEqual(status, 202, started)
            failed = self._wait_job(started["job"]["id"], lambda job: job["status"] != "running")
            self.assertEqual(failed["status"], "error")
            status, retried = self.json_request("POST", f"/api/launch/jobs/{failed['id']}/retry", {})
            self.assertEqual(status, 202, retried)
            self.assertTrue(retried["ok"])
            job = retried["job"]
            self.assertEqual(job["kind"], "launch")
            self.assertEqual(job["app_id"], APP_ID)
            self.assertNotEqual(job["id"], failed["id"])
            self.assertTrue(reached.wait(2))
            status, data = self.json_request("POST", f"/api/launch/jobs/{job['id']}/retry", {})
            self.assertEqual(status, 409, data)
            self.assertEqual(data["error"]["code"], "job_running")
            self.assertEqual(calls, [APP_ID, APP_ID])
        finally:
            gate.set()
        done = self._wait_job(job["id"], lambda item: item["status"] != "running")
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["app_id"], APP_ID)
        self.assertEqual(done["result"]["app"]["id"], APP_ID)
        self.assertEqual(done["steps"], ["Checking the Mac connection…"])
        status, data = self.json_request("POST", f"/api/launch/jobs/{job['id']}/retry", {})
        self.assertEqual(status, 409, data)
        self.assertEqual(data["error"]["code"], "job_not_retryable")
        status, data = self.json_request("POST", "/api/launch/jobs/0123456789abcdef/retry", {})
        self.assertEqual(status, 404, data)
        self.assertEqual(data["error"]["code"], "launch_job_not_found")


class CliLaunchProgressTests(unittest.TestCase):
    def test_launch_command_prints_vm_and_copy_progress(self):
        record = make_record()

        def fake_launch(app_id, *, progress=None):
            progress({"phase": "starting_vm", "message": "Starting the macOS VM…"})
            progress(
                {
                    "phase": "copying",
                    "message": "Copying Test App to the Mac…",
                    "bytes_done": 0,
                    "bytes_total": 10 * 1024 * 1024,
                }
            )
            progress(
                {
                    "phase": "copying",
                    "message": "Copying Test App to the Mac…",
                    "bytes_done": 5 * 1024 * 1024,
                    "bytes_total": 10 * 1024 * 1024,
                }
            )
            progress(
                {
                    "phase": "copying",
                    "message": "Copying Test App to the Mac…",
                    "bytes_done": 10 * 1024 * 1024,
                    "bytes_total": 10 * 1024 * 1024,
                }
            )
            progress({"phase": "installing", "message": "Installing Test App on the Mac…"})
            progress({"phase": "launching", "message": "Opening Test App on the Mac…"})
            return {
                "app": record,
                "installed_now": True,
                "started_vm": True,
                "compatibility": {"level": "ok", "message": ""},
            }

        context = SimpleNamespace(
            library=SimpleNamespace(find_app=lambda identifier: record),
            runtime=SimpleNamespace(launch=fake_launch),
        )
        output = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=context), contextlib.redirect_stdout(output):
            code = cli.cmd_launch(SimpleNamespace(app="Test App"))
        text = output.getvalue()
        self.assertEqual(code, 0)
        self.assertIn("Starting the macOS VM…", text)
        self.assertIn("Copying to the Mac: 0% (0 B of 10.0 MB)", text)
        self.assertIn("Copying to the Mac: 50% (5.0 MB of 10.0 MB)", text)
        self.assertIn("Copying to the Mac: 100% (10.0 MB of 10.0 MB)", text)
        self.assertIn("Installing Test App on the Mac…", text)
        self.assertIn("Opening Test App on the Mac…", text)
        self.assertIn("The macOS VM was started first.", text)
        self.assertIn("The app was copied to the Mac first.", text)
        self.assertIn("Launch request accepted for Test App.", text)


if __name__ == "__main__":
    unittest.main()
