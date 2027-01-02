"""Tests for SSH file send/download and the transfer manager."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from macrunner.remote import CommandResult, MacHost, RemoteError, _remote_path_expression, _transfer_folder
from macrunner.transfer import TransferManager, TransferError, transfer_filename


class FakeUploads:
    def __init__(self, source: Path, kind: str = "file"):
        self.source = source
        self.kind = kind
        self.discarded = []
        self.claimed = []
        self.released = []

    def claim_owner(self, session_id, job_name, kind="job"):
        self.claimed.append((session_id, job_name))

    def release_owner(self, session_id):
        self.released.append(session_id)

    def prepare_commit(self, session_id):
        meta = {"kind": self.kind, "filename": self.source.name}
        return meta, self.source, self.source.parent

    def discard(self, session_id):
        self.discarded.append(session_id)


class FakeHost:
    def __init__(self):
        self.sent = []
        self.downloads = []
        self.fail = None

    def send_file(self, source, folder="MacRunner"):
        if self.fail:
            raise self.fail
        self.sent.append((Path(source), folder))
        return {"filename": Path(source).name, "folder": "Downloads", "remote_path": f"~/Downloads/{Path(source).name}", "size_bytes": Path(source).stat().st_size}

    def download(self, remote_path, local_path):
        if self.fail:
            raise self.fail
        self.downloads.append((remote_path, Path(local_path)))
        data = b"report bytes"
        Path(local_path).write_bytes(data)
        return {"size_bytes": len(data)}


class FakeRuntime:
    def __init__(self, host: FakeHost):
        self.host = host
        self.checks = 0
        self.invalidated = 0

    def require_online(self):
        self.checks += 1

    def get_host(self):
        return self.host

    def invalidate(self):
        self.invalidated += 1


class PathAndFilenameTests(unittest.TestCase):
    def test_remote_path_expression_quotes_home_and_absolute_paths(self):
        self.assertEqual(_remote_path_expression("~/Documents/a b.pdf"), "\"$HOME\"/'Documents/a b.pdf'")
        self.assertEqual(_remote_path_expression("Downloads/file.txt"), "\"$HOME\"/'Downloads/file.txt'")
        self.assertEqual(_remote_path_expression("/tmp/x'y"), "'/tmp/x'\\''y'")
        for bad in ("", "   ", "~", "~/", "a\nb", "x" * 1025, None):
            with self.subTest(bad=bad):
                with self.assertRaises(RemoteError):
                    _remote_path_expression(bad)

    def test_transfer_folder_is_safe_relative(self):
        self.assertEqual(_transfer_folder(""), "MacRunner")
        self.assertEqual(_transfer_folder("Downloads\\Work"), "Downloads/Work")
        for bad in ("../escape", "/etc", "a/../../b", "x" * 250):
            with self.subTest(bad=bad):
                with self.assertRaises(RemoteError):
                    _transfer_folder(bad)

    def test_download_filename_is_clean(self):
        self.assertEqual(transfer_filename("~/Documents/My Report.pdf"), "My Report.pdf")
        self.assertEqual(transfer_filename("~/Downloads/folder/"), "folder")
        self.assertEqual(transfer_filename("~/Downloads/.."), "download")
        self.assertEqual(transfer_filename("bad\x00name\n.txt"), "badname.txt")


class MacHostTransferTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.host = MacHost(host="192.168.1.20", port=22, user="me", key_path="", tmp_dir=self.root / "tmp")
        self.host.ssh_path = "ssh"

    def tearDown(self):
        self._tmp.cleanup()

    def test_send_file_uploads_to_incoming_then_moves(self):
        source = self.root / "My Report.pdf"
        source.write_bytes(b"pdf-data")
        run_result = CommandResult(0, "MACRUNNER_TRANSFER_SENT\n", "")
        with mock.patch.object(self.host, "validate") as validate, mock.patch.object(
            self.host, "upload"
        ) as upload, mock.patch.object(self.host, "run", return_value=run_result) as run:
            result = self.host.send_file(source, folder="Downloads/Work")
        validate.assert_called_once_with(need_upload=True)
        remote_rel = upload.call_args.args[1]
        self.assertRegex(remote_rel, r"^\.macrunner/incoming/transfer-[a-f0-9]{12}\.bin$")
        script = run.call_args.args[0]
        self.assertIn("DEST_DIR=\"$HOME\"/'Downloads/Work'", script)
        self.assertIn("'My Report.pdf'", script)
        self.assertIn("mv -f", script)
        self.assertEqual(result["filename"], "My Report.pdf")
        self.assertEqual(result["folder"], "Downloads/Work")
        self.assertEqual(result["remote_path"], "~/Downloads/Work/My Report.pdf")
        self.assertEqual(result["size_bytes"], 8)

    def test_send_file_rejects_missing_source(self):
        with self.assertRaises(RemoteError) as ctx:
            self.host.send_file(self.root / "missing.txt")
        self.assertIn("missing", ctx.exception.message)

    def test_send_file_reports_remote_failure(self):
        source = self.root / "file.txt"
        source.write_bytes(b"data")
        with mock.patch.object(self.host, "validate"), mock.patch.object(self.host, "upload"), mock.patch.object(
            self.host, "run", return_value=CommandResult(1, "", "MACRUNNER_ERROR:No space left on device")
        ):
            with self.assertRaises(RemoteError) as ctx:
                self.host.send_file(source, folder="Downloads")
        self.assertIn("No space left on device", ctx.exception.message)

    def test_run_with_cancel_event_stops_ssh_process(self):
        import threading
        import time

        started = threading.Event()
        killed = threading.Event()
        outcome = {}

        class FakePopen:
            returncode = None

            def __init__(self, args, **kwargs):
                self.args = args
                self.kwargs = kwargs
                started.set()

            def communicate(self, input=None):
                self.input = input
                killed.wait(3)
                self.returncode = -9
                return b"", b""

            def kill(self):
                killed.set()

            def wait(self, timeout=None):
                return 0 if killed.is_set() else None

        cancel = threading.Event()

        def run():
            outcome["result"] = self.host.run("sleep 30", cancel_event=cancel)

        with mock.patch.object(self.host, "validate"), mock.patch(
            "macrunner.remote.subprocess.Popen", side_effect=lambda *args, **kwargs: FakePopen(*args, **kwargs)
        ) as popen, mock.patch("macrunner.remote.subprocess.run") as plain_run:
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
        self.assertEqual(outcome["result"].returncode, 499)
        popen.assert_called_once()
        plain_run.assert_not_called()

    def test_send_file_cancel_during_final_move_cleans_temp_and_reports_canceled(self):
        import threading

        source = self.root / "My Report.pdf"
        source.write_bytes(b"pdf-data")
        cancel = threading.Event()
        calls = []

        def fake_run(script, timeout=120, cancel_event=None):
            calls.append({"script": script, "timeout": timeout, "cancel_event": cancel_event})
            if len(calls) == 1:
                cancel_event.set()
                return CommandResult(499, "", "")
            return CommandResult(0, "", "")

        with mock.patch.object(self.host, "validate"), mock.patch.object(self.host, "upload"), mock.patch.object(
            self.host, "run", side_effect=fake_run
        ):
            with self.assertRaises(RemoteError) as ctx:
                self.host.send_file(source, folder="Downloads/Work", cancel_event=cancel)
        self.assertEqual(ctx.exception.code, "transfer_canceled")
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(len(calls), 2)
        self.assertIn("mv -f", calls[0]["script"])
        self.assertIn("touch \"$DONE\"", calls[0]["script"])
        self.assertIs(calls[0]["cancel_event"], cancel)
        self.assertEqual(calls[1]["timeout"], 30)
        self.assertIsNone(calls[1]["cancel_event"])
        cleanup = calls[1]["script"]
        self.assertIn("rm -f", cleanup)
        self.assertIn("'My Report.pdf'", cleanup)
        self.assertIn(".macrunner/incoming/transfer-", cleanup)
        self.assertIn('if [ -f "$DONE" ]; then', cleanup)

    def test_send_file_cancel_before_move_preserves_existing_destination(self):
        import os
        import re
        import subprocess
        import threading

        source = self.root / "My Report.pdf"
        source.write_bytes(b"new-data")
        home = self.root / "remote-home"
        dest = home / "Downloads" / "Work" / "My Report.pdf"
        dest.parent.mkdir(parents=True)
        dest.write_bytes(b"old-data")
        incoming = home / ".macrunner" / "incoming"
        incoming.mkdir(parents=True)
        cancel = threading.Event()
        calls = []
        temp_path = {}

        def fake_run(script, timeout=120, cancel_event=None):
            calls.append(script)
            if len(calls) == 1:
                temp_name = re.search(r"transfer-[a-f0-9]{12}\.bin", script).group(0)
                temp_path["name"] = temp_name
                (incoming / temp_name).write_bytes(b"new-data")
                cancel_event.set()
                return CommandResult(499, "", "")
            subprocess.run(["sh", "-c", script], check=True, env={**os.environ, "HOME": str(home)})
            return CommandResult(0, "", "")

        with mock.patch.object(self.host, "validate"), mock.patch.object(self.host, "upload"), mock.patch.object(
            self.host, "run", side_effect=fake_run
        ):
            with self.assertRaises(RemoteError) as ctx:
                self.host.send_file(source, folder="Downloads/Work", cancel_event=cancel)
        self.assertEqual(ctx.exception.code, "transfer_canceled")
        self.assertEqual(len(calls), 2)
        self.assertEqual(dest.read_bytes(), b"old-data")
        self.assertFalse((incoming / temp_path["name"]).exists())
        self.assertFalse((incoming / (temp_path["name"] + ".done")).exists())

    def test_send_file_cancel_after_move_removes_moved_destination(self):
        import os
        import re
        import subprocess
        import threading

        source = self.root / "My Report.pdf"
        source.write_bytes(b"new-data")
        home = self.root / "remote-home-after"
        dest = home / "Downloads" / "Work" / "My Report.pdf"
        dest.parent.mkdir(parents=True)
        dest.write_bytes(b"new-data")
        incoming = home / ".macrunner" / "incoming"
        incoming.mkdir(parents=True)
        cancel = threading.Event()
        calls = []
        marker = {}

        def fake_run(script, timeout=120, cancel_event=None):
            calls.append(script)
            if len(calls) == 1:
                temp_name = re.search(r"transfer-[a-f0-9]{12}\.bin", script).group(0)
                marker["path"] = incoming / (temp_name + ".done")
                marker["path"].write_text("done", encoding="utf-8")
                cancel_event.set()
                return CommandResult(499, "", "")
            subprocess.run(["sh", "-c", script], check=True, env={**os.environ, "HOME": str(home)})
            return CommandResult(0, "", "")

        with mock.patch.object(self.host, "validate"), mock.patch.object(self.host, "upload"), mock.patch.object(
            self.host, "run", side_effect=fake_run
        ):
            with self.assertRaises(RemoteError) as ctx:
                self.host.send_file(source, folder="Downloads/Work", cancel_event=cancel)
        self.assertEqual(ctx.exception.code, "transfer_canceled")
        self.assertEqual(len(calls), 2)
        self.assertFalse(dest.exists())
        self.assertFalse(marker["path"].exists())

    def test_download_streams_stdout_to_file(self):
        target = self.root / "downloads" / "report.pdf"

        def fake_popen(args, **kwargs):
            kwargs["stdout"].write(b"remote-report")
            fake_proc = mock.Mock()
            fake_proc.returncode = 0
            fake_proc.communicate.return_value = (b"", b"")
            fake_proc.args = args
            return fake_proc

        with mock.patch.object(self.host, "validate"), mock.patch("macrunner.remote.subprocess.Popen", side_effect=fake_popen) as popen:
            result = self.host.download("~/Documents/My Report.pdf", target)
        self.assertEqual(target.read_bytes(), b"remote-report")
        self.assertEqual(result, {"size_bytes": 13})
        args = popen.call_args.args[0]
        self.assertEqual(args[-1], "cat -- \"$HOME\"/'Documents/My Report.pdf'")
        self.assertEqual(args[0], "ssh")
        self.assertIn("me@192.168.1.20", args)

    def test_download_missing_remote_file_cleans_target(self):
        target = self.root / "report.pdf"

        def fake_popen(args, **kwargs):
            kwargs["stdout"].write(b"")
            fake_proc = mock.Mock()
            fake_proc.returncode = 1
            fake_proc.communicate.return_value = (b"", b"cat: report.pdf: No such file or directory\n")
            return fake_proc

        with mock.patch.object(self.host, "validate"), mock.patch("macrunner.remote.subprocess.Popen", side_effect=fake_popen):
            with self.assertRaises(RemoteError) as ctx:
                self.host.download("~/Documents/report.pdf", target)
        self.assertIn("could not find a file", ctx.exception.message)
        self.assertFalse(target.exists())


class TransferManagerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.source = self.root / "note.txt"
        self.source.write_bytes(b"hello")
        self.host = FakeHost()
        self.runtime = FakeRuntime(self.host)
        self.uploads = FakeUploads(self.source)
        self.manager = TransferManager(self.root / "data", self.runtime, self.uploads)

    def tearDown(self):
        self._tmp.cleanup()

    def test_send_uploaded_file_and_discard_session(self):
        result = self.manager.send_uploaded("a" * 24, "Downloads")
        self.assertTrue(result["ok"])
        self.assertEqual(self.host.sent, [(self.source, "Downloads")])
        self.assertEqual(self.uploads.discarded, ["a" * 24])
        self.assertEqual(self.uploads.claimed, [("a" * 24, "note.txt")])
        self.assertEqual(self.uploads.released, ["a" * 24])
        self.assertEqual(self.runtime.checks, 1)

    def test_cancel_send_stops_active_transfer_and_discards_session(self):
        import threading

        started = threading.Event()
        release = threading.Event()

        class CancelHost(FakeHost):
            def send_file(self, source, folder="MacRunner", cancel_event=None):
                started.set()
                release.set()
                if cancel_event is not None:
                    cancel_event.wait(3)
                raise RemoteError("The file transfer was canceled.", code="transfer_canceled", status=409)

        host = CancelHost()
        runtime = FakeRuntime(host)
        uploads = FakeUploads(self.source)
        manager = TransferManager(self.root / "data-cancel", runtime, uploads)
        outcome = {}

        def run():
            try:
                outcome["result"] = manager.send_uploaded("d" * 24)
            except Exception as exc:  # noqa: BLE001 - keep the thread error for the test
                outcome["error"] = exc

        thread = threading.Thread(target=run)
        thread.start()
        self.assertTrue(started.wait(2))
        self.assertTrue(manager.cancel_send("d" * 24))
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertNotIn("result", outcome)
        self.assertIsInstance(outcome["error"], TransferError)
        self.assertEqual(outcome["error"].code, "transfer_canceled")
        self.assertEqual(uploads.discarded, ["d" * 24])
        self.assertEqual(uploads.released, ["d" * 24])
        self.assertEqual(runtime.invalidated, 0)
        self.assertFalse(manager.cancel_send("d" * 24))

    def test_send_rejects_folder_upload(self):
        uploads = FakeUploads(self.root, kind="folder")
        manager = TransferManager(self.root / "data2", self.runtime, uploads)
        with self.assertRaises(TransferError) as ctx:
            manager.send_uploaded("b" * 24)
        self.assertEqual(ctx.exception.code, "invalid_transfer")
        self.assertEqual(ctx.exception.status, 400)

    def test_send_remote_error_invalidates_runtime(self):
        self.host.fail = RemoteError("offline")
        with self.assertRaises(RemoteError):
            self.manager.send_uploaded("c" * 24)
        self.assertEqual(self.runtime.invalidated, 1)
        self.assertEqual(self.uploads.discarded, [])
        self.assertEqual(self.uploads.claimed, [("c" * 24, "note.txt")])
        self.assertEqual(self.uploads.released, ["c" * 24])

    def test_send_local_file(self):
        local = self.root / "local.txt"
        local.write_bytes(b"abc")
        result = self.manager.send_local(local, "MacRunner")
        self.assertEqual(result["filename"], "local.txt")
        self.assertEqual(result["remote_path"], "~/Downloads/local.txt")
        self.assertEqual(self.host.sent[0], (local, "MacRunner"))

    def test_download_to_writes_target_atomically(self):
        target = self.root / "out" / "report.pdf"
        result = self.manager.download_to("~/Documents/report.pdf", target)
        self.assertTrue(target.is_file())
        self.assertEqual(target.read_bytes(), b"report bytes")
        self.assertEqual(result["filename"], "report.pdf")
        self.assertEqual(result["size_bytes"], 12)
        leftovers = list(target.parent.glob(".report.pdf.download-*"))
        self.assertEqual(leftovers, [])

    def test_download_to_remote_error_keeps_existing_target(self):
        target = self.root / "report.pdf"
        target.write_bytes(b"keep-me")
        self.host.fail = RemoteError("gone")
        with self.assertRaises(RemoteError):
            self.manager.download_to("~/report.pdf", target)
        self.assertEqual(target.read_bytes(), b"keep-me")
        self.assertEqual(self.runtime.invalidated, 1)

    def test_prepare_download_returns_one_time_token_and_data(self):
        prepared = self.manager.prepare_download("~/Documents/My Report.pdf")
        self.assertTrue(prepared["ok"])
        self.assertRegex(prepared["token"], r"^[a-f0-9]{24}$")
        self.assertEqual(prepared["filename"], "My Report.pdf")
        self.assertEqual(prepared["size_bytes"], 12)
        path, meta = self.manager.download_path(prepared["token"])
        self.assertEqual(path.read_bytes(), b"report bytes")
        self.assertEqual(meta["filename"], "My Report.pdf")
        self.manager.discard_download(prepared["token"])
        self.assertFalse(path.exists())
        with self.assertRaises(TransferError) as ctx:
            self.manager.download_path(prepared["token"])
        self.assertEqual(ctx.exception.code, "transfer_not_found")
        self.assertEqual(ctx.exception.status, 404)

    def test_invalid_download_token(self):
        for token in ("../x", "a" * 23, "A" * 24, ""):
            with self.subTest(token=token):
                with self.assertRaises(TransferError) as ctx:
                    self.manager.download_path(token)
                self.assertEqual(ctx.exception.status, 404)

    def test_cleanup_stale_downloads(self):
        stale = self.manager.root / "old.bin"
        stale.write_bytes(b"old")
        import os, time

        old = time.time() - 48 * 3600
        os.utime(stale, (old, old))
        fresh = self.manager.root / "new.bin"
        fresh.write_bytes(b"new")
        self.manager.cleanup_stale()
        self.assertFalse(stale.exists())
        self.assertTrue(fresh.exists())


if __name__ == "__main__":
    unittest.main()
