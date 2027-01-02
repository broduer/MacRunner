"""API and CLI tests for resumable uploads, background installs, disk, storage, and transfer."""

from __future__ import annotations

import http.client
import io
import json
import os
import stat
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from macrunner import cli
from macrunner.remote import RemoteError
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

        def fake_install(target, move_source=False, log=None, progress=None, cancel=None):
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
        self.assertFalse(calls[0][1])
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

    def test_cancel_running_background_install_frees_session(self):
        session_id = self._upload("Cancel.dmg")
        session_dir = self.data_dir / "tmp" / "uploads" / session_id
        entered = threading.Event()
        stop = threading.Event()

        def fake_install(target, move_source=False, log=None, progress=None, cancel=None):
            entered.set()
            deadline = time.time() + 5
            while time.time() < deadline and not stop.is_set():
                if progress:
                    progress(0.5, "Installing Cancel.app…")
                time.sleep(0.02)
            return {"app": {"id": "abcdef012345", "name": "Cancel", "bundle_name": "Cancel.app"}, "warnings": []}

        with mock.patch.object(self.app.installer, "install_path", side_effect=fake_install):
            try:
                status, _headers, data = self.json_request(
                    "POST", "/api/install/commit", {"session_id": session_id, "background": True}
                )
                self.assertEqual(status, 202, data)
                job_id = data["job"]["id"]
                self.assertTrue(entered.wait(2))
                status, _headers, blocked = self.json_request("DELETE", f"/api/install/upload/{session_id}")
                self.assertEqual(status, 409, blocked)
                self.assertEqual(blocked["error"]["code"], "upload_in_use")
                self.assertTrue(session_dir.is_dir())
                status, _headers, cancel = self.json_request(
                    "POST", f"/api/runtime/storage/uploads/{session_id}/cancel", {}
                )
                self.assertEqual(status, 200, cancel)
                self.assertTrue(cancel["canceled"])
                finished = self._wait_job(job_id)
            finally:
                stop.set()
        self.assertEqual(finished["status"], "canceled")
        self.assertEqual(finished["message"], "Canceled")
        self.assertFalse(session_dir.exists())
        status, _headers, data = self.json_request("GET", "/api/runtime/storage")
        self.assertEqual(status, 200, data)
        self.assertNotIn(session_id, {item["session_id"] for item in data["active_uploads"]})
        status, _headers, error = self.json_request("DELETE", f"/api/runtime/storage/uploads/{session_id}")
        self.assertEqual(status, 404)
        self.assertEqual(error["error"]["code"], "upload_not_found")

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


class DiskApiTests(ApiTestBase):
    def test_disk_endpoints_call_disk_manager_and_refresh(self):
        status, _headers, data = self.json_request("GET", "/api/runtime/vm/disk")
        self.assertEqual(status, 200, data)
        self.assertIn("disk", data)
        self.assertFalse(data["disk"]["disk_exists"])

        with mock.patch.object(self.app.disk, "info", return_value={"disk_exists": True, "available": True}):
            with mock.patch.object(self.app.disk, "check", return_value={"ok": True, "errors": 0}) as check:
                status, _headers, data = self.json_request("POST", "/api/runtime/vm/disk/check", {})
            self.assertEqual(status, 200, data)
            self.assertEqual(data["check"]["errors"], 0)
            check.assert_called_once()
            with mock.patch.object(self.app.disk, "compact", return_value={"ok": True, "saved_bytes": 100}) as compact:
                with mock.patch.object(self.app.runtime, "invalidate") as invalidate:
                    status, _headers, data = self.json_request("POST", "/api/runtime/vm/disk/compact", {})
                self.assertEqual(status, 200, data)
                self.assertEqual(data["compact"]["saved_bytes"], 100)
                compact.assert_called_once()
                invalidate.assert_called_once()
            with mock.patch.object(self.app.disk, "resize", return_value={"ok": True, "size_gb": 120}) as resize:
                with mock.patch.object(self.app.runtime, "invalidate") as invalidate:
                    status, _headers, data = self.json_request("POST", "/api/runtime/vm/disk/resize", {"size_gb": 120})
                self.assertEqual(status, 200, data)
                self.assertEqual(data["resize"]["size_gb"], 120)
                resize.assert_called_once_with(120)
                invalidate.assert_called_once()

    def test_disk_errors_use_error_envelope(self):
        with mock.patch.object(self.app.disk, "check", side_effect=AppError("Stop the VM first.", code="vm_running", status=409)):
            status, _headers, data = self.json_request("POST", "/api/runtime/vm/disk/check")
        self.assertEqual(status, 409)
        self.assertEqual(data["error"]["code"], "vm_running")
        status, _headers, data = self.json_request("POST", "/api/runtime/vm/disk/resize", {})
        self.assertEqual(status, 409)
        self.assertEqual(data["error"]["code"], "invalid_size")

