"""Tests for sending clipboard text to the Mac."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from macrunner.clipboard import MAX_CLIPBOARD_CHARS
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
        with mock.patch("macrunner.remote.subprocess.run") as proc_run:
            proc_run.return_value = mock.Mock(returncode=0, stdout=b"", stderr=b"")
            self.host.copy_to_clipboard("my secret license key")

        args = proc_run.call_args.args[0]
        self.assertEqual(args[-1], "sh -s")
        self.assertFalse(any("my secret license key" in str(part) for part in args))
        self.assertIn("my secret license key", proc_run.call_args.kwargs["input"].decode("utf-8"))
        self.assertEqual(proc_run.call_args.kwargs.get("timeout"), 20)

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


if __name__ == "__main__":
    unittest.main()
