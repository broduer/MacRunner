"""Tests for .pkg-only DMG guidance and persistent exportable install logs."""

from __future__ import annotations

import http.client
import io
import json
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from macrunner import cli
from macrunner import installlogs as installlogs_module
from macrunner.dmg import DmgError, _find_pkg_names, _inspect_dmg_7zip
from macrunner.installer import InstallError, Installer
from macrunner.installlogs import InstallLogStore
from macrunner.library import Library
from macrunner.remote import CommandResult
from macrunner.server import ACCESS_KEY_HEADER, AppContext, make_server
from macrunner.util import AppError


def make_minimal_app(root: Path, name: str = "Demo") -> Path:
    bundle = root / f"{name}.app"
    contents = bundle / "Contents"
    contents.mkdir(parents=True)
    (contents / "Info.plist").write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleIdentifier</key><string>com.example.demo</string>
  <key>CFBundleName</key><string>Demo</string>
  <key>CFBundleShortVersionString</key><string>1.2.3</string>
  <key>CFBundleExecutable</key><string>Demo</string>
</dict>
</plist>
""",
        encoding="utf-8",
    )
    return bundle


class PkgDmgDetectionTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_7zip_inspection_reports_pkg_only_dmg_with_package_names(self):
        entries = [
            {"path": "Install Demo.pkg", "size": 100, "folder": False, "symlink": False},
            {"path": "Install Demo.pkg/Contents/Archive.pax", "size": 50, "folder": False, "symlink": False},
            {"path": "Read Me.txt", "size": 5, "folder": False, "symlink": False},
        ]
        with mock.patch("macrunner.dmg._list_dmg_entries", return_value=entries):
            with self.assertRaises(DmgError) as ctx:
                _inspect_dmg_7zip(self.root / "Demo.dmg", "7z", self.root)
        self.assertEqual(ctx.exception.code, "pkg_only_dmg")
        self.assertEqual(ctx.exception.data["packages"], ["Install Demo.pkg"])
        self.assertIn("Install Demo.pkg", ctx.exception.message)
        self.assertIn("ZIP or .app build", ctx.exception.message)

    def test_7zip_inspection_keeps_no_app_error_when_no_package_exists(self):
        entries = [{"path": "Read Me.txt", "size": 5, "folder": False, "symlink": False}]
        self.assertNotEqual(entries[0]["path"].lower().endswith(".pkg"), True)
        with mock.patch("macrunner.dmg._list_dmg_entries", return_value=entries):
            with self.assertRaises(DmgError) as ctx:
                _inspect_dmg_7zip(self.root / "Demo.dmg", "7z", self.root)
        self.assertEqual(ctx.exception.code, "no_app_in_dmg")
        self.assertIn("No .app bundle", ctx.exception.message)

    def test_find_pkg_names_walks_mounted_volume_and_skips_metadata(self):
        support = self.root / "Support"
        support.mkdir()
        (support / "Install Demo.pkg").write_bytes(b"pkg")
        metadata = self.root / "__MACOSX" / "Install Copy.pkg"
        metadata.parent.mkdir()
        metadata.write_bytes(b"pkg")
        names = _find_pkg_names(self.root)
        self.assertEqual(names, ["Install Demo.pkg"])

    def test_installer_wraps_pkg_only_error_with_source_details_and_log(self):
        data_dir = self.root / "data"
        library = Library(data_dir)
        installer = Installer(library, data_dir)
        dmg = self.root / "Install Demo.dmg"
        dmg.write_bytes(b"dmg-bytes")
        error = DmgError(
            "This DMG contains a .pkg installer (Install Demo.pkg), not an .app bundle.",
            code="pkg_only_dmg",
            data={"packages": ["Install Demo.pkg"]},
        )
        with mock.patch("macrunner.installer.inspect_dmg", side_effect=error):
            with self.assertRaises(InstallError) as ctx:
                installer.install_path(dmg)
        exc = ctx.exception
        self.assertEqual(exc.code, "pkg_only_dmg")
        self.assertEqual(exc.data["packages"], ["Install Demo.pkg"])
        self.assertEqual(exc.data["source_name"], "Install Demo.dmg")
        self.assertEqual(exc.data["source_size"], len(b"dmg-bytes"))
        log_id = getattr(exc, "log_id", "")
        self.assertRegex(log_id, r"^[a-f0-9]{16}$")
        item = installer.logs.read(log_id)
        self.assertIsNotNone(item)
        self.assertEqual(item["log"]["status"], "error")
        self.assertEqual(item["log"]["source_name"], "Install Demo.dmg")
        self.assertEqual(item["log"]["error_code"], "pkg_only_dmg")
        self.assertIn("Install Demo.pkg", item["content"])
        self.assertIn("Status: error", item["content"])
        self.assertIn("Error (pkg_only_dmg)", item["content"])
        self.assertTrue(dmg.is_file())


class InstallLogStoreTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.store = InstallLogStore(self.root)

    def tearDown(self):
        self._tmp.cleanup()

    def test_start_append_finish_persists_and_exports(self):
        log_id = self.store.start(source_name="Demo.dmg", kind="dmg")
        self.assertRegex(log_id, r"^[a-f0-9]{16}$")
        self.store.append(log_id, "Reading Demo.dmg")
        self.store.append(log_id, "Copying Demo.app")
        self.store.finish(log_id, status="done", app={"id": "abcdef012345", "name": "Demo"})

        reopened = InstallLogStore(self.root)
        listing = reopened.list_logs()
        self.assertEqual(len(listing), 1)
        meta = listing[0]
        self.assertEqual(meta["id"], log_id)
        self.assertEqual(meta["status"], "done")
        self.assertEqual(meta["source_name"], "Demo.dmg")
        self.assertEqual(meta["app_name"], "Demo")
        self.assertTrue(meta["filename"].endswith(".log"))
        self.assertTrue(meta["finished_at"])

        item = reopened.read(log_id)
        self.assertIsNotNone(item)
        content = item["content"]
        self.assertIn("MacRunner install log", content)
        self.assertIn("ID: " + log_id, content)
        self.assertIn("Source: Demo.dmg", content)
        self.assertIn("Reading Demo.dmg", content)
        self.assertIn("Copying Demo.app", content)
        self.assertIn("Status: done", content)
        self.assertIn("App: Demo (abcdef012345)", content)

        source, filename = reopened.export_path(log_id)
        self.assertTrue(source.is_file())
        self.assertEqual(filename, meta["filename"])
        target = self.root / "exports" / "demo.log"
        reopened.export_to(log_id, target)
        self.assertEqual(target.read_text(encoding="utf-8"), content)

    def test_error_log_records_error_code_and_message(self):
        log_id = self.store.start(source_name="Broken.zip", kind="zip")
        self.store.append(log_id, "Extracting Broken.zip")
        self.store.finish(
            log_id,
            status="error",
            error_code="invalid_zip",
            error_message="This file is not a valid ZIP archive.",
        )
        item = self.store.read(log_id)
        self.assertIsNotNone(item)
        self.assertEqual(item["log"]["status"], "error")
        self.assertEqual(item["log"]["error_code"], "invalid_zip")
        self.assertEqual(item["log"]["error_message"], "This file is not a valid ZIP archive.")
        self.assertIn("Error (invalid_zip): This file is not a valid ZIP archive.", item["content"])

    def test_log_size_limit_marks_log_truncated(self):
        with mock.patch.object(installlogs_module, "MAX_LOG_BYTES", 220):
            log_id = self.store.start(source_name="Big.dmg")
            for index in range(30):
                self.store.append(log_id, f"step {index} " + "x" * 40)
            self.store.finish(log_id, status="done", app={"id": "abcdef012345", "name": "Big"})
        item = self.store.read(log_id)
        self.assertTrue(item["log"]["truncated"])
        self.assertIn("Log truncated", item["content"])
        self.assertLessEqual(len(item["content"].encode("utf-8")), 400)

    def test_prune_keeps_newest_finished_logs(self):
        for index in range(4):
            log_id = f"{index + 1:016x}"
            meta = {
                "id": log_id,
                "filename": f"log-{index}.log",
                "source_name": f"App {index}.dmg",
                "kind": "dmg",
                "status": "done",
                "started_at": f"2026-12-2{index + 1}T00:00:00Z",
                "updated_at": f"2026-12-2{index + 1}T00:00:00Z",
                "finished_at": f"2026-12-2{index + 1}T00:00:01Z",
                "error_code": "",
                "error_message": "",
                "app_id": "",
                "app_name": "",
                "truncated": False,
            }
            self.store._meta_path(log_id).write_text(json.dumps(meta), encoding="utf-8")
            self.store._log_path(log_id).write_text("log\n", encoding="utf-8")
        with mock.patch.object(installlogs_module, "MAX_LOGS", 2):
            self.store.prune()
        remaining = {item["id"] for item in self.store.list_logs(100)}
        self.assertEqual(remaining, {"0000000000000003", "0000000000000004"})

    def test_same_second_logs_keep_start_order_across_store_instances(self):
        fixed = "2026-12-23T12:00:00Z"
        with mock.patch("macrunner.installlogs.now_iso", return_value=fixed):
            first = self.store.start(source_name="First.dmg")
            self.store.finish(first, status="done")
            reopened = InstallLogStore(self.root)
            second = reopened.start(source_name="Second.dmg")
            reopened.finish(second, status="done")
            third = reopened.start(source_name="Third.dmg")
            reopened.finish(third, status="error", error_code="bad_app", error_message="Third failed")
        listing = InstallLogStore(self.root).list_logs(10)
        self.assertEqual([item["id"] for item in listing], [third, second, first])
        self.assertTrue(all(item["started_at"] == fixed for item in listing))
        self.assertEqual(listing[0]["source_name"], "Third.dmg")

    def test_invalid_ids_return_none(self):
        for bad in ("", "nope", "../x", "A" * 16):
            self.assertIsNone(self.store.get(bad))
            self.assertIsNone(self.store.read(bad))
            self.assertIsNone(self.store.export_path(bad))


class InstallLogsAndPkgGuideApiTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.app = AppContext(self.data_dir)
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

    def request(self, method, path, payload=None, raw=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            body = raw if raw is not None else (json.dumps(payload).encode("utf-8") if payload is not None else None)
            request_headers = {ACCESS_KEY_HEADER: self.server.access_key, **(headers or {})}
            if body is not None and "Content-Type" not in request_headers:
                request_headers["Content-Type"] = "application/json"
            connection.request(method, path, body=body, headers=request_headers)
            response = connection.getresponse()
            data = response.read()
            response_headers = {key.lower(): value for key, value in response.getheaders()}
            return response.status, response_headers, data
        finally:
            connection.close()

    def json_request(self, method, path, payload=None, raw=None, headers=None):
        status, response_headers, data = self.request(method, path, payload, raw, headers)
        try:
            parsed = json.loads(data.decode("utf-8")) if data else None
        except ValueError:
            parsed = None
        return status, response_headers, parsed

    def upload_dmg(self, name="Install Demo.dmg", payload=b"dmg-bytes"):
        status, _headers, begin = self.json_request("POST", "/api/install/begin", {"kind": "file", "filename": name})
        self.assertEqual(status, 200, begin)
        session_id = begin["session_id"]
        status, _headers, uploaded = self.json_request(
            "PUT",
            f"/api/install/upload/{session_id}",
            raw=payload,
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(status, 200, uploaded)
        return session_id

    def wait_job(self, job_id, timeout=8.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            status, _headers, data = self.json_request("GET", f"/api/install/jobs/{job_id}")
            self.assertEqual(status, 200, data)
            if data["job"]["status"] != "running":
                return data["job"]
            time.sleep(0.02)
        self.fail("install job did not finish in time")

    def pkg_error(self, *_args, **_kwargs):
        raise DmgError(
            "This DMG contains a .pkg installer (Install Demo.pkg), not an .app bundle. "
            "MacRunner cannot add .pkg installers to the library on this PC.",
            code="pkg_only_dmg",
            data={"packages": ["Install Demo.pkg"]},
        )

    def test_pkg_only_background_install_returns_guide_log_and_exports(self):
        session_id = self.upload_dmg()
        with mock.patch("macrunner.installer.inspect_dmg", side_effect=self.pkg_error):
            status, _headers, data = self.json_request(
                "POST", "/api/install/commit", {"session_id": session_id, "background": True}
            )
            self.assertEqual(status, 202, data)
            job = self.wait_job(data["job"]["id"])
        self.assertEqual(job["status"], "error")
        self.assertEqual(job["error"]["code"], "pkg_only_dmg")
        self.assertEqual(job["error"]["data"]["packages"], ["Install Demo.pkg"])
        self.assertEqual(job["error"]["data"]["source_name"], "Install Demo.dmg")
        self.assertEqual(job["error"]["data"]["session_id"], session_id)
        log_id = job["log_id"]
        self.assertRegex(log_id, r"^[a-f0-9]{16}$")
        self.assertEqual(job["error"]["log_id"], log_id)
        self.assertTrue((self.data_dir / "tmp" / "uploads" / session_id / "files" / "Install Demo.dmg").is_file())

        status, _headers, log_data = self.json_request("GET", f"/api/install/logs/{log_id}")
        self.assertEqual(status, 200, log_data)
        self.assertEqual(log_data["log"]["status"], "error")
        self.assertEqual(log_data["log"]["source_name"], "Install Demo.dmg")
        self.assertIn("Install Demo.pkg", log_data["content"])
        self.assertIn("Status: error", log_data["content"])

        status, _headers, listing = self.json_request("GET", "/api/install/logs?limit=5")
        self.assertEqual(status, 200, listing)
        self.assertEqual(len(listing["logs"]), 1)
        self.assertEqual(listing["logs"][0]["id"], log_id)
        self.assertEqual(listing["logs"][0]["export_url"], f"/api/install/logs/{log_id}/export")

        status, headers, exported = self.request("GET", f"/api/install/logs/{log_id}/export")
        self.assertEqual(status, 200)
        self.assertTrue(headers["content-type"].startswith("text/plain"))
        self.assertIn("attachment;", headers["content-disposition"])
        self.assertIn(".log", headers["content-disposition"])
        self.assertEqual(exported.decode("utf-8"), log_data["content"])

        status, _headers, missing = self.json_request("GET", "/api/install/logs/0123456789abcdef")
        self.assertEqual(status, 404, missing)
        self.assertEqual(missing["error"]["code"], "install_log_not_found")
        status, _headers, missing = self.json_request("GET", "/api/install/logs/0123456789abcdef/export")
        self.assertEqual(status, 404, missing)

    def test_pkg_guide_endpoint_sends_uploaded_dmg_and_opens_it(self):
        session_id = self.upload_dmg(payload=b"real-dmg-bytes")
        with mock.patch("macrunner.installer.inspect_dmg", side_effect=self.pkg_error):
            status, _headers, data = self.json_request(
                "POST", "/api/install/commit", {"session_id": session_id, "background": True}
            )
            self.assertEqual(status, 202, data)
            job = self.wait_job(data["job"]["id"])
        self.assertEqual(job["error"]["data"]["session_id"], session_id)

        host = mock.Mock()
        seen = []

        def fake_send(source, folder="MacRunner"):
            seen.append((Path(source), folder, Path(source).read_bytes()))
            return {
                "filename": "Install Demo.dmg",
                "folder": folder,
                "remote_path": "~/MacRunner/Install Demo.dmg",
                "size_bytes": len(Path(source).read_bytes()),
            }

        host.send_file.side_effect = fake_send
        host.run.return_value = CommandResult(0, "", "")
        with mock.patch.object(self.app.runtime, "require_online"), mock.patch.object(
            self.app.runtime, "get_host", return_value=host
        ):
            status, _headers, sent = self.json_request(
                "POST", "/api/install/pkg-guide", {"session_id": session_id}
            )
        self.assertEqual(status, 200, sent)
        self.assertTrue(sent["ok"])
        self.assertTrue(sent["opened"])
        self.assertEqual(sent["folder"], "MacRunner")
        self.assertEqual(sent["remote_path"], "~/MacRunner/Install Demo.dmg")
        self.assertEqual(seen[0][1], "MacRunner")
        self.assertEqual(seen[0][2], b"real-dmg-bytes")
        host.run.assert_called_once()
        command = host.run.call_args.args[0]
        self.assertTrue(command.startswith("open "))
        self.assertIn("Install Demo.dmg", command)
        self.assertFalse((self.data_dir / "tmp" / "uploads" / session_id).exists())

        status, _headers, missing = self.json_request("POST", "/api/install/pkg-guide", {})
        self.assertEqual(status, 400, missing)
        self.assertEqual(missing["error"]["code"], "bad_request")

    def test_sync_pkg_only_commit_keeps_upload_and_returns_guide_data(self):
        session_id = self.upload_dmg()
        with mock.patch("macrunner.installer.inspect_dmg", side_effect=self.pkg_error):
            status, _headers, data = self.json_request("POST", "/api/install/commit", {"session_id": session_id})
        self.assertEqual(status, 400, data)
        error = data["error"]
        self.assertEqual(error["code"], "pkg_only_dmg")
        self.assertEqual(error["data"]["packages"], ["Install Demo.pkg"])
        self.assertEqual(error["data"]["session_id"], session_id)
        self.assertRegex(error["data"]["log_id"], r"^[a-f0-9]{16}$")
        self.assertTrue((self.data_dir / "tmp" / "uploads" / session_id).exists())

    def test_installer_writes_success_log_visible_through_api(self):
        bundle = make_minimal_app(Path(self._tmp.name) / "src")
        result = self.app.installer.install_path(bundle)
        log_id = result["log_id"]
        self.assertRegex(log_id, r"^[a-f0-9]{16}$")
        status, _headers, log_data = self.json_request("GET", f"/api/install/logs/{log_id}")
        self.assertEqual(status, 200, log_data)
        self.assertEqual(log_data["log"]["status"], "done")
        self.assertEqual(log_data["log"]["app_name"], "Demo")
        self.assertIn("Status: done", log_data["content"])
        self.assertIn("Source: Demo.app", log_data["content"])


class CliLogsAndGuideTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.context = AppContext(self.root / "data")
        self.first = self.context.install_logs.start(source_name="First.dmg", kind="dmg")
        self.context.install_logs.append(self.first, "Reading First.dmg")
        self.context.install_logs.finish(self.first, status="error", error_code="bad_app", error_message="Broken app")
        self.second = self.context.install_logs.start(source_name="Second.zip", kind="zip")
        self.context.install_logs.append(self.second, "Extracting Second.zip")
        self.context.install_logs.finish(self.second, status="done", app={"id": "abcdef012345", "name": "Second"})

    def tearDown(self):
        try:
            self.context.runtime.close()
        finally:
            self._tmp.cleanup()

    def test_logs_command_lists_and_exports(self):
        parser = cli.build_parser()
        parsed = parser.parse_args(["logs", "--limit", "5", "--json"])
        self.assertEqual(parsed.command, "logs")
        self.assertEqual(parsed.limit, 5)
        self.assertTrue(parsed.json)
        self.assertIn("logs", cli.COMMANDS)

        out = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=self.context), redirect_stdout(out):
            self.assertEqual(cli.main(["logs", "--json"]), 0)
        data = json.loads(out.getvalue())
        self.assertEqual({item["id"] for item in data["logs"]}, {self.first, self.second})

        out = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=self.context), redirect_stdout(out):
            self.assertEqual(cli.main(["logs"]), 0)
        text = out.getvalue()
        self.assertIn(self.first, text)
        self.assertIn(self.second, text)
        self.assertIn("Export one:", text)

        out = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=self.context), redirect_stdout(out):
            self.assertEqual(cli.main(["logs", "--export", self.first, "-o", "-"]), 0)
        self.assertIn("Reading First.dmg", out.getvalue())
        self.assertIn("Status: error", out.getvalue())

        target = self.root / "exported.log"
        out = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=self.context), redirect_stdout(out):
            self.assertEqual(cli.main(["logs", "--export", "latest", "-o", str(target)]), 0)
        self.assertTrue(target.is_file())
        self.assertIn("MacRunner install log", target.read_text(encoding="utf-8"))
        self.assertIn("Exported install log to", out.getvalue())

        err = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=self.context), redirect_stderr(err):
            self.assertEqual(cli.main(["logs", "--export", "0123456789abcdef"]), 1)
        self.assertIn("not found", err.getvalue())

        err = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=self.context), redirect_stderr(err):
            self.assertEqual(cli.main(["logs", "--output", str(target)]), 1)
        self.assertIn("Use --output with --export", err.getvalue())

    def test_logs_export_latest_uses_start_order_within_same_second(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = InstallLogStore(Path(tmp))
            fixed = "2026-12-23T12:00:00Z"
            with mock.patch("macrunner.installlogs.now_iso", return_value=fixed):
                first = store.start(source_name="First.dmg")
                store.append(first, "first marker")
                store.finish(first, status="done")
                second = store.start(source_name="Second.dmg")
                store.append(second, "second marker")
                store.finish(second, status="done")
            context = SimpleNamespace(install_logs=store)
            out = io.StringIO()
            with mock.patch("macrunner.cli._context", return_value=context), redirect_stdout(out):
                code = cli.main(["logs", "--export", "latest", "-o", "-"])
            self.assertEqual(code, 0)
            text = out.getvalue()
            self.assertIn("Source: Second.dmg", text)
            self.assertIn("second marker", text)
            self.assertNotIn("first marker", text)

    def test_install_failure_prints_pkg_guide_and_log_id(self):
        error = InstallError(
            "This DMG contains a .pkg installer (Install Demo.pkg), not an .app bundle.",
            code="pkg_only_dmg",
            data={"packages": ["Install Demo.pkg"]},
        )
        error.log_id = self.first  # type: ignore[attr-defined]
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=self.context), mock.patch.object(
            self.context.installer, "install_path", side_effect=error
        ), redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["install", str(self.root / "Install Demo.dmg")])
        self.assertEqual(code, 1)
        text = err.getvalue()
        self.assertIn("Installer package: Install Demo.pkg", text)
        self.assertIn("Next steps:", text)
        self.assertIn("macrunner send", text)
        self.assertIn("Install log:", text)
        self.assertIn(self.first, text)


if __name__ == "__main__":
    unittest.main()