class StorageApiTests(ApiTestBase):
    def test_storage_snapshot_and_clean_selected_item(self):
        cache = self.data_dir / "tools" / "cache"
        cache.mkdir(parents=True, exist_ok=True)
        (cache / "qemu-setup.exe").write_bytes(b"q" * 256)
        settings = self.data_dir / "config.json"
        before_settings = settings.read_bytes() if settings.exists() else b""

        status, _headers, data = self.json_request("GET", "/api/runtime/storage")
        self.assertEqual(status, 200, data)
        items = {item["id"]: item for item in data["items"]}
        self.assertIn("tools-cache", items)
        self.assertEqual(items["tools-cache"]["bytes"], 256)
        self.assertTrue(items["tools-cache"]["safe_to_remove"])
        self.assertGreaterEqual(data["total_reclaimable_bytes"], 256)

        status, _headers, result = self.json_request(
            "POST", "/api/runtime/storage/clean", {"ids": ["tools-cache"]}
        )
        self.assertEqual(status, 200, result)
        self.assertEqual(result["removed_ids"], ["tools-cache"])
        self.assertEqual(result["removed_bytes"], 256)
        self.assertFalse((cache / "qemu-setup.exe").exists())
        self.assertEqual(settings.read_bytes() if settings.exists() else b"", before_settings)
        remaining = {item["id"]: item for item in result["snapshot"]["items"]}
        self.assertNotIn("tools-cache", remaining)

    def test_storage_snapshot_lists_active_uploads_and_remove_now(self):
        created = self.app.uploads.create("file", "Partial.dmg")
        session_id = created["session_id"]
        self.app.uploads.write_chunk(session_id, None, 0, io.BytesIO(b"123456"), 6, total=100)
        session_dir = self.data_dir / "tmp" / "uploads" / session_id
        timestamp = time.time() - 2 * 3600
        os.utime(session_dir, (timestamp, timestamp))
        mtime = session_dir.stat().st_mtime
        expected_expires = (
            datetime.fromtimestamp(mtime + self.app.uploads.max_age_hours * 3600, timezone.utc)
            .replace(microsecond=0)
            .isoformat()
            .replace("+00:00", "Z")
        )

        status, _headers, data = self.json_request("GET", "/api/runtime/storage")
        self.assertEqual(status, 200, data)
        active = {item["session_id"]: item for item in data["active_uploads"]}
        self.assertIn(session_id, active)
        row = active[session_id]
        self.assertEqual(row["filename"], "Partial.dmg")
        self.assertEqual(row["kind"], "file")
        self.assertEqual(row["bytes"], 6)
        self.assertEqual(row["file_count"], 1)
        self.assertGreaterEqual(row["age_seconds"], 0)
        self.assertEqual(row["expires_at"], expected_expires)
        self.assertEqual(data["active_uploads_bytes"], 6)

        status, _headers, removed = self.json_request("DELETE", f"/api/runtime/storage/uploads/{session_id}")
        self.assertEqual(status, 200, removed)
        self.assertEqual(removed["removed"], session_id)
        self.assertEqual(removed["filename"], "Partial.dmg")
        self.assertEqual(removed["removed_bytes"], 6)
        self.assertEqual(removed["removed_files"], 1)
        self.assertFalse(session_dir.exists())
        self.assertEqual(removed["snapshot"]["active_uploads"], [])
        self.assertEqual(removed["snapshot"]["active_uploads_bytes"], 0)

        status, _headers, error = self.json_request("DELETE", f"/api/runtime/storage/uploads/{session_id}")
        self.assertEqual(status, 404)
        self.assertEqual(error["error"]["code"], "upload_not_found")
        status, _headers, error = self.json_request("DELETE", "/api/runtime/storage/uploads/bad-id")
        self.assertEqual(status, 404)
        self.assertEqual(error["error"]["code"], "not_found")

    def test_upload_lease_blocks_direct_delete_until_released(self):
        session_id = self._complete_upload("Lease.dmg", b"lease-bytes")
        session_dir = self.data_dir / "tmp" / "uploads" / session_id
        status, _headers, lease = self.json_request(
            "POST", f"/api/install/upload/{session_id}/lease", {"job_name": "Lease.dmg"}
        )
        self.assertEqual(status, 200, lease)
        self.assertTrue(lease["leased"])
        self.assertEqual(lease["job_name"], "Lease.dmg")

        status, _headers, data = self.json_request("GET", "/api/runtime/storage")
        self.assertEqual(status, 200, data)
        active = {item["session_id"]: item for item in data["active_uploads"]}
        self.assertTrue(active[session_id]["in_use"])
        self.assertEqual(active[session_id]["job_name"], "Lease.dmg")
        status, _headers, error = self.json_request("DELETE", f"/api/runtime/storage/uploads/{session_id}")
        self.assertEqual(status, 409, error)
        self.assertEqual(error["error"]["code"], "upload_in_use")
        self.assertIn("Lease.dmg", error["error"]["message"])
        self.assertTrue(session_dir.is_dir())
        status, _headers, error = self.json_request("DELETE", f"/api/install/upload/{session_id}")
        self.assertEqual(status, 409, error)
        self.assertEqual(error["error"]["code"], "upload_in_use")
        self.assertIn("Lease.dmg", error["error"]["message"])
        self.assertTrue(session_dir.is_dir())

        status, _headers, renewed = self.json_request(
            "POST", f"/api/install/upload/{session_id}/lease", {"job_name": "Lease.dmg"}
        )
        self.assertEqual(status, 200, renewed)
        self.assertTrue(renewed["leased"])
        status, _headers, released = self.json_request("DELETE", f"/api/install/upload/{session_id}/lease")
        self.assertEqual(status, 200, released)
        self.assertTrue(released["released"])
        status, _headers, removed = self.json_request("DELETE", f"/api/install/upload/{session_id}")
        self.assertEqual(status, 200, removed)
        self.assertTrue(removed["canceled"])
        self.assertFalse(session_dir.exists())

    def test_upload_lease_expires_for_abandoned_tab(self):
        session_id = self._complete_upload("Abandoned.dmg", b"lease-bytes")
        session_dir = self.data_dir / "tmp" / "uploads" / session_id
        self.app.uploads.lease_seconds = 0.05
        status, _headers, lease = self.json_request("POST", f"/api/install/upload/{session_id}/lease", {})
        self.assertEqual(status, 200, lease)
        self.assertTrue(lease["leased"])
        self.assertEqual(lease["job_name"], "Abandoned.dmg")
        time.sleep(0.1)

        status, _headers, data = self.json_request("GET", "/api/runtime/storage")
        self.assertEqual(status, 200, data)
        active = {item["session_id"]: item for item in data["active_uploads"]}
        self.assertFalse(active[session_id]["in_use"])
        self.assertEqual(active[session_id]["job_name"], "")
        status, _headers, removed = self.json_request("DELETE", f"/api/runtime/storage/uploads/{session_id}")
        self.assertEqual(status, 200, removed)
        self.assertEqual(removed["removed"], session_id)
        self.assertFalse(session_dir.exists())

    def test_remove_now_deletes_a_partial_upload_session(self):
        created = self.app.uploads.create("file", "Uploading.dmg")
        session_id = created["session_id"]
        self.app.uploads.write_chunk(session_id, None, 0, io.BytesIO(b"chunk"), 5, total=50)
        session_dir = self.data_dir / "tmp" / "uploads" / session_id
        part = session_dir / "files" / ".Uploading.dmg.upload.part"
        self.assertTrue(part.is_file())

        status, _headers, data = self.json_request("DELETE", f"/api/runtime/storage/uploads/{session_id}")
        self.assertEqual(status, 200, data)
        self.assertTrue(data["ok"])
        self.assertEqual(data["removed"], session_id)
        self.assertEqual(data["removed_bytes"], 5)
        self.assertEqual(data["removed_files"], 1)
        self.assertFalse(session_dir.exists())
        status, _headers, error = self.json_request("GET", f"/api/install/upload/{session_id}")
        self.assertEqual(status, 404)
        self.assertEqual(error["error"]["code"], "upload_not_found")

    def test_expired_upload_session_is_hidden_and_removed_while_server_runs(self):
        created = self.app.uploads.create("file", "Old.dmg")
        session_id = created["session_id"]
        self.app.uploads.write_chunk(session_id, None, 0, io.BytesIO(b"old"), 3, total=10)
        session_dir = self.data_dir / "tmp" / "uploads" / session_id
        old = time.time() - 48 * 3600
        os.utime(session_dir, (old, old))

        status, _headers, data = self.json_request("GET", "/api/runtime/storage")
        self.assertEqual(status, 200, data)
        self.assertEqual(data["active_uploads"], [])
        self.assertEqual(data["active_uploads_bytes"], 0)
        status, _headers, error = self.json_request("GET", f"/api/install/upload/{session_id}")
        self.assertEqual(status, 404)
        self.assertEqual(error["error"]["code"], "upload_not_found")
        self.assertFalse(session_dir.exists())

    def _complete_upload(self, filename="Busy.dmg", payload=b"file-bytes"):
        status, _headers, begin = self.json_request(
            "POST", "/api/install/begin", {"kind": "file", "filename": filename}
        )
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

    def test_remove_now_blocks_busy_transfer_session_and_frees_it(self):
        session_id = self._complete_upload("Busy note.txt", b"hello")
        session_dir = self.data_dir / "tmp" / "uploads" / session_id
        started = threading.Event()
        release = threading.Event()
        host = mock.Mock()

        def fake_send(source, folder="MacRunner"):
            started.set()
            release.wait(5)
            raise RemoteError("offline")

        host.send_file.side_effect = fake_send
        result: dict[str, object] = {}

        def run():
            with mock.patch.object(self.app.runtime, "require_online"), mock.patch.object(
                self.app.runtime, "get_host", return_value=host
            ):
                result["response"] = self.json_request(
                    "POST", "/api/transfer/send", {"session_id": session_id, "folder": "MacRunner"}
                )

        worker = threading.Thread(target=run)
        worker.start()
        self.assertTrue(started.wait(3))
        try:
            status, _headers, data = self.json_request("GET", "/api/runtime/storage")
            self.assertEqual(status, 200, data)
            active = {item["session_id"]: item for item in data["active_uploads"]}
            self.assertIn(session_id, active)
            self.assertTrue(active[session_id]["in_use"])
            self.assertEqual(active[session_id]["job_name"], "Busy note.txt")
            status, _headers, error = self.json_request("DELETE", f"/api/runtime/storage/uploads/{session_id}")
            self.assertEqual(status, 409, error)
            self.assertEqual(error["error"]["code"], "upload_in_use")
            self.assertIn("Busy note.txt", error["error"]["message"])
            self.assertTrue(session_dir.is_dir())
        finally:
            release.set()
            worker.join(5)
        self.assertFalse(worker.is_alive())
        status, _headers, _response = result["response"]
        self.assertNotEqual(status, 200)

        status, _headers, data = self.json_request("GET", "/api/runtime/storage")
        self.assertEqual(status, 200, data)
        active = {item["session_id"]: item for item in data["active_uploads"]}
        self.assertIn(session_id, active)
        self.assertFalse(active[session_id]["in_use"])
        self.assertEqual(active[session_id]["job_name"], "")
        status, _headers, removed = self.json_request("DELETE", f"/api/runtime/storage/uploads/{session_id}")
        self.assertEqual(status, 200, removed)
        self.assertEqual(removed["removed"], session_id)
        self.assertFalse(session_dir.exists())

    def test_remove_now_blocks_busy_install_job_session(self):
        session_id = self._complete_upload("Busy Install.dmg", b"dmg-bytes")
        session_dir = self.data_dir / "tmp" / "uploads" / session_id
        entered = threading.Event()
        release = threading.Event()

        def fake_install_path(path, **kwargs):
            entered.set()
            release.wait(5)
            return {
                "app": {"id": "abc123abc123", "name": "Busy", "bundle_name": "Busy.app", "version": "1.0", "path": "/apps/busy"},
                "warnings": [],
                "log_id": "log1234567890abc",
            }

        with mock.patch.object(self.app.installer, "install_path", side_effect=fake_install_path):
            status, _headers, started = self.json_request(
                "POST", "/api/install/commit", {"session_id": session_id, "background": True}
            )
            self.assertEqual(status, 202, started)
            job_id = started["job"]["id"]
            self.assertTrue(entered.wait(3))
            try:
                status, _headers, data = self.json_request("GET", "/api/runtime/storage")
                self.assertEqual(status, 200, data)
                active = {item["session_id"]: item for item in data["active_uploads"]}
                self.assertIn(session_id, active)
                self.assertTrue(active[session_id]["in_use"])
                self.assertEqual(active[session_id]["job_name"], "Busy Install.dmg")
                status, _headers, error = self.json_request(
                    "DELETE", f"/api/runtime/storage/uploads/{session_id}"
                )
                self.assertEqual(status, 409, error)
                self.assertEqual(error["error"]["code"], "upload_in_use")
                self.assertTrue(session_dir.is_dir())
            finally:
                release.set()
            deadline = time.time() + 5
            job = None
            while time.time() < deadline:
                status, _headers, data = self.json_request("GET", f"/api/install/jobs/{job_id}")
                self.assertEqual(status, 200, data)
                job = data["job"]
                if job["status"] != "running":
                    break
                time.sleep(0.02)
            self.assertIsNotNone(job)
            self.assertEqual(job["status"], "done")
        self.assertFalse(session_dir.exists())
        status, _headers, data = self.json_request("GET", "/api/runtime/storage")
        self.assertEqual(status, 200, data)
        self.assertNotIn(session_id, {item["session_id"] for item in data["active_uploads"]})

    def test_storage_clean_ignores_unknown_and_path_like_ids(self):
        protected = self.data_dir / "vm" / "macOS.qcow2"
        protected.parent.mkdir(parents=True, exist_ok=True)
        protected.write_bytes(b"protected disk")
        cache = self.data_dir / "tools" / "cache"
        cache.mkdir(parents=True, exist_ok=True)
        (cache / "keep.exe").write_bytes(b"cache")

        status, _headers, data = self.json_request("POST", "/api/runtime/storage/clean", {"ids": "tools-cache"})
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "bad_request")
        status, _headers, data = self.json_request(
            "POST", "/api/runtime/storage/clean", {"ids": ["../vm/macOS.qcow2", "does-not-exist"]}
        )
        self.assertEqual(status, 200, data)
        self.assertEqual(data["removed_ids"], [])
        self.assertEqual(data["removed_bytes"], 0)
        self.assertEqual(protected.read_bytes(), b"protected disk")
        self.assertTrue((cache / "keep.exe").is_file())
        items = {item["id"]: item for item in data["snapshot"]["items"]}
        self.assertIn("tools-cache", items)
        self.assertNotIn("vm", items)


