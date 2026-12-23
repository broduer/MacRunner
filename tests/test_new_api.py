"""API and CLI tests for resumable uploads, background installs, disk, storage, and transfer."""

from __future__ import annotations

import http.client
import json
import os
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from macrunner import cli
from macrunner.server import ACCESS_KEY_HEADER, AppContext, make_server
from macrunner.util import AppError


class ApiTestBase(unittest.TestCase):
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

    def request(self, method, path, payload=None, raw=None, headers=None, auth=True):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            body = raw if raw is not None else (json.dumps(payload).encode("utf-8") if payload is not None else None)
            request_headers = dict(headers or {})
            names = {key.lower() for key in request_headers}
            if auth and ACCESS_KEY_HEADER.lower() not in names and "cookie" not in names:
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


class ResumableUploadApiTests(ApiTestBase):
    def test_chunked_upload_resume_status_and_cancel(self):
        status, _headers, begin = self.json_request(
            "POST", "/api/install/begin", {"kind": "file", "filename": "My App.dmg"}
        )
        self.assertEqual(status, 200, begin)
        session_id = begin["session_id"]
        self.assertEqual(begin["chunk_size"], 2 * 1024 * 1024)

        headers = {"Content-Type": "application/octet-stream", "Content-Range": "bytes 0-4/11"}
        status, _headers, data = self.json_request(
            "PUT", f"/api/install/upload/{session_id}?offset=0&total=11", raw=b"hello", headers=headers
        )
        self.assertEqual(status, 200, data)
        self.assertEqual(data["uploaded"], 5)
        self.assertFalse(data["complete"])

        status, _headers, data = self.json_request("GET", f"/api/install/upload/{session_id}")
        self.assertEqual(status, 200, data)
        self.assertEqual(data["files"]["My App.dmg"], {"uploaded": 5, "complete": False, "total": 11})
        self.assertEqual(data["total_bytes"], 5)

        headers = {"Content-Type": "application/octet-stream", "Content-Range": "bytes 3-4/11"}
        status, _headers, data = self.json_request(
            "PUT", f"/api/install/upload/{session_id}?offset=3&total=11", raw=b"xx", headers=headers
        )
        self.assertEqual(status, 409)
        self.assertEqual(data["error"]["code"], "upload_offset_mismatch")
        self.assertEqual(data["uploaded"], 5)
        self.assertEqual(data["error"]["uploaded"], 5)

        headers = {"Content-Type": "application/octet-stream", "Content-Range": "bytes 5-10/11"}
        status, _headers, data = self.json_request(
            "PUT", f"/api/install/upload/{session_id}?offset=5&total=11", raw=b" world", headers=headers
        )
        self.assertEqual(status, 200, data)
        self.assertEqual(data["uploaded"], 11)
        self.assertTrue(data["complete"])
        target = self.data_dir / "tmp" / "uploads" / session_id / "files" / "My App.dmg"
        self.assertEqual(target.read_bytes(), b"hello world")

        status, _headers, data = self.json_request("DELETE", f"/api/install/upload/{session_id}")
        self.assertEqual(status, 200)
        self.assertTrue(data["canceled"])
        self.assertFalse(target.exists())
        status, _headers, data = self.json_request("GET", f"/api/install/upload/{session_id}")
        self.assertEqual(status, 404)
        self.assertEqual(data["error"]["code"], "upload_not_found")

    def test_folder_chunks_require_path_and_bad_ranges_fail(self):
        status, _headers, begin = self.json_request(
            "POST", "/api/install/begin", {"kind": "folder", "filename": "My.app"}
        )
        self.assertEqual(status, 200)
        session_id = begin["session_id"]
        status, _headers, data = self.json_request(
            "PUT", f"/api/install/upload/{session_id}?offset=0&total=4", raw=b"data"
        )
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "invalid_path")

        headers = {"Content-Type": "application/octet-stream", "Content-Range": "bytes 0-1/10"}
        status, _headers, data = self.json_request(
            "PUT",
            f"/api/install/upload/{session_id}?path=My.app/Contents/Info.plist&offset=0&total=4",
            raw=b"data",
            headers=headers,
        )
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "invalid_offset")

        headers = {"Content-Type": "application/octet-stream", "Content-Range": "bytes 0-3/4"}
        status, _headers, data = self.json_request(
            "PUT",
            f"/api/install/upload/{session_id}?path=My.app/Contents/Info.plist&offset=0&total=4",
            raw=b"data",
            headers=headers,
        )
        self.assertEqual(status, 200, data)
        self.assertTrue(data["complete"])
        self.assertEqual(
            (self.data_dir / "tmp" / "uploads" / session_id / "files" / "My.app" / "Contents" / "Info.plist").read_bytes(),
            b"data",
        )


