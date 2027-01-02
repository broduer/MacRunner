"""Tests for the remote VNC SSH tunnel, minimum macOS launch check, and runtime wiring."""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from macrunner.config import ConfigStore
from macrunner.runtime import RuntimeManager, app_macos_compatibility, parse_macos_version
from macrunner.tunnel import VncTunnel
from macrunner.util import AppError


class FakeProc:
    def __init__(self, *, returncode: int | None = None, log_text: bytes = b""):
        self.returncode = returncode
        self.log_text = log_text
        self.terminated = False
        self.killed = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = 0

    def kill(self):
        self.killed = True
        self.returncode = -9

    def wait(self, timeout=None):
        return self.returncode


class FakeTunnel:
    def __init__(self, result=(49123, "")):
        self.result = result
        self.calls = []
        self.stopped = 0

    def ensure(self, **kwargs):
        self.calls.append(kwargs)
        return self.result

    def stop(self):
        self.stopped += 1

    close = stop

    def status(self):
        return {"running": False, "local_port": None}


class VncTunnelTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_ensure_starts_local_forward_and_reuses_process(self):
        captured = []
        proc = FakeProc(returncode=None)

        def popen(args, **kwargs):
            captured.append((args, kwargs))
            return proc

        tunnel = VncTunnel(
            self.root,
            ssh_finder=lambda _name: "C:/fake/ssh.exe",
            popen=popen,
            port_check=lambda *_args, **_kwargs: True,
            remote_check=lambda *_args: True,
            free_port=lambda: 49123,
        )
        port, reason = tunnel.ensure(
            ssh_host="192.168.1.20",
            ssh_port=2222,
            user="me",
            vnc_host="127.0.0.1",
            vnc_port=5900,
        )
        self.assertEqual((port, reason), (49123, ""))
        args, kwargs = captured[0]
        self.assertEqual(args[0], "C:/fake/ssh.exe")
        self.assertIn("-N", args)
        self.assertIn("-L", args)
        self.assertIn("127.0.0.1:49123:127.0.0.1:5900", args)
        self.assertIn("ExitOnForwardFailure=yes", args)
        self.assertEqual(args[-1], "me@192.168.1.20")
        self.assertEqual(kwargs["creationflags"] >= 0, True)
        self.assertTrue(tunnel.status()["running"])
        self.assertEqual(tunnel.status()["local_port"], 49123)

        port2, _ = tunnel.ensure(
            ssh_host="192.168.1.20",
            ssh_port=2222,
            user="me",
            vnc_host="127.0.0.1",
            vnc_port=5900,
        )
        self.assertEqual(port2, 49123)
        self.assertEqual(len(captured), 1)

        tunnel.stop()
        self.assertTrue(proc.terminated)
        self.assertFalse(tunnel.status()["running"])

    def test_failed_tunnel_reports_reason_and_uses_fail_cache(self):
        calls = []

        def popen(args, **kwargs):
            calls.append(args)
            handle = kwargs["stderr"]
            handle.write(b"Permission denied (publickey).\n")
            return FakeProc(returncode=255)

        tunnel = VncTunnel(
            self.root,
            ssh_finder=lambda _name: "ssh",
            popen=popen,
            port_check=lambda *_args, **_kwargs: False,
            free_port=lambda: 49124,
            fail_cache_seconds=60,
        )
        port, reason = tunnel.ensure(ssh_host="192.168.1.20", ssh_port=22, user="me", vnc_port=5900)
        self.assertIsNone(port)
        self.assertTrue(reason)
        self.assertEqual(len(calls), 1)

        port2, reason2 = tunnel.ensure(ssh_host="192.168.1.20", ssh_port=22, user="me", vnc_port=5900)
        self.assertIsNone(port2)
        self.assertEqual(reason2, reason)
        self.assertEqual(len(calls), 1)
        tunnel.stop()
        tunnel.ensure(ssh_host="192.168.1.20", ssh_port=22, user="me", vnc_port=5900)
        self.assertEqual(len(calls), 2)

    def test_unusable_tunnel_is_stopped_before_replacement(self):
        first = FakeProc(returncode=None)
        second = FakeProc(returncode=None)
        procs = [first, second]
        port_checks = [True, False, False]

        def port_check(*_args, **_kwargs):
            return port_checks.pop(0) if port_checks else False

        tunnel = VncTunnel(
            self.root,
            ssh_finder=lambda _name: "ssh",
            popen=lambda *_args, **_kwargs: procs.pop(0),
            port_check=port_check,
            remote_check=lambda *_args: True,
            free_port=lambda: 49125,
            start_timeout=0.2,
        )
        port, reason = tunnel.ensure(ssh_host="192.168.1.20", ssh_port=22, user="me")
        self.assertEqual((port, reason), (49125, ""))
        port2, reason2 = tunnel.ensure(ssh_host="192.168.1.20", ssh_port=22, user="me")
        self.assertIsNone(port2)
        self.assertIn("did not open in time", reason2)
        self.assertTrue(first.terminated)
        self.assertTrue(second.terminated)
        self.assertEqual(tunnel.status()["running"], False)

    def test_remote_vnc_check_reports_screen_sharing_failure(self):
        proc = FakeProc(returncode=None)
        tunnel = VncTunnel(
            self.root,
            ssh_finder=lambda _name: "ssh",
            popen=lambda *_args, **_kwargs: proc,
            port_check=lambda *_args, **_kwargs: True,
            remote_check=lambda *_args: False,
            free_port=lambda: 49126,
            start_timeout=0.2,
        )
        port, reason = tunnel.ensure(ssh_host="192.168.1.20", ssh_port=22, user="me")
        self.assertIsNone(port)
        self.assertIn("Screen Sharing did not answer", reason)
        self.assertTrue(proc.terminated)

    def test_missing_ssh_tool_returns_error_without_starting(self):
        started = []
        tunnel = VncTunnel(
            self.root,
            ssh_finder=lambda _name: None,
            popen=lambda *_args, **_kwargs: started.append(1),
        )
        with mock.patch("macrunner.remote.find_ssh_tool", return_value=None):
            port, reason = tunnel.ensure(ssh_host="192.168.1.20", ssh_port=22, user="me")
        self.assertIsNone(port)
        self.assertIn("OpenSSH", reason)
        self.assertEqual(started, [])

    def test_invalid_port_and_remote_path(self):
        tunnel = VncTunnel(self.root, ssh_finder=lambda _name: "ssh")
        port, reason = tunnel.ensure(ssh_host="192.168.1.20", ssh_port=22, user="me", vnc_port=70000)
        self.assertIsNone(port)
        self.assertIn("VNC port", reason)


