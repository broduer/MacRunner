"""Tests for saved jobs, retry, launch and queue cancel, resume, free space, and process cancel."""

from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from macrunner.installer import Installer
from macrunner.installjobs import InstallJobManager
from macrunner.installqueue import InstallQueueManager
from macrunner.launchjobs import LaunchJobManager
from macrunner.library import Library
from macrunner.process import run_captured
from macrunner.remote import CommandResult, MacHost, RemoteError
from macrunner.runtime import RuntimeManager
from macrunner.server import AppContext
from macrunner.transfer import TransferManager
from macrunner.uploads import UploadStore
from macrunner.util import AppError
from macrunner.config import ConfigStore
from tests.test_launch import make_record, seed_installed_app
from tests.test_new_api import ApiTestBase

APP_ID = "abcdef012345"
PLIST = """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleIdentifier</key><string>com.example.demo</string>
  <key>CFBundleName</key><string>Demo</string>
  <key>CFBundleShortVersionString</key><string>1.2.3</string>
  <key>CFBundleExecutable</key><string>Demo</string>
</dict>
</plist>
"""


def zip_bytes() -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("Demo.app/Contents/Info.plist", PLIST)
        archive.writestr("Demo.app/Contents/MacOS/Demo", "not a macho binary")
    return buffer.getvalue()


def upload_zip(uploads: UploadStore, name: str = "Demo.app.zip") -> str:
    data = zip_bytes()
    session = uploads.create("file", name)
    session_id = session["session_id"]
    uploads.write_chunk(session_id, None, 0, io.BytesIO(data), len(data), total=len(data))
    return session_id


