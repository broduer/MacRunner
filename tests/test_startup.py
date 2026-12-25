"""Tests for the Windows sign-in startup entry and tray helpers."""

from __future__ import annotations

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

from macrunner import cli, startup, tray, traybadge
from macrunner.config import ConfigStore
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

    def test_tray_tooltip_mentions_the_failed_app_count_in_plain_words(self):
        self.assertEqual(
            tray.tray_tooltip("MacRunner - click to open", 1),
            "MacRunner - click to open - 1 failed app in the latest All apps run",
        )
        self.assertEqual(
            tray.tray_tooltip("MacRunner", 3),
            "MacRunner - 3 failed apps in the latest All apps run",
        )
        self.assertEqual(tray.tray_tooltip("MacRunner", 0), "MacRunner")
        self.assertEqual(tray.tray_tooltip("MacRunner", -2), "MacRunner")
        self.assertEqual(tray.tray_tooltip("MacRunner", "bad"), "MacRunner")
        self.assertEqual(tray.tray_failed_label(1), "1 failed app in the latest All apps run")
        self.assertEqual(tray.tray_failed_label(3), "3 failed apps in the latest All apps run")
        self.assertEqual(tray.tray_failed_label(0), "")
        long_tip = tray.tray_tooltip("x" * 200, 2)
        self.assertEqual(len(long_tip), 127)
        self.assertTrue(long_tip.endswith("- 2 failed apps in the latest All apps run"))

    def test_tray_badge_icon_draws_the_count_and_clears(self):
        self.assertIs(tray.tray_badge_ico_bytes, traybadge.tray_badge_ico_bytes)
        self.assertIs(tray.tray_badge_text, traybadge.tray_badge_text)
        icon_path = tray.tray_icon_path()
        self.assertIsNotNone(icon_path)
        base = icon_path.read_bytes()
        self.assertEqual(traybadge.tray_badge_ico_bytes(base, 0), base)
        one = traybadge.tray_badge_ico_bytes(base, 1)
        two = traybadge.tray_badge_ico_bytes(base, 2)
        self.assertNotEqual(one, base)
        self.assertNotEqual(one, two)
        self.assertTrue(one.startswith(b"\x00\x00\x01\x00\x01\x00"))
        width, height, rows = traybadge._decode_png_rgba(one[22:])
        self.assertEqual((width, height), (32, 32))
        pixels = {
            tuple(rows[y][x * 4 : x * 4 + 4])
            for y in range(height)
            for x in range(width)
        }
        self.assertIn((217, 74, 48, 255), pixels)
        self.assertIn((255, 255, 255, 255), pixels)
        self.assertEqual(traybadge.tray_badge_text(1), "1")
        self.assertEqual(traybadge.tray_badge_text(42), "42")
        self.assertEqual(traybadge.tray_badge_text(120), "99+")
        self.assertEqual(traybadge.tray_badge_text(0), "")

    def test_tray_badge_state_updates_and_clears_the_tooltip(self):
        icon_path = tray.tray_icon_path()
        instance = tray.WindowsTray(
            on_open=lambda: None,
            on_exit=lambda: None,
            icon_path=icon_path,
            tooltip="MacRunner - click to open",
        )
        self.assertEqual(instance.badge, 0)
        self.assertEqual(instance.tooltip, "MacRunner - click to open")
        updates: list[int] = []
        instance._post_update = lambda: updates.append(instance.badge)
        instance.set_badge(0)
        self.assertEqual(updates, [])
        instance.set_badge(2)
        self.assertEqual(instance.badge, 2)
        self.assertEqual(instance.tooltip, "MacRunner - click to open - 2 failed apps in the latest All apps run")
        instance.set_badge(2)
        self.assertEqual(updates, [2])
        instance.set_badge(1)
        self.assertEqual(instance.badge, 1)
        self.assertIn("1 failed app in the latest All apps run", instance.tooltip)
        instance.set_badge(120)
        self.assertEqual(instance.badge, 120)
        self.assertEqual(instance.tooltip, "MacRunner - click to open - 120 failed apps in the latest All apps run")
        instance.set_badge(0)
        self.assertEqual(instance.badge, 0)
        self.assertEqual(instance.tooltip, "MacRunner - click to open")
        instance.set_badge("bad")
        self.assertEqual(instance.badge, 0)
        self.assertEqual(updates, [2, 1, 120, 0])

    def test_controller_updates_the_badge_count_and_clears_it(self):
        created: list = []

        class FakeTrayIcon:
            def __init__(self, **kwargs):
                self.kwargs = kwargs
                self.started = 0
                self.stopped = 0
                self.badges: list[int] = []

            def set_badge(self, failed_count):
                self.badges.append(failed_count)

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
            supported=True,
            factory=factory,
        )
        self.assertTrue(controller.sync(True, 2))
        self.assertEqual(len(created), 1)
        self.assertEqual(created[0].started, 1)
        self.assertEqual(created[0].badges, [2])
        self.assertTrue(controller.sync(True, 0))
        self.assertEqual(created[0].badges, [2, 0])
        self.assertTrue(controller.sync(True, 1))
        self.assertEqual(created[0].badges, [2, 0, 1])
        self.assertEqual(len(created), 1)
        controller.stop()
        self.assertEqual(created[0].stopped, 1)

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