class TransferApiTests(ApiTestBase):
    def _upload_file(self, data=b"hello"):
        status, _headers, begin = self.json_request(
            "POST", "/api/install/begin", {"kind": "file", "filename": "note.txt"}
        )
        self.assertEqual(status, 200)
        session_id = begin["session_id"]
        status, _headers, uploaded = self.json_request(
            "PUT", f"/api/install/upload/{session_id}", raw=data, headers={"Content-Type": "application/octet-stream"}
        )
        self.assertEqual(status, 200, uploaded)
        return session_id

    def test_send_uploaded_file_to_mac(self):
        session_id = self._upload_file(b"hello")
        host = mock.Mock()
        sent_data = []

        def fake_send(source, folder="MacRunner"):
            sent_data.append(Path(source).read_bytes())
            return {
                "filename": "note.txt",
                "folder": folder,
                "remote_path": "~/Downloads/note.txt",
                "size_bytes": 5,
            }

        host.send_file.side_effect = fake_send
        with mock.patch.object(self.app.runtime, "require_online"), mock.patch.object(
            self.app.runtime, "get_host", return_value=host
        ):
            status, _headers, data = self.json_request(
                "POST", "/api/transfer/send", {"session_id": session_id, "folder": "Downloads"}
            )
        self.assertEqual(status, 200, data)
        self.assertTrue(data["ok"])
        self.assertEqual(data["remote_path"], "~/Downloads/note.txt")
        host.send_file.assert_called_once()
        self.assertEqual(host.send_file.call_args.kwargs["folder"], "Downloads")
        self.assertEqual(sent_data, [b"hello"])
        self.assertFalse((self.data_dir / "tmp" / "uploads" / session_id).exists())
        status, _headers, data = self.json_request("POST", "/api/transfer/send", {})
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "bad_request")

    def test_prepare_download_and_stream_once(self):
        host = mock.Mock()

        def fake_download(remote_path, local_path):
            Path(local_path).write_bytes(b"pdf-bytes")
            return {"size_bytes": 9}

        host.download.side_effect = fake_download
        with mock.patch.object(self.app.runtime, "require_online"), mock.patch.object(
            self.app.runtime, "get_host", return_value=host
        ):
            status, _headers, data = self.json_request(
                "POST", "/api/transfer/prepare-download", {"path": "~/Documents/My Report.pdf"}
            )
        self.assertEqual(status, 200, data)
        self.assertEqual(data["filename"], "My Report.pdf")
        self.assertEqual(data["size_bytes"], 9)
        token = data["token"]

        status, headers, body = self.request("GET", f"/api/transfer/download/{token}")
        self.assertEqual(status, 200)
        self.assertEqual(body, b"pdf-bytes")
        self.assertIn("attachment; filename=\"My Report.pdf\"", headers["content-disposition"])
        self.assertEqual(headers["content-length"], "9")
        # The server removes the token in a finally block after it sends the body.
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline and (self.app.transfers.root / f"{token}.json").exists():
            time.sleep(0.01)
        status, _headers, data = self.json_request("GET", f"/api/transfer/download/{token}")
        self.assertEqual(status, 404)
        self.assertEqual(data["error"]["code"], "transfer_not_found")
        with mock.patch.object(self.app.runtime, "require_online"), mock.patch.object(
            self.app.runtime, "get_host", return_value=host
        ):
            status, _headers, data = self.json_request("POST", "/api/transfer/prepare-download", {})
        self.assertEqual(status, 400)
        self.assertEqual(data["error"]["code"], "bad_request")

    def test_cancel_active_transfer_send_frees_session(self):
        session_id = self._upload_file(b"cancel-transfer")
        session_dir = self.data_dir / "tmp" / "uploads" / session_id
        started = threading.Event()

        class CancelHost:
            def send_file(self, source, folder="MacRunner", cancel_event=None):
                started.set()
                if cancel_event is not None:
                    cancel_event.wait(5)
                if cancel_event is not None and cancel_event.is_set():
                    raise RemoteError("The file transfer was canceled.", code="transfer_canceled", status=409)
                return {
                    "filename": "note.txt",
                    "folder": folder,
                    "remote_path": f"~/{folder}/note.txt",
                    "size_bytes": Path(source).stat().st_size,
                }

        host = CancelHost()
        outcome = {}

        def run():
            with mock.patch.object(self.app.runtime, "require_online"), mock.patch.object(
                self.app.runtime, "get_host", return_value=host
            ):
                outcome["response"] = self.json_request(
                    "POST", "/api/transfer/send", {"session_id": session_id, "folder": "MacRunner"}
                )

        worker = threading.Thread(target=run)
        worker.start()
        self.assertTrue(started.wait(3))
        try:
            status, _headers, data = self.json_request("GET", "/api/runtime/storage")
            self.assertEqual(status, 200, data)
            active = {item["session_id"]: item for item in data["active_uploads"]}
            self.assertTrue(active[session_id]["in_use"])
            self.assertEqual(active[session_id]["job_name"], "note.txt")
            status, _headers, cancel = self.json_request(
                "POST", f"/api/runtime/storage/uploads/{session_id}/cancel", {}
            )
            self.assertEqual(status, 200, cancel)
            self.assertTrue(cancel["canceled"])
        finally:
            worker.join(5)
            self.assertFalse(worker.is_alive())
        status, _headers, response = outcome["response"]
        self.assertEqual(status, 200, response)
        self.assertTrue(response["canceled"])
        self.assertFalse(session_dir.exists())
        status, _headers, data = self.json_request("GET", "/api/runtime/storage")
        self.assertEqual(status, 200, data)
        self.assertNotIn(session_id, {item["session_id"] for item in data["active_uploads"]})

    def test_transfer_offline_error_is_reported(self):
        from macrunner.runtime import RuntimeOffline

        session_id = self._upload_file()
        with mock.patch.object(self.app.runtime, "require_online", side_effect=RuntimeOffline("The Mac is offline.")):
            status, _headers, data = self.json_request(
                "POST", "/api/transfer/send", {"session_id": session_id, "folder": "Downloads"}
            )
        self.assertEqual(status, 409)
        self.assertEqual(data["error"]["code"], "runtime_offline")
        self.assertIn("offline", data["error"]["message"].lower())


