"""Tests for clipboard text in both directions between the PC and the Mac."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

from macrunner.clipboard import (
    MAX_CLIPBOARD_CHARS,
    clipboard_status_for_bundle,
    last_clipboard_status,
    record_clipboard_panel_status,
    render_clipboard_panel,
)
from macrunner.process import CapturedProcess
from macrunner.util import AppError
from macrunner.remote import CommandResult, MacHost, RemoteError


class MacHostClipboardTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.host = MacHost(host="192.168.1.20", port=22, user="me", key_path="", tmp_dir=self.root / "tmp")
        self.host.ssh_path = "ssh"

    def tearDown(self):
        self._tmp.cleanup()

    def test_copy_to_clipboard_runs_pbcopy_with_quoted_text(self):
        text = "sw_vers\npassword: 'secret $HOME `id` \"quoted\" ; | & café 🔑"
        with mock.patch.object(self.host, "run", return_value=CommandResult(0, "", "")) as run:
            self.host.copy_to_clipboard(text)

        run.assert_called_once()
        script = run.call_args.args[0]
        self.assertEqual(run.call_args.kwargs.get("timeout"), 20)
        self.assertIn("command -v pbcopy", script)
        self.assertIn("printf '%s'", script)
        self.assertTrue(script.rstrip().endswith("| pbcopy"))
        self.assertIn("'secret $HOME `id` \"quoted\" ; | & café 🔑'", script)

    def test_run_sends_the_script_on_ssh_stdin_not_the_command_line(self):
        with mock.patch("macrunner.remote.run_captured") as run_captured:
            run_captured.return_value = CapturedProcess(0, b"", b"")
            self.host.copy_to_clipboard("my secret license key")

        args = run_captured.call_args.args[0]
        self.assertEqual(args[-1], "sh -s")
        self.assertFalse(any("my secret license key" in str(part) for part in args))
        self.assertIn("my secret license key", run_captured.call_args.kwargs["input_bytes"].decode("utf-8"))
        self.assertEqual(run_captured.call_args.kwargs.get("timeout"), 20)

    @unittest.skipUnless(os.name == "posix" and shutil.which("sh"), "POSIX shell is not available.")
    def test_copy_to_clipboard_script_preserves_exact_text(self):
        text = "Line 1: it's $HOME `id` \"quoted\" ; | & * ? [x]\nLine 2: café 🔑\n--flag=value\n"
        with mock.patch.object(self.host, "run", return_value=CommandResult(0, "", "")) as run:
            self.host.copy_to_clipboard(text)
        script = run.call_args.args[0]

        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        destination = self.root / "mac-clipboard.txt"
        pbcopy = bin_dir / "pbcopy"
        pbcopy.write_text('#!/bin/sh\ncat > "$MACRUNNER_TEST_PBCOPY_FILE"\n', encoding="utf-8")
        pbcopy.chmod(0o755)
        env = dict(os.environ)
        env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
        env["MACRUNNER_TEST_PBCOPY_FILE"] = str(destination)
        proc = subprocess.run(
            ["sh", "-s"],
            input=script.encode("utf-8"),
            capture_output=True,
            env=env,
            timeout=10,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
        self.assertEqual(destination.read_text(encoding="utf-8"), text)

    def test_copy_to_clipboard_rejects_invalid_text_before_ssh(self):
        cases = (
            ("", "Enter text to send to the Mac clipboard."),
            (" \n\t ", "Enter text to send to the Mac clipboard."),
            ("bad\x00text", "null character"),
            ("x" * (MAX_CLIPBOARD_CHARS + 1), "64,000 characters or fewer"),
            ("bad\ud800text", "invalid characters"),
        )
        with mock.patch.object(self.host, "run") as run:
            for text, fragment in cases:
                with self.subTest(fragment=fragment):
                    with self.assertRaises(ValueError) as caught:
                        self.host.copy_to_clipboard(text)
                    self.assertIn(fragment, str(caught.exception))
        run.assert_not_called()

    def test_copy_to_clipboard_reports_missing_pbcopy(self):
        result = CommandResult(127, "", "MACRUNNER_ERROR:pbcopy is not available on the Mac.\n")
        with mock.patch.object(self.host, "run", return_value=result):
            with self.assertRaises(RemoteError) as caught:
                self.host.copy_to_clipboard("hello")
        self.assertEqual(caught.exception.message, "pbcopy is not available on the Mac.")

    def test_copy_to_clipboard_reports_ssh_login_failure(self):
        result = CommandResult(255, "", "Permission denied (publickey).\n")
        with mock.patch.object(self.host, "run", return_value=result):
            with self.assertRaises(RemoteError) as caught:
                self.host.copy_to_clipboard("hello")
        self.assertIn("SSH login was rejected.", caught.exception.message)

    def test_copy_to_clipboard_reports_silent_failure(self):
        with mock.patch.object(self.host, "run", return_value=CommandResult(1, "", "")):
            with self.assertRaises(RemoteError) as caught:
                self.host.copy_to_clipboard("hello")
        self.assertIn("did not accept the clipboard text", caught.exception.message)

    def test_read_clipboard_runs_pbpaste_and_returns_exact_text(self):
        text = "sw_vers\r\nKey: 'café 🔑'\n"
        with mock.patch.object(self.host, "_run_ssh", return_value=(0, text.encode("utf-8"), b"")) as run_ssh:
            self.assertEqual(self.host.read_clipboard(), text)

        run_ssh.assert_called_once()
        script = run_ssh.call_args.args[0]
        self.assertEqual(run_ssh.call_args.kwargs.get("timeout"), 20)
        self.assertIn("command -v pbpaste", script)
        self.assertIn("MACRUNNER_ERROR:pbpaste is not available on the Mac.", script)
        self.assertTrue(script.rstrip().endswith("pbpaste"))

    @unittest.skipUnless(os.name == "posix" and shutil.which("sh"), "POSIX shell is not available.")
    def test_read_clipboard_script_preserves_exact_text(self):
        text = "Line 1: it's $HOME `id` \"quoted\" ; | & * ? [x]\r\nLine 2: café 🔑\n--flag=value\n\n"
        destination = self.root / "mac-clipboard.txt"
        destination.write_text(text, encoding="utf-8")
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        pbpaste = bin_dir / "pbpaste"
        pbpaste.write_text('#!/bin/sh\ncat "$MACRUNNER_TEST_PBPASTE_FILE"\n', encoding="utf-8")
        pbpaste.chmod(0o755)
        env = dict(os.environ)
        env["PATH"] = str(bin_dir) + os.pathsep + env.get("PATH", "")
        env["MACRUNNER_TEST_PBPASTE_FILE"] = str(destination)

        def local_runner(script, timeout=120):
            proc = subprocess.run(
                ["sh", "-s"],
                input=script.encode("utf-8"),
                capture_output=True,
                env=env,
                timeout=10,
            )
            return proc.returncode, proc.stdout, proc.stderr

        with mock.patch.object(self.host, "_run_ssh", side_effect=local_runner) as run_ssh:
            self.assertEqual(self.host.read_clipboard(), text)
        self.assertEqual(run_ssh.call_args.kwargs.get("timeout"), 20)

    def test_read_clipboard_accepts_empty_and_maximum_length(self):
        for text in ("", "x" * MAX_CLIPBOARD_CHARS):
            with self.subTest(length=len(text)):
                with mock.patch.object(self.host, "_run_ssh", return_value=(0, text.encode("utf-8"), b"")):
                    self.assertEqual(self.host.read_clipboard(), text)

    def test_read_clipboard_rejects_null_too_long_and_invalid_unicode(self):
        cases = (
            (b"bad\x00text", "null character"),
            (b"x" * (MAX_CLIPBOARD_CHARS + 1), "64,000 characters or fewer"),
            (b"bad\xfftext", "invalid characters"),
        )
        for payload, fragment in cases:
            with self.subTest(fragment=fragment):
                with mock.patch.object(self.host, "_run_ssh", return_value=(0, payload, b"")):
                    with self.assertRaises(ValueError) as caught:
                        self.host.read_clipboard()
                self.assertIn(fragment, str(caught.exception))

    def test_read_clipboard_reports_missing_pbpaste(self):
        with mock.patch.object(
            self.host,
            "_run_ssh",
            return_value=(127, b"", b"MACRUNNER_ERROR:pbpaste is not available on the Mac.\n"),
        ):
            with self.assertRaises(RemoteError) as caught:
                self.host.read_clipboard()
        self.assertEqual(caught.exception.message, "pbpaste is not available on the Mac.")

    def test_read_clipboard_reports_ssh_login_failure(self):
        with mock.patch.object(self.host, "_run_ssh", return_value=(255, b"", b"Permission denied (publickey).\n")):
            with self.assertRaises(RemoteError) as caught:
                self.host.read_clipboard()
        self.assertIn("SSH login was rejected.", caught.exception.message)

    def test_read_clipboard_reports_silent_failure(self):
        with mock.patch.object(self.host, "_run_ssh", return_value=(1, b"", b"")):
            with self.assertRaises(RemoteError) as caught:
                self.host.read_clipboard()
        self.assertIn("did not return the clipboard text", caught.exception.message)

    def test_read_clipboard_reports_timeout(self):
        with mock.patch.object(
            self.host,
            "_run_ssh",
            return_value=(124, b"", b"The command on the Mac timed out."),
        ):
            with self.assertRaises(RemoteError) as caught:
                self.host.read_clipboard()
        self.assertIn("did not return the clipboard text in time", caught.exception.message)


class ClipboardPanelStatusTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.data_dir = Path(self._tmp.name)

    @staticmethod
    def _iso(value: datetime) -> str:
        return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")

    def test_render_clipboard_panel_covers_every_state_and_line(self):
        now = datetime(2026, 12, 24, 12, 0, 10, tzinfo=timezone.utc)
        recent = self._iso(now - timedelta(seconds=2))
        stale = self._iso(now - timedelta(seconds=10))
        last_good = self._iso(now - timedelta(seconds=5))
        cases = (
            ({}, "idle", "Mac clipboard has not refreshed yet."),
            ({"last_refresh_at": recent}, "fresh", "Mac clipboard refreshed 2s ago."),
            ({"last_refresh_at": stale}, "stale", "Mac clipboard refresh is stale. Last refreshed 10s ago."),
            ({"last_error": "SSH login was rejected."}, "failed", "Refresh failed: SSH login was rejected."),
            (
                {"last_error": "SSH login was rejected.", "last_refresh_at": last_good},
                "failed",
                "Refresh failed: SSH login was rejected. Last good refresh 5s ago.",
            ),
            ({"paused": True}, "paused", "Refresh paused. Mac clipboard has not refreshed yet."),
            (
                {"paused": True, "last_refresh_at": recent},
                "paused",
                "Refresh paused. Last refreshed 2s ago.",
            ),
            (
                {"paused": True, "last_error": "SSH login was rejected."},
                "paused_failed",
                "Refresh paused. Refresh failed: SSH login was rejected.",
            ),
            (
                {"paused": True, "last_error": "SSH login was rejected.", "last_refresh_at": last_good},
                "paused_failed",
                "Refresh paused. Refresh failed: SSH login was rejected. Last good refresh 5s ago.",
            ),
        )
        for status, expected_state, expected_line in cases:
            with self.subTest(state=expected_state, status=status):
                rendered = render_clipboard_panel(status, now=now)
                self.assertEqual(rendered, {"state": expected_state, "line": expected_line})

    def test_record_clipboard_panel_status_saves_the_time_of_each_change(self):
        t0 = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)
        t1 = t0 + timedelta(seconds=2)
        t2 = t0 + timedelta(seconds=7)
        t3 = t0 + timedelta(seconds=10)
        t4 = t0 + timedelta(seconds=12)
        t5 = t0 + timedelta(seconds=15)

        first = record_clipboard_panel_status(self.data_dir, {"paused": False}, now=t0)
        self.assertEqual(first["state"], "idle")
        self.assertEqual(first["changed_at"], "2026-12-24T12:00:00Z")
        self.assertEqual(first["line"], "Mac clipboard has not refreshed yet.")

        fresh = record_clipboard_panel_status(
            self.data_dir,
            {"paused": False, "last_refresh_at": self._iso(t1)},
            now=t1,
        )
        self.assertEqual(fresh["state"], "fresh")
        self.assertEqual(fresh["line"], "Mac clipboard refreshed just now.")
        self.assertEqual(fresh["changed_at"], "2026-12-24T12:00:02Z")
        self.assertEqual(fresh["paused_at"], "")
        self.assertEqual(fresh["error_at"], "")

        paused = record_clipboard_panel_status(self.data_dir, {"paused": True, "last_refresh_at": self._iso(t1)}, now=t2)
        self.assertEqual(paused["state"], "paused")
        self.assertEqual(paused["line"], "Refresh paused. Last refreshed 5s ago.")
        self.assertEqual(paused["changed_at"], "2026-12-24T12:00:07Z")
        self.assertEqual(paused["paused_at"], "2026-12-24T12:00:07Z")

        paused_failed = record_clipboard_panel_status(
            self.data_dir,
            {"paused": True, "last_refresh_at": self._iso(t1), "last_error": "SSH went away."},
            now=t3,
        )
        self.assertEqual(paused_failed["state"], "paused_failed")
        self.assertEqual(
            paused_failed["line"],
            "Refresh paused. Refresh failed: SSH went away. Last good refresh 8s ago.",
        )
        self.assertEqual(paused_failed["changed_at"], "2026-12-24T12:00:10Z")
        self.assertEqual(paused_failed["paused_at"], "2026-12-24T12:00:07Z")
        self.assertEqual(paused_failed["error_at"], "2026-12-24T12:00:10Z")

        failed = record_clipboard_panel_status(
            self.data_dir,
            {"paused": False, "last_refresh_at": self._iso(t1), "last_error": "SSH went away."},
            now=t4,
        )
        self.assertEqual(failed["state"], "failed")
        self.assertEqual(failed["line"], "Refresh failed: SSH went away. Last good refresh 10s ago.")
        self.assertEqual(failed["changed_at"], "2026-12-24T12:00:12Z")
        self.assertEqual(failed["paused_at"], "")
        self.assertEqual(failed["error_at"], "2026-12-24T12:00:10Z")

        recovered = record_clipboard_panel_status(
            self.data_dir,
            {"paused": False, "last_refresh_at": self._iso(t5)},
            now=t5,
        )
        self.assertEqual(recovered["state"], "fresh")
        self.assertEqual(recovered["changed_at"], "2026-12-24T12:00:15Z")
        self.assertEqual(recovered["error_at"], "")
        self.assertEqual(
            [(item["state"], item["changed_at"]) for item in recovered["history"]],
            [
                ("idle", "2026-12-24T12:00:00Z"),
                ("fresh", "2026-12-24T12:00:02Z"),
                ("paused", "2026-12-24T12:00:07Z"),
                ("paused_failed", "2026-12-24T12:00:10Z"),
                ("failed", "2026-12-24T12:00:12Z"),
                ("fresh", "2026-12-24T12:00:15Z"),
            ],
        )
        saved = last_clipboard_status(self.data_dir)
        self.assertEqual(saved["state"], "fresh")
        self.assertEqual(saved["updated_at"], "2026-12-24T12:00:15Z")
        self.assertEqual(saved["history"][-1]["changed_at"], "2026-12-24T12:00:15Z")

    def test_bundle_recomputes_stale_state_and_records_its_change_time(self):
        t0 = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)
        fresh_at = t0 + timedelta(seconds=2)
        bundle_at = fresh_at + timedelta(seconds=10)
        record_clipboard_panel_status(self.data_dir, {"paused": False}, now=t0)
        record_clipboard_panel_status(
            self.data_dir, {"paused": False, "last_refresh_at": self._iso(fresh_at)}, now=fresh_at
        )

        with mock.patch("macrunner.clipboard._utcnow", return_value=bundle_at):
            bundled = clipboard_status_for_bundle(self.data_dir)
        self.assertEqual(bundled["state"], "stale")
        self.assertEqual(bundled["line"], "Mac clipboard refresh is stale. Last refreshed 10s ago.")
        self.assertEqual(bundled["changed_at"], "2026-12-24T12:00:12Z")
        self.assertEqual(
            [(item["state"], item["changed_at"]) for item in bundled["history"]],
            [
                ("idle", "2026-12-24T12:00:00Z"),
                ("fresh", "2026-12-24T12:00:02Z"),
                ("stale", "2026-12-24T12:00:12Z"),
            ],
        )
        self.assertEqual(bundled["history"][-1]["line"], bundled["line"])
        saved = last_clipboard_status(self.data_dir)
        self.assertEqual(saved["state"], "stale")
        self.assertEqual(saved["changed_at"], "2026-12-24T12:00:12Z")
        self.assertEqual(saved["history"], bundled["history"])

        again = clipboard_status_for_bundle(self.data_dir, now=bundle_at)
        self.assertEqual([item["state"] for item in again["history"]], ["idle", "fresh", "stale"])

    def test_record_clipboard_panel_status_rejects_invalid_payloads(self):
        cases = (
            (["paused"], "JSON object"),
            ({}, "paused must be true or false"),
            ({"paused": "yes"}, "paused must be true or false"),
            ({"paused": False, "last_error": 12}, "last_error must be text"),
            ({"paused": False, "last_refresh_at": "not a date"}, "last_refresh_at must be an ISO date"),
        )
        for payload, fragment in cases:
            with self.subTest(payload=payload):
                with self.assertRaises(AppError) as caught:
                    record_clipboard_panel_status(self.data_dir, payload)
                self.assertEqual(caught.exception.code, "bad_request")
                self.assertIn(fragment, caught.exception.message)


if __name__ == "__main__":
    unittest.main()
