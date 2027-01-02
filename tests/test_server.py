"""HTTP API and static file tests for the MacRunner server."""

import hashlib
import http.client
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from macrunner import cli, provision
from macrunner.backups import FREE_SPACE_MARGIN, VMBackupManager
from macrunner.clipboard import MAX_CLIPBOARD_CHARS
from macrunner.installqueue import InstallQueueManager
from macrunner.preflight import PREFLIGHT_END, PREFLIGHT_MARKER
from macrunner.provision import SetupCanceled, VmProvisioner
from macrunner.remote import CommandResult, RemoteError
from macrunner.server import ACCESS_COOKIE, ACCESS_KEY_HEADER, AppContext, host_is_allowed, make_server
from macrunner.util import AppError, now_iso

try:
    from .fake_startup import FakeStartupRegistry
except ImportError:  # unittest discover -s tests
    from fake_startup import FakeStartupRegistry


class ServerTestBase(unittest.TestCase):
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
        finally:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(5)
            self._tmp.cleanup()

    def request(self, method, path, payload=None, raw=None, headers=None, auth=True):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            body = raw if raw is not None else (json.dumps(payload).encode("utf-8") if payload is not None else None)
            request_headers = dict(headers or {})
            header_names = {key.lower() for key in request_headers}
            if auth and ACCESS_KEY_HEADER.lower() not in header_names and "cookie" not in header_names:
                request_headers[ACCESS_KEY_HEADER] = self.server.access_key
            if body is not None and "Content-Type" not in request_headers:
                request_headers["Content-Type"] = "application/json"
            connection.request(method, path, body=body, headers=request_headers)
            response = connection.getresponse()
            data = response.read()
            response_headers = {key.lower(): value for key, value in response.getheaders()}
            return response.status, response_headers, data
        finally:
            connection.close()

    def json_request(self, method, path, payload=None, raw=None, headers=None, auth=True):
        status, response_headers, data = self.request(method, path, payload, raw, headers, auth=auth)
        try:
            parsed = json.loads(data.decode("utf-8")) if data else None
        except ValueError:
            parsed = None
        return status, response_headers, parsed


class StaticAndBasicsTests(ServerTestBase):
    def test_server_starts_and_stops_upload_cleanup_timer(self):
        def cleanup_threads():
            return sum(
                1
                for thread in threading.enumerate()
                if thread.name == "macrunner-upload-cleanup" and thread.is_alive()
            )

        before = cleanup_threads()
        with tempfile.TemporaryDirectory() as tmp:
            context = AppContext(Path(tmp))
            server = make_server("127.0.0.1", 0, app_context=context)
            stop = server.upload_cleanup_stop
            try:
                self.assertIsInstance(stop, threading.Event)
                self.assertFalse(stop.is_set())
                self.assertEqual(cleanup_threads(), before + 1)
            finally:
                server.server_close()
            self.assertTrue(stop.is_set())
            deadline = time.time() + 2
            while time.time() < deadline and cleanup_threads() != before:
                time.sleep(0.01)
            self.assertEqual(cleanup_threads(), before)

    def test_health_and_static_files(self):
        status, _headers, data = self.json_request("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(data.get("ok"), True)
        self.assertEqual(data.get("name"), "MacRunner")
        self.assertEqual(data.get("version"), "1.0.0")
        self.assertEqual(data.get("scope"), "*")
        streams = data.get("streams")
        self.assertIsInstance(streams, dict)
        self.assertEqual(streams.get("active"), 0)
        for key in ("max_concurrent", "opened_total", "closed_total", "refused_total", "refused_reasons", "streams"):
            self.assertIn(key, streams)

        status, headers, body = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "text/html; charset=utf-8")
        self.assertIn("content-security-policy", headers)
        policy = headers["content-security-policy"]
        self.assertIn("default-src 'self'", policy)
        self.assertIn("script-src 'self'", policy)
        self.assertIn("frame-ancestors *", policy)
        self.assertIn(b"MacRunner", body)
        self.assertEqual(headers["x-content-type-options"], "nosniff")
        self.assertEqual(headers["referrer-policy"], "no-referrer")

        status, headers, body = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-cache")
        self.assertIn(b"vmSetup", body)
        self.assertIn(b"startVmSetupFromForm", body)
        self.assertIn(b"copy-first-boot", body)
        self.assertIn(b"First-boot guide", body)
        self.assertIn(b"backupsStorage", body)
        self.assertIn(b"./vm-maintenance.js", body)
        self.assertIn(b"./display.js", body)
        self.assertNotIn(b"function stageBodyHtml(", body)
        self.assertNotIn(b"async function connectVNC(", body)
        self.assertNotIn(b"function askPassword(", body)
        self.assertNotIn(b"/api/display", body)
        self.assertIn(b"./runtime.js", body)
        self.assertNotIn(b"function runtimePageHtml(", body)
        self.assertNotIn(b"async function startVm(", body)
        self.assertIn(b"./mac-picker.js", body)
        self.assertNotIn(b"function openMacAppPicker(", body)
        self.assertNotIn(b"function returnMacApp(", body)
        self.assertIn(b"/api/support/bundle", body)
        self.assertIn(b"Download support bundle", body)
        self.assertIn(b"/api/support/bundle/preview", body)
        self.assertIn(b"Support bundle preview", body)
        self.assertIn(b"Readiness", body)
        self.assertIn(b"Open support folder", body)
        self.assertIn(b"/api/install/queue", body)
        self.assertIn(b"Install on Mac", body)
        self.assertIn(b"Mac install queue", body)
        self.assertIn(b"./app-actions.js", body)
        self.assertIn(b"freshInstallState", body)
        self.assertIn(b"clearInstallJobs", body)
        self.assertIn(b"./clipboard.js", body)
        self.assertIn(b"./install-flow.js", body)
        self.assertIn(b"./upload.js", body)
        self.assertIn(b"./readiness.js", body)
        self.assertIn(b"./storage.js", body)
        self.assertIn(b"createStorageController", body)
        self.assertIn(b"onUploadOwnerChange", body)
        self.assertIn(b"state.transfer.sessionId", body)
        self.assertIn(b"inPlace: true", body)
        self.assertNotIn(b"function storageCardHtml(", body)
        self.assertNotIn(b"async function loadStorage(", body)
        self.assertNotIn(b"async function removeActiveUpload(", body)
        self.assertNotIn(b"/api/runtime/storage/uploads/", body)
        self.assertIn(b"./vm-setup.js", body)
        self.assertIn(b"./job-history.js", body)
        self.assertIn(b"createJobHistoryController", body)
        self.assertIn(b"clear-install-history", body)
        self.assertIn(b"clear-launch-history", body)
        self.assertIn(b"confirm-clear-job-history", body)
        self.assertNotIn(b"function jobHistoryCardHtml(", body)

        status, headers, body = self.request("GET", "/static/job-history.js")
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-cache")
        for marker in (
            b"createJobHistoryController",
            b"Saved job history",
            b"Install jobs",
            b"Launch jobs",
            b"Clear history",
            b"/api/install/jobs",
            b"/api/launch/jobs",
            b"/api/install/jobs/clear",
            b"/api/launch/jobs/clear",
            b"clear-install-history",
            b"clear-launch-history",
            b"confirm-clear-job-history",
            b"data-job-kind",
            b"job-history-row",
            b"data-job-history-section",
        ):
            self.assertIn(marker, body)

        status, headers, body = self.request("GET", "/static/storage.js")
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-cache")
        for marker in (
            b"createStorageController",
            b"storageCardHtml",
            b"refreshStorageDom",
            b"loadStorage",
            b"removeActiveUpload",
            b"openCleanStorageDialog",
            b"cleanStorage",
            b"refreshActiveUploadTimes",
            b"runtime-storage-host",
            b"clean-storage",
            b"active-uploads",
            b"Active uploads",
            b"remove-active-upload",
            b"Remove now",
            b"In use",
            b"data-upload-age",
            b"data-upload-expires",
            b"/api/runtime/storage",
            b"/api/runtime/storage/clean",
            b"/api/runtime/storage/uploads/",
            b"active-upload-batch",
            b"cancel-all-install-jobs",
            b"confirm-cancel-all-uploads",
            b"Cancel all",
        ):
            self.assertIn(marker, body)
        self.assertNotIn(b"/api/install/", body)
        self.assertNotIn(b"uploadResumable", body)

        status, headers, body = self.request("GET", "/static/display.js")
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-cache")
        for marker in (
            b"createDisplayController",
            b"stageCardHtml",
            b"stageArtHtml",
            b"stagePlaceholderInner",
            b"stageBodyHtml",
            b"stageSignature",
            b"syncStage",
            b"cleanupVNC",
            b"connectVNC",
            b"disconnectVNC",
            b"toggleVncFullscreen",
            b"askPassword",
            b"submitPasswordForm",
            b"/api/display",
            b"new RFB",
            b"./vendor/novnc/core/rfb.js",
            b"vnc-target",
            b"fullscreen-vnc",
            b"password-form",
            b"This Mac needs a password",
            b"The Mac display disconnected",
        ):
            self.assertIn(marker, body)
        self.assertNotIn(b"state.install", body)
        self.assertNotIn(b"/api/install/", body)

        status, headers, body = self.request("GET", "/static/clipboard.js")
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-cache")
        self.assertIn(b"/api/display/clipboard", body)
        self.assertIn(b"Send to Mac", body)
        self.assertIn(b"Paste from PC", body)
        self.assertIn(b"Copy from Mac", body)
        self.assertIn(b"copy-from-mac", body)
        self.assertIn(b"vnc-clipboard-panel", body)
        self.assertIn(b"const MAX_CLIPBOARD_CHARS = 64000;", body)
        self.assertIn(b"The clipboard text has a null character. Remove it and try again.", body)
        self.assertIn(b"The clipboard text is too long. Use 64,000 characters or fewer.", body)
        self.assertIn(b"The clipboard text has invalid characters. Remove them and try again.", body)
        self.assertIn(b"Keep recent clipboard history", body)
        self.assertIn(b"Ctrl+Shift+X", body)
        self.assertIn(b"clear-clipboard-history", body)
        self.assertIn(b"use-clipboard-history", body)
        self.assertIn(b"delete-clipboard-history", body)
        self.assertIn(b"vnc-clipboard-refresh", body)
        self.assertIn(b"ArrowDown", body)
        self.assertIn(b"Refresh failed:", body)

        status, headers, body = self.request("GET", "/static/readiness.js")
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-cache")
        for marker in (
            b"/api/runtime/preflight",
            b"Check all apps",
            b"Check app",
            b"Readiness",
            b"Copy report",
            b"copy-preflight-report",
            b"preflight_history.json",
            b"all_apps_comparison.json",
            b"New failure:",
            b"Fixed:",
            b"nav-readiness-badge",
            b"recheckFailedFromResult",
            b"overview-preflight-summary-card",
        ):
            self.assertIn(marker, body)

        status, headers, body = self.request("GET", "/static/vm-maintenance.js")
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-cache")
        for marker in (
            b"createVmMaintenanceController",
            b"/api/runtime/vm/backups",
            b"/api/runtime/vm/disk",
            b"runtime-backups-host",
            b"backup-tag-ok",
            b"create-backup",
            b"restore-backup",
            b"runtime-disk-host",
            b"confirm-compact-disk",
            b"resize-disk",
            b"refreshBackupsDom",
            b"refreshDiskDom",
        ):
            self.assertIn(marker, body)

        status, headers, body = self.request("GET", "/static/app-actions.js")
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-cache")
        for marker in (
            b"createAppActionsController",
            b"openAppDetail",
            b"openRemoveDialog",
            b"launchApp",
            b"quitApp",
            b"confirmRemoveApp",
            b"/api/launch/jobs/",
            b"launch-progress-host",
            b"Launch progress",
            b"Remove this app?",
        ):
            self.assertIn(marker, body)
        self.assertNotIn(b"state.install", body)

        status, headers, body = self.request("GET", "/static/install-flow.js")
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-cache")
        for marker in (
            b"createInstallFlowController",
            b"/api/install/begin",
            b"/api/install/commit",
            b"/api/install/logs",
            b"/api/install/pkg-guide",
            b"uploadResumable",
            b"cancelInstallUpload",
            b"clearInstallJobs",
            b"releaseJobPayload",
            b"freshInstallState",
            b"openInstallModal",
            b"restoreInstallModal",
            b"sendPkgToMac",
            b"onUploadOwnerChange",
            b"installModalHtml",
            b"refreshAppsAfterInstall",
            b"handleDrop",
            b"handleDragEnter",
            b"drop-overlay",
        ):
            self.assertIn(marker, body)
        self.assertNotIn(b"activeXhr", body)

        status, headers, body = self.request("GET", "/static/mac-picker.js")
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-cache")
        for marker in (
            b"createMacPickerController",
            b"openMacAppPicker",
            b"returnMacApp",
            b"macAppPickerHtml",
            b"Get an app from the Mac",
            b"Bring app to library",
            b"/api/transfer/mac-apps",
            b"/api/transfer/mac-app",
            b"mac-app-list",
            b"mac-app-search",
            b"mac-app-return-error",
            b"error.logId",
        ):
            self.assertIn(marker, body)
        self.assertNotIn(b"state.install", body)
        self.assertNotIn(b"installModalHtml", body)
        self.assertNotIn(b"loadInstallLogs", body)
        self.assertNotIn(b"openInstallModal", body)
        self.assertNotIn(b"refreshAppsAfterInstall", body)

        status, headers, body = self.request("GET", "/static/upload.js")
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-cache")
        for marker in (
            b"createUploadTransport",
            b"/api/install/upload/",
            b"uploadResumable",
            b"upload_canceled",
            b"upload_resume_failed",
        ):
            self.assertIn(marker, body)
        self.assertNotIn(b"state.install", body)

        status, headers, body = self.request("GET", "/static/vm-setup.js")
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-cache")
        for marker in (
            b"createVmSetupController",
            b"/api/runtime/vm/setup",
            b"/api/runtime/vm/setup/cancel",
            b"/api/runtime/vm/import",
            b"setup-import-path",
            b"import-vm-files",
            b"Prepare macOS VM",
            b"start-vm-setup",
            b"cancel-vm-setup",
            b"start-vm-from-setup",
            b"connect-from-setup",
            b"vmSetupStepsHtml",
            b"refreshRuntimeSetupCard",
            b"handleVmSetupInput",
            b"handleVmSetupChange",
        ):
            self.assertIn(marker, body)

        status, headers, body = self.request("GET", "/static/runtime.js")
        self.assertEqual(status, 200)
        self.assertEqual(headers["cache-control"], "no-cache")
        for marker in (
            b"createRuntimeController",
            b"runtimePageHtml",
            b"runtimeFormHtml",
            b"runtime-live-panel",
            b"first-boot-host",
            b"/api/runtime/ssh-key",
            b"/api/runtime/test",
            b"/api/runtime/qemu/start",
            b"/api/runtime/qemu/stop",
            b"/api/settings",
            b"f-proxy-url",
            b"f-backup-keep",
            b"f-auto-start-vm",
            b"f-auto-connect-display",
            b"f-stop-vm-on-exit",
            b"f-start-at-sign-in",
            b"Start MacRunner at Windows sign-in",
            b"copy-first-boot",
            b"First-boot guide",
            b"refreshRuntimeLivePanel",
            b"syncFirstBootPanel",
        ):
            self.assertIn(marker, body)
        self.assertNotIn(b"state.install", body)

        status, headers, body = self.request("GET", "/static/styles.css")
        self.assertEqual(status, 200)
        self.assertIn(b".setup-steps", body)
        self.assertIn(b".first-boot-step.is-current", body)
        self.assertIn(b".backup-note-warn", body)
        self.assertIn(b".setup-import", body)

    def test_static_traversal_and_missing_routes(self):
        for path in (
            "/static/../server.py",
            "/static/%2e%2e/server.py",
            "/static/..%2fserver.py",
            "/static/%2e%2e%2f%2e%2e%2fetc%2fpasswd",
            "/static/nope.js",
            "/nope.html",
        ):
            with self.subTest(path=path):
                status, _headers, data = self.json_request("GET", path)
                self.assertEqual(status, 404)
                self.assertEqual(data["error"]["code"], "not_found")
        status, _headers, data = self.json_request("GET", "/api/unknown")
        self.assertEqual(status, 404)
        self.assertEqual(data["error"]["code"], "not_found")
        status, _headers, data = self.json_request("DELETE", "/api/health")
        self.assertEqual(status, 404)
        self.assertEqual(data["error"]["code"], "not_found")
        status, _headers, data = self.json_request("POST", "/api/unknown", {"a": 1})
        self.assertEqual(status, 404)

    def test_bad_json_and_unknown_app(self):
        status, _headers, data = self.json_request("POST", "/api/install/begin", raw=b"{broken", headers={"Content-Type": "application/json"})
        self.assertEqual(status, 400)
        self.assertIn("error", data)
        status, _headers, data = self.json_request("POST", "/api/apps/aaaaaaaaaaaa/launch")
        self.assertEqual(status, 404)
        self.assertEqual(data["error"]["code"], "app_not_found")

    def test_websocket_requires_upgrade_and_display(self):
        status, _headers, data = self.json_request("GET", "/ws/vnc")
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "bad_websocket")
        status, _headers, data = self.json_request(
            "GET",
            "/ws/vnc",
            headers={
                "Upgrade": "websocket",
                "Connection": "Upgrade",
                "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
                "Sec-WebSocket-Version": "13",
            },
        )
        self.assertEqual(status, 503)
        self.assertEqual(data["error"]["code"], "display_unavailable")
        self.assertIn("screen", data["error"]["message"].lower())