class StaticUiTests(ApiTestBase):
    def test_tunnel_ui_hooks(self):
        status, _headers, app_js = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        self.assertNotIn("Display on demand", app_js.decode("utf-8"))
        status, _headers, display_js = self.request("GET", "/static/display.js")
        self.assertEqual(status, 200)
        self.assertIn("Display on demand", display_js.decode("utf-8"))

    def test_macos_ui_hooks(self):
        status, _headers, app_js = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        self.assertIn("parseMacVersion", app_js.decode("utf-8"))

    def test_runtime_ui_hooks(self):
        status, _headers, app_js = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        app_text = app_js.decode("utf-8")
        self.assertIn("./runtime.js", app_text)
        self.assertNotIn("function runtimePageHtml(", app_text)
        self.assertNotIn("async function startVm(", app_text)
        self.assertNotIn("function saveRuntimeSettings(", app_text)
        status, _headers, runtime_js = self.request("GET", "/static/runtime.js")
        self.assertEqual(status, 200)
        runtime_text = runtime_js.decode("utf-8")
        for marker in (
            "createRuntimeController",
            "runtimePageHtml",
            "runtimeFormHtml",
            "firstBootPanelHtml",
            "sshKeyPanelHtml",
            "saveRuntimeSettings",
            "testRuntime",
            "startVm",
            "stopVm",
            "refreshRuntimeLivePanel",
            "syncFirstBootPanel",
            "/api/runtime/ssh-key",
            "/api/runtime/qemu/start",
            "/api/runtime/qemu/stop",
            "/api/runtime/test",
            "f-proxy-url",
            "runtime-job-history-host",
        ):
            self.assertIn(marker, runtime_text)
        self.assertNotIn("state.install", runtime_text)

    def test_display_ui_hooks(self):
        status, _headers, app_js = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        app_text = app_js.decode("utf-8")
        self.assertIn("./display.js", app_text)
        self.assertIn("stageCardHtml()", app_text)
        self.assertNotIn("function stageBodyHtml(", app_text)
        self.assertNotIn("async function connectVNC(", app_text)
        self.assertNotIn("async function disconnectVNC(", app_text)
        self.assertNotIn("async function toggleVncFullscreen(", app_text)
        self.assertNotIn("function askPassword(", app_text)
        self.assertNotIn("function submitPasswordForm(", app_text)
        self.assertNotIn("/api/display", app_text)
        self.assertNotIn("./vendor/novnc/core/rfb.js", app_text)
        self.assertNotIn("state.stageSig", app_text)
        status, _headers, display_js = self.request("GET", "/static/display.js")
        self.assertEqual(status, 200)
        display_text = display_js.decode("utf-8")
        for marker in (
            "createDisplayController",
            "stageCardHtml",
            "stageArtHtml",
            "stagePlaceholderInner",
            "stageBodyHtml",
            "stageSignature",
            "syncStage",
            "cleanupVNC",
            "connectVNC",
            "disconnectVNC",
            "toggleVncFullscreen",
            "askPassword",
            "submitPasswordForm",
            "/api/display",
            "new RFB",
            "./vendor/novnc/core/rfb.js",
            "vnc-target",
            "fullscreen-vnc",
            "password-form",
            "This Mac needs a password",
            "The Mac display disconnected",
            "clipboard.toolbarButtonHtml()",
            "clipboard.panelHtml()",
        ):
            self.assertIn(marker, display_text)
        self.assertNotIn("state.install", display_text)
        self.assertNotIn("/api/install/", display_text)

    def test_app_actions_ui_hooks(self):
        status, _headers, app_js = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        app_text = app_js.decode("utf-8")
        self.assertIn("./app-actions.js", app_text)
        self.assertNotIn("function openAppDetail(", app_text)
        self.assertNotIn("function launchApp(", app_text)
        status, _headers, actions_js = self.request("GET", "/static/app-actions.js")
        self.assertEqual(status, 200)
        actions_text = actions_js.decode("utf-8")
        for marker in (
            "createAppActionsController",
            "openAppDetail",
            "openRemoveDialog",
            "launchApp",
            "quitApp",
            "confirmRemoveApp",
            "/api/launch/jobs/",
        ):
            self.assertIn(marker, actions_text)
        self.assertNotIn("state.install", actions_text)

    def test_mac_picker_ui_hooks(self):
        status, _headers, app_js = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        app_text = app_js.decode("utf-8")
        self.assertIn("./mac-picker.js", app_text)
        self.assertNotIn("function openMacAppPicker(", app_text)
        self.assertNotIn("function renderMacAppPicker(", app_text)
        self.assertNotIn("function returnMacApp(", app_text)
        self.assertNotIn("/api/transfer/mac-apps", app_text)
        status, _headers, picker_js = self.request("GET", "/static/mac-picker.js")
        self.assertEqual(status, 200)
        picker_text = picker_js.decode("utf-8")
        for marker in (
            "createMacPickerController",
            "openMacAppPicker",
            "returnMacApp",
            "macAppPickerHtml",
            "Get an app from the Mac",
            "Bring app to library",
            "/api/transfer/mac-apps",
            "/api/transfer/mac-app",
            "mac-app-list",
            "mac-app-search",
            "mac-app-return-error",
            "error.logId",
        ):
            self.assertIn(marker, picker_text)
        for forbidden in (
            "state.install",
            "installModalHtml",
            "loadInstallLogs",
            "openInstallModal",
            "refreshAppsAfterInstall",
        ):
            self.assertNotIn(forbidden, picker_text)
        status, _headers, flow_js = self.request("GET", "/static/install-flow.js")
        self.assertEqual(status, 200)
        self.assertIn("restoreInstallModal", flow_js.decode("utf-8"))

    def test_upload_ui_hooks(self):
        status, _headers, app_js = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        app_text = app_js.decode("utf-8")
        self.assertIn("./install-flow.js", app_text)
        self.assertIn("./upload.js", app_text)
        self.assertIn("freshInstallState()", app_text)
        self.assertIn("clearInstallJobs", app_text)
        self.assertIn('if (current.type === "install") clearInstallJobs();', app_text)
        status, _headers, upload_js = self.request("GET", "/static/upload.js")
        self.assertEqual(status, 200)
        upload_text = upload_js.decode("utf-8")
        for marker in ("createUploadTransport", "uploadResumable", "/api/install/upload/"):
            self.assertIn(marker, upload_text)
        self.assertNotIn("state.install", upload_text)
        status, _headers, flow_js = self.request("GET", "/static/install-flow.js")
        self.assertEqual(status, 200)
        flow_text = flow_js.decode("utf-8")
        for marker in (
            "uploadResumable",
            "cancelInstallUpload",
            "uploadError",
            "clearInstallJobs",
            "releaseJobPayload",
            "freshInstallState",
        ):
            self.assertIn(marker, flow_text)
        self.assertNotIn("activeXhr", flow_text)
        status, _headers, css = self.request("GET", "/static/styles.css")
        self.assertEqual(status, 200)
        self.assertIn(".job-row.is-canceled", css.decode("utf-8"))

    def test_disk_ui_hooks(self):
        status, _headers, app_js = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        self.assertIn("./vm-maintenance.js", app_js.decode("utf-8"))
        status, _headers, maintenance_js = self.request("GET", "/static/vm-maintenance.js")
        self.assertEqual(status, 200)
        text = maintenance_js.decode("utf-8")
        for marker in ("runtime-disk-host", "confirm-compact-disk"):
            self.assertIn(marker, text)
        status, _headers, css = self.request("GET", "/static/styles.css")
        self.assertEqual(status, 200)
        self.assertIn(".disk-grid", css.decode("utf-8"))

    def test_transfer_ui_hooks(self):
        status, _headers, app_js = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        text = app_js.decode("utf-8")
        for marker in ("runtime-transfer-host", "pick-transfer-file", "receive-file"):
            self.assertIn(marker, text)
        start = text.index("async function handleTransferFileInput")
        end = text.index("\nasync function receiveFile", start)
        transfer_body = text[start:end]
        self.assertIn("uploadResumable(", transfer_body)
        self.assertNotIn("state.install", transfer_body)
        status, _headers, index_html = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn('id="transfer-file-input"', index_html.decode("utf-8"))
        status, _headers, css = self.request("GET", "/static/styles.css")
        self.assertEqual(status, 200)
        self.assertIn(".transfer-progress", css.decode("utf-8"))

    def test_storage_ui_hooks(self):
        status, _headers, app_js = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        text = app_js.decode("utf-8")
        for marker in (
            "./storage.js",
            "createStorageController",
            "refreshStorageDom",
            "loadStorage",
            "removeActiveUpload",
            "clean-storage",
            "onUploadOwnerChange",
            "state.transfer.sessionId",
            "fileName: file.name",
            "inPlace: true",
            "cancelUploadJob",
            "onUploadProgress",
            "cancelAllInstallJobs",
            "openCancelAllDialog",
            "cancel-all-install-jobs",
            "confirm-cancel-all-uploads",
        ):
            self.assertIn(marker, text)
        for forbidden in (
            "function storageCardHtml(",
            "async function loadStorage(",
            "async function removeActiveUpload(",
            "function storageSafeIds(",
            "function syncStorageSelectionUi(",
            "function openCleanStorageDialog(",
            "async function cleanStorage(",
            "/api/runtime/storage/uploads/",
            "Active uploads",
            "Remove now",
        ):
            self.assertNotIn(forbidden, text)
        status, _headers, storage_js = self.request("GET", "/static/storage.js")
        self.assertEqual(status, 200)
        storage_text = storage_js.decode("utf-8")
        for marker in (
            "createStorageController",
            "storageCardHtml",
            "storageSafeIds",
            "syncStorageSelectionUi",
            "refreshStorageDom",
            "loadStorage",
            "removeActiveUpload",
            "openCleanStorageDialog",
            "cleanStorage",
            "handleChange",
            "refreshActiveUploadTimes",
            "runtime-storage-host",
            "scan the data folder",
            "clean-storage",
            "active-uploads",
            "Active uploads",
            "remove-active-upload",
            "Remove now",
            "In use",
            "data-upload-age",
            "data-upload-expires",
            "storageUploadBusy",
            "/api/runtime/storage",
            "/api/runtime/storage/clean",
            "/api/runtime/storage/uploads/",
            "/cancel",
            "active-uploads-live",
            "aria-live",
            "Skipped ",
            "skipped_in_use",
            "cancel-active-upload",
            "confirm-cancel-upload",
            "data-upload-progress",
            "restoreStorageFocus",
            "active-upload-batch",
            "cancel-all-install-jobs",
            "confirm-cancel-all-uploads",
            "Cancel all",
            "__all__",
            "job_kind",
        ):
            self.assertIn(marker, storage_text)
        self.assertNotIn("/api/install/", storage_text)
        self.assertNotIn("uploadResumable", storage_text)
        status, _headers, flow_js = self.request("GET", "/static/install-flow.js")
        self.assertEqual(status, 200)
        flow_text = flow_js.decode("utf-8")
        self.assertIn("onUploadOwnerChange", flow_text)
        self.assertGreaterEqual(flow_text.count("onUploadOwnerChange()"), 5)
        status, _headers, css = self.request("GET", "/static/styles.css")
        self.assertEqual(status, 200)
        css_text = css.decode("utf-8")
        for marker in (".storage-row", ".confirm-list", ".active-upload-in-use", ".active-upload-job", ".active-upload-batch", ".storage-clean-skipped"):
            self.assertIn(marker, css_text)


    def test_followup_job_ui_hooks(self):
        status, _headers, app_js = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        app_text = app_js.decode("utf-8")
        for marker in (
            "/api/install/jobs/cancel-all",
            "/api/install/queue/",
            "retryInstallJob",
            "resumeActiveLaunch",
            "cancelQueueItem",
            "cancel-launch",
            "cancel-queue-item",
            "/api/install/queue/pause",
            "/retry",
            "/move",
            "setQueuePaused",
            "retryQueueItem",
            "moveQueueItem",
            "toggle-queue-pause",
            "retry-queue-item",
            "move-queue-item",
            "queue-paused-note",
        ):
            self.assertIn(marker, app_text)
        status, _headers, actions_js = self.request("GET", "/static/app-actions.js")
        self.assertEqual(status, 200)
        actions_text = actions_js.decode("utf-8")
        for marker in ("/api/launch/jobs", "cancel-launch", "resumeActiveLaunch", "launch_interrupted", "/cancel"):
            self.assertIn(marker, actions_text)
        status, _headers, flow_js = self.request("GET", "/static/install-flow.js")
        self.assertEqual(status, 200)
        flow_text = flow_js.decode("utf-8")
        for marker in (
            "MAX_CONCURRENT_INSTALLS = 2",
            "canHideInstallModal",
            "Retry install",
            "retryInstallJob",
            "resumeUploadSession",
            "resume: true",
            "active=true",
            "includeFinished: true",
            "install_interrupted",
            "/api/install/jobs/",
            "/retry",
        ):
            self.assertIn(marker, flow_text)
        status, _headers, storage_js = self.request("GET", "/static/storage.js")
        self.assertEqual(status, 200)
        storage_text = storage_js.decode("utf-8")
        for marker in ("resume-active-upload", "Resume", "cancelAllJobs"):
            self.assertIn(marker, storage_text)
        self.assertNotIn("/api/install/", storage_text)

    def test_job_history_ui_hooks(self):
        status, _headers, app_js = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        app_text = app_js.decode("utf-8")
        for marker in (
            "./job-history.js",
            "createJobHistoryController",
            "refreshJobHistoryDom",
            "openClearJobHistoryDialog",
            "confirmClearJobHistory",
            "jobHistory",
            "refresh-job-history",
            "clear-install-history",
            "clear-launch-history",
            "confirm-clear-job-history",
        ):
            self.assertIn(marker, app_text)
        self.assertNotIn("function jobHistoryCardHtml(", app_text)
        self.assertNotIn("/api/launch/jobs/clear", app_text)
        status, _headers, history_js = self.request("GET", "/static/job-history.js")
        self.assertEqual(status, 200)
        history_text = history_js.decode("utf-8")
        for marker in (
            "createJobHistoryController",
            "Saved job history",
            "Install jobs",
            "Launch jobs",
            "Clear history",
            "No saved ${label} jobs yet.",
            "/api/install/jobs",
            "/api/launch/jobs",
            "/api/install/jobs/clear",
            "/api/launch/jobs/clear",
            "clear-install-history",
            "clear-launch-history",
            "confirm-clear-job-history",
            "data-job-kind",
            "job-history-row",
            "data-job-history-section",
        ):
            self.assertIn(marker, history_text)
        self.assertNotIn("state.install", history_text)
        status, _headers, css = self.request("GET", "/static/styles.css")
        self.assertEqual(status, 200)
        css_text = css.decode("utf-8")
        for marker in (".job-history-section", ".job-history-row", ".job-history-status", ".job-history-empty"):
            self.assertIn(marker, css_text)


