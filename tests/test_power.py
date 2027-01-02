"""Tests for Windows sleep blocking and the VM power watcher."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from macrunner import power
from macrunner.power import PowerRequest


class FakeBackend:
    def __init__(self):
        self.acquire_calls = []
        self.release_calls = []
        self.handles = []
        self.fail_acquire = False
        self.acquire_none = False
        self.fail_release = False

    def acquire(self, reason):
        self.acquire_calls.append(reason)
        if self.fail_acquire:
            raise OSError("power API unavailable")
        if self.acquire_none:
            return None
        handle = object()
        self.handles.append(handle)
        return handle

    def release(self, handle):
        self.release_calls.append(handle)
        if self.fail_release:
            raise OSError("power API unavailable")


class PowerRequestTests(unittest.TestCase):
    def test_single_holder_acquires_and_releases_once(self):
        backend = FakeBackend()
        request = PowerRequest(backend)
        self.assertFalse(request.active)

        token = request.acquire(power.SETUP_REASON)
        self.assertTrue(request.active)
        self.assertEqual(backend.acquire_calls, [power.SETUP_REASON])
        self.assertEqual(backend.release_calls, [])

        request.release(token)
        self.assertFalse(request.active)
        self.assertEqual(backend.release_calls, [backend.handles[0]])

        request.release(token)
        request.release(999)
        self.assertEqual(len(backend.release_calls), 1)

    def test_multiple_holders_share_one_os_request(self):
        backend = FakeBackend()
        request = PowerRequest(backend)

        first = request.acquire(power.SETUP_REASON)
        second = request.acquire(power.BACKUP_REASON)
        self.assertEqual(backend.acquire_calls, [power.SETUP_REASON])
        self.assertEqual(backend.release_calls, [])

        request.release(first)
        self.assertTrue(request.active)
        self.assertEqual(backend.release_calls, [])

        request.release(second)
        self.assertFalse(request.active)
        self.assertEqual(backend.release_calls, [backend.handles[0]])

    def test_backend_failures_do_not_raise_and_retry_after_idle(self):
        backend = FakeBackend()
        request = PowerRequest(backend)

        backend.fail_acquire = True
        token = request.acquire(power.SETUP_REASON)
        self.assertTrue(request.active)
        self.assertEqual(backend.acquire_calls, [power.SETUP_REASON])
        request.release(token)
        self.assertFalse(request.active)
        self.assertEqual(backend.release_calls, [])

        backend.fail_acquire = False
        backend.acquire_none = True
        token = request.acquire(power.BACKUP_REASON)
        self.assertEqual(backend.acquire_calls, [power.SETUP_REASON, power.BACKUP_REASON])
        request.release(token)
        self.assertEqual(backend.release_calls, [])

        backend.acquire_none = False
        token = request.acquire(power.RESTORE_REASON)
        self.assertEqual(len(backend.acquire_calls), 3)
        self.assertTrue(request.active)
        backend.fail_release = True
        request.release(token)
        self.assertFalse(request.active)
        self.assertEqual(backend.release_calls, [backend.handles[0]])

    def test_context_manager_releases_on_exception(self):
        backend = FakeBackend()
        request = PowerRequest(backend)
        with mock.patch.object(power, "_DEFAULT_REQUEST", request):
            with self.assertRaises(RuntimeError):
                with power.keep_awake(power.BACKUP_REASON):
                    self.assertTrue(request.active)
                    self.assertEqual(backend.acquire_calls, [power.BACKUP_REASON])
                    raise RuntimeError("backup failed")
        self.assertFalse(request.active)
        self.assertEqual(backend.release_calls, [backend.handles[0]])

    def test_default_backend_matches_platform(self):
        with mock.patch.object(power, "is_windows", return_value=True):
            self.assertIsInstance(power._default_backend(), power._WindowsPowerBackend)
        with mock.patch.object(power, "is_windows", return_value=False):
            self.assertIsInstance(power._default_backend(), power._NoopBackend)

    @unittest.skipUnless(sys.platform == "win32", "Windows power API is Windows-only")
    def test_windows_backend_acquires_and_releases_request(self):
        backend = power._WindowsPowerBackend()
        handle = backend.acquire(power.VM_REASON)
        self.assertTrue(handle)
        try:
            self.assertNotEqual(handle, power._windows_api().invalid_handle)
        finally:
            backend.release(handle)


class WatchProcessTests(unittest.TestCase):
    def setUp(self):
        self._saved_watchers = list(power.WATCHERS)
        power.WATCHERS.clear()
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        power.WATCHERS[:] = self._saved_watchers
        self._tmp.cleanup()

    def test_watch_process_spawns_detached_helper(self):
        fake_proc = mock.Mock(pid=777)
        with mock.patch.object(power, "is_windows", return_value=True), mock.patch.object(
            power.subprocess, "Popen", return_value=fake_proc
        ) as popen:
            power.watch_process(4321, power.VM_REASON)
        popen.assert_called_once()
        args, kwargs = popen.call_args
        command = args[0]
        self.assertEqual(command[:5], [sys.executable, "-m", "macrunner.power", "--watch-pid", "4321"])
        self.assertEqual(command[5:], ["--reason", power.VM_REASON])
        self.assertTrue(kwargs["close_fds"])
        self.assertEqual(kwargs["stdin"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stdout"], subprocess.DEVNULL)
        self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
        root = str(Path(power.__file__).resolve().parent.parent)
        self.assertIn(root, kwargs["env"]["PYTHONPATH"])
        self.assertEqual(len(power.WATCHERS), 1)
        self.assertIs(power.WATCHERS[0], fake_proc)

    def test_watch_process_failures_and_invalid_input_are_ignored(self):
        with mock.patch.object(power, "is_windows", return_value=True), mock.patch.object(
            power.subprocess, "Popen", side_effect=OSError("python missing")
        ):
            power.watch_process(4321, power.VM_REASON)
        self.assertEqual(power.WATCHERS, [])

        with mock.patch.object(power.subprocess, "Popen") as popen:
            with mock.patch.object(power, "is_windows", return_value=False):
                power.watch_process(4321)
            with mock.patch.object(power, "is_windows", return_value=True):
                power.watch_process(0)
                power.watch_process(True)
        popen.assert_not_called()

    def test_watch_process_forever_holds_request_until_process_exits(self):
        backend = FakeBackend()
        fake_kernel = mock.Mock()
        order = []

        def fake_wait(handle, timeout):
            order.append((handle, timeout, list(backend.acquire_calls), list(backend.release_calls)))
            return 0

        fake_kernel.WaitForSingleObject.side_effect = fake_wait
        with mock.patch.object(power, "is_windows", return_value=True), mock.patch.object(
            power, "_open_process_for_wait", return_value=(fake_kernel, 99)
        ):
            code = power.watch_process_forever(4321, power.VM_REASON, backend=backend)
        self.assertEqual(code, 0)
        self.assertEqual(backend.acquire_calls, [power.VM_REASON])
        self.assertEqual(backend.release_calls, [backend.handles[0]])
        self.assertEqual(order, [(99, power.INFINITE, [power.VM_REASON], [])])
        fake_kernel.CloseHandle.assert_called_once_with(99)

    def test_watch_process_forever_cleans_up_on_errors(self):
        backend = FakeBackend()
        fake_kernel = mock.Mock()
        fake_kernel.WaitForSingleObject.side_effect = OSError("wait failed")
        with mock.patch.object(power, "is_windows", return_value=True), mock.patch.object(
            power, "_open_process_for_wait", return_value=(fake_kernel, 99)
        ):
            code = power.watch_process_forever(4321, power.VM_REASON, backend=backend)
        self.assertEqual(code, 1)
        self.assertEqual(backend.release_calls, [backend.handles[0]])
        fake_kernel.CloseHandle.assert_called_once_with(99)

        backend = FakeBackend()
        backend.fail_acquire = True
        fake_kernel = mock.Mock()
        with mock.patch.object(power, "is_windows", return_value=True), mock.patch.object(
            power, "_open_process_for_wait", return_value=(fake_kernel, 99)
        ):
            code = power.watch_process_forever(4321, power.VM_REASON, backend=backend)
        self.assertEqual(code, 1)
        self.assertEqual(backend.release_calls, [])
        fake_kernel.WaitForSingleObject.assert_not_called()
        fake_kernel.CloseHandle.assert_called_once_with(99)

    def test_watch_process_forever_exits_when_process_or_platform_is_missing(self):
        with mock.patch.object(power, "is_windows", return_value=True), mock.patch.object(
            power, "_open_process_for_wait", return_value=None
        ), mock.patch.object(power, "_default_backend") as factory:
            self.assertEqual(power.watch_process_forever(4321, power.VM_REASON), 1)
        factory.assert_not_called()

        with mock.patch.object(power, "is_windows", return_value=False), mock.patch.object(
            power, "_open_process_for_wait"
        ) as open_process:
            self.assertEqual(power.watch_process_forever(4321, power.VM_REASON), 0)
        open_process.assert_not_called()

    def test_ensure_process_watcher_is_idempotent_and_passes_lock_path(self):
        lock_path = self.root / "vm" / "power_watch.lock"
        held = power._try_lock_file(lock_path)
        self.assertIsNotNone(held)
        try:
            with mock.patch.object(power, "is_windows", return_value=True), mock.patch.object(
                power.subprocess, "Popen"
            ) as popen:
                self.assertTrue(power.ensure_process_watcher(4321, power.VM_REASON, lock_path=lock_path))
            popen.assert_not_called()
        finally:
            power._release_lock_file(held)

        fake_proc = mock.Mock(pid=778)
        with mock.patch.object(power, "is_windows", return_value=True), mock.patch.object(
            power.subprocess, "Popen", return_value=fake_proc
        ) as popen:
            self.assertTrue(power.ensure_process_watcher(4321, power.VM_REASON, lock_path=lock_path))
        popen.assert_called_once()
        command = popen.call_args.args[0]
        self.assertEqual(command[command.index("--lock-path") + 1], str(lock_path))

        with mock.patch.object(power, "is_windows", return_value=True), mock.patch.object(
            power.subprocess, "Popen", side_effect=OSError("python missing")
        ):
            self.assertFalse(power.ensure_process_watcher(4321, power.VM_REASON, lock_path=lock_path))

    def test_watch_process_forever_respects_and_releases_lock(self):
        lock_path = self.root / "vm" / "power_watch.lock"
        held = power._try_lock_file(lock_path)
        self.assertIsNotNone(held)
        backend = FakeBackend()
        try:
            with mock.patch.object(power, "is_windows", return_value=True), mock.patch.object(
                power, "_open_process_for_wait"
            ) as open_process:
                code = power.watch_process_forever(4321, power.VM_REASON, backend=backend, lock_path=lock_path)
            self.assertEqual(code, 0)
            open_process.assert_not_called()
            self.assertEqual(backend.acquire_calls, [])
        finally:
            power._release_lock_file(held)

        fake_kernel = mock.Mock()
        with mock.patch.object(power, "is_windows", return_value=True), mock.patch.object(
            power, "_open_process_for_wait", return_value=(fake_kernel, 99)
        ):
            code = power.watch_process_forever(4321, power.VM_REASON, backend=backend, lock_path=lock_path)
        self.assertEqual(code, 0)
        probe = power._try_lock_file(lock_path)
        self.assertIsNotNone(probe)
        power._release_lock_file(probe)

    def test_main_passes_pid_reason_and_lock_to_helper(self):
        with mock.patch.object(power, "watch_process_forever", return_value=7) as watch:
            self.assertEqual(
                power.main(["--watch-pid", "123", "--reason", "Test reason", "--lock-path", "test.lock"]), 7
            )
        watch.assert_called_once_with(123, "Test reason", lock_path="test.lock")
        with mock.patch.object(power, "watch_process_forever", return_value=0) as watch:
            self.assertEqual(power.main(["--watch-pid", "123"]), 0)
        watch.assert_called_once_with(123, "MacRunner is running a task", lock_path=None)
        self.assertEqual(power.main(["--watch-pid", "0"]), 2)


if __name__ == "__main__":
    unittest.main()
