"""Tests for setup preflight checks, SSH keys, VM disk backups, and new CLI commands."""

import hashlib
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from macrunner import backups as backups_module
from macrunner import cli, power, provision, sshkey
from macrunner.backups import BackupError, FREE_SPACE_MARGIN, VMBackupManager
from macrunner.cli import build_parser
from macrunner.config import GB_BYTES, ConfigStore, backup_limits
from macrunner.firstboot import authorize_key_command, build_first_boot_state
from macrunner.library import Library
from macrunner.power import PowerRequest
from macrunner.provision import SetupCanceled, VmProvisioner, VmProvisionError
from macrunner.qemu import QemuManager
from macrunner.runtime import RuntimeManager
from macrunner.util import AppError, OperationGate

try:
    from .fake_startup import FakeStartupRegistry
except ImportError:  # unittest discover -s tests
    from fake_startup import FakeStartupRegistry


class FakeProvisioner:
    def __init__(self, running: bool = False):
        self.running = running

    def is_running(self) -> bool:
        return self.running


class FakeTray:
    def __init__(self, *, on_open, on_exit, icon_path=None, tooltip="", start_error: Exception | None = None, **kwargs):
        self.on_open = on_open
        self.on_exit = on_exit
        self.icon_path = icon_path
        self.tooltip = tooltip
        self.start_error = start_error
        self.started = 0
        self.stopped = 0
        self.badges: list[int] = []

    def set_badge(self, failed_count: int) -> None:
        self.badges.append(failed_count)

    def start(self) -> None:
        if self.start_error is not None:
            raise self.start_error
        self.started += 1

    def stop(self) -> None:
        self.stopped += 1


class OperationGateTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._procs: list[subprocess.Popen[str]] = []

    def tearDown(self):
        for proc in self._procs:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)
            for stream in (proc.stdout, proc.stderr):
                if stream is not None:
                    stream.close()
        self._tmp.cleanup()

    @staticmethod
    def _env() -> dict[str, str]:
        env = os.environ.copy()
        root = str(Path(__file__).resolve().parents[1])
        env["PYTHONPATH"] = root + os.pathsep + env.get("PYTHONPATH", "")
        return env

    def _spawn_holder(self, owner: str) -> subprocess.Popen[str]:
        script = (
            "import sys, time\n"
            "from pathlib import Path\n"
            "from macrunner.util import OperationGate\n"
            "gate = OperationGate(Path(sys.argv[1]))\n"
            "if not gate.acquire(sys.argv[2]):\n"
            "    print('busy', flush=True)\n"
            "    raise SystemExit(2)\n"
            "print('ready', flush=True)\n"
            "time.sleep(60)\n"
        )
        proc = subprocess.Popen(
            [sys.executable, "-c", script, str(self.root), owner],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=self._env(),
        )
        self._procs.append(proc)
        assert proc.stdout is not None
        line = proc.stdout.readline().strip()
        if line != "ready":
            detail = proc.stderr.read() if proc.stderr is not None else ""
            proc.kill()
            proc.wait(timeout=5)
            self.fail(f"lock holder did not start: {line!r} {detail}")
        return proc

    def test_in_memory_gate_keeps_existing_behavior(self):
        gate = OperationGate()
        self.assertIsNone(gate.owner())
        self.assertTrue(gate.acquire("backup"))
        self.assertFalse(gate.acquire("restore"))
        self.assertEqual(gate.owner(), "backup")
        gate.release("restore")
        self.assertEqual(gate.owner(), "backup")
        gate.release("backup")
        self.assertIsNone(gate.owner())

    def test_file_gate_is_shared_by_two_gate_instances(self):
        first = OperationGate(self.root)
        second = OperationGate(self.root)
        self.assertEqual(first.lock_path, self.root / "vm" / "operation.lock")
        self.assertTrue(first.acquire("backup"))
        self.assertFalse(second.acquire("restore"))
        self.assertEqual(second.owner(), "backup")
        first.release("backup")
        self.assertIsNone(second.owner())
        self.assertTrue(second.acquire("restore"))
        self.assertEqual(first.owner(), "restore")
        second.release("restore")
        self.assertIsNone(first.owner())

    def test_cross_process_lock_blocks_terminal_start_and_releases_on_exit(self):
        proc = self._spawn_holder("backup")
        other = OperationGate(self.root)
        self.assertFalse(other.acquire("setup"))
        self.assertEqual(other.owner(), "backup")
        result = subprocess.run(
            [sys.executable, "-m", "macrunner", "vm", "start"],
            env={**self._env(), "MACRUNNER_HOME": str(self.root)},
            capture_output=True,
            text=True,
            timeout=20,
        )
        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn("A VM disk backup or restore is running", result.stderr)
        proc.kill()
        proc.wait(timeout=5)
        acquired = False
        for _ in range(100):
            if other.acquire("setup"):
                acquired = True
                break
            time.sleep(0.05)
        self.assertTrue(acquired)
        self.assertEqual(other.owner(), "setup")
        other.release("setup")
        self.assertIsNone(other.owner())
        self.assertTrue((self.root / "vm" / "operation.lock").is_file())


class BackupTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.store = ConfigStore(self.root)
        self.qemu = QemuManager(self.root, self.store)
        self.provisioner = FakeProvisioner()
        self.manager = VMBackupManager(self.root, self.store, self.qemu, provisioner=self.provisioner)
        self.disk = self.root / "vm" / "macOS.qcow2"
        self.disk.parent.mkdir(parents=True)
        self.old_bytes = b"QFI\xfb" + b"old-disk-data" * 10
        self.disk.write_bytes(self.old_bytes)
        self.store.update({"runtime": {"qemu": {"disk_image": str(self.disk), "disk_format": "qcow2"}}})

    def tearDown(self):
        self._tmp.cleanup()

    def test_create_list_and_remove_backup(self):
        self.assertEqual(self.manager.list(), [])
        backup = self.manager.create("Before update")
        self.assertEqual(backup["label"], "Before update")
        self.assertFalse(backup["automatic"])
        self.assertEqual(backup["disk_format"], "qcow2")
        self.assertEqual(backup["bytes"], len(self.old_bytes))
        self.assertRegex(backup["id"], r"^[0-9]{8}-[0-9]{6}-[a-f0-9]{6}$")
        folder = self.manager.backups_dir / backup["id"]
        self.assertEqual((folder / "disk.qcow2").read_bytes(), self.old_bytes)
        self.assertEqual(json.loads((folder / "meta.json").read_text())["id"], backup["id"])

        listed = self.manager.list()
        self.assertEqual([item["id"] for item in listed], [backup["id"]])
        self.assertEqual(self.manager.total_bytes(), len(self.old_bytes))
        self.assertEqual(self.manager.remove(backup["id"])["id"], backup["id"])
        self.assertFalse(folder.exists())
        self.assertEqual(self.manager.list(), [])

    def test_backup_and_restore_hold_power_request(self):
        backend = mock.Mock()
        handle = object()
        backend.acquire.return_value = handle
        request = PowerRequest(backend)
        checks = []
        original_copy = VMBackupManager._copy_disk

        def checking_copy(source, destination, **kwargs):
            checks.append((Path(destination).name, backend.acquire.call_count, backend.release.call_count))
            return original_copy(source, destination, **kwargs)

        with mock.patch.object(VMBackupManager, "_copy_disk", staticmethod(checking_copy)), mock.patch.object(
            power, "_DEFAULT_REQUEST", request
        ):
            backup = self.manager.create("Power backup")
            self.assertFalse(request.active)
            self.assertEqual(backend.acquire.call_count, 1)
            self.assertEqual(backend.release.call_count, 1)
            backend.acquire.assert_called_once_with(power.BACKUP_REASON)
            backend.release.assert_called_once_with(handle)
            self.assertTrue(checks)
            self.assertTrue(all(acquired == 1 and released == 0 for _name, acquired, released in checks))

            checks.clear()
            backend.acquire.reset_mock()
            backend.release.reset_mock()
            backend.acquire.return_value = handle
            self.manager.restore(backup["id"])
        self.assertFalse(request.active)
        self.assertEqual(backend.acquire.call_count, 1)
        self.assertEqual(backend.release.call_count, 1)
        backend.acquire.assert_called_once_with(power.RESTORE_REASON)
        backend.release.assert_called_once_with(handle)
        self.assertTrue(checks)
        self.assertTrue(all(acquired == 1 and released == 0 for _name, acquired, released in checks))

    def test_label_validation_and_default(self):
        for label in ("x" * 81, 123, "line\nbreak", ["bad"]):
            with self.subTest(label=label):
                with self.assertRaises(BackupError) as ctx:
                    self.manager.create(label)
                self.assertEqual(ctx.exception.code, "invalid_backup_label")
                self.assertEqual(ctx.exception.status, 400)
        backup = self.manager.create("")
        self.assertTrue(backup["label"].startswith("Backup "))
        default = self.manager.create(None)
        self.assertTrue(default["label"].startswith("Backup "))

    def test_restore_replaces_disk_and_keeps_safety_backup(self):
        original = self.manager.create("Original macOS")
        new_bytes = b"QFI\xfb" + b"new-disk-data" * 12
        self.disk.write_bytes(new_bytes)

        result = self.manager.restore(original["id"])
        self.assertEqual(result["restored"]["id"], original["id"])
        self.assertEqual(self.disk.read_bytes(), self.old_bytes)
        safety = result["safety_backup"]
        self.assertIsNotNone(safety)
        self.assertTrue(safety["automatic"])
        self.assertIn("Before restore", safety["label"])
        safety_disk = self.manager.backups_dir / safety["id"] / "disk.qcow2"
        self.assertEqual(safety_disk.read_bytes(), new_bytes)
        ids = {item["id"] for item in self.manager.list()}
        self.assertEqual(ids, {original["id"], safety["id"]})

    def test_restore_boots_rejects_running_vm_and_setup(self):
        backup = self.manager.create("Safe point")
        with mock.patch.object(self.qemu, "status", return_value={"running": True}):
            with self.assertRaises(BackupError) as ctx:
                self.manager.create("Blocked")
            self.assertEqual(ctx.exception.code, "vm_running")
            self.assertEqual(ctx.exception.status, 409)
            with self.assertRaises(BackupError) as ctx:
                self.manager.restore(backup["id"])
            self.assertEqual(ctx.exception.code, "vm_running")
        self.provisioner.running = True
        with self.assertRaises(BackupError) as ctx:
            self.manager.create("Blocked")
        self.assertEqual(ctx.exception.code, "vm_setup_busy")
        with self.assertRaises(BackupError) as ctx:
            self.manager.restore(backup["id"])
        self.assertEqual(ctx.exception.code, "vm_setup_busy")

    def test_restore_rejects_disk_format_mismatch(self):
        backup = self.manager.create("Qcow2 backup")
        self.store.update({"runtime": {"qemu": {"disk_format": "raw"}}})
        self.disk.write_bytes(b"new bytes")
        with self.assertRaises(BackupError) as ctx:
            self.manager.restore(backup["id"])
        self.assertEqual(ctx.exception.code, "disk_format_mismatch")
        self.assertEqual(self.disk.read_bytes(), b"new bytes")
        self.assertEqual(len(self.manager.list()), 1)

    def test_missing_disk_invalid_ids_and_corrupt_backup(self):
        bad = self.manager.backups_dir / "20260101-000000-abcdef"
        bad.mkdir(parents=True)
        (bad / "meta.json").write_text(json.dumps({"id": "20260101-000000-abcdef"}))
        self.assertEqual(self.manager.list(), [])

        for bad_id in ("../escape", "nope", "20260101-000000-abcdef"):
            with self.subTest(bad_id=bad_id):
                with self.assertRaises(BackupError) as ctx:
                    self.manager.restore(bad_id)
                self.assertEqual(ctx.exception.status, 404)
                with self.assertRaises(BackupError) as ctx:
                    self.manager.remove(bad_id)
                self.assertEqual(ctx.exception.status, 404)

        self.disk.unlink()
        with self.assertRaises(BackupError) as ctx:
            self.manager.create("No disk")
        self.assertEqual(ctx.exception.code, "disk_missing")
        self.assertEqual(ctx.exception.status, 409)

    def test_backup_without_configured_disk(self):
        self.store.update({"runtime": {"qemu": {"disk_image": ""}}})
        with self.assertRaises(BackupError) as ctx:
            self.manager.create("No path")
        self.assertEqual(ctx.exception.code, "disk_missing")

    def test_cleanup_stale_staging_and_restore_temp(self):
        self.assertEqual(self.manager.list(), [])
        stale_backup = self.manager.backups_dir / ".tmp-20260101-000000-abcdef"
        stale_backup.mkdir(parents=True)
        (stale_backup / "disk.qcow2").write_bytes(b"partial copy")
        restore_temp = self.disk.with_name(self.disk.name + ".restore")
        restore_temp.write_bytes(b"partial restore")
        self.manager.cleanup_stale()
        self.assertFalse(stale_backup.exists())
        self.assertFalse(restore_temp.exists())

        stale_backup.mkdir(parents=True)
        restore_temp.write_bytes(b"partial restore")
        backup = self.manager.create("After cleanup")
        self.assertEqual(backup["label"], "After cleanup")
        self.assertFalse(stale_backup.exists())
        self.assertFalse(restore_temp.exists())

    def test_shared_gate_blocks_backup_and_vm_start(self):
        gate = OperationGate()
        manager = VMBackupManager(self.root, self.store, self.qemu, provisioner=self.provisioner, gate=gate)
        runtime = RuntimeManager(self.store, Library(self.root), self.qemu, self.root, provisioner=self.provisioner, gate=gate)
        self.assertTrue(gate.acquire("restore"))
        try:
            with self.assertRaises(BackupError) as ctx:
                manager.create("Blocked")
            self.assertEqual(ctx.exception.code, "backup_busy")
            with mock.patch.object(self.qemu, "start", side_effect=AssertionError("must not start QEMU during a restore")):
                with self.assertRaises(AppError) as ctx:
                    runtime.start_vm()
            self.assertEqual(ctx.exception.code, "vm_busy")
            self.assertEqual(ctx.exception.status, 409)
        finally:
            gate.release("restore")
        self.assertIsNone(gate.owner())
        backup = manager.create("After release")
        self.assertEqual(backup["label"], "After release")

    def test_backup_holds_shared_lock_across_gate_instances(self):
        gate = OperationGate(self.root)
        manager = VMBackupManager(self.root, self.store, self.qemu, provisioner=self.provisioner, gate=gate)
        other = OperationGate(self.root)
        started = threading.Event()
        release = threading.Event()
        original_copy = VMBackupManager._copy_disk

        def blocking_copy(source, destination, **kwargs):
            started.set()
            if not release.wait(5):
                raise OSError("timed out")
            original_copy(source, destination, **kwargs)

        with mock.patch.object(VMBackupManager, "_copy_disk", staticmethod(blocking_copy)):
            try:
                manager.start_create("Locked backup")
                self.assertTrue(started.wait(5))
                self.assertEqual(gate.owner(), "backup")
                self.assertEqual(other.owner(), "backup")
                self.assertFalse(other.acquire("setup"))
                runtime = RuntimeManager(self.store, Library(self.root), self.qemu, self.root, provisioner=self.provisioner, gate=other)
                with self.assertRaises(AppError) as ctx:
                    runtime.start_vm()
                self.assertEqual(ctx.exception.code, "vm_busy")
                other_manager = VMBackupManager(
                    self.root, self.store, self.qemu, provisioner=self.provisioner, gate=OperationGate(self.root)
                )
                with self.assertRaises(BackupError) as ctx:
                    other_manager.create("Blocked")
                self.assertEqual(ctx.exception.code, "backup_busy")
            finally:
                release.set()
                manager.wait(5)
        self.assertIsNone(other.owner())
        self.assertTrue(other.acquire("restore"))
        other.release("restore")

    def test_restore_holds_shared_lock_and_cancel_releases_it(self):
        gate = OperationGate(self.root)
        manager = VMBackupManager(self.root, self.store, self.qemu, provisioner=self.provisioner, gate=gate)
        backup = manager.create("Original")
        other = OperationGate(self.root)
        started = threading.Event()
        original_copy = VMBackupManager._copy_disk

        def blocking_copy(source, destination, *, progress=None, cancel=None):
            if destination.name.endswith(".restore"):
                started.set()
                if cancel is not None:
                    cancel.wait(5)
            return original_copy(source, destination, progress=progress, cancel=cancel)

        with mock.patch.object(VMBackupManager, "_copy_disk", staticmethod(blocking_copy)):
            try:
                manager.start_restore(backup["id"])
                self.assertTrue(started.wait(5))
                self.assertEqual(gate.owner(), "restore")
                self.assertEqual(other.owner(), "restore")
                self.assertFalse(other.acquire("setup"))
                runtime = RuntimeManager(self.store, Library(self.root), self.qemu, self.root, provisioner=self.provisioner, gate=other)
                with self.assertRaises(AppError) as ctx:
                    runtime.start_vm()
                self.assertEqual(ctx.exception.code, "vm_busy")
                manager.cancel()
                manager.wait(5)
            finally:
                manager.wait(5)
        self.assertEqual(manager.operation()["status"], "canceled")
        self.assertIsNone(other.owner())
        self.assertTrue(other.acquire("backup"))
        other.release("backup")

    def test_cleanup_and_remove_respect_shared_lock(self):
        gate = OperationGate(self.root)
        manager = VMBackupManager(self.root, self.store, self.qemu, provisioner=self.provisioner, gate=gate)
        backup = manager.create("Existing")
        stale_backup = manager.backups_dir / ".tmp-stale"
        stale_backup.mkdir(parents=True)
        restore_temp = self.disk.with_name(self.disk.name + ".restore")
        restore_temp.write_bytes(b"partial restore")
        other = OperationGate(self.root)
        self.assertTrue(other.acquire("restore"))
        try:
            manager.cleanup_stale()
            self.assertTrue(stale_backup.exists())
            self.assertTrue(restore_temp.exists())
            with self.assertRaises(BackupError) as ctx:
                manager.remove(backup["id"])
            self.assertEqual(ctx.exception.code, "backup_busy")
            self.assertTrue((manager.backups_dir / backup["id"]).exists())
        finally:
            other.release("restore")
        self.assertIsNone(other.owner())
        manager.cleanup_stale()
        self.assertFalse(stale_backup.exists())
        self.assertFalse(restore_temp.exists())
        self.assertEqual(manager.remove(backup["id"])["id"], backup["id"])

    def test_vm_start_holds_shared_lock_during_start(self):
        gate = OperationGate(self.root)
        other = OperationGate(self.root)
        runtime = RuntimeManager(self.store, Library(self.root), self.qemu, self.root, provisioner=self.provisioner, gate=gate)
        entered = threading.Event()
        release = threading.Event()
        results = []
        errors = []

        def blocking_start(cfg):
            entered.set()
            if not release.wait(5):
                raise OSError("timed out")
            return {"pid": 123, "already_running": False, "log_path": "fake.log"}

        def run_start():
            try:
                results.append(runtime.start_vm())
            except Exception as exc:  # pragma: no cover - test failure detail
                errors.append(exc)

        with mock.patch.object(self.qemu, "start", blocking_start):
            thread = threading.Thread(target=run_start)
            thread.start()
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(gate.owner(), "vm-start")
                self.assertEqual(other.owner(), "vm-start")
                self.assertFalse(other.acquire("backup"))
                other_runtime = RuntimeManager(
                    self.store, Library(self.root), self.qemu, self.root, provisioner=self.provisioner, gate=other
                )
                with self.assertRaises(AppError) as ctx:
                    other_runtime.start_vm()
                self.assertEqual(ctx.exception.code, "vm_busy")
            finally:
                release.set()
                thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(len(results), 1)
        self.assertIsNone(other.owner())
        self.assertTrue(other.acquire("setup"))
        other.release("setup")

    def test_vm_stop_holds_shared_lock_and_blocks_other_actions(self):
        gate = OperationGate(self.root)
        other = OperationGate(self.root)
        runtime = RuntimeManager(self.store, Library(self.root), self.qemu, self.root, provisioner=self.provisioner, gate=gate)
        entered = threading.Event()
        release = threading.Event()
        seen_timeouts = []
        results = []
        errors = []

        def blocking_stop(cfg, timeout=None):
            seen_timeouts.append(timeout)
            entered.set()
            if not release.wait(5):
                raise OSError("timed out")
            return {"stopped": True, "was_running": True, "shutdown": "clean", "forced": False, "timeout_seconds": timeout}

        def run_stop():
            try:
                results.append(runtime.stop_vm(timeout=12.5))
            except Exception as exc:  # pragma: no cover - test failure detail
                errors.append(exc)

        with mock.patch.object(self.qemu, "stop", blocking_stop):
            thread = threading.Thread(target=run_stop)
            thread.start()
            try:
                self.assertTrue(entered.wait(5))
                self.assertEqual(gate.owner(), "vm-stop")
                self.assertEqual(other.owner(), "vm-stop")
                self.assertFalse(other.acquire("backup"))
                other_runtime = RuntimeManager(self.store, Library(self.root), self.qemu, self.root, provisioner=self.provisioner, gate=other)
                with self.assertRaises(AppError) as ctx:
                    other_runtime.stop_vm()
                self.assertEqual(ctx.exception.code, "vm_busy")
                self.assertIn("already stopping", ctx.exception.message)
                with mock.patch.object(self.qemu, "start", side_effect=AssertionError("must not start during stop")):
                    with self.assertRaises(AppError) as ctx:
                        other_runtime.start_vm()
                self.assertEqual(ctx.exception.code, "vm_busy")
                self.assertIn("stopping", ctx.exception.message)
            finally:
                release.set()
                thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual(seen_timeouts, [12.5])
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["shutdown"], "clean")
        self.assertIsNone(other.owner())
        self.assertTrue(other.acquire("setup"))
        other.release("setup")

        with mock.patch.object(self.qemu, "stop", side_effect=RuntimeError("stop failed")):
            with self.assertRaises(RuntimeError):
                runtime.stop_vm()
        self.assertIsNone(other.owner())

    def test_backup_and_restore_check_vm_status_while_holding_lock(self):
        gate = OperationGate(self.root)
        manager = VMBackupManager(self.root, self.store, self.qemu, provisioner=self.provisioner, gate=gate)
        other = OperationGate(self.root)
        seen = []

        def fake_status(cfg=None):
            seen.append(other.owner())
            return {"running": False}

        with mock.patch.object(self.qemu, "status", fake_status):
            backup = manager.create("Ordered")
            manager.restore(backup["id"])
        self.assertEqual(seen, ["backup", "restore"])
        self.assertIsNone(other.owner())

    def test_worker_finalizes_state_before_releasing_lock(self):
        gate = OperationGate(self.root)
        manager = VMBackupManager(self.root, self.store, self.qemu, provisioner=self.provisioner, gate=gate)
        other = OperationGate(self.root)
        statuses = []
        original_release = gate.release

        def record_release(owner):
            operation = manager.operation()
            statuses.append(operation["status"] if operation else None)
            original_release(owner)

        with mock.patch.object(gate, "release", side_effect=record_release):
            manager.create("Ordered release")
        self.assertEqual(statuses, ["done"])
        self.assertEqual(manager.operation()["status"], "done")
        self.assertIsNone(other.owner())

    def test_background_thread_start_failure_finalizes_before_release(self):
        gate = OperationGate(self.root)
        manager = VMBackupManager(self.root, self.store, self.qemu, provisioner=self.provisioner, gate=gate)
        other = OperationGate(self.root)
        statuses = []
        original_release = gate.release

        def record_release(owner):
            operation = manager.operation()
            statuses.append(operation["status"] if operation else None)
            original_release(owner)

        with mock.patch.object(gate, "release", side_effect=record_release), mock.patch.object(
            threading.Thread, "start", side_effect=RuntimeError("thread failed")
        ):
            with self.assertRaises(RuntimeError):
                manager.start_create("Thread fail")
        self.assertEqual(statuses, ["error"])
        self.assertEqual(manager.operation()["status"], "error")
        self.assertFalse(manager.is_busy())
        self.assertIsNone(other.owner())
        self.assertTrue(other.acquire("vm-start"))
        other.release("vm-start")

    def test_list_does_not_wait_for_slow_backup(self):
        existing = self.manager.create("Existing")
        started = threading.Event()
        release = threading.Event()
        original_copy = VMBackupManager._copy_disk

        def slow_copy(source, destination, **kwargs):
            started.set()
            if not release.wait(5):
                raise OSError("timed out")
            original_copy(source, destination, **kwargs)

        result = {}
        errors = []

        def run_create():
            try:
                result["backup"] = self.manager.create("Slow copy")
            except Exception as exc:  # pragma: no cover - test failure detail
                errors.append(exc)

        with mock.patch.object(VMBackupManager, "_copy_disk", staticmethod(slow_copy)):
            thread = threading.Thread(target=run_create)
            thread.start()
            self.assertTrue(started.wait(5))
            self.assertEqual([item["label"] for item in self.manager.list()], ["Existing"])
            with self.assertRaises(BackupError) as ctx:
                self.manager.remove(existing["id"])
            self.assertEqual(ctx.exception.code, "backup_busy")
            release.set()
            thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])
        self.assertEqual({item["label"] for item in self.manager.list()}, {"Existing", "Slow copy"})

    def test_backup_free_space_check_blocks_before_copy(self):
        required = len(self.old_bytes) + FREE_SPACE_MARGIN
        with mock.patch("macrunner.backups.disk_free_bytes", return_value=required - 1) as free, mock.patch.object(
            VMBackupManager, "_copy_disk", side_effect=AssertionError("must not copy without free space")
        ):
            with self.assertRaises(BackupError) as ctx:
                self.manager.create("Too large")
        self.assertEqual(ctx.exception.code, "insufficient_space")
        self.assertEqual(ctx.exception.status, 409)
        self.assertIn("Not enough free disk space to create this backup", ctx.exception.message)
        self.assertIn("Free at least", ctx.exception.message)
        free.assert_called_once()
        self.assertEqual(self.manager.list(), [])
        self.assertFalse(self.manager.is_busy())
        self.assertIsNone(self.manager.operation())

        with mock.patch("macrunner.backups.disk_free_bytes", return_value=required):
            backup = self.manager.create("Exact fit")
        self.assertEqual(backup["label"], "Exact fit")

    def test_restore_free_space_includes_safety_backup_and_copy(self):
        backup = self.manager.create("Original")
        new_bytes = b"QFI\xfb" + b"new-disk-data" * 12
        self.disk.write_bytes(new_bytes)
        required = len(self.old_bytes) + len(new_bytes) + FREE_SPACE_MARGIN
        with mock.patch("macrunner.backups.disk_free_bytes", return_value=required - 1):
            with self.assertRaises(BackupError) as ctx:
                self.manager.restore(backup["id"])
        self.assertEqual(ctx.exception.code, "insufficient_space")
        self.assertEqual(ctx.exception.status, 409)
        self.assertIn("restore this backup and save a safety backup", ctx.exception.message)
        self.assertEqual(self.disk.read_bytes(), new_bytes)
        self.assertEqual([item["id"] for item in self.manager.list()], [backup["id"]])
        self.assertFalse(self.disk.with_name(self.disk.name + ".restore").exists())
        self.assertEqual(list(self.manager.backups_dir.glob(".tmp-*")), [])
        self.assertFalse(self.manager.is_busy())

    def test_restore_free_space_checks_each_drive_separately(self):
        backup = self.manager.create("Original")
        new_bytes = b"QFI\xfb" + b"new-disk-data" * 12
        self.disk.write_bytes(new_bytes)
        safety_required = len(new_bytes) + FREE_SPACE_MARGIN
        restore_required = len(self.old_bytes) + FREE_SPACE_MARGIN

        def space_key(path):
            return "backups" if Path(path).name == "backups" else "vm"

        def fake_free(path):
            return safety_required if Path(path).name == "backups" else restore_required - 1

        with mock.patch.object(VMBackupManager, "_space_key", staticmethod(space_key)):
            with mock.patch("macrunner.backups.disk_free_bytes", side_effect=fake_free):
                with self.assertRaises(BackupError) as ctx:
                    self.manager.restore(backup["id"])
            self.assertEqual(ctx.exception.code, "insufficient_space")
            self.assertIn(str(self.disk.parent), ctx.exception.message)
            self.assertEqual(self.disk.read_bytes(), new_bytes)
            with mock.patch(
                "macrunner.backups.disk_free_bytes",
                side_effect=lambda path: safety_required if Path(path).name == "backups" else restore_required,
            ):
                result = self.manager.restore(backup["id"])
        self.assertEqual(result["restored"]["id"], backup["id"])
        self.assertEqual(self.disk.read_bytes(), self.old_bytes)

    def test_backup_progress_and_cancel_remove_partial_files(self):
        started = threading.Event()
        original_copy = VMBackupManager._copy_disk

        def waiting_copy(source, destination, *, progress=None, cancel=None):
            if progress is not None:
                progress(0, source.stat().st_size)
                progress(len(self.old_bytes) // 2, source.stat().st_size)
            started.set()
            if cancel is not None:
                cancel.wait(5)
            original_copy(source, destination, progress=progress, cancel=cancel)

        with mock.patch.object(VMBackupManager, "_copy_disk", staticmethod(waiting_copy)):
            initial = self.manager.start_create("Cancel me")
            self.assertEqual(initial["action"], "backup")
            self.assertTrue(started.wait(5))
            running = self.manager.operation()
            self.assertEqual(running["status"], "running")
            self.assertEqual(running["phase"], "copying")
            self.assertEqual(running["bytes_done"], len(self.old_bytes) // 2)
            self.assertEqual(running["bytes_total"], len(self.old_bytes))
            self.assertAlmostEqual(running["progress"], 0.5)
            cancelling = self.manager.cancel()
            self.assertEqual(cancelling["status"], "canceling")
            self.manager.wait(5)
        final = self.manager.operation()
        self.assertEqual(final["status"], "canceled")
        self.assertIn("No partial backup", final["message"])
        self.assertEqual(self.manager.list(), [])
        self.assertEqual(list(self.manager.backups_dir.glob(".tmp-*")), [])
        self.assertFalse(self.manager.is_busy())

    def test_restore_cancel_keeps_current_disk_and_safety_backup(self):
        backup = self.manager.create("Original")
        new_bytes = b"QFI\xfb" + b"new-disk-data" * 20
        self.disk.write_bytes(new_bytes)
        restore_started = threading.Event()
        original_copy = VMBackupManager._copy_disk

        def hooked_copy(source, destination, *, progress=None, cancel=None):
            if destination.name.endswith(".restore"):
                if progress is not None:
                    progress(0, source.stat().st_size)
                restore_started.set()
                if cancel is not None:
                    cancel.wait(5)
            original_copy(source, destination, progress=progress, cancel=cancel)

        with mock.patch.object(VMBackupManager, "_copy_disk", staticmethod(hooked_copy)):
            self.manager.start_restore(backup["id"])
            self.assertTrue(restore_started.wait(5))
            running = self.manager.operation()
            self.assertEqual(running["action"], "restore")
            self.assertEqual(running["status"], "running")
            self.assertEqual(running["phase"], "restoring")
            self.assertEqual(running["bytes_total"], len(self.old_bytes) * 2 + len(new_bytes))
            self.assertEqual(running["bytes_done"], len(self.old_bytes) + len(new_bytes))
            self.assertIsNotNone(running["safety_backup"])
            safety_id = running["safety_backup"]["id"]
            self.assertIn(safety_id, [item["id"] for item in self.manager.list()])
            cancelling = self.manager.cancel()
            self.assertEqual(cancelling["status"], "canceling")
            self.manager.wait(5)
        final = self.manager.operation()
        self.assertEqual(final["status"], "canceled")
        self.assertIn("current macOS disk was not changed", final["message"])
        self.assertIn("safety backup was kept", final["message"])
        self.assertEqual(self.disk.read_bytes(), new_bytes)
        self.assertFalse(self.disk.with_name(self.disk.name + ".restore").exists())
        self.assertEqual((self.manager.backups_dir / safety_id / "disk.qcow2").read_bytes(), new_bytes)
        self.assertEqual({item["id"] for item in self.manager.list()}, {backup["id"], safety_id})
        self.assertFalse(self.manager.is_busy())

    def test_snapshot_does_not_pair_done_with_stale_backup_list(self):
        started = threading.Event()
        release_copy = threading.Event()
        original_copy = VMBackupManager._copy_disk

        def blocking_copy(source, destination, **kwargs):
            started.set()
            release_copy.wait(5)
            original_copy(source, destination)

        list_entered = threading.Event()
        list_release = threading.Event()
        original_list = self.manager.list

        def delayed_list():
            items = original_list()
            list_entered.set()
            list_release.wait(5)
            return items

        results = []
        with mock.patch.object(VMBackupManager, "_copy_disk", staticmethod(blocking_copy)):
            self.manager.start_create("Race")
            try:
                self.assertTrue(started.wait(5))
                with mock.patch.object(self.manager, "list", side_effect=delayed_list):
                    reader = threading.Thread(target=lambda: results.append(self.manager.snapshot()))
                    reader.start()
                    try:
                        self.assertTrue(list_entered.wait(5))
                        release_copy.set()
                        deadline = time.time() + 5
                        committed = False
                        while time.time() < deadline:
                            if self.manager.backups_dir.is_dir():
                                committed = any(
                                    child.is_dir() and not child.name.startswith(".")
                                    for child in self.manager.backups_dir.iterdir()
                                )
                            if committed:
                                break
                            time.sleep(0.01)
                        self.assertTrue(committed)
                    finally:
                        list_release.set()
                        release_copy.set()
                        reader.join(5)
            finally:
                self.manager.wait(5)
        self.assertFalse(reader.is_alive())
        first = results[0]
        self.assertEqual(first["operation"]["status"], "running")
        self.assertEqual(first["backups"], [])
        final = self.manager.snapshot()
        self.assertEqual(final["operation"]["status"], "done")
        self.assertEqual([item["label"] for item in final["backups"]], ["Race"])

    def test_backup_copy_error_reports_failure_and_cleans_up(self):
        with mock.patch.object(VMBackupManager, "_copy_disk", side_effect=OSError("disk full")):
            with self.assertRaises(BackupError) as ctx:
                self.manager.create("Fails")
        self.assertEqual(ctx.exception.code, "backup_failed")
        self.assertEqual(ctx.exception.status, 500)
        self.assertIn("disk full", ctx.exception.message)
        state = self.manager.operation()
        self.assertEqual(state["status"], "error")
        self.assertEqual(state["error"]["code"], "backup_failed")
        self.assertEqual(self.manager.list(), [])
        self.assertEqual(list(self.manager.backups_dir.glob(".tmp-*")), [])

    def test_restore_copy_error_keeps_target_and_safety_backup(self):
        backup = self.manager.create("Original")
        new_bytes = b"QFI\xfb" + b"new-disk-data" * 12
        self.disk.write_bytes(new_bytes)
        original_copy = VMBackupManager._copy_disk

        def failing_restore_copy(source, destination, *, progress=None, cancel=None):
            if destination.name.endswith(".restore"):
                raise OSError("restore failed")
            original_copy(source, destination, progress=progress, cancel=cancel)

        with mock.patch.object(VMBackupManager, "_copy_disk", staticmethod(failing_restore_copy)):
            with self.assertRaises(BackupError) as ctx:
                self.manager.restore(backup["id"])
        self.assertEqual(ctx.exception.code, "restore_failed")
        self.assertEqual(ctx.exception.status, 500)
        self.assertIn("restore failed", ctx.exception.message)
        self.assertEqual(self.disk.read_bytes(), new_bytes)
        self.assertFalse(self.disk.with_name(self.disk.name + ".restore").exists())
        state = self.manager.operation()
        self.assertEqual(state["status"], "error")
        self.assertEqual(state["error"]["code"], "restore_failed")
        self.assertIsNotNone(state["safety_backup"])
        self.assertEqual(len(self.manager.list()), 2)


    def test_create_records_sha256_and_restore_reports_verified_checksum(self):
        backup = self.manager.create("Hashed")
        expected = hashlib.sha256(self.old_bytes).hexdigest()
        self.assertEqual(backup["sha256"], expected)
        folder = self.manager.backups_dir / backup["id"]
        meta = json.loads((folder / "meta.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["sha256"], expected)

        new_bytes = b"QFI\xfb" + b"newer-disk-data" * 10
        self.disk.write_bytes(new_bytes)
        result = self.manager.restore(backup["id"])
        self.assertEqual(result["checksum"], {"algorithm": "sha256", "sha256": expected, "verified": True})
        self.assertEqual(self.disk.read_bytes(), self.old_bytes)
        safety = result["safety_backup"]
        self.assertEqual(safety["sha256"], hashlib.sha256(new_bytes).hexdigest())
        self.assertNotEqual(safety["id"], backup["id"])
        state = self.manager.operation()
        self.assertTrue(state["checksum"]["verified"])
        self.assertIn("checksum matched", state["message"])

    def test_tampered_backup_fails_checksum_before_disk_or_safety_changes(self):
        backup = self.manager.create("Original")
        new_bytes = b"QFI\xfb" + b"changed-disk-data" * 12
        self.disk.write_bytes(new_bytes)
        backup_disk = self.manager.backups_dir / backup["id"] / "disk.qcow2"
        tampered = bytearray(self.old_bytes)
        tampered[-1] ^= 0xFF
        backup_disk.write_bytes(tampered)

        with self.assertRaises(BackupError) as ctx:
            self.manager.restore(backup["id"])
        self.assertEqual(ctx.exception.code, "backup_checksum_mismatch")
        self.assertEqual(ctx.exception.status, 409)
        self.assertIn("SHA-256 checksum", ctx.exception.message)
        self.assertIn("before the macOS disk was changed", ctx.exception.message)
        self.assertEqual(self.disk.read_bytes(), new_bytes)
        self.assertEqual([item["id"] for item in self.manager.list()], [backup["id"]])
        self.assertFalse(self.disk.with_name(self.disk.name + ".restore").exists())
        self.assertEqual(list(self.manager.backups_dir.glob(".tmp-*")), [])
        state = self.manager.operation()
        self.assertEqual(state["status"], "error")
        self.assertEqual(state["error"]["code"], "backup_checksum_mismatch")
        self.assertIsNone(state["safety_backup"])
        self.assertFalse(self.manager.is_busy())

    def test_legacy_backup_without_checksum_is_not_restored(self):
        backup = self.manager.create("Legacy")
        meta_path = self.manager.backups_dir / backup["id"] / "meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta.pop("sha256")
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        self.assertEqual(self.manager.list()[0]["sha256"], "")

        new_bytes = b"QFI\xfb" + b"legacy-target" * 8
        self.disk.write_bytes(new_bytes)
        with self.assertRaises(BackupError) as ctx:
            self.manager.restore(backup["id"])
        self.assertEqual(ctx.exception.code, "backup_checksum_missing")
        self.assertEqual(ctx.exception.status, 409)
        self.assertIn("no saved SHA-256 checksum", ctx.exception.message)
        self.assertEqual(self.disk.read_bytes(), new_bytes)
        self.assertEqual([item["id"] for item in self.manager.list()], [backup["id"]])
        self.assertFalse(self.disk.with_name(self.disk.name + ".restore").exists())
        self.assertFalse(self.manager.is_busy())

    def test_restore_cancel_during_checksum_check_leaves_disk_untouched(self):
        backup = self.manager.create("Original")
        new_bytes = b"QFI\xfb" + b"cancel-during-check" * 8
        self.disk.write_bytes(new_bytes)
        started = threading.Event()
        original_hash = backups_module._file_sha256

        def hooked_hash(path, *, cancel=None, progress=None):
            if progress is not None:
                progress(64, path.stat().st_size)
            started.set()
            if cancel is not None:
                cancel.wait(5)
            return original_hash(path, cancel=cancel, progress=progress)

        with mock.patch("macrunner.backups._file_sha256", side_effect=hooked_hash):
            self.manager.start_restore(backup["id"])
            self.assertTrue(started.wait(5))
            running = self.manager.operation()
            self.assertEqual(running["status"], "running")
            self.assertEqual(running["phase"], "verifying")
            self.assertIn("checksum", running["message"].lower())
            self.assertEqual(running["bytes_done"], 64)
            self.assertEqual(running["bytes_total"], len(self.old_bytes) * 2 + len(new_bytes))
            self.assertGreater(running["progress"], 0)
            self.manager.cancel()
            self.manager.wait(5)
        final = self.manager.operation()
        self.assertEqual(final["status"], "canceled")
        self.assertIsNone(final["safety_backup"])
        self.assertIn("current macOS disk was not changed", final["message"])
        self.assertEqual(self.disk.read_bytes(), new_bytes)
        self.assertEqual([item["id"] for item in self.manager.list()], [backup["id"]])
        self.assertFalse(self.manager.is_busy())

    def test_retention_prunes_oldest_backup_after_create(self):
        self.store.update({"runtime": {"qemu": {"backup_keep": 2, "backup_max_gb": 0}}})
        first = self.manager.create("First")
        second = self.manager.create("Second")
        self.assertEqual([item["id"] for item in self.manager.list()], [second["id"], first["id"]])
        third = self.manager.create("Third")

        listed = self.manager.list()
        self.assertEqual([item["id"] for item in listed], [third["id"], second["id"]])
        self.assertFalse((self.manager.backups_dir / first["id"]).exists())
        state = self.manager.operation()
        self.assertEqual([item["id"] for item in state["cleanup"]["pruned"]], [first["id"]])
        self.assertEqual(state["cleanup"]["removed_bytes"], len(self.old_bytes))
        self.assertIn("Removed 1 old backup", state["message"])
        self.assertIn(f"First ({first['id']})", state["message"])
        snapshot = self.manager.snapshot()
        self.assertEqual(snapshot["storage"]["used_bytes"], len(self.old_bytes) * 2)
        self.assertEqual(snapshot["storage"]["keep_count"], 2)
        self.assertEqual(snapshot["storage"]["limit_bytes"], 0)
        self.assertFalse(snapshot["storage"]["over_limit"])
        self.assertIn("free_bytes", snapshot["storage"])

    def test_retention_keeps_restored_backup_and_safety_backup(self):
        first = self.manager.create("First")
        second = self.manager.create("Second")
        self.store.update({"runtime": {"qemu": {"backup_keep": 1}}})
        new_bytes = b"QFI\xfb" + b"restore-target" * 10
        self.disk.write_bytes(new_bytes)

        result = self.manager.restore(first["id"])
        safety = result["safety_backup"]
        self.assertIsNotNone(safety)
        self.assertEqual({item["id"] for item in self.manager.list()}, {first["id"], safety["id"]})
        self.assertFalse((self.manager.backups_dir / second["id"]).exists())
        state = self.manager.operation()
        self.assertEqual([item["id"] for item in state["cleanup"]["pruned"]], [second["id"]])
        self.assertIn("Removed 1 old backup", state["message"])

    def test_usage_uses_actual_backup_file_size(self):
        backup = self.manager.create("Original")
        meta_path = self.manager.backups_dir / backup["id"] / "meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta["bytes"] = 1
        meta_path.write_text(json.dumps(meta), encoding="utf-8")

        listed = self.manager.list()
        self.assertEqual(listed[0]["bytes"], len(self.old_bytes))
        snapshot = self.manager.snapshot()
        self.assertEqual(snapshot["storage"]["used_bytes"], len(self.old_bytes))

    def test_tiny_positive_storage_limit_is_not_treated_as_unlimited(self):
        self.store.update({"runtime": {"qemu": {"backup_keep": 0, "backup_max_gb": 1e-12}}})
        self.assertEqual(backup_limits(self.store.load()), (0, 1))
        snapshot = self.manager.snapshot()
        self.assertEqual(snapshot["storage"]["limit_bytes"], 1)
        with self.assertRaises(BackupError) as ctx:
            self.manager.create("Too large")
        self.assertEqual(ctx.exception.code, "backup_limit_exceeded")
        self.assertEqual(self.manager.list(), [])

    def test_storage_limit_refuses_oversized_backup_before_copy(self):
        self.disk.write_bytes(b"Q" * 512)
        self.store.update({"runtime": {"qemu": {"backup_keep": 0, "backup_max_gb": 256 / GB_BYTES}}})
        with mock.patch.object(
            VMBackupManager, "_copy_disk", side_effect=AssertionError("must not copy without storage room")
        ):
            with self.assertRaises(BackupError) as ctx:
                self.manager.create("Too large")
        self.assertEqual(ctx.exception.code, "backup_limit_exceeded")
        self.assertEqual(ctx.exception.status, 409)
        self.assertIn("VM backup storage limit", ctx.exception.message)
        self.assertNotIn("delete old backups", ctx.exception.message)
        self.assertEqual(self.manager.list(), [])
        self.assertFalse(self.manager.is_busy())
        self.assertIsNone(self.manager.operation())

    def test_storage_limit_prunes_oldest_backup_after_create(self):
        payload = b"QFI\xfb" + b"x" * (512 - 4)
        self.disk.write_bytes(payload)
        self.store.update({"runtime": {"qemu": {"backup_keep": 0, "backup_max_gb": 1024 / GB_BYTES}}})
        first = self.manager.create("First")
        second = self.manager.create("Second")
        self.assertEqual({item["id"] for item in self.manager.list()}, {first["id"], second["id"]})

        third = self.manager.create("Third")
        listed = self.manager.list()
        self.assertEqual([item["id"] for item in listed], [third["id"], second["id"]])
        self.assertFalse((self.manager.backups_dir / first["id"]).exists())
        state = self.manager.operation()
        self.assertEqual([item["id"] for item in state["cleanup"]["pruned"]], [first["id"]])
        self.assertEqual(state["cleanup"]["removed_bytes"], 512)
        snapshot = self.manager.snapshot()
        self.assertEqual(snapshot["storage"]["used_bytes"], 1024)
        self.assertEqual(snapshot["storage"]["limit_bytes"], 1024)
        self.assertFalse(snapshot["storage"]["over_limit"])

    def test_storage_limit_blocks_restore_when_safety_backup_cannot_fit(self):
        payload = b"QFI\xfb" + b"x" * (512 - 4)
        self.disk.write_bytes(payload)
        backup = self.manager.create("Original")
        new_bytes = b"QFI\xfb" + b"y" * (512 - 4)
        self.disk.write_bytes(new_bytes)
        self.store.update({"runtime": {"qemu": {"backup_keep": 0, "backup_max_gb": 768 / GB_BYTES}}})

        with self.assertRaises(BackupError) as ctx:
            self.manager.restore(backup["id"])
        self.assertEqual(ctx.exception.code, "backup_limit_exceeded")
        self.assertEqual(ctx.exception.status, 409)
        self.assertIn("safety backup", ctx.exception.message)
        self.assertIn("VM backup storage limit", ctx.exception.message)
        self.assertNotIn("delete old backups", ctx.exception.message)
        self.assertEqual(self.disk.read_bytes(), new_bytes)
        self.assertEqual([item["id"] for item in self.manager.list()], [backup["id"]])
        self.assertFalse(self.disk.with_name(self.disk.name + ".restore").exists())
        self.assertFalse(self.manager.is_busy())

    def test_storage_limit_does_not_block_restore_without_a_safety_backup(self):
        payload = b"QFI\xfb" + b"x" * (512 - 4)
        self.disk.write_bytes(payload)
        backup = self.manager.create("Original")
        self.disk.unlink()
        self.store.update({"runtime": {"qemu": {"backup_keep": 0, "backup_max_gb": 256 / GB_BYTES}}})

        result = self.manager.restore(backup["id"])
        self.assertEqual(result["restored"]["id"], backup["id"])
        self.assertIsNone(result["safety_backup"])
        self.assertEqual(self.disk.read_bytes(), payload)
        snapshot = self.manager.snapshot()
        self.assertTrue(snapshot["storage"]["over_limit"])

    def test_storage_limit_prunes_oldest_backup_after_restore(self):
        payload = b"QFI\xfb" + b"x" * (512 - 4)
        self.disk.write_bytes(payload)
        first = self.manager.create("First")
        second = self.manager.create("Second")
        new_bytes = b"QFI\xfb" + b"y" * (512 - 4)
        self.disk.write_bytes(new_bytes)
        self.store.update({"runtime": {"qemu": {"backup_keep": 0, "backup_max_gb": 1024 / GB_BYTES}}})

        result = self.manager.restore(second["id"])
        safety = result["safety_backup"]
        self.assertEqual({item["id"] for item in self.manager.list()}, {second["id"], safety["id"]})
        self.assertFalse((self.manager.backups_dir / first["id"]).exists())
        state = self.manager.operation()
        self.assertEqual([item["id"] for item in state["cleanup"]["pruned"]], [first["id"]])
        snapshot = self.manager.snapshot()
        self.assertEqual(snapshot["storage"]["used_bytes"], 1024)
        self.assertFalse(snapshot["storage"]["over_limit"])


class SshKeyTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    @staticmethod
    def _fake_keygen(created_files: list):
        def fake_run(args, **kwargs):
            index = args.index("-f")
            private = Path(args[index + 1])
            private.parent.mkdir(parents=True, exist_ok=True)
            private.write_text("PRIVATE KEY", encoding="utf-8")
            public = private.with_name(private.name + ".pub")
            public.write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey MacRunner\n", encoding="utf-8")
            created_files.append(list(args))
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        return fake_run

    def test_ensure_creates_then_reuses_key(self):
        calls = []
        with mock.patch.object(sshkey, "find_ssh_tool", return_value="/fake/ssh-keygen"), mock.patch.object(
            sshkey.subprocess, "run", side_effect=self._fake_keygen(calls)
        ):
            first = sshkey.ensure_ssh_key(self.root)
            second = sshkey.ensure_ssh_key(self.root)
            status = sshkey.inspect_ssh_key(self.root)
        self.assertTrue(first["exists"])
        self.assertTrue(first["created"])
        self.assertEqual(first["public_key"], "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey MacRunner")
        self.assertFalse(second["created"])
        self.assertEqual(second["key_path"], first["key_path"])
        self.assertTrue(Path(first["key_path"]).is_file())
        self.assertEqual(len(calls), 1)
        self.assertIn("-t", calls[0])
        self.assertIn("ed25519", calls[0])
        self.assertTrue(status["exists"])
        self.assertEqual(status["public_key"], first["public_key"])

    def test_existing_private_key_without_public_file_is_recovered(self):
        private = sshkey.managed_key_path(self.root)
        private.parent.mkdir(parents=True)
        private.write_text("PRIVATE", encoding="utf-8")
        with mock.patch.object(sshkey, "find_ssh_tool", return_value="/fake/ssh-keygen"), mock.patch.object(
            sshkey.subprocess,
            "run",
            return_value=SimpleNamespace(returncode=0, stdout="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIRecovered\n", stderr=""),
        ) as run:
            status = sshkey.inspect_ssh_key(self.root)
        self.assertTrue(status["exists"])
        self.assertEqual(status["public_key"], "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIRecovered")
        args = run.call_args.args[0]
        self.assertEqual(args[1:4], ["-y", "-f", str(private)])

    def test_missing_keygen_and_failed_keygen_cleanup(self):
        with mock.patch.object(sshkey, "find_ssh_tool", return_value=None):
            with self.assertRaises(sshkey.SshKeyError) as ctx:
                sshkey.ensure_ssh_key(self.root)
        self.assertEqual(ctx.exception.code, "ssh_keygen_missing")
        self.assertIn("OpenSSH", ctx.exception.message)

        def failing_run(args, **kwargs):
            private = Path(args[args.index("-f") + 1])
            private.parent.mkdir(parents=True, exist_ok=True)
            private.write_text("partial", encoding="utf-8")
            private.with_name(private.name + ".pub").write_text("partial", encoding="utf-8")
            return SimpleNamespace(returncode=1, stdout="", stderr="ssh-keygen failed")

        with mock.patch.object(sshkey, "find_ssh_tool", return_value="/fake/ssh-keygen"), mock.patch.object(
            sshkey.subprocess, "run", side_effect=failing_run
        ):
            with self.assertRaises(sshkey.SshKeyError) as ctx:
                sshkey.ensure_ssh_key(self.root)
        self.assertEqual(ctx.exception.code, "ssh_key_failed")
        private = sshkey.managed_key_path(self.root)
        self.assertFalse(private.exists())
        self.assertFalse(private.with_name(private.name + ".pub").exists())

    def test_concurrent_ensure_creates_one_key_and_keeps_it(self):
        calls = []
        calls_lock = threading.Lock()

        def slow_run(args, **kwargs):
            with calls_lock:
                calls.append(list(args))
            time.sleep(0.1)
            private = Path(args[args.index("-f") + 1])
            private.parent.mkdir(parents=True, exist_ok=True)
            private.write_text("PRIVATE KEY", encoding="utf-8")
            private.with_name(private.name + ".pub").write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIConcurrent MacRunner\n", encoding="utf-8")
            return SimpleNamespace(returncode=0, stdout="", stderr="")

        results = []
        errors = []

        def worker():
            try:
                results.append(sshkey.ensure_ssh_key(self.root))
            except Exception as exc:  # pragma: no cover - test failure detail
                errors.append(exc)

        with mock.patch.object(sshkey, "find_ssh_tool", return_value="/fake/ssh-keygen"), mock.patch.object(
            sshkey.subprocess, "run", side_effect=slow_run
        ):
            threads = [threading.Thread(target=worker) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)
        self.assertEqual(errors, [])
        self.assertEqual(len(calls), 1)
        self.assertEqual(sorted(item["created"] for item in results), [False, True])
        private = sshkey.managed_key_path(self.root)
        self.assertTrue(private.is_file())
        self.assertTrue(private.with_name(private.name + ".pub").is_file())

    def test_keygen_timeout_cleans_temp_files_and_keeps_targets_absent(self):
        def timeout_run(args, **kwargs):
            private = Path(args[args.index("-f") + 1])
            private.parent.mkdir(parents=True, exist_ok=True)
            private.write_text("partial", encoding="utf-8")
            private.with_name(private.name + ".pub").write_text("partial", encoding="utf-8")
            raise subprocess.TimeoutExpired(cmd=args, timeout=30)

        with mock.patch.object(sshkey, "find_ssh_tool", return_value="/fake/ssh-keygen"), mock.patch.object(
            sshkey.subprocess, "run", side_effect=timeout_run
        ):
            with self.assertRaises(sshkey.SshKeyError) as ctx:
                sshkey.ensure_ssh_key(self.root)
        self.assertEqual(ctx.exception.code, "ssh_key_failed")
        private = sshkey.managed_key_path(self.root)
        self.assertFalse(private.exists())
        self.assertFalse(private.with_name(private.name + ".pub").exists())
        ssh_dir = private.parent
        self.assertEqual(list(ssh_dir.glob(".keygen-*")) if ssh_dir.is_dir() else [], [])

    def test_corrupt_existing_key_is_not_deleted(self):
        private = sshkey.managed_key_path(self.root)
        private.parent.mkdir(parents=True)
        private.write_text("PRIVATE", encoding="utf-8")
        public = private.with_name(private.name + ".pub")
        public.write_text("not a public key\n", encoding="utf-8")
        with self.assertRaises(sshkey.SshKeyError) as ctx:
            sshkey.ensure_ssh_key(self.root)
        self.assertEqual(ctx.exception.code, "ssh_key_error")
        self.assertTrue(private.is_file())
        self.assertEqual(public.read_text(), "not a public key\n")

    @unittest.skipUnless(shutil.which("ssh-keygen"), "ssh-keygen is not installed")
    def test_real_ssh_keygen_creates_valid_key(self):
        result = sshkey.ensure_ssh_key(self.root)
        self.assertTrue(result["created"])
        self.assertTrue(result["public_key"].startswith("ssh-ed25519 "))
        self.assertTrue(Path(result["key_path"]).is_file())
        status = sshkey.inspect_ssh_key(self.root)
        self.assertEqual(status["public_key"], result["public_key"])


class FirstBootGuideTests(unittest.TestCase):
    def _setup(self, **overrides):
        state = {"status": "done", "ready": True, "running": False, "message": ""}
        state.update(overrides)
        return state

    def _key(self, **overrides):
        info = {
            "exists": False,
            "key_path": "/data/ssh/macrunner_ed25519",
            "public_key": "",
            "configured_key_path": "",
            "saved": False,
        }
        info.update(overrides)
        return info

    def _runtime(self, *, running=False, display_ready=False, online=False, setup_ready=True, display_reason=""):
        return {
            "mode": "qemu",
            "online": online,
            "macos": {"version": "14.5", "arch": "x86_64", "hostname": "mac"} if online else None,
            "vm": {"running": running, "setup_ready": setup_ready},
            "display": {"ready": display_ready, "reason": display_reason},
            "ssh": {"user": "macrunner", "host": "127.0.0.1", "port": 2222},
        }

    @staticmethod
    def _steps(guide):
        return {step["id"]: step for step in guide["steps"]}

    def test_fresh_state_shows_prepare_as_current_step(self):
        guide = build_first_boot_state(
            setup={"status": "idle", "ready": False, "running": False, "message": ""},
            runtime=self._runtime(setup_ready=False),
            ssh_key=self._key(),
        )
        self.assertTrue(guide["enabled"])
        self.assertFalse(guide["complete"])
        self.assertEqual((guide["completed"], guide["total"]), (0, 5))
        self.assertEqual(guide["current_step"], "vm_ready")
        self.assertEqual(
            [step["id"] for step in guide["steps"]],
            ["vm_ready", "vm_running", "display_ready", "ssh_key_ready", "ssh_online"],
        )
        steps = self._steps(guide)
        self.assertEqual(steps["vm_ready"]["status"], "current")
        self.assertEqual(steps["vm_running"]["status"], "pending")
        self.assertEqual(steps["vm_ready"]["actions"], [{"action": "open-vm-setup", "label": "Prepare macOS VM"}])
        self.assertEqual(steps["vm_ready"]["commands"][0]["text"], "macrunner vm setup")
        self.assertFalse(guide["can_connect_display"])

    def test_setup_running_and_error_change_detail_and_action(self):
        runtime = self._runtime(setup_ready=False)
        running = build_first_boot_state(
            setup={"status": "running", "ready": False, "running": True, "message": "Downloading QEMU…"},
            runtime=runtime,
            ssh_key=self._key(),
        )
        step = self._steps(running)["vm_ready"]
        self.assertTrue(step["done"] is False)
        self.assertTrue(step["status"] == "current")
        self.assertTrue(step["working"])
        self.assertEqual(step["detail"], "Downloading QEMU…")
        self.assertEqual(step["actions"], [{"action": "open-vm-setup", "label": "View setup progress"}])
        self.assertEqual(step["commands"], [])

        failed = build_first_boot_state(
            setup={"status": "error", "ready": False, "running": False, "message": "Setup needs attention."},
            runtime=runtime,
            ssh_key=self._key(),
        )
        step = self._steps(failed)["vm_ready"]
        self.assertEqual(step["detail"], "Setup needs attention.")
        self.assertEqual(step["actions"], [{"action": "open-vm-setup", "label": "Try setup again"}])
        self.assertEqual(step["commands"][0]["text"], "macrunner vm setup")

    def test_vm_and_display_progress_drive_the_current_step(self):
        stopped = build_first_boot_state(
            setup=self._setup(),
            runtime=self._runtime(running=False, display_ready=False),
            ssh_key=self._key(),
        )
        self.assertEqual(stopped["completed"], 1)
        self.assertEqual(stopped["current_step"], "vm_running")
        step = self._steps(stopped)["vm_running"]
        self.assertEqual(step["actions"], [{"action": "start-vm", "label": "Start VM"}])
        self.assertEqual(step["commands"][0]["text"], "macrunner vm start")

        starting_display = build_first_boot_state(
            setup=self._setup(),
            runtime=self._runtime(running=True, display_ready=False, display_reason="The display is starting."),
            ssh_key=self._key(),
        )
        self.assertEqual(starting_display["completed"], 2)
        self.assertEqual(starting_display["current_step"], "display_ready")
        step = self._steps(starting_display)["display_ready"]
        self.assertTrue(step["working"])
        self.assertEqual(step["detail"], "The display is starting.")
        self.assertFalse(starting_display["can_connect_display"])

        display_ready = build_first_boot_state(
            setup=self._setup(),
            runtime=self._runtime(running=True, display_ready=True),
            ssh_key=self._key(),
        )
        self.assertEqual(display_ready["completed"], 3)
        self.assertEqual(display_ready["current_step"], "ssh_key_ready")
        step = self._steps(display_ready)["ssh_key_ready"]
        self.assertEqual(step["actions"], [{"action": "create-ssh-key", "label": "Create SSH key"}])
        self.assertEqual(step["commands"][0]["text"], "macrunner runtime ssh-key")
        self.assertTrue(display_ready["can_connect_display"])

    def test_existing_unsaved_key_offers_use_this_key(self):
        guide = build_first_boot_state(
            setup=self._setup(),
            runtime=self._runtime(running=True, display_ready=True),
            ssh_key=self._key(exists=True, public_key="ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey user@pc"),
        )
        self.assertEqual(guide["completed"], 3)
        self.assertEqual(guide["current_step"], "ssh_key_ready")
        step = self._steps(guide)["ssh_key_ready"]
        self.assertFalse(step["done"])
        self.assertIn("Save it in Runtime settings", step["detail"])
        self.assertEqual(step["actions"], [{"action": "create-ssh-key", "label": "Use this key"}])

    def test_saved_key_builds_authorize_command_and_instructions(self):
        key_path = "/data/ssh/macrunner_ed25519"
        public_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey user@pc"
        guide = build_first_boot_state(
            setup=self._setup(),
            runtime=self._runtime(running=True, display_ready=True),
            ssh_key=self._key(
                exists=True,
                public_key=public_key,
                configured_key_path=key_path,
                saved=True,
            ),
        )
        self.assertEqual(guide["completed"], 4)
        self.assertEqual(guide["current_step"], "ssh_online")
        self.assertTrue(guide["can_connect_display"])
        steps = self._steps(guide)
        self.assertTrue(steps["ssh_key_ready"]["done"])
        step = steps["ssh_online"]
        self.assertEqual(step["actions"], [{"action": "test-runtime", "label": "Test connection"}])
        self.assertEqual(len(step["instructions"]), 5)
        self.assertTrue(any("Remote Login" in item for item in step["instructions"]))
        self.assertTrue(any("macrunner" in item for item in step["instructions"]))
        self.assertTrue(any("matches your macOS account" in item for item in step["instructions"]))
        commands = {command["id"]: command["text"] for command in step["commands"]}
        self.assertEqual(set(commands), {"authorize-ssh-key", "test-connection"})
        self.assertIn(public_key, commands["authorize-ssh-key"])
        self.assertIn("mkdir -p ~/.ssh", commands["authorize-ssh-key"])
        self.assertIn("chmod 600 ~/.ssh/authorized_keys", commands["authorize-ssh-key"])
        self.assertEqual(commands["test-connection"], "macrunner runtime test")

    def test_authorize_command_quotes_public_key_safely(self):
        key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey o'brien; touch /tmp/bad"
        command = authorize_key_command(key)
        self.assertIn(shlex.quote(key), command)
        self.assertIn("grep -qxF", command)
        self.assertNotIn(f"grep -qxF {key}", command)
        self.assertEqual(authorize_key_command(""), "")
        self.assertEqual(authorize_key_command("ssh-ed25519 AAAA\nrm -rf /"), "")

    def test_online_marks_guide_complete(self):
        guide = build_first_boot_state(
            setup=self._setup(),
            runtime=self._runtime(running=True, display_ready=True, online=True),
            ssh_key=self._key(),
        )
        self.assertTrue(guide["complete"])
        self.assertEqual((guide["completed"], guide["total"]), (5, 5))
        self.assertEqual(guide["current_step"], "")
        self.assertEqual(guide["steps"][4]["commands"], [])
        self.assertEqual(guide["steps"][4]["actions"], [])
        self.assertTrue(all(step["status"] == "done" for step in guide["steps"]))
        steps = self._steps(guide)
        self.assertIn("SSH login already works", steps["ssh_key_ready"]["detail"])
        self.assertIn("macOS 14.5", steps["ssh_online"]["detail"])

    def test_configured_custom_key_and_missing_key_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            private = Path(tmp) / "id_ed25519"
            private.write_text("PRIVATE\n", encoding="utf-8")
            public_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAICustomKey custom@pc"
            private.with_name("id_ed25519.pub").write_text(public_key + "\n", encoding="utf-8")

            guide = build_first_boot_state(
                setup=self._setup(),
                runtime=self._runtime(running=True, display_ready=True),
                ssh_key=self._key(configured_key_path=str(private)),
            )
            steps = self._steps(guide)
            self.assertTrue(steps["ssh_key_ready"]["done"])
            self.assertIn("id_ed25519", steps["ssh_key_ready"]["detail"])
            commands = {command["id"]: command["text"] for command in steps["ssh_online"]["commands"]}
            self.assertIn(public_key, commands["authorize-ssh-key"])

            private.with_name("id_ed25519.pub").unlink()
            manual = build_first_boot_state(
                setup=self._setup(),
                runtime=self._runtime(running=True, display_ready=True),
                ssh_key=self._key(configured_key_path=str(private)),
            )
            steps = self._steps(manual)
            self.assertTrue(steps["ssh_key_ready"]["done"])
            self.assertIn("how to get its public key on this PC", steps["ssh_key_ready"]["detail"])
            instruction = steps["ssh_online"]["instructions"][2]
            self.assertIn("On this PC, get the public key for", instruction)
            self.assertIn(str(private), instruction)
            self.assertIn("ssh-keygen -y -f", instruction)
            self.assertIn("Then add that line to ~/.ssh/authorized_keys inside macOS", instruction)
            self.assertNotIn("authorize-ssh-key", {command["id"] for command in steps["ssh_online"]["commands"]})

            missing = build_first_boot_state(
                setup=self._setup(),
                runtime=self._runtime(running=True, display_ready=True),
                ssh_key=self._key(configured_key_path=str(Path(tmp) / "missing")),
            )
            step = self._steps(missing)["ssh_key_ready"]
            self.assertFalse(step["done"])
            self.assertIn("file is missing", step["detail"])
            self.assertEqual(step["actions"], [{"action": "create-ssh-key", "label": "Create SSH key"}])

    def test_remote_mode_marks_guide_disabled(self):
        runtime = self._runtime(running=True, display_ready=True)
        runtime["mode"] = "remote"
        guide = build_first_boot_state(setup=self._setup(), runtime=runtime, ssh_key=self._key())
        self.assertFalse(guide["enabled"])


class PreflightTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.store = ConfigStore(self.root)
        self.prov = VmProvisioner(self.root, self.store)

    def tearDown(self):
        self.prov.cancel()
        self.prov.wait(5)
        self._tmp.cleanup()

    @contextmanager
    def _env(self, **patches):
        values = {
            "disk_free_bytes": 20 * 1024**3,
            "total_memory_bytes": 16 * 1024**3,
            "cpu_count": 8,
            "find_7zip": "/usr/bin/7z",
            "is_windows": False,
        }
        values.update(patches)
        with mock.patch.object(provision, "disk_free_bytes", return_value=values["disk_free_bytes"]), mock.patch.object(
            provision, "total_memory_bytes", return_value=values["total_memory_bytes"]
        ), mock.patch.object(provision.os, "cpu_count", return_value=values["cpu_count"]), mock.patch.object(
            provision, "find_7zip", return_value=values["find_7zip"]
        ), mock.patch.object(provision, "is_windows", return_value=values["is_windows"]):
            yield

    def test_preflight_check_ids_and_ok_state(self):
        self.store.update({"runtime": {"qemu": {"accelerator": "tcg", "memory_mb": 8192, "cpu_cores": 4}}})
        with self._env():
            preflight = self.prov.status()["preflight"]
            self.assertEqual(self.prov.status()["preflight"], preflight)
        self.assertTrue(preflight["ok"])
        self.assertEqual(preflight["blockers"], 0)
        self.assertEqual(preflight["warnings"], 0)
        self.assertEqual([item["id"] for item in preflight["checks"]], ["disk_space", "memory", "cpu", "accelerator", "sevenzip"])
        self.assertTrue(all(item["status"] == "ok" for item in preflight["checks"]))

    def test_low_disk_blocks_setup_before_it_starts(self):
        with self._env(disk_free_bytes=256 * 1024**2):
            preflight = self.prov.status()["preflight"]
            self.assertFalse(preflight["ok"])
            self.assertEqual(preflight["blockers"], 1)
            disk = next(item for item in preflight["checks"] if item["id"] == "disk_space")
            self.assertEqual(disk["status"], "fail")
            self.assertIn("Free at least 6 GB", disk["fix"])
            with self.assertRaises(VmProvisionError) as ctx:
                self.prov.start("sonoma", 80, False)
            self.assertEqual(ctx.exception.code, "preflight_failed")
            self.assertEqual(ctx.exception.status, 409)
            self.assertIn("Free at least 6 GB", ctx.exception.message)
            self.assertEqual(self.prov.status()["status"], "idle")

    def test_low_disk_warning_and_resource_warnings(self):
        gb = 1024**3
        self.store.update({"runtime": {"qemu": {"memory_mb": 8192, "cpu_cores": 4}}})
        with self._env(
            disk_free_bytes=4 * gb,
            total_memory_bytes=8 * gb,
            cpu_count=4,
            find_7zip=None,
            is_windows=False,
        ):
            preflight = self.prov.status()["preflight"]
        checks = {item["id"]: item for item in preflight["checks"]}
        for check_id in ("disk_space", "memory", "cpu", "accelerator", "sevenzip"):
            self.assertEqual(checks[check_id]["status"], "warn", check_id)
        self.assertTrue(preflight["ok"])
        self.assertEqual(preflight["blockers"], 0)
        self.assertEqual(preflight["warnings"], 5)

    def test_one_core_vm_on_two_core_pc_is_not_a_cpu_warning(self):
        self.store.update({"runtime": {"qemu": {"accelerator": "tcg", "memory_mb": 2048, "cpu_cores": 1}}})
        with self._env(cpu_count=2, total_memory_bytes=16 * 1024**3):
            preflight = self.prov.status()["preflight"]
        cpu = next(item for item in preflight["checks"] if item["id"] == "cpu")
        self.assertEqual(cpu["status"], "ok")
        self.assertNotIn("Lower CPU cores", cpu["fix"])

    def test_gate_blocks_setup_while_backup_or_restore_runs(self):
        gate = OperationGate()
        self.assertTrue(gate.acquire("backup"))
        try:
            with self._env():
                prov = VmProvisioner(self.root, self.store, gate=gate)
                with self.assertRaises(VmProvisionError) as ctx:
                    prov.start("sonoma", 80, False)
                self.assertEqual(ctx.exception.code, "vm_busy")
                self.assertEqual(ctx.exception.status, 409)
                self.assertEqual(prov.status()["status"], "idle")
        finally:
            gate.release("backup")
        self.assertIsNone(gate.owner())

    def test_setup_holds_shared_lock_until_worker_stops(self):
        gate = OperationGate(self.root)
        other = OperationGate(self.root)
        prov = VmProvisioner(self.root, self.store, gate=gate)
        entered = threading.Event()
        release = threading.Event()

        def blocking_ensure_qemu(self, force):
            entered.set()
            while not release.is_set():
                if self._cancel.wait(0.02):
                    raise SetupCanceled()
            return {"qemu_dir": str(self.qemu_dir), "qemu_path": "", "qemu_img": "", "message": "fake"}

        with self._env(), mock.patch.object(VmProvisioner, "_ensure_qemu", blocking_ensure_qemu):
            try:
                started = prov.start("sonoma", 80, False)
                self.assertEqual(started["status"], "running")
                self.assertTrue(entered.wait(5))
                self.assertEqual(gate.owner(), "setup")
                self.assertEqual(other.owner(), "setup")
                self.assertFalse(other.acquire("vm-start"))
                with self.assertRaises(VmProvisionError) as ctx:
                    prov.start("sequoia", 64, False)
                self.assertEqual(ctx.exception.code, "vm_setup_busy")
                runtime = RuntimeManager(
                    self.store, Library(self.root), QemuManager(self.root, self.store), self.root, provisioner=prov, gate=other
                )
                with self.assertRaises(AppError) as ctx:
                    runtime.start_vm()
                self.assertEqual(ctx.exception.code, "vm_busy")
                self.assertIn("VM setup is running", ctx.exception.message)
                prov.cancel()
                prov.wait(5)
            finally:
                release.set()
                prov.wait(5)
        self.assertEqual(prov.status()["status"], "canceled")
        self.assertIsNone(other.owner())
        self.assertTrue(other.acquire("vm-start"))
        other.release("vm-start")

    def test_setup_checks_vm_status_while_holding_lock(self):
        gate = OperationGate(self.root)
        other = OperationGate(self.root)
        seen = []

        class FakeQemu:
            def status(inner_self, cfg=None):
                seen.append(other.owner())
                return {"running": False}

        prov = VmProvisioner(self.root, self.store, qemu=FakeQemu(), gate=gate)
        with self._env(), mock.patch.object(
            VmProvisioner, "_ensure_qemu", side_effect=VmProvisionError("QEMU failed.", code="qemu_failed", status=500)
        ):
            status = prov.run_sync("sonoma", 80, False)
        self.assertEqual(seen, ["setup"])
        self.assertEqual(status["status"], "error")
        self.assertIsNone(other.owner())

    def test_setup_thread_start_failure_finalizes_before_lock_release(self):
        gate = OperationGate(self.root)
        other = OperationGate(self.root)
        prov = VmProvisioner(self.root, self.store, gate=gate)
        statuses = []
        original_release = gate.release

        def record_release(owner):
            statuses.append(prov.status()["status"])
            original_release(owner)

        with self._env(), mock.patch.object(
            threading.Thread, "start", side_effect=RuntimeError("thread failed")
        ), mock.patch.object(gate, "release", side_effect=record_release):
            with self.assertRaises(RuntimeError):
                prov.start("sonoma", 80, False)
        self.assertEqual(statuses, ["error"])
        status = prov.status()
        self.assertEqual(status["status"], "error")
        self.assertEqual(status["error"]["code"], "internal_error")
        self.assertIsNone(other.owner())
        self.assertTrue(other.acquire("vm-start"))
        other.release("vm-start")

    def test_setup_releases_shared_lock_after_sync_failure(self):
        gate = OperationGate(self.root)
        other = OperationGate(self.root)
        prov = VmProvisioner(self.root, self.store, gate=gate)
        with self._env(), mock.patch.object(
            VmProvisioner, "_ensure_qemu", side_effect=VmProvisionError("QEMU failed.", code="qemu_failed", status=500)
        ):
            status = prov.run_sync("sonoma", 80, False)
        self.assertEqual(status["status"], "error")
        self.assertEqual(status["error"]["code"], "qemu_failed")
        self.assertIsNone(other.owner())
        self.assertTrue(other.acquire("backup"))
        other.release("backup")

    def test_missing_7zip_on_non_windows_stops_before_qemu_resolution(self):
        with mock.patch.object(provision, "find_7zip", return_value=None), mock.patch.object(
            provision, "is_windows", return_value=False
        ), mock.patch.object(
            provision, "resolve_qemu_release", side_effect=AssertionError("must not resolve QEMU before the 7-Zip check")
        ), mock.patch.object(VmProvisioner, "_download_file", side_effect=AssertionError("must not download before the 7-Zip check")):
            with self.assertRaises(VmProvisionError) as ctx:
                self.prov._ensure_qemu(True)
        self.assertEqual(ctx.exception.code, "sevenzip_missing")
        self.assertIn("7-Zip", ctx.exception.message)

    def test_windows_missing_7zip_is_not_a_preflight_warning(self):
        self.store.update({"runtime": {"qemu": {"accelerator": "tcg", "memory_mb": 8192, "cpu_cores": 4}}})
        with self._env(find_7zip=None, is_windows=True):
            preflight = self.prov.status()["preflight"]
        self.assertTrue(preflight["ok"])
        self.assertEqual(preflight["warnings"], 0)
        sevenzip = next(item for item in preflight["checks"] if item["id"] == "sevenzip")
        self.assertEqual(sevenzip["status"], "ok")
        self.assertIn("downloaded automatically", sevenzip["detail"])


class CliBackupTests(unittest.TestCase):
    def test_wait_vm_backup_prints_progress_and_handles_interrupt(self):
        class FakeManager:
            def __init__(self):
                self.state = {
                    "id": "op-1",
                    "action": "backup",
                    "status": "running",
                    "phase": "copying",
                    "message": "Copying the macOS disk...",
                    "progress": 0.5,
                    "bytes_done": 50,
                    "bytes_total": 100,
                }
                self.cancelled = False

            def operation(self):
                return dict(self.state)

            def cancel(self):
                self.cancelled = True
                self.state["status"] = "canceling"
                return dict(self.state)

            def wait(self, timeout=None):
                self.state = {"action": "backup", "status": "canceled", "message": "Backup was canceled. No partial backup was kept."}

        manager = FakeManager()
        context = SimpleNamespace(backups=manager)
        output = io.StringIO()

        def interrupt(_seconds):
            raise KeyboardInterrupt

        with mock.patch.object(cli.time, "sleep", side_effect=interrupt), redirect_stdout(output):
            status, final = cli._wait_vm_backup(context, manager.operation(), quiet=False)
        self.assertEqual(status, "interrupted")
        self.assertTrue(manager.cancelled)
        self.assertEqual(final["status"], "canceled")
        text = output.getvalue()
        self.assertIn("Copying the macOS disk...", text)
        self.assertIn("50%", text)
        self.assertIn("Stopping the VM disk backup...", text)
        self.assertIn("Backup was canceled", text)


    def test_backup_list_prints_checksum_and_storage_summary(self):
        payload = {
            "backups": [
                {
                    "id": "20260101-000000-abcdef",
                    "label": "Hashed",
                    "bytes": 2048,
                    "created_at": "2026-01-01T00:00:00Z",
                    "sha256": "a" * 64,
                },
                {
                    "id": "20260101-000001-abcdef",
                    "label": "Legacy",
                    "bytes": 1024,
                    "created_at": "2026-01-01T00:01:00Z",
                    "sha256": "",
                },
            ],
            "total_bytes": 3072,
            "storage": {
                "used_bytes": 3072,
                "free_bytes": 5 * 1024**3,
                "limit_bytes": 10 * 1024**3,
                "keep_count": 3,
                "over_limit": False,
            },
        }
        context = SimpleNamespace(backups_payload=lambda: payload)
        args = SimpleNamespace(vm_command="backup", backup_command="list", json=False)
        output = io.StringIO()
        with mock.patch.object(cli, "_context", return_value=context), redirect_stdout(output):
            code = cli.cmd_vm(args)
        self.assertEqual(code, 0)
        text = output.getvalue()
        self.assertIn("Checksum", text)
        self.assertIn("SHA-256", text)
        self.assertIn("missing", text)
        self.assertIn("Backup storage:", text)
        self.assertIn("keep newest 3", text)
        self.assertIn("storage limit 10.0 GB", text)
        self.assertIn("free on drive", text)

    def test_backup_create_prints_checksum_and_cleanup(self):
        state = {
            "action": "backup",
            "status": "done",
            "backup": {
                "id": "20260101-000000-abcdef",
                "label": "New",
                "bytes": 100,
                "sha256": "b" * 64,
            },
            "cleanup": {"pruned": [{"id": "old", "label": "Old backup", "bytes": 50}], "removed_bytes": 50, "warning": ""},
        }
        manager = mock.Mock()
        manager.start_create.return_value = state
        manager.operation.return_value = state
        manager.backups_dir = Path("/backups")
        context = SimpleNamespace(backups=manager, backups_payload=lambda: {"backups": []})
        args = SimpleNamespace(vm_command="backup", backup_command="create", label="New", json=False)
        output = io.StringIO()
        with mock.patch.object(cli, "_context", return_value=context), redirect_stdout(output):
            code = cli.cmd_vm(args)
        self.assertEqual(code, 0)
        text = output.getvalue()
        self.assertIn("Recorded SHA-256 checksum: " + "b" * 64, text)
        self.assertIn("Removed 1 old backup", text)
        self.assertIn("old: Old backup", text)

    def test_backup_restore_prints_verified_checksum_and_cleanup(self):
        state = {
            "action": "restore",
            "status": "done",
            "restored": {"id": "20260101-000000-abcdef", "label": "Original"},
            "safety_backup": {"id": "20260101-000001-abcdef"},
            "checksum": {"algorithm": "sha256", "sha256": "c" * 64, "verified": True},
            "cleanup": {"pruned": [{"id": "old"}], "removed_bytes": 50, "warning": "cleanup warning"},
        }
        manager = mock.Mock()
        manager.start_restore.return_value = state
        manager.operation.return_value = state
        context = SimpleNamespace(backups=manager, backups_payload=lambda: {"backups": []})
        args = SimpleNamespace(vm_command="backup", backup_command="restore", id=state["restored"]["id"], json=False)
        output = io.StringIO()
        with mock.patch.object(cli, "_context", return_value=context), redirect_stdout(output):
            code = cli.cmd_vm(args)
        self.assertEqual(code, 0)
        text = output.getvalue()
        self.assertIn("Verified the backup checksum (SHA-256).", text)
        self.assertIn("Saved the previous disk as safety backup", text)
        self.assertIn("Removed 1 old backup", text)
        self.assertIn("Warning: cleanup warning", text)


class CliVmStopTests(unittest.TestCase):
    def _run_stop(self, result, timeout=None):
        runtime = mock.Mock()
        runtime.stop_vm.return_value = result
        context = SimpleNamespace(runtime=runtime)
        args = SimpleNamespace(vm_command="stop", timeout=timeout)
        output = io.StringIO()
        with mock.patch.object(cli, "_context", return_value=context), redirect_stdout(output):
            code = cli.cmd_vm(args)
        return code, output.getvalue(), runtime

    def test_stop_prints_clean_forced_and_not_running_messages(self):
        code, text, runtime = self._run_stop(
            {"was_running": True, "forced": False, "timeout_seconds": 12.5}, timeout=12.5
        )
        self.assertEqual(code, 0)
        self.assertIn("shut down cleanly", text)
        runtime.stop_vm.assert_called_once_with(timeout=12.5)

        code, text, runtime = self._run_stop(
            {"was_running": True, "forced": True, "timeout_seconds": 2.5}, timeout=2.5
        )
        self.assertEqual(code, 0)
        self.assertIn("did not shut down within 2.5 seconds", text)
        self.assertIn("Forced the macOS VM to stop", text)
        runtime.stop_vm.assert_called_once_with(timeout=2.5)

        code, text, runtime = self._run_stop(
            {"was_running": True, "forced": False, "shutdown": "exited", "timeout_seconds": 5.0}, timeout=5.0
        )
        self.assertEqual(code, 0)
        self.assertIn("exited before the shutdown request was delivered", text)
        runtime.stop_vm.assert_called_once_with(timeout=5.0)

        code, text, runtime = self._run_stop({"was_running": False, "forced": False, "timeout_seconds": 30.0})
        self.assertEqual(code, 0)
        self.assertIn("was not running", text)
        runtime.stop_vm.assert_called_once_with(timeout=None)


class ServeCliTests(unittest.TestCase):
    def test_non_local_bind_is_refused_without_allow_remote(self):
        for argv in (
            ["serve", "--host", "0.0.0.0", "--no-browser"],
            ["serve", "--host", "::", "--no-browser"],
            ["serve", "--host", "192.168.1.50", "--no-browser"],
        ):
            with self.subTest(argv=argv):
                out, err = io.StringIO(), io.StringIO()
                with mock.patch.object(cli, "AppContext") as context, redirect_stdout(out), redirect_stderr(err):
                    code = cli.main(argv)
                self.assertEqual(code, 1)
                self.assertIn("--allow-remote", err.getvalue())
                context.assert_not_called()
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, {"MACRUNNER_HOST": "0.0.0.0"}), mock.patch.object(cli, "AppContext") as context, redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["serve", "--no-browser"])
        self.assertEqual(code, 1)
        self.assertIn("--allow-remote", err.getvalue())
        context.assert_not_called()

    def test_cmd_serve_prints_access_url_and_saves_running_state(self):
        seen = {}

        def serve_forever(*_args, **_kwargs):
            seen["state"] = json.loads((Path(seen["home"]) / "server_state.json").read_text(encoding="utf-8"))
            raise KeyboardInterrupt()

        with tempfile.TemporaryDirectory() as tmp:
            seen["home"] = tmp
            args = SimpleNamespace(host="127.0.0.1", port=3847, no_browser=True, allow_remote=False)
            httpd = mock.Mock()
            httpd.access_key = "run-key"
            httpd.serve_forever.side_effect = serve_forever
            out = io.StringIO()
            with mock.patch.dict(os.environ, {"MACRUNNER_HOME": tmp}), mock.patch.object(
                cli, "make_server", return_value=httpd
            ) as make, mock.patch("signal.signal"), redirect_stdout(out):
                code = cli.cmd_serve(args)
            self.assertEqual(code, 0)
            self.assertIn("http://127.0.0.1:3847/?key=run-key", out.getvalue())
            make.assert_called_once()
            self.assertFalse(make.call_args.kwargs["allow_remote"])
            httpd.server_close.assert_called_once()
            self.assertEqual(seen["state"]["access_key"], "run-key")
            self.assertEqual(seen["state"]["url"], "http://127.0.0.1:3847/")
            self.assertFalse((Path(tmp) / "server_state.json").exists())

    def test_cmd_serve_passes_remote_opt_in_and_prints_notice(self):
        with tempfile.TemporaryDirectory() as tmp:
            args = SimpleNamespace(host="0.0.0.0", port=3847, no_browser=True, allow_remote=True)
            httpd = mock.Mock()
            httpd.access_key = "run-key"
            httpd.serve_forever.side_effect = KeyboardInterrupt()
            out = io.StringIO()
            with mock.patch.dict(os.environ, {"MACRUNNER_HOME": tmp}), mock.patch.object(
                cli, "make_server", return_value=httpd
            ) as make, mock.patch("signal.signal"), redirect_stdout(out):
                code = cli.cmd_serve(args)
            self.assertEqual(code, 0)
            self.assertTrue(make.call_args.kwargs["allow_remote"])
            self.assertIn("Network access is enabled", out.getvalue())
            self.assertIn("http://127.0.0.1:3847/?key=run-key", out.getvalue())

    def _serve_args(self):
        return SimpleNamespace(host="127.0.0.1", port=3847, no_browser=True, allow_remote=False)

    def _serve_httpd(self):
        httpd = mock.Mock()
        httpd.access_key = "run-key"
        httpd.serve_forever.side_effect = KeyboardInterrupt()
        return httpd

    def test_cmd_serve_auto_starts_vm_when_enabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            ConfigStore(Path(tmp)).update({"runtime": {"auto_start_vm": True}})
            httpd = self._serve_httpd()
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, {"MACRUNNER_HOME": tmp}), mock.patch.object(
                cli, "make_server", return_value=httpd
            ), mock.patch("signal.signal"), mock.patch.object(
                RuntimeManager, "start_vm", return_value={"already_running": False}
            ) as start_vm, mock.patch.object(QemuManager, "status", return_value={"running": False}), redirect_stdout(out), redirect_stderr(err):
                code = cli.cmd_serve(self._serve_args())
            self.assertEqual(code, 0)
            start_vm.assert_called_once_with()
            self.assertIn("Started the macOS VM automatically.", out.getvalue())
            self.assertEqual(err.getvalue(), "")

    def test_cmd_serve_auto_start_handles_running_failure_and_remote_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            ConfigStore(Path(tmp)).update({"runtime": {"auto_start_vm": True}})
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, {"MACRUNNER_HOME": tmp}), mock.patch.object(
                cli, "make_server", return_value=self._serve_httpd()
            ), mock.patch("signal.signal"), mock.patch.object(
                RuntimeManager, "start_vm", return_value={"already_running": True}
            ) as start_vm, mock.patch.object(QemuManager, "status", return_value={"running": False}), redirect_stdout(out), redirect_stderr(err):
                code = cli.cmd_serve(self._serve_args())
            self.assertEqual(code, 0)
            start_vm.assert_called_once_with()
            self.assertNotIn("Started the macOS VM automatically.", out.getvalue())
            self.assertEqual(err.getvalue(), "")

            out, err = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, {"MACRUNNER_HOME": tmp}), mock.patch.object(
                cli, "make_server", return_value=self._serve_httpd()
            ), mock.patch("signal.signal"), mock.patch.object(
                RuntimeManager, "start_vm", side_effect=AppError("The macOS disk was not found.", code="disk_missing")
            ) as start_vm, mock.patch.object(QemuManager, "status", return_value={"running": False}), redirect_stdout(out), redirect_stderr(err):
                code = cli.cmd_serve(self._serve_args())
            self.assertEqual(code, 0)
            start_vm.assert_called_once_with()
            self.assertIn("could not start the macOS VM automatically", err.getvalue())
            self.assertIn("The macOS disk was not found.", err.getvalue())
            self.assertIn("http://127.0.0.1:3847/?key=run-key", out.getvalue())

        with tempfile.TemporaryDirectory() as tmp:
            ConfigStore(Path(tmp)).update({"runtime": {"mode": "remote", "auto_start_vm": True}})
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, {"MACRUNNER_HOME": tmp}), mock.patch.object(
                cli, "make_server", return_value=self._serve_httpd()
            ), mock.patch("signal.signal"), mock.patch.object(RuntimeManager, "start_vm") as start_vm, redirect_stdout(out), redirect_stderr(err):
                code = cli.cmd_serve(self._serve_args())
            self.assertEqual(code, 0)
            start_vm.assert_not_called()

    def test_cmd_serve_stops_vm_on_exit_when_enabled(self):
        stop_result = {"was_running": True, "shutdown": "clean", "forced": False}
        for runtime_config, running, stop_result_value, expected in (
            ({"stop_vm_on_exit": True}, True, stop_result, ("Stopping the macOS VM before MacRunner exits", "shut down cleanly")),
            ({"stop_vm_on_exit": True}, False, stop_result, ()),
            ({"stop_vm_on_exit": True}, True, {"was_running": True, "shutdown": "forced", "forced": True}, ("forced the VM to stop",)),
        ):
            with self.subTest(runtime_config=runtime_config, running=running, stop_result=stop_result_value):
                with tempfile.TemporaryDirectory() as tmp:
                    ConfigStore(Path(tmp)).update({"runtime": runtime_config})
                    httpd = self._serve_httpd()
                    out, err = io.StringIO(), io.StringIO()
                    with mock.patch.dict(os.environ, {"MACRUNNER_HOME": tmp}), mock.patch.object(
                        cli, "make_server", return_value=httpd
                    ), mock.patch("signal.signal"), mock.patch.object(QemuManager, "status", return_value={"running": running}), mock.patch.object(
                        RuntimeManager, "stop_vm", return_value=stop_result_value
                    ) as stop_vm, redirect_stdout(out), redirect_stderr(err):
                        code = cli.cmd_serve(self._serve_args())
                    self.assertEqual(code, 0)
                    httpd.server_close.assert_called_once()
                    self.assertFalse((Path(tmp) / "server_state.json").exists())
                    if running:
                        stop_vm.assert_called_once_with()
                    else:
                        stop_vm.assert_not_called()
                    for text in expected:
                        self.assertIn(text, out.getvalue())
                    self.assertEqual(err.getvalue(), "")

    def test_cmd_serve_stop_on_exit_honors_off_remote_and_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            ConfigStore(Path(tmp)).update({"runtime": {"stop_vm_on_exit": True}})
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, {"MACRUNNER_HOME": tmp}), mock.patch.object(
                cli, "make_server", return_value=self._serve_httpd()
            ), mock.patch("signal.signal"), mock.patch.object(QemuManager, "status", return_value={"running": True}), mock.patch.object(
                RuntimeManager, "stop_vm", side_effect=AppError("A VM disk backup is running.", code="vm_busy")
            ) as stop_vm, redirect_stdout(out), redirect_stderr(err):
                code = cli.cmd_serve(self._serve_args())
            self.assertEqual(code, 0)
            stop_vm.assert_called_once_with()
            self.assertIn("could not stop the macOS VM on exit", err.getvalue())
            self.assertIn("A VM disk backup is running.", err.getvalue())
            self.assertFalse((Path(tmp) / "server_state.json").exists())

        with tempfile.TemporaryDirectory() as tmp:
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, {"MACRUNNER_HOME": tmp}), mock.patch.object(
                cli, "make_server", return_value=self._serve_httpd()
            ), mock.patch("signal.signal"), mock.patch.object(QemuManager, "status", return_value={"running": True}), mock.patch.object(
                RuntimeManager, "stop_vm"
            ) as stop_vm, redirect_stdout(out), redirect_stderr(err):
                code = cli.cmd_serve(self._serve_args())
            self.assertEqual(code, 0)
            stop_vm.assert_not_called()
            self.assertNotIn("Stopping the macOS VM before MacRunner exits", out.getvalue())

        with tempfile.TemporaryDirectory() as tmp:
            ConfigStore(Path(tmp)).update({"runtime": {"mode": "remote", "stop_vm_on_exit": True}})
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, {"MACRUNNER_HOME": tmp}), mock.patch.object(
                cli, "make_server", return_value=self._serve_httpd()
            ), mock.patch("signal.signal"), mock.patch.object(QemuManager, "status", return_value={"running": True}), mock.patch.object(
                RuntimeManager, "stop_vm"
            ) as stop_vm, redirect_stdout(out), redirect_stderr(err):
                code = cli.cmd_serve(self._serve_args())
            self.assertEqual(code, 0)
            stop_vm.assert_not_called()

    def test_cmd_serve_tray_flag_starts_tray_without_browser_and_wires_callbacks(self):
        with tempfile.TemporaryDirectory() as tmp:
            httpd = self._serve_httpd()
            out, err = io.StringIO(), io.StringIO()
            trays: list[FakeTray] = []

            def make_tray(**kwargs):
                tray = FakeTray(**kwargs)
                trays.append(tray)
                return tray

            args = SimpleNamespace(host="127.0.0.1", port=3847, no_browser=False, allow_remote=False, tray=True)
            with mock.patch.dict(os.environ, {"MACRUNNER_HOME": tmp}), mock.patch.object(
                cli, "make_server", return_value=httpd
            ), mock.patch.object(cli, "tray_supported", return_value=True), mock.patch.object(
                cli, "tray_icon_path", return_value=Path("favicon.ico")
            ), mock.patch.object(cli, "create_tray", side_effect=make_tray), mock.patch.object(cli, "_open_browser"
            ) as browser, mock.patch.object(cli.threading, "Timer") as timer, mock.patch("signal.signal"), redirect_stdout(out), redirect_stderr(err):
                code = cli.cmd_serve(args)
                self.assertEqual(len(trays), 1)
                trays[0].on_open()
                browser.assert_called_once_with("http://127.0.0.1:3847/?key=run-key")
                trays[0].on_exit()
                deadline = time.monotonic() + 2.0
                while time.monotonic() < deadline and not httpd.shutdown.called:
                    time.sleep(0.01)
            self.assertEqual(code, 0)
            self.assertEqual(err.getvalue(), "")
            self.assertIn("in the tray", out.getvalue())
            tray = trays[0]
            self.assertEqual(tray.started, 1)
            self.assertGreaterEqual(tray.stopped, 1)
            self.assertEqual(tray.icon_path, Path("favicon.ico"))
            self.assertIn("MacRunner", tray.tooltip)
            self.assertEqual(tray.badges, [0])
            timer.assert_not_called()
            browser.assert_called_once_with("http://127.0.0.1:3847/?key=run-key")
            self.assertTrue(httpd.shutdown.called)
            httpd.server_close.assert_called_once()
            self.assertFalse((Path(tmp) / "server_state.json").exists())

    def test_cmd_serve_sign_in_setting_repairs_registry_starts_vm_and_tray(self):
        with tempfile.TemporaryDirectory() as tmp:
            ConfigStore(Path(tmp)).update({"runtime": {"start_at_sign_in": True, "auto_start_vm": True}})
            registry = FakeStartupRegistry()
            httpd = self._serve_httpd()
            out, err = io.StringIO(), io.StringIO()
            trays: list[FakeTray] = []

            def make_tray(**kwargs):
                tray = FakeTray(**kwargs)
                trays.append(tray)
                return tray

            args = SimpleNamespace(host="127.0.0.1", port=3847, no_browser=True, allow_remote=False, tray=True)
            with mock.patch.dict(os.environ, {"MACRUNNER_HOME": tmp}), mock.patch.object(
                cli, "make_server", return_value=httpd
            ), mock.patch("macrunner.startup.default_registry", return_value=registry), mock.patch.object(
                cli, "tray_supported", return_value=True
            ), mock.patch.object(cli, "create_tray", side_effect=make_tray), mock.patch.object(
                cli, "_open_browser"
            ) as browser, mock.patch.object(cli.threading, "Timer") as timer, mock.patch.object(
                RuntimeManager, "start_vm", return_value={"already_running": False}
            ) as start_vm, mock.patch.object(QemuManager, "status", return_value={"running": False}), mock.patch("signal.signal"), redirect_stdout(out), redirect_stderr(err):
                code = cli.cmd_serve(args)
            self.assertEqual(code, 0)
            self.assertEqual(err.getvalue(), "")
            self.assertIsNotNone(registry.value)
            self.assertIn("serve --tray --no-browser", registry.value)
            self.assertIn("python", registry.value.lower())
            start_vm.assert_called_once_with()
            self.assertIn("Started the macOS VM automatically.", out.getvalue())
            self.assertEqual(len(trays), 1)
            self.assertEqual(trays[0].started, 1)
            self.assertGreaterEqual(trays[0].stopped, 1)
            timer.assert_not_called()
            browser.assert_not_called()

    def test_cmd_serve_with_sign_in_setting_still_opens_browser_and_tray(self):
        with tempfile.TemporaryDirectory() as tmp:
            ConfigStore(Path(tmp)).update({"runtime": {"start_at_sign_in": True}})
            registry = FakeStartupRegistry()
            httpd = self._serve_httpd()
            out, err = io.StringIO(), io.StringIO()
            trays: list[FakeTray] = []

            def make_tray(**kwargs):
                tray = FakeTray(**kwargs)
                trays.append(tray)
                return tray

            args = SimpleNamespace(host="127.0.0.1", port=3847, no_browser=False, allow_remote=False, tray=False)
            with mock.patch.dict(os.environ, {"MACRUNNER_HOME": tmp}), mock.patch.object(
                cli, "make_server", return_value=httpd
            ), mock.patch("macrunner.startup.default_registry", return_value=registry), mock.patch.object(
                cli, "tray_supported", return_value=True
            ), mock.patch.object(cli, "create_tray", side_effect=make_tray), mock.patch.object(
                cli, "_open_browser"
            ) as browser, mock.patch.object(cli.threading, "Timer") as timer, mock.patch("signal.signal"), redirect_stdout(out), redirect_stderr(err):
                code = cli.cmd_serve(args)
            self.assertEqual(code, 0)
            self.assertEqual(err.getvalue(), "")
            timer.assert_called_once_with(0.5, browser, args=("http://127.0.0.1:3847/?key=run-key",))
            timer.return_value.start.assert_called_once_with()
            self.assertEqual(len(trays), 1)
            self.assertEqual(trays[0].started, 1)
            self.assertIsNotNone(registry.value)

    def test_cmd_serve_settings_sync_updates_tray_while_running(self):
        with tempfile.TemporaryDirectory() as tmp:
            httpd = self._serve_httpd()
            out, err = io.StringIO(), io.StringIO()
            trays: list[FakeTray] = []
            captured: dict[str, object] = {}

            def make_tray(**kwargs):
                tray = FakeTray(**kwargs)
                trays.append(tray)
                return tray

            def make_server(*_args, app_context=None, **_kwargs):
                captured["context"] = app_context
                return httpd

            def serve_and_change_settings(*_args, **_kwargs):
                context = captured["context"]
                self.assertIsNotNone(context.tray_sync)
                self.assertEqual(len(trays), 0)
                context.tray_sync(True)
                self.assertEqual(len(trays), 1)
                self.assertEqual(trays[0].started, 1)
                context.tray_sync(True)
                self.assertEqual(len(trays), 1)
                context.tray_sync(False)
                self.assertEqual(trays[0].stopped, 1)
                context.tray_sync(True)
                self.assertEqual(len(trays), 2)
                self.assertEqual(trays[1].started, 1)
                raise KeyboardInterrupt()

            httpd.serve_forever.side_effect = serve_and_change_settings
            args = SimpleNamespace(host="127.0.0.1", port=3847, no_browser=True, allow_remote=False, tray=False)
            with mock.patch.dict(os.environ, {"MACRUNNER_HOME": tmp}), mock.patch.object(
                cli, "make_server", side_effect=make_server
            ), mock.patch.object(cli, "tray_supported", return_value=True), mock.patch.object(
                cli, "tray_icon_path", return_value=None
            ), mock.patch.object(cli, "create_tray", side_effect=make_tray), mock.patch.object(
                cli, "_open_browser"
            ) as browser, mock.patch("signal.signal"), redirect_stdout(out), redirect_stderr(err):
                code = cli.cmd_serve(args)
            self.assertEqual(code, 0)
            self.assertEqual(err.getvalue(), "")
            self.assertEqual(len(trays), 2)
            self.assertEqual(trays[0].started, 1)
            self.assertEqual(trays[0].stopped, 1)
            self.assertEqual(trays[1].started, 1)
            self.assertGreaterEqual(trays[1].stopped, 1)
            browser.assert_not_called()
            httpd.server_close.assert_called_once()

    def test_cmd_serve_auto_tray_failure_warns_but_keeps_serving(self):
        with tempfile.TemporaryDirectory() as tmp:
            ConfigStore(Path(tmp)).update({"runtime": {"start_at_sign_in": True}})
            registry = FakeStartupRegistry()
            httpd = self._serve_httpd()
            out, err = io.StringIO(), io.StringIO()
            args = SimpleNamespace(host="127.0.0.1", port=3847, no_browser=True, allow_remote=False, tray=False)
            with mock.patch.dict(os.environ, {"MACRUNNER_HOME": tmp}), mock.patch.object(
                cli, "make_server", return_value=httpd
            ), mock.patch("macrunner.startup.default_registry", return_value=registry), mock.patch.object(
                cli, "tray_supported", return_value=True
            ), mock.patch.object(
                cli, "create_tray", side_effect=AppError("no tray on this desktop", code="tray_failed")
            ), mock.patch("signal.signal"), redirect_stdout(out), redirect_stderr(err):
                code = cli.cmd_serve(args)
            self.assertEqual(code, 0)
            self.assertIn("Warning: no tray on this desktop", err.getvalue())
            self.assertIn("http://127.0.0.1:3847/?key=run-key", out.getvalue())
            httpd.server_close.assert_called_once()

    def test_cmd_serve_sign_in_registry_error_warns_but_starts(self):
        with tempfile.TemporaryDirectory() as tmp:
            ConfigStore(Path(tmp)).update({"runtime": {"start_at_sign_in": True}})
            registry = FakeStartupRegistry(write_error=OSError("access denied"))
            httpd = self._serve_httpd()
            out, err = io.StringIO(), io.StringIO()
            args = SimpleNamespace(host="127.0.0.1", port=3847, no_browser=True, allow_remote=False)
            with mock.patch.dict(os.environ, {"MACRUNNER_HOME": tmp}), mock.patch.object(
                cli, "make_server", return_value=httpd
            ), mock.patch("macrunner.startup.default_registry", return_value=registry), mock.patch.object(
                cli, "tray_supported", return_value=False
            ), mock.patch("signal.signal"), redirect_stdout(out), redirect_stderr(err):
                code = cli.cmd_serve(args)
            self.assertEqual(code, 0)
            self.assertIn("Warning: MacRunner could not update the Windows sign-in list", err.getvalue())
            self.assertIn("access denied", err.getvalue())
            self.assertIn("http://127.0.0.1:3847/?key=run-key", out.getvalue())

    def test_cmd_serve_tray_flag_needs_windows_and_cleans_up_on_start_failure(self):
        args = SimpleNamespace(host="127.0.0.1", port=3847, no_browser=False, allow_remote=False, tray=True)
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"MACRUNNER_HOME": tmp}), mock.patch.object(
            cli, "tray_supported", return_value=False
        ), mock.patch.object(cli, "make_server") as make:
            with self.assertRaises(AppError) as ctx:
                cli.cmd_serve(args)
            self.assertEqual(ctx.exception.code, "tray_unsupported")
            make.assert_not_called()

        with tempfile.TemporaryDirectory() as tmp:
            httpd = self._serve_httpd()
            failing = FakeTray(on_open=lambda: None, on_exit=lambda: None, start_error=AppError("tray start failed", code="tray_failed"))
            with mock.patch.dict(os.environ, {"MACRUNNER_HOME": tmp}), mock.patch.object(
                cli, "make_server", return_value=httpd
            ), mock.patch.object(cli, "tray_supported", return_value=True), mock.patch.object(
                cli, "create_tray", return_value=failing
            ), mock.patch("signal.signal"), redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                with self.assertRaises(AppError) as ctx:
                    cli.cmd_serve(args)
            self.assertEqual(ctx.exception.code, "tray_failed")
            httpd.server_close.assert_called_once()
            self.assertFalse((Path(tmp) / "server_state.json").exists())

    def test_cmd_serve_reuses_existing_server_with_access_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "server_state.json"
            state_path.write_text(
                json.dumps(
                    {
                        "pid": os.getpid(),
                        "port": 3847,
                        "host": "127.0.0.1",
                        "url": "http://127.0.0.1:3847/",
                        "access_key": "old-key",
                        "started_at": "2026-01-01T00:00:00Z",
                    }
                ),
                encoding="utf-8",
            )
            args = SimpleNamespace(host="127.0.0.1", port=3847, no_browser=False, allow_remote=False)
            out = io.StringIO()
            with mock.patch.dict(os.environ, {"MACRUNNER_HOME": tmp}), mock.patch.object(
                cli, "_is_pid_alive", return_value=True
            ), mock.patch.object(cli, "_check_existing_server", return_value=True) as probe, mock.patch.object(
                cli, "_open_browser"
            ) as browser, mock.patch.object(cli, "make_server") as make, redirect_stdout(out):
                code = cli.cmd_serve(args)
            self.assertEqual(code, 0)
            self.assertIn("http://127.0.0.1:3847/?key=old-key", out.getvalue())
            probe.assert_called_once_with(3847, "old-key", "http://127.0.0.1:3847/")
            browser.assert_called_once_with("http://127.0.0.1:3847/?key=old-key")
            make.assert_not_called()

    def test_cmd_serve_port_in_use_reuses_existing_server_with_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            state_path = Path(tmp) / "server_state.json"
            state_path.write_text(
                json.dumps(
                    {
                        "pid": 999999,
                        "port": 3847,
                        "host": "127.0.0.1",
                        "url": "http://127.0.0.1:3847/",
                        "access_key": "run-key",
                        "started_at": "2026-01-01T00:00:00Z",
                    }
                ),
                encoding="utf-8",
            )
            args = SimpleNamespace(host="127.0.0.1", port=3847, no_browser=True, allow_remote=False)
            out = io.StringIO()
            error = OSError(98, "address already in use")
            with mock.patch.dict(os.environ, {"MACRUNNER_HOME": tmp}), mock.patch.object(
                cli, "_is_pid_alive", return_value=False
            ), mock.patch.object(cli, "make_server", side_effect=error), mock.patch.object(
                cli, "_check_existing_server", return_value=True
            ) as probe, mock.patch.object(cli, "_open_browser") as browser, redirect_stdout(out):
                code = cli.cmd_serve(args)
            self.assertEqual(code, 0)
            self.assertIn("http://127.0.0.1:3847/?key=run-key", out.getvalue())
            probe.assert_called_once_with(3847, "run-key", "http://127.0.0.1:3847/")
            browser.assert_not_called()

    def test_existing_server_link_uses_state_url(self):
        with mock.patch.object(cli, "_check_existing_server", return_value=True) as probe:
            url = cli._existing_server_link(
                {"url": "http://127.0.0.2:3847/", "access_key": "abc"}, "127.0.0.1", 3847
            )
        self.assertEqual(url, "http://127.0.0.2:3847/?key=abc")
        probe.assert_called_once_with(3847, "abc", "http://127.0.0.2:3847/")

    def test_browser_url_formats_ipv6_and_encodes_access_key(self):
        self.assertEqual(cli._base_browser_url("::1", 3000), "http://[::1]:3000/")
        self.assertEqual(cli._base_browser_url("::", 3000), "http://[::1]:3000/")
        self.assertEqual(cli._base_browser_url("0.0.0.0", 3000), "http://127.0.0.1:3000/")
        self.assertEqual(
            cli._url_with_access_key("http://127.0.0.1:3000/", "a b&c"),
            "http://127.0.0.1:3000/?key=a%20b%26c",
        )


