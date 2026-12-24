"""Tests for the Mac connection preflight checks and CLI command."""

from __future__ import annotations

import io
import json
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from macrunner import cli
from macrunner.config import ConfigStore
from macrunner.preflight import (
    PREFLIGHT_END,
    PREFLIGHT_MARKER,
    PreflightManager,
)
from macrunner.remote import CommandResult
from macrunner.server import AppContext
from macrunner.util import AppError

APP_ID = "abcdef012345"
APP = {
    "id": APP_ID,
    "name": "Test App",
    "bundle_name": "Test App.app",
    "min_macos": "13.0",
    "architectures": ["arm64"],
    "size_bytes": 50 * 1024 * 1024,
}
HOST = "mac.example.test"


def probe_stdout(
    *,
    os_name: str = "Darwin",
    version: str = "14.5",
    arch: str = "arm64",
    cpu: str = "Apple M2",
    free_kb: int | str = 204800,
    apps: str = "ok",
) -> str:
    return (
        f"{PREFLIGHT_MARKER}\n"
        f"OS={os_name}\n"
        f"VERSION={version}\n"
        f"ARCH={arch}\n"
        f"CPU={cpu}\n"
        f"FREE_KB={free_kb}\n"
        f"APPS={apps}\n"
        f"{PREFLIGHT_END}\n"
    )


class FakeRuntime:
    def __init__(self, data_dir: Path, *, host: str = HOST, port: int = 22, user: str = "tester"):
        self.config_store = ConfigStore(data_dir)
        self.config_store.update(
            {
                "runtime": {
                    "mode": "remote",
                    "ssh": {"host": host, "port": port, "user": user, "key_path": ""},
                }
            }
        )
        self.host = None
        self.host_error: Exception | None = None
        self.get_host_calls = 0

    def get_host(self, cfg=None):
        self.get_host_calls += 1
        if self.host_error is not None:
            raise self.host_error
        return self.host


class FakeHost:
    def __init__(self, *, result: CommandResult | None = None, error: Exception | None = None):
        self.result = result
        self.error = error
        self.script = ""
        self.timeout = None

    def run(self, script: str, timeout: int = 120) -> CommandResult:
        self.script = script
        self.timeout = timeout
        if self.error is not None:
            raise self.error
        return self.result or CommandResult(0, "", "")


class FakeLibrary:
    def __init__(self, records: dict[str, dict] | None = None):
        self.records = records or {}

    def get_app(self, app_id: str):
        return self.records.get(app_id)

    def find_app(self, identifier: str):
        if identifier in self.records:
            return self.records[identifier]
        lowered = identifier.strip().lower()
        for record in self.records.values():
            if str(record.get("name") or "").lower() == lowered:
                return record
        return None


class FakeContext:
    def __init__(self, library, preflight):
        self.library = library
        self.preflight = preflight
        self.closed = False

    def close(self):
        self.closed = True


class PreflightManagerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / "data"
        self.data_dir.mkdir(parents=True)
        self.runtime = FakeRuntime(self.data_dir)
        self.library = FakeLibrary({APP_ID: dict(APP)})
        self.manager = PreflightManager(self.data_dir, self.runtime, self.library)
        self.sock_patch = mock.patch("macrunner.preflight.create_connection")
        self.socket = self.sock_patch.start()
        self.addCleanup(self.sock_patch.stop)

    def tearDown(self):
        self._tmp.cleanup()

    def _run(self, host: FakeHost, app_id: str | None = APP_ID) -> dict:
        self.runtime.host = host
        return self.manager.run(app_id)

    def test_success_prints_one_plain_line_per_check_and_saves_result(self):
        host = FakeHost(result=CommandResult(0, probe_stdout(), ""))
        result = self._run(host)

        self.assertTrue(result["ok"])
        self.assertEqual(result["summary"], {"passed": 6, "failed": 0})
        self.assertEqual(
            result["lines"],
            [
                f"PASS Host reachable: {HOST}:22 answered.",
                f"PASS SSH login: Logged in as tester@{HOST}.",
                "PASS macOS version: macOS 14.5 meets the app requirement (macOS 13.0 or newer).",
                "PASS Free disk space: 200.0 MB free. Test App needs 50.0 MB.",
                "PASS CPU type: arm64 (Apple M2).",
                "PASS Applications folder: The app can be saved to ~/Applications/MacRunner.",
            ],
        )
        self.assertEqual([check["id"] for check in result["checks"]], [
            "host_reachable",
            "ssh_login",
            "macos_version",
            "free_disk",
            "cpu_type",
            "applications_folder",
        ])
        self.assertTrue(all(check["status"] == "pass" for check in result["checks"]))
        self.assertEqual(result["target"]["host"], HOST)
        self.assertEqual(result["app"], {"id": APP_ID, "name": "Test App"})
        self.socket.assert_called_once_with((HOST, 22), timeout=4.0)
        self.assertEqual(host.timeout, 30)
        self.assertIn(f"$HOME/Applications/MacRunner/{APP_ID}", host.script)
        saved = json.loads((self.data_dir / "preflight.json").read_text(encoding="utf-8"))
        self.assertEqual(saved, result)
        self.assertEqual(self.manager.last_result(), result)

    def test_missing_app_runs_generic_checks_without_app_limits(self):
        host = FakeHost(result=CommandResult(0, probe_stdout(version="15.1", free_kb=1024 * 1024), ""))
        result = self._run(host, None)

        self.assertTrue(result["ok"])
        self.assertNotIn("app", result)
        self.assertEqual(
            result["lines"],
            [
                f"PASS Host reachable: {HOST}:22 answered.",
                f"PASS SSH login: Logged in as tester@{HOST}.",
                "PASS macOS version: macOS 15.1.",
                "PASS Free disk space: 1.0 GB free.",
                "PASS CPU type: arm64 (Apple M2).",
                "PASS Applications folder: ~/Applications/MacRunner is writable.",
            ],
        )
        self.assertNotIn("$HOME/Applications/MacRunner/", host.script)

    def test_unreachable_host_reports_clear_reason_and_skips_other_checks(self):
        self.socket.side_effect = ConnectionRefusedError(111, "Connection refused")
        result = self._run(FakeHost(), None)

        self.assertFalse(result["ok"])
        self.assertEqual(result["summary"], {"passed": 0, "failed": 6})
        self.assertEqual(len(result["lines"]), 6)
        self.assertTrue(result["lines"][0].startswith(f"FAIL Host reachable: Could not reach {HOST}:22 (Connection refused)."))
        self.assertIn("Remote Login", result["lines"][0])
        for line in result["lines"][1:]:
            self.assertIn("FAIL ", line)
            self.assertRegex(line, r": The host is not reachable, so this check did not run\.$")
        self.assertEqual(self.runtime.get_host_calls, 0)
        self.assertEqual(self.manager.last_result(), result)

    def test_invalid_host_is_a_failed_check_without_network_call(self):
        self.runtime.config_store.update({"runtime": {"ssh": {"host": ""}}})
        result = self._run(FakeHost(), None)

        self.assertFalse(result["ok"])
        self.assertEqual(result["lines"][0], "FAIL Host reachable: Set a valid Mac host name or IP address in Runtime settings.")
        self.socket.assert_not_called()
        self.assertEqual(len(result["lines"]), 6)

    def test_ssh_login_failure_propagates_reason_and_skips_remote_checks(self):
        host = FakeHost(result=CommandResult(255, "", "Permission denied (publickey)."))
        result = self._run(host, None)

        self.assertFalse(result["ok"])
        self.assertEqual(result["summary"], {"passed": 1, "failed": 5})
        self.assertEqual(result["lines"][1], "FAIL SSH login: SSH login was rejected. Check the user name and add your public key to the Mac's ~/.ssh/authorized_keys file.")
        for line in result["lines"][2:]:
            self.assertRegex(line, r"^FAIL .*: SSH login failed, so this check did not run\.$")

    def test_non_mac_ssh_target_fails_the_login_check(self):
        host = FakeHost(result=CommandResult(0, probe_stdout(os_name="Linux"), ""))
        result = self._run(host, None)

        self.assertFalse(result["ok"])
        self.assertEqual(result["lines"][1], "FAIL SSH login: The SSH target is not a Mac (uname reported Linux).")
        for line in result["lines"][2:]:
            self.assertRegex(line, r"^FAIL .*: The SSH target is not a Mac, so this check did not run\.$")

    def test_ssh_that_does_not_return_the_probe_marker_fails_the_login_check(self):
        host = FakeHost(result=CommandResult(0, "unexpected output", ""))
        result = self._run(host, None)

        self.assertFalse(result["ok"])
        self.assertEqual(result["lines"][1], "FAIL SSH login: SSH connected, but the check did not return a response. Check that the remote shell can run sh.")
        self.assertRegex(result["lines"][2], r"^FAIL macOS version: SSH login failed, so this check did not run\.$")

    def test_app_incompatibility_and_disk_space_failures_report_reasons(self):
        host = FakeHost(
            result=CommandResult(
                0,
                probe_stdout(
                    version="12.0",
                    arch="x86_64",
                    cpu="Intel(R) Core(TM) i7",
                    free_kb=10 * 1024,
                    apps="fail",
                ),
                "",
            )
        )
        result = self._run(host)

        self.assertFalse(result["ok"])
        self.assertEqual(result["summary"], {"passed": 2, "failed": 4})
        self.assertEqual(
            result["lines"][2],
            "FAIL macOS version: This app needs macOS 13.0 or newer. The connected Mac has macOS 12.0.",
        )
        self.assertEqual(
            result["lines"][3],
            "FAIL Free disk space: 10.0 MB free, but Test App needs 50.0 MB.",
        )
        self.assertEqual(
            result["lines"][4],
            "FAIL CPU type: x86_64 (Intel(R) Core(TM) i7). This app is built for Apple Silicon only. The connected Mac has an Intel CPU.",
        )
        self.assertEqual(
            result["lines"][5],
            "FAIL Applications folder: Could not write to ~/Applications/MacRunner. Check folder permissions and free space.",
        )

    def test_missing_values_from_probe_are_clear_failures(self):
        host = FakeHost(
            result=CommandResult(
                0,
                probe_stdout(version="", arch="", free_kb="", apps="fail", cpu=""),
                "",
            )
        )
        result = self._run(host, None)

        self.assertFalse(result["ok"])
        self.assertEqual(result["lines"][2], "FAIL macOS version: Could not read the macOS version.")
        self.assertEqual(result["lines"][3], "FAIL Free disk space: Could not read free disk space on the Mac.")
        self.assertEqual(result["lines"][4], "FAIL CPU type: Could not read the CPU type.")
        self.assertEqual(
            result["lines"][5],
            "FAIL Applications folder: Could not write to ~/Applications/MacRunner. Check folder permissions and free space.",
        )

    def test_unknown_app_id_is_rejected(self):
        with self.assertRaises(AppError) as caught:
            self.manager.run("deadbeefcafe")
        self.assertEqual(caught.exception.code, "app_not_found")
        self.assertEqual(caught.exception.status, 404)

    def test_cli_preflight_prints_lines_and_exit_code_follows_result(self):
        parser = cli.build_parser()
        parsed = parser.parse_args(["preflight", "Test App", "--json"])
        self.assertEqual(parsed.func.__name__, "cmd_preflight")
        self.assertEqual(parsed.app, "Test App")
        self.assertTrue(parsed.json)
        self.assertIn("preflight", cli.COMMANDS)

        self.runtime.host = FakeHost(result=CommandResult(0, probe_stdout(), ""))
        context = FakeContext(self.library, self.manager)
        out = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=context), redirect_stdout(out):
            code = cli.main(["preflight", APP_ID])
        self.assertEqual(code, 0)
        self.assertTrue(context.closed)
        output = out.getvalue()
        self.assertIn(f"PASS Host reachable: {HOST}:22 answered.\n", output)
        self.assertIn("PASS Applications folder: The app can be saved to ~/Applications/MacRunner.\n", output)
        self.assertIn("6 checks passed, 0 failed.\n", output)

        self.runtime.host = FakeHost(result=CommandResult(255, "", "Permission denied (publickey)."))
        out = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=context), redirect_stdout(out):
            code = cli.main(["preflight", "--json"])
        self.assertEqual(code, 1)
        payload = json.loads(out.getvalue())
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["summary"]["failed"], 5)
        self.assertTrue(payload["lines"][1].startswith("FAIL SSH login:"))

    def test_cli_preflight_rejects_unknown_app(self):
        context = FakeContext(self.library, self.manager)
        err = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=context), mock.patch("sys.stderr", err):
            code = cli.main(["preflight", "Missing App"])
        self.assertEqual(code, 1)
        self.assertIn("No installed app matches", err.getvalue())
        self.assertTrue(context.closed)


class PreflightSupportBundleTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / "data"
        self.context = AppContext(self.data_dir)
        self.context.config_store.update(
            {
                "runtime": {
                    "mode": "remote",
                    "ssh": {"host": HOST, "port": 22, "user": "tester", "key_path": ""},
                }
            }
        )

    def tearDown(self):
        try:
            self.context.close()
        finally:
            self._tmp.cleanup()

    def test_support_bundle_has_placeholder_before_first_check(self):
        raw, _filename = self.context.support_bundle()
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            preflight = json.loads(archive.read("preflight.json").decode("utf-8"))
        self.assertIsNone(preflight["ok"])
        self.assertEqual(preflight["checks"], [])
        self.assertIn("No Mac connection preflight has run yet.", preflight["note"])

    def test_support_bundle_includes_latest_preflight_result_without_network(self):
        host = FakeHost(result=CommandResult(255, "", "Permission denied (publickey)."))
        with mock.patch("macrunner.preflight.create_connection"), mock.patch.object(
            self.context.runtime, "get_host", return_value=host
        ):
            result = self.context.preflight.run()
        self.assertFalse(result["ok"])
        raw, _filename = self.context.support_bundle()
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            saved = json.loads(archive.read("preflight.json").decode("utf-8"))
            readme = archive.read("README.txt").decode("utf-8")
        self.assertEqual(saved, result)
        self.assertIn("FAIL SSH login: SSH login was rejected.", saved["lines"][1])
        self.assertIn("preflight.json", readme)
        self.assertEqual(self.context.preflight.last_result(), result)


if __name__ == "__main__":
    unittest.main()
