"""Tests for disk check, compact, and resize operations."""

from __future__ import annotations

import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from macrunner.config import DEFAULT_CONFIG
from macrunner.diskmaint import DiskError, DiskManager, GB_BYTES
from macrunner.util import OperationGate


class FakeStore:
    def __init__(self, cfg):
        self.cfg = copy.deepcopy(cfg)

    def load(self):
        return copy.deepcopy(self.cfg)


class FakeQemu:
    def __init__(self, running=False):
        self.running = running

    def status(self, _cfg=None):
        return {"running": self.running}


def _completed(returncode=0, stdout="", stderr=""):
    return SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


def _info_json(virtual_size):
    return json.dumps({"virtual-size": int(virtual_size), "format": "qcow2"})


class DiskManagerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.tools = self.root / "tools" / "qemu"
        self.tools.mkdir(parents=True)
        self.qemu_exe = self.tools / "qemu-system-x86_64.exe"
        self.qemu_img = self.tools / "qemu-img.exe"
        self.qemu_exe.write_bytes(b"fake qemu")
        self.qemu_img.write_bytes(b"fake qemu-img")
        self.vm_dir = self.root / "vm"
        self.vm_dir.mkdir()
        self.disk = self.vm_dir / "macOS.qcow2"
        self.disk.write_bytes(b"QFI\xfb" + b"0" * 64)
        self.cfg = copy.deepcopy(DEFAULT_CONFIG)
        q = self.cfg["runtime"]["qemu"]
        q["qemu_dir"] = str(self.tools)
        q["disk_image"] = str(self.disk)
        q["disk_format"] = "qcow2"
        self.store = FakeStore(self.cfg)
        self.qemu = FakeQemu()
        self.manager = DiskManager(self.root, self.store, self.qemu)

    def tearDown(self):
        self._tmp.cleanup()

    def _run_side_effect(self, calls, *, old_size=80 * GB_BYTES, new_size=120 * GB_BYTES, check_rc=0, convert_rc=0, resize_rc=0):
        def fake_run(args, **kwargs):
            calls.append((list(args), kwargs))
            if len(args) < 2:
                return _completed(1)
            command = args[1]
            if command == "info":
                target = Path(args[-1])
                if target.name.endswith(".compact-" + target.name.rsplit(".compact-", 1)[-1]):
                    return _completed(0, _info_json(old_size))
                if calls and any(call[0][1] == "resize" and call[0] for call in calls) and target == self.disk:
                    return _completed(0, _info_json(new_size))
                return _completed(0, _info_json(old_size))
            if command == "check":
                if check_rc == 0:
                    return _completed(0, "No errors were found on the image.")
                return _completed(check_rc, "", "ERROR cluster 5 refcount=0 reference=1\n")
            if command == "convert":
                temp = Path(args[-1])
                if convert_rc != 0:
                    return _completed(convert_rc, "", "convert failed: no space")
                temp.write_bytes(b"QFI\xfb" + b"1" * 16)
                return _completed(0, "converted")
            if command == "resize":
                return _completed(resize_rc, "" if resize_rc == 0 else "", "" if resize_rc == 0 else "resize failed")
            return _completed(1)
        return fake_run

    def _patch_run(self, calls, **kwargs):
        return mock.patch("macrunner.diskmaint.subprocess.run", side_effect=self._run_side_effect(calls, **kwargs))

    # ---- info -----------------------------------------------------------

    def test_info_reports_sizes_and_capabilities(self):
        calls = []
        with self._patch_run(calls, old_size=80 * GB_BYTES):
            info = self.manager.info()
        self.assertTrue(info["available"])
        self.assertEqual(Path(info["qemu_img"]), self.qemu_img)
        self.assertEqual(Path(info["disk_path"]), self.disk)
        self.assertTrue(info["disk_exists"])
        self.assertFalse(info["vm_running"])
        self.assertEqual(info["disk_format"], "qcow2")
        self.assertEqual(info["virtual_size_bytes"], 80 * GB_BYTES)
        self.assertEqual(info["actual_size_bytes"], self.disk.stat().st_size)
        self.assertEqual(info["min_gb"], 32)
        self.assertEqual(info["max_gb"], 1024)
        self.assertTrue(info["can_check"])
        self.assertTrue(info["can_compact"])
        self.assertTrue(info["can_resize"])
        self.assertEqual(info["reason"], "")
        self.assertEqual(calls[0][0][:2], [str(self.qemu_img), "info"])
        self.assertIn("--output=json", calls[0][0])

    def test_info_running_vm_blocks_actions_with_reason(self):
        self.qemu.running = True
        with self._patch_run([]):
            info = self.manager.info()
        self.assertFalse(info["available"])
        self.assertFalse(info["can_check"])
        self.assertFalse(info["can_compact"])
        self.assertFalse(info["can_resize"])
        self.assertIn("Stop the macOS VM", info["reason"])

    def test_info_tolerates_qemu_img_info_failure(self):
        with mock.patch("macrunner.diskmaint.subprocess.run", return_value=_completed(1, "", "bad image")):
            info = self.manager.info()
        self.assertEqual(info["virtual_size_bytes"], self.disk.stat().st_size)
        self.assertTrue(info["available"])

    def test_info_missing_disk_and_missing_qemu_img(self):
        self.vm_dir.joinpath("gone.qcow2")
        self.store.cfg["runtime"]["qemu"]["disk_image"] = str(self.vm_dir / "gone.qcow2")
        with self._patch_run([]):
            info = self.manager.info()
        self.assertFalse(info["disk_exists"])
        self.assertFalse(info["available"])
        self.assertIn("not found", info["reason"])

        self.store.cfg["runtime"]["qemu"]["disk_image"] = str(self.disk)
        self.qemu_img.unlink()
        self.qemu_exe.unlink()
        with mock.patch("macrunner.diskmaint.shutil.which", return_value=None):
            info = self.manager.info()
        self.assertFalse(info["available"])
        self.assertFalse(info["can_check"])
        self.assertIn("qemu-img was not found", info["reason"])

    def test_info_raw_format_allows_resize_only(self):
        self.store.cfg["runtime"]["qemu"]["disk_format"] = "raw"
        with self._patch_run([]):
            info = self.manager.info()
        self.assertFalse(info["can_check"])
        self.assertFalse(info["can_compact"])
        self.assertTrue(info["can_resize"])
        self.assertIn("qcow2", info["reason"])

    # ---- check ----------------------------------------------------------

    def test_check_ok_uses_gate_and_releases_it(self):
        gate = OperationGate()
        manager = DiskManager(self.root, self.store, self.qemu, gate=gate)
        calls = []
        with self._patch_run(calls, check_rc=0):
            result = manager.check()
        self.assertTrue(result["ok"])
        self.assertIn("No errors", result["output"])
        self.assertEqual(result["disk_path"], str(self.disk))
        self.assertEqual(result["actual_size_bytes"], self.disk.stat().st_size)
        self.assertIsNone(gate.owner())
        self.assertEqual(calls[-1][0], [str(self.qemu_img), "check", str(self.disk)])
        self.assertTrue(calls[-1][1]["capture_output"])
        self.assertTrue(calls[-1][1]["text"])

    def test_check_corrupt_disk_returns_not_ok(self):
        calls = []
        with self._patch_run(calls, check_rc=2):
            result = self.manager.check()
        self.assertFalse(result["ok"])
        self.assertIn("ERROR cluster", result["output"])

    def test_check_busy_gate_raises_and_keeps_owner(self):
        gate = OperationGate()
        self.assertTrue(gate.acquire("backup"))
        manager = DiskManager(self.root, self.store, self.qemu, gate=gate)
        with self._patch_run([]) as run:
            with self.assertRaises(DiskError) as ctx:
                manager.check()
        self.assertEqual(ctx.exception.code, "vm_busy")
        self.assertEqual(ctx.exception.status, 409)
        self.assertEqual(gate.owner(), "backup")
        run.assert_not_called()
        gate.release("backup")

    def test_check_running_vm_is_blocked_before_gate(self):
        self.qemu.running = True
        gate = OperationGate()
        manager = DiskManager(self.root, self.store, self.qemu, gate=gate)
        with self._patch_run([]) as run:
            with self.assertRaises(DiskError) as ctx:
                manager.check()
        self.assertEqual(ctx.exception.code, "vm_running")
        self.assertIsNone(gate.owner())
        run.assert_not_called()

    def test_check_raw_and_missing_tools_are_clear_errors(self):
        self.store.cfg["runtime"]["qemu"]["disk_format"] = "raw"
        with self._patch_run([]) as run:
            with self.assertRaises(DiskError) as ctx:
                self.manager.check()
        self.assertEqual(ctx.exception.code, "disk_format")
        run.assert_not_called()

        self.store.cfg["runtime"]["qemu"]["disk_format"] = "qcow2"
        self.qemu_img.unlink()
        self.qemu_exe.unlink()
        with mock.patch("macrunner.diskmaint.shutil.which", return_value=None):
            with self.assertRaises(DiskError) as ctx:
                self.manager.check()
        self.assertEqual(ctx.exception.code, "qemu_img_missing")

    def test_check_unexpected_exit_code_raises_and_releases_gate(self):
        gate = OperationGate()
        manager = DiskManager(self.root, self.store, self.qemu, gate=gate)
        calls = []
        with self._patch_run(calls, check_rc=1):
            with self.assertRaises(DiskError) as ctx:
                manager.check()
        self.assertEqual(ctx.exception.code, "check_failed")
        self.assertIsNone(gate.owner())

    # ---- compact --------------------------------------------------------

    def test_compact_replaces_disk_and_reclaims_space(self):
        calls = []
        gate = OperationGate()
        manager = DiskManager(self.root, self.store, self.qemu, gate=gate)
        before = self.disk.stat().st_size
        with self._patch_run(calls) as run, mock.patch("macrunner.diskmaint.disk_free_bytes", return_value=4 * GB_BYTES):
            result = manager.compact()
        self.assertTrue(result["ok"])
        self.assertEqual(result["before_bytes"], before)
        self.assertEqual(result["after_bytes"], 20)
        self.assertEqual(result["reclaimed_bytes"], before - 20)
        self.assertEqual(self.disk.read_bytes(), b"QFI\xfb" + b"1" * 16)
        self.assertIsNone(gate.owner())
        convert = [call[0] for call in calls if len(call[0]) > 1 and call[0][1] == "convert"][0]
        self.assertEqual(convert[:5], [str(self.qemu_img), "convert", "-O", "qcow2", str(self.disk)])
        self.assertIn(".compact-", Path(convert[-1]).name)
        self.assertFalse(Path(convert[-1]).exists())
        self.assertEqual(list(self.vm_dir.glob("*.compact-*")), [])

    def test_compact_failure_keeps_original_and_removes_temp(self):
        calls = []
        original = self.disk.read_bytes()
        with self._patch_run(calls, convert_rc=1), mock.patch("macrunner.diskmaint.disk_free_bytes", return_value=4 * GB_BYTES):
            with self.assertRaises(DiskError) as ctx:
                self.manager.compact()
        self.assertEqual(ctx.exception.code, "compact_failed")
        self.assertEqual(self.disk.read_bytes(), original)
        self.assertEqual(list(self.vm_dir.glob("*.compact-*")), [])

    def test_compact_rejects_low_free_space_and_running_vm(self):
        with mock.patch("macrunner.diskmaint.disk_free_bytes", return_value=1024) as free, self._patch_run([]) as run:
            with self.assertRaises(DiskError) as ctx:
                self.manager.compact()
        self.assertEqual(ctx.exception.code, "disk_space")
        self.assertIn("free space", ctx.exception.message.lower())
        self.assertTrue(free.called)
        run.assert_not_called()

        self.qemu.running = True
        with self._patch_run([]) as run, mock.patch("macrunner.diskmaint.disk_free_bytes", return_value=4 * GB_BYTES):
            with self.assertRaises(DiskError) as ctx:
                self.manager.compact()
        self.assertEqual(ctx.exception.code, "vm_running")
        run.assert_not_called()

    def test_compact_validation_failure_keeps_original(self):
        original = self.disk.read_bytes()
        def fake_run(args, **kwargs):
            if args[1] == "convert":
                Path(args[-1]).write_bytes(b"QFI\xfb" + b"1" * 16)
                return _completed(0, "converted")
            if args[1] == "info":
                return _completed(1, "", "invalid image")
            return _completed(1)
        with mock.patch("macrunner.diskmaint.subprocess.run", side_effect=fake_run), mock.patch("macrunner.diskmaint.disk_free_bytes", return_value=4 * GB_BYTES):
            with self.assertRaises(DiskError) as ctx:
                self.manager.compact()
        self.assertEqual(ctx.exception.code, "compact_failed")
        self.assertEqual(self.disk.read_bytes(), original)
        self.assertEqual(list(self.vm_dir.glob("*.compact-*")), [])

    def test_compact_raw_format_rejected(self):
        self.store.cfg["runtime"]["qemu"]["disk_format"] = "raw"
        with mock.patch("macrunner.diskmaint.disk_free_bytes", return_value=4 * GB_BYTES), self._patch_run([]) as run:
            with self.assertRaises(DiskError) as ctx:
                self.manager.compact()
        self.assertEqual(ctx.exception.code, "disk_format")
        run.assert_not_called()

    def test_compact_low_space_message_uses_required_bytes(self):
        with mock.patch("macrunner.diskmaint.disk_free_bytes", return_value=0), self._patch_run([]):
            with self.assertRaises(DiskError) as ctx:
                self.manager.compact()
        self.assertEqual(ctx.exception.code, "disk_space")
        self.assertIn("512", ctx.exception.message)

    # ---- resize ---------------------------------------------------------

    def test_resize_grows_disk_and_verifies_new_size(self):
        calls = []
        gate = OperationGate()
        manager = DiskManager(self.root, self.store, self.qemu, gate=gate)
        with self._patch_run(calls, old_size=80 * GB_BYTES, new_size=120 * GB_BYTES):
            result = manager.resize(120)
        self.assertTrue(result["ok"])
        self.assertEqual(result["size_gb"], 120)
        self.assertEqual(result["old_virtual_size_bytes"], 80 * GB_BYTES)
        self.assertEqual(result["new_virtual_size_bytes"], 120 * GB_BYTES)
        self.assertTrue(result["verified"])
        self.assertIn("Disk Utility", result["note"])
        self.assertIsNone(gate.owner())
        resize_calls = [call[0] for call in calls if len(call[0]) > 1 and call[0][1] == "resize"]
        self.assertEqual(resize_calls, [[str(self.qemu_img), "resize", str(self.disk), "120G"]])

    def test_resize_rejects_shrink_same_and_bad_values(self):
        with self._patch_run([], old_size=80 * GB_BYTES):
            with self.assertRaises(DiskError) as ctx:
                self.manager.resize(60)
        self.assertEqual(ctx.exception.code, "disk_shrink")
        self.assertIn("cannot shrink", ctx.exception.message.lower())

        with self._patch_run([], old_size=80 * GB_BYTES):
            with self.assertRaises(DiskError) as ctx:
                self.manager.resize(80)
        self.assertEqual(ctx.exception.code, "disk_size_same")
        self.assertIn("already", ctx.exception.message.lower())

        for bad in (True, False, "80", 8.5, None, 31, 1025, 0, -5):
            with self.subTest(bad=bad), self._patch_run([]) as run:
                with self.assertRaises(DiskError) as ctx:
                    self.manager.resize(bad)  # type: ignore[arg-type]
                self.assertEqual(ctx.exception.code, "invalid_size")
                run.assert_not_called()

    def test_resize_running_vm_and_gate_busy(self):
        self.qemu.running = True
        with self._patch_run([]) as run:
            with self.assertRaises(DiskError) as ctx:
                self.manager.resize(100)
        self.assertEqual(ctx.exception.code, "vm_running")
        run.assert_not_called()

        self.qemu.running = False
        gate = OperationGate()
        self.assertTrue(gate.acquire("backup"))
        manager = DiskManager(self.root, self.store, self.qemu, gate=gate)
        with self._patch_run([]) as run:
            with self.assertRaises(DiskError) as ctx:
                manager.resize(100)
        self.assertEqual(ctx.exception.code, "vm_busy")
        self.assertEqual(gate.owner(), "backup")
        run.assert_not_called()
        gate.release("backup")

    def test_resize_failure_and_unverified_result(self):
        calls = []
        with self._patch_run(calls, resize_rc=1):
            with self.assertRaises(DiskError) as ctx:
                self.manager.resize(100)
        self.assertEqual(ctx.exception.code, "resize_failed")

        def fake_run(args, **kwargs):
            if args[1] == "info":
                target = Path(args[-1])
                if any(Path(call) == target for call in self._resized):
                    return _completed(1, "", "verify failed")
                return _completed(0, _info_json(80 * GB_BYTES))
            if args[1] == "resize":
                self._resized = [args[2]]
                return _completed(0)
            return _completed(1)

        self._resized = []
        with mock.patch("macrunner.diskmaint.subprocess.run", side_effect=fake_run):
            result = self.manager.resize(100)
        self.assertTrue(result["ok"])
        self.assertFalse(result["verified"])
        self.assertEqual(result["new_virtual_size_bytes"], 100 * GB_BYTES)

    def test_resize_raw_disk_is_allowed(self):
        self.store.cfg["runtime"]["qemu"]["disk_format"] = "raw"
        calls = []
        with self._patch_run(calls, old_size=80 * GB_BYTES, new_size=100 * GB_BYTES):
            result = self.manager.resize(100)
        self.assertTrue(result["ok"])
        self.assertEqual(calls[-1][0][1], "info")

    def test_resize_missing_disk_or_qemu_img(self):
        self.disk.unlink()
        with self._patch_run([]) as run:
            with self.assertRaises(DiskError) as ctx:
                self.manager.resize(100)
        self.assertEqual(ctx.exception.code, "disk_missing")
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