class WebAccessTests(ServerTestBase):
    def test_access_key_is_required_for_all_routes(self):
        cases = (
            ("GET", "/", None),
            ("GET", "/api/health", None),
            ("GET", "/api/overview", None),
            ("GET", "/static/app.js", None),
            ("GET", "/ws/vnc", None),
            ("POST", "/api/runtime/vm/setup/cancel", {}),
        )
        for method, path, payload in cases:
            with self.subTest(method=method, path=path):
                status, headers, data = self.json_request(method, path, payload, auth=False)
                self.assertEqual(status, 401)
                self.assertEqual(data["error"]["code"], "access_key_required")
                self.assertNotIn("set-cookie", headers)

    def test_wrong_access_key_and_cookie_are_refused(self):
        for headers in (
            {ACCESS_KEY_HEADER: "wrong-key"},
            {ACCESS_KEY_HEADER: self.server.access_key + "x"},
            {"Cookie": f"{ACCESS_COOKIE}=wrong-key"},
            {"Cookie": "other=value"},
        ):
            with self.subTest(headers=headers):
                status, _headers, data = self.json_request("GET", "/api/health", headers=headers, auth=False)
                self.assertEqual(status, 401)
                self.assertEqual(data["error"]["code"], "access_key_required")

    def test_header_and_cookie_keys_are_accepted(self):
        status, _headers, data = self.json_request(
            "GET", "/api/health", headers={ACCESS_KEY_HEADER: self.server.access_key}, auth=False
        )
        self.assertEqual(status, 200)
        cookie = f"theme=dark; {ACCESS_COOKIE}={self.server.access_key}; other=1"
        status, _headers, data = self.json_request("GET", "/api/health", headers={"Cookie": cookie}, auth=False)
        self.assertEqual(status, 200)
        self.assertEqual(data["name"], "MacRunner")

    def test_browser_link_sets_session_cookie_and_redirects(self):
        status, headers, _data = self.json_request("GET", f"/?key={self.server.access_key}", auth=False)
        self.assertEqual(status, 303)
        self.assertEqual(headers["location"], "/")
        cookie = headers["set-cookie"]
        self.assertIn(f"{ACCESS_COOKIE}={self.server.access_key}", cookie)
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.assertIn("Path=/", cookie)
        status, headers, body = self.request(
            "GET", "/", headers={"Cookie": f"{ACCESS_COOKIE}={self.server.access_key}"}, auth=False
        )
        self.assertEqual(status, 200)
        self.assertIn(b"MacRunner", body)
        self.assertEqual(headers["x-content-type-options"], "nosniff")

    def test_bad_or_misplaced_query_key_is_refused(self):
        status, headers, data = self.json_request("GET", "/?key=wrong-key", auth=False)
        self.assertEqual(status, 403)
        self.assertEqual(data["error"]["code"], "access_key_invalid")
        self.assertNotIn("set-cookie", headers)
        status, _headers, data = self.json_request("GET", f"/api/health?key={self.server.access_key}", auth=False)
        self.assertEqual(status, 401)
        self.assertEqual(data["error"]["code"], "access_key_required")

    def test_access_key_is_random_per_run(self):
        self.assertGreaterEqual(len(self.server.access_key), 32)
        other = make_server("127.0.0.1", 0, app_context=self.app)
        try:
            self.assertNotEqual(other.access_key, self.server.access_key)
        finally:
            other.server_close()
        fixed = make_server("127.0.0.1", 0, app_context=self.app, access_key="fixed-test-key")
        try:
            self.assertEqual(fixed.access_key, "fixed-test-key")
        finally:
            fixed.server_close()

    def test_existing_server_probe_sends_access_key(self):
        self.assertTrue(cli._check_existing_server(self.port, self.server.access_key))
        self.assertFalse(cli._check_existing_server(self.port))
        self.assertFalse(cli._check_existing_server(self.port, "wrong-key"))
        self.assertTrue(
            cli._check_existing_server(self.port, self.server.access_key, f"http://localhost:{self.port}/")
        )

    def test_existing_server_probe_follows_state_base_url(self):
        try:
            alternate = make_server("127.0.0.2", 0, app_context=self.app)
        except OSError:
            self.skipTest("127.0.0.2 loopback is not available on this system")
        port = alternate.server_address[1]
        thread = threading.Thread(target=alternate.serve_forever, daemon=True)
        thread.start()
        try:
            base_url = f"http://127.0.0.2:{port}/"
            self.assertTrue(cli._check_existing_server(port, alternate.access_key, base_url))
            link = cli._existing_server_link({"url": base_url, "access_key": alternate.access_key}, "127.0.0.2", port)
            self.assertEqual(link, f"{base_url}?key={alternate.access_key}")
        finally:
            alternate.shutdown()
            alternate.server_close()
            thread.join(5)


