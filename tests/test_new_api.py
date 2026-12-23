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


class StaticUiTests(ApiTestBase):
    def test_tunnel_ui_hooks(self):
        status, _headers, app_js = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        self.assertIn("Display on demand", app_js.decode("utf-8"))

    def test_macos_ui_hooks(self):
        status, _headers, app_js = self.request("GET", "/static/app.js")
        self.assertEqual(status, 200)
        self.assertIn("parseMacVersion", app_js.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