class BackgroundInstallApiTests(ApiTestBase):
    def _upload(self, name="Test.app.zip"):
        status, _headers, data = self.json_request("POST", "/api/install/begin", {"kind": "file", "filename": name})
        self.assertEqual(status, 200)
        session_id = data["session_id"]
        status, _headers, uploaded = self.json_request(
            "PUT",
            f"/api/install/upload/{session_id}",
            raw=b"zip-bytes",
            headers={"Content-Type": "application/octet-stream"},
        )
        self.assertEqual(status, 200, uploaded)
        return session_id

    def _wait_job(self, job_id, timeout=8.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            status, _headers, data = self.json_request("GET", f"/api/install/jobs/{job_id}")
            self.assertEqual(status, 200, data)
            if data["job"]["status"] != "running":
                return data["job"]
            time.sleep(0.03)
        self.fail("install job did not finish in time")

    def test_background_install_reports_progress_and_finishes(self):
        session_id = self._upload()
        calls = []

        def fake_install(target, move_source=False, log=None, progress=None):
            calls.append((Path(target), move_source))
            if log:
                log("Checking the uploaded app…")
            if progress:
                progress(0.5, "Installing Test.app…")
            return {
                "app": {
                    "id": "abcdef012345",
                    "name": "Test",
                    "bundle_name": "Test.app",
                    "version": "1.0",
                    "min_macos": "13.0",
                    "architectures": ["arm64"],
                },
                "warnings": ["Sample warning"],
            }

        with mock.patch.object(self.app.installer, "install_path", side_effect=fake_install):
            status, _headers, data = self.json_request(
                "POST", "/api/install/commit", {"session_id": session_id, "background": True}
            )
            self.assertEqual(status, 202, data)
            job = data["job"]
            self.assertIn(job["status"], ("running", "done"))
            finished = self._wait_job(job["id"])
        self.assertEqual(finished["status"], "done")
        self.assertEqual(finished["progress"], 1.0)
        self.assertEqual(finished["app"]["name"], "Test")
        self.assertEqual(finished["warnings"], ["Sample warning"])
        self.assertIn("Checking the uploaded app…", finished["steps"])
        self.assertIn("Installing Test.app…", finished["steps"])
        self.assertEqual(calls[0][0].name, "Test.app.zip")
        self.assertTrue(calls[0][1])
        self.assertFalse((self.data_dir / "tmp" / "uploads" / session_id).exists())

    def test_background_install_error_is_reported(self):
        session_id = self._upload("Broken.zip")
        with mock.patch.object(
            self.app.installer,
            "install_path",
            side_effect=AppError("This archive is not a valid app.", code="bad_app", status=400),
        ):
            status, _headers, data = self.json_request(
                "POST", "/api/install/commit", {"session_id": session_id, "background": True}
            )
            self.assertEqual(status, 202, data)
            finished = self._wait_job(data["job"]["id"])
        self.assertEqual(finished["status"], "error")
        self.assertEqual(finished["message"], "Not installed")
        self.assertEqual(finished["error"]["code"], "bad_app")
        self.assertIn("not a valid app", finished["error"]["message"])

    def test_unknown_or_bad_job_id(self):
        status, _headers, data = self.json_request("GET", "/api/install/jobs/0123456789abcdef")
        self.assertEqual(status, 404)
        self.assertEqual(data["error"]["code"], "install_job_not_found")
        status, _headers, data = self.json_request("GET", "/api/install/jobs/nope")
        self.assertEqual(status, 404)

    def test_commit_background_flag_must_be_boolean(self):
        status, _headers, data = self.json_request(
            "POST", "/api/install/commit", {"session_id": "a" * 24, "background": "yes"}
        )
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "bad_request")
        status, _headers, data = self.json_request("POST", "/api/install/commit", {})
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "bad_request")


class StaticUiTests(ApiTestBase):
    def test_tunnel_ui_hooks(self):
        status, _headers, app_js = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        self.assertIn("Display on demand", app_js.decode("utf-8"))

    def test_macos_ui_hooks(self):
        status, _headers, app_js = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        self.assertIn("parseMacVersion", app_js.decode("utf-8"))

    def test_upload_ui_hooks(self):
        status, _headers, app_js = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        text = app_js.decode("utf-8")
        for marker in ("uploadResumable", "cancelInstallUpload"):
            self.assertIn(marker, text)
        status, _headers, css = self.request("GET", "/static/styles.css")
        self.assertEqual(status, 200)
        self.assertIn(".job-row.is-canceled", css.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
