"""Cancellation checkpoints inside long install steps."""

from __future__ import annotations

import io
import shutil
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from macrunner.dmg import _run as dmg_run
from macrunner.installer import Installer
from macrunner.installjobs import InstallJobManager
from macrunner.library import Library
from macrunner.macho import analyze_macho_file
from macrunner.uploads import UploadStore
from macrunner.util import AppError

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


class InstallStepCancelTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / "data"
        self.library = Library(self.data_dir)
        self.installer = Installer(self.library, self.data_dir)
        self.uploads = UploadStore(self.data_dir)
        self.manager = InstallJobManager(self.uploads, self.installer)

    def tearDown(self):
        self._tmp.cleanup()

    def _upload_zip(self, name: str = "Demo.app.zip") -> str:
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("Demo.app/Contents/Info.plist", PLIST)
            archive.writestr("Demo.app/Contents/MacOS/Demo", "not a macho binary")
            archive.writestr("Demo.app/Contents/Resources/Extra.txt", "extra data")
        data = buffer.getvalue()
        session = self.uploads.create("file", name)
        session_id = session["session_id"]
        self.uploads.write_chunk(session_id, None, 0, io.BytesIO(data), len(data), total=len(data))
        return session_id

    def _assert_cancel_settles(
        self,
        session_id: str,
        job_id: str,
        entered: threading.Event,
        release: threading.Event,
    ) -> dict:
        self.assertTrue(entered.wait(3), "install step did not start")
        active = {item["session_id"]: item for item in self.uploads.active_sessions()}
        self.assertTrue(active[session_id]["in_use"])
        self.assertEqual(active[session_id]["job_kind"], "install")
        started = time.monotonic()
        self.assertTrue(self.manager.cancel_session(session_id))
        self.assertLess(time.monotonic() - started, 0.5, "cancel did not answer at once")
        release.set()
        return self.manager.wait(job_id, 5) or {}

    def _assert_clean_canceled(self, job: dict, session_id: str) -> None:
        self.assertEqual(job.get("status"), "canceled")
        self.assertEqual(job.get("message"), "Canceled")
        self.assertFalse((self.uploads.root / session_id).exists())
        self.assertEqual(list(self.library.staging_root.iterdir()), [])
        self.assertEqual(self.library.list_apps(), [])
        active = self.uploads.active_sessions()
        self.assertNotIn(session_id, {item["session_id"] for item in active})

    def test_cancel_during_copy_stops_job_and_cleans_staging(self):
        gateway = threading.Event()
        release = threading.Event()
        original_copy = shutil.copy2

        def blocking_copy(src, dst, *args, **kwargs):
            gateway.set()
            release.wait(5)
            return original_copy(src, dst, *args, **kwargs)

        session_id = self._upload_zip()
        with mock.patch("macrunner.archive.shutil.copy2", side_effect=blocking_copy):
            job_id = self.manager.start(session_id)["id"]
            try:
                job = self._assert_cancel_settles(session_id, job_id, gateway, release)
            finally:
                release.set()
        self._assert_clean_canceled(job, session_id)

    def test_cancel_during_inspect_stops_job_and_cleans_staging(self):
        gateway = threading.Event()
        release = threading.Event()
        original_analyze = analyze_macho_file

        def blocking_analyze(path, *args, **kwargs):
            gateway.set()
            release.wait(5)
            return original_analyze(path, *args, **kwargs)

        session_id = self._upload_zip()
        with mock.patch("macrunner.bundle.analyze_macho_file", side_effect=blocking_analyze):
            job_id = self.manager.start(session_id)["id"]
            try:
                job = self._assert_cancel_settles(session_id, job_id, gateway, release)
            finally:
                release.set()
        self._assert_clean_canceled(job, session_id)

    def test_cancel_during_finalize_rolls_back_library_move(self):
        gateway = threading.Event()
        release = threading.Event()
        original_move = shutil.move
        calls = []

        def blocking_move(src, dst, *args, **kwargs):
            calls.append((Path(src), Path(dst)))
            if len(calls) == 1:
                gateway.set()
                release.wait(5)
            return original_move(src, dst, *args, **kwargs)

        session_id = self._upload_zip()
        with mock.patch("macrunner.library.shutil.move", side_effect=blocking_move):
            job_id = self.manager.start(session_id)["id"]
            try:
                job = self._assert_cancel_settles(session_id, job_id, gateway, release)
            finally:
                release.set()
        self.assertEqual(len(calls), 1)
        final_dir = calls[0][1]
        self.assertFalse(final_dir.exists(), "canceled finalize left the app in the library")
        self._assert_clean_canceled(job, session_id)

    def test_cancel_after_library_save_keeps_installed_app_and_finishes_done(self):
        session_id = self._upload_zip()
        original_finalize = self.library.finalize_install
        canceled = {}

        def finalize_then_cancel(*args, **kwargs):
            result = original_finalize(*args, **kwargs)
            canceled["value"] = self.manager.cancel_session(session_id)
            return result

        with mock.patch.object(self.library, "finalize_install", side_effect=finalize_then_cancel):
            job_id = self.manager.start(session_id)["id"]
            job = self.manager.wait(job_id, 5) or {}
        self.assertTrue(canceled.get("value"))
        self.assertEqual(job.get("status"), "done")
        self.assertEqual(job.get("message"), "Installed")
        self.assertEqual(len(self.library.list_apps()), 1)
        self.assertFalse((self.uploads.root / session_id).exists())


class DmgReaderCancelTests(unittest.TestCase):
    def test_cancellable_dmg_run_stops_reader_process(self):
        started = threading.Event()
        killed = threading.Event()
        outcome = {}

        class FakePopen:
            returncode = None

            def __init__(self, args, **kwargs):
                self.args = args
                started.set()

            def communicate(self, input=None):
                killed.wait(3)
                self.returncode = -9
                return b"", b""

            def kill(self):
                killed.set()

            def wait(self, timeout=None):
                return 0 if killed.is_set() else None

        cancel = threading.Event()

        def check_cancel():
            if cancel.is_set():
                raise AppError("The install was canceled.", code="install_canceled", status=409)

        def run():
            try:
                dmg_run(["7z", "l", "Demo.dmg"], cancel=check_cancel)
            except Exception as exc:  # noqa: BLE001 - keep the error for the test
                outcome["error"] = exc

        with mock.patch("macrunner.dmg.subprocess.Popen", side_effect=lambda args, **kwargs: FakePopen(args, **kwargs)) as popen, mock.patch(
            "macrunner.dmg.subprocess.run"
        ) as plain_run:
            thread = threading.Thread(target=run)
            thread.start()
            self.assertTrue(started.wait(2))
            before = time.monotonic()
            cancel.set()
            thread.join(2)
            elapsed = time.monotonic() - before
        self.assertFalse(thread.is_alive())
        self.assertLess(elapsed, 1.0)
        self.assertTrue(killed.is_set())
        self.assertIsInstance(outcome.get("error"), AppError)
        self.assertEqual(outcome["error"].code, "install_canceled")
        popen.assert_called_once()
        plain_run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