class HostAndBindingTests(ServerTestBase):
    def test_local_host_names_are_allowed(self):
        for host in (f"127.0.0.1:{self.port}", f"localhost:{self.port}", f"[::1]:{self.port}"):
            with self.subTest(host=host):
                status, _headers, data = self.json_request("GET", "/api/health", headers={"Host": host})
                self.assertEqual(status, 200, data)
                self.assertTrue(data["ok"])

    def test_non_local_or_malformed_hosts_are_refused(self):
        for host in (
            f"evil.example:{self.port}",
            "evil.example",
            f"localhost.evil.example:{self.port}",
            f"127.0.0.1.evil.example:{self.port}",
            f"192.168.1.50:{self.port}",
            f"127.0.0.1:{self.port + 1}",
            f"[::1]:{self.port + 1}",
            f"127.0.0.1@evil.example:{self.port}",
            f"127.0.0.1:{self.port}:{self.port}",
            "127.0.0.1:abc",
        ):
            with self.subTest(host=host):
                status, _headers, data = self.json_request("GET", "/api/health", headers={"Host": host})
                self.assertEqual(status, 403, data)
                self.assertEqual(data["error"]["code"], "host_not_allowed")

    def test_host_header_is_required_and_checked_before_access_key(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            connection.putrequest("GET", "/api/health", skip_host=True)
            connection.putheader(ACCESS_KEY_HEADER, self.server.access_key)
            connection.endheaders()
            response = connection.getresponse()
            data = json.loads(response.read().decode("utf-8"))
            self.assertEqual(response.status, 403)
            self.assertEqual(data["error"]["code"], "host_not_allowed")
        finally:
            connection.close()
        status, _headers, data = self.json_request(
            "GET", "/api/health", headers={"Host": f"evil.example:{self.port}"}, auth=False
        )
        self.assertEqual(status, 403)
        self.assertEqual(data["error"]["code"], "host_not_allowed")

    def test_non_local_binding_needs_opt_in(self):
        for host in ("0.0.0.0", "::", "192.168.1.50", "example.test"):
            with self.subTest(host=host):
                with self.assertRaises(AppError) as ctx:
                    make_server(host, 0, app_context=self.app)
                self.assertEqual(ctx.exception.code, "non_local_bind_blocked")
        self.assertFalse(host_is_allowed(f"192.168.1.50:{self.port}", self.port))
        self.assertTrue(host_is_allowed(f"192.168.1.50:{self.port}", self.port, allow_remote=True, bind_host="0.0.0.0"))
        self.assertTrue(
            host_is_allowed(f"192.168.1.50:{self.port}", self.port, allow_remote=True, bind_host="192.168.1.50")
        )
        self.assertFalse(
            host_is_allowed(f"192.168.1.60:{self.port}", self.port, allow_remote=True, bind_host="192.168.1.50")
        )
        self.assertTrue(host_is_allowed(f"my-pc:{self.port}", self.port, allow_remote=True, bind_host="my-pc"))
        self.assertFalse(host_is_allowed(f"other-pc:{self.port}", self.port, allow_remote=True, bind_host="my-pc"))
        self.assertTrue(host_is_allowed(f"localhost:{self.port}", self.port, allow_remote=True, bind_host="0.0.0.0"))
        self.assertFalse(host_is_allowed(f"evil.example:{self.port}", self.port, allow_remote=True, bind_host="0.0.0.0"))

        remote = make_server("127.0.0.1", 0, app_context=self.app, allow_remote=True)
        remote.bind_host = "192.168.1.50"
        remote_port = remote.server_address[1]
        remote_thread = threading.Thread(target=remote.serve_forever, daemon=True)
        remote_thread.start()
        try:
            for host, expected in (
                (f"192.168.1.50:{remote_port}", 200),
                (f"192.168.1.60:{remote_port}", 403),
            ):
                with self.subTest(host=host):
                    connection = http.client.HTTPConnection("127.0.0.1", remote_port, timeout=10)
                    try:
                        connection.request(
                            "GET",
                            "/api/health",
                            headers={"Host": host, ACCESS_KEY_HEADER: remote.access_key},
                        )
                        response = connection.getresponse()
                        self.assertEqual(response.status, expected)
                        response.read()
                    finally:
                        connection.close()
        finally:
            remote.shutdown()
            remote.server_close()
            remote_thread.join(5)

    def test_ipv6_loopback_bind_serves_keyed_request(self):
        try:
            server = make_server("::1", 0, app_context=self.app)
        except OSError:
            self.skipTest("IPv6 loopback is not available on this system")
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            connection = http.client.HTTPConnection("::1", port, timeout=10)
            try:
                connection.request(
                    "GET",
                    "/api/health",
                    headers={"Host": f"[::1]:{port}", ACCESS_KEY_HEADER: server.access_key},
                )
                response = connection.getresponse()
                data = json.loads(response.read().decode("utf-8"))
                self.assertEqual(response.status, 200, data)
                self.assertTrue(data["ok"])
            finally:
                connection.close()
            self.assertTrue(cli._check_existing_server(port, server.access_key, f"http://[::1]:{port}/"))
        finally:
            server.shutdown()
            server.server_close()
            thread.join(5)


class OriginProtectionTests(ServerTestBase):
    def test_cross_origin_writes_are_refused(self):
        evil = {"Origin": "https://evil.example"}
        status, _headers, data = self.json_request("POST", "/api/runtime/vm/setup/cancel", {}, headers=evil)
        self.assertEqual(status, 403)
        self.assertEqual(data["error"]["code"], "cross_origin_blocked")
        status, _headers, data = self.json_request("POST", "/api/runtime/qemu/stop", headers=evil)
        self.assertEqual(status, 403)
        self.assertEqual(data["error"]["code"], "cross_origin_blocked")
        status, _headers, data = self.json_request(
            "POST",
            "/api/runtime/vm/setup/cancel",
            raw=b"{}",
            headers={"Origin": "https://evil.example", "Content-Type": "text/plain"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(data["error"]["code"], "cross_origin_blocked")
        status, _headers, data = self.json_request("PUT", "/api/settings", {"runtime": {}}, headers=evil)
        self.assertEqual(status, 403)
        self.assertEqual(data["error"]["code"], "cross_origin_blocked")
        status, _headers, data = self.json_request("DELETE", "/api/apps/aaaaaaaaaaaa", headers=evil)
        self.assertEqual(status, 403)
        self.assertEqual(data["error"]["code"], "cross_origin_blocked")
        status, _headers, data = self.json_request("POST", "/api/runtime/qemu/stop", headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(status, 403)
        self.assertEqual(data["error"]["code"], "cross_origin_blocked")
        status, _headers, data = self.json_request("POST", "/api/runtime/qemu/stop", headers={"Origin": "null"})
        self.assertEqual(status, 403)
        for headers in (
            {"Origin": "https://preview.example", "X-Forwarded-Host": "preview.example"},
            {"Origin": "https://preview.example", "Sec-Fetch-Site": "same-origin"},
        ):
            with self.subTest(headers=headers):
                status, _headers, data = self.json_request("POST", "/api/runtime/vm/setup/cancel", {}, headers=headers)
                self.assertEqual(status, 403)
                self.assertEqual(data["error"]["code"], "cross_origin_blocked")
        status, _headers, data = self.json_request("GET", "/api/runtime/vm/setup")
        self.assertEqual(status, 200)
        self.assertEqual(data["status"], "idle")

    def test_same_origin_and_non_browser_writes_are_allowed(self):
        for headers in (
            {"Origin": f"http://127.0.0.1:{self.port}"},
            {"Origin": f"http://localhost:{self.port}"},
            {"Origin": f"http://127.0.0.1:{self.port}", "Sec-Fetch-Site": "same-origin"},
            {},
        ):
            with self.subTest(headers=headers):
                status, _headers, data = self.json_request("POST", "/api/runtime/vm/setup/cancel", {}, headers=headers)
                self.assertEqual(status, 200, data)
                self.assertTrue(data["ok"])
                self.assertEqual(data["setup"]["status"], "idle")
        status, _headers, data = self.json_request("POST", "/api/runtime/vm/setup/cancel", {}, headers={"Origin": "http://127.0.0.1:9999"})
        self.assertEqual(status, 403)
        self.assertEqual(data["error"]["code"], "cross_origin_blocked")
        status, _headers, data = self.json_request(
            "POST",
            "/api/runtime/vm/setup/cancel",
            {},
            headers={"Origin": f"http://127.0.0.1:{self.port}", "Sec-Fetch-Site": "cross-site"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(data["error"]["code"], "cross_origin_blocked")

    def test_websocket_checks_origin(self):
        upgrade = {
            "Upgrade": "websocket",
            "Connection": "Upgrade",
            "Sec-WebSocket-Key": "dGhlIHNhbXBsZSBub25jZQ==",
            "Sec-WebSocket-Version": "13",
        }
        status, _headers, data = self.json_request("GET", "/ws/vnc", headers={**upgrade, "Origin": "https://evil.example"})
        self.assertEqual(status, 403)
        self.assertEqual(data["error"]["code"], "cross_origin_blocked")
        status, _headers, data = self.json_request("POST", "/ws/vnc", headers={**upgrade, "Origin": "https://evil.example"})
        self.assertEqual(status, 403)
        self.assertEqual(data["error"]["code"], "cross_origin_blocked")
        status, _headers, data = self.json_request("GET", "/ws/vnc", headers={**upgrade, "Origin": f"http://127.0.0.1:{self.port}"})
        self.assertEqual(status, 503)
        self.assertEqual(data["error"]["code"], "display_unavailable")


class SetupApiTests(ServerTestBase):
    EXPECTED_DOCTOR_IDS = {"platform", "dmg_reader", "openssh", "vm_setup", "qemu", "disk", "opencore", "ovmf", "recovery", "osk", "vm", "mac_login", "display", "library"}

    def test_settings_and_overview_find_managed_7zip(self):
        folder = self.data_dir / "tools" / "7zip"
        folder.mkdir(parents=True)
        exe = folder / "7z.exe"
        exe.write_bytes(b"MZ 7z")
        (folder / "7z.dll").write_bytes(b"MZ 7z dll")
        with mock.patch.dict(os.environ, {"MACRUNNER_7Z": ""}):
            settings = self.app.settings_payload()
            overview = self.app.overview(refresh=False)
        self.assertEqual(settings["tools"]["sevenzip"], str(exe))
        self.assertEqual(settings["tools"]["dmg_reader"], f"7-Zip ({exe})")
        self.assertEqual(overview["extractor"], f"7-Zip ({exe})")
        self.assertTrue(overview["dmg_reader_ready"])

    def test_overview_settings_and_doctor_for_fresh_install(self):
        status, _headers, overview = self.json_request("GET", "/api/overview")
        self.assertEqual(status, 200)
        self.assertIn("vm_setup", overview)
        runtime = overview["runtime"]
        self.assertEqual(runtime["mode"], "qemu")
        self.assertEqual(runtime["summary"], "Setup needed")
        self.assertIn("not set up yet", runtime["reason"])
        vm = runtime["vm"]
        self.assertFalse(vm["running"])
        self.assertFalse(vm["setup_ready"])
        self.assertEqual(vm["setup"]["status"], "idle")
        self.assertFalse(vm["setup"]["running"])
        self.assertFalse(vm["osk_configured"])
        self.assertFalse(vm["installer_exists"])
        vm_setup = overview["vm_setup"]
        self.assertEqual(vm_setup["status"], "idle")
        self.assertFalse(vm_setup["ready"])
        self.assertIsNone(overview["preflight"]["latest_all_apps"])
        self.assertNotIn("logs", vm_setup)
        self.assertNotIn("steps", vm_setup)
        self.assertEqual([item["id"] for item in vm_setup["macos_versions"]], ["sonoma", "sequoia", "tahoe"])

        status, _headers, settings = self.json_request("GET", "/api/settings")
        self.assertEqual(status, 200)
        self.assertEqual(settings["runtime"]["qemu"]["osk"], "")
        self.assertFalse(settings["runtime"]["qemu"]["osk_configured"])
        self.assertEqual(settings["runtime"]["qemu"]["vm_macos_version"], "")
        self.assertEqual(settings["paths"]["vm_dir"], str(self.data_dir / "vm"))
        self.assertEqual(settings["vm_setup"]["status"], "idle")
        for key in ("dmg_reader", "sevenzip", "ssh", "scp", "qemu"):
            self.assertIn(key, settings["tools"])

        status, _headers, doctor = self.json_request("GET", "/api/doctor")
        self.assertEqual(status, 200)
        self.assertEqual(set(doctor["summary"]), {"fails", "warns", "ok"})
        checks = {check["id"]: check for check in doctor["checks"]}
        self.assertTrue(self.EXPECTED_DOCTOR_IDS.issubset(checks), self.EXPECTED_DOCTOR_IDS - set(checks))
        self.assertEqual(checks["vm_setup"]["status"], "warn")
        self.assertIn("Prepare macOS VM", checks["vm_setup"]["fix"])
        for check_id in ("qemu", "disk", "opencore", "ovmf", "recovery", "osk"):
            self.assertEqual(checks[check_id]["status"], "fail", check_id)
            self.assertIn("Prepare macOS VM", checks[check_id]["fix"], check_id)

        status, _headers, doctor = self.json_request("GET", "/api/doctor?refresh=1")
        self.assertEqual(status, 200)
        self.assertIn("checks", doctor)

    def test_setup_get_validation_and_idle_cancel(self):
        status, _headers, data = self.json_request("GET", "/api/runtime/vm/setup")
        self.assertEqual(status, 200)
        self.assertEqual(data["status"], "idle")
        self.assertFalse(data["running"])
        self.assertFalse(data["ready"])
        self.assertEqual(data["default_macos_version"], "sonoma")
        self.assertEqual(data["default_disk_gb"], 80)
        self.assertEqual(data["disk_gb_range"], {"min": 32, "max": 1024})
        self.assertEqual(data["current_macos_version"], "")
        self.assertEqual([item["id"] for item in data["macos_versions"]], ["sonoma", "sequoia", "tahoe"])
        self.assertEqual([item["label"] for item in data["macos_versions"]], ["macOS Sonoma", "macOS Sequoia", "macOS Tahoe"])
        self.assertEqual(len(data["steps"]), 5)
        self.assertEqual([step["id"] for step in data["steps"]], ["qemu", "opencore", "recovery", "disk", "configure"])
        self.assertTrue(all(step["status"] == "pending" for step in data["steps"]))
        self.assertEqual(set(data["checks"]), {"qemu_installed", "qemu_path", "qemu_dir", "opencore_image", "opencore_exists", "disk_image", "disk_exists", "disk_bytes", "installer_image", "installer_exists", "installer_bytes", "ovmf_code", "ovmf_code_exists", "ovmf_vars", "ovmf_vars_exists", "osk_configured", "ready"})
        self.assertEqual(data["logs"], [])
        self.assertIsNone(data["error"])

        for body, expected_code in (
            ({"macos_version": "ventura"}, "invalid_macos_version"),
            ({"macos_version": "sonoma", "disk_gb": 5}, "invalid_disk_size"),
            ({"macos_version": "sonoma", "disk_gb": "big"}, "invalid_disk_size"),
            ({"macos_version": "sonoma", "disk_gb": 80, "force": "yes"}, "bad_request"),
            ({"macos_version": 12}, "invalid_macos_version"),
        ):
            with self.subTest(body=body):
                status, _headers, data = self.json_request("POST", "/api/runtime/vm/setup", body)
                self.assertEqual(status, 400)
                self.assertEqual(data["error"]["code"], expected_code)
        self.assertEqual(self.app.provisioner.status()["status"], "idle")

        status, _headers, data = self.json_request("POST", "/api/runtime/vm/setup/cancel")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertEqual(data["setup"]["status"], "idle")

    def test_setup_is_refused_while_vm_is_running(self):
        with mock.patch.object(self.app.qemu, "status", return_value={"running": True}):
            status, _headers, data = self.json_request("POST", "/api/runtime/vm/setup", {"macos_version": "sonoma", "disk_gb": 80, "force": False})
        self.assertEqual(status, 409)
        self.assertEqual(data["error"]["code"], "vm_running")
        self.assertIn("Stop the VM", data["error"]["message"])
        status, _headers, data = self.json_request("GET", "/api/runtime/vm/setup")
        self.assertEqual(data["status"], "idle")

    def test_setup_start_busy_overview_and_cancel(self):
        entered = threading.Event()
        release = threading.Event()

        def blocking_ensure_qemu(self, force):
            entered.set()
            while not release.is_set():
                if self._cancel.wait(0.02):
                    raise SetupCanceled()
            return {"qemu_dir": str(self.qemu_dir), "qemu_path": "", "qemu_img": "", "message": "fake"}

        with mock.patch.object(VmProvisioner, "_ensure_qemu", blocking_ensure_qemu):
            try:
                status, _headers, data = self.json_request("POST", "/api/runtime/vm/setup", {"macos_version": "tahoe", "disk_gb": 64})
                self.assertEqual(status, 202)
                self.assertTrue(data["ok"])
                setup = data["setup"]
                self.assertEqual(setup["status"], "running")
                self.assertTrue(setup["running"])
                self.assertEqual(setup["macos_version"], "tahoe")
                self.assertEqual(setup["macos_label"], "macOS Tahoe (26)")
                self.assertEqual(setup["disk_gb"], 64)
                self.assertEqual(setup["current_step"], "qemu")
                self.assertTrue(entered.wait(5))

                status, _headers, data = self.json_request("GET", "/api/runtime/vm/setup")
                self.assertEqual(status, 200)
                self.assertTrue(data["running"])
                self.assertEqual(data["status"], "running")
                self.assertEqual(data["steps"][0]["status"], "active")
                self.assertEqual(data["message"], "Checking for QEMU…")
                self.assertTrue(data["macos_label"].startswith("macOS Tahoe"))
                self.assertIn("Starting VM setup for macOS Tahoe (26) with a 64 GB disk.", data["logs"][0])

                status, _headers, overview = self.json_request("GET", "/api/overview")
                self.assertEqual(status, 200)
                self.assertEqual(overview["runtime"]["summary"], "Setting up VM")
                self.assertEqual(overview["runtime"]["reason"], "Checking for QEMU…")
                self.assertTrue(overview["runtime"]["vm"]["setup"]["running"])
                self.assertEqual(overview["vm_setup"]["status"], "running")
                self.assertTrue(overview["vm_setup"]["running"])

                status, _headers, doctor = self.json_request("GET", "/api/doctor")
                checks = {check["id"]: check for check in doctor["checks"]}
                self.assertEqual(checks["vm_setup"]["status"], "info")
                self.assertEqual(checks["vm_setup"]["detail"], "Checking for QEMU…")

                # A second start while busy is refused, even with invalid options.
                for body in ({"macos_version": "sonoma"}, {"macos_version": "tahoe", "disk_gb": 5}):
                    status, _headers, data = self.json_request("POST", "/api/runtime/vm/setup", body)
                    self.assertEqual(status, 409)
                    self.assertEqual(data["error"]["code"], "vm_setup_busy")

                status, _headers, data = self.json_request("POST", "/api/runtime/vm/setup/cancel")
                self.assertEqual(status, 200)
                self.assertTrue(data["ok"])
                self.assertIn(data["setup"]["status"], ("canceling", "canceled"))
                self.app.provisioner.wait(5)

                status, _headers, data = self.json_request("GET", "/api/runtime/vm/setup")
                self.assertEqual(data["status"], "canceled")
                self.assertFalse(data["running"])
                self.assertEqual(data["steps"][0]["status"], "canceled")
                status, _headers, overview = self.json_request("GET", "/api/overview")
                self.assertEqual(overview["runtime"]["summary"], "Setup needed")
                self.assertEqual(overview["vm_setup"]["status"], "canceled")
                self.assertFalse(overview["runtime"]["vm"]["setup"]["running"])
            finally:
                release.set()

    def test_ready_vm_overview_and_doctor(self):
        qdir = self.data_dir / "tools" / "qemu"
        (qdir / "share").mkdir(parents=True, exist_ok=True)
        (qdir / provision._qemu_image_name()).write_bytes(b"fake qemu")
        (qdir / "qemu-img").write_bytes(b"fake qemu-img")
        (qdir / "share" / "edk2-x86_64-code.fd").write_bytes(b"CODE" * 16)
        vm_dir = self.data_dir / "vm"
        vm_dir.mkdir(parents=True, exist_ok=True)
        disk = vm_dir / "macOS.qcow2"
        disk.write_bytes(b"QFI\xfb" + b"\x00" * 60)
        opencore = vm_dir / "OpenCore.img"
        opencore.write_bytes(b"\x00" * 512)
        installer = vm_dir / "BaseSystem.img"
        installer.write_bytes(b"\x00" * 1024)
        ovmf_vars = vm_dir / "OVMF_VARS.fd"
        ovmf_vars.write_bytes(b"\x00" * 64)
        osk = "READY-OSK-" + "A" * 54
        self.assertEqual(len(osk), 64)
        self.app.config_store.update(
            {
                "runtime": {
                    "mode": "qemu",
                    "qemu": {
                        "qemu_dir": str(qdir),
                        "disk_image": str(disk),
                        "opencore_image": str(opencore),
                        "installer_image": str(installer),
                        "ovmf_code": str(qdir / "share" / "edk2-x86_64-code.fd"),
                        "ovmf_vars": str(ovmf_vars),
                        "osk": osk,
                        "vm_macos_version": "sonoma",
                    },
                }
            }
        )

        status, _headers, overview = self.json_request("GET", "/api/overview")
        self.assertEqual(status, 200)
        runtime = overview["runtime"]
        self.assertEqual(runtime["summary"], "VM stopped")
        self.assertEqual(runtime["reason"], "The macOS VM is stopped.")
        vm = runtime["vm"]
        self.assertTrue(vm["setup_ready"])
        self.assertTrue(vm["osk_configured"])
        self.assertTrue(vm["installer_exists"])
        self.assertTrue(vm["ovmf_exists"])
        self.assertTrue(vm["opencore_exists"])
        self.assertFalse(vm["running"])
        self.assertEqual(vm["setup"]["status"], "idle")
        self.assertTrue(overview["vm_setup"]["ready"])
        self.assertEqual(overview["vm_setup"]["current_macos_version"], "sonoma")

        status, _headers, settings = self.json_request("GET", "/api/settings")
        self.assertNotIn(osk, json.dumps(settings))
        self.assertEqual(settings["runtime"]["qemu"]["osk"], "")
        self.assertTrue(settings["runtime"]["qemu"]["osk_configured"])
        self.assertEqual(settings["runtime"]["qemu"]["vm_macos_version"], "sonoma")

        status, _headers, data = self.json_request("GET", "/api/runtime/qemu/command")
        self.assertEqual(status, 200)
        self.assertNotIn(osk, data["command"])
        self.assertIn("osk=***", data["command"])
        self.assertIn("-machine", data["command"])
        self.assertIn("q35,accel=whpx", data["command"])

        status, _headers, data = self.json_request("GET", "/api/runtime/vm/setup")
        self.assertEqual(status, 200)
        self.assertTrue(data["ready"])
        self.assertEqual(data["current_macos_version"], "sonoma")
        self.assertTrue(data["checks"]["ready"])

        status, _headers, doctor = self.json_request("GET", "/api/doctor?refresh=1")
        self.assertEqual(status, 200)
        self.assertNotIn(osk, json.dumps(doctor))
        checks = {check["id"]: check for check in doctor["checks"]}
        self.assertEqual(checks["vm_setup"]["status"], "ok")
        self.assertEqual(checks["vm_setup"]["detail"], "The local macOS VM is ready to start.")
        for check_id in ("qemu", "disk", "opencore", "ovmf", "recovery", "osk"):
            self.assertEqual(checks[check_id]["status"], "ok", check_id)
        self.assertNotEqual(checks["vm"]["status"], "ok")

    def test_settings_update_redaction_and_validation(self):
        secret = "TESTSECRET-" + "Q" * 53
        self.assertEqual(len(secret), 64)
        payload = {
            "runtime": {
                "mode": "qemu",
                "qemu": {
                    "osk": "  " + secret[:30] + "\n" + secret[30:] + "  ",
                    "vm_macos_version": "sequoia",
                    "installer_image": "vm/BaseSystem.img",
                    "cpu_cores": 8,
                },
            }
        }
        status, _headers, data = self.json_request("PUT", "/api/settings", payload)
        self.assertEqual(status, 200)
        qemu = data["runtime"]["qemu"]
        self.assertEqual(qemu["osk"], "")
        self.assertTrue(qemu["osk_configured"])
        self.assertEqual(qemu["vm_macos_version"], "sequoia")
        self.assertEqual(qemu["installer_image"], "vm/BaseSystem.img")
        self.assertEqual(qemu["cpu_cores"], 8)
        raw_settings = self.request("GET", "/api/settings")[2]
        self.assertNotIn(secret.encode(), raw_settings)
        raw_overview = self.request("GET", "/api/overview")[2]
        self.assertNotIn(secret.encode(), raw_overview)
        raw_command = self.request("GET", "/api/runtime/qemu/command")[2]
        self.assertNotIn(secret.encode(), raw_command)
        self.assertIn(b"osk=***", raw_command)
        on_disk = json.loads((self.data_dir / "config.json").read_text())
        self.assertEqual(on_disk["runtime"]["qemu"]["osk"], secret)

        status, _headers, data = self.json_request("GET", "/api/runtime/vm/setup")
        self.assertEqual(data["current_macos_version"], "sequoia")

        # Empty OSK keeps the stored value; clear_osk removes it.
        status, _headers, data = self.json_request("PUT", "/api/settings", {"runtime": {"qemu": {"osk": "", "memory_mb": 12288}}})
        self.assertEqual(status, 200)
        self.assertTrue(data["runtime"]["qemu"]["osk_configured"])
        self.assertEqual(json.loads((self.data_dir / "config.json").read_text())["runtime"]["qemu"]["osk"], secret)
        self.assertEqual(data["runtime"]["qemu"]["memory_mb"], 12288)
        status, _headers, data = self.json_request("PUT", "/api/settings", {"runtime": {"qemu": {"osk": ""}}, "clear_osk": True})
        self.assertEqual(status, 200)
        self.assertFalse(data["runtime"]["qemu"]["osk_configured"])
        self.assertEqual(json.loads((self.data_dir / "config.json").read_text())["runtime"]["qemu"]["osk"], "")

        for body, expected_code in (
            ({"runtime": {"qemu": {"vm_macos_version": "ventura"}}}, "invalid_settings"),
            ({"runtime": {"qemu": {"osk": "X" * 300}}}, "invalid_settings"),
            ({"runtime": {"qemu": {"accelerator": "hax"}}}, "invalid_settings"),
            ({"runtime": {"qemu": {"ovmf_code": "/only/code.fd"}}}, "invalid_settings"),
            ({"runtime": {"qemu": {"osk": 5}}}, "invalid_settings"),
            ({"qemu": {"osk": secret}}, "invalid_settings"),
        ):
            with self.subTest(body=body):
                status, _headers, data = self.json_request("PUT", "/api/settings", body)
                self.assertEqual(status, 400)
                self.assertEqual(data["error"]["code"], expected_code)

    def test_qemu_start_reports_missing_setup(self):
        with mock.patch("macrunner.qemu.find_qemu", return_value=None):
            status, _headers, data = self.json_request("POST", "/api/runtime/qemu/start")
        self.assertEqual(status, 409)
        self.assertEqual(data["error"]["code"], "qemu_missing")
        self.assertIn("Prepare macOS VM", data["error"]["message"])
        status, _headers, data = self.json_request("POST", "/api/runtime/qemu/stop")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertFalse(data["was_running"])


class UploadApiTests(ServerTestBase):
    def test_file_upload_flow_and_name_sanitizing(self):
        status, _headers, data = self.json_request("POST", "/api/install/begin", {"kind": "file", "filename": "..\\..\\My App.dmg"})
        self.assertEqual(status, 200)
        self.assertEqual(data["filename"], "My App.dmg")
        self.assertEqual(data["kind"], "file")
        session_id = data["session_id"]
        self.assertRegex(session_id, r"^[a-f0-9]{24}$")
        self.assertGreater(data["max_bytes"], 0)

        status, _headers, data = self.json_request(
            "PUT",
            f"/api/install/upload/{session_id}",
            raw=b"fake dmg bytes",
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(status, 200)
        self.assertEqual(data, {"ok": True, "received": 14})
        stored = self.data_dir / "tmp" / "uploads" / session_id / "files" / "My App.dmg"
        self.assertEqual(stored.read_bytes(), b"fake dmg bytes")

    def test_invalid_upload_requests(self):
        for body, expected_code in (
            ({"kind": "zip", "filename": "app.zip"}, "invalid_upload"),
            ({"kind": "file", "filename": ""}, "invalid_filename"),
            ({"kind": "file", "filename": "   "}, "invalid_filename"),
        ):
            status, _headers, data = self.json_request("POST", "/api/install/begin", body)
            self.assertEqual(status, 400, body)
            self.assertEqual(data["error"]["code"], expected_code)

        status, _headers, data = self.json_request("PUT", "/api/install/upload/" + "a" * 24, raw=b"x")
        self.assertEqual(status, 404)
        self.assertEqual(data["error"]["code"], "upload_not_found")
        status, _headers, data = self.json_request("PUT", "/api/install/upload/bad-id", raw=b"x")
        self.assertEqual(status, 404)

    def test_folder_upload_path_traversal_is_blocked(self):
        status, _headers, data = self.json_request("POST", "/api/install/begin", {"kind": "folder", "filename": "My.app"})
        self.assertEqual(status, 200)
        session_id = data["session_id"]
        files_dir = self.data_dir / "tmp" / "uploads" / session_id / "files"

        for bad_path in ("../evil.txt", "%2e%2e/evil.txt", "/etc/passwd", "Contents/../../evil.txt", "a%00b"):
            status, _headers, data = self.json_request(
                "PUT",
                f"/api/install/upload/{session_id}?path={bad_path}",
                raw=b"evil",
                headers={"Content-Type": "application/octet-stream"},
            )
            self.assertEqual(status, 400, bad_path)
            self.assertEqual(data["error"]["code"], "invalid_path", bad_path)
        self.assertEqual([path for path in files_dir.rglob("*") if path.is_file()], [])
        self.assertFalse((self.data_dir / "tmp" / "uploads" / "evil.txt").exists())

        status, _headers, data = self.json_request(
            "PUT",
            f"/api/install/upload/{session_id}?path=Contents/Info.plist",
            raw=b"<plist/>",
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(status, 200)
        self.assertEqual((files_dir / "Contents" / "Info.plist").read_bytes(), b"<plist/>")


def _write_fake_qemu_exe(exe: Path) -> None:
    """Write a fake QEMU that stays alive with the expected process name."""
    if os.name != "nt":
        exe.write_text(f"#!{sys.executable}\nimport time\ntime.sleep(30)\n")
        exe.chmod(0o755)
        return
    windows = Path(os.environ.get("WINDIR", r"C:\Windows"))
    candidates = [
        windows / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe",
        windows / "Microsoft.NET" / "Framework" / "v4.0.30319" / "csc.exe",
        shutil.which("csc.exe"),
        shutil.which("csc"),
    ]
    compiler = next((Path(item) for item in candidates if item and Path(item).is_file()), None)
    if compiler is None:
        raise AssertionError("The Windows fake QEMU test needs the .NET Framework C# compiler (csc.exe).")
    source = exe.with_suffix(".cs")
    source.write_text(
        "using System.Threading;\n"
        "class Program {\n"
        "    static int Main(string[] args) {\n"
        "        Thread.Sleep(300000);\n"
        "        return 0;\n"
        "    }\n"
        "}\n",
        encoding="utf-8",
    )
    try:
        result = subprocess.run(
            [str(compiler), "/nologo", "/target:exe", f"/out:{exe}", str(source)],
            capture_output=True,
            text=True,
            timeout=60,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    finally:
        source.unlink(missing_ok=True)
    if result.returncode != 0 or not exe.is_file():
        detail = (result.stderr or result.stdout or "").strip()
        raise AssertionError(f"Could not build the fake QEMU executable for Windows: {detail or result.returncode}")


class FakeQemuLifecycleTests(ServerTestBase):
    def tearDown(self):
        try:
            self.app.qemu.stop(self.app.config_store.load(), timeout=0.1)
        except Exception:
            pass
        finally:
            super().tearDown()

    @mock.patch("macrunner.power.ensure_process_watcher")
    def test_start_overview_and_stop_fake_qemu(self, ensure_watcher):
        qdir = self.data_dir / "tools" / "qemu"
        (qdir / "share").mkdir(parents=True, exist_ok=True)
        exe = qdir / provision._qemu_image_name()
        _write_fake_qemu_exe(exe)
        (qdir / "share" / "edk2-x86_64-code.fd").write_bytes(b"CODE" * 16)
        vm_dir = self.data_dir / "vm"
        vm_dir.mkdir(parents=True, exist_ok=True)
        disk = vm_dir / "macOS.qcow2"
        disk.write_bytes(b"QFI\xfb" + b"\x00" * 60)
        opencore = vm_dir / "OpenCore.img"
        opencore.write_bytes(b"\x00" * 512)
        installer = vm_dir / "BaseSystem.img"
        installer.write_bytes(b"\x00" * 1024)
        ovmf_vars = vm_dir / "OVMF_VARS.fd"
        ovmf_vars.write_bytes(b"\x00" * 64)
        self.app.config_store.update(
            {
                "runtime": {
                    "qemu": {
                        "qemu_dir": str(qdir),
                        "disk_image": str(disk),
                        "opencore_image": str(opencore),
                        "installer_image": str(installer),
                        "ovmf_code": str(qdir / "share" / "edk2-x86_64-code.fd"),
                        "ovmf_vars": str(ovmf_vars),
                        "osk": "LIFECYCLE-OSK-" + "B" * 50,
                    }
                }
            }
        )
        self.assertEqual(len("LIFECYCLE-OSK-" + "B" * 50), 64)

        status, _headers, data = self.json_request("POST", "/api/runtime/qemu/start")
        self.assertEqual(status, 200, data)
        self.assertTrue(data["ok"])
        self.assertFalse(data["already_running"])
        self.assertTrue(data["running"])
        pid = data["pid"]
        self.assertIsInstance(pid, int)
        runtime = data["runtime"]
        self.assertTrue(runtime["vm"]["running"])
        self.assertEqual(runtime["summary"], "Mac not answering")
        self.assertEqual(runtime["vm"]["pid"], pid)

        status, _headers, overview = self.json_request("GET", "/api/overview")
        self.assertTrue(overview["runtime"]["vm"]["running"])
        self.assertEqual(overview["counts"]["apps"], 0)
        state = json.loads((self.data_dir / "vm_state.json").read_text())
        self.assertEqual(state["pid"], pid)
        self.assertTrue(ensure_watcher.called)
        self.assertEqual(ensure_watcher.call_args_list[0].args, (pid, "MacRunner macOS VM is running"))
        self.assertEqual(
            ensure_watcher.call_args_list[0].kwargs.get("lock_path"), self.data_dir / "vm" / "power_watch.lock"
        )
        self.assertNotIn("LIFECYCLE-OSK-", state["command"])
        self.assertIn("osk=***", state["command"])

        status, _headers, data = self.json_request("POST", "/api/runtime/qemu/start")
        self.assertEqual(status, 200)
        self.assertTrue(data["already_running"])
        self.assertTrue(ensure_watcher.call_count >= 2)

        status, _headers, data = self.json_request("GET", "/api/runtime/qemu/logs")
        self.assertEqual(status, 200)
        self.assertIn("logs", data)

        status, _headers, data = self.json_request("POST", "/api/runtime/qemu/stop", {"timeout_seconds": 0.2})
        self.assertEqual(status, 200, data)
        self.assertTrue(data["ok"])
        self.assertTrue(data["stopped"])
        self.assertTrue(data["was_running"])
        self.assertEqual(data["shutdown"], "forced")
        self.assertTrue(data["forced"])
        self.assertEqual(data["timeout_seconds"], 0.2)
        self.assertFalse(self.data_dir.joinpath("vm_state.json").exists())

        status, _headers, overview = self.json_request("GET", "/api/overview")
        self.assertFalse(overview["runtime"]["vm"]["running"])
        self.assertEqual(overview["runtime"]["summary"], "VM stopped")


class OfflineImportAndProxyApiTests(ServerTestBase):
    def _make_import_folder(self) -> Path:
        root = self.data_dir / "existing-vm"
        vm = root / "vm"
        vm.mkdir(parents=True)
        disk = vm / "macOS.qcow2"
        disk.write_bytes(b"QFI\xfb" + b"\x00" * 20 + (96 * 1024 ** 3).to_bytes(8, "big") + b"disk")
        (vm / "OpenCore.img").write_bytes(b"opencore" * 64)
        (vm / "BaseSystem.img").write_bytes(b"installer" * 128)
        qdir = root / "tools" / "qemu"
        (qdir / "share").mkdir(parents=True)
        (qdir / provision._qemu_image_name()).write_bytes(b"fake qemu")
        (qdir / "qemu-img").write_bytes(b"fake qemu-img")
        (qdir / "share" / "edk2-x86_64-code.fd").write_bytes(b"CODE" * 32)
        return root

    def test_proxy_settings_are_redacted_saved_and_cleared(self):
        status, _headers, settings = self.json_request("GET", "/api/settings")
        self.assertEqual(status, 200)
        self.assertEqual(settings["network"], {"proxy_url": "", "proxy_username": "", "proxy_password": "", "no_proxy": "", "proxy_password_configured": False})

        secret = "PROXY-SECRET-value"
        payload = {
            "runtime": {},
            "network": {
                "proxy_url": "http://127.0.0.1:8080",
                "proxy_username": "alice",
                "proxy_password": secret,
                "no_proxy": "localhost, .corp.example",
            },
        }
        status, _headers, data = self.json_request("PUT", "/api/settings", payload)
        self.assertEqual(status, 200, data)
        self.assertNotIn(secret, json.dumps(data))
        self.assertEqual(data["network"]["proxy_url"], "http://127.0.0.1:8080")
        self.assertEqual(data["network"]["proxy_username"], "alice")
        self.assertEqual(data["network"]["proxy_password"], "")
        self.assertTrue(data["network"]["proxy_password_configured"])
        self.assertEqual(data["network"]["no_proxy"], "localhost, .corp.example")
        self.assertEqual(self.app.config_store.load()["network"]["proxy_password"], secret)

        status, _headers, _raw = self.request("GET", "/api/settings")
        self.assertEqual(status, 200)
        self.assertNotIn(secret.encode(), _raw)
        status, _headers, _raw = self.request("GET", "/api/diagnostics")
        self.assertEqual(status, 200)
        self.assertNotIn(secret.encode(), _raw)
        diagnostics = json.loads(_raw.decode("utf-8"))
        self.assertEqual(diagnostics["settings"]["network"]["proxy_password"], "")
        self.assertTrue(diagnostics["settings"]["network"]["proxy_password_configured"])
        self.assertIn("proxy password", diagnostics["note"])

        keep = {
            "runtime": {},
            "network": {
                "proxy_url": "http://127.0.0.1:8080",
                "proxy_username": "alice",
                "proxy_password": "",
                "no_proxy": "localhost",
            },
        }
        status, _headers, data = self.json_request("PUT", "/api/settings", keep)
        self.assertEqual(status, 200, data)
        self.assertTrue(data["network"]["proxy_password_configured"])
        self.assertEqual(self.app.config_store.load()["network"]["proxy_password"], secret)

        clear = {"runtime": {}, "network": {"proxy_url": "http://127.0.0.1:8080", "proxy_username": "alice", "proxy_password": ""}, "clear_proxy_password": True}
        status, _headers, data = self.json_request("PUT", "/api/settings", clear)
        self.assertEqual(status, 200, data)
        self.assertEqual(data["network"]["proxy_username"], "")
        self.assertEqual(data["network"]["proxy_password"], "")
        self.assertFalse(data["network"]["proxy_password_configured"])
        self.assertEqual(self.app.config_store.load()["network"]["proxy_password"], "")

        for network in (
            {"proxy_url": "https://proxy.example:8080"},
            {"proxy_url": "http://proxy.example:8080/path"},
            {"proxy_url": "http://proxy.example:8080", "proxy_username": "alice"},
            {"proxy_url": "http://proxy.example:8080", "no_proxy": "bad/host"},
        ):
            with self.subTest(network=network):
                status, _headers, data = self.json_request("PUT", "/api/settings", {"runtime": {}, "network": network})
                self.assertEqual(status, 400)
                self.assertEqual(data["error"]["code"], "invalid_settings")

    def test_import_existing_vm_api_flow(self):
        root = self._make_import_folder()
        disk_before = (root / "vm" / "macOS.qcow2").read_bytes()
        status, _headers, data = self.json_request(
            "POST",
            "/api/runtime/vm/import",
            {"path": str(root), "macos_version": "sequoia"},
        )
        self.assertEqual(status, 200, data)
        self.assertTrue(data["ok"])
        setup = data["setup"]
        self.assertEqual(setup["status"], "done")
        self.assertTrue(setup["ready"])
        self.assertEqual(setup["macos_version"], "sequoia")
        self.assertEqual(setup["disk_gb"], 96)
        self.assertTrue(all(step["status"] == "done" for step in setup["steps"]))
        self.assertIn("Imported existing VM files", setup["logs"][0])

        cfg = self.app.config_store.load()
        qemu = cfg["runtime"]["qemu"]
        self.assertEqual(qemu["disk_image"], str((root / "vm" / "macOS.qcow2").resolve()))
        self.assertEqual(qemu["opencore_image"], str((root / "vm" / "OpenCore.img").resolve()))
        self.assertEqual(qemu["installer_image"], str((root / "vm" / "BaseSystem.img").resolve()))
        self.assertEqual(qemu["qemu_dir"], str((root / "tools" / "qemu").resolve()))
        self.assertEqual(qemu["ovmf_code"], str((root / "tools" / "qemu" / "share" / "edk2-x86_64-code.fd").resolve()))
        self.assertEqual(qemu["ovmf_vars"], str((self.data_dir / "vm" / "OVMF_VARS.fd").resolve()))
        self.assertEqual(qemu["vm_macos_version"], "sequoia")
        self.assertEqual(qemu["osk"], provision.DEFAULT_OSK)
        self.assertEqual((root / "vm" / "macOS.qcow2").read_bytes(), disk_before)
        self.assertTrue((root / "vm" / "macOS.qcow2").is_file())
        self.assertTrue((self.data_dir / "vm" / "OVMF_VARS.fd").is_file())

        status, _headers, settings = self.json_request("GET", "/api/settings")
        self.assertEqual(status, 200)
        self.assertEqual(settings["runtime"]["qemu"]["vm_macos_version"], "sequoia")
        self.assertTrue(settings["vm_setup"]["ready"])
        status, _headers, overview = self.json_request("GET", "/api/overview")
        self.assertEqual(status, 200)
        self.assertTrue(overview["runtime"]["vm"]["setup_ready"])

    def test_import_existing_vm_api_errors(self):
        status, _headers, data = self.json_request("POST", "/api/runtime/vm/import", {})
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "bad_request")
        status, _headers, data = self.json_request("POST", "/api/runtime/vm/import", {"path": 5})
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "bad_request")
        status, _headers, data = self.json_request("POST", "/api/runtime/vm/import", {"path": str(self.data_dir / "missing")})
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "import_source_missing")

        root = self._make_import_folder()
        status, _headers, data = self.json_request("POST", "/api/runtime/vm/import", {"path": str(root), "macos_version": "ventura"})
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "invalid_macos_version")
        status, _headers, data = self.json_request("POST", "/api/runtime/vm/import", {"path": str(root), "macos_version": 5})
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "invalid_macos_version")
        status, _headers, data = self.json_request("POST", "/api/runtime/vm/import", {"path": str(root), "macos_version": ""})
        self.assertEqual(status, 200, data)

        missing_root = self.data_dir / "incomplete"
        (missing_root / "vm").mkdir(parents=True)
        (missing_root / "vm" / "macOS.qcow2").write_bytes(b"QFI\xfb" + b"\x00" * 32)
        config_before = self.app.config_store.load()
        status, _headers, data = self.json_request("POST", "/api/runtime/vm/import", {"path": str(missing_root)})
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "import_incomplete")
        self.assertEqual(self.app.config_store.load(), config_before)

        with mock.patch.object(self.app.qemu, "status", return_value={"running": True}):
            status, _headers, data = self.json_request("POST", "/api/runtime/vm/import", {"path": str(root)})
        self.assertEqual(status, 409)
        self.assertEqual(data["error"]["code"], "vm_running")

        self.assertTrue(self.app.vm_gate.acquire("backup"))
        try:
            status, _headers, data = self.json_request("POST", "/api/runtime/vm/import", {"path": str(root)})
            self.assertEqual(status, 409)
            self.assertEqual(data["error"]["code"], "vm_busy")
        finally:
            self.app.vm_gate.release("backup")


class DailyUseSettingsApiTests(ServerTestBase):
    def test_daily_use_settings_defaults_update_and_validation(self):
        registry = FakeStartupRegistry()
        tray_sync = mock.Mock()
        self.app.tray_sync = tray_sync
        with mock.patch("macrunner.startup.default_registry", return_value=registry):
            status, _headers, settings = self.json_request("GET", "/api/settings")
            self.assertEqual(status, 200)
            runtime = settings["runtime"]
            self.assertFalse(runtime["auto_start_vm"])
            self.assertFalse(runtime["auto_connect_display"])
            self.assertFalse(runtime["stop_vm_on_exit"])
            self.assertFalse(runtime["start_at_sign_in"])
            self.assertTrue(settings["startup"]["supported"])
            self.assertFalse(settings["startup"]["registered"])
            self.assertFalse(settings["startup"]["matches"])
            self.assertEqual(settings["startup"]["value_name"], "MacRunner")
            self.assertIn("serve --tray --no-browser", settings["startup"]["command"])
            self.assertIsNone(registry.value)

            status, _headers, data = self.json_request(
                "PUT",
                "/api/settings",
                {
                    "runtime": {
                        "auto_start_vm": True,
                        "auto_connect_display": True,
                        "stop_vm_on_exit": True,
                        "start_at_sign_in": True,
                    }
                },
            )
            self.assertEqual(status, 200, data)
            runtime = data["runtime"]
            self.assertTrue(runtime["auto_start_vm"])
            self.assertTrue(runtime["auto_connect_display"])
            self.assertTrue(runtime["stop_vm_on_exit"])
            self.assertTrue(runtime["start_at_sign_in"])
            self.assertTrue(data["startup"]["registered"])
            self.assertTrue(data["startup"]["matches"])
            self.assertEqual(registry.value, data["startup"]["command"])
            tray_sync.assert_called_once_with(True, 0)
            stored = self.app.config_store.load()["runtime"]
            self.assertTrue(stored["auto_start_vm"])
            self.assertTrue(stored["auto_connect_display"])
            self.assertTrue(stored["stop_vm_on_exit"])
            self.assertTrue(stored["start_at_sign_in"])

            status, _headers, data = self.json_request("PUT", "/api/settings", {"runtime": {"auto_connect_display": False}})
            self.assertEqual(status, 200, data)
            runtime = data["runtime"]
            self.assertTrue(runtime["auto_start_vm"])
            self.assertFalse(runtime["auto_connect_display"])
            self.assertTrue(runtime["stop_vm_on_exit"])
            self.assertTrue(runtime["start_at_sign_in"])
            self.assertEqual(registry.value, data["startup"]["command"])
            self.assertEqual(tray_sync.call_args_list[-1], mock.call(True, 0))

            for field in ("auto_start_vm", "auto_connect_display", "stop_vm_on_exit", "start_at_sign_in"):
                for value in ("yes", 1, None):
                    with self.subTest(field=field, value=value):
                        status, _headers, data = self.json_request("PUT", "/api/settings", {"runtime": {field: value}})
                        self.assertEqual(status, 400)
                        self.assertEqual(data["error"]["code"], "invalid_settings")
            stored = self.app.config_store.load()["runtime"]
            self.assertTrue(stored["auto_start_vm"])
            self.assertFalse(stored["auto_connect_display"])
            self.assertTrue(stored["stop_vm_on_exit"])
            self.assertTrue(stored["start_at_sign_in"])

            status, _headers, data = self.json_request("PUT", "/api/settings", {"runtime": {"start_at_sign_in": False}})
            self.assertEqual(status, 200, data)
            self.assertFalse(data["runtime"]["start_at_sign_in"])
            self.assertFalse(data["startup"]["registered"])
            self.assertIsNone(registry.value)
            self.assertFalse(self.app.config_store.load()["runtime"]["start_at_sign_in"])
            self.assertTrue(self.app.config_store.load()["runtime"]["auto_start_vm"])
            self.assertEqual([call.args for call in tray_sync.call_args_list], [(True, 0), (True, 0), (False, 0)])

    def test_start_at_sign_in_failures_do_not_save_the_setting(self):
        unsupported = FakeStartupRegistry(supported=False)
        with mock.patch("macrunner.startup.default_registry", return_value=unsupported):
            status, _headers, data = self.json_request("PUT", "/api/settings", {"runtime": {"start_at_sign_in": True}})
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "startup_unsupported")
        self.assertIn("Windows only", data["error"]["message"])
        self.assertFalse(self.app.config_store.load()["runtime"]["start_at_sign_in"])
        self.assertEqual(unsupported.calls, [])

        failing = FakeStartupRegistry(write_error=OSError("access denied"))
        tray_sync = mock.Mock()
        self.app.tray_sync = tray_sync
        with mock.patch("macrunner.startup.default_registry", return_value=failing):
            status, _headers, data = self.json_request("PUT", "/api/settings", {"runtime": {"start_at_sign_in": True}})
        self.assertEqual(status, 500)
        self.assertEqual(data["error"]["code"], "startup_failed")
        self.assertIn("access denied", data["error"]["message"])
        self.assertFalse(self.app.config_store.load()["runtime"]["start_at_sign_in"])
        self.assertIsNone(failing.value)
        self.assertFalse((self.data_dir / "config.json").exists())
        tray_sync.assert_not_called()


class NewFeatureApiTests(ServerTestBase):
    def _seed_disk(self) -> Path:
        disk = self.data_dir / "vm" / "macOS.qcow2"
        disk.parent.mkdir(parents=True, exist_ok=True)
        disk.write_bytes(b"QFI\xfb" + b"old-disk-data" * 8)
        self.app.config_store.update({"runtime": {"qemu": {"disk_image": str(disk), "disk_format": "qcow2"}}})
        return disk

    def test_backup_api_flow(self):
        disk = self._seed_disk()
        old_bytes = disk.read_bytes()
        status, _headers, data = self.json_request("GET", "/api/runtime/vm/backups")
        self.assertEqual(status, 200)
        self.assertEqual(data["backups"], [])
        self.assertEqual(data["total_bytes"], 0)
        self.assertEqual(data["storage"]["used_bytes"], 0)
        self.assertEqual(data["storage"]["keep_count"], 5)
        self.assertEqual(data["storage"]["limit_bytes"], 0)
        self.assertFalse(data["storage"]["over_limit"])

        status, _headers, data = self.json_request("POST", "/api/runtime/vm/backups", {"label": "Before update"})
        self.assertEqual(status, 200, data)
        backup = data["backup"]
        self.assertEqual(backup["label"], "Before update")
        self.assertEqual(backup["bytes"], len(old_bytes))
        self.assertEqual(backup["sha256"], hashlib.sha256(old_bytes).hexdigest())
        self.assertEqual(len(data["backups"]), 1)
        self.assertEqual(data["total_bytes"], len(old_bytes))
        self.assertEqual(data["storage"]["used_bytes"], len(old_bytes))

        disk.write_bytes(b"QFI\xfb" + b"changed-disk" * 8)
        status, _headers, data = self.json_request("POST", f"/api/runtime/vm/backups/{backup['id']}/restore", {})
        self.assertEqual(status, 200, data)
        self.assertEqual(data["restored"]["id"], backup["id"])
        self.assertTrue(data["checksum"]["verified"])
        self.assertEqual(data["checksum"]["sha256"], backup["sha256"])
        safety = data["safety_backup"]
        self.assertIsNotNone(safety)
        self.assertTrue(safety["automatic"])
        self.assertEqual(len(data["backups"]), 2)
        self.assertEqual(disk.read_bytes(), old_bytes)

        status, _headers, data = self.json_request("DELETE", f"/api/runtime/vm/backups/{safety['id']}")
        self.assertEqual(status, 200, data)
        self.assertEqual(data["removed_backup"]["id"], safety["id"])
        self.assertEqual(len(data["backups"]), 1)

        status, _headers, data = self.json_request("DELETE", "/api/runtime/vm/backups/20990101-000000-abcdef")
        self.assertEqual(status, 404)
        self.assertEqual(data["error"]["code"], "backup_not_found")
        status, _headers, data = self.json_request("POST", "/api/runtime/vm/backups", {"label": "x" * 81})
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "invalid_backup_label")
        with mock.patch.object(self.app.qemu, "status", return_value={"running": True}):
            status, _headers, data = self.json_request("POST", "/api/runtime/vm/backups", {})
        self.assertEqual(status, 409)
        self.assertEqual(data["error"]["code"], "vm_running")

    def test_backup_restore_api_rejects_tampered_and_legacy_backups(self):
        disk = self._seed_disk()
        old_bytes = disk.read_bytes()
        status, _headers, data = self.json_request("POST", "/api/runtime/vm/backups", {"label": "Original"})
        self.assertEqual(status, 200, data)
        backup = data["backup"]
        backup_disk = self.app.backups.backups_dir / backup["id"] / "disk.qcow2"
        backup_disk.write_bytes(old_bytes[:-1] + bytes([old_bytes[-1] ^ 0xFF]))
        changed = b"QFI\xfb" + b"changed-after-tamper" * 8
        disk.write_bytes(changed)

        status, _headers, data = self.json_request("POST", f"/api/runtime/vm/backups/{backup['id']}/restore", {})
        self.assertEqual(status, 409)
        self.assertEqual(data["error"]["code"], "backup_checksum_mismatch")
        self.assertIn("checksum", data["error"]["message"].lower())
        self.assertEqual(disk.read_bytes(), changed)
        self.assertEqual([item["id"] for item in self.app.backups.list()], [backup["id"]])

        meta_path = self.app.backups.backups_dir / backup["id"] / "meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta.pop("sha256")
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        status, _headers, data = self.json_request(
            "POST", f"/api/runtime/vm/backups/{backup['id']}/restore", {"background": True}
        )
        self.assertEqual(status, 409)
        self.assertEqual(data["error"]["code"], "backup_checksum_missing")
        self.assertIn("no saved SHA-256 checksum", data["error"]["message"])
        self.assertEqual(disk.read_bytes(), changed)
        self.assertEqual([item["id"] for item in self.app.backups.list()], [backup["id"]])

    def test_backup_and_restore_api_free_space_checks(self):
        disk = self._seed_disk()
        old_bytes = disk.read_bytes()
        with mock.patch("macrunner.backups.disk_free_bytes", return_value=len(old_bytes)):
            status, _headers, data = self.json_request("POST", "/api/runtime/vm/backups", {"label": "No room"})
        self.assertEqual(status, 409)
        self.assertEqual(data["error"]["code"], "insufficient_space")
        self.assertIn("Not enough free disk space", data["error"]["message"])
        self.assertEqual(self.app.backups.list(), [])

        status, _headers, data = self.json_request("POST", "/api/runtime/vm/backups", {"label": "Original"})
        self.assertEqual(status, 200, data)
        backup = data["backup"]
        new_bytes = b"QFI\xfb" + b"changed-disk" * 10
        disk.write_bytes(new_bytes)
        required = len(old_bytes) + len(new_bytes) + FREE_SPACE_MARGIN
        with mock.patch("macrunner.backups.disk_free_bytes", return_value=required - 1):
            status, _headers, data = self.json_request("POST", f"/api/runtime/vm/backups/{backup['id']}/restore", {})
        self.assertEqual(status, 409)
        self.assertEqual(data["error"]["code"], "insufficient_space")
        self.assertIn("safety backup", data["error"]["message"])
        self.assertEqual(disk.read_bytes(), new_bytes)
        self.assertEqual([item["id"] for item in self.app.backups.list()], [backup["id"]])

    def test_background_backup_progress_and_cancel_api(self):
        disk = self._seed_disk()
        old_bytes = disk.read_bytes()
        started = threading.Event()
        original_copy = VMBackupManager._copy_disk

        def blocking_copy(source, destination, *, progress=None, cancel=None):
            if progress is not None:
                progress(1, source.stat().st_size)
            started.set()
            if cancel is not None:
                cancel.wait(5)
            original_copy(source, destination, progress=progress, cancel=cancel)

        with mock.patch.object(VMBackupManager, "_copy_disk", staticmethod(blocking_copy)):
            status, _headers, data = self.json_request(
                "POST", "/api/runtime/vm/backups", {"label": "Slow backup", "background": True}
            )
            self.assertEqual(status, 202, data)
            self.assertEqual(data["operation"]["action"], "backup")
            self.assertTrue(started.wait(5))

            status, _headers, data = self.json_request("GET", "/api/runtime/vm/backups")
            self.assertEqual(status, 200)
            operation = data["operation"]
            self.assertEqual(operation["status"], "running")
            self.assertEqual(operation["action"], "backup")
            self.assertEqual(operation["label"], "Slow backup")
            self.assertEqual(operation["bytes_done"], 1)
            self.assertEqual(operation["bytes_total"], len(old_bytes))
            self.assertGreater(operation["progress"], 0)
            self.assertEqual(data["backups"], [])

            status, _headers, data = self.json_request("POST", "/api/runtime/vm/backups/cancel", {})
            self.assertEqual(status, 200, data)
            self.assertTrue(data["canceled"])
            self.assertIn(data["operation"]["status"], ("canceling", "canceled"))
            self.assertEqual(data["backups"], [])

            deadline = time.time() + 5
            while time.time() < deadline:
                status, _headers, data = self.json_request("GET", "/api/runtime/vm/backups")
                operation = data["operation"]
                if operation["status"] not in ("running", "canceling"):
                    break
                time.sleep(0.02)
            self.assertEqual(operation["status"], "canceled")
            self.assertEqual(data["backups"], [])
            self.app.backups.wait(5)
            self.assertFalse(self.app.backups.is_busy())
            self.assertEqual(list(self.app.backups.backups_dir.glob(".tmp-*")), [])

            status, _headers, data = self.json_request("POST", "/api/runtime/vm/backups/cancel", {})
            self.assertEqual(status, 200)
            self.assertFalse(data["canceled"])
            self.assertIn("backups", data)
            self.assertIn("total_bytes", data)

    def test_background_restore_api_flow(self):
        disk = self._seed_disk()
        old_bytes = disk.read_bytes()
        status, _headers, data = self.json_request("POST", "/api/runtime/vm/backups", {"label": "Original"})
        self.assertEqual(status, 200, data)
        backup = data["backup"]
        disk.write_bytes(b"QFI\xfb" + b"changed-disk" * 10)
        status, _headers, data = self.json_request(
            "POST", f"/api/runtime/vm/backups/{backup['id']}/restore", {"background": True}
        )
        self.assertEqual(status, 202, data)
        self.assertEqual(data["operation"]["action"], "restore")
        self.app.backups.wait(5)
        deadline = time.time() + 5
        while time.time() < deadline:
            status, _headers, data = self.json_request("GET", "/api/runtime/vm/backups")
            if data["operation"]["status"] not in ("running", "canceling"):
                break
            time.sleep(0.02)
        self.assertEqual(data["operation"]["status"], "done")
        self.assertEqual(data["operation"]["restored"]["id"], backup["id"])
        self.assertTrue(data["operation"]["safety_backup"]["automatic"])
        self.assertEqual(disk.read_bytes(), old_bytes)
        self.assertEqual(len(data["backups"]), 2)

    def test_ssh_key_api_updates_settings(self):
        key_path = str(self.data_dir / "ssh" / "macrunner_ed25519")
        public_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey MacRunner"
        missing = {"exists": False, "key_path": key_path, "public_key": ""}
        with mock.patch("macrunner.server.inspect_ssh_key", return_value=dict(missing)):
            status, _headers, data = self.json_request("GET", "/api/runtime/ssh-key")
        self.assertEqual(status, 200)
        self.assertFalse(data["exists"])
        self.assertFalse(data["saved"])

        created = {"exists": True, "created": True, "key_path": key_path, "public_key": public_key}
        with mock.patch("macrunner.server.ensure_ssh_key", return_value=created) as ensure:
            status, _headers, data = self.json_request("POST", "/api/runtime/ssh-key", {})
        self.assertEqual(status, 200, data)
        self.assertTrue(data["ok"])
        self.assertTrue(data["created"])
        self.assertTrue(data["saved"])
        self.assertEqual(data["public_key"], public_key)
        ensure.assert_called_once()
        cfg = self.app.config_store.load()
        self.assertEqual(cfg["runtime"]["ssh"]["key_path"], key_path)
        status, _headers, settings = self.json_request("GET", "/api/settings")
        self.assertEqual(settings["runtime"]["ssh"]["key_path"], key_path)

        found = {"exists": True, "key_path": key_path, "public_key": public_key}
        with mock.patch("macrunner.server.inspect_ssh_key", return_value=dict(found)):
            status, _headers, data = self.json_request("GET", "/api/runtime/ssh-key")
        self.assertEqual(status, 200)
        self.assertTrue(data["exists"])
        self.assertTrue(data["saved"])
        self.assertEqual(data["configured_key_path"], key_path)

    def test_overview_first_boot_guide_tracks_managed_key(self):
        status, _headers, overview = self.json_request("GET", "/api/overview")
        self.assertEqual(status, 200)
        guide = overview["first_boot"]
        self.assertTrue(guide["enabled"])
        self.assertEqual((guide["completed"], guide["total"]), (0, 5))
        self.assertEqual(guide["current_step"], "vm_ready")
        steps = {step["id"]: step for step in guide["steps"]}
        self.assertEqual(steps["vm_ready"]["commands"][0]["text"], "macrunner vm setup")
        self.assertEqual(steps["vm_ready"]["actions"], [{"action": "open-vm-setup", "label": "Prepare macOS VM"}])

        key_path = self.data_dir / "ssh" / "macrunner_ed25519"
        key_path.parent.mkdir(parents=True, exist_ok=True)
        private_text = "PRIVATE KEY TEST DATA"
        key_path.write_text(private_text + "\n", encoding="utf-8")
        public_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey MacRunner"
        key_path.with_name(key_path.name + ".pub").write_text(public_key + "\n", encoding="utf-8")
        self.app.config_store.update({"runtime": {"ssh": {"key_path": str(key_path)}}})

        status, _headers, raw = self.request("GET", "/api/overview")
        self.assertEqual(status, 200)
        self.assertNotIn(private_text.encode(), raw)
        overview = json.loads(raw.decode("utf-8"))
        guide = overview["first_boot"]
        self.assertEqual(guide["current_step"], "vm_ready")
        self.assertEqual(guide["completed"], 1)
        steps = {step["id"]: step for step in guide["steps"]}
        self.assertTrue(steps["ssh_key_ready"]["done"])
        self.assertEqual(steps["ssh_key_ready"]["status"], "done")

        running_runtime = {
            "mode": "qemu",
            "online": False,
            "macos": None,
            "running_ids": [],
            "vm": {"running": True, "setup_ready": True, "setup": {"status": "done", "running": False, "ready": True}},
            "ssh": {
                "host": "127.0.0.1",
                "port": 2222,
                "user": "macrunner",
                "configured": True,
                "key_configured": True,
                "key_name": "macrunner_ed25519",
                "missing": "",
            },
            "display": {"ready": True, "host": "127.0.0.1", "port": 5905, "reason": ""},
        }
        with mock.patch.object(self.app.runtime, "status", return_value=running_runtime):
            status, _headers, overview = self.json_request("GET", "/api/overview")
        self.assertEqual(status, 200)
        guide = overview["first_boot"]
        self.assertEqual(guide["current_step"], "ssh_online")
        self.assertEqual(guide["completed"], 4)
        steps = {step["id"]: step for step in guide["steps"]}
        commands = {command["id"]: command["text"] for command in steps["ssh_online"]["commands"]}
        self.assertIn(public_key, commands["authorize-ssh-key"])
        self.assertEqual(commands["test-connection"], "macrunner runtime test")

        online_runtime = {**running_runtime, "online": True, "macos": {"version": "14.5", "arch": "x86_64", "hostname": "mac"}}
        with mock.patch.object(self.app.runtime, "status", return_value=online_runtime):
            status, _headers, overview = self.json_request("GET", "/api/overview")
        self.assertEqual(status, 200)
        guide = overview["first_boot"]
        self.assertTrue(guide["complete"])
        self.assertEqual((guide["completed"], guide["total"]), (5, 5))
        self.assertEqual(guide["current_step"], "")
        steps = {step["id"]: step for step in guide["steps"]}
        self.assertEqual(steps["ssh_online"]["commands"], [])
        self.assertEqual(steps["ssh_online"]["actions"], [])
        self.assertIn("macOS 14.5", steps["ssh_online"]["detail"])

        key_path.with_name(key_path.name + ".pub").write_text("not a public key\n", encoding="utf-8")
        status, _headers, overview = self.json_request("GET", "/api/overview")
        self.assertEqual(status, 200)
        steps = {step["id"]: step for step in overview["first_boot"]["steps"]}
        self.assertFalse(steps["ssh_key_ready"]["done"])
        self.assertIn("could not be read", steps["ssh_key_ready"]["detail"])

    def test_qemu_stop_passes_timeout_and_validates_it(self):
        clean_result = {
            "stopped": True,
            "was_running": True,
            "shutdown": "clean",
            "forced": False,
            "timeout_seconds": 1.5,
        }
        with mock.patch.object(self.app.qemu, "stop", return_value=clean_result) as stop:
            status, _headers, data = self.json_request("POST", "/api/runtime/qemu/stop", {"timeout_seconds": 1.5})
        self.assertEqual(status, 200, data)
        self.assertTrue(data["ok"])
        self.assertEqual(data["shutdown"], "clean")
        self.assertFalse(data["forced"])
        self.assertEqual(data["timeout_seconds"], 1.5)
        stop.assert_called_once()
        self.assertEqual(stop.call_args.kwargs, {"timeout": 1.5})

        for body in (
            {"timeout_seconds": -1},
            {"timeout_seconds": 301},
            {"timeout_seconds": "10"},
            {"timeout_seconds": True},
        ):
            with self.subTest(body=body):
                status, _headers, data = self.json_request("POST", "/api/runtime/qemu/stop", body)
                self.assertEqual(status, 400)
                self.assertEqual(data["error"]["code"], "bad_request")
                self.assertIn("timeout", data["error"]["message"])

    def test_diagnostics_redacts_osk_and_private_values(self):
        secret = "DIAGSECRET-" + "Z" * 53
        self.assertEqual(len(secret), 64)
        self.app.config_store.update({"runtime": {"qemu": {"osk": secret, "extra_args": f"-device isa-applesmc,osk={secret},foo=bar"}}})
        log_path = self.data_dir / "logs" / "qemu.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(f"qemu: -device isa-applesmc,osk={secret}\n", encoding="utf-8")

        status, _headers, raw = self.request("GET", "/api/diagnostics")
        self.assertEqual(status, 200)
        self.assertNotIn(secret.encode(), raw)
        self.assertNotIn(self.server.access_key.encode(), raw)
        data = json.loads(raw.decode("utf-8"))
        self.assertTrue(data["redacted"])
        self.assertIn("Apple OSK", data["note"])
        self.assertEqual(data["settings"]["runtime"]["qemu"]["osk"], "")
        self.assertTrue(data["settings"]["runtime"]["qemu"]["osk_configured"])
        self.assertEqual(data["settings"]["runtime"]["qemu"]["extra_args"], "-device isa-applesmc,osk=***,foo=bar")
        self.assertIn("osk=***", data["qemu_command"])
        self.assertIn("osk=***", data["qemu_log"])
        status, _headers, settings = self.json_request("GET", "/api/settings")
        self.assertEqual(status, 200)
        self.assertIn(secret, settings["runtime"]["qemu"]["extra_args"])
        for key in ("generated_at", "version", "platform", "runtime", "doctor", "vm_setup", "backups", "ssh_key"):
            self.assertIn(key, data)
        self.assertIn("checks", data["doctor"])
        self.assertIsInstance(data["backups"], list)
        self.assertIn("exists", data["ssh_key"])

    def test_support_bundle_download_hides_secrets_and_contains_logs(self):
        osk = "TEST-OSK-" + "A" * 55
        password = 'Proxy "p@ss" \\ secret'
        escaped_password = json.dumps(password)[1:-1]
        access_key = self.server.access_key
        self.app.config_store.update(
            {
                "runtime": {
                    "qemu": {
                        "osk": osk,
                        "extra_args": f"-device isa-applesmc,osk={osk}",
                    }
                },
                "network": {
                    "proxy_url": "http://127.0.0.1:8080",
                    "proxy_username": "tester",
                    "proxy_password": password,
                },
            }
        )
        self.app.provisioner._log(f"SETUP-MARKER osk={osk} password={password} key={access_key}")
        log_path = self.data_dir / "logs" / "qemu.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        log_path.write_text(
            "VM-MARKER\n"
            f"qemu -device isa-applesmc,osk={osk}\n"
            f"proxy={password}\n"
            f"https://example.test/install?key={access_key}&x=1\n"
            "-----BEGIN OPENSSH PRIVATE KEY-----\n"
            "PRIVATE-KEY-BODY\n"
            "-----END OPENSSH PRIVATE KEY-----\n",
            encoding="utf-8",
        )
        self.app.runtime._write_launch_log(
            f"LAUNCH-MARKER osk={osk} key={access_key} password={password}"
        )
        log_id = self.app.install_logs.start(source_name="Demo.dmg", kind="dmg")
        self.app.install_logs.append(log_id, f"INSTALL-MARKER osk={osk} password={password}")
        self.app.install_logs.finish(log_id, status="done")

        status, headers, raw = self.request("GET", "/api/support/bundle")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "application/zip")
        disposition = headers["content-disposition"]
        self.assertIn("attachment;", disposition)
        self.assertRegex(disposition, r'filename="macrunner-support-\d{8}-\d{6}\.zip"')
        for secret in (osk, password, escaped_password, access_key, "PRIVATE-KEY-BODY"):
            self.assertNotIn(secret.encode("utf-8"), raw)
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            self.assertIsNone(archive.testzip())
            names = set(archive.namelist())
            for entry in (
                "README.txt",
                "diagnostics.json",
                "logs/setup.log",
                "logs/vm.log",
                "logs/launch.log",
            ):
                self.assertIn(entry, names)
            self.assertTrue(any(name.startswith("logs/installs/") for name in names))
            combined = "\n".join(archive.read(name).decode("utf-8") for name in names)
            diagnostics = json.loads(archive.read("diagnostics.json").decode("utf-8"))
        self.assertIn("SETUP-MARKER", combined)
        self.assertIn("VM-MARKER", combined)
        self.assertIn("LAUNCH-MARKER", combined)
        self.assertIn("INSTALL-MARKER", combined)
        self.assertIn("osk=***", combined)
        self.assertIn("key=***", combined)
        self.assertIn("[private key hidden]", combined)
        self.assertTrue(diagnostics["redacted"])
        self.assertIn("access key", diagnostics["note"])
        self.assertEqual(diagnostics["settings"]["network"]["proxy_password"], "")

        status, headers, raw = self.request("HEAD", "/api/support/bundle")
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "application/zip")
        self.assertEqual(raw, b"")
        status, _headers, data = self.json_request("GET", "/api/support/bundle", auth=False)
        self.assertEqual(status, 401)
        self.assertEqual(data["error"]["code"], "access_key_required")

    def test_shared_gate_blocks_vm_start_and_setup_during_restore(self):
        self.assertTrue(self.app.vm_gate.acquire("restore"))
        try:
            status, _headers, data = self.json_request("POST", "/api/runtime/qemu/start")
            self.assertEqual(status, 409)
            self.assertEqual(data["error"]["code"], "vm_busy")
            status, _headers, data = self.json_request("POST", "/api/runtime/vm/setup", {"macos_version": "sonoma", "disk_gb": 80})
            self.assertEqual(status, 409)
            self.assertEqual(data["error"]["code"], "vm_busy")
        finally:
            self.app.vm_gate.release("restore")
        self.assertIsNone(self.app.vm_gate.owner())
        self.assertEqual(self.app.provisioner.status()["status"], "idle")

    def test_setup_preflight_blocks_api_start(self):
        with mock.patch.object(provision, "disk_free_bytes", return_value=100 * 1024**2):
            status, _headers, data = self.json_request("GET", "/api/runtime/vm/setup")
            self.assertEqual(status, 200)
            self.assertFalse(data["preflight"]["ok"])
            self.assertEqual(data["preflight"]["blockers"], 1)
            status, _headers, overview = self.json_request("GET", "/api/overview")
            self.assertEqual(status, 200)
            self.assertFalse(overview["vm_setup"]["preflight"]["ok"])
            status, _headers, data = self.json_request("POST", "/api/runtime/vm/setup", {"macos_version": "sonoma", "disk_gb": 80})
        self.assertEqual(status, 409)
        self.assertEqual(data["error"]["code"], "preflight_failed")
        self.assertIn("Free at least 6 GB", data["error"]["message"])
        self.assertEqual(self.app.provisioner.status()["status"], "idle")