def wait_until(predicate, timeout: float = 5.0, label: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError(f"Timed out waiting for {label}.")


class ProcessHelperTests(unittest.TestCase):
    def test_run_captured_reads_input_and_times_out(self):
        outcome = run_captured(
            [sys.executable, "-c", "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read().upper())"],
            input_bytes=b"hello",
            timeout=5,
        )
        self.assertEqual(outcome.returncode, 0)
        self.assertEqual(outcome.stdout, b"HELLO")
        self.assertFalse(outcome.timed_out)

        timed = run_captured([sys.executable, "-c", "import time; time.sleep(5)"], timeout=0.1)
        self.assertTrue(timed.timed_out)
        self.assertEqual(timed.returncode, 124)

    def test_run_captured_stops_process_on_cancel(self):
        cancel = threading.Event()
        started = time.monotonic()

        class StopNow(Exception):
            pass

        def check() -> None:
            if cancel.is_set():
                raise StopNow()

        timer = threading.Timer(0.15, cancel.set)
        timer.start()
        try:
            with self.assertRaises(StopNow):
                run_captured(
                    [sys.executable, "-c", "import time; time.sleep(30)"],
                    timeout=30,
                    cancel=check,
                )
        finally:
            timer.cancel()
        self.assertLess(time.monotonic() - started, 4.0)


class InstallJobFollowupTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / "data"
        self.library = Library(self.data_dir)
        self.installer = Installer(self.library, self.data_dir)
        self.uploads = UploadStore(self.data_dir)
        self.manager = InstallJobManager(self.uploads, self.installer, self.data_dir)

    def tearDown(self):
        self._tmp.cleanup()

    def test_done_jobs_save_and_reload_and_old_running_jobs_become_interrupted(self):
        class GoodInstaller:
            def install_path(self, target, **kwargs):
                return {
                    "app": {"id": APP_ID, "name": "Demo", "bundle_name": "Demo.app"},
                    "warnings": [],
                    "log_id": "f" * 16,
                }

        manager = InstallJobManager(self.uploads, GoodInstaller(), self.data_dir)
        session_id = upload_zip(self.uploads)
        started = manager.start(session_id)
        done = manager.wait(started["id"], 5)
        self.assertEqual(done["status"], "done")
        self.assertEqual(done["name"], "Demo.app.zip")
        self.assertEqual(done["source_kind"], "file")
        self.assertEqual(done["session_id"], "")
        saved = json.loads((self.data_dir / "install_jobs.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["jobs"][0]["id"], started["id"])
        reloaded = InstallJobManager(self.uploads, GoodInstaller(), self.data_dir)
        listed = reloaded.list()
        self.assertEqual(listed[0]["id"], started["id"])
        self.assertEqual(listed[0]["status"], "done")

        data_dir2 = self.root / "data2"
        data_dir2.mkdir(parents=True)
        (data_dir2 / "install_jobs.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "jobs": [
                        {
                            "id": "a" * 16,
                            "name": "Old.app.zip",
                            "status": "running",
                            "phase": "installing",
                            "progress": 0.5,
                            "message": "Installing…",
                            "started_at": "2026-01-01T00:00:00Z",
                            "updated_at": "2026-01-01T00:00:00Z",
                            "finished_at": None,
                            "error": None,
                            "app": None,
                            "warnings": [],
                            "log_id": "",
                            "steps": [],
                            "session_id": "b" * 24,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        restarted = InstallJobManager(UploadStore(data_dir2), GoodInstaller(), data_dir2)
        old = restarted.list()[0]
        self.assertEqual(old["status"], "error")
        self.assertEqual(old["error"]["code"], "install_interrupted")
        self.assertEqual(old["name"], "Old.app.zip")
        self.assertFalse(old["retryable"])

    def test_retry_uses_saved_upload_without_uploading_again(self):
        calls = []

        class FlakyInstaller:
            def install_path(self, target, **kwargs):
                calls.append(Path(target).name)
                if len(calls) == 1:
                    raise AppError("The installer hit a temporary error.", code="install_failed", status=500)
                return {
                    "app": {"id": APP_ID, "name": "Demo", "bundle_name": "Demo.app"},
                    "warnings": [],
                    "log_id": "f" * 16,
                }

        manager = InstallJobManager(self.uploads, FlakyInstaller(), self.data_dir)
        session_id = upload_zip(self.uploads)
        first = manager.start(session_id)
        failed = manager.wait(first["id"], 5)
        self.assertEqual(failed["status"], "error")
        self.assertTrue(failed["retryable"])
        self.assertEqual(failed["session_id"], session_id)
        self.assertTrue(self.uploads.session_exists(session_id))
        self.assertEqual(self.uploads.owner_of(session_id), "")
        self.assertIn(session_id, failed["error"]["data"]["session_id"])

        second = manager.retry(first["id"])
        self.assertNotEqual(second["id"], first["id"])
        self.assertEqual(second["name"], "Demo.app.zip")
        done = manager.wait(second["id"], 5)
        self.assertEqual(done["status"], "done")
        self.assertEqual(len(calls), 2)
        self.assertFalse(self.uploads.session_exists(session_id))
        self.assertEqual(manager.status(first["id"])["retryable"], False)

    def test_dmg_retry_keeps_the_uploaded_source_and_missing_payload_is_not_retryable(self):
        calls = []

        class MovingFlakyInstaller:
            def install_path(self, target, **kwargs):
                calls.append((Path(target).name, kwargs.get("move_source")))
                if len(calls) == 1:
                    raise AppError("The final library save failed.", code="install_failed", status=500)
                return {
                    "app": {"id": APP_ID, "name": "Demo", "bundle_name": "Demo.app"},
                    "warnings": [],
                    "log_id": "f" * 16,
                }

        manager = InstallJobManager(self.uploads, MovingFlakyInstaller(), self.data_dir)
        session = self.uploads.create("file", "Demo.dmg")
        session_id = session["session_id"]
        uploads = self.uploads
        uploads.write_chunk(session_id, None, 0, io.BytesIO(b"fake-dmg-bytes"), 14, total=14)
        first = manager.start(session_id)
        failed = manager.wait(first["id"], 5)
        self.assertEqual(failed["status"], "error")
        self.assertTrue(failed["retryable"])
        self.assertEqual(calls[0], ("Demo.dmg", False))
        self.assertTrue((uploads.root / session_id / "files" / "Demo.dmg").is_file())
        self.assertTrue(uploads.session_exists(session_id))

        second = manager.retry(first["id"])
        done = manager.wait(second["id"], 5)
        self.assertEqual(done["status"], "done")
        self.assertEqual(calls[1], ("Demo.dmg", False))
        self.assertFalse(uploads.session_exists(session_id))

        class FailingInstaller:
            def install_path(self, target, **kwargs):
                raise AppError("Temporary error.", code="install_failed", status=500)

        manager2 = InstallJobManager(uploads, FailingInstaller(), self.root / "data2")
        session_id2 = upload_zip(uploads, "Gone.app.zip")
        started2 = manager2.start(session_id2)
        failed2 = manager2.wait(started2["id"], 5)
        self.assertTrue(failed2["retryable"])
        try:
            (uploads.root / session_id2 / "files" / "Gone.app.zip").unlink()
        except FileNotFoundError:
            pass
        self.assertFalse(uploads.session_exists(session_id2))
        self.assertFalse(manager2.status(started2["id"])["retryable"])
        with self.assertRaises(AppError) as missing:
            manager2.retry(started2["id"])
        self.assertEqual(missing.exception.code, "upload_not_found")

    def test_duplicate_install_from_one_upload_session_is_rejected(self):
        entered = threading.Event()

        class BlockingInstaller:
            def install_path(self, target, **kwargs):
                cancel = kwargs.get("cancel")
                entered.set()
                while True:
                    if callable(cancel):
                        cancel()
                    time.sleep(0.005)

        manager = InstallJobManager(self.uploads, BlockingInstaller(), self.data_dir)
        session_id = upload_zip(self.uploads)
        first = manager.start(session_id)
        try:
            self.assertTrue(entered.wait(3))
            with self.assertRaises(AppError) as duplicate:
                manager.start(session_id)
            self.assertEqual(duplicate.exception.code, "upload_in_use")
            self.assertEqual(duplicate.exception.status, 409)
            with self.assertRaises(AppError) as claimed:
                self.uploads.claim_owner(session_id, "Second install", kind="install")
            self.assertEqual(claimed.exception.code, "upload_in_use")
        finally:
            manager.cancel(first["id"])
            canceled = manager.wait(first["id"], 5)
        self.assertEqual(canceled["status"], "canceled")
        self.assertFalse(self.uploads.session_exists(session_id))

    def test_clear_history_keeps_running_job_and_leaves_upload_sessions(self):
        entered = threading.Event()
        release = threading.Event()

        class MixedInstaller:
            def install_path(self, target, **kwargs):
                name = Path(target).name
                if name.startswith("Fail"):
                    raise AppError("Temporary install error.", code="install_failed", status=500)
                if name.startswith("Block"):
                    entered.set()
                    release.wait(5)
                return {
                    "app": {"id": APP_ID, "name": "Demo", "bundle_name": "Demo.app"},
                    "warnings": [],
                    "log_id": "f" * 16,
                }

        manager = InstallJobManager(self.uploads, MixedInstaller(), self.data_dir)
        done = manager.wait(manager.start(upload_zip(self.uploads, "Done.app.zip"))["id"], 5)
        self.assertEqual(done["status"], "done")
        failed_session = upload_zip(self.uploads, "Fail.app.zip")
        failed = manager.wait(manager.start(failed_session)["id"], 5)
        self.assertEqual(failed["status"], "error")
        self.assertTrue(failed["retryable"])
        self.assertTrue(self.uploads.session_exists(failed_session))
        block_session = upload_zip(self.uploads, "Block.app.zip")
        running = manager.start(block_session)
        try:
            self.assertTrue(entered.wait(3))
            result = manager.clear_history()
            self.assertEqual(result, {"cleared": 2, "kept": 1})
            self.assertEqual([job["id"] for job in manager.list()], [running["id"]])
            saved = json.loads((self.data_dir / "install_jobs.json").read_text(encoding="utf-8"))
            self.assertEqual([job["id"] for job in saved["jobs"]], [running["id"]])
            self.assertIsNone(manager.status(done["id"]))
            self.assertTrue(self.uploads.session_exists(failed_session))
            self.assertTrue(self.uploads.session_exists(block_session))
        finally:
            release.set()
        finished = manager.wait(running["id"], 5)
        self.assertEqual(finished["status"], "done")
        self.assertEqual(manager.clear_history(), {"cleared": 1, "kept": 0})
        self.assertEqual(manager.list(), [])
        saved = json.loads((self.data_dir / "install_jobs.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["jobs"], [])
        self.assertEqual(manager.clear_history(), {"cleared": 0, "kept": 0})

    def test_interrupted_saved_job_stays_retryable_when_upload_survives(self):
        class GoodInstaller:
            def install_path(self, target, **kwargs):
                return {
                    "app": {"id": APP_ID, "name": "Demo", "bundle_name": "Demo.app"},
                    "warnings": [],
                    "log_id": "f" * 16,
                }

        data_dir = self.root / "data3"
        uploads = UploadStore(data_dir)
        session_id = upload_zip(uploads, "Saved.app.zip")
        job_id = "c" * 16
        (data_dir / "install_jobs.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "jobs": [
                        {
                            "id": job_id,
                            "name": "Saved.app.zip",
                            "source_kind": "file",
                            "size_bytes": 200,
                            "status": "running",
                            "phase": "installing",
                            "progress": 0.5,
                            "message": "Installing…",
                            "started_at": "2026-01-01T00:00:00Z",
                            "updated_at": "2026-01-01T00:00:00Z",
                            "finished_at": None,
                            "error": None,
                            "app": None,
                            "warnings": [],
                            "log_id": "",
                            "steps": [],
                            "session_id": session_id,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        restarted = InstallJobManager(uploads, GoodInstaller(), data_dir)
        old = restarted.list()[0]
        self.assertEqual(old["status"], "error")
        self.assertEqual(old["error"]["code"], "install_interrupted")
        self.assertTrue(old["retryable"])
        self.assertEqual(old["session_id"], session_id)
        self.assertEqual(restarted.list(active_only=True), [])
        retried = restarted.retry(old["id"])
        done = restarted.wait(retried["id"], 5)
        self.assertEqual(done["status"], "done")
        self.assertFalse(uploads.session_exists(session_id))

    def test_cancel_all_and_cancel_job_stop_two_runs_and_free_sessions(self):
        entered = []
        lock = threading.Lock()

        class BlockingInstaller:
            def install_path(self, target, **kwargs):
                cancel = kwargs.get("cancel")
                with lock:
                    entered.append(Path(target).name)
                while True:
                    if callable(cancel):
                        cancel()
                    time.sleep(0.005)

        manager = InstallJobManager(self.uploads, BlockingInstaller(), self.data_dir)
        session_ids = [upload_zip(self.uploads, f"Demo{i}.app.zip") for i in range(2)]
        jobs = [manager.start(session_id) for session_id in session_ids]
        wait_until(lambda: len(entered) == 2, label="both installs to start")
        result = manager.cancel_all()
        self.assertEqual(result["canceled"], 2)
        self.assertEqual(sorted(result["session_ids"]), sorted(session_ids))
        for job in jobs:
            finished = manager.wait(job["id"], 5)
            self.assertEqual(finished["status"], "canceled")
            self.assertEqual(finished["message"], "Canceled")
        for session_id in session_ids:
            self.assertFalse(self.uploads.session_exists(session_id))
        self.assertEqual(manager.list(active_only=True), [])
        saved = json.loads((self.data_dir / "install_jobs.json").read_text(encoding="utf-8"))
        self.assertTrue(all(item["status"] == "canceled" for item in saved["jobs"]))

    def test_retry_rejects_missing_and_non_failed_jobs(self):
        with self.assertRaises(AppError) as missing:
            self.manager.retry("0" * 16)
        self.assertEqual(missing.exception.status, 404)
        session_id = upload_zip(self.uploads)
        started = self.manager.start(session_id)
        finished = self.manager.wait(started["id"], 5)
        self.assertEqual(finished["status"], "done")
        with self.assertRaises(AppError) as not_failed:
            self.manager.retry(started["id"])
        self.assertEqual(not_failed.exception.code, "job_not_retryable")


class FreeSpaceTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / "data"
        self.library = Library(self.data_dir)
        self.installer = Installer(self.library, self.data_dir)

    def tearDown(self):
        self._tmp.cleanup()

    def test_upload_create_and_chunk_reject_low_disk_space(self):
        uploads = UploadStore(self.data_dir)
        with mock.patch("macrunner.uploads.disk_free_bytes", return_value=1024):
            with self.assertRaises(AppError) as exc:
                uploads.create("file", "Demo.zip")
            self.assertEqual(exc.exception.code, "insufficient_space")
            self.assertEqual(exc.exception.status, 507)
        with mock.patch("macrunner.uploads.disk_free_bytes", return_value=10**12):
            session = uploads.create("file", "Demo.zip")
        session_id = session["session_id"]
        with mock.patch("macrunner.uploads.disk_free_bytes", return_value=1024):
            with self.assertRaises(AppError) as exc:
                uploads.write_chunk(session_id, None, 0, io.BytesIO(b"data"), 4, total=4)
            self.assertEqual(exc.exception.code, "insufficient_space")
            self.assertEqual(exc.exception.status, 507)
        self.assertFalse((uploads.root / session_id / "files" / "Demo.zip").exists())

    def test_installer_rejects_low_disk_space_before_copying(self):
        source = self.root / "Demo.app.zip"
        source.write_bytes(zip_bytes())
        with mock.patch("macrunner.installer.disk_free_bytes", return_value=1024):
            with self.assertRaises(AppError) as exc:
                self.installer.install_path(source)
            self.assertEqual(exc.exception.code, "insufficient_space")
            self.assertEqual(exc.exception.status, 507)
        self.assertEqual(self.library.list_apps(), [])
        self.assertEqual(list(self.library.staging_root.iterdir()), [])

    def test_write_chunk_rejects_a_claimed_session(self):
        uploads = UploadStore(self.data_dir)
        with mock.patch("macrunner.uploads.disk_free_bytes", return_value=10**12):
            session_id = uploads.create("file", "Demo.zip")["session_id"]
        uploads.claim_owner(session_id, "Demo install", kind="install")
        with self.assertRaises(AppError) as exc:
            uploads.write_chunk(session_id, None, 0, io.BytesIO(b"data"), 4, total=4)
        self.assertEqual(exc.exception.code, "upload_in_use")
        uploads.release_owner(session_id)
        uploads.write_chunk(session_id, None, 0, io.BytesIO(b"data"), 4, total=4)


class LaunchAndQueueCancelTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / "data"
        self.data_dir.mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def test_launch_job_saves_cancel_state_and_interrupts_old_running_job(self):
        reached = threading.Event()

        def fake_launch(app_id, *, progress=None, cancel_event=None):
            reached.set()
            if cancel_event is not None and cancel_event.wait(3):
                raise AppError("The launch was canceled.", code="launch_canceled", status=409)
            return {}

        from types import SimpleNamespace

        manager = LaunchJobManager(SimpleNamespace(launch=fake_launch), self.data_dir)
        started = manager.start(APP_ID)
        self.assertTrue(reached.wait(2))
        active = manager.list(active_only=True)
        self.assertEqual(active[0]["id"], started["id"])
        self.assertEqual(active[0]["kind"], "launch")
        self.assertTrue(manager.cancel(started["id"]))
        canceled = manager.wait(started["id"], 5)
        self.assertEqual(canceled["status"], "canceled")
        self.assertEqual(canceled["message"], "Canceled")
        saved = json.loads((self.data_dir / "launch_jobs.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["jobs"][0]["status"], "canceled")

        reloaded = LaunchJobManager(SimpleNamespace(launch=lambda *a, **k: {}), self.data_dir)
        self.assertEqual(reloaded.list()[0]["status"], "canceled")

        data_dir2 = self.root / "data2"
        data_dir2.mkdir()
        (data_dir2 / "launch_jobs.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "jobs": [
                        {
                            "id": "c" * 16,
                            "app_id": APP_ID,
                            "status": "running",
                            "phase": "copying",
                            "progress": 0.4,
                            "message": "Copying…",
                            "started_at": "2026-01-01T00:00:00Z",
                            "updated_at": "2026-01-01T00:00:00Z",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        restarted = LaunchJobManager(SimpleNamespace(launch=lambda *a, **k: {}), data_dir2)
        old = restarted.list()[0]
        self.assertEqual(old["status"], "error")
        self.assertEqual(old["error"]["code"], "launch_interrupted")

    def test_runtime_launch_cancel_while_waiting_for_ssh(self):
        store = ConfigStore(self.root / "runtime")
        store.update({"runtime": {"mode": "qemu"}})
        library = mock.Mock()
        library.get_app.return_value = make_record()
        qemu = mock.Mock()
        qemu.status.return_value = {"running": True}
        runtime = RuntimeManager(store, library, qemu, self.root / "runtime")
        runtime.status = mock.Mock(return_value={"online": False, "reason": "SSH connection refused on 127.0.0.1:2222."})
        runtime.LAUNCH_SSH_POLL_INTERVAL = 0.001
        runtime.LAUNCH_SSH_TIMEOUT = 10
        runtime.get_host = mock.Mock()
        cancel = threading.Event()
        timer = threading.Timer(0.05, cancel.set)
        timer.start()
        try:
            with self.assertRaises(AppError) as ctx:
                runtime.launch(APP_ID, cancel_event=cancel)
            self.assertEqual(ctx.exception.code, "launch_canceled")
            self.assertIn("canceled", runtime.launch_log_text().lower())
        finally:
            timer.cancel()
            runtime.close()
        runtime.get_host.assert_not_called()

    def test_mac_host_cancel_during_upload_cleans_incoming_file(self):
        host = MacHost(host="mac.local", port=22, user="tester", key_path="", tmp_dir=self.root / "tmp")
        source = self.root / "Demo.dmg"
        source.write_bytes(b"dmg")
        library = mock.Mock()
        library.source_path.return_value = source
        app = {
            "id": APP_ID,
            "name": "Demo",
            "bundle_name": "Demo.app",
            "executable": "Demo",
            "fingerprint": "a" * 64,
            "source_file": "source.dmg",
        }
        cancel = threading.Event()

        def fake_upload(path, remote_rel, progress=None, cancel_event=None):
            cancel.set()

        run = mock.Mock(side_effect=[CommandResult(0, "", ""), CommandResult(0, "", "")])
        with mock.patch.object(host, "run", run), mock.patch.object(host, "upload", side_effect=fake_upload):
            with self.assertRaises(RemoteError) as ctx:
                host.ensure_installed(app, library, cancel_event=cancel)
        self.assertEqual(ctx.exception.code, "operation_canceled")
        self.assertGreaterEqual(run.call_count, 2)
        self.assertIn("rm -f", run.call_args_list[1].args[0])

    def test_queue_cancel_stops_running_item_and_marks_it_canceled(self):
        library = mock.Mock()
        record = {
            "id": APP_ID,
            "name": "Demo",
            "bundle_name": "Demo.app",
            "fingerprint": "a" * 64,
            "architectures": ["arm64"],
            "min_macos": "13.0",
        }
        library.get_app.return_value = record
        preflight = mock.Mock()
        preflight.run.return_value = {"ok": True, "checks": []}
        entered = threading.Event()

        class CancelHost:
            def ensure_installed(self, record, library, progress=None, cancel_event=None):
                entered.set()
                if cancel_event is not None and cancel_event.wait(3):
                    raise AppError("The install was canceled.", code="operation_canceled", status=409)
                return True

        host = CancelHost()
        runtime = mock.Mock()
        runtime.get_host.return_value = host
        manager = InstallQueueManager(self.data_dir, library, runtime, preflight)
        item = manager.add(APP_ID)
        self.assertTrue(entered.wait(2))
        self.assertTrue(manager.cancel(item["id"]))
        finished = manager.wait(5)
        listed = next(entry for entry in finished["items"] if entry["id"] == item["id"])
        self.assertEqual(listed["status"], "canceled")
        self.assertEqual(listed["reason"], "Canceled.")
        self.assertFalse(manager.cancel(item["id"]))
        removed = manager.remove(item["id"])
        self.assertEqual(removed["id"], item["id"])
        with self.assertRaises(AppError) as missing:
            manager.cancel("0" * 16)
        self.assertEqual(missing.exception.status, 404)

    def test_transfer_active_jobs_lists_running_send(self):
        uploads = UploadStore(self.data_dir)
        transfer = TransferManager(self.data_dir, mock.Mock(), uploads)
        event = threading.Event()
        transfer._sends["a" * 24] = event
        self.assertEqual(transfer.active_jobs()[0]["session_id"], "a" * 24)
        self.assertTrue(transfer.cancel_send("a" * 24))
        self.assertTrue(transfer.active_jobs()[0]["cancel_requested"])


class FollowupApiTests(ApiTestBase):
    def _upload_zip_http(self, name: str = "Demo.app.zip") -> str:
        status, _headers, begin = self.json_request("POST", "/api/install/begin", {"kind": "file", "filename": name})
        self.assertEqual(status, 200, begin)
        session_id = begin["session_id"]
        raw = zip_bytes()
        headers = {
            "Content-Type": "application/octet-stream",
            "Content-Range": f"bytes 0-{len(raw) - 1}/{len(raw)}",
        }
        status, _headers, data = self.json_request(
            "PUT", f"/api/install/upload/{session_id}?offset=0&total={len(raw)}", raw=raw, headers=headers
        )
        self.assertEqual(status, 200, data)
        self.assertTrue(data["complete"])
        return session_id

    def _wait_install_job(self, job_id: str, predicate, timeout: float = 6.0) -> dict:
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            status, _headers, data = self.json_request("GET", f"/api/install/jobs/{job_id}")
            self.assertEqual(status, 200, data)
            last = data["job"]
            if predicate(last):
                return last
            time.sleep(0.01)
        self.fail(f"Install job did not reach the expected state: {last}")

    def _wait_launch_job(self, job_id: str, predicate, timeout: float = 6.0) -> dict:
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            status, _headers, data = self.json_request("GET", f"/api/launch/jobs/{job_id}")
            self.assertEqual(status, 200, data)
            last = data["job"]
            if predicate(last):
                return last
            time.sleep(0.01)
        self.fail(f"Launch job did not reach the expected state: {last}")

    def test_clear_history_routes_remove_finished_jobs_and_keep_running(self):
        record = seed_installed_app(self.app)
        install_gate = threading.Event()
        install_reached = threading.Event()

        def install_path(target, **kwargs):
            name = Path(target).name
            if name.startswith("Block"):
                cancel = kwargs.get("cancel")
                install_reached.set()
                while not install_gate.wait(0.01):
                    if callable(cancel):
                        cancel()
            return {
                "app": {"id": record["id"], "name": "Demo", "bundle_name": "Demo.app"},
                "warnings": [],
                "log_id": "f" * 16,
            }

        launch_gate = threading.Event()
        launch_reached = threading.Event()
        launch_calls = []

        def fake_launch(app_id, *, progress=None):
            launch_calls.append(app_id)
            if len(launch_calls) > 1:
                launch_reached.set()
                launch_gate.wait(5)
            return {"app": record, "installed_now": False, "started_vm": False}

        try:
            with mock.patch.object(self.app.installer, "install_path", side_effect=install_path):
                first_session = self._upload_zip_http("Done.app.zip")
                status, _headers, started = self.json_request(
                    "POST", "/api/install/commit", {"session_id": first_session, "background": True}
                )
                self.assertEqual(status, 202, started)
                self._wait_install_job(started["job"]["id"], lambda job: job["status"] == "done")
                block_session = self._upload_zip_http("Block.app.zip")
                status, _headers, blocking = self.json_request(
                    "POST", "/api/install/commit", {"session_id": block_session, "background": True}
                )
                self.assertEqual(status, 202, blocking)
                self.assertTrue(install_reached.wait(3))
                running_id = blocking["job"]["id"]
                status, _headers, cleared = self.json_request("POST", "/api/install/jobs/clear", {})
                self.assertEqual(status, 200, cleared)
                self.assertTrue(cleared["ok"])
                self.assertEqual((cleared["cleared"], cleared["kept"]), (1, 1))
                self.assertEqual([job["id"] for job in cleared["jobs"]], [running_id])
                status, _headers, listing = self.json_request("GET", "/api/install/jobs")
                self.assertEqual([job["id"] for job in listing["jobs"]], [running_id])
                status, _headers, again = self.json_request("POST", "/api/install/jobs/clear", {})
                self.assertEqual(status, 200, again)
                self.assertEqual((again["cleared"], again["kept"]), (0, 1))
                self.assertEqual(again["message"], "MacRunner has no finished install jobs to clear.")
                install_gate.set()
                self._wait_install_job(running_id, lambda job: job["status"] == "done")
                status, _headers, final = self.json_request("POST", "/api/install/jobs/clear", {})
                self.assertEqual((final["cleared"], final["kept"]), (1, 0))
                self.assertEqual(final["jobs"], [])

            with mock.patch.object(self.app.runtime, "launch", new=fake_launch):
                status, _headers, first_launch = self.json_request(
                    "POST", f"/api/apps/{record['id']}/launch", {"background": True}
                )
                self.assertEqual(status, 202, first_launch)
                self._wait_launch_job(first_launch["job"]["id"], lambda job: job["status"] == "done")
                status, _headers, second_launch = self.json_request(
                    "POST", f"/api/apps/{record['id']}/launch", {"background": True}
                )
                self.assertEqual(status, 202, second_launch)
                self.assertTrue(launch_reached.wait(3))
                launch_id = second_launch["job"]["id"]
                self.assertNotEqual(launch_id, first_launch["job"]["id"])
                status, _headers, cleared = self.json_request("POST", "/api/launch/jobs/clear", {})
                self.assertEqual(status, 200, cleared)
                self.assertTrue(cleared["ok"])
                self.assertEqual((cleared["cleared"], cleared["kept"]), (1, 1))
                self.assertEqual([job["id"] for job in cleared["jobs"]], [launch_id])
                status, _headers, again = self.json_request("POST", "/api/launch/jobs/clear", {})
                self.assertEqual((again["cleared"], again["kept"]), (0, 1))
                self.assertEqual(again["message"], "MacRunner has no finished launch jobs to clear.")
                launch_gate.set()
                self._wait_launch_job(launch_id, lambda job: job["status"] == "done")
                status, _headers, final = self.json_request("POST", "/api/launch/jobs/clear", {})
                self.assertEqual((final["cleared"], final["kept"]), (1, 0))
                self.assertEqual(final["jobs"], [])
                status, _headers, listing = self.json_request("GET", "/api/launch/jobs")
                self.assertEqual(listing["jobs"], [])
        finally:
            install_gate.set()
            launch_gate.set()

    def test_install_jobs_list_retry_and_cancel_all_routes(self):
        calls = []

        def flaky_install(target, **kwargs):
            calls.append(Path(target).name)
            if len(calls) == 1:
                raise AppError("Temporary install error.", code="install_failed", status=500)
            return {
                "app": {"id": APP_ID, "name": "Demo", "bundle_name": "Demo.app"},
                "warnings": [],
                "log_id": "f" * 16,
            }

        with mock.patch.object(self.app.installer, "install_path", side_effect=flaky_install):
            session_id = self._upload_zip_http()
            status, _headers, started = self.json_request(
                "POST", "/api/install/commit", {"session_id": session_id, "background": True}
            )
            self.assertEqual(status, 202, started)
            failed = self._wait_install_job(started["job"]["id"], lambda job: job["status"] == "error")
            self.assertTrue(failed["retryable"])
            self.assertEqual(failed["name"], "Demo.app.zip")
            self.assertEqual(failed["session_id"], session_id)

            status, _headers, listing = self.json_request("GET", "/api/install/jobs")
            self.assertEqual(status, 200)
            self.assertIn(failed["id"], [job["id"] for job in listing["jobs"]])
            status, _headers, active = self.json_request("GET", "/api/install/jobs?active=true")
            self.assertEqual(active["jobs"], [])

            status, _headers, retried = self.json_request("POST", f"/api/install/jobs/{failed['id']}/retry", {})
            self.assertEqual(status, 202, retried)
            self.assertNotEqual(retried["job"]["id"], failed["id"])
            done = self._wait_install_job(retried["job"]["id"], lambda job: job["status"] == "done")
            self.assertEqual(done["app"]["name"], "Demo")
            status, _headers, gone = self.json_request("GET", f"/api/install/upload/{session_id}")
            self.assertEqual(status, 404, gone)

            status, _headers, stale = self.json_request("POST", f"/api/install/jobs/{failed['id']}/retry", {})
            self.assertEqual(status, 409, stale)

        entered = []
        lock = threading.Lock()

        def blocking_install(target, **kwargs):
            cancel = kwargs.get("cancel")
            with lock:
                entered.append(Path(target).name)
            while True:
                if callable(cancel):
                    cancel()
                time.sleep(0.005)

        with mock.patch.object(self.app.installer, "install_path", side_effect=blocking_install):
            session_ids = [self._upload_zip_http(f"Demo{i}.app.zip") for i in range(2)]
            job_ids = []
            for sid in session_ids:
                status, _headers, started = self.json_request(
                    "POST", "/api/install/commit", {"session_id": sid, "background": True}
                )
                self.assertEqual(status, 202, started)
                job_ids.append(started["job"]["id"])
            wait_until(lambda: len(entered) == 2, label="both HTTP installs to start")
            status, _headers, canceled = self.json_request("POST", "/api/install/jobs/cancel-all", {})
            self.assertEqual(status, 200, canceled)
            self.assertEqual(canceled["canceled"], 2)
            self.assertEqual(sorted(canceled["session_ids"]), sorted(session_ids))
            for job_id in job_ids:
                self._wait_install_job(job_id, lambda job: job["status"] == "canceled")
            status, _headers, active = self.json_request("GET", "/api/install/jobs?active=true")
            self.assertEqual(active["jobs"], [])

    def test_launch_cancel_and_queue_cancel_routes(self):
        record = seed_installed_app(self.app)
        reached = threading.Event()

        def fake_launch(app_id, *, progress=None, cancel_event=None):
            reached.set()
            if cancel_event is not None and cancel_event.wait(3):
                raise AppError("The launch was canceled.", code="launch_canceled", status=409)
            return {}

        with mock.patch.object(self.app.runtime, "launch", new=fake_launch):
            status, _headers, started = self.json_request(
                "POST", f"/api/apps/{record['id']}/launch", {"background": True}
            )
            self.assertEqual(status, 202, started)
            job_id = started["job"]["id"]
            self.assertTrue(reached.wait(2))
            status, _headers, active = self.json_request("GET", "/api/launch/jobs?active=true")
            self.assertEqual(status, 200)
            self.assertEqual(active["jobs"][0]["id"], job_id)
            status, _headers, canceled = self.json_request("POST", f"/api/launch/jobs/{job_id}/cancel", {})
            self.assertEqual(status, 200, canceled)
            self.assertTrue(canceled["canceled"])
            deadline = time.monotonic() + 5
            job = None
            while time.monotonic() < deadline:
                status, _headers, data = self.json_request("GET", f"/api/launch/jobs/{job_id}")
                job = data["job"]
                if job["status"] != "running":
                    break
                time.sleep(0.01)
            self.assertEqual(job["status"], "canceled")
            status, _headers, listing = self.json_request("GET", "/api/launch/jobs")
            self.assertIn(job_id, [entry["id"] for entry in listing["jobs"]])

        entered = threading.Event()

        class QueueHost:
            def ensure_installed(self, record, library, progress=None, cancel_event=None):
                entered.set()
                if cancel_event is not None and cancel_event.wait(3):
                    raise AppError("The install was canceled.", code="operation_canceled", status=409)
                return True

        queue_preflight = mock.Mock()
        queue_preflight.run.return_value = {"ok": True, "checks": []}
        queue_runtime = mock.Mock()
        queue_runtime.get_host.return_value = QueueHost()
        with mock.patch.object(self.app, "preflight", queue_preflight), mock.patch.object(
            self.app.install_queue, "preflight", queue_preflight
        ), mock.patch.object(self.app.install_queue, "runtime", queue_runtime):
            status, _headers, added = self.json_request("POST", "/api/install/queue", {"app_id": record["id"]})
            self.assertEqual(status, 202, added)
            item_id = added["item"]["id"]
            self.assertTrue(entered.wait(2))
            status, _headers, canceled = self.json_request("POST", f"/api/install/queue/{item_id}/cancel", {})
            self.assertEqual(status, 200, canceled)
            self.assertTrue(canceled["canceled"])
            wait_until(
                lambda: next(
                    (item for item in self.app.install_queue.snapshot()["items"] if item["id"] == item_id), {}
                ).get("status")
                == "canceled",
                label="queue item cancel",
            )

    def test_queue_pause_retry_move_routes(self):
        first = seed_installed_app(self.app)
        second = seed_installed_app(
            self.app,
            make_record(
                id="abcdef012346",
                name="Second App",
                bundle_id="com.example.second",
                bundle_name="Second App.app",
                executable="Second",
            ),
        )
        failed_apps = {first["id"]}
        calls: list[str] = []

        def preflight_run(app_id=None):
            if app_id in failed_apps:
                return {
                    "ok": False,
                    "checks": [
                        {
                            "id": "ssh_login",
                            "label": "SSH login",
                            "ok": False,
                            "message": "Mac offline.",
                        }
                    ],
                }
            return {"ok": True, "checks": []}

        class QueueHost:
            def ensure_installed(self, record, library, progress=None, cancel_event=None):
                calls.append(record["id"])
                return True

        queue_preflight = mock.Mock()
        queue_preflight.run.side_effect = preflight_run
        queue_runtime = mock.Mock()
        queue_runtime.get_host.return_value = QueueHost()
        with mock.patch.object(self.app.install_queue, "preflight", queue_preflight), mock.patch.object(
            self.app.install_queue, "runtime", queue_runtime
        ):
            status, _headers, added = self.json_request("POST", "/api/install/queue", {"app_id": first["id"]})
            self.assertEqual(status, 202, added)
            failed_id = added["item"]["id"]
            wait_until(
                lambda: next(
                    (item for item in self.app.install_queue.snapshot()["items"] if item["id"] == failed_id), {}
                ).get("status")
                == "failed",
                label="queue preflight failure",
            )

            status, _headers, bad = self.json_request("POST", "/api/install/queue/pause", {"paused": "yes"})
            self.assertEqual(status, 400, bad)
            self.assertEqual(bad["error"]["code"], "bad_request")
            status, _headers, paused = self.json_request("POST", "/api/install/queue/pause", {"paused": True})
            self.assertEqual(status, 200, paused)
            self.assertTrue(paused["paused"])

            status, _headers, added_b = self.json_request("POST", "/api/install/queue", {"app_id": second["id"]})
            self.assertEqual(status, 202, added_b)
            waiting_b_id = added_b["item"]["id"]
            self.assertEqual(added_b["item"]["status"], "waiting")
            self.assertEqual(added_b["item"]["reason"], "Queue is paused. Resume it to continue.")
            status, _headers, added_a = self.json_request("POST", "/api/install/queue", {"app_id": first["id"]})
            self.assertEqual(status, 202, added_a)
            waiting_a_id = added_a["item"]["id"]

            status, _headers, duplicate = self.json_request("POST", f"/api/install/queue/{failed_id}/retry", {})
            self.assertEqual(status, 409, duplicate)
            self.assertEqual(duplicate["error"]["code"], "already_queued")
            status, _headers, not_waiting = self.json_request(
                "POST", f"/api/install/queue/{failed_id}/move", {"direction": "up"}
            )
            self.assertEqual(status, 409, not_waiting)
            self.assertEqual(not_waiting["error"]["code"], "queue_item_not_waiting")
            status, _headers, bad_direction = self.json_request(
                "POST", f"/api/install/queue/{waiting_b_id}/move", {"direction": "left"}
            )
            self.assertEqual(status, 400, bad_direction)
            status, _headers, missing_retry = self.json_request(
                "POST", "/api/install/queue/0123456789abcdef/retry", {}
            )
            self.assertEqual(status, 404, missing_retry)
            status, _headers, missing_move = self.json_request(
                "POST", "/api/install/queue/0123456789abcdef/move", {"direction": "up"}
            )
            self.assertEqual(status, 404, missing_move)

            status, _headers, moved = self.json_request(
                "POST", f"/api/install/queue/{waiting_a_id}/move", {"direction": "up"}
            )
            self.assertEqual(status, 200, moved)
            self.assertTrue(moved["moved"])
            self.assertEqual(
                [item["app_id"] for item in moved["items"] if item["status"] == "waiting"],
                [first["id"], second["id"]],
            )

            failed_apps.clear()
            status, _headers, resumed = self.json_request("POST", "/api/install/queue/pause", {"paused": False})
            self.assertEqual(status, 200, resumed)
            self.assertFalse(resumed["paused"])
            wait_until(
                lambda: [item["status"] for item in self.app.install_queue.snapshot()["items"]]
                == ["failed", "done", "done"],
                label="paused waiting items finish",
            )
            self.assertEqual(calls, [first["id"], second["id"]])

            status, _headers, retried = self.json_request("POST", f"/api/install/queue/{failed_id}/retry", {})
            self.assertEqual(status, 202, retried)
            self.assertEqual(retried["item"]["id"], failed_id)
            wait_until(
                lambda: next(
                    item for item in self.app.install_queue.snapshot()["items"] if item["id"] == failed_id
                )["status"]
                == "done",
                label="retried queue item finishes",
            )
            self.assertEqual(calls, [first["id"], second["id"], first["id"]])


class DiagnosticsJobsTests(unittest.TestCase):
    def test_diagnostics_and_support_bundle_include_saved_jobs(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        data_dir = Path(tmp.name) / "data"
        app = AppContext(data_dir)
        self.addCleanup(app.runtime.close)
        self.addCleanup(app.backups.cancel)
        self.addCleanup(app.provisioner.cancel)
        uploads = app.uploads
        session_id = upload_zip(uploads)
        started = app.install_jobs.start(session_id)
        done = app.install_jobs.wait(started["id"], 8)
        self.assertEqual(done["status"], "done")
        diagnostics = app.diagnostics()
        self.assertIn("jobs", diagnostics)
        self.assertEqual(diagnostics["jobs"]["install"][0]["id"], started["id"])
        self.assertIn("active_uploads", diagnostics["jobs"])
        data, _name = app.support_bundle()
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
            self.assertIn("jobs.json", names)
            jobs = json.loads(archive.read("jobs.json").decode("utf-8"))
            self.assertEqual(jobs["install"][0]["id"], started["id"])
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            jobs_row = next(entry for entry in manifest["files"] if entry["path"] == "jobs.json")
            self.assertEqual(jobs_row["install_count"], 1)
            self.assertEqual(jobs_row["launch_count"], 0)
            self.assertEqual(jobs_row["queue_count"], 0)
            self.assertEqual(jobs_row["transfer_count"], 0)
            self.assertIn("jobs.json", archive.read("README.txt").decode("utf-8"))