class CliParserTests(unittest.TestCase):
    def test_serve_remote_binding_parses_flags(self):
        parser = build_parser()
        with mock.patch.dict(os.environ, {"MACRUNNER_HOST": "127.0.0.1"}):
            args = parser.parse_args(["serve"])
        self.assertEqual(args.host, "127.0.0.1")
        self.assertFalse(args.allow_remote)
        self.assertFalse(args.no_browser)
        self.assertFalse(args.tray)
        args = parser.parse_args(["serve", "--host", "0.0.0.0", "--allow-remote", "--port", "3001", "--no-browser"])
        self.assertEqual((args.host, args.allow_remote, args.port, args.no_browser), ("0.0.0.0", True, 3001, True))
        self.assertFalse(args.tray)
        tray_args = parser.parse_args(["serve", "--tray", "--no-browser"])
        self.assertTrue(tray_args.tray)
        self.assertTrue(tray_args.no_browser)

    def test_new_commands_parse(self):
        parser = build_parser()
        args = parser.parse_args(["vm", "backup", "list", "--json"])
        self.assertEqual((args.vm_command, args.backup_command, args.json), ("backup", "list", True))
        args = parser.parse_args(["vm", "backup", "create", "--label", "Before update"])
        self.assertEqual((args.vm_command, args.backup_command, args.label), ("backup", "create", "Before update"))
        args = parser.parse_args(["vm", "backup", "restore", "20260101-000000-abcdef"])
        self.assertEqual((args.backup_command, args.id), ("restore", "20260101-000000-abcdef"))
        args = parser.parse_args(["vm", "backup", "remove", "20260101-000000-abcdef"])
        self.assertEqual((args.backup_command, args.id), ("remove", "20260101-000000-abcdef"))
        args = parser.parse_args(["runtime", "ssh-key", "--json"])
        self.assertEqual((args.runtime_command, args.json), ("ssh-key", True))
        args = parser.parse_args(["vm", "stop"])
        self.assertEqual((args.vm_command, args.timeout), ("stop", None))
        args = parser.parse_args(["vm", "stop", "--timeout", "12.5"])
        self.assertEqual((args.vm_command, args.timeout), ("stop", 12.5))
        for bad in ("-1", "301", "soon"):
            with self.subTest(bad=bad):
                with redirect_stderr(io.StringIO()):
                    with self.assertRaises(SystemExit) as ctx:
                        parser.parse_args(["vm", "stop", "--timeout", bad])
                self.assertEqual(ctx.exception.code, 2)
        args = parser.parse_args(["diagnostics"])
        self.assertEqual(args.func.__name__, "cmd_diagnostics")


if __name__ == "__main__":
    unittest.main()