class VerifyWindowsInstallTests(unittest.TestCase):
    def _make_install(self, root: Path, *, python_exe: str | None = None) -> str:
        (root / "bin").mkdir(parents=True)
        (root / "macrunner").mkdir()
        (root / "MacRunner.pyw").write_text("", encoding="utf-8")
        (root / "bin" / "macrunner_cli.py").write_text("", encoding="utf-8")
        (root / "bin" / "macrunner.cmd").write_text("@echo off\r\n", encoding="utf-8")
        (root / "macrunner" / "__init__.py").write_text("", encoding="utf-8")
        executable = python_exe or str(root / "python.exe")
        marker = {
            "install_dir": str(root),
            "python_exe": executable,
            "version": "1.0.0",
        }
        (root / ".macrunner-install").write_text(json.dumps(marker), encoding="utf-8")
        return executable

    def _run_cli(
        self, home: Path, root: Path, registry: FakeStartupRegistry, *extra_args: str
    ) -> tuple[int, str]:
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"MACRUNNER_HOME": str(home)}), mock.patch(
            "macrunner.startup.default_registry", return_value=registry
        ), redirect_stdout(out):
            code = cli.main(["verify-windows", "--install-dir", str(root), *extra_args])
        return code, out.getvalue()

    def test_verify_windows_install_passes_all_checks_and_only_reads_the_registry(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "MacRunner"
            executable = self._make_install(root)
            command = startup.build_tray_command(install_dir=root, executable=executable)
            registry = FakeStartupRegistry(value=command)

            checks = startup.verify_windows_install(
                registry=registry,
                install_dir=root,
                config={"runtime": {"start_at_sign_in": True}},
            )

            self.assertEqual([check["id"] for check in checks], ["run_key", "install_folder", "tray_start_flag"])
            self.assertTrue(all(check["ok"] for check in checks))
            self.assertEqual(registry.calls, ["read"])
            self.assertEqual(checks[0]["line"], f"PASS Run key: MacRunner is set to start from {root}.")
            self.assertEqual(checks[1]["line"], f"PASS Install folder: {root} has the MacRunner program files.")
            self.assertIn("uses --tray --no-browser", checks[2]["line"])

    def test_verify_windows_reports_a_missing_or_stale_run_value(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "MacRunner"
            executable = self._make_install(root)
            command = startup.build_tray_command(install_dir=root, executable=executable)
            config = {"runtime": {"start_at_sign_in": True}}

            missing = startup.verify_windows_install(
                registry=FakeStartupRegistry(), install_dir=root, config=config
            )
            self.assertFalse(missing[0]["ok"])
            self.assertIn("missing from the Windows Run key", missing[0]["line"])
            self.assertFalse(missing[2]["ok"])
            self.assertTrue(missing[1]["ok"])

            stale = startup.verify_windows_install(
                registry=FakeStartupRegistry(value='"C:\\Old\\MacRunner.pyw" serve'),
                install_dir=root,
                config=config,
            )
            self.assertFalse(stale[0]["ok"])
            self.assertIn("does not match this install folder", stale[0]["line"])
            self.assertFalse(stale[2]["ok"])
            self.assertIn("does not use --tray --no-browser", stale[2]["line"])

            read_error = startup.verify_windows_install(
                registry=FakeStartupRegistry(read_error=OSError("access denied")),
                install_dir=root,
                config=config,
            )
            self.assertFalse(read_error[0]["ok"])
            self.assertIn("could not read the Windows Run key: access denied", read_error[0]["line"])
            self.assertFalse(read_error[2]["ok"])

            unsupported = FakeStartupRegistry(supported=False)
            unsupported_checks = startup.verify_windows_install(
                registry=unsupported, install_dir=root, config=config
            )
            self.assertFalse(unsupported_checks[0]["ok"])
            self.assertFalse(unsupported_checks[2]["ok"])
            self.assertIn("needs Windows", unsupported_checks[0]["line"])
            self.assertEqual(unsupported.calls, [])
            self.assertTrue(command.endswith(" serve --tray --no-browser"))

    def test_verify_windows_reports_a_bad_install_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "MacRunner"
            executable = self._make_install(root)
            (root / "bin" / "macrunner_cli.py").unlink()
            registry = FakeStartupRegistry(
                value=startup.build_tray_command(install_dir=root, executable=executable)
            )
            checks = startup.verify_windows_install(
                registry=registry,
                install_dir=root,
                config={"runtime": {"start_at_sign_in": True}},
            )
            self.assertTrue(checks[0]["ok"])
            self.assertFalse(checks[1]["ok"])
            self.assertIn("missing MacRunner files: bin/macrunner_cli.py", checks[1]["line"])
            self.assertTrue(checks[2]["ok"])

            missing = startup.verify_windows_install(
                registry=registry,
                install_dir=Path(tmp) / "missing",
                config={"runtime": {"start_at_sign_in": True}},
            )
            self.assertFalse(missing[1]["ok"])
            self.assertIn("does not exist", missing[1]["line"])

            (root / "bin" / "macrunner_cli.py").write_text("", encoding="utf-8")
            (root / ".macrunner-install").write_text("{bad json", encoding="utf-8")
            bad_marker = startup.verify_windows_install(
                registry=registry,
                install_dir=root,
                config={"runtime": {"start_at_sign_in": True}},
            )
            self.assertFalse(bad_marker[1]["ok"])
            self.assertIn("install marker is not valid", bad_marker[1]["line"])

    def test_verify_windows_accepts_a_relative_install_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root = base / "MacRunner"
            executable = self._make_install(root)
            registry = FakeStartupRegistry(
                value=startup.build_tray_command(install_dir=root, executable=executable)
            )
            previous = os.getcwd()
            os.chdir(base)
            try:
                self.assertEqual(startup.resolve_install_dir("MacRunner"), root.resolve())
                checks = startup.verify_windows_install(
                    registry=registry,
                    install_dir="MacRunner",
                    config={"runtime": {"start_at_sign_in": True}},
                )
            finally:
                os.chdir(previous)
            self.assertTrue(all(check["ok"] for check in checks), checks)
            self.assertIn(f"from {root.resolve()}", checks[0]["line"])
            self.assertEqual(registry.calls, ["read"])

    def test_cli_verify_windows_prints_one_line_per_check_and_exit_code(self):
        parser = cli.build_parser()
        parsed = parser.parse_args(["verify-windows", "--install-dir", "C:\\Apps\\MacRunner"])
        self.assertEqual(parsed.func.__name__, "cmd_verify_windows")
        self.assertEqual(parsed.install_dir, "C:\\Apps\\MacRunner")
        self.assertIn("verify-windows", cli.COMMANDS)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            root = base / "MacRunner"
            executable = self._make_install(root)
            command = startup.build_tray_command(install_dir=root, executable=executable)
            store = ConfigStore(home)
            store.update({"runtime": {"start_at_sign_in": True}})
            registry = FakeStartupRegistry(value=command)

            code, output = self._run_cli(home, root, registry)
            self.assertEqual(code, 0)
            lines = output.splitlines()
            self.assertEqual(len(lines), 3)
            self.assertTrue(all(line.startswith("PASS ") for line in lines))
            self.assertEqual(registry.calls, ["read"])

            store.update({"runtime": {"start_at_sign_in": False}})
            code, output = self._run_cli(home, root, registry)
            self.assertEqual(code, 1)
            lines = output.splitlines()
            self.assertEqual(len(lines), 3)
            self.assertTrue(lines[0].startswith("PASS Run key:"))
            self.assertTrue(lines[1].startswith("PASS Install folder:"))
            self.assertIn("FAIL Tray start flag:", lines[2])
            self.assertIn("sign-in setting is off", lines[2])

            fake_context = mock.Mock()
            fake_context.config_store.load_strict.side_effect = RuntimeError("settings file could not be read")
            out = io.StringIO()
            with mock.patch("macrunner.cli._context", return_value=fake_context), mock.patch(
                "macrunner.startup.default_registry", return_value=registry
            ), redirect_stdout(out):
                code = cli.main(["verify-windows", "--install-dir", str(root)])
            self.assertEqual(code, 1)
            lines = out.getvalue().splitlines()
            self.assertEqual(len(lines), 3)
            self.assertTrue(lines[0].startswith("PASS Run key:"))
            self.assertTrue(lines[1].startswith("PASS Install folder:"))
            self.assertIn("FAIL Tray start flag:", lines[2])
            self.assertIn("could not read its settings: settings file could not be read", lines[2])
            fake_context.close.assert_called_once()

    def test_verify_windows_fix_repairs_stale_run_key_and_tray_flag(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            root = base / "MacRunner"
            executable = self._make_install(root)
            expected = startup.build_tray_command(install_dir=root, executable=executable)
            store = ConfigStore(home)
            store.update({"runtime": {"start_at_sign_in": False}})
            registry = FakeStartupRegistry(value='"C:\\Old\\MacRunner.pyw" --old')

            code, output = self._run_cli(home, root, registry, "--fix")

            self.assertEqual(code, 0)
            lines = output.splitlines()
            self.assertEqual(
                lines[:2],
                [
                    "FIXED Tray start flag: Turned on Start MacRunner at Windows sign-in.",
                    f"FIXED Run key: Set the MacRunner Run key command to start from {root}.",
                ],
            )
            self.assertEqual(len(lines), 5)
            self.assertTrue(all(line.startswith("PASS ") for line in lines[2:]))
            self.assertEqual(registry.value, expected)
            writes = [call for call in registry.calls if isinstance(call, tuple)]
            self.assertEqual(writes, [("write", expected)])
            self.assertTrue(ConfigStore(home).load()["runtime"]["start_at_sign_in"])

    def test_verify_windows_fix_turns_on_tray_flag_without_rewriting_the_run_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            root = base / "MacRunner"
            executable = self._make_install(root)
            expected = startup.build_tray_command(install_dir=root, executable=executable)
            store = ConfigStore(home)
            store.update({"runtime": {"start_at_sign_in": False}})
            registry = FakeStartupRegistry(value=expected)

            code, output = self._run_cli(home, root, registry, "--fix")

            self.assertEqual(code, 0)
            lines = output.splitlines()
            self.assertEqual(lines[0], "FIXED Tray start flag: Turned on Start MacRunner at Windows sign-in.")
            self.assertNotIn("FIXED Run key:", output)
            self.assertEqual(len(lines), 4)
            self.assertTrue(all(line.startswith("PASS ") for line in lines[1:]))
            self.assertEqual(registry.value, expected)
            self.assertEqual([call for call in registry.calls if isinstance(call, tuple)], [])
            self.assertTrue(ConfigStore(home).load()["runtime"]["start_at_sign_in"])

    def test_verify_windows_fix_is_a_no_op_when_all_checks_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            root = base / "MacRunner"
            executable = self._make_install(root)
            command = startup.build_tray_command(install_dir=root, executable=executable)
            store = ConfigStore(home)
            store.update({"runtime": {"start_at_sign_in": True}})
            registry = FakeStartupRegistry(value=command)
            config_path = home / "config.json"
            before = config_path.read_bytes()

            code, output = self._run_cli(home, root, registry, "--fix")

            self.assertEqual(code, 0)
            lines = output.splitlines()
            self.assertEqual(lines[0], "No changes needed.")
            self.assertEqual(len(lines), 4)
            self.assertTrue(all(line.startswith("PASS ") for line in lines[1:]))
            self.assertNotIn("FIXED", output)
            self.assertEqual(registry.calls, ["read"])
            self.assertEqual(config_path.read_bytes(), before)

    def test_verify_windows_fix_makes_no_changes_when_the_install_folder_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            root = base / "MacRunner"
            self._make_install(root)
            (root / "MacRunner.pyw").unlink()
            store = ConfigStore(home)
            store.update({"runtime": {"start_at_sign_in": False}})
            stale = '"C:\\Old\\MacRunner.pyw" --old'
            registry = FakeStartupRegistry(value=stale)

            code, output = self._run_cli(home, root, registry, "--fix")

            self.assertEqual(code, 1)
            self.assertIn("No changes made because another check still fails.", output)
            self.assertNotIn("FIXED", output)
            self.assertIn("FAIL Install folder:", output)
            self.assertEqual(registry.value, stale)
            self.assertEqual(registry.calls, ["read"])
            self.assertEqual([call for call in registry.calls if isinstance(call, tuple)], [])
            self.assertFalse(ConfigStore(home).load()["runtime"]["start_at_sign_in"])

    def test_verify_windows_fix_makes_no_changes_when_the_settings_file_is_corrupt(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            root = base / "MacRunner"
            self._make_install(root)
            config_path = home / "config.json"
            corrupt = b'{"runtime": {"start_at_sign_in": true, "ssh": '
            config_path.write_bytes(corrupt)
            stale = '"C:\\Old\\MacRunner.pyw" --old'
            registry = FakeStartupRegistry(value=stale)

            code, output = self._run_cli(home, root, registry, "--fix")

            self.assertEqual(code, 1)
            self.assertIn("No changes made because another check still fails.", output)
            self.assertNotIn("FIXED", output)
            self.assertIn("FAIL Tray start flag:", output)
            self.assertIn("could not read its saved settings", output)
            self.assertEqual(output.count("PASS "), 1)
            self.assertEqual(registry.calls, ["read"])
            self.assertEqual(registry.value, stale)
            self.assertEqual(config_path.read_bytes(), corrupt)

    def test_verify_windows_fix_rolls_back_the_tray_flag_when_the_run_key_write_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            root = base / "MacRunner"
            self._make_install(root)
            store = ConfigStore(home)
            store.update({"runtime": {"start_at_sign_in": False}})
            registry = FakeStartupRegistry(value=None, write_error=OSError("access denied"))

            code, output = self._run_cli(home, root, registry, "--fix")

            self.assertEqual(code, 1)
            self.assertIn("ERROR access denied", output)
            self.assertNotIn("FIXED", output)
            self.assertIn("FAIL Run key:", output)
            self.assertIn("FAIL Tray start flag:", output)
            self.assertFalse(ConfigStore(home).load_strict()["runtime"]["start_at_sign_in"])
            self.assertIsNone(registry.value)
            self.assertEqual(
                registry.calls,
                [
                    "read",
                    "read",
                    ("write", startup.build_tray_command(install_dir=root, executable=str(root / "python.exe"))),
                ],
            )

    def test_verify_windows_fix_makes_no_changes_when_saving_the_tray_flag_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            root = base / "MacRunner"
            self._make_install(root)
            store = ConfigStore(home)
            store.update({"runtime": {"start_at_sign_in": False}})
            config_path = home / "config.json"
            before = config_path.read_bytes()
            stale = '"C:\\Old\\MacRunner.pyw" --old'
            registry = FakeStartupRegistry(value=stale)

            with mock.patch.object(ConfigStore, "update", side_effect=OSError("settings are locked")):
                code, output = self._run_cli(home, root, registry, "--fix")

            self.assertEqual(code, 1)
            self.assertIn("ERROR settings are locked", output)
            self.assertNotIn("FIXED", output)
            self.assertIn("FAIL Run key:", output)
            self.assertIn("FAIL Tray start flag:", output)
            self.assertEqual(registry.calls, ["read", "read"])
            self.assertEqual(registry.value, stale)
            self.assertEqual(config_path.read_bytes(), before)

    def test_verify_windows_json_shape_for_pass_fail_and_fix(self):
        parser = cli.build_parser()
        parsed = parser.parse_args(["verify-windows", "--fix", "--json"])
        self.assertEqual(parsed.func.__name__, "cmd_verify_windows")
        self.assertTrue(parsed.fix)
        self.assertTrue(parsed.json)

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            home = base / "home"
            home.mkdir()
            root = base / "MacRunner"
            executable = self._make_install(root)
            command = startup.build_tray_command(install_dir=root, executable=executable)
            store = ConfigStore(home)
            store.update({"runtime": {"start_at_sign_in": True}})
            registry = FakeStartupRegistry(value=command)

            code, output = self._run_cli(home, root, registry, "--json")
            self.assertEqual(code, 0)
            payload = json.loads(output)
            self.assertEqual(set(payload), {"ok", "install_dir", "checks", "changes", "changed", "error"})
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["install_dir"], str(root))
            self.assertFalse(payload["changed"])
            self.assertEqual(payload["changes"], [])
            self.assertEqual(payload["error"], "")
            self.assertEqual([check["id"] for check in payload["checks"]], [
                "run_key",
                "install_folder",
                "tray_start_flag",
            ])
            for check in payload["checks"]:
                self.assertEqual(set(check), {"id", "label", "ok", "status", "code", "message", "line"})
                self.assertTrue(check["ok"])
                self.assertEqual(check["status"], "pass")
                self.assertEqual(check["code"], "ok")
                self.assertTrue(check["line"].startswith("PASS "))

            store.update({"runtime": {"start_at_sign_in": False}})
            code, output = self._run_cli(home, root, registry, "--json")
            self.assertEqual(code, 1)
            failed = json.loads(output)
            self.assertFalse(failed["ok"])
            self.assertFalse(failed["changed"])
            self.assertEqual(failed["changes"], [])
            tray = failed["checks"][2]
            self.assertEqual(tray["id"], "tray_start_flag")
            self.assertFalse(tray["ok"])
            self.assertEqual(tray["status"], "fail")
            self.assertEqual(tray["code"], "sign_in_off")
            self.assertTrue(tray["line"].startswith("FAIL Tray start flag:"))

            code, output = self._run_cli(home, root, registry, "--fix", "--json")
            self.assertEqual(code, 0)
            fixed = json.loads(output)
            self.assertTrue(fixed["ok"])
            self.assertTrue(fixed["changed"])
            self.assertEqual(
                [change["id"] for change in fixed["changes"]],
                ["tray_start_flag"],
            )
            self.assertEqual(fixed["changes"][0]["label"], "Tray start flag")
            self.assertEqual(len(fixed["changes"]), 1)
            self.assertTrue(all(check["ok"] for check in fixed["checks"]))
            self.assertTrue(output.lstrip().startswith("{"))
            self.assertEqual(output.strip(), json.dumps(fixed, indent=2, ensure_ascii=False))
            self.assertTrue(ConfigStore(home).load()["runtime"]["start_at_sign_in"])


if __name__ == "__main__":
    unittest.main()
