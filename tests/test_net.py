"""Tests for proxy settings, bypass rules, and proxy-aware downloads."""

from __future__ import annotations

import base64
import hashlib
import socket
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from macrunner.config import ConfigStore
from macrunner.net import (
    build_proxy_url,
    normalize_no_proxy,
    normalize_proxy_url,
    open_url_with_network,
    url_bypasses_proxy,
)
from macrunner.provision import VmProvisioner, VmProvisionError


class ProxyRulesTests(unittest.TestCase):
    def test_normalize_proxy_url(self):
        self.assertEqual(normalize_proxy_url(""), "")
        self.assertEqual(normalize_proxy_url(None), "")
        self.assertEqual(normalize_proxy_url("  http://Proxy.Example:8080/  "), "http://proxy.example:8080")
        self.assertEqual(normalize_proxy_url("HTTP://127.0.0.1:8888"), "http://127.0.0.1:8888")
        self.assertEqual(normalize_proxy_url("http://[::1]:3128"), "http://[::1]:3128")
        for value in (
            "https://proxy.example:8080",
            "socks5://proxy.example:1080",
            "proxy.example:8080",
            "http://alice:secret@proxy.example:8080",
            "http://alice@proxy.example:8080",
            "http://proxy.example:8080/path",
            "http://proxy.example:8080?x=1",
            "http://proxy.example:8080#frag",
            "http://proxy.example:notaport",
            "http://:8080",
            "http://proxy example:8080",
            123,
        ):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    normalize_proxy_url(value)

    def test_normalize_no_proxy(self):
        self.assertEqual(normalize_no_proxy(""), "")
        self.assertEqual(normalize_no_proxy(None), "")
        self.assertEqual(normalize_no_proxy("localhost, .Corp.Example 127.0.0.1"), "localhost, .corp.example, 127.0.0.1")
        self.assertEqual(normalize_no_proxy("*"), "*")
        self.assertEqual(normalize_no_proxy("proxy.corp:8080, [::1]:8080"), "proxy.corp:8080, [::1]:8080")
        for value in ("bad/host", "host:port", "host:99999", "[::1]:bad", "*.corp..example" + "!", 5):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    normalize_no_proxy(value)

    def test_build_proxy_url_encodes_credentials(self):
        self.assertEqual(build_proxy_url({}), "")
        network = {
            "proxy_url": "http://proxy.example:8080",
            "proxy_username": "alice@corp",
            "proxy_password": "p:a ss",
        }
        self.assertEqual(
            build_proxy_url(network),
            "http://alice%40corp:p%3Aa%20ss@proxy.example:8080",
        )
        self.assertEqual(
            build_proxy_url({"proxy_url": "http://proxy.example:8080"}),
            "http://proxy.example:8080",
        )
        self.assertEqual(build_proxy_url({"proxy_url": "https://bad.example"}), "")

    def test_url_bypasses_proxy(self):
        self.assertFalse(url_bypasses_proxy("https://example.com/file", ""))
        self.assertTrue(url_bypasses_proxy("https://example.com/file", "*"))
        self.assertTrue(url_bypasses_proxy("http://localhost:8000/file", "localhost"))
        self.assertTrue(url_bypasses_proxy("https://a.corp.example/file", ".corp.example"))
        self.assertTrue(url_bypasses_proxy("https://a.corp.example/file", "corp.example"))
        self.assertFalse(url_bypasses_proxy("https://notcorp.example/file", "corp.example"))
        self.assertTrue(url_bypasses_proxy("http://127.0.0.1:8000/file", "127.0.0.1"))
        self.assertFalse(url_bypasses_proxy("http://127.0.0.1:8000/file", "127.0.0.1:9000"))
        self.assertTrue(url_bypasses_proxy("http://127.0.0.1:9000/file", "127.0.0.1:9000"))
        self.assertTrue(url_bypasses_proxy("https://sub.example.com/file", "*.example.com"))
        self.assertFalse(url_bypasses_proxy("not a url", "localhost"))