class PreflightQueuePreviewApiTests(ServerTestBase):
    HOST = "mac.example.test"

    def setUp(self):
        super().setUp()
        self.app.config_store.update(
            {
                "runtime": {
                    "mode": "remote",
                    "ssh": {"host": self.HOST, "port": 22, "user": "tester", "key_path": ""},
                }
            }
        )

    def _seed_app(self, app_id: str, name: str, **overrides) -> dict:
        record = {
            "id": app_id,
            "name": name,
            "bundle_id": f"com.example.{app_id}",
            "bundle_name": f"{name}.app",
            "executable": name.replace(" ", ""),
            "fingerprint": "a" * 64,
            "architectures": ["arm64"],
            "min_macos": "13.0",
            "size_bytes": 10 * 1024 * 1024,
            "version": "1.0",
            "added_at": now_iso(),
            "app_dir": "app",
        }
        record.update(overrides)
        staging = self.data_dir / "tmp" / f"seed-{app_id}"
        (staging / "Contents" / "MacOS").mkdir(parents=True, exist_ok=True)
        (staging / "Contents" / "Info.plist").write_text("<plist version=\"1.0\"/>", encoding="utf-8")
        (staging / "Contents" / "MacOS" / record["executable"]).write_text("#!/bin/sh\n", encoding="utf-8")
        return self.app.library.finalize_install(app_id, staging, record)

    @staticmethod
    def _probe(version: str = "14.5", arch: str = "arm64") -> str:
        return (
            f"{PREFLIGHT_MARKER}\n"
            "OS=Darwin\n"
            f"VERSION={version}\n"
            f"ARCH={arch}\n"
            "CPU=Apple M2\n"
            "FREE_KB=1048576\n"
            "APPS=ok\n"
            "PBCOPY=ok\n"
            "PBPASTE=ok\n"
            f"{PREFLIGHT_END}\n"
        )

    def test_support_bundle_preview_lists_files_sizes_and_secret_note(self):
        self._seed_app("abcdef012345", "Test App")
        status, _headers, data = self.json_request("GET", "/api/support/bundle/preview")
        self.assertEqual(status, 200)
        self.assertTrue(data["ok"])
        self.assertRegex(data["filename"], r"^macrunner-support-\d{8}-\d{6}\.zip$")
        self.assertEqual(data["download_url"], "/api/support/bundle")
        self.assertIn("Secrets are hidden", data["note"])
        files = data["files"]
        paths = [item["path"] for item in files]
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
            self.assertIn(path, paths)
        self.assertTrue(all(isinstance(item["size_bytes"], int) and item["size_bytes"] > 0 for item in files))
        self.assertEqual(data["file_count"], len(files))
        self.assertEqual(data["total_bytes"], sum(item["size_bytes"] for item in files))

        status, _headers, raw = self.request("GET", "/api/support/bundle")
        self.assertEqual(status, 200)
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            archive_files = [
                {"path": info.filename, "size_bytes": int(info.file_size)}
                for info in archive.infolist()
            ]
        self.assertEqual(files, archive_files)

        status, _headers, data = self.json_request("GET", "/api/support/bundle/preview", auth=False)
        self.assertEqual(status, 401)
        self.assertEqual(data["error"]["code"], "access_key_required")

    def test_support_bundle_open_folder_saves_bundle_and_opens_folder(self):
        with mock.patch("macrunner.server.open_folder_in_file_manager") as opener:
            status, _headers, data = self.json_request("POST", "/api/support/bundle/open-folder", {})
        self.assertEqual(status, 200, data)
        self.assertTrue(data["ok"])
        self.assertTrue(data["opened"])
        folder = self.data_dir / "support"
        self.assertEqual(data["path"], str(folder))
        target = Path(data["bundle_path"])
        self.assertEqual(target.parent, folder)
        self.assertEqual(target.name, data["filename"])
        self.assertTrue(target.is_file())
        opener.assert_called_once_with(folder)
        with zipfile.ZipFile(target) as archive:
            names = archive.namelist()
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
        self.assertEqual([item["path"] for item in manifest["files"]], names)
        for path in (
            "manifest.json",
            "preflight_history.json",
            "all_apps_history.json",
            "all_apps_comparison.json",
            "clipboard_status.json",
        ):
            self.assertIn(path, names)
        all_apps_row = next(item for item in manifest["files"] if item["path"] == "all_apps_history.json")
        self.assertEqual(all_apps_row["entry_count"], 0)
        comparison_row = next(item for item in manifest["files"] if item["path"] == "all_apps_comparison.json")
        self.assertFalse(comparison_row["has_previous"])
        self.assertEqual(comparison_row["new_failure_count"], 0)
        self.assertEqual(comparison_row["fixed_count"], 0)

    def test_overview_shows_latest_all_apps_summary_and_updates_after_recheck(self):
        status, _headers, overview = self.json_request("GET", "/api/overview")
        self.assertEqual(status, 200, overview)
        self.assertIsNone(overview["preflight"]["latest_all_apps"])
        self.assertFalse(overview["preflight"]["comparison"]["has_previous"])
        self.assertEqual(overview["preflight"]["comparison"]["lines"], [])

        self._seed_app("abcdef012345", "Test App")
        self._seed_app("abcdef012346", "Future App", min_macos="15.0")
        calls: list[str] = []

        def run(script: str, timeout: int = 30) -> CommandResult:
            calls.append(script)
            return CommandResult(0, self._probe(), "")

        host = SimpleNamespace(run=run)
        with mock.patch("macrunner.preflight.create_connection"), mock.patch.object(
            self.app.runtime, "get_host", return_value=host
        ):
            status, _headers, data = self.json_request("POST", "/api/runtime/preflight", {"all_apps": True})
            self.assertEqual(status, 200, data)
            result = data["result"]
            self.assertEqual(len(calls), 1)

            status, _headers, overview = self.json_request("GET", "/api/overview")
            self.assertEqual(status, 200, overview)
            latest = overview["preflight"]["latest_all_apps"]
            self.assertIsNotNone(latest)
            self.assertEqual(latest["generated_at"], result["generated_at"])
            self.assertEqual(latest["lines"], result["lines"])
            self.assertEqual(latest["app_summary"]["total"], 2)
            self.assertEqual(latest["app_summary"]["passed"], 1)
            self.assertEqual(latest["app_summary"]["failed"], 1)
            self.assertEqual([item["name"] for item in latest["app_summary"]["failures"]], ["Future App"])
            self.assertFalse(latest.get("recheck_failed", False))
            first_comparison = overview["preflight"]["comparison"]
            self.assertFalse(first_comparison["has_previous"])
            self.assertEqual(first_comparison["latest_generated_at"], result["generated_at"])
            self.assertEqual(first_comparison["previous_generated_at"], "")
            self.assertEqual(first_comparison["new_failures"], [])
            self.assertEqual(first_comparison["fixed"], [])
            self.assertEqual(first_comparison["lines"], [])
            self.assertEqual(data["comparison"], first_comparison)

            self.app.library.update_app("abcdef012346", min_macos="13.0")
            status, _headers, data = self.json_request(
                "POST", "/api/runtime/preflight", {"all_apps": True, "app_ids": ["abcdef012346"]}
            )
            self.assertEqual(status, 200, data)
            self.assertEqual(len(calls), 2)
            self.assertTrue(data["result"]["recheck_failed"])
            self.assertTrue(data["result"]["ok"])

            status, _headers, overview = self.json_request("GET", "/api/overview")
            latest = overview["preflight"]["latest_all_apps"]
            self.assertTrue(latest["recheck_failed"])
            self.assertTrue(latest["ok"])
            self.assertEqual(latest["app_summary"]["total"], 1)
            self.assertEqual(latest["app_summary"]["passed"], 1)
            self.assertEqual(latest["app_summary"]["failed"], 0)
            comparison = overview["preflight"]["comparison"]
            self.assertTrue(comparison["has_previous"])
            self.assertEqual(comparison["new_failures"], [])
            self.assertEqual(comparison["fixed"], [{"id": "abcdef012346", "name": "Future App"}])
            self.assertEqual(comparison["lines"], ["Fixed: Future App"])

    def test_preflight_updates_tray_count_and_clears_when_latest_run_passes(self):
        tray_sync = mock.Mock()
        self.app.tray_sync = tray_sync
        self.assertEqual(self.app.latest_preflight_failed_count(), 0)
        self._seed_app("abcdef012345", "Test App")
        self._seed_app("abcdef012346", "Future App", min_macos="15.0")

        def run(script: str, timeout: int = 30) -> CommandResult:
            return CommandResult(0, self._probe(), "")

        host = SimpleNamespace(run=run)
        with mock.patch("macrunner.preflight.create_connection"), mock.patch.object(
            self.app.runtime, "get_host", return_value=host
        ):
            status, _headers, data = self.json_request("POST", "/api/runtime/preflight", {"all_apps": True})
            self.assertEqual(status, 200, data)
            self.assertEqual(data["result"]["app_summary"]["failed"], 1)
            self.assertEqual(tray_sync.call_args_list[-1], mock.call(False, 1))
            self.assertEqual(self.app.latest_preflight_failed_count(), 1)

            self.app.library.update_app("abcdef012346", min_macos="13.0")
            status, _headers, data = self.json_request("POST", "/api/runtime/preflight", {"recheck_failed": True})
            self.assertEqual(status, 200, data)
            self.assertTrue(data["result"]["ok"])
            self.assertEqual(tray_sync.call_args_list[-1], mock.call(False, 0))
            self.assertEqual(self.app.latest_preflight_failed_count(), 0)

    def test_all_apps_preflight_api_runs_one_probe_and_keeps_one_history_entry(self):
        self._seed_app("abcdef012345", "Test App")
        self._seed_app("abcdef012346", "Second App")
        self._seed_app("abcdef012347", "Future App", min_macos="15.0")
        calls: list[str] = []

        def run(script: str, timeout: int = 30) -> CommandResult:
            calls.append(script)
            return CommandResult(0, self._probe(), "")

        host = SimpleNamespace(run=run)
        with mock.patch("macrunner.preflight.create_connection"), mock.patch.object(
            self.app.runtime, "get_host", return_value=host
        ):
            status, _headers, data = self.json_request("POST", "/api/runtime/preflight", {"all_apps": True})
        self.assertEqual(status, 200, data)
        self.assertEqual(len(calls), 1)
        result = data["result"]
        self.assertTrue(result["all_apps"])
        self.assertFalse(result["ok"])
        self.assertEqual(result["summary"], {"passed": 10, "failed": 1})
        self.assertEqual(result["app_summary"]["total"], 3)
        self.assertEqual(result["app_summary"]["passed"], 2)
        self.assertEqual(result["app_summary"]["failed"], 1)
        self.assertEqual([item["name"] for item in result["app_summary"]["failures"]], ["Future App"])
        self.assertEqual(
            result["lines"][8:],
            [
                "FAIL Future App: This app needs macOS 15.0 or newer. The connected Mac has macOS 14.5.",
                "PASS Second App: fits this Mac.",
                "PASS Test App: fits this Mac.",
            ],
        )
        self.assertIn("- Apps: 3 checked, 2 passed, 1 failed", result["report"])
        self.assertIn("- Failed apps:\n  - Future App:", result["report"])
        self.assertEqual(data["history"], [result])
        self.assertEqual(len(self.app.preflight.history()), 1)

        status, _headers, data = self.json_request(
            "POST", "/api/runtime/preflight", {"all_apps": True, "app_id": "abcdef012345"}
        )
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "bad_request")
        status, _headers, data = self.json_request("POST", "/api/runtime/preflight", {"all_apps": "yes"})
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "bad_request")

    def test_recheck_failed_api_uses_last_all_apps_run_after_a_single_app_check(self):
        self._seed_app("abcdef012345", "Good App")
        self._seed_app("abcdef012346", "Old App", min_macos="15.0")
        calls: list[str] = []

        def run(script: str, timeout: int = 30) -> CommandResult:
            calls.append(script)
            return CommandResult(0, self._probe(), "")

        host = SimpleNamespace(run=run)
        with mock.patch("macrunner.preflight.create_connection"), mock.patch.object(
            self.app.runtime, "get_host", return_value=host
        ):
            status, _headers, data = self.json_request(
                "POST", "/api/runtime/preflight", {"app_id": "abcdef012345"}
            )
            self.assertEqual(status, 200, data)
            self.assertTrue(data["result"]["ok"])
            self.assertFalse(data["result"].get("all_apps", False))
            status, _headers, data = self.json_request(
                "POST", "/api/runtime/preflight", {"recheck_failed": True}
            )
            self.assertEqual(status, 409)
            self.assertEqual(data["error"]["code"], "no_all_apps_report")

            status, _headers, data = self.json_request("POST", "/api/runtime/preflight", {"all_apps": True})
            self.assertEqual(status, 200, data)
            self.assertEqual(
                [item["name"] for item in data["result"]["app_summary"]["failures"]], ["Old App"]
            )
            status, _headers, data = self.json_request(
                "POST", "/api/runtime/preflight", {"app_id": "abcdef012345"}
            )
            self.assertEqual(status, 200, data)
            self.assertFalse(data["result"].get("all_apps", False))

            self.app.library.update_app("abcdef012346", min_macos="13.0")
            status, _headers, data = self.json_request(
                "POST", "/api/runtime/preflight", {"recheck_failed": True}
            )
            self.assertEqual(status, 200, data)
            recheck = data["result"]
            self.assertTrue(recheck["recheck_failed"])
            self.assertTrue(recheck["all_apps"])
            self.assertTrue(recheck["ok"])
            self.assertEqual(recheck["app_summary"], {"total": 1, "passed": 1, "failed": 0, "failures": []})
            self.assertEqual(recheck["lines"][8:], ["PASS Old App: fits this Mac."])
            self.assertEqual(len(calls), 4)

    def test_all_apps_recheck_api_runs_only_failed_apps_and_reports_now_passing(self):
        self._seed_app("abcdef012345", "Good App")
        self._seed_app("abcdef012346", "Old App", min_macos="15.0")
        self._seed_app("abcdef012347", "Big App", size_bytes=2 * 1024 * 1024 * 1024)
        calls: list[str] = []
        version = "14.5"

        def run(script: str, timeout: int = 30) -> CommandResult:
            calls.append(script)
            return CommandResult(0, self._probe(version=version), "")

        host = SimpleNamespace(run=run)
        with mock.patch("macrunner.preflight.create_connection"), mock.patch.object(
            self.app.runtime, "get_host", return_value=host
        ):
            status, _headers, data = self.json_request("POST", "/api/runtime/preflight", {"all_apps": True})
            self.assertEqual(status, 200, data)
            result = data["result"]
            self.assertEqual(
                [item["name"] for item in result["app_summary"]["failures"]],
                ["Big App", "Old App"],
            )
            self.assertEqual(len(calls), 1)

            status, _headers, data = self.json_request(
                "POST",
                "/api/runtime/preflight",
                {"all_apps": True, "app_ids": ["abcdef012346"]},
            )
            self.assertEqual(status, 200, data)
            recheck = data["result"]
            self.assertTrue(recheck["recheck_failed"])
            self.assertTrue(recheck["all_apps"])
            self.assertEqual(len(calls), 2)
            self.assertEqual(recheck["app_summary"]["total"], 1)
            self.assertEqual(recheck["app_summary"]["failed"], 1)
            self.assertEqual(
                recheck["lines"][8:],
                ["FAIL Old App: This app needs macOS 15.0 or newer. The connected Mac has macOS 14.5."],
            )
            self.assertNotIn("Good App", "\n".join(recheck["lines"]))
            self.assertNotIn("Big App", "\n".join(recheck["lines"]))
            self.assertEqual(len(data["history"]), 2)

            version = "15.0"
            status, _headers, data = self.json_request(
                "POST", "/api/runtime/preflight", {"recheck_failed": True}
            )
            self.assertEqual(status, 200, data)
            passed = data["result"]
            self.assertTrue(passed["ok"])
            self.assertTrue(passed["recheck_failed"])
            self.assertEqual(len(calls), 3)
            self.assertEqual(passed["app_summary"], {"total": 1, "passed": 1, "failed": 0, "failures": []})
            self.assertEqual(passed["lines"][8:], ["PASS Old App: fits this Mac."])
            self.assertEqual(passed["summary"], {"passed": 9, "failed": 0})
            self.assertIn("- Apps: 1 checked, 1 passed, 0 failed", passed["report"])

            status, _headers, data = self.json_request(
                "POST", "/api/runtime/preflight", {"recheck_failed": True}
            )
            self.assertEqual(status, 409)
            self.assertEqual(data["error"]["code"], "no_failed_apps")

        invalid_bodies = (
            {"recheck_failed": "yes"},
            {"app_ids": "abcdef012346"},
            {"app_ids": [12]},
            {"app_ids": [], "all_apps": True},
            {"app_ids": ["abcdef012346"], "all_apps": False},
            {"recheck_failed": True, "app_ids": ["abcdef012346"]},
            {"recheck_failed": True, "all_apps": False},
            {"app_id": "abcdef012345", "recheck_failed": True},
        )
        for body in invalid_bodies:
            with self.subTest(body=body):
                status, _headers, data = self.json_request("POST", "/api/runtime/preflight", body)
                self.assertEqual(status, 400, data)
                self.assertEqual(data["error"]["code"], "bad_request")
        status, _headers, data = self.json_request(
            "POST", "/api/runtime/preflight", {"all_apps": True, "app_ids": ["deadbeefcafe"]}
        )
        self.assertEqual(status, 404)
        self.assertEqual(data["error"]["code"], "app_not_found")

    def test_preflight_api_runs_checks_and_writes_support_bundle(self):
        self._seed_app("abcdef012345", "Test App")
        status, _headers, data = self.json_request("GET", "/api/runtime/preflight")
        self.assertEqual(status, 200)
        self.assertIsNone(data["result"])
        self.assertEqual(data["history"], [])
        self.assertEqual(data["apps"], [{"id": "abcdef012345", "name": "Test App"}])

        host = SimpleNamespace(run=lambda script, timeout=30: CommandResult(0, self._probe(), ""))
        with mock.patch("macrunner.preflight.create_connection"), mock.patch.object(
            self.app.runtime, "get_host", return_value=host
        ):
            status, _headers, data = self.json_request(
                "POST", "/api/runtime/preflight", {"app_id": "abcdef012345"}
            )
            self.assertEqual(status, 200)
            result = data["result"]
            self.assertTrue(result["ok"])
            self.assertEqual(result["summary"], {"passed": 8, "failed": 0})
            self.assertEqual(len(result["lines"]), 8)
            self.assertEqual(result["lines"][0], f"PASS Host reachable: {self.HOST}:22 answered.")
            self.assertEqual(result["lines"][6], "PASS Clipboard copy (pbcopy): pbcopy is available over SSH.")
            self.assertEqual(result["lines"][7], "PASS Clipboard paste (pbpaste): pbpaste read the Mac clipboard over SSH.")
            self.assertEqual(
                result["lines"][2],
                "PASS macOS version: macOS 14.5 meets the app requirement (macOS 13.0 or newer).",
            )
            self.assertEqual(result["app"], {"id": "abcdef012345", "name": "Test App"})
            self.assertEqual(data["history"], [result])
            self.assertEqual(data["apps"], [{"id": "abcdef012345", "name": "Test App"}])

            status, _headers, data = self.json_request("GET", "/api/runtime/preflight")
            self.assertEqual(status, 200)
            self.assertEqual(data["result"], result)
            self.assertEqual(data["history"], [result])

        status, _headers, preview = self.json_request("GET", "/api/support/bundle/preview")
        self.assertEqual(status, 200)
        self.assertIn("preflight.json", [item["path"] for item in preview["files"]])
        status, _headers, raw = self.request("GET", "/api/support/bundle")
        self.assertEqual(status, 200)
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            saved = json.loads(archive.read("preflight.json").decode("utf-8"))
        self.assertEqual(saved, result)

        status, _headers, data = self.json_request("POST", "/api/runtime/preflight", {"app_id": "deadbeefcafe"})
        self.assertEqual(status, 404)
        self.assertEqual(data["error"]["code"], "app_not_found")
        status, _headers, data = self.json_request("POST", "/api/runtime/preflight", {"app_id": 12})
        self.assertEqual(status, 400)
        status, _headers, data = self.json_request("GET", "/api/runtime/preflight", auth=False)
        self.assertEqual(status, 401)

    def test_preflight_history_api_is_newest_first_limited_to_five_and_lists_apps(self):
        self._seed_app("abcdef012345", "Test App")
        self._seed_app("abcdef012346", "Second App")
        host = SimpleNamespace(
            run=lambda script, timeout=30: CommandResult(
                0,
                self._probe(),
                "",
            )
        )
        stamps = [f"2026-01-01T00:0{index}:00Z" for index in range(1, 8)]
        with mock.patch("macrunner.preflight.create_connection"), mock.patch.object(
            self.app.runtime, "get_host", return_value=host
        ), mock.patch("macrunner.preflight.now_iso", side_effect=stamps):
            bodies = [
                {"all_apps": True},
                {"app_id": "abcdef012345"},
                {"app_id": "abcdef012346"},
                {"all_apps": True},
                {"app_id": "abcdef012345"},
                {"app_id": "abcdef012346"},
                {"all_apps": True},
            ]
            last: dict = {}
            for body in bodies:
                status, _headers, last = self.json_request("POST", "/api/runtime/preflight", body)
                self.assertEqual(status, 200)

        status, _headers, data = self.json_request("GET", "/api/runtime/preflight")
        self.assertEqual(status, 200)
        self.assertEqual(
            data["apps"],
            [
                {"id": "abcdef012346", "name": "Second App"},
                {"id": "abcdef012345", "name": "Test App"},
            ],
        )
        history = data["history"]
        self.assertEqual(len(history), 5)
        self.assertEqual([item["generated_at"] for item in history], list(reversed(stamps[2:])))
        self.assertEqual(history[0], data["result"])
        self.assertEqual(history[1]["app"], {"id": "abcdef012346", "name": "Second App"})
        self.assertEqual(history[2]["app"], {"id": "abcdef012345", "name": "Test App"})
        self.assertEqual(history[3]["generated_at"], stamps[3])
        self.assertNotIn(stamps[0], [item["generated_at"] for item in history])
        self.assertEqual(history[0], last["result"])
        self.assertTrue(all(item["report"].startswith("## MacRunner readiness report\n") for item in history))
        all_apps_history = data["all_apps_history"]
        self.assertEqual(
            [item["generated_at"] for item in all_apps_history],
            [stamps[6], stamps[3], stamps[0]],
        )
        self.assertTrue(all(item["all_apps"] for item in all_apps_history))
        self.assertEqual(last["all_apps_history"], all_apps_history)
        stored = json.loads((self.data_dir / "all_apps_history.json").read_text(encoding="utf-8"))
        self.assertEqual([item["generated_at"] for item in stored], [stamps[6], stamps[3], stamps[0]])

    def test_failed_preflight_api_returns_lines_not_an_http_error(self):
        host = SimpleNamespace(run=lambda script, timeout=30: CommandResult(255, "", "Permission denied (publickey)."))
        with mock.patch("macrunner.preflight.create_connection"), mock.patch.object(
            self.app.runtime, "get_host", return_value=host
        ):
            status, _headers, data = self.json_request("POST", "/api/runtime/preflight")
        self.assertEqual(status, 200)
        result = data["result"]
        self.assertFalse(result["ok"])
        self.assertEqual(result["summary"], {"passed": 1, "failed": 7})
        self.assertTrue(result["lines"][1].startswith("FAIL SSH login: SSH login was rejected."))
        self.assertEqual(len(result["lines"]), 8)

    def test_install_queue_api_serial_order_reasons_remove_and_persistence(self):
        self._seed_app("aaaaaaaaaaaa", "App One")
        self._seed_app("bbbbbbbbbbbb", "App Two")
        gate = threading.Event()
        reached = threading.Event()
        calls: list[str] = []
        active = 0
        max_active = 0
        lock = threading.Lock()

        class Host:
            def run(self, script: str, timeout: int = 30) -> CommandResult:
                return CommandResult(0, PreflightQueuePreviewApiTests._probe(), "")

            def ensure_installed(self, record, library, progress=None) -> bool:
                nonlocal active, max_active
                app_id = str(record["id"])
                with lock:
                    calls.append(app_id)
                    active += 1
                    max_active = max(max_active, active)
                try:
                    if progress:
                        progress(
                            {
                                "phase": "copying",
                                "message": f"Copying {record['name']} to the Mac…",
                                "bytes_done": 5,
                                "bytes_total": 10,
                            }
                        )
                    if app_id == "aaaaaaaaaaaa":
                        reached.set()
                        gate.wait(5)
                    return True
                finally:
                    with lock:
                        active -= 1

        try:
            with mock.patch("macrunner.preflight.create_connection"), mock.patch.object(
                self.app.runtime, "get_host", return_value=Host()
            ):
                status, _headers, data = self.json_request(
                    "POST", "/api/install/queue", {"app_id": "aaaaaaaaaaaa"}
                )
                self.assertEqual(status, 202)
                self.assertTrue(data["ok"])
                self.assertEqual(data["item"]["app_id"], "aaaaaaaaaaaa")
                self.assertTrue(reached.wait(5))

                status, _headers, data = self.json_request(
                    "POST", "/api/install/queue", {"app_id": "bbbbbbbbbbbb"}
                )
                self.assertEqual(status, 202)
                self.assertEqual(data["item"]["status"], "waiting")
                second_id = data["item"]["id"]

                status, _headers, data = self.json_request(
                    "POST", "/api/install/queue", {"app_id": "bbbbbbbbbbbb"}
                )
                self.assertEqual(status, 409)
                self.assertEqual(data["error"]["code"], "already_queued")

                deadline = time.monotonic() + 5
                snapshot = {}
                while time.monotonic() < deadline:
                    status, _headers, snapshot = self.json_request("GET", "/api/install/queue")
                    statuses = [item["status"] for item in snapshot["items"]]
                    if statuses == ["running", "waiting"] and "50%" in snapshot["items"][0]["reason"]:
                        break
                    time.sleep(0.02)
                self.assertEqual([item["app_id"] for item in snapshot["items"]], ["aaaaaaaaaaaa", "bbbbbbbbbbbb"])
                self.assertEqual([item["position"] for item in snapshot["items"]], [1, 2])
                self.assertEqual([item["status"] for item in snapshot["items"]], ["running", "waiting"])
                self.assertIn("Copying App One to the Mac… 50%", snapshot["items"][0]["reason"])
                self.assertEqual(snapshot["items"][1]["reason"], "Waiting for an earlier install.")
                self.assertTrue(snapshot["active"])
                self.assertEqual(calls, ["aaaaaaaaaaaa"])
                running_id = snapshot["items"][0]["id"]

                status, _headers, data = self.json_request("DELETE", f"/api/install/queue/{running_id}")
                self.assertEqual(status, 409)
                self.assertEqual(data["error"]["code"], "queue_item_running")
                status, _headers, data = self.json_request("DELETE", "/api/install/queue/0123456789abcdef")
                self.assertEqual(status, 404)
                self.assertEqual(data["error"]["code"], "queue_item_not_found")

                gate.set()
                deadline = time.monotonic() + 10
                snapshot = {}
                while time.monotonic() < deadline:
                    status, _headers, snapshot = self.json_request("GET", "/api/install/queue")
                    if not snapshot["active"] and len(snapshot["items"]) == 2:
                        break
                    time.sleep(0.02)
                self.assertFalse(snapshot["active"])
                self.assertEqual([item["status"] for item in snapshot["items"]], ["done", "done"])
                self.assertEqual([item["reason"] for item in snapshot["items"]], ["Installed on the Mac.", "Installed on the Mac."])
                self.assertEqual(calls, ["aaaaaaaaaaaa", "bbbbbbbbbbbb"])
                self.assertEqual(max_active, 1)

                status, _headers, data = self.json_request("DELETE", f"/api/install/queue/{running_id}")
                self.assertEqual(status, 200)
                self.assertEqual(data["removed"], running_id)
                self.assertEqual([item["app_id"] for item in data["items"]], ["bbbbbbbbbbbb"])
                self.assertEqual(data["items"][0]["id"], second_id)

                saved = json.loads((self.data_dir / "install_queue.json").read_text(encoding="utf-8"))
                self.assertEqual([item["app_id"] for item in saved["items"]], ["bbbbbbbbbbbb"])
                restarted = InstallQueueManager(
                    self.data_dir, self.app.library, self.app.runtime, self.app.preflight
                )
                try:
                    loaded = restarted.snapshot()
                    self.assertEqual([item["app_id"] for item in loaded["items"]], ["bbbbbbbbbbbb"])
                    self.assertEqual(loaded["items"][0]["status"], "done")
                    self.assertEqual(loaded["items"][0]["reason"], "Installed on the Mac.")
                    self.assertFalse(loaded["active"])
                finally:
                    restarted.close()
        finally:
            gate.set()
            self.app.install_queue.wait(5)

        for method, path, payload in (
            ("POST", "/api/install/queue", {"app_id": "deadbeefcafe"}),
            ("POST", "/api/install/queue", {"app_id": ""}),
        ):
            with self.subTest(method=method, path=path, payload=payload):
                status, _headers, data = self.json_request(method, path, payload)
                self.assertIn(status, (400, 404))
                self.assertIn("code", data["error"])
        status, _headers, data = self.json_request("GET", "/api/install/queue", auth=False)
        self.assertEqual(status, 401)