class CliTests(ApiTestBase):
    def test_cli_disk_commands(self):
        parser = cli.build_parser()
        resize = parser.parse_args(["vm", "disk-resize", "120", "--json"])
        self.assertEqual(resize.command, "vm")
        self.assertEqual(resize.vm_command, "disk-resize")
        self.assertEqual(resize.size_gb, 120)
        info = parser.parse_args(["vm", "disk-info", "--json"])
        self.assertEqual(info.vm_command, "disk-info")

    def test_cli_disk_command_calls_context_disk(self):
        context = mock.Mock()
        context.disk.info.return_value = {
            "disk_path": "C:/data/vm/macOS.qcow2",
            "disk_format": "qcow2",
            "virtual_size_bytes": 80 * 1024 ** 3,
            "actual_size_bytes": 10 * 1024 ** 3,
            "vm_running": False,
            "available": True,
            "reason": "",
        }
        context.disk.resize.return_value = {
            "old_virtual_size_bytes": 80 * 1024 ** 3,
            "new_virtual_size_bytes": 120 * 1024 ** 3,
            "note": "Restart the VM after resizing.",
        }
        with mock.patch.object(cli, "_context", return_value=context):
            code = cli.main(["vm", "disk-info", "--json"])
        self.assertEqual(code, 0)
        context.disk.info.assert_called_once()
        context.disk.resize.assert_not_called()
        with mock.patch.object(cli, "_context", return_value=context):
            code = cli.main(["vm", "disk-resize", "120"])
        self.assertEqual(code, 0)
        context.disk.resize.assert_called_once_with(120)

    def test_cli_transfer_commands(self):
        parser = cli.build_parser()
        send = parser.parse_args(["send", "report.pdf", "--folder", "Downloads", "--json"])
        self.assertEqual(send.command, "send")
        self.assertEqual(send.path, "report.pdf")
        self.assertEqual(send.folder, "Downloads")
        self.assertTrue(send.json)
        receive = parser.parse_args(["receive", "~/Documents/report.pdf", "-o", "out.pdf", "--json"])
        self.assertEqual(receive.command, "receive")
        self.assertEqual(receive.remote_path, "~/Documents/report.pdf")
        self.assertEqual(receive.output, "out.pdf")
        self.assertIn("send", cli.COMMANDS)
        self.assertIn("receive", cli.COMMANDS)

    def test_cli_cleanup_command(self):
        parser = cli.build_parser()
        cleanup = parser.parse_args(["cleanup", "--clean", "--ids", "tools-cache", "stale-tmp", "--json"])
        self.assertEqual(cleanup.command, "cleanup")
        self.assertTrue(cleanup.clean)
        self.assertEqual(cleanup.ids, ["tools-cache", "stale-tmp"])
        self.assertIn("cleanup", cli.COMMANDS)

    def test_cli_vm_import_command(self):
        parser = cli.build_parser()
        parsed = parser.parse_args(["vm", "import", "C:/VMs/MacRunner", "--macos", "tahoe", "--json"])
        self.assertEqual(parsed.command, "vm")
        self.assertEqual(parsed.vm_command, "import")
        self.assertEqual(parsed.folder, "C:/VMs/MacRunner")
        self.assertEqual(parsed.macos, "tahoe")
        self.assertTrue(parsed.json)

        state = {
            "status": "done",
            "ready": True,
            "macos_version": "sequoia",
            "macos_label": "macOS Sequoia (15)",
            "disk_gb": 96,
            "message": "Your macOS VM is ready from imported files. Click Start VM, then connect to the display.",
        }
        context = mock.Mock()
        context.provisioner.import_existing.return_value = state
        context.config_store.load.return_value = {
            "runtime": {"qemu": {"disk_image": "C:\\VMs\\existing\\macOS.qcow2", "qemu_dir": "C:\\VMs\\existing\\tools\\qemu"}}
        }
        out = io.StringIO()
        with mock.patch.object(cli, "_context", return_value=context), redirect_stdout(out):
            code = cli.main(["vm", "import", "C:/VMs/existing", "--macos", "sequoia"])
        self.assertEqual(code, 0)
        context.provisioner.import_existing.assert_called_once_with("C:/VMs/existing", macos_version="sequoia")
        text = out.getvalue()
        self.assertIn("Imported VM files: macOS Sequoia (15) (96 GB disk).", text)
        self.assertIn("macOS.qcow2", text)
        self.assertIn("Click Start VM", text)

        out = io.StringIO()
        with mock.patch.object(cli, "_context", return_value=context), redirect_stdout(out):
            code = cli.main(["vm", "import", "C:/VMs/existing", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue()), state)
        context.provisioner.import_existing.assert_called_with("C:/VMs/existing", macos_version=None)

        context.provisioner.import_existing.side_effect = AppError("The import folder is missing required VM files: OpenCore.img.", code="import_incomplete")
        out = io.StringIO()
        with mock.patch.object(cli, "_context", return_value=context), redirect_stdout(out):
            code = cli.main(["vm", "import", "C:/VMs/bad", "--json"])
        self.assertEqual(code, 1)
        error = json.loads(out.getvalue())
        self.assertFalse(error["ok"])
        self.assertEqual(error["error"]["code"], "import_incomplete")
        self.assertIn("OpenCore.img", error["error"]["message"])

        err = io.StringIO()
        with mock.patch.object(cli, "_context", return_value=context), redirect_stderr(err):
            code = cli.main(["vm", "import", "C:/VMs/bad"])
        self.assertEqual(code, 1)
        self.assertIn("OpenCore.img", err.getvalue())

    def test_app_context_close_closes_runtime(self):
        with tempfile.TemporaryDirectory() as tmp:
            context = AppContext(Path(tmp))
            with mock.patch.object(context.runtime, "close") as runtime_close:
                context.close()
            runtime_close.assert_called_once_with()

    def test_doctor_and_diagnostics_close_context(self):
        report = {"checks": [], "summary": {"ok": 0, "warns": 0, "fails": 0}}
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"MACRUNNER_HOME": tmp}):
                with mock.patch.object(AppContext, "close", autospec=True) as close_context:
                    with mock.patch("macrunner.runtime.RuntimeManager.doctor", return_value=report):
                        with redirect_stdout(io.StringIO()):
                            self.assertEqual(cli.main(["doctor", "--json"]), 0)
                        with redirect_stdout(io.StringIO()):
                            self.assertEqual(cli.main(["diagnostics"]), 0)
        self.assertEqual(close_context.call_count, 2)

if __name__ == "__main__":
    unittest.main()