class RecordingProxyHandler(BaseHTTPRequestHandler):
    payloads: dict[str, bytes] = {}
    requests: list[dict] = []
    lock = threading.Lock()

    def log_message(self, *args):
        return

    def do_GET(self):
        import base64 as b64

        auth = self.headers.get("Proxy-Authorization") or ""
        with self.lock:
            self.requests.append({"path": self.path, "auth": auth})
        expected = self.headers.get("X-Test-Expected-Auth")
        if expected and auth != expected:
            self.send_response(407)
            self.send_header("Proxy-Authenticate", 'Basic realm="test"')
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = self.payloads.get(self.path)
        if body is None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class DirectHandler(BaseHTTPRequestHandler):
    payloads: dict[str, bytes] = {}
    requests: list[str] = []

    def log_message(self, *args):
        return

    def do_GET(self):
        DirectHandler.requests.append(self.path)
        body = self.payloads.get(self.path)
        if body is None:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class ProxyOpenTests(unittest.TestCase):
    def setUp(self):
        RecordingProxyHandler.payloads = {}
        RecordingProxyHandler.requests = []
        DirectHandler.payloads = {}
        DirectHandler.requests = []
        self.proxy = ThreadingHTTPServer(("127.0.0.1", 0), RecordingProxyHandler)
        self.proxy.daemon_threads = True
        self.proxy_thread = threading.Thread(target=self.proxy.serve_forever, daemon=True)
        self.proxy_thread.start()
        self.proxy_url = f"http://127.0.0.1:{self.proxy.server_address[1]}"
        self.direct = ThreadingHTTPServer(("127.0.0.1", 0), DirectHandler)
        self.direct.daemon_threads = True
        self.direct_thread = threading.Thread(target=self.direct.serve_forever, daemon=True)
        self.direct_thread.start()
        self.direct_url = f"http://127.0.0.1:{self.direct.server_address[1]}"

    def tearDown(self):
        for server, thread in ((self.proxy, self.proxy_thread), (self.direct, self.direct_thread)):
            server.shutdown()
            server.server_close()
            thread.join(5)

    def test_open_uses_proxy_and_basic_auth(self):
        RecordingProxyHandler.payloads["http://downloads.invalid/tool.zip"] = b"proxy payload"
        network = {
            "proxy_url": self.proxy_url,
            "proxy_username": "alice",
            "proxy_password": "s3cret",
            "no_proxy": "",
        }
        request = urllib.request.Request("http://downloads.invalid/tool.zip")
        with open_url_with_network(request, network=network, timeout=5) as response:
            self.assertEqual(response.read(), b"proxy payload")
        self.assertEqual([item["path"] for item in RecordingProxyHandler.requests], ["http://downloads.invalid/tool.zip"])
        expected = "Basic " + base64.b64encode(b"alice:s3cret").decode("ascii")
        self.assertEqual(RecordingProxyHandler.requests[0]["auth"], expected)

    def test_open_bypasses_proxy_for_matching_host(self):
        DirectHandler.payloads["/local.bin"] = b"direct payload"
        network = {
            "proxy_url": self.proxy_url,
            "no_proxy": "127.0.0.1",
        }
        request = urllib.request.Request(self.direct_url + "/local.bin")
        with open_url_with_network(request, network=network, timeout=5) as response:
            self.assertEqual(response.read(), b"direct payload")
        self.assertEqual(RecordingProxyHandler.requests, [])
        self.assertEqual(DirectHandler.requests, ["/local.bin"])

    def test_open_without_proxy_uses_default_opener(self):
        fake = mock.MagicMock()
        fake.__enter__.return_value.read.return_value = b"ok"
        with mock.patch("macrunner.net.urllib.request.urlopen", return_value=fake) as patched:
            response = open_url_with_network("http://example.invalid/", network={}, timeout=3)
            self.assertIs(response, fake)
        patched.assert_called_once()
        self.assertEqual(patched.call_args.kwargs.get("timeout"), 3)

    def test_vm_provisioner_download_uses_proxy_settings(self):
        import base64 as b64

        payload = b"downloaded through the configured proxy"
        RecordingProxyHandler.payloads["http://downloads.invalid/package.bin"] = payload
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = ConfigStore(root)
            store.update(
                {
                    "runtime": {},
                    "network": {
                        "proxy_url": self.proxy_url,
                        "proxy_username": "alice",
                        "proxy_password": "s3cret",
                    },
                }
            )
            prov = VmProvisioner(root, store)
            destination = root / "vm" / "package.bin"
            reused = prov._download_file(
                "http://downloads.invalid/package.bin",
                destination,
                label="Test package",
                sha256=hashlib.sha256(payload).hexdigest(),
            )
            self.assertFalse(reused)
            self.assertEqual(destination.read_bytes(), payload)
            self.assertEqual(RecordingProxyHandler.requests[0]["path"], "http://downloads.invalid/package.bin")
            self.assertEqual(
                RecordingProxyHandler.requests[0]["auth"],
                "Basic " + b64.b64encode(b"alice:s3cret").decode("ascii"),
            )

    def test_download_error_mentions_proxy_settings(self):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            store = ConfigStore(root)
            store.update({"runtime": {}, "network": {"proxy_url": f"http://127.0.0.1:{port}"}})
            prov = VmProvisioner(root, store)
            with self.assertRaises(VmProvisionError) as ctx:
                prov._download_file(
                    "http://downloads.invalid/package.bin",
                    root / "vm" / "package.bin",
                    label="Test package",
                    sha256="0" * 64,
                )
            self.assertIn("proxy settings", ctx.exception.message)


if __name__ == "__main__":
    unittest.main()