class DisplayClipboardApiTests(ServerTestBase):
    def setUp(self):
        super().setUp()
        self.sent: list[str] = []
        self.mac_clipboard = ""
        self.read_error: Exception | None = None

        def read_clipboard() -> str:
            if self.read_error is not None:
                raise self.read_error
            return self.mac_clipboard

        host = SimpleNamespace(copy_to_clipboard=self.sent.append, read_clipboard=read_clipboard)
        self.app.runtime.get_host = lambda *args, **kwargs: host

    def test_clipboard_api_sends_long_multiline_text_once(self):
        text = "sudo softwareupdate --install-rosetta --agree-to-license\n" + "x" * 20000 + "\nKey: 'ABC-123' \U0001f511"
        self.assertLessEqual(len(text), MAX_CLIPBOARD_CHARS)
        status, _headers, data = self.json_request("POST", "/api/display/clipboard", {"text": text})
        self.assertEqual(status, 200, data)
        self.assertTrue(data["ok"])
        self.assertEqual(data["characters"], len(text))
        self.assertEqual(self.sent, [text])

    def test_clipboard_api_accepts_the_maximum_length(self):
        text = "x" * MAX_CLIPBOARD_CHARS
        status, _headers, data = self.json_request("POST", "/api/display/clipboard", {"text": text})
        self.assertEqual(status, 200, data)
        self.assertEqual(self.sent, [text])

    def test_clipboard_api_rejects_empty_non_text_null_and_too_long_values(self):
        cases = (
            ({}, "Enter text to send to the Mac clipboard."),
            ({"text": ""}, "Enter text to send to the Mac clipboard."),
            ({"text": " \n\t "}, "Enter text to send to the Mac clipboard."),
            ({"text": 42}, "Enter text to send to the Mac clipboard."),
            ({"text": "bad\x00text"}, "null character"),
            ({"text": "bad\ud800text"}, "invalid characters"),
            ({"text": "x" * (MAX_CLIPBOARD_CHARS + 1)}, "64,000 characters or fewer"),
        )
        for payload, fragment in cases:
            with self.subTest(payload=repr(payload)[:48]):
                status, _headers, data = self.json_request("POST", "/api/display/clipboard", payload)
                self.assertEqual(status, 400)
                self.assertEqual(data["error"]["code"], "bad_request")
                self.assertIn(fragment, data["error"]["message"])
        self.assertEqual(self.sent, [])

    def test_clipboard_api_reports_remote_failure(self):
        def fail(text):
            raise RemoteError("SSH login was rejected. Check the user name.")

        self.app.runtime.get_host = lambda *args, **kwargs: SimpleNamespace(copy_to_clipboard=fail)
        status, _headers, data = self.json_request("POST", "/api/display/clipboard", {"text": "secret"})
        self.assertEqual(status, 502)
        self.assertEqual(data["error"]["code"], "remote_error")
        self.assertEqual(
            data["error"]["message"],
            "Could not copy the text to the Mac clipboard. SSH login was rejected. Check the user name.",
        )

    def test_clipboard_api_reads_long_multiline_text(self):
        text = "sw_vers\r\nKey: 'ABC-123' café 🔑\n" + "y" * 20000
        self.mac_clipboard = text
        status, headers, data = self.json_request("GET", "/api/display/clipboard")
        self.assertEqual(status, 200, data)
        self.assertEqual(headers.get("cache-control"), "no-store")
        self.assertEqual(data, {"ok": True, "text": text, "characters": len(text)})

    def test_clipboard_api_read_accepts_empty_and_maximum_length(self):
        for text in ("", "x" * MAX_CLIPBOARD_CHARS):
            with self.subTest(length=len(text)):
                self.mac_clipboard = text
                status, _headers, data = self.json_request("GET", "/api/display/clipboard")
                self.assertEqual(status, 200, data)
                self.assertEqual(data["text"], text)
                self.assertEqual(data["characters"], len(text))

    def test_clipboard_api_read_rejects_null_too_long_and_invalid_unicode(self):
        cases = (
            ("bad\x00text", "null character"),
            ("bad\ud800text", "invalid characters"),
            ("x" * (MAX_CLIPBOARD_CHARS + 1), "64,000 characters or fewer"),
        )
        for text, fragment in cases:
            with self.subTest(fragment=fragment):
                self.mac_clipboard = text
                status, _headers, data = self.json_request("GET", "/api/display/clipboard")
                self.assertEqual(status, 400)
                self.assertEqual(data["error"]["code"], "bad_request")
                self.assertIn(fragment, data["error"]["message"])

    def test_clipboard_api_read_maps_validation_and_remote_errors(self):
        self.read_error = ValueError("The clipboard text has a null character. Remove it and try again.")
        status, _headers, data = self.json_request("GET", "/api/display/clipboard")
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "bad_request")
        self.assertIn("null character", data["error"]["message"])

        self.read_error = RemoteError("SSH login was rejected. Check the user name.")
        status, _headers, data = self.json_request("GET", "/api/display/clipboard")
        self.assertEqual(status, 502)
        self.assertEqual(data["error"]["code"], "remote_error")
        self.assertEqual(
            data["error"]["message"],
            "Could not read the clipboard from the Mac. SSH login was rejected. Check the user name.",
        )

    def test_clipboard_api_saves_the_last_status_for_the_support_bundle(self):
        from macrunner.clipboard import last_clipboard_status

        self.mac_clipboard = "hello"
        status, _headers, _data = self.json_request("GET", "/api/display/clipboard")
        self.assertEqual(status, 200)
        saved = last_clipboard_status(self.data_dir)
        self.assertEqual(saved["action"], "read")
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["characters"], 5)
        self.assertEqual(saved["error"], "")
        self.assertTrue(saved["updated_at"])

        status, _headers, _data = self.json_request("POST", "/api/display/clipboard", {"text": "four"})
        self.assertEqual(status, 200)
        saved = last_clipboard_status(self.data_dir)
        self.assertEqual(saved["action"], "send")
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["characters"], 4)

        self.read_error = RemoteError("SSH login was rejected. Check the user name.")
        status, _headers, data = self.json_request("GET", "/api/display/clipboard")
        self.assertEqual(status, 502)
        saved = last_clipboard_status(self.data_dir)
        self.assertEqual(saved["action"], "read")
        self.assertFalse(saved["ok"])
        self.assertEqual(saved["characters"], 0)
        self.assertEqual(saved["error"], data["error"]["message"])

        self.read_error = None
        self.mac_clipboard = "bad\x00text"
        status, _headers, _data = self.json_request("GET", "/api/display/clipboard")
        self.assertEqual(status, 400)
        saved = last_clipboard_status(self.data_dir)
        self.assertFalse(saved["ok"])
        self.assertIn("null character", saved["error"])

    def test_clipboard_api_saves_status_when_the_runtime_is_not_ready(self):
        from macrunner.clipboard import last_clipboard_status

        def fail_host(*args, **kwargs):
            raise AppError("Configure the Mac connection first.", code="not_configured", status=409)

        self.app.runtime.get_host = fail_host
        expected = "Could not read the clipboard from the Mac. Configure the Mac connection first."
        status, _headers, data = self.json_request("GET", "/api/display/clipboard")
        self.assertEqual(status, 409)
        self.assertEqual(data["error"]["code"], "not_configured")
        self.assertEqual(data["error"]["message"], expected)
        saved = last_clipboard_status(self.data_dir)
        self.assertEqual(saved["action"], "read")
        self.assertFalse(saved["ok"])
        self.assertEqual(saved["error"], expected)

        expected = "Could not copy the text to the Mac clipboard. Configure the Mac connection first."
        status, _headers, data = self.json_request("POST", "/api/display/clipboard", {"text": "secret"})
        self.assertEqual(status, 409)
        self.assertEqual(data["error"]["code"], "not_configured")
        self.assertEqual(data["error"]["message"], expected)
        saved = last_clipboard_status(self.data_dir)
        self.assertEqual(saved["action"], "send")
        self.assertFalse(saved["ok"])
        self.assertEqual(saved["error"], expected)

    def test_clipboard_panel_status_api_saves_each_state_and_bundle_uses_current_line(self):
        from datetime import datetime, timedelta, timezone

        from macrunner.clipboard import clipboard_status_for_bundle, last_clipboard_status

        now = datetime(2026, 12, 24, 12, 0, 10, tzinfo=timezone.utc)
        fresh_at = (now - timedelta(seconds=3)).isoformat().replace("+00:00", "Z")
        with mock.patch("macrunner.clipboard._utcnow", return_value=now):
            payloads = (
                ({"paused": False}, "idle", "Mac clipboard has not refreshed yet."),
                (
                    {"paused": False, "last_refresh_at": fresh_at},
                    "fresh",
                    "Mac clipboard refreshed 3s ago.",
                ),
                (
                    {"paused": True, "last_refresh_at": fresh_at},
                    "paused",
                    "Refresh paused. Last refreshed 3s ago.",
                ),
                (
                    {"paused": True, "last_refresh_at": fresh_at, "last_error": "SSH went away."},
                    "paused_failed",
                    "Refresh paused. Refresh failed: SSH went away. Last good refresh 3s ago.",
                ),
                (
                    {"paused": False, "last_refresh_at": fresh_at, "last_error": "SSH went away."},
                    "failed",
                    "Refresh failed: SSH went away. Last good refresh 3s ago.",
                ),
            )
            for payload, expected_state, expected_line in payloads:
                with self.subTest(state=expected_state):
                    status, _headers, data = self.json_request(
                        "POST", "/api/display/clipboard/status", payload
                    )
                    self.assertEqual(status, 200, data)
                    self.assertEqual(data["status"]["state"], expected_state)
                    self.assertEqual(data["status"]["line"], expected_line)
                    saved = last_clipboard_status(self.data_dir)
                    self.assertEqual(saved["state"], expected_state)
                    self.assertEqual(saved["line"], expected_line)
                    self.assertEqual(saved["changed_at"], "2026-12-24T12:00:10Z")

            status, _headers, data = self.json_request("POST", "/api/display/clipboard/status", {"paused": "no"})
            self.assertEqual(status, 400)
            self.assertEqual(data["error"]["code"], "bad_request")
            status, _headers, data = self.json_request(
                "POST", "/api/display/clipboard/status", {"paused": False, "last_refresh_at": "bad"}
            )
            self.assertEqual(status, 400)
            self.assertEqual(data["error"]["code"], "bad_request")

            (self.data_dir / "clipboard_status.json").write_text(
                json.dumps(
                    {
                        "state": "fresh",
                        "line": "old line",
                        "changed_at": "2026-12-24T12:00:00Z",
                        "paused": True,
                        "last_refresh_at": fresh_at,
                        "last_error": "",
                        "paused_at": "2026-12-24T12:00:05Z",
                        "error_at": "",
                        "history": [],
                    }
                ),
                encoding="utf-8",
            )
            raw, _filename = self.app.support_bundle(extra_secrets=(self.server.access_key,))
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            clipboard = json.loads(archive.read("clipboard_status.json").decode("utf-8"))
        status, _headers, data = self.json_request("GET", "/api/display/clipboard/status", auth=False)
        self.assertEqual(status, 401)
        self.assertEqual(clipboard["line"], "Refresh paused. Last refreshed 3s ago.")
        self.assertEqual(clipboard["state"], "paused")
        self.assertEqual(clipboard_status_for_bundle(self.data_dir, now=now)["line"], clipboard["line"])

    def test_clipboard_api_read_requires_the_access_key(self):
        status, _headers, data = self.json_request("GET", "/api/display/clipboard", auth=False)
        self.assertEqual(status, 401)
        self.assertEqual(data["error"]["code"], "access_key_required")

    def test_clipboard_api_requires_the_access_key(self):
        status, _headers, data = self.json_request("POST", "/api/display/clipboard", {"text": "secret"}, auth=False)
        self.assertEqual(status, 401)
        self.assertEqual(data["error"]["code"], "access_key_required")
        self.assertEqual(self.sent, [])


if __name__ == "__main__":
    unittest.main()
