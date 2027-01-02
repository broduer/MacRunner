"""Tests for the redacted support bundle."""

import io
import json
import re
import tempfile
import threading
import unittest
import zipfile
from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from macrunner import cli
from macrunner.clipboard import (
    last_clipboard_status,
    record_clipboard_panel_status,
    record_clipboard_status,
    render_clipboard_panel,
)
from macrunner.preflight import compare_all_apps_runs
from macrunner.server import AppContext
from macrunner.support import (
    EMPTY_LOG_TEXT,
    build_setup_log,
    build_support_bundle,
    redact_job_text,
    redact_text,
    support_bundle_entries,
    trim_log_text,
)

TEST_OSK = "TEST-OSK-" + "A" * 55


class SupportRedactionTests(unittest.TestCase):
    def test_redact_text_hides_all_secret_forms(self):
        password = 'Proxy "p@ss" \\ secret'
        escaped_password = json.dumps(password)[1:-1]
        access_key = "ACCESS-KEY-1234567890"
        source = (
            f"qemu -device isa-applesmc,osk={TEST_OSK}\n"
            f"raw osk {TEST_OSK}\n"
            f"proxy={password}\n"
            f"proxy-json={escaped_password}\n"
            f"link=https://example.test/app?key={access_key}&part=2\n"
            "-----BEGIN OPENSSH PRIVATE KEY-----\n"
            "PRIVATE-KEY-BODY\n"
            "-----END OPENSSH PRIVATE KEY-----\n"
            f"header={access_key}\n"
            "visible line\n"
        )
        config = {
            "runtime": {"qemu": {"osk": TEST_OSK}},
            "network": {"proxy_password": password},
        }
        cleaned = redact_text(source, config=config, extra_secrets=(access_key,))
        for secret in (TEST_OSK, password, escaped_password, access_key, "PRIVATE-KEY-BODY"):
            self.assertNotIn(secret, cleaned)
        self.assertIn("osk=***", cleaned)
        self.assertIn("?key=***&part=2", cleaned)
        self.assertIn("[private key hidden]", cleaned)
        self.assertIn("visible line", cleaned)
        self.assertIn("header=***", cleaned)

    def test_redact_text_hides_short_configured_secrets(self):
        config = {"network": {"proxy_password": "pw"}}
        cleaned = redact_text("proxy pw and pw again", config=config)
        self.assertNotIn("pw", cleaned)
        self.assertEqual(cleaned, "proxy *** and *** again")

    def test_redact_job_text_hides_auth_prefixed_secrets_and_absolute_paths(self):
        source = (
            "Authorization: Bearer SECRET-LEAK-1\n"
            "Authorization: Basic U0VDUkVULUxFQUstMg==\n"
            "access_token=SECRET-LEAK-2 refresh_token=SECRET-LEAK-3 client_secret=SECRET-LEAK-4\n"
            "C:/Users/Alice/Secret.dmg and C:\\Users\\Alice\\My Folder\\Secret.dmg\n"
            "and /tmp/My Folder/Secret.dmg, done\n"
            "Remote /Applications/MacRunner and ~/.ssh/authorized_keys stay visible\n"
            "https://example.test/api/route stays visible\n"
        )
        cleaned = redact_job_text(source)
        for secret in (
            "SECRET-LEAK-1",
            "SECRET-LEAK-2",
            "SECRET-LEAK-3",
            "SECRET-LEAK-4",
            "U0VDUkVULUxFQUstMg==",
            "C:/Users/Alice/Secret.dmg",
            "C:\\Users\\Alice\\My Folder\\Secret.dmg",
            "/tmp/My Folder/Secret.dmg",
        ):
            self.assertNotIn(secret, cleaned)
        self.assertIn("Authorization: ***", cleaned)
        self.assertIn("access_token=***", cleaned)
        self.assertIn("refresh_token=***", cleaned)
        self.assertIn("client_secret=***", cleaned)
        self.assertIn("[local path]", cleaned)
        self.assertIn("Remote /Applications/MacRunner and ~/.ssh/authorized_keys stay visible", cleaned)
        self.assertIn("https://example.test/api/route stays visible", cleaned)

    def test_redact_job_value_masks_prefixed_and_camel_case_secret_keys(self):
        from macrunner.support import redact_job_value

        cleaned = redact_job_value(
            {
                "access_token": "LEAK-1",
                "clientSecret": "LEAK-2",
                "session_id": "LEAK-3",
                "log_id": "0123456789abcdef",
                "nested": [{"proxy_password": "LEAK-4", "note": "safe"}],
            }
        )
        self.assertEqual(cleaned["access_token"], "***")
        self.assertEqual(cleaned["clientSecret"], "***")
        self.assertEqual(cleaned["session_id"], "***")
        self.assertEqual(cleaned["log_id"], "0123456789abcdef")
        self.assertEqual(cleaned["nested"][0]["proxy_password"], "***")
        self.assertEqual(cleaned["nested"][0]["note"], "safe")

    def test_trim_log_text_keeps_the_newest_lines(self):
        source = "OLD-MARKER\n" + ("x" * 80) + "\nNEW-MARKER\n"
        trimmed = trim_log_text(source, max_bytes=40)
        self.assertNotIn("OLD-MARKER", trimmed)
        self.assertIn("NEW-MARKER", trimmed)
        self.assertTrue(trimmed.startswith("[Earlier log output was omitted.]\n"))

    def test_build_setup_log_includes_state_steps_and_logs(self):
        diagnostics = {
            "vm_setup": {
                "status": "error",
                "macos_label": "macOS Sonoma",
                "disk_gb": 80,
                "message": "Setup stopped.",
                "error": {"code": "download_failed", "message": "Download failed.", "detail": "HTTP 503"},
                "steps": [{"id": "download", "status": "error", "message": "Download failed."}],
                "logs": ["10:00:00 SETUP-MARKER"],
            }
        }
        text = build_setup_log(diagnostics)
        self.assertIn("Status: error", text)
        self.assertIn("macOS: macOS Sonoma", text)
        self.assertIn("Error: download_failed: Download failed.", text)
        self.assertIn("download [error]: Download failed.", text)
        self.assertIn("SETUP-MARKER", text)
        self.assertIn(EMPTY_LOG_TEXT.strip(), build_setup_log({"vm_setup": {}}))


class SupportBundleTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.data_dir = self.root / "data"
        self.context = AppContext(self.data_dir)
        self.osk = TEST_OSK
        self.password = 'Proxy "p@ss" \\ secret'
        self.access_key = "ACCESS-KEY-1234567890"
        self.context.config_store.update(
            {
                "runtime": {
                    "qemu": {
                        "osk": self.osk,
                        "extra_args": f"-device isa-applesmc,osk={self.osk}",
                    }
                },
                "network": {
                    "proxy_url": "http://127.0.0.1:8080",
                    "proxy_username": "tester",
                    "proxy_password": self.password,
                },
            }
        )

    def tearDown(self):
        try:
            self.context.close()
        finally:
            self._tmp.cleanup()

    def _seed_logs(self):
        self.context.provisioner._log(
            f"SETUP-MARKER osk={self.osk} password={self.password} key={self.access_key}"
        )
        qemu_log = self.data_dir / "logs" / "qemu.log"
        qemu_log.parent.mkdir(parents=True, exist_ok=True)
        qemu_log.write_text(
            "VM-MARKER\n"
            f"qemu -device isa-applesmc,osk={self.osk}\n"
            f"proxy={self.password} json={json.dumps(self.password)[1:-1]}\n"
            f"https://example.test/install?key={self.access_key}&x=1\n"
            "-----BEGIN PRIVATE KEY-----\n"
            "PRIVATE-KEY-BODY\n"
            "-----END PRIVATE KEY-----\n",
            encoding="utf-8",
        )
        self.context.runtime._write_launch_log(
            f"LAUNCH-MARKER osk={self.osk} key={self.access_key} password={self.password}"
        )
        for index in range(12):
            log_id = self.context.install_logs.start(source_name=f"Install {index:02d}.dmg", kind="dmg")
            self.context.install_logs.append(
                log_id,
                f"INSTALL-MARKER-{index:02d} osk={self.osk} password={self.password}",
            )
            self.context.install_logs.finish(log_id, status="done")

    def test_support_bundle_hides_secrets_and_includes_recent_install_logs(self):
        self._seed_logs()
        raw, filename = self.context.support_bundle(extra_secrets=(self.access_key,))
        self.assertRegex(filename, r"^macrunner-support-\d{8}-\d{6}\.zip$")
        for secret in (
            self.osk,
            self.password,
            json.dumps(self.password)[1:-1],
            self.access_key,
            "PRIVATE-KEY-BODY",
        ):
            self.assertNotIn(secret.encode("utf-8"), raw)

        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            self.assertIsNone(archive.testzip())
            names = set(archive.namelist())
            self.assertIn("README.txt", names)
            self.assertIn("diagnostics.json", names)
            self.assertIn("preflight.json", names)
            self.assertIn("logs/setup.log", names)
            self.assertIn("logs/vm.log", names)
            self.assertIn("logs/launch.log", names)
            install_names = sorted(name for name in names if name.startswith("logs/installs/"))
            self.assertEqual(len(install_names), 10)
            self.assertTrue(all(name.endswith(".log") for name in install_names))
            combined = "\n".join(archive.read(name).decode("utf-8") for name in names)
            diagnostics = json.loads(archive.read("diagnostics.json").decode("utf-8"))
            setup_text = archive.read("logs/setup.log").decode("utf-8")
            vm_text = archive.read("logs/vm.log").decode("utf-8")
            launch_text = archive.read("logs/launch.log").decode("utf-8")
            install_text = "\n".join(archive.read(name).decode("utf-8") for name in install_names)

        self.assertIn("SETUP-MARKER", setup_text)
        self.assertIn("VM-MARKER", vm_text)
        self.assertIn("osk=***", vm_text)
        self.assertIn("[private key hidden]", vm_text)
        self.assertIn("LAUNCH-MARKER", launch_text)
        self.assertIn("INSTALL-MARKER-11", install_text)
        self.assertIn("INSTALL-MARKER-02", install_text)
        self.assertNotIn("INSTALL-MARKER-00", install_text)
        self.assertNotIn("INSTALL-MARKER-01", install_text)
        self.assertTrue(diagnostics["redacted"])
        self.assertIn("access key", diagnostics["note"])
        self.assertEqual(diagnostics["settings"]["runtime"]["qemu"]["osk"], "")
        self.assertEqual(diagnostics["settings"]["network"]["proxy_password"], "")
        self.assertIn("osk=***", diagnostics["qemu_command"])
        self.assertNotIn("PRIVATE-KEY-BODY", combined)

    def test_support_bundle_hides_unkeyed_config_secrets_in_logs(self):
        secret = "SUPPORT-PLAIN-OPAQUE-7788"
        config_path = self.data_dir / "config.json"
        raw_config = json.loads(config_path.read_text(encoding="utf-8")) if config_path.exists() else {}
        raw_config["secrets"] = {"opaque_identifier": secret}
        config_path.write_text(json.dumps(raw_config), encoding="utf-8")
        self.context.runtime._write_launch_log(f"LAUNCH-MARKER {secret}")
        log_id = self.context.install_logs.start(source_name=f"Install {secret}.dmg", kind="dmg")
        self.context.install_logs.append(log_id, f"INSTALL-MARKER {secret}")
        self.context.install_logs.finish(log_id, status="done")
        job = self.context.install_jobs.start_external_job(
            name=f"App {secret}", cancel_event=threading.Event(), log_id=log_id
        )
        self.context.install_jobs.update_external_job(job["id"], step=f"Step {secret}", message=f"Done {secret}")
        self.context.install_jobs.finish_external_job(
            job["id"], status="done", message=f"Done {secret}", log_id=log_id
        )

        raw, _filename = self.context.support_bundle(extra_secrets=(self.access_key,))
        self.assertNotIn(secret.encode("utf-8"), raw)
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            launch_text = archive.read("logs/launch.log").decode("utf-8")
            install_text = "\n".join(
                archive.read(name).decode("utf-8")
                for name in archive.namelist()
                if name.startswith("logs/installs/")
            )
            jobs_text = archive.read("jobs.json").decode("utf-8")
        self.assertIn("LAUNCH-MARKER", launch_text)
        self.assertIn("INSTALL-MARKER", install_text)
        self.assertIn("***", launch_text)
        self.assertIn("***", install_text)
        self.assertIn("***", jobs_text)

    def test_cli_support_bundle_writes_one_zip_file(self):
        self._seed_logs()
        parser = cli.build_parser()
        parsed = parser.parse_args(["support-bundle", "-o", "bundle.zip"])
        self.assertEqual(parsed.func.__name__, "cmd_support_bundle")
        self.assertEqual(parsed.output, "bundle.zip")
        self.assertIn("support-bundle", cli.COMMANDS)

        target = self.root / "exports" / "support.zip"
        out = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=self.context), redirect_stdout(out):
            code = cli.main(["support-bundle", "-o", str(target)])
        self.assertEqual(code, 0)
        self.assertTrue(target.is_file())
        self.assertIn("Saved support bundle", out.getvalue())
        self.assertIn(str(target), out.getvalue())
        with zipfile.ZipFile(target) as archive:
            self.assertIn("logs/setup.log", archive.namelist())
            self.assertIn("logs/vm.log", archive.namelist())
            self.assertIn("logs/launch.log", archive.namelist())

    def test_cli_support_bundle_hides_saved_server_key_and_supports_stdout(self):
        saved_key = "SAVED-ACCESS-KEY-1234567890"
        (self.data_dir / "server_state.json").write_text(
            json.dumps({"pid": 123, "port": 3000, "access_key": saved_key}),
            encoding="utf-8",
        )
        self.context.runtime._write_launch_log(f"LAUNCH-TOKEN={saved_key} osk={self.osk}")

        target = self.root / "cli-support.zip"
        with mock.patch("macrunner.cli._context", return_value=self.context), redirect_stdout(io.StringIO()):
            code = cli.main(["support-bundle", "-o", str(target)])
        self.assertEqual(code, 0)
        raw = target.read_bytes()
        self.assertNotIn(saved_key.encode("utf-8"), raw)
        self.assertNotIn(self.osk.encode("utf-8"), raw)
        with zipfile.ZipFile(target) as archive:
            launch_text = archive.read("logs/launch.log").decode("utf-8")
        self.assertIn("LAUNCH-TOKEN=***", launch_text)
        self.assertIn("osk=***", launch_text)

        binary = io.BytesIO()
        with mock.patch("macrunner.cli._context", return_value=self.context), mock.patch(
            "sys.stdout", SimpleNamespace(buffer=binary)
        ):
            code = cli.main(["support-bundle", "-o", "-"])
        self.assertEqual(code, 0)
        with zipfile.ZipFile(io.BytesIO(binary.getvalue())) as archive:
            names = set(archive.namelist())
            self.assertIn("logs/launch.log", names)
            self.assertNotIn(saved_key.encode("utf-8"), binary.getvalue())

    def test_support_bundle_includes_history_clipboard_status_and_full_manifest(self):
        history = [
            {
                "generated_at": "2026-12-24T02:00:00Z",
                "ok": False,
                "summary": {"passed": 8, "failed": 3},
                "lines": [],
                "checks": [],
                "target": {"mode": "remote", "host": "mac.example.test", "port": 22, "user": "tester"},
                "all_apps": True,
                "app_summary": {"total": 3, "passed": 0, "failed": 3, "failures": []},
            },
            {
                "generated_at": "2026-12-24T01:00:00Z",
                "ok": True,
                "summary": {"passed": 8, "failed": 0},
                "lines": [],
                "checks": [],
                "target": {"mode": "remote", "host": "mac.example.test", "port": 22, "user": "tester"},
            },
        ]
        (self.data_dir / "preflight_history.json").write_text(json.dumps(history), encoding="utf-8")
        record_clipboard_status(
            self.data_dir,
            action="read",
            ok=False,
            error="Could not read the clipboard from the Mac. SSH went away.",
        )

        raw, _filename = self.context.support_bundle(extra_secrets=(self.access_key,))
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            names = archive.namelist()
            manifest_bytes = archive.read("manifest.json")
            manifest = json.loads(manifest_bytes.decode("utf-8"))
            archive_files = [
                {"path": info.filename, "size_bytes": int(info.file_size)}
                for info in archive.infolist()
            ]
            saved_history = json.loads(archive.read("preflight_history.json").decode("utf-8"))
            saved_all_apps = json.loads(archive.read("all_apps_history.json").decode("utf-8"))
            saved_comparison = json.loads(archive.read("all_apps_comparison.json").decode("utf-8"))
            saved_clipboard = json.loads(archive.read("clipboard_status.json").decode("utf-8"))

        for path in (
            "README.txt",
            "manifest.json",
            "diagnostics.json",
            "preflight.json",
            "preflight_history.json",
            "all_apps_history.json",
            "all_apps_comparison.json",
            "clipboard_status.json",
            "logs/setup.log",
            "logs/vm.log",
            "logs/launch.log",
        ):
            self.assertIn(path, names)
        self.assertEqual(manifest["file_count"], len(names))
        self.assertEqual(
            [
                {
                    key: value
                    for key, value in item.items()
                    if key not in (
                        "entry_count",
                        "has_previous",
                        "new_failure_count",
                        "fixed_count",
                        "install_count",
                        "launch_count",
                        "queue_count",
                        "transfer_count",
                    )
                }
                for item in manifest["files"]
            ],
            archive_files,
        )
        self.assertEqual([item["path"] for item in manifest["files"]], names)
        self.assertEqual(manifest["files"][1], {"path": "manifest.json", "size_bytes": len(manifest_bytes)})
        all_apps_manifest = next(item for item in manifest["files"] if item["path"] == "all_apps_history.json")
        self.assertEqual(all_apps_manifest["entry_count"], 1)
        comparison_manifest = next(item for item in manifest["files"] if item["path"] == "all_apps_comparison.json")
        self.assertFalse(comparison_manifest["has_previous"])
        self.assertEqual(comparison_manifest["new_failure_count"], 0)
        self.assertEqual(comparison_manifest["fixed_count"], 0)
        self.assertFalse(saved_comparison["has_previous"])
        self.assertEqual(saved_comparison["lines"], [])
        self.assertEqual(len(saved_all_apps), 1)
        self.assertEqual(saved_all_apps[0]["label"], "All apps")
        self.assertTrue(manifest["generated_at"])
        self.assertEqual(
            support_bundle_entries(raw),
            [{"path": info["path"], "size_bytes": info["size_bytes"]} for info in manifest["files"]],
        )
        self.assertEqual([item["generated_at"] for item in saved_history], [
            "2026-12-24T02:00:00Z",
            "2026-12-24T01:00:00Z",
        ])
        self.assertEqual(saved_history[0]["app_summary"]["failed"], 3)
        self.assertIn("## MacRunner readiness report", saved_history[0]["report"])
        self.assertEqual(saved_clipboard["action"], "read")
        self.assertFalse(saved_clipboard["ok"])
        self.assertEqual(saved_clipboard["characters"], 0)
        self.assertEqual(saved_clipboard["error"], "Could not read the clipboard from the Mac. SSH went away.")
        self.assertNotIn("note", saved_clipboard)

    def test_support_bundle_with_no_history_yet_has_empty_history_and_manifest(self):
        self.assertIsNone(last_clipboard_status(self.data_dir))
        raw, _filename = self.context.support_bundle(extra_secrets=(self.access_key,))
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            names = archive.namelist()
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            history = json.loads(archive.read("preflight_history.json").decode("utf-8"))
            all_apps = json.loads(archive.read("all_apps_history.json").decode("utf-8"))
            comparison = json.loads(archive.read("all_apps_comparison.json").decode("utf-8"))
            clipboard = json.loads(archive.read("clipboard_status.json").decode("utf-8"))
            self.assertEqual(archive.read("preflight_history.json").decode("utf-8"), "[]\n")
            self.assertEqual(archive.read("all_apps_history.json").decode("utf-8"), "[]\n")
        self.assertEqual(history, [])
        self.assertEqual(all_apps, [])
        self.assertFalse(comparison["has_previous"])
        self.assertEqual(comparison["lines"], [])
        self.assertEqual([item["path"] for item in manifest["files"]], names)
        self.assertEqual(manifest["file_count"], len(names))
        all_apps_manifest = next(item for item in manifest["files"] if item["path"] == "all_apps_history.json")
        self.assertEqual(all_apps_manifest["entry_count"], 0)
        comparison_manifest = next(item for item in manifest["files"] if item["path"] == "all_apps_comparison.json")
        self.assertFalse(comparison_manifest["has_previous"])
        self.assertEqual(comparison_manifest["new_failure_count"], 0)
        self.assertEqual(comparison_manifest["fixed_count"], 0)
        self.assertIn("preflight_history.json", names)
        self.assertIn("all_apps_history.json", names)
        self.assertIn("all_apps_comparison.json", names)
        self.assertIn("clipboard_status.json", names)
        self.assertIn("manifest.json", names)
        self.assertIsNone(clipboard["ok"])
        self.assertEqual(clipboard["action"], "")
        self.assertEqual(clipboard["error"], "")
        self.assertIn("No clipboard status has been saved yet.", clipboard["note"])

    def test_support_bundle_labels_all_apps_history_and_lists_its_entry_count(self):
        history = [
            {
                "generated_at": "2026-12-24T03:00:00Z",
                "ok": True,
                "summary": {"passed": 9, "failed": 0},
                "lines": ["PASS Second App: fits this Mac."],
                "checks": [
                    {
                        "id": "app_abcdef012346",
                        "app_id": "abcdef012346",
                        "name": "Second App",
                        "label": "Second App",
                        "ok": True,
                        "status": "pass",
                        "message": "fits this Mac.",
                    }
                ],
                "all_apps": True,
                "recheck_failed": True,
                "app_summary": {"total": 1, "passed": 1, "failed": 0, "failures": []},
            },
            {
                "generated_at": "2026-12-24T02:00:00Z",
                "ok": False,
                "summary": {"passed": 9, "failed": 1},
                "lines": ["FAIL Second App: This app needs macOS 15.0 or newer."],
                "checks": [],
                "all_apps": True,
                "app_summary": {
                    "total": 2,
                    "passed": 1,
                    "failed": 1,
                    "failures": [
                        {
                            "id": "abcdef012346",
                            "name": "Second App",
                            "reason": "This app needs macOS 15.0 or newer.",
                        }
                    ],
                },
            },
            {
                "generated_at": "2026-12-24T01:00:00Z",
                "ok": True,
                "summary": {"passed": 8, "failed": 0},
                "lines": [],
                "checks": [],
            },
        ]
        (self.data_dir / "preflight_history.json").write_text(json.dumps(history), encoding="utf-8")

        raw, _filename = self.context.support_bundle(extra_secrets=(self.access_key,))
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            names = archive.namelist()
            readme = archive.read("README.txt").decode("utf-8")
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            saved_bytes = archive.read("all_apps_history.json")
            saved = json.loads(saved_bytes.decode("utf-8"))
            comparison_bytes = archive.read("all_apps_comparison.json")
            saved_comparison = json.loads(comparison_bytes.decode("utf-8"))
            manifest_bytes = archive.read("manifest.json")

        self.assertIn("all_apps_history.json", names)
        self.assertIn("all_apps_comparison.json", names)
        self.assertEqual(len(saved), 2)
        self.assertEqual([item["label"] for item in saved], ["Recheck", "All apps"])
        self.assertTrue(saved[0]["recheck_failed"])
        self.assertNotIn("recheck_failed", saved[1])
        self.assertEqual(saved[0]["app_summary"]["passed"], 1)
        self.assertEqual(saved[1]["app_summary"]["failed"], 1)
        self.assertIn("all_apps_history.json", readme)
        all_apps_manifest = next(item for item in manifest["files"] if item["path"] == "all_apps_history.json")
        self.assertEqual(all_apps_manifest["entry_count"], 2)
        self.assertEqual(all_apps_manifest["size_bytes"], len(saved_bytes))
        self.assertTrue(saved_comparison["has_previous"])
        self.assertEqual(saved_comparison["new_failures"], [])
        self.assertEqual(saved_comparison["fixed"], [{"id": "abcdef012346", "name": "Second App"}])
        self.assertEqual(saved_comparison["lines"], ["Fixed: Second App"])
        comparison_manifest = next(item for item in manifest["files"] if item["path"] == "all_apps_comparison.json")
        self.assertTrue(comparison_manifest["has_previous"])
        self.assertEqual(comparison_manifest["new_failure_count"], 0)
        self.assertEqual(comparison_manifest["fixed_count"], 1)
        self.assertEqual(comparison_manifest["size_bytes"], len(comparison_bytes))
        self.assertEqual([item["path"] for item in manifest["files"]], names)
        self.assertEqual(manifest["files"][1], {"path": "manifest.json", "size_bytes": len(manifest_bytes)})

    def test_support_bundle_matches_the_panel_line_while_paused(self):
        t0 = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)
        fresh_at = t0 + timedelta(seconds=2)
        paused_at = t0 + timedelta(seconds=7)
        bundle_at = t0 + timedelta(seconds=20)
        iso = lambda value: value.isoformat().replace("+00:00", "Z")
        record_clipboard_panel_status(self.data_dir, {"paused": False}, now=t0)
        record_clipboard_panel_status(
            self.data_dir, {"paused": False, "last_refresh_at": iso(fresh_at)}, now=fresh_at
        )
        record_clipboard_panel_status(
            self.data_dir,
            {"paused": True, "last_refresh_at": iso(fresh_at)},
            now=paused_at,
        )
        with mock.patch("macrunner.clipboard._utcnow", return_value=bundle_at):
            raw, _filename = self.context.support_bundle(extra_secrets=(self.access_key,))
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            clipboard = json.loads(archive.read("clipboard_status.json").decode("utf-8"))
        self.assertEqual([item["path"] for item in manifest["files"]], archive.namelist())
        expected = render_clipboard_panel(clipboard, now=bundle_at)
        self.assertEqual(clipboard["state"], "paused")
        self.assertEqual(clipboard["line"], "Refresh paused. Last refreshed 18s ago.")
        self.assertEqual(clipboard["line"], expected["line"])
        self.assertEqual(clipboard["changed_at"], "2026-12-24T12:00:07Z")
        self.assertEqual(clipboard["paused_at"], "2026-12-24T12:00:07Z")
        self.assertEqual(clipboard["last_refresh_at"], iso(fresh_at).replace("Z", ".000Z"))
        self.assertEqual(
            [item["state"] for item in clipboard["history"]],
            ["idle", "fresh", "paused"],
        )
        self.assertTrue(all(item["changed_at"] for item in clipboard["history"]))

    def test_support_bundle_matches_the_panel_line_while_paused_with_a_failure(self):
        t0 = datetime(2026, 12, 24, 12, 0, 0, tzinfo=timezone.utc)
        fresh_at = t0 + timedelta(seconds=2)
        paused_at = t0 + timedelta(seconds=7)
        failed_at = t0 + timedelta(seconds=9)
        bundle_at = t0 + timedelta(seconds=14)
        iso = lambda value: value.isoformat().replace("+00:00", "Z")
        record_clipboard_panel_status(self.data_dir, {"paused": False}, now=t0)
        record_clipboard_panel_status(
            self.data_dir, {"paused": False, "last_refresh_at": iso(fresh_at)}, now=fresh_at
        )
        record_clipboard_panel_status(
            self.data_dir, {"paused": True, "last_refresh_at": iso(fresh_at)}, now=paused_at
        )
        record_clipboard_panel_status(
            self.data_dir,
            {"paused": True, "last_refresh_at": iso(fresh_at), "last_error": "SSH login was rejected."},
            now=failed_at,
        )
        with mock.patch("macrunner.clipboard._utcnow", return_value=bundle_at):
            raw, _filename = self.context.support_bundle(extra_secrets=(self.access_key,))
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            clipboard = json.loads(archive.read("clipboard_status.json").decode("utf-8"))
        self.assertEqual(clipboard["state"], "paused_failed")
        self.assertEqual(
            clipboard["line"],
            "Refresh paused. Refresh failed: SSH login was rejected. Last good refresh 12s ago.",
        )
        self.assertEqual(clipboard["paused_at"], "2026-12-24T12:00:07Z")
        self.assertEqual(clipboard["error_at"], "2026-12-24T12:00:09Z")
        self.assertEqual(clipboard["changed_at"], "2026-12-24T12:00:09Z")
        self.assertEqual(
            [item["state"] for item in clipboard["history"]],
            ["idle", "fresh", "paused", "paused_failed"],
        )

    def test_support_bundle_keeps_only_the_last_clipboard_status(self):
        record_clipboard_status(self.data_dir, action="read", ok=True, characters=12)
        first = last_clipboard_status(self.data_dir)
        self.assertEqual(first["action"], "read")
        self.assertTrue(first["ok"])
        self.assertEqual(first["characters"], 12)
        self.assertEqual(first["error"], "")
        self.assertTrue(first["updated_at"])

        record_clipboard_status(self.data_dir, action="send", ok=False, error="Could not copy the text to the Mac.")
        latest = last_clipboard_status(self.data_dir)
        self.assertEqual(latest["action"], "send")
        self.assertFalse(latest["ok"])
        self.assertEqual(latest["characters"], 0)
        self.assertEqual(latest["error"], "Could not copy the text to the Mac.")

        raw, _filename = self.context.support_bundle(extra_secrets=(self.access_key,))
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            saved = json.loads(archive.read("clipboard_status.json").decode("utf-8"))
        self.assertEqual(saved, latest)

    def test_build_support_bundle_handles_empty_logs_and_duplicate_names(self):
        raw, filename = build_support_bundle(
            diagnostics={"vm_setup": {}},
            setup_log="",
            vm_log="",
            launch_log="",
            install_logs=[("same.log", "first"), ("same.log", "second")],
            config=None,
            generated_at="2026-12-24T00:00:00Z",
            filename="bundle.zip",
        )
        self.assertEqual(filename, "bundle.zip")
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            names = set(archive.namelist())
            self.assertIn("logs/installs/same.log", names)
            self.assertIn("logs/installs/same-2.log", names)
            self.assertEqual(archive.read("logs/setup.log").decode("utf-8"), EMPTY_LOG_TEXT)
            self.assertEqual(archive.read("logs/vm.log").decode("utf-8"), EMPTY_LOG_TEXT)
            self.assertEqual(archive.read("logs/launch.log").decode("utf-8"), EMPTY_LOG_TEXT)
            readme = archive.read("README.txt").decode("utf-8")
            self.assertIn("2026-12-24T00:00:00Z", readme)
            self.assertIn("Redacted: yes", readme)
            self.assertIn("preflight.json", readme)
            self.assertRegex(readme, re.compile(r"logs/installs/"))
            placeholder = json.loads(archive.read("preflight.json").decode("utf-8"))
            self.assertIsNone(placeholder["ok"])
            self.assertIn("No Mac connection preflight has run yet.", placeholder["note"])
            self.assertEqual(json.loads(archive.read("all_apps_history.json").decode("utf-8")), [])
            comparison = json.loads(archive.read("all_apps_comparison.json").decode("utf-8"))
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            row = next(item for item in manifest["files"] if item["path"] == "all_apps_history.json")
            self.assertEqual(row["entry_count"], 0)
            self.assertFalse(comparison["has_previous"])
            self.assertEqual(comparison["lines"], [])
            comparison_row = next(item for item in manifest["files"] if item["path"] == "all_apps_comparison.json")
            self.assertFalse(comparison_row["has_previous"])
            self.assertEqual(comparison_row["new_failure_count"], 0)
            self.assertEqual(comparison_row["fixed_count"], 0)

    def test_support_bundle_entries_lists_paths_and_sizes(self):
        raw, _filename = build_support_bundle(
            diagnostics={"vm_setup": {}},
            setup_log="setup text",
            vm_log="vm text",
            launch_log="launch text",
            install_logs=[("install.log", "install text")],
        )
        entries = support_bundle_entries(raw)
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            expected = [
                {"path": info.filename, "size_bytes": int(info.file_size)}
                for info in archive.infolist()
            ]
        self.assertEqual(entries, expected)
        paths = [entry["path"] for entry in entries]
        for path in ("README.txt", "diagnostics.json", "preflight.json", "preflight_history.json", "all_apps_history.json", "all_apps_comparison.json", "logs/setup.log", "logs/vm.log", "logs/launch.log", "logs/installs/install.log"):
            self.assertIn(path, paths)
        self.assertTrue(all(isinstance(entry["size_bytes"], int) and entry["size_bytes"] > 0 for entry in entries))

    def test_support_bundle_comparison_json_and_manifest_for_all_change_kinds(self):
        alpha_failed = {"id": "aaaaaaaaaaaa", "name": "Alpha", "reason": "Too old."}
        beta_failed = {"id": "bbbbbbbbbbbb", "name": "Beta", "reason": "Too big."}

        def run(stamp, failures=(), passed=()):
            return {
                "generated_at": stamp,
                "all_apps": True,
                "checks": [
                    {"id": f"app_{app_id}", "app_id": app_id, "name": name, "status": "pass", "ok": True}
                    for app_id, name in passed
                ],
                "app_summary": {
                    "total": len(passed) + len(failures),
                    "passed": len(passed),
                    "failed": len(failures),
                    "failures": [dict(item) for item in failures],
                },
            }

        first = run("2026-01-01T00:01:00Z", failures=[alpha_failed], passed=[("bbbbbbbbbbbb", "Beta")])
        new_failure = run("2026-01-01T00:02:00Z", failures=[alpha_failed, beta_failed])
        fixed = run("2026-01-01T00:03:00Z", failures=[alpha_failed], passed=[("bbbbbbbbbbbb", "Beta")])
        both = run("2026-01-01T00:04:00Z", failures=[beta_failed], passed=[("aaaaaaaaaaaa", "Alpha")])
        cases = (
            ("first-run", first, None, [], 0, 0),
            ("new-failure", new_failure, first, ["New failure: Beta: Too big."], 1, 0),
            ("fixed", fixed, new_failure, ["Fixed: Beta"], 0, 1),
            ("both", both, fixed, ["New failure: Beta: Too big.", "Fixed: Alpha"], 1, 1),
        )
        for name, latest, previous, lines, new_count, fixed_count in cases:
            with self.subTest(case=name):
                comparison = compare_all_apps_runs(latest, previous)
                raw, _filename = build_support_bundle(
                    diagnostics={"vm_setup": {}},
                    setup_log="",
                    vm_log="",
                    launch_log="",
                    install_logs=[],
                    all_apps_history=[item for item in (latest, previous) if item is not None],
                    all_apps_comparison=comparison,
                )
                with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                    saved = json.loads(archive.read("all_apps_comparison.json").decode("utf-8"))
                    manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
                self.assertEqual(saved["lines"], lines)
                self.assertEqual(saved["has_previous"], previous is not None)
                row = next(item for item in manifest["files"] if item["path"] == "all_apps_comparison.json")
                self.assertEqual(row["has_previous"], previous is not None)
                self.assertEqual(row["new_failure_count"], new_count)
                self.assertEqual(row["fixed_count"], fixed_count)


if __name__ == "__main__":
    unittest.main()