class MacosCompatibilityTests(unittest.TestCase):
    def test_parse_and_compare_versions(self):
        self.assertEqual(parse_macos_version("14.4.1"), (14, 4, 1))
        self.assertEqual(parse_macos_version("v10.15"), (10, 15, 0))
        self.assertEqual(parse_macos_version("15"), (15, 0, 0))
        self.assertIsNone(parse_macos_version("Sonoma"))
        self.assertIsNone(parse_macos_version(None))

        self.assertTrue(app_macos_compatibility("14.0", "14.4.1")["compatible"])
        self.assertEqual(app_macos_compatibility("14.0", "14.0")["level"], "ok")
        old = app_macos_compatibility("15.0", "14.6.1")
        self.assertFalse(old["compatible"])
        self.assertEqual(old["level"], "error")
        self.assertIn("15.0", old["message"])
        self.assertIn("14.6.1", old["message"])
        unknown = app_macos_compatibility("", "14.6.1")
        self.assertTrue(unknown["compatible"])
        self.assertEqual(unknown["level"], "unknown")


class RuntimeTunnelAndLaunchTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.store = ConfigStore(self.root)
        self.store.update(
            {
                "runtime": {
                    "mode": "remote",
                    "ssh": {"host": "192.168.1.20", "port": 22, "user": "me", "key_path": ""},
                    "remote_vnc": {"host": "", "port": 5900},
                }
            }
        )
        self.library = mock.Mock()
        self.qemu = mock.Mock()

    def tearDown(self):
        self._tmp.cleanup()

    def make_runtime(self, tunnel):
        return RuntimeManager(
            self.store,
            self.library,
            self.qemu,
            self.root,
            vnc_tunnel=tunnel,
        )

    def test_remote_display_uses_ssh_tunnel_on_loopback(self):
        tunnel = FakeTunnel()
        runtime = self.make_runtime(tunnel)
        cfg = self.store.load()
        display = runtime._display_state(cfg)
        self.assertTrue(display["ready"])
        self.assertTrue(display["tunneled"])
        self.assertEqual(display["host"], "127.0.0.1")
        self.assertEqual(display["port"], 49123)
        self.assertEqual(display["remote_port"], 5900)
        self.assertEqual(tunnel.calls[0]["ssh_host"], "192.168.1.20")
        self.assertEqual(tunnel.calls[0]["vnc_host"], "127.0.0.1")
        self.assertEqual(tunnel.calls[0]["vnc_port"], 5900)
        runtime.close()
        self.assertEqual(tunnel.stopped, 1)

    def test_status_does_not_start_tunnel_but_explicit_display_check_does(self):
        tunnel = FakeTunnel()
        runtime = self.make_runtime(tunnel)
        self.qemu.status.return_value = {"running": False}
        host = mock.Mock()
        host.probe.return_value = {
            "online": True,
            "macos_version": "14.6.1",
            "arch": "arm64",
            "hostname": "mac-studio",
            "running_ids": [],
        }
        with mock.patch.object(runtime, "get_host", return_value=host):
            status = runtime.status(refresh=True)
        self.assertTrue(status["online"])
        self.assertFalse(status["display"]["ready"])
        self.assertIn("Open the display", status["display"]["reason"])
        self.assertEqual(tunnel.calls, [])

        with mock.patch.object(runtime, "get_host", return_value=host):
            status = runtime.status(refresh=True, ensure_display=True)
        self.assertTrue(status["display"]["ready"])
        self.assertEqual(len(tunnel.calls), 1)

    def test_remote_display_reports_tunnel_failure(self):
        tunnel = FakeTunnel((None, "Remote Login is off."))
        runtime = self.make_runtime(tunnel)
        display = runtime._display_state(self.store.load())
        self.assertFalse(display["ready"])
        self.assertTrue(display["tunneled"])
        self.assertEqual(display["reason"], "Remote Login is off.")

    def test_launch_blocks_app_that_needs_newer_macos(self):
        record = {
            "id": "abcdef012345",
            "name": "New App",
            "bundle_name": "New App.app",
            "architectures": ["arm64"],
            "min_macos": "15.0",
        }
        self.library.get_app.return_value = record
        runtime = self.make_runtime(FakeTunnel())
        status = {"online": True, "macos": {"version": "14.6.1", "arch": "arm64"}}
        with mock.patch.object(runtime, "require_online", return_value=status), mock.patch.object(
            runtime, "get_host", side_effect=AssertionError("must not contact the host")
        ):
            with self.assertRaises(AppError) as ctx:
                runtime.launch(record["id"])
        self.assertEqual(ctx.exception.code, "macos_incompatible")
        self.assertEqual(ctx.exception.status, 409)
        self.assertIn("macOS 15.0", ctx.exception.message)
        self.library.mark_launched.assert_not_called()

    def test_launch_allows_compatible_app_and_returns_compatibility(self):
        record = {
            "id": "abcdef012345",
            "name": "Test App",
            "bundle_name": "Test App.app",
            "architectures": ["arm64"],
            "min_macos": "13.0",
        }
        updated = {**record, "last_launched_at": "2026-12-23T00:00:00Z"}
        self.library.get_app.return_value = record
        self.library.mark_launched.return_value = updated
        host = mock.Mock()
        host.ensure_installed.return_value = True
        runtime = self.make_runtime(FakeTunnel())
        status = {"online": True, "macos": {"version": "14.6.1", "arch": "arm64"}}
        with mock.patch.object(runtime, "require_online", return_value=status), mock.patch.object(
            runtime, "get_host", return_value=host
        ):
            result = runtime.launch(record["id"])
        self.assertTrue(result["installed_now"])
        self.assertTrue(result["macos_compatibility"]["compatible"])
        self.assertEqual(result["app"]["last_launched_at"], "2026-12-23T00:00:00Z")
        host.ensure_installed.assert_called_once()
        host.launch.assert_called_once_with(record)


if __name__ == "__main__":
    unittest.main()
