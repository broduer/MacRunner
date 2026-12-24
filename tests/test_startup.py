"""Tests for the Windows sign-in startup entry and tray helpers."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

from macrunner import startup, tray
from macrunner.util import AppError

try:
    from .fake_startup import FakeStartupRegistry
except ImportError:  # unittest discover -s tests
    from fake_startup import FakeStartupRegistry


class StartupCommandTests(unittest.TestCase):
    def test_command_uses_pythonw_and_the_installed_cli_helper(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Mac Runner"
            (root / "bin").mkdir(parents=True)
            helper = root / "bin" / "macrunner_cli.py"
            helper.write_text("", encoding="utf-8")
            python = root / "python.exe"
            pythonw = root / "pythonw.exe"
            python.write_bytes(b"")
            pythonw.write_bytes(b"")

            command = startup.build_tray_command(install_dir=root, executable=python)

        expected = subprocess.list2cmdline(
            [str(pythonw), str(helper), "serve", "--tray", "--no-browser"]
        )
        self.assertEqual(command, expected)
        self.assertIn(f'"{pythonw}"', command)
        self.assertTrue(command.endswith(' serve --tray --no-browser'))
        self.assertNotIn('"python.exe"', command)

    def test_command_prefers_an_updated_launcher_and_skips_an_old_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "Mac Runner"
            (root / "bin").mkdir(parents=True)
            helper = root / "bin" / "macrunner_cli.py"
            helper.write_text("", encoding="utf-8")
            launcher = root / "MacRunner.pyw"
            python = root / "python.exe"
            pythonw = root / "pythonw.exe"
            python.write_bytes(b"")
            pythonw.write_bytes(b"")

            launcher.write_text('code = main(["serve"])\n', encoding="utf-8")
            old_command = startup.build_tray_command(install_dir=root, executable=python)
            self.assertEqual(
                old_command,
                subprocess.list2cmdline([str(pythonw), str(helper), "serve", "--tray", "--no-browser"]),
            )

            launcher.write_text('code = main(sys.argv[1:] or ["serve"])\n', encoding="utf-8")
            new_command = startup.build_tray_command(install_dir=root, executable=python)
            self.assertEqual(
                new_command,
                subprocess.list2cmdline([str(pythonw), str(launcher), "serve", "--tray", "--no-browser"]),
            )

    def test_command_falls_back_to_the_module_and_keeps_python_exe_without_pythonw(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "no helper"
            root.mkdir()
            python = root / "python.exe"
            python.write_bytes(b"")

            command = startup.build_tray_command(install_dir=root, executable=python)

        expected = subprocess.list2cmdline(
            [str(python), "-m", "macrunner", "serve", "--tray", "--no-browser"]
        )
        self.assertEqual(command, expected)
        self.assertIn("-m macrunner serve --tray --no-browser", command)


class StartupStatusTests(unittest.TestCase):
    def test_status_does_not_touch_an_unsupported_registry(self):
        registry = FakeStartupRegistry(supported=False)
        status = startup.startup_status(registry)
        self.assertFalse(status["supported"])
        self.assertFalse(status["registered"])
        self.assertEqual(status["error"], "")
        self.assertEqual(registry.calls, [])

        with self.assertRaises(AppError) as ctx:
            startup.sync_start_at_sign_in(True, registry=registry)
        self.assertEqual(ctx.exception.code, "startup_unsupported")
        self.assertEqual(ctx.exception.status, 400)
        self.assertEqual(registry.calls, [])

        tolerated = startup.sync_start_at_sign_in(True, registry=registry, strict=False)
        self.assertFalse(tolerated["supported"])
        self.assertEqual(tolerated["error"], "")
        disabled = startup.sync_start_at_sign_in(False, registry=registry)
        self.assertFalse(disabled["registered"])
        self.assertEqual(registry.calls, [])

    def test_sync_adds_repairs_and_removes_the_run_entry(self):
        registry = FakeStartupRegistry()
        expected = startup.build_tray_command()

        initial = startup.startup_status(registry)
        self.assertTrue(initial["supported"])
        self.assertFalse(initial["registered"])
        self.assertFalse(initial["matches"])

        added = startup.sync_start_at_sign_in(True, registry=registry)
        self.assertTrue(added["registered"])
        self.assertTrue(added["matches"])
        self.assertEqual(added["command"], expected)
        self.assertEqual(registry.value, expected)

        registry.value = '"C:\\Old\\MacRunner.pyw" --old'
        stale = startup.startup_status(registry)
        self.assertTrue(stale["registered"])
        self.assertFalse(stale["matches"])

        repaired = startup.sync_start_at_sign_in(True, registry=registry)
        self.assertTrue(repaired["registered"])
        self.assertTrue(repaired["matches"])
        self.assertEqual(registry.value, expected)

        removed = startup.sync_start_at_sign_in(False, registry=registry)
        self.assertFalse(removed["registered"])
        self.assertIsNone(registry.value)
        writes = [call for call in registry.calls if isinstance(call, tuple)]
        self.assertEqual(writes, [("write", expected), ("write", expected)])
        self.assertEqual(registry.calls.count("delete"), 1)

    def test_read_write_and_delete_errors_are_reported(self):
        read_failure = FakeStartupRegistry(read_error=OSError("access denied"))
        status = startup.startup_status(read_failure)
        self.assertFalse(status["registered"])
        self.assertIn("could not read the Windows sign-in list", status["error"])
        self.assertIn("access denied", status["error"])

        write_failure = FakeStartupRegistry(write_error=OSError("access denied"))
        with self.assertRaises(AppError) as ctx:
            startup.sync_start_at_sign_in(True, registry=write_failure)
        self.assertEqual(ctx.exception.code, "startup_failed")
        self.assertEqual(ctx.exception.status, 500)
        self.assertIn("could not update the Windows sign-in list", ctx.exception.message)

        tolerated = startup.sync_start_at_sign_in(True, registry=write_failure, strict=False)
        self.assertTrue(tolerated["error"])
        self.assertIn("access denied", tolerated["error"])

        delete_failure = FakeStartupRegistry(value="old", delete_error=OSError("locked"))
        with self.assertRaises(AppError) as ctx:
            startup.sync_start_at_sign_in(False, registry=delete_failure)
        self.assertEqual(ctx.exception.code, "startup_failed")

    def test_windows_registry_support_matches_the_platform(self):
        self.assertEqual(startup.WindowsRunRegistry().supported(), os.name == "nt")


class TrayHelperTests(unittest.TestCase):
    def test_actions_dispatch_open_and_exit(self):
        calls: list[str] = []
        actions = tray.TrayActions(lambda: calls.append("open"), lambda: calls.append("exit"))
        self.assertFalse(actions.dispatch(99))
        self.assertEqual(calls, [])
        self.assertTrue(actions.dispatch(actions.OPEN))
        self.assertTrue(actions.dispatch(actions.EXIT))
        self.assertEqual(calls, ["open", "exit"])
        self.assertEqual((tray.TrayActions.OPEN, tray.TrayActions.EXIT), (1, 2))

        queued: list = []
        async_actions = tray.TrayActions(
            lambda: calls.append("async open"),
            lambda: calls.append("async exit"),
            spawn=queued.append,
        )
        self.assertTrue(async_actions.dispatch(async_actions.OPEN))
        self.assertTrue(async_actions.dispatch(async_actions.EXIT))
        self.assertEqual(len(queued), 2)
        self.assertEqual(calls, ["open", "exit"])
        for callback in queued:
            callback()
        self.assertEqual(calls, ["open", "exit", "async open", "async exit"])

    def test_click_debounce_opens_once_for_a_double_click(self):
        gate = tray.TrayClickDebounce(0.6)
        self.assertTrue(gate.should_open(10.0))
        self.assertFalse(gate.should_open(10.1))
        self.assertFalse(gate.should_open(10.59))
        self.assertTrue(gate.should_open(10.7))
        self.assertTrue(gate.should_open(20.0))

    def test_controller_starts_stops_and_follows_the_setting(self):
        created: list = []

        class FakeTrayIcon:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
                self.started = 0
                self.stopped = 0

            def start(self):
                self.started += 1

            def stop(self):
                self.stopped += 1

        def factory(**kwargs):
            icon = FakeTrayIcon(**kwargs)
            created.append(icon)
            return icon

        controller = tray.TrayController(
            on_open=lambda: None,
            on_exit=lambda: None,
            tooltip="MacRunner test",
            supported=True,
            factory=factory,
        )
        self.assertFalse(controller.sync(False))
        self.assertEqual(created, [])
        self.assertTrue(controller.sync(True))
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].started, 1)
        self.assertEqual(created[0].kwargs["tooltip"], "MacRunner test")
        self.assertTrue(controller.sync(True))
        self.assertEqual(len(created), 1)
        self.assertFalse(controller.sync(False))
        self.assertEqual(created[0].stopped, 1)
        self.assertFalse(controller.active)
        controller.stop()

    def test_controller_forced_mode_and_unsupported_mode(self):
        created: list = []

        class FakeTrayIcon:
            def __init__(self, **kwargs):
                self.started = 0
                self.stopped = 0

            def start(self):
                self.started += 1

            def stop(self):
                self.stopped += 1

        def factory(**_kwargs):
            icon = FakeTrayIcon()
            created.append(icon)
            return icon

        forced = tray.TrayController(
            on_open=lambda: None,
            on_exit=lambda: None,
            forced=True,
            supported=True,
            factory=factory,
        )
        self.assertTrue(forced.sync(False))
        self.assertTrue(forced.sync(False))
        self.assertEqual(len(created), 1)
        forced.stop()
        self.assertEqual(created[0].stopped, 1)

        unsupported = tray.TrayController(
            on_open=lambda: None,
            on_exit=lambda: None,
            supported=False,
            factory=factory,
        )
        self.assertFalse(unsupported.sync(True))
        self.assertEqual(len(created), 1)

    def test_controller_retries_after_a_start_failure(self):
        attempts = []

        class FakeTrayIcon:
            def __init__(self, **kwargs):
                self.started = 0
                self.stopped = 0

            def start(self):
                self.started += 1

            def stop(self):
                self.stopped += 1

        def factory(**_kwargs):
            attempts.append(1)
            if len(attempts) == 1:
                raise AppError("no tray on this desktop", code="tray_failed")
            return FakeTrayIcon()

        controller = tray.TrayController(
            on_open=lambda: None,
            on_exit=lambda: None,
            supported=True,
            factory=factory,
        )
        with self.assertRaises(AppError):
            controller.sync(True)
        self.assertFalse(controller.active)
        self.assertIn("no tray on this desktop", controller.error)
        self.assertTrue(controller.sync(True))
        self.assertTrue(controller.active)
        self.assertEqual(controller.error, "")
        self.assertEqual(len(attempts), 2)
        controller.stop()

    def test_tooltip_and_icon_path(self):
        self.assertEqual(tray.tray_tooltip(), "MacRunner")
        self.assertEqual(tray.tray_tooltip("x" * 200), "x" * 127)
        icon = tray.tray_icon_path()
        self.assertIsNotNone(icon)
        self.assertTrue(icon.is_file())
        self.assertEqual(icon.name, "favicon.ico")

    def test_stop_without_start_is_safe(self):
        stopped = tray.WindowsTray(on_open=lambda: None, on_exit=lambda: None)
        stopped.stop()

    @unittest.skipIf(os.name == "nt", "The tray is available on Windows.")
    def test_tray_is_rejected_outside_windows(self):
        self.assertFalse(tray.tray_supported())
        with self.assertRaises(AppError) as ctx:
            tray.create_tray(on_open=lambda: None, on_exit=lambda: None)
        self.assertEqual(ctx.exception.code, "tray_unsupported")
        self.assertIn("Windows only", ctx.exception.message)

        instance = tray.WindowsTray(on_open=lambda: None, on_exit=lambda: None)
        with self.assertRaises(AppError) as ctx:
            instance.start()
        self.assertEqual(ctx.exception.code, "tray_unsupported")


if __name__ == "__main__":
    unittest.main()
