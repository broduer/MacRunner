"""Tests for the Mac connection preflight checks and CLI command."""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from macrunner import cli
from macrunner.config import ConfigStore
from macrunner.preflight import (
    PREFLIGHT_END,
    PREFLIGHT_MARKER,
    PreflightManager,
    compare_all_apps_runs,
    evaluate_app_limits,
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
    pbcopy: str = "ok",
    pbpaste: str = "ok",
) -> str:
    return (
        f"{PREFLIGHT_MARKER}\n"
        f"OS={os_name}\n"
        f"VERSION={version}\n"
        f"ARCH={arch}\n"
        f"CPU={cpu}\n"
        f"FREE_KB={free_kb}\n"
        f"APPS={apps}\n"
        f"PBCOPY={pbcopy}\n"
        f"PBPASTE={pbpaste}\n"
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
        self.calls = 0

    def run(self, script: str, timeout: int = 120) -> CommandResult:
        self.calls += 1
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
        self.assertEqual(result["summary"], {"passed": 8, "failed": 0})
        self.assertEqual(
            result["lines"],
            [
                f"PASS Host reachable: {HOST}:22 answered.",
                f"PASS SSH login: Logged in as tester@{HOST}.",
                "PASS macOS version: macOS 14.5 meets the app requirement (macOS 13.0 or newer).",
                "PASS Free disk space: 200.0 MB free. Test App needs 50.0 MB.",
                "PASS CPU type: arm64 (Apple M2).",
                "PASS Applications folder: The app can be saved to ~/Applications/MacRunner.",
                "PASS Clipboard copy (pbcopy): pbcopy is available over SSH.",
                "PASS Clipboard paste (pbpaste): pbpaste read the Mac clipboard over SSH.",
            ],
        )
        self.assertEqual([check["id"] for check in result["checks"]], [
            "host_reachable",
            "ssh_login",
            "macos_version",
            "free_disk",
            "cpu_type",
            "applications_folder",
            "clipboard_copy",
            "clipboard_paste",
        ])
        self.assertTrue(all(check["status"] == "pass" for check in result["checks"]))
        self.assertEqual(result["target"]["host"], HOST)
        self.assertEqual(result["app"], {"id": APP_ID, "name": "Test App"})
        self.socket.assert_called_once_with((HOST, 22), timeout=4.0)
        self.assertEqual(host.timeout, 30)
        self.assertIn(f"$HOME/Applications/MacRunner/{APP_ID}", host.script)
        self.assertIn("command -v pbcopy", host.script)
        self.assertIn("command -v pbpaste", host.script)
        self.assertIn("pbpaste >/dev/null 2>&1", host.script)
        saved = json.loads((self.data_dir / "preflight.json").read_text(encoding="utf-8"))
        self.assertEqual(saved, result)
        self.assertEqual(self.manager.last_result(), result)
        report = result["report"]
        self.assertTrue(report.startswith("## MacRunner readiness report\n"))
        self.assertIn(f"- Target: remote tester@{HOST}:22", report)
        self.assertIn("- Result: PASS (8 passed, 0 failed)", report)
        self.assertIn(f"- App: Test App ({APP_ID})", report)
        for line in result["lines"]:
            self.assertIn(f"- [x] {line}", report)
        self.assertEqual(sum(1 for line in report.splitlines() if line.startswith("- [")), 8)
        self.assertNotIn("- [ ]", report)

    def test_report_copy_text_has_exact_markdown_for_verification(self):
        host = FakeHost(result=CommandResult(0, probe_stdout(), ""))
        result = self._run(host)
        expected = (
            "## MacRunner readiness report\n"
            "\n"
            f"- Date: {result['generated_at']}\n"
            f"- Target: remote tester@{HOST}:22\n"
            "- Result: PASS (8 passed, 0 failed)\n"
            f"- App: Test App ({APP_ID})\n"
            "\n"
            f"- [x] PASS Host reachable: {HOST}:22 answered.\n"
            f"- [x] PASS SSH login: Logged in as tester@{HOST}.\n"
            "- [x] PASS macOS version: macOS 14.5 meets the app requirement (macOS 13.0 or newer).\n"
            "- [x] PASS Free disk space: 200.0 MB free. Test App needs 50.0 MB.\n"
            "- [x] PASS CPU type: arm64 (Apple M2).\n"
            "- [x] PASS Applications folder: The app can be saved to ~/Applications/MacRunner.\n"
            "- [x] PASS Clipboard copy (pbcopy): pbcopy is available over SSH.\n"
            "- [x] PASS Clipboard paste (pbpaste): pbpaste read the Mac clipboard over SSH.\n"
        )
        self.assertEqual(result["report"], expected)

    def test_all_apps_checks_every_library_app_once_and_saves_one_report(self):
        self.library.records = {
            "aaaaaaaaaaaa": {
                "id": "aaaaaaaaaaaa",
                "name": "Alpha",
                "min_macos": "13.0",
                "architectures": ["arm64"],
                "size_bytes": 10 * 1024 * 1024,
            },
            "bbbbbbbbbbbb": {
                "id": "bbbbbbbbbbbb",
                "name": "Beta",
                "min_macos": "12.0",
                "architectures": ["arm64", "x86_64"],
                "size_bytes": 20 * 1024 * 1024,
            },
            "cccccccccccc": {
                "id": "cccccccccccc",
                "name": "Gamma",
                "min_macos": "13.0",
                "architectures": ["arm64"],
                "size_bytes": 30 * 1024 * 1024,
            },
        }
        host = FakeHost(result=CommandResult(0, probe_stdout(), ""))
        self.runtime.host = host

        result = self.manager.run(all_apps=True)
        self.assertEqual(host.calls, 1)
        self.assertTrue(result["ok"])
        self.assertTrue(result["all_apps"])
        self.assertNotIn("app", result)
        self.assertEqual(result["summary"], {"passed": 11, "failed": 0})
        self.assertEqual(result["app_summary"], {"total": 3, "passed": 3, "failed": 0, "failures": []})
        self.assertEqual(
            result["lines"][8:],
            [
                "PASS Alpha: fits this Mac.",
                "PASS Beta: fits this Mac.",
                "PASS Gamma: fits this Mac.",
            ],
        )
        self.assertEqual([check["id"] for check in result["checks"][8:]], [
            "app_aaaaaaaaaaaa",
            "app_bbbbbbbbbbbb",
            "app_cccccccccccc",
        ])
        report = result["report"]
        self.assertTrue(report.startswith("## MacRunner readiness report\n\n- Apps: 3 checked, 3 passed, 0 failed\n"))
        self.assertIn("- Result: PASS (11 passed, 0 failed)", report)
        self.assertIn("- [x] PASS Alpha: fits this Mac.", report)
        self.assertIn("- [x] PASS Beta: fits this Mac.", report)
        self.assertIn("- [x] PASS Gamma: fits this Mac.", report)
        self.assertNotIn("- Failed apps:", report)
        self.assertNotIn("- [ ]", report)
        history = self.manager.history()
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0], result)
        self.assertEqual(self.manager.last_result(), result)

    def test_all_apps_report_lists_one_failing_app_and_reason(self):
        self.library.records = {
            "aaaaaaaaaaaa": {
                "id": "aaaaaaaaaaaa",
                "name": "Good App",
                "min_macos": "13.0",
                "architectures": ["arm64"],
                "size_bytes": 10 * 1024 * 1024,
            },
            "bbbbbbbbbbbb": {
                "id": "bbbbbbbbbbbb",
                "name": "Old App",
                "min_macos": "15.0",
                "architectures": ["arm64"],
                "size_bytes": 10 * 1024 * 1024,
            },
        }
        self.runtime.host = FakeHost(result=CommandResult(0, probe_stdout(), ""))

        result = self.manager.run(all_apps=True)

        self.assertFalse(result["ok"])
        self.assertEqual(result["summary"], {"passed": 9, "failed": 1})
        self.assertEqual(result["app_summary"]["total"], 2)
        self.assertEqual(result["app_summary"]["passed"], 1)
        self.assertEqual(result["app_summary"]["failed"], 1)
        reason = "This app needs macOS 15.0 or newer. The connected Mac has macOS 14.5."
        self.assertEqual(
            result["app_summary"]["failures"],
            [
                {
                    "id": "bbbbbbbbbbbb",
                    "name": "Old App",
                    "reason": reason,
                    "reasons": [reason],
                }
            ],
        )
        self.assertEqual(
            result["lines"][8:],
            [
                "PASS Good App: fits this Mac.",
                f"FAIL Old App: {reason}",
            ],
        )
        report = result["report"]
        self.assertTrue(report.startswith("## MacRunner readiness report\n\n- Apps: 2 checked, 1 passed, 1 failed\n"))
        self.assertIn("- Result: FAIL (9 passed, 1 failed)", report)
        self.assertIn("- [x] PASS Good App: fits this Mac.", report)
        self.assertIn(f"- [ ] FAIL Old App: {reason}", report)
        self.assertIn(f"- Failed apps:\n  - Old App: {reason}", report)
        history = self.manager.history()
        self.assertEqual(len(history), 1)
        self.assertFalse(history[0]["ok"])
        self.assertEqual(history[0]["app_summary"]["failed"], 1)

    def test_all_apps_report_lists_three_failing_apps_with_reasons(self):
        self.library.records = {
            "aaaaaaaaaaaa": {
                "id": "aaaaaaaaaaaa",
                "name": "Big Disk",
                "min_macos": "13.0",
                "architectures": ["x86_64"],
                "size_bytes": 500 * 1024 * 1024,
            },
            "bbbbbbbbbbbb": {
                "id": "bbbbbbbbbbbb",
                "name": "Future App",
                "min_macos": "15.0",
                "architectures": ["x86_64"],
                "size_bytes": 10 * 1024 * 1024,
            },
            "cccccccccccc": {
                "id": "cccccccccccc",
                "name": "Silicon App",
                "min_macos": "13.0",
                "architectures": ["arm64"],
                "size_bytes": 10 * 1024 * 1024,
            },
        }
        self.runtime.host = FakeHost(
            result=CommandResult(
                0,
                probe_stdout(version="14.5", arch="x86_64", cpu="Intel(R) Core(TM) i7", free_kb=204800),
                "",
            )
        )

        result = self.manager.run(all_apps=True)

        self.assertFalse(result["ok"])
        self.assertEqual(result["summary"], {"passed": 8, "failed": 3})
        self.assertEqual(result["app_summary"]["total"], 3)
        self.assertEqual(result["app_summary"]["passed"], 0)
        self.assertEqual(result["app_summary"]["failed"], 3)
        disk_reason = "This app needs 500.0 MB free. The Mac has 200.0 MB free."
        macos_reason = "This app needs macOS 15.0 or newer. The connected Mac has macOS 14.5."
        cpu_reason = "This app is built for Apple Silicon only. The connected Mac has an Intel CPU."
        self.assertEqual(
            result["lines"][8:],
            [
                f"FAIL Big Disk: {disk_reason}",
                f"FAIL Future App: {macos_reason}",
                f"FAIL Silicon App: {cpu_reason}",
            ],
        )
        self.assertEqual(
            [(item["name"], item["reason"]) for item in result["app_summary"]["failures"]],
            [
                ("Big Disk", disk_reason),
                ("Future App", macos_reason),
                ("Silicon App", cpu_reason),
            ],
        )
        report = result["report"]
        self.assertTrue(report.startswith("## MacRunner readiness report\n\n- Apps: 3 checked, 0 passed, 3 failed\n"))
        self.assertIn("- Result: FAIL (8 passed, 3 failed)", report)
        failed_block = report.split("- Failed apps:\n", 1)[1]
        self.assertEqual(
            failed_block.splitlines(),
            [
                f"  - Big Disk: {disk_reason}",
                f"  - Future App: {macos_reason}",
                f"  - Silicon App: {cpu_reason}",
            ],
        )
        history = self.manager.history()
        self.assertEqual(len(history), 1)
        self.assertEqual([item["name"] for item in history[0]["app_summary"]["failures"]], [
            "Big Disk",
            "Future App",
            "Silicon App",
        ])

    def test_shared_limit_helper_words_single_app_and_all_apps_the_same(self):
        probe = PreflightManager._parse_probe(
            probe_stdout(version="12.0", arch="x86_64", cpu="Intel(R) Core(TM) i7", free_kb=10 * 1024)
        )
        self.assertIsNotNone(probe)
        record = {
            "id": "aaaaaaaaaaaa",
            "name": "Test App",
            "min_macos": "13.0",
            "architectures": ["arm64"],
            "size_bytes": 50 * 1024 * 1024,
        }
        limits = evaluate_app_limits(record, probe)
        self.assertFalse(limits["ok"])
        self.assertEqual(
            limits["reasons"],
            [
                "This app needs macOS 13.0 or newer. The connected Mac has macOS 12.0.",
                "This app needs 50.0 MB free. The Mac has 10.0 MB free.",
                "This app is built for Apple Silicon only. The connected Mac has an Intel CPU.",
            ],
        )
        self.assertEqual(limits["message"], " ".join(limits["reasons"]))

        self.library.records = {"aaaaaaaaaaaa": record}
        host = FakeHost(
            result=CommandResult(
                0,
                probe_stdout(version="12.0", arch="x86_64", cpu="Intel(R) Core(TM) i7", free_kb=10 * 1024),
                "",
            )
        )
        self.runtime.host = host
        single = self.manager.run("aaaaaaaaaaaa")
        self.assertEqual(single["lines"][2], f"FAIL macOS version: {limits['reasons'][0]}")
        self.assertEqual(single["lines"][3], f"FAIL Free disk space: {limits['reasons'][1]}")
        self.assertEqual(single["lines"][4], f"FAIL CPU type: {limits['reasons'][2]}")
        all_result = self.manager.run(all_apps=True)
        self.assertEqual(
            all_result["lines"][8:],
            [
                f"FAIL Test App: {limits['reasons'][0]} {limits['reasons'][1]} {limits['reasons'][2]}",
            ],
        )
        self.assertEqual(all_result["app_summary"]["failures"][0]["reasons"], limits["reasons"])
        self.assertEqual(
            all_result["report"].split("- Failed apps:\n", 1)[1].strip(),
            f"- Test App: {' '.join(limits['reasons'])}",
        )

    def test_shared_limit_helper_words_missing_probe_values_and_warnings(self):
        missing = evaluate_app_limits(APP, {"VERSION": "", "FREE_KB": "", "ARCH": ""})
        self.assertEqual(
            missing["reasons"],
            [
                "Could not read the macOS version.",
                "Could not read free disk space on the Mac.",
                "Could not read the CPU type.",
            ],
        )
        intel_app = {**APP, "architectures": ["x86_64"]}
        warning = evaluate_app_limits(
            intel_app,
            {"VERSION": "14.5", "FREE_KB": str(204800), "ARCH": "arm64", "CPU": "Apple M2"},
        )
        self.assertTrue(warning["ok"])
        self.assertEqual(warning["warnings"], ["This is an Intel app. It needs Rosetta 2 on an Apple Silicon Mac."])
        self.assertEqual(warning["message"], "fits this Mac. This is an Intel app. It needs Rosetta 2 on an Apple Silicon Mac.")
        self.runtime.host = FakeHost(result=CommandResult(0, probe_stdout(), ""))
        self.library.records = {"aaaaaaaaaaaa": {**intel_app, "id": "aaaaaaaaaaaa", "name": "Test App"}}
        single = self.manager.run("aaaaaaaaaaaa")
        self.assertTrue(single["ok"])
        self.assertEqual(
            single["lines"][4],
            "PASS CPU type: arm64 (Apple M2). This is an Intel app. It needs Rosetta 2 on an Apple Silicon Mac.",
        )

    def test_recheck_failed_apps_runs_only_failed_apps_with_one_probe(self):
        self.library.records = {
            "aaaaaaaaaaaa": {
                "id": "aaaaaaaaaaaa",
                "name": "Good App",
                "min_macos": "13.0",
                "architectures": ["arm64"],
                "size_bytes": 10 * 1024 * 1024,
            },
            "bbbbbbbbbbbb": {
                "id": "bbbbbbbbbbbb",
                "name": "Old App",
                "min_macos": "15.0",
                "architectures": ["arm64"],
                "size_bytes": 10 * 1024 * 1024,
            },
            "cccccccccccc": {
                "id": "cccccccccccc",
                "name": "Big App",
                "min_macos": "13.0",
                "architectures": ["arm64"],
                "size_bytes": 500 * 1024 * 1024,
            },
        }
        host = FakeHost(result=CommandResult(0, probe_stdout(), ""))
        self.runtime.host = host
        first = self.manager.run(all_apps=True)
        self.assertEqual(host.calls, 1)
        self.assertEqual([item["name"] for item in first["app_summary"]["failures"]], ["Big App", "Old App"])
        self.assertEqual(first["app_summary"]["total"], 3)

        recheck = self.manager.run(recheck_failed=True)

        self.assertEqual(host.calls, 2)
        self.assertTrue(recheck["all_apps"])
        self.assertTrue(recheck["recheck_failed"])
        self.assertEqual(recheck["app_summary"]["total"], 2)
        self.assertEqual(recheck["app_summary"]["passed"], 0)
        self.assertEqual(recheck["app_summary"]["failed"], 2)
        self.assertEqual(
            recheck["lines"][8:],
            [
                "FAIL Big App: This app needs 500.0 MB free. The Mac has 200.0 MB free.",
                "FAIL Old App: This app needs macOS 15.0 or newer. The connected Mac has macOS 14.5.",
            ],
        )
        self.assertNotIn("Good App", "\n".join(recheck["lines"]))

    def test_recheck_failed_apps_reports_an_app_that_now_passes(self):
        self.library.records = {
            "aaaaaaaaaaaa": {
                "id": "aaaaaaaaaaaa",
                "name": "Good App",
                "min_macos": "13.0",
                "architectures": ["arm64"],
                "size_bytes": 10 * 1024 * 1024,
            },
            "bbbbbbbbbbbb": {
                "id": "bbbbbbbbbbbb",
                "name": "Old App",
                "min_macos": "15.0",
                "architectures": ["arm64"],
                "size_bytes": 10 * 1024 * 1024,
            },
        }
        host = FakeHost(result=CommandResult(0, probe_stdout(), ""))
        self.runtime.host = host
        first = self.manager.run(all_apps=True)
        self.assertFalse(first["ok"])
        self.assertEqual([item["name"] for item in first["app_summary"]["failures"]], ["Old App"])

        self.library.records["bbbbbbbbbbbb"]["min_macos"] = "13.0"
        now_passes = self.manager.run(recheck_failed=True)

        self.assertEqual(host.calls, 2)
        self.assertTrue(now_passes["ok"])
        self.assertTrue(now_passes["recheck_failed"])
        self.assertEqual(now_passes["app_summary"], {"total": 1, "passed": 1, "failed": 0, "failures": []})
        self.assertEqual(now_passes["lines"][8:], ["PASS Old App: fits this Mac."])
        self.assertEqual(now_passes["summary"], {"passed": 9, "failed": 0})
        self.assertNotIn("- Failed apps:", now_passes["report"])
        self.assertTrue(
            now_passes["report"].startswith(
                "## MacRunner readiness report\n\n- Apps: 1 checked, 1 passed, 0 failed\n"
            )
        )

        with self.assertRaises(AppError) as caught:
            self.manager.run(recheck_failed=True)
        self.assertEqual(caught.exception.code, "no_failed_apps")
        self.assertEqual(caught.exception.status, 409)

    def test_recheck_failed_apps_uses_latest_all_apps_run_after_a_single_app_check(self):
        self.library.records = {
            "aaaaaaaaaaaa": {
                "id": "aaaaaaaaaaaa",
                "name": "Good App",
                "min_macos": "13.0",
                "architectures": ["arm64"],
                "size_bytes": 10 * 1024 * 1024,
            },
            "bbbbbbbbbbbb": {
                "id": "bbbbbbbbbbbb",
                "name": "Old App",
                "min_macos": "15.0",
                "architectures": ["arm64"],
                "size_bytes": 10 * 1024 * 1024,
            },
        }
        host = FakeHost(result=CommandResult(0, probe_stdout(), ""))
        self.runtime.host = host
        first = self.manager.run(all_apps=True)
        self.assertEqual([item["name"] for item in first["app_summary"]["failures"]], ["Old App"])
        self.assertEqual(host.calls, 1)
        single = self.manager.run("aaaaaaaaaaaa")
        self.assertTrue(single["ok"])
        self.assertFalse(single.get("all_apps", False))
        self.assertEqual(host.calls, 2)

        recheck = self.manager.run(recheck_failed=True)
        self.assertEqual(host.calls, 3)
        self.assertTrue(recheck["recheck_failed"])
        self.assertEqual(recheck["app_summary"]["total"], 1)
        self.assertEqual(recheck["app_summary"]["failed"], 1)
        self.assertEqual(
            recheck["lines"][8:],
            ["FAIL Old App: This app needs macOS 15.0 or newer. The connected Mac has macOS 14.5."],
        )
        self.assertNotIn("Good App", "\n".join(recheck["lines"]))

    def test_recheck_failed_apps_needs_a_prior_all_apps_report_and_valid_ids(self):
        self.runtime.host = FakeHost(result=CommandResult(0, probe_stdout(), ""))
        self.manager.run(APP_ID)
        with self.assertRaises(AppError) as caught:
            self.manager.run(recheck_failed=True)
        self.assertEqual(caught.exception.code, "no_all_apps_report")
        self.assertEqual(caught.exception.status, 409)

        with self.assertRaises(AppError) as caught:
            self.manager.run(app_ids=[])
        self.assertEqual(caught.exception.code, "bad_request")
        with self.assertRaises(AppError) as caught:
            self.manager.run(app_ids="abcdef012345")
        self.assertEqual(caught.exception.code, "bad_request")
        with self.assertRaises(AppError) as caught:
            self.manager.run(app_ids=["deadbeefcafe"])
        self.assertEqual(caught.exception.code, "app_not_found")
        self.assertEqual(caught.exception.status, 404)

        selected = self.manager.run(app_ids=[APP_ID])
        self.assertTrue(selected["recheck_failed"])
        self.assertEqual(selected["app_summary"]["total"], 1)
        self.assertEqual(selected["lines"][8:], ["PASS Test App: fits this Mac."])

    def test_all_apps_comparison_first_run_new_failure_fixed_and_both(self):
        def make_run(stamp, failures=(), passed=()):
            checks = [
                {
                    "id": f"app_{app_id}",
                    "app_id": app_id,
                    "name": name,
                    "label": name,
                    "ok": True,
                    "status": "pass",
                    "message": "fits this Mac.",
                }
                for app_id, name in passed
            ]
            return {
                "generated_at": stamp,
                "ok": not failures,
                "all_apps": True,
                "summary": {"passed": len(checks), "failed": len(failures)},
                "lines": [],
                "checks": checks,
                "app_summary": {
                    "total": len(passed) + len(failures),
                    "passed": len(passed),
                    "failed": len(failures),
                    "failures": [dict(item) for item in failures],
                },
            }

        before = self.manager.all_apps_comparison()
        self.assertFalse(before["has_previous"])
        self.assertEqual(before["lines"], [])
        self.assertEqual(before["new_failures"], [])
        self.assertEqual(before["fixed"], [])

        alpha_failed = {"id": "aaaaaaaaaaaa", "name": "Alpha", "reason": "Too old."}
        beta_failed = {"id": "bbbbbbbbbbbb", "name": "Beta", "reason": "Too big."}

        first = make_run("2026-01-01T00:01:00Z", failures=[alpha_failed], passed=[("bbbbbbbbbbbb", "Beta")])
        first_cmp = compare_all_apps_runs(first, None)
        self.assertFalse(first_cmp["has_previous"])
        self.assertEqual(first_cmp["latest_generated_at"], "2026-01-01T00:01:00Z")
        self.assertEqual(first_cmp["previous_generated_at"], "")
        self.assertEqual(first_cmp["lines"], [])

        previous_alpha = make_run("2026-01-01T00:01:00Z", failures=[alpha_failed], passed=[("bbbbbbbbbbbb", "Beta")])
        latest_new = make_run("2026-01-01T00:02:00Z", failures=[alpha_failed, beta_failed])
        new_cmp = compare_all_apps_runs(latest_new, previous_alpha)
        self.assertTrue(new_cmp["has_previous"])
        self.assertEqual(new_cmp["new_failures"], [{"id": "bbbbbbbbbbbb", "name": "Beta", "reason": "Too big."}])
        self.assertEqual(new_cmp["fixed"], [])
        self.assertEqual(new_cmp["lines"], ["New failure: Beta: Too big."])

        previous_both = make_run("2026-01-01T00:02:00Z", failures=[alpha_failed, beta_failed])
        latest_fixed = make_run("2026-01-01T00:03:00Z", failures=[alpha_failed], passed=[("bbbbbbbbbbbb", "Beta")])
        fixed_cmp = compare_all_apps_runs(latest_fixed, previous_both)
        self.assertTrue(fixed_cmp["has_previous"])
        self.assertEqual(fixed_cmp["new_failures"], [])
        self.assertEqual(fixed_cmp["fixed"], [{"id": "bbbbbbbbbbbb", "name": "Beta"}])
        self.assertEqual(fixed_cmp["lines"], ["Fixed: Beta"])

        latest_both = make_run("2026-01-01T00:04:00Z", failures=[beta_failed], passed=[("aaaaaaaaaaaa", "Alpha")])
        both_cmp = compare_all_apps_runs(latest_both, latest_fixed)
        self.assertTrue(both_cmp["has_previous"])
        self.assertEqual(both_cmp["new_failures"], [{"id": "bbbbbbbbbbbb", "name": "Beta", "reason": "Too big."}])
        self.assertEqual(both_cmp["fixed"], [{"id": "aaaaaaaaaaaa", "name": "Alpha"}])
        self.assertEqual(both_cmp["lines"], ["New failure: Beta: Too big.", "Fixed: Alpha"])

        unchanged_cmp = compare_all_apps_runs(latest_fixed, latest_fixed)
        self.assertTrue(unchanged_cmp["has_previous"])
        self.assertEqual(unchanged_cmp["lines"], [])

        summary_only_fixed = {
            "generated_at": "2026-01-01T00:05:00Z",
            "ok": True,
            "all_apps": True,
            "checks": [],
            "app_summary": {"total": 1, "passed": 1, "failed": 0, "failures": []},
        }
        summary_fixed_cmp = compare_all_apps_runs(summary_only_fixed, previous_alpha)
        self.assertEqual(summary_fixed_cmp["fixed"], [{"id": "aaaaaaaaaaaa", "name": "Alpha"}])
        self.assertEqual(summary_fixed_cmp["lines"], ["Fixed: Alpha"])

        summary_ambiguous = compare_all_apps_runs(summary_only_fixed, previous_both)
        self.assertEqual(summary_ambiguous["fixed"], [])
        self.assertEqual(summary_ambiguous["lines"], [])

        summary_only_failure = {
            "generated_at": "2026-01-01T00:05:00Z",
            "ok": False,
            "all_apps": True,
            "checks": [],
            "app_summary": {"total": 1, "passed": 0, "failed": 1, "failures": [beta_failed]},
        }
        summary_failure_cmp = compare_all_apps_runs(summary_only_failure, previous_alpha)
        self.assertEqual(summary_failure_cmp["new_failures"], [{"id": "bbbbbbbbbbbb", "name": "Beta", "reason": "Too big."}])
        self.assertEqual(summary_failure_cmp["fixed"], [])
        self.assertEqual(summary_failure_cmp["lines"], ["New failure: Beta: Too big."])

    def test_all_apps_history_keeps_last_three_newest_first_and_backfills(self):
        self.library.records = {
            APP_ID: {
                "id": APP_ID,
                "name": "Test App",
                "min_macos": "13.0",
                "architectures": ["arm64"],
                "size_bytes": 10 * 1024 * 1024,
            },
        }
        self.runtime.host = FakeHost(result=CommandResult(0, probe_stdout(), ""))
        stamps = [f"2026-01-01T00:0{index}:00Z" for index in range(1, 7)]
        with mock.patch("macrunner.preflight.now_iso", side_effect=stamps):
            first = self.manager.run(all_apps=True)
            self.manager.run(APP_ID)
            second = self.manager.run(all_apps=True)
            third = self.manager.run(all_apps=True)
            fourth = self.manager.run(all_apps=True)
            self.manager.run(APP_ID)

        stored = json.loads(self.manager.all_apps_history_path.read_text(encoding="utf-8"))
        self.assertEqual(len(stored), 3)
        self.assertEqual(
            [item["generated_at"] for item in stored],
            [fourth["generated_at"], third["generated_at"], second["generated_at"]],
        )
        self.assertTrue(all(item["all_apps"] for item in stored))
        self.assertNotIn(first["generated_at"], [item["generated_at"] for item in stored])
        self.assertEqual(
            [item["generated_at"] for item in self.manager.all_apps_history()],
            [fourth["generated_at"], third["generated_at"], second["generated_at"]],
        )
        self.assertEqual(
            [item["generated_at"] for item in self.manager.history()],
            list(reversed(stamps[1:])),
        )

        self.manager.all_apps_history_path.unlink()
        self.assertEqual(
            [item["generated_at"] for item in self.manager.all_apps_history()],
            [fourth["generated_at"], third["generated_at"], second["generated_at"]],
        )
        self.manager.all_apps_history_path.write_text("{}", encoding="utf-8")
        self.assertEqual(
            [item["generated_at"] for item in self.manager.all_apps_history()],
            [fourth["generated_at"], third["generated_at"], second["generated_at"]],
        )
        self.manager.all_apps_history_path.write_text(
            json.dumps([stored[2]]), encoding="utf-8"
        )
        self.assertEqual(
            [item["generated_at"] for item in self.manager.all_apps_history()],
            [fourth["generated_at"], third["generated_at"], second["generated_at"]],
        )

    def test_all_apps_requires_a_mac_target_and_counts_apps_unchecked_when_offline(self):
        self.library.records = {
            "aaaaaaaaaaaa": {
                "id": "aaaaaaaaaaaa",
                "name": "Alpha",
                "min_macos": "13.0",
                "architectures": ["arm64"],
                "size_bytes": 10 * 1024 * 1024,
            }
        }
        self.runtime.host = FakeHost(result=CommandResult(0, probe_stdout(), ""))
        self.socket.side_effect = OSError("offline")
        result = self.manager.run(all_apps=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["app_summary"]["total"], 1)
        self.assertEqual(result["app_summary"]["passed"], 0)
        self.assertEqual(result["app_summary"]["failed"], 1)
        self.assertEqual(
            result["lines"][-1],
            "FAIL Alpha: The Mac could not be checked, so this app did not run.",
        )
        self.assertIn("- Failed apps:\n  - Alpha: The Mac could not be checked, so this app did not run.", result["report"])

    def test_history_keeps_last_five_newest_first(self):
        host = FakeHost(result=CommandResult(0, probe_stdout(), ""))
        self.runtime.host = host
        stamps = [f"2026-01-01T00:0{index}:00Z" for index in range(1, 7)]
        with mock.patch("macrunner.preflight.now_iso", side_effect=stamps):
            results = [self.manager.run(None) for _ in range(6)]

        history = self.manager.history()
        self.assertEqual([item["generated_at"] for item in history], list(reversed(stamps[1:])))
        self.assertEqual(history[0], results[-1])
        self.assertNotIn(stamps[0], [item["generated_at"] for item in history])
        self.assertEqual(history[0]["report"], results[-1]["report"])
        self.assertEqual(history[0]["report"].splitlines()[2], f"- Date: {stamps[5]}")
        saved = json.loads((self.data_dir / "preflight_history.json").read_text(encoding="utf-8"))
        self.assertEqual(saved, history)
        self.assertEqual(self.manager.last_result(), results[-1])

    def test_history_backfills_the_latest_result_when_no_history_file_exists(self):
        host = FakeHost(result=CommandResult(0, probe_stdout(), ""))
        result = self._run(host, None)
        (self.data_dir / "preflight_history.json").unlink()
        history = self.manager.history()
        self.assertEqual(history, [result])

    def test_report_text_lists_failed_checks_for_verification(self):
        host = FakeHost(result=CommandResult(0, probe_stdout(pbcopy="missing", pbpaste="missing"), ""))
        result = self._run(host, None)

        self.assertFalse(result["ok"])
        self.assertEqual(result["summary"], {"passed": 6, "failed": 2})
        report = result["report"]
        self.assertIn(f"- Target: remote tester@{HOST}:22", report)
        self.assertIn("- Result: FAIL (6 passed, 2 failed)", report)
        self.assertIn(f"- [x] PASS Host reachable: {HOST}:22 answered.", report)
        self.assertIn("- [ ] FAIL Clipboard copy (pbcopy): pbcopy is not available on the Mac.", report)
        self.assertIn("- [ ] FAIL Clipboard paste (pbpaste): pbpaste is not available on the Mac.", report)
        self.assertNotIn("- [x] FAIL", report)
        self.assertNotIn("- [ ] PASS", report)
        self.assertEqual(sum(1 for line in report.splitlines() if line.startswith("- [")), 8)
        self.assertTrue(report.endswith("\n"))

    def test_last_result_backfills_report_for_an_old_saved_result(self):
        old_result = {
            "generated_at": "2026-01-01T00:00:00Z",
            "ok": False,
            "summary": {"passed": 0, "failed": 1},
            "lines": ["FAIL Host reachable: Could not reach the Mac."],
            "checks": [
                {
                    "id": "host_reachable",
                    "label": "Host reachable",
                    "ok": False,
                    "status": "fail",
                    "message": "Could not reach the Mac.",
                    "line": "FAIL Host reachable: Could not reach the Mac.",
                }
            ],
            "target": {"mode": "remote", "host": HOST, "port": 22, "user": "tester"},
        }
        (self.data_dir / "preflight.json").write_text(json.dumps(old_result), encoding="utf-8")
        loaded = self.manager.last_result()
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded["checks"], old_result["checks"])
        self.assertIn("## MacRunner readiness report", loaded["report"])
        self.assertIn(f"- Target: remote tester@{HOST}:22", loaded["report"])
        self.assertIn("- Result: FAIL (0 passed, 1 failed)", loaded["report"])
        self.assertIn("- [ ] FAIL Host reachable: Could not reach the Mac.", loaded["report"])
        self.assertEqual(self.manager.history(), [loaded])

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
                "PASS Clipboard copy (pbcopy): pbcopy is available over SSH.",
                "PASS Clipboard paste (pbpaste): pbpaste read the Mac clipboard over SSH.",
            ],
        )
        self.assertNotIn("$HOME/Applications/MacRunner/", host.script)

    def test_unreachable_host_reports_clear_reason_and_skips_other_checks(self):
        self.socket.side_effect = ConnectionRefusedError(111, "Connection refused")
        result = self._run(FakeHost(), None)

        self.assertFalse(result["ok"])
        self.assertEqual(result["summary"], {"passed": 0, "failed": 8})
        self.assertEqual(len(result["lines"]), 8)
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
        self.assertEqual(len(result["lines"]), 8)

    def test_ssh_login_failure_propagates_reason_and_skips_remote_checks(self):
        host = FakeHost(result=CommandResult(255, "", "Permission denied (publickey)."))
        result = self._run(host, None)

        self.assertFalse(result["ok"])
        self.assertEqual(result["summary"], {"passed": 1, "failed": 7})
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
        self.assertEqual(result["summary"], {"passed": 4, "failed": 4})
        self.assertEqual(
            result["lines"][2],
            "FAIL macOS version: This app needs macOS 13.0 or newer. The connected Mac has macOS 12.0.",
        )
        self.assertEqual(
            result["lines"][3],
            "FAIL Free disk space: This app needs 50.0 MB free. The Mac has 10.0 MB free.",
        )
        self.assertEqual(
            result["lines"][4],
            "FAIL CPU type: This app is built for Apple Silicon only. The connected Mac has an Intel CPU.",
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

    def test_clipboard_checks_report_missing_and_failing_tools(self):
        cases = (
            (
                "missing",
                "fail",
                "FAIL Clipboard copy (pbcopy): pbcopy is not available on the Mac.",
                "FAIL Clipboard paste (pbpaste): pbpaste is available, but it could not read the Mac clipboard. Check that the Mac has an active user session.",
            ),
            (
                "ok",
                "missing",
                "PASS Clipboard copy (pbcopy): pbcopy is available over SSH.",
                "FAIL Clipboard paste (pbpaste): pbpaste is not available on the Mac.",
            ),
        )
        for pbcopy, pbpaste, copy_line, paste_line in cases:
            with self.subTest(pbcopy=pbcopy, pbpaste=pbpaste):
                host = FakeHost(result=CommandResult(0, probe_stdout(pbcopy=pbcopy, pbpaste=pbpaste), ""))
                result = self._run(host, None)
                self.assertFalse(result["ok"])
                self.assertEqual(result["lines"][-2], copy_line)
                self.assertEqual(result["lines"][-1], paste_line)
        host = FakeHost(result=CommandResult(0, probe_stdout(pbcopy="missing", pbpaste="fail"), ""))
        result = self._run(host, None)
        self.assertEqual(result["summary"], {"passed": 6, "failed": 2})

    @unittest.skipUnless(os.name == "posix" and shutil.which("sh"), "POSIX shell is not available.")
    def test_probe_script_reports_clipboard_tool_state(self):
        script = PreflightManager._probe_script("")
        shell = shutil.which("sh") or "/bin/sh"
        bin_dir = self.root / "bin"
        bin_dir.mkdir()

        def run_probe() -> dict[str, str]:
            env = {"PATH": str(bin_dir), "HOME": str(self.root)}
            proc = subprocess.run(
                [shell, "-s"],
                input=script.encode("utf-8"),
                capture_output=True,
                env=env,
                timeout=10,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr.decode("utf-8", "replace"))
            return PreflightManager._parse_probe(proc.stdout.decode("utf-8", "replace")) or {}

        def write_tool(name: str, body: str) -> None:
            path = bin_dir / name
            path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
            path.chmod(0o755)

        write_tool("pbcopy", "exit 0")
        write_tool("pbpaste", "exit 0")
        both = run_probe()
        self.assertEqual((both.get("PBCOPY"), both.get("PBPASTE")), ("ok", "ok"))

        write_tool("pbpaste", "exit 1")
        failed = run_probe()
        self.assertEqual((failed.get("PBCOPY"), failed.get("PBPASTE")), ("ok", "fail"))

        bin_dir.rename(self.root / "bin-unused")
        bin_dir.mkdir()
        missing = run_probe()
        self.assertEqual((missing.get("PBCOPY"), missing.get("PBPASTE")), ("missing", "missing"))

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
        self.assertIn("PASS Clipboard copy (pbcopy): pbcopy is available over SSH.\n", output)
        self.assertIn("PASS Clipboard paste (pbpaste): pbpaste read the Mac clipboard over SSH.\n", output)
        self.assertIn("8 checks passed, 0 failed.\n", output)

        self.runtime.host = FakeHost(result=CommandResult(255, "", "Permission denied (publickey)."))
        out = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=context), redirect_stdout(out):
            code = cli.main(["preflight", "--json"])
        self.assertEqual(code, 1)
        payload = json.loads(out.getvalue())
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["summary"]["failed"], 7)
        self.assertTrue(payload["lines"][1].startswith("FAIL SSH login:"))

    def test_cli_preflight_all_prints_app_lines_total_and_app_summary(self):
        parser = cli.build_parser()
        parsed = parser.parse_args(["preflight", "--all"])
        self.assertEqual(parsed.func.__name__, "cmd_preflight")
        self.assertTrue(parsed.all)

        self.runtime.host = FakeHost(result=CommandResult(0, probe_stdout(), ""))
        context = FakeContext(self.library, self.manager)
        out = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=context), redirect_stdout(out):
            code = cli.main(["preflight", "--all"])
        self.assertEqual(code, 0)
        output = out.getvalue()
        self.assertIn("PASS Test App: fits this Mac.\n", output)
        self.assertIn("9 checks passed, 0 failed.\n", output)
        self.assertIn("Apps: 1 checked, 1 passed, 0 failed.\n", output)

    def test_cli_preflight_recheck_failed_runs_only_failed_apps_and_exits_zero_when_they_pass(self):
        parser = cli.build_parser()
        parsed = parser.parse_args(["preflight", "--recheck-failed"])
        self.assertEqual(parsed.func.__name__, "cmd_preflight")
        self.assertTrue(parsed.recheck_failed)

        self.library.records = {
            APP_ID: {
                "id": APP_ID,
                "name": "Good App",
                "min_macos": "13.0",
                "architectures": ["arm64"],
                "size_bytes": 10 * 1024 * 1024,
            },
            "bbbbbbbbbbbb": {
                "id": "bbbbbbbbbbbb",
                "name": "Old App",
                "min_macos": "15.0",
                "architectures": ["arm64"],
                "size_bytes": 10 * 1024 * 1024,
            },
        }
        host = FakeHost(result=CommandResult(0, probe_stdout(), ""))
        self.runtime.host = host
        first = self.manager.run(all_apps=True)
        self.assertFalse(first["ok"])
        self.assertEqual([item["name"] for item in first["app_summary"]["failures"]], ["Old App"])
        self.assertEqual(host.calls, 1)

        self.library.records["bbbbbbbbbbbb"]["min_macos"] = "13.0"
        context = FakeContext(self.library, self.manager)
        out = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=context), redirect_stdout(out):
            code = cli.main(["preflight", "--recheck-failed"])
        self.assertEqual(code, 0)
        self.assertTrue(context.closed)
        self.assertEqual(host.calls, 2)
        output = out.getvalue()
        self.assertIn("PASS Old App: fits this Mac.\n", output)
        self.assertNotIn("Good App", output)
        self.assertIn("9 checks passed, 0 failed.\n", output)
        self.assertIn("Apps: 1 checked, 1 passed, 0 failed.\n", output)
        self.assertEqual(
            self.manager.last_result()["lines"][-1],
            "PASS Old App: fits this Mac.",
        )
        self.assertTrue(self.manager.last_result()["recheck_failed"])

    def test_cli_preflight_recheck_failed_uses_last_all_apps_run_after_single_check(self):
        self.library.records = {
            APP_ID: {
                "id": APP_ID,
                "name": "Good App",
                "min_macos": "13.0",
                "architectures": ["arm64"],
                "size_bytes": 10 * 1024 * 1024,
            },
            "bbbbbbbbbbbb": {
                "id": "bbbbbbbbbbbb",
                "name": "Old App",
                "min_macos": "15.0",
                "architectures": ["arm64"],
                "size_bytes": 10 * 1024 * 1024,
            },
        }
        host = FakeHost(result=CommandResult(0, probe_stdout(), ""))
        self.runtime.host = host
        first = self.manager.run(all_apps=True)
        self.assertEqual([item["name"] for item in first["app_summary"]["failures"]], ["Old App"])
        single = self.manager.run(APP_ID)
        self.assertTrue(single["ok"])
        self.assertFalse(single.get("all_apps", False))
        self.assertEqual(host.calls, 2)

        self.library.records["bbbbbbbbbbbb"]["min_macos"] = "13.0"
        context = FakeContext(self.library, self.manager)
        out = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=context), redirect_stdout(out):
            code = cli.main(["preflight", "--recheck-failed"])
        self.assertEqual(code, 0)
        self.assertEqual(host.calls, 3)
        output = out.getvalue()
        self.assertIn("PASS Old App: fits this Mac.\n", output)
        self.assertNotIn("Good App", output)
        self.assertIn("Apps: 1 checked, 1 passed, 0 failed.\n", output)
        self.assertTrue(self.manager.last_result()["recheck_failed"])

    def test_cli_preflight_recheck_failed_exits_one_when_an_app_still_fails(self):
        self.library.records = {
            APP_ID: {
                "id": APP_ID,
                "name": "Good App",
                "min_macos": "13.0",
                "architectures": ["arm64"],
                "size_bytes": 10 * 1024 * 1024,
            },
            "bbbbbbbbbbbb": {
                "id": "bbbbbbbbbbbb",
                "name": "Old App",
                "min_macos": "15.0",
                "architectures": ["arm64"],
                "size_bytes": 10 * 1024 * 1024,
            },
            "cccccccccccc": {
                "id": "cccccccccccc",
                "name": "Big App",
                "min_macos": "13.0",
                "architectures": ["arm64"],
                "size_bytes": 500 * 1024 * 1024,
            },
        }
        host = FakeHost(result=CommandResult(0, probe_stdout(), ""))
        self.runtime.host = host
        first = self.manager.run(all_apps=True)
        self.assertEqual(
            [item["name"] for item in first["app_summary"]["failures"]],
            ["Big App", "Old App"],
        )
        self.assertEqual(host.calls, 1)

        self.library.records["cccccccccccc"]["size_bytes"] = 10 * 1024 * 1024
        context = FakeContext(self.library, self.manager)
        out = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=context), redirect_stdout(out):
            code = cli.main(["preflight", "--recheck-failed"])
        self.assertEqual(code, 1)
        self.assertEqual(host.calls, 2)
        output = out.getvalue()
        self.assertIn("PASS Big App: fits this Mac.\n", output)
        self.assertIn(
            "FAIL Old App: This app needs macOS 15.0 or newer. The connected Mac has macOS 14.5.\n",
            output,
        )
        self.assertNotIn("Good App", output)
        self.assertIn("9 checks passed, 1 failed.\n", output)
        self.assertIn("Apps: 2 checked, 1 passed, 1 failed.\n", output)
        self.assertFalse(self.manager.last_result()["ok"])

    def test_cli_preflight_recheck_failed_needs_a_last_all_apps_run_and_rejects_conflicts(self):
        self.runtime.host = FakeHost(result=CommandResult(0, probe_stdout(), ""))
        context = FakeContext(self.library, self.manager)
        err = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=context), mock.patch("sys.stderr", err):
            code = cli.main(["preflight", "--recheck-failed"])
        self.assertEqual(code, 1)
        self.assertIn("Run Check all apps first, then recheck failed apps.", err.getvalue())
        self.assertTrue(context.closed)

        for argv in (
            ["preflight", "--all", "--recheck-failed"],
            ["preflight", APP_ID, "--recheck-failed"],
        ):
            with self.subTest(argv=argv):
                err = io.StringIO()
                with mock.patch("macrunner.cli._context", return_value=context), mock.patch("sys.stderr", err):
                    code = cli.main(argv)
                self.assertEqual(code, 1)
                self.assertIn("Choose one app, --all, or --recheck-failed.", err.getvalue())
                self.assertTrue(context.closed)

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
