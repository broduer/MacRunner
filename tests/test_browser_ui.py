"""Browser UI and fake VNC screen tests.

These tests start the real MacRunner HTTP server on a free local port and
drive it with Playwright Chromium. They skip cleanly when Playwright or its
Chromium browser is not installed.
"""

from __future__ import annotations

import copy
import io
import tarfile
import tempfile
import threading
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from macrunner.installer import InstallError
from macrunner.provision import (
    DEFAULT_DISK_GB,
    DEFAULT_MACOS_VERSION,
    MACOS_VERSIONS,
    STEP_DEFS,
)
from macrunner.server import AppContext, make_server
from macrunner.util import AppError, now_iso

try:
    from .fake_vnc import FakeVncServer
except ImportError:  # unittest discover -s tests
    from fake_vnc import FakeVncServer

try:
    from playwright.sync_api import sync_playwright
except Exception as exc:  # pragma: no cover - depends on the test machine
    sync_playwright = None  # type: ignore[assignment]
    PLAYWRIGHT_IMPORT_ERROR: Exception | None = exc
else:
    PLAYWRIGHT_IMPORT_ERROR = None


def _wait_until(predicate, timeout: float = 5.0, label: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError(f"Timed out waiting for {label}.")


def _fresh_steps() -> list[dict[str, Any]]:
    return [
        {
            "id": step_id,
            "label": label,
            "status": "pending",
            "message": "",
            "detail": "",
            "progress": None,
        }
        for step_id, label in STEP_DEFS
    ]


class FakeSetupProvisioner:
    """Small in-memory stand-in for VmProvisioner in browser tests."""

    def __init__(self, vm_dir: Path, *, ready: bool = False):
        self.vm_dir = Path(vm_dir)
        self.start_calls: list[dict[str, Any]] = []
        self.import_calls: list[dict[str, Any]] = []
        self.cancel_calls = 0
        self.status_calls = 0
        self._lock = threading.RLock()
        self._ready = bool(ready)
        self._status = "done" if ready else "idle"
        self._message = "VM setup finished." if ready else ""
        self._macos_version = DEFAULT_MACOS_VERSION
        self._disk_gb = DEFAULT_DISK_GB
        self._started_at = now_iso() if ready else None
        self._finished_at = now_iso() if ready else None
        self._current_step = None
        self._error: dict[str, Any] | None = None
        self._logs = ["10:00:00 VM setup finished."] if ready else []
        self._steps = _fresh_steps()
        if ready:
            for step in self._steps:
                step["status"] = "done"
                step["message"] = "Done."
                step["detail"] = "Ready."

    def _state(self) -> dict[str, Any]:
        with self._lock:
            return {
                "status": self._status,
                "started_at": self._started_at,
                "updated_at": now_iso(),
                "finished_at": self._finished_at,
                "macos_version": self._macos_version,
                "macos_label": MACOS_VERSIONS.get(self._macos_version, {}).get("label", ""),
                "disk_gb": self._disk_gb,
                "current_step": self._current_step,
                "message": self._message,
                "steps": copy.deepcopy(self._steps),
                "error": copy.deepcopy(self._error),
                "logs": list(self._logs),
                "ready": self._ready,
                "running": self._status in ("running", "canceling"),
                "checks": {
                    "qemu_path": "",
                    "installer_exists": self._ready,
                    "installer_bytes": 1024 if self._ready else 0,
                    "disk_exists": self._ready,
                    "osk_configured": self._ready,
                },
                "preflight": {"ok": True, "blockers": 0, "warnings": 0, "checks": []},
                "current_macos_version": self._macos_version if self._ready else "",
                "macos_versions": [dict(item) for item in MACOS_VERSIONS.values()],
                "default_macos_version": DEFAULT_MACOS_VERSION,
                "default_disk_gb": DEFAULT_DISK_GB,
                "disk_gb_range": {"min": 64, "max": 512},
            }

    def status(self, cfg: dict[str, Any] | None = None) -> dict[str, Any]:
        self.status_calls += 1
        return self._state()

    def start(
        self,
        macos_version: str = DEFAULT_MACOS_VERSION,
        disk_gb: int = DEFAULT_DISK_GB,
        force: bool = False,
    ) -> dict[str, Any]:
        self.start_calls.append(
            {
                "macos_version": macos_version,
                "disk_gb": int(disk_gb),
                "force": bool(force),
            }
        )
        with self._lock:
            self._macos_version = macos_version
            self._disk_gb = int(disk_gb)
            self._ready = False
            self._status = "running"
            self._message = "Checking for QEMU…"
            self._current_step = "qemu"
            self._started_at = now_iso()
            self._finished_at = None
            self._error = None
            self._logs = ["10:00:00 Starting VM setup."]
            self._steps = _fresh_steps()
            self._steps[0]["status"] = "active"
            self._steps[0]["message"] = "Checking for QEMU…"
            self._steps[0]["progress"] = {"done": 1, "total": 4}
        return self._state()

    def finish(self) -> dict[str, Any]:
        with self._lock:
            for step in self._steps:
                step["status"] = "done"
                step["message"] = "Finished."
                step["detail"] = "Ready."
                step["progress"] = None
            self._status = "done"
            self._ready = True
            self._current_step = None
            self._message = "VM setup finished."
            self._finished_at = now_iso()
            self._logs.append("10:00:05 VM setup finished.")
        return self._state()

    def import_existing(self, folder: str, *, macos_version: str | None = None) -> dict[str, Any]:
        self.import_calls.append({"folder": str(folder), "macos_version": macos_version})
        with self._lock:
            self._macos_version = macos_version or self._macos_version
            self._disk_gb = 96
            self._ready = True
            self._status = "done"
            self._message = "Your macOS VM is ready from imported files. Click Start VM, then connect to the display."
            self._started_at = self._started_at or now_iso()
            self._finished_at = now_iso()
            self._current_step = None
            self._error = None
            self._logs.append("10:00:00 Imported existing VM files.")
            for step in self._steps:
                step["status"] = "done"
                step["message"] = "Imported."
                step["detail"] = "Ready."
                step["progress"] = None
        return self._state()

    def cancel(self) -> dict[str, Any]:
        with self._lock:
            if self._status not in ("running", "canceling"):
                return self._state()
            self.cancel_calls += 1
            for step in self._steps:
                if step["status"] == "active":
                    step["status"] = "canceled"
                    step["message"] = "Canceled."
                    step["progress"] = None
            self._status = "canceled"
            self._ready = False
            self._current_step = None
            self._message = "VM setup was canceled. Click Prepare macOS VM to continue; finished downloads are reused."
            self._finished_at = now_iso()
            self._error = None
            self._logs.append("10:00:02 VM setup canceled.")
        return self._state()

    def is_running(self) -> bool:
        with self._lock:
            return self._status in ("running", "canceling")

    def wait(self, timeout: float | None = None) -> bool:
        return True


class FakeHost:
    def probe(self) -> dict[str, Any]:
        return {
            "online": True,
            "macos_version": "14.6.1",
            "arch": "arm64",
            "hostname": "test-mac",
            "home": "/Users/test",
            "running_ids": [],
            "error": "",
        }


def _qemu_status(*, running: bool) -> dict[str, Any]:
    return {
        "running": running,
        "pid": 4321 if running else None,
        "started_at": now_iso() if running else None,
        "qemu_installed": running,
        "qemu_path": "C:/fake/qemu-system-x86_64.exe" if running else "",
        "configured": running,
        "disk_exists": running,
        "opencore_exists": running,
        "ovmf_exists": running,
        "installer_exists": running,
        "osk_configured": running,
    }


def _fake_doctor(refresh: bool = False) -> dict[str, Any]:
    return {
        "checks": [
            {
                "id": "runtime",
                "label": "Runtime connection",
                "status": "ok",
                "detail": "The test Mac is online.",
                "fix": "",
            },
            {
                "id": "display",
                "label": "Screen sharing (VNC)",
                "status": "ok",
                "detail": "The test display is ready.",
                "fix": "",
            },
        ],
        "summary": {"fails": 0, "warns": 0, "ok": 2},
    }


@unittest.skipIf(sync_playwright is None, f"Playwright is not installed: {PLAYWRIGHT_IMPORT_ERROR}")
class BrowserTestBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._playwright = sync_playwright().start()
        try:
            cls.browser = cls._playwright.chromium.launch(headless=True)
        except Exception as exc:
            cls._playwright.stop()
            cls._playwright = None
            raise unittest.SkipTest(
                "Playwright Chromium is not available. Run: python -m playwright install chromium. "
                f"({exc})"
            ) from None

    @classmethod
    def tearDownClass(cls):
        browser = getattr(cls, "browser", None)
        if browser is not None:
            browser.close()
            cls.browser = None
        playwright = getattr(cls, "_playwright", None)
        if playwright is not None:
            playwright.stop()
            cls._playwright = None

    def configure_app(self) -> None:
        """Override in subclasses to configure the server before it starts."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.app = AppContext(self.data_dir)
        self.configure_app()
        self.server = make_server("127.0.0.1", 0, app_context=self.app)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.context = self.browser.new_context()
        self.page = self.context.new_page()
        self.console_errors: list[str] = []
        self.page_errors: list[str] = []
        self.page.on(
            "console",
            lambda message: self.console_errors.append(message.text)
            if message.type == "error"
            else None,
        )
        self.page.on("pageerror", lambda error: self.page_errors.append(str(error)))
        self.base_url = f"http://127.0.0.1:{self.port}"

    def tearDown(self):
        try:
            if getattr(self, "context", None) is not None:
                self.context.close()
        finally:
            try:
                if getattr(self, "server", None) is not None:
                    self.server.shutdown()
                    self.server.server_close()
                    self.thread.join(5)
            finally:
                try:
                    self.app.backups.cancel()
                    self.app.backups.wait(10)
                except Exception:
                    pass
                try:
                    self.app.provisioner.cancel()
                    self.app.provisioner.wait(10)
                except Exception:
                    pass
                try:
                    self.app.runtime.close()
                except Exception:
                    pass
                self._tmp.cleanup()

    def open_app(self) -> None:
        url = f"{self.base_url}/?key={self.server.access_key}"
        self.page.goto(url, wait_until="domcontentloaded")
        self.page.wait_for_selector("#page h1", timeout=10000)

    def assert_clean_console(self) -> None:
        self.page.wait_for_timeout(150)
        self.assertEqual(self.page_errors, [])
        self.assertEqual(self.console_errors, [])


class BrowserUiTests(BrowserTestBase):
    def configure_app(self) -> None:
        self.setup = FakeSetupProvisioner(self.app.provisioner.vm_dir, ready=False)
        self.app.provisioner = self.setup
        self.app.runtime.provisioner = self.setup
        self.app.qemu.status = lambda config=None: _qemu_status(running=False)
        self.app.runtime.doctor = _fake_doctor

    def test_main_pages_and_install_dialog(self):
        self.open_app()
        self.assertEqual(self.page.locator("#page h1").inner_text(), "Run Mac apps without leaving this PC.")
        self.page.wait_for_selector("#stage-card")
        self.assertIn("Your Mac runs in a local VM.", self.page.locator("#stage-body").inner_text())

        self.page.locator('a.nav-item[href="#/library"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Library'")
        self.assertIn("No apps yet", self.page.locator("#page").inner_text())

        self.page.locator('a.nav-item[href="#/runtime"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
        self.page.wait_for_selector("#runtime-setup-card")
        self.page.wait_for_selector("#runtime-disk-host #disk-card")
        self.page.wait_for_selector("#runtime-transfer-host #transfer-card")
        self.page.wait_for_selector("#runtime-storage-host #storage-card")
        self.assertIn("VM disk backups", self.page.locator("#runtime-backups-host").inner_text())

        self.page.locator('a.nav-item[href="#/guide"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Setup guide'")
        self.assertIn("Install the app", self.page.locator("#page").inner_text())

        self.page.locator('a.nav-item[href="#/overview"]').click()
        self.page.wait_for_selector("#stage-card")
        self.page.locator('button[data-action="install"]').first.click()
        self.page.wait_for_selector("#modal-root .modal")
        self.assertEqual(self.page.locator("#modal-title").inner_text(), "Install an app")
        self.assertIn("Choose DMG or ZIP", self.page.locator("#modal-body").inner_text())
        self.assertIn("Choose .app folder", self.page.locator("#modal-body").inner_text())
        self.page.locator('#modal-foot [data-action="close-modal"]').click()
        self.page.wait_for_function("() => !document.querySelector('#modal-root .modal')")
        self.assert_clean_console()

    def test_support_bundle_link_downloads_one_zip(self):
        self.open_app()
        self.page.locator('a.nav-item[href="#/runtime"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
        link = self.page.locator('a[href="/api/support/bundle"][download]')
        self.assertEqual(link.inner_text().strip(), "Download support bundle")
        with self.page.expect_download() as event:
            link.click()
        download = event.value
        self.assertRegex(download.suggested_filename, r"^macrunner-support-\d{8}-\d{6}\.zip$")
        path = download.path()
        self.assertIsNotNone(path)
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
        self.assertIn("README.txt", names)
        self.assertIn("diagnostics.json", names)
        self.assertIn("logs/setup.log", names)
        self.assertIn("logs/vm.log", names)
        self.assertIn("logs/launch.log", names)
        self.assert_clean_console()

    def test_daily_use_settings_ui(self):
        self.open_app()
        self.page.locator('a.nav-item[href="#/runtime"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
        self.page.wait_for_selector("#f-auto-start-vm")
        for selector in ("#f-auto-start-vm", "#f-auto-connect-display", "#f-stop-vm-on-exit"):
            self.assertFalse(self.page.locator(selector).is_checked(), selector)

        self.page.locator("#f-auto-start-vm").check()
        self.page.locator("#f-auto-connect-display").check()
        self.page.locator("#f-stop-vm-on-exit").check()
        self.page.locator("#save-settings-btn").click()
        self.page.wait_for_function("() => document.querySelector('#toast-root')?.textContent.includes('Runtime settings saved.')")
        _wait_until(lambda: self.app.config_store.load()["runtime"]["stop_vm_on_exit"] is True, label="daily settings saved")
        runtime = self.app.config_store.load()["runtime"]
        self.assertTrue(runtime["auto_start_vm"])
        self.assertTrue(runtime["auto_connect_display"])
        self.assertTrue(runtime["stop_vm_on_exit"])
        self.page.wait_for_function("() => document.querySelector('#f-auto-start-vm')?.checked === true")
        self.assertTrue(self.page.locator("#f-auto-connect-display").is_checked())
        self.assertTrue(self.page.locator("#f-stop-vm-on-exit").is_checked())

        self.page.locator("#f-stop-vm-on-exit").uncheck()
        self.page.locator("#save-settings-btn").click()
        _wait_until(lambda: self.app.config_store.load()["runtime"]["stop_vm_on_exit"] is False, label="daily settings updated")
        runtime = self.app.config_store.load()["runtime"]
        self.assertTrue(runtime["auto_start_vm"])
        self.assertTrue(runtime["auto_connect_display"])
        self.page.wait_for_function("() => document.querySelector('#f-stop-vm-on-exit')?.checked === false")
        self.assert_clean_console()

    def _open_setup_dialog(self):
        self.page.locator('button[data-action="open-vm-setup"]').first.click()
        self.page.wait_for_selector("#modal-root .modal")
        self.assertEqual(self.page.locator("#modal-title").inner_text(), "Prepare macOS VM")
        self.assertIn("Choose setup options", self.page.locator("#modal-body").inner_text())

    def test_vm_setup_dialog_starts_polls_and_finishes(self):
        self.open_app()
        self._open_setup_dialog()
        self.assertEqual(self.page.locator('input[name="setup-macos"]').count(), 3)
        self.page.locator('label.setup-version:has(input[value="sequoia"])').click()
        self.assertTrue(self.page.locator('input[name="setup-macos"][value="sequoia"]').is_checked())
        self.page.select_option("#setup-disk-gb", "128")
        self.page.locator('#modal-foot [data-action="start-vm-setup"]').click()

        _wait_until(lambda: len(self.setup.start_calls) == 1, label="setup start call")
        self.assertEqual(
            self.setup.start_calls[0],
            {"macos_version": "sequoia", "disk_gb": 128, "force": False},
        )
        self.page.wait_for_selector("#modal-root .setup-banner.is-active")
        self.assertIn("Setting up your macOS VM", self.page.locator("#modal-body").inner_text())
        self.assertIn("Checking for QEMU…", self.page.locator("#modal-body").inner_text())
        self.page.wait_for_selector('#modal-foot [data-action="cancel-vm-setup"]')

        self.setup.finish()
        self.page.wait_for_function(
            "() => document.querySelector('#modal-body')?.textContent.includes('Your macOS VM is ready.')",
            timeout=7000,
        )
        self.page.wait_for_selector('#modal-foot [data-action="start-vm-from-setup"]')
        self.assertIn("Start VM", self.page.locator("#modal-foot").inner_text())
        self.page.locator('#modal-foot [data-action="close-modal"]').click()
        self.page.wait_for_function("() => !document.querySelector('#modal-root .modal')")
        self.page.wait_for_function(
            "() => document.querySelector('#stage-body')?.textContent.includes('Your macOS VM is ready.')",
            timeout=5000,
        )
        self.assert_clean_console()

    def test_proxy_settings_and_offline_import_ui(self):
        self.open_app()
        self._open_setup_dialog()
        self.page.fill("#setup-import-path", "C:\\VMs\\MacRunner")
        self.page.locator('[data-action="import-vm-files"]').click()
        _wait_until(lambda: len(self.setup.import_calls) == 1, label="import call")
        self.assertEqual(self.setup.import_calls[0]["folder"], "C:\\VMs\\MacRunner")
        self.assertIn(self.setup.import_calls[0]["macos_version"], ("sonoma", "sequoia", "tahoe"))
        self.page.wait_for_function(
            "() => document.querySelector('#modal-body')?.textContent.includes('Your macOS VM is ready.')",
            timeout=5000,
        )
        self.page.locator('#modal-foot [data-action="close-modal"]').click()
        self.page.wait_for_function("() => !document.querySelector('#modal-root .modal')")
        self.page.wait_for_function(
            "() => document.querySelector('#stage-body')?.textContent.includes('Your macOS VM is ready.')",
            timeout=5000,
        )

        self.page.locator('a.nav-item[href="#/runtime"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
        self.page.wait_for_selector("#f-proxy-url")
        self.page.fill("#f-proxy-url", "http://127.0.0.1:8080")
        self.page.fill("#f-proxy-username", "alice")
        self.page.fill("#f-proxy-password", "browser-secret")
        self.page.fill("#f-no-proxy", "localhost, 127.0.0.1")
        self.page.locator("#save-settings-btn").click()
        self.page.wait_for_function(
            "() => document.querySelector('#f-proxy-password')?.getAttribute('placeholder')?.includes('Saved')",
            timeout=5000,
        )
        saved = self.app.config_store.load()["network"]
        self.assertEqual(saved["proxy_url"], "http://127.0.0.1:8080")
        self.assertEqual(saved["proxy_username"], "alice")
        self.assertEqual(saved["proxy_password"], "browser-secret")
        self.assertEqual(saved["no_proxy"], "localhost, 127.0.0.1")
        self.assertEqual(self.page.locator("#f-clear-proxy-password").count(), 1)
        self.assertNotIn("browser-secret", self.page.locator("#page").inner_text())

        self.page.locator("#f-clear-proxy-password").check()
        self.page.locator("#save-settings-btn").click()
        self.page.wait_for_function("() => !document.querySelector('#f-clear-proxy-password')", timeout=5000)
        saved = self.app.config_store.load()["network"]
        self.assertEqual(saved["proxy_username"], "")
        self.assertEqual(saved["proxy_password"], "")
        self.assert_clean_console()

    def test_vm_setup_cancel_flow(self):
        self.open_app()
        self._open_setup_dialog()
        self.page.locator('#modal-foot [data-action="start-vm-setup"]').click()
        self.page.wait_for_selector("#modal-root .setup-banner.is-active")
        self.page.locator('#modal-foot [data-action="cancel-vm-setup"]').click()
        _wait_until(lambda: self.setup.cancel_calls == 1, label="setup cancel call")
        self.page.wait_for_function(
            "() => document.querySelector('#modal-body')?.textContent.includes('Setup was canceled')"
        )
        self.assertIn("Try setup again", self.page.locator("#modal-foot").inner_text())
        self.page.wait_for_selector('#modal-foot [data-action="start-vm-setup"]')
        self.page.locator('#modal-foot [data-action="close-modal"]').click()
        self.page.wait_for_function("() => !document.querySelector('#modal-root .modal')")
        self.assert_clean_console()


class BrowserAutoConnectTests(BrowserTestBase):
    def configure_app(self) -> None:
        self.fake_vnc = FakeVncServer(port_range=(5900, 5999)).start()
        self.setup = FakeSetupProvisioner(self.app.provisioner.vm_dir, ready=True)
        self.app.provisioner = self.setup
        self.app.runtime.provisioner = self.setup
        self.app.config_store.update(
            {"runtime": {"auto_connect_display": True, "qemu": {"vnc_port": self.fake_vnc.port}}}
        )
        self.app.qemu.status = lambda config=None: _qemu_status(running=True)
        self.host = FakeHost()
        self.app.runtime.get_host = lambda *args, **kwargs: self.host
        self.app.runtime.doctor = _fake_doctor

    def tearDown(self):
        try:
            super().tearDown()
        finally:
            fake_vnc = getattr(self, "fake_vnc", None)
            if fake_vnc is not None:
                fake_vnc.stop()

    def test_auto_connects_display_once_and_stays_disconnected(self):
        self.open_app()
        self.page.wait_for_selector("#vnc-target canvas", timeout=10000)
        _wait_until(lambda: self.fake_vnc.snapshot()["handshakes"] >= 1, label="auto VNC handshake")
        self.page.wait_for_function("() => document.getElementById('vnc-connecting')?.hidden === true")
        self.assertIn("Live screen", self.page.locator("#stage-chip").inner_text())
        _wait_until(lambda: self.fake_vnc.snapshot()["active_connections"] == 1, label="auto VNC connection")

        self.page.locator('[data-action="disconnect-vnc"]').click()
        self.page.wait_for_function(
            "() => document.querySelector('#stage-body')?.textContent.includes('Your Mac is ready.')"
        )
        _wait_until(lambda: self.fake_vnc.snapshot()["active_connections"] == 0, label="auto VNC manual close")
        self.page.wait_for_timeout(6500)
        self.assertEqual(self.fake_vnc.snapshot()["handshakes"], 1)
        self.assertEqual(self.fake_vnc.snapshot()["active_connections"], 0)
        self.assert_clean_console()


class BrowserScreenTests(BrowserTestBase):
    def configure_app(self) -> None:
        self.fake_vnc = FakeVncServer(port_range=(5900, 5999)).start()
        self.setup = FakeSetupProvisioner(self.app.provisioner.vm_dir, ready=True)
        self.app.provisioner = self.setup
        self.app.runtime.provisioner = self.setup
        self.app.config_store.update({"runtime": {"qemu": {"vnc_port": self.fake_vnc.port}}})
        self.app.qemu.status = lambda config=None: _qemu_status(running=True)
        self.host = FakeHost()
        self.app.runtime.get_host = lambda *args, **kwargs: self.host
        self.app.runtime.doctor = _fake_doctor

    def tearDown(self):
        try:
            super().tearDown()
        finally:
            fake_vnc = getattr(self, "fake_vnc", None)
            if fake_vnc is not None:
                fake_vnc.stop()

    def _wait_for_frame(self, color: list[int], *, width: int, height: int) -> None:
        self.page.wait_for_function(
            """([r, g, b, width, height]) => {
                const canvas = document.querySelector('#vnc-target canvas');
                if (!canvas || canvas.width !== width || canvas.height !== height) return false;
                const d = canvas.getContext('2d').getImageData(0, 0, 1, 1).data;
                return Math.abs(d[0] - r) < 4 && Math.abs(d[1] - g) < 4
                    && Math.abs(d[2] - b) < 4 && d[3] === 255;
            }""",
            arg=[*color, width, height],
            timeout=7000,
        )

    def test_screen_connects_renders_pixels_handles_input_and_disconnects(self):
        self.open_app()
        self.page.wait_for_function(
            "() => document.querySelector('#stage-body')?.textContent.includes('Your Mac is ready.')"
        )
        self.page.wait_for_timeout(250)
        self.assertEqual(self.fake_vnc.snapshot()["handshakes"], 0)
        self.page.locator('[data-action="connect-vnc"]').first.click()
        self.page.wait_for_selector("#vnc-target canvas")
        self.page.wait_for_function("() => document.getElementById('vnc-connecting')?.hidden === true")
        _wait_until(
            lambda: self.fake_vnc.snapshot()["handshakes"] >= 1
            and self.fake_vnc.snapshot()["updates"] >= 1,
            label="fake VNC handshake and frame",
        )
        color = list(self.fake_vnc.color)
        self._wait_for_frame(color, width=self.fake_vnc.width, height=self.fake_vnc.height)
        self.assertIn("Live screen", self.page.locator("#stage-chip").inner_text())
        self.assertIn("Streaming now", self.page.locator("#stage-foot").inner_text())

        canvas = self.page.locator("#vnc-target canvas")
        canvas.click()
        self.page.keyboard.press("a")
        _wait_until(
            lambda: len(self.fake_vnc.snapshot()["keys"]) >= 1
            and len(self.fake_vnc.snapshot()["pointers"]) >= 1,
            label="fake VNC input events",
        )

        self.page.locator('[data-action="disconnect-vnc"]').click()
        self.page.wait_for_function(
            "() => document.querySelector('#stage-body')?.textContent.includes('Your Mac is ready.')"
        )
        _wait_until(
            lambda: self.fake_vnc.snapshot()["active_connections"] == 0,
            label="fake VNC client close",
        )
        self.assertIn("Display disconnected.", self.page.locator("#toast-root").inner_text())

        self.page.locator('[data-action="connect-vnc"]').first.click()
        self.page.wait_for_selector("#vnc-target canvas")
        _wait_until(
            lambda: self.fake_vnc.snapshot()["handshakes"] >= 2,
            label="fake VNC reconnect handshake",
        )
        self._wait_for_frame(color, width=self.fake_vnc.width, height=self.fake_vnc.height)
        self.page.locator('[data-action="disconnect-vnc"]').click()
        self.page.wait_for_function(
            "() => document.querySelector('#stage-body')?.textContent.includes('Your Mac is ready.')"
        )
        _wait_until(
            lambda: self.fake_vnc.snapshot()["active_connections"] == 0,
            label="fake VNC client close after reconnect",
        )
        self.assert_clean_console()


class BrowserLaunchProgressTests(BrowserTestBase):
    def configure_app(self) -> None:
        self.setup = FakeSetupProvisioner(self.app.provisioner.vm_dir, ready=False)
        self.app.provisioner = self.setup
        self.app.runtime.provisioner = self.setup
        self.app.qemu.status = lambda config=None: _qemu_status(running=False)
        self.app.runtime.doctor = _fake_doctor
        self.record = {
            "id": "abcdef012345",
            "name": "Test App",
            "bundle_id": "com.example.test",
            "bundle_name": "Test App.app",
            "executable": "Test",
            "fingerprint": "a" * 64,
            "architectures": ["arm64"],
            "min_macos": "13.0",
            "size_bytes": 1024,
            "version": "1.0",
            "added_at": now_iso(),
            "app_dir": "app",
        }
        staging = self.app.data_dir / "tmp" / "seed-browser-launch"
        (staging / "Contents" / "MacOS").mkdir(parents=True)
        (staging / "Contents" / "Info.plist").write_text("<plist/>", encoding="utf-8")
        (staging / "Contents" / "MacOS" / "Test").write_text("#!/bin/sh\n", encoding="utf-8")
        self.record = self.app.library.finalize_install(self.record["id"], staging, self.record)
        self.at_ssh = threading.Event()
        self.at_half = threading.Event()

        def fake_launch(app_id, *, progress=None):
            progress({"phase": "starting_vm", "message": "Starting the macOS VM…"})
            progress({"phase": "waiting_ssh", "message": "Waiting for macOS SSH to answer…"})
            self.at_ssh.wait(5)
            progress(
                {
                    "phase": "copying",
                    "message": "Copying Test App to the Mac…",
                    "bytes_done": 5 * 1024 * 1024,
                    "bytes_total": 10 * 1024 * 1024,
                }
            )
            self.at_half.wait(5)
            progress(
                {
                    "phase": "copying",
                    "message": "Copying Test App to the Mac…",
                    "bytes_done": 10 * 1024 * 1024,
                    "bytes_total": 10 * 1024 * 1024,
                }
            )
            progress({"phase": "installing", "message": "Installing Test App on the Mac…"})
            progress({"phase": "launching", "message": "Opening Test App on the Mac…"})
            return {
                "app": self.record,
                "installed_now": True,
                "started_vm": True,
                "compatibility": {"level": "ok", "message": ""},
                "macos_compatibility": {"compatible": True, "message": ""},
            }

        self.app.runtime.launch = fake_launch

    def test_launch_modal_shows_ssh_and_copy_progress_then_finishes(self):
        self.open_app()
        launch = self.page.locator('button[data-action="launch"]').first
        launch.wait_for()
        launch.click()
        self.page.wait_for_selector("#modal-root .modal")
        self.page.wait_for_function("() => document.querySelector('#modal-title')?.textContent === 'Launching Test App'")
        self.page.wait_for_function(
            "() => document.querySelector('#modal-body')?.textContent.includes('Waiting for macOS SSH')"
        )
        self.assertIn("Waiting for macOS SSH to answer…", self.page.locator("#modal-body").inner_text())
        self.assertIn("Hide", self.page.locator("#modal-foot").inner_text())
        self.assertTrue(self.page.locator("#modal-body .progress.is-indeterminate").count())

        self.at_ssh.set()
        self.page.wait_for_function(
            """() => {
                const body = document.querySelector('#modal-body');
                return body && body.textContent.includes('50%')
                    && body.textContent.includes('5.0 MB of 10.0 MB copied to the Mac');
            }"""
        )
        body_text = self.page.locator("#modal-body").inner_text()
        self.assertIn("Copying Test App to the Mac…", body_text)
        self.assertIn("50%", body_text)

        self.at_half.set()
        self.page.wait_for_function("() => !document.querySelector('#modal-root .modal')")
        self.page.wait_for_function(
            "() => document.querySelector('#toast-root')?.textContent.includes('Started the macOS VM, copied Test App to the Mac, and launched it.')"
        )
        launch.wait_for()
        self.page.wait_for_function(
            "() => { const b = document.querySelector('button[data-action=\"launch\"]'); return b && !b.disabled && b.textContent.includes('Launch'); }"
        )
        self.assertIn("Launch", launch.inner_text())
        self.assert_clean_console()

    def test_launch_error_stays_in_modal_until_closed(self):
        self.at_ssh.set()
        self.at_half.set()

        def failing_launch(app_id, *, progress=None):
            progress({"phase": "waiting_ssh", "message": "Waiting for macOS SSH to answer…"})
            raise AppError("SSH did not answer within 180 seconds.", code="ssh_timeout", status=504)

        self.app.runtime.launch = failing_launch
        self.open_app()
        launch = self.page.locator('button[data-action="launch"]').first
        launch.wait_for()
        launch.click()
        self.page.wait_for_function("() => document.querySelector('#modal-title')?.textContent === 'Could not launch Test App'")
        self.assertIn("SSH did not answer within 180 seconds.", self.page.locator("#modal-body").inner_text())
        self.assertIn("Close", self.page.locator("#modal-foot").inner_text())
        self.page.locator('#modal-foot [data-action="close-modal"]').click()
        self.page.wait_for_function("() => !document.querySelector('#modal-root .modal')")
        launch.wait_for()
        self.assertFalse(launch.is_disabled())
        self.assertIn("SSH did not answer within 180 seconds.", self.page.locator("#toast-root").inner_text())
        self.assert_clean_console()


class BrowserPkgGuideAndLogsTests(BrowserTestBase):
    def configure_app(self) -> None:
        self.setup = FakeSetupProvisioner(self.app.provisioner.vm_dir, ready=False)
        self.app.provisioner = self.setup
        self.app.runtime.provisioner = self.setup
        self.app.qemu.status = lambda config=None: _qemu_status(running=False)
        self.app.runtime.doctor = _fake_doctor
        self.seed_log_id = self.app.install_logs.start(source_name="Earlier.dmg", kind="dmg")
        self.app.install_logs.append(self.seed_log_id, "Reading Earlier.dmg")
        self.app.install_logs.finish(
            self.seed_log_id,
            status="error",
            error_code="bad_app",
            error_message="Earlier failure",
        )
        self.host_calls: list[tuple[str, str, str]] = []
        self.mac_downloads: list[str] = []
        self.fail_demo_install = False
        self.failed_log_id = ""
        self.original_install_path = self.app.installer.install_path

        def fake_install(target, move_source=False, log=None, progress=None):
            name = Path(target).name
            if name == "Demo.app":
                if self.fail_demo_install:
                    log_id = self.app.install_logs.start(source_name=name, kind="folder")
                    self.app.install_logs.finish(
                        log_id,
                        status="error",
                        error_code="invalid_bundle",
                        error_message="Demo bundle is not valid.",
                    )
                    error = InstallError("Demo bundle is not valid.", code="invalid_bundle")
                    error.log_id = log_id
                    self.failed_log_id = log_id
                    raise error
                return self.original_install_path(target, move_source=move_source, log=log, progress=progress)
            log_id = self.app.install_logs.start(source_name=name, kind="dmg")
            self.app.install_logs.append(log_id, f"Reading {name}")
            self.app.install_logs.finish(
                log_id,
                status="error",
                error_code="pkg_only_dmg",
                error_message="This DMG contains a .pkg installer (Install Demo.pkg), not an .app bundle.",
            )
            error = InstallError(
                "This DMG contains a .pkg installer (Install Demo.pkg), not an .app bundle. "
                "MacRunner cannot add .pkg installers to the library on this PC.",
                code="pkg_only_dmg",
                data={"packages": ["Install Demo.pkg"], "source_name": name},
            )
            error.log_id = log_id
            raise error

        self.app.installer.install_path = fake_install
        self.app.runtime.require_online = lambda *args, **kwargs: {"online": True}

        def send_file(source, folder="MacRunner"):
            path = Path(source)
            self.host_calls.append(("send", path.name, folder))
            return {
                "filename": path.name,
                "folder": folder,
                "remote_path": f"~/{folder}/{path.name}",
                "size_bytes": path.stat().st_size,
            }

        def run(script, timeout=120):
            self.host_calls.append(("run", str(script), ""))
            return SimpleNamespace(ok=True, returncode=0, stdout="", stderr="")

        bundle = self.data_dir / "MacAppsSource" / "Demo.app"
        contents = bundle / "Contents"
        (contents / "MacOS").mkdir(parents=True)
        (contents / "Resources").mkdir(parents=True)
        (contents / "Info.plist").write_text(
            """<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0">
<dict>
  <key>CFBundleIdentifier</key><string>com.example.demo</string>
  <key>CFBundleName</key><string>Demo</string>
  <key>CFBundleShortVersionString</key><string>1.2.3</string>
  <key>CFBundleExecutable</key><string>Demo</string>
</dict>
</plist>
""",
            encoding="utf-8",
        )
        (contents / "MacOS" / "Demo").write_text("#!/bin/sh\necho demo\n", encoding="utf-8")
        (contents / "Resources" / "note.txt").write_text("demo resource", encoding="utf-8")
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            archive.add(bundle, arcname=bundle.name)
        archive_bytes = buffer.getvalue()

        def list_mac_apps():
            self.host_calls.append(("list-apps", "Applications", ""))
            return {
                "apps": [
                    {
                        "name": "Demo.app",
                        "path": "/Applications/Demo.app",
                        "folder": "/Applications",
                        "modified_at": "2026-12-23T12:00:00Z",
                    },
                    {
                        "name": "Other.app",
                        "path": "/Applications/Other.app",
                        "folder": "/Applications",
                        "modified_at": "2026-12-20T12:00:00Z",
                    },
                ],
                "count": 2,
                "truncated": False,
            }

        def download_app(remote_path, local_archive):
            self.mac_downloads.append(remote_path)
            target = Path(local_archive)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive_bytes)
            return {"size_bytes": len(archive_bytes), "archive_path": str(target), "name": Path(remote_path).name}

        self.app.runtime.get_host = lambda *args, **kwargs: SimpleNamespace(
            send_file=send_file, run=run, list_mac_apps=list_mac_apps, download_app=download_app
        )

    def test_pkg_only_dmg_shows_guide_logs_and_sends_dmg_to_mac(self):
        self.open_app()
        self.page.locator('button[data-action="install"]').first.click()
        self.page.wait_for_function("() => document.querySelector('#modal-title')?.textContent === 'Install an app'")
        self.page.wait_for_selector("[data-install-logs]")
        self.assertIn("Earlier.dmg", self.page.locator("[data-install-logs]").inner_text())
        seed_export = self.page.locator(f'a[href="/api/install/logs/{self.seed_log_id}/export"]')
        self.assertEqual(seed_export.count(), 1)
        self.assertTrue(seed_export.get_attribute("download") is not None)

        dmg = self.data_dir / "Install Demo.dmg"
        dmg.write_bytes(b"dmg-bytes")
        self.page.set_input_files("#file-input", str(dmg))
        self.page.wait_for_selector("[data-pkg-guide]", timeout=10000)
        guide_text = self.page.locator("[data-pkg-guide]").inner_text()
        self.assertIn("Install Demo.pkg", guide_text)
        self.assertIn("Install this app inside macOS", guide_text)
        self.assertIn("Use a ZIP or .app build", guide_text)
        self.assertIn("Open display", guide_text)
        send_button = self.page.locator('[data-action="pkg-send-to-mac"]')
        self.assertEqual(send_button.count(), 1)
        self.assertIn("Copy DMG to Mac and open", send_button.inner_text())
        job_export = self.page.locator('#modal-body a[href*="/api/install/logs/"][download]')
        self.assertGreaterEqual(job_export.count(), 2)

        send_button.click()
        self.page.wait_for_selector("[data-pkg-guide] .pkg-guide-status.is-ok", timeout=10000)
        status_text = self.page.locator("[data-pkg-guide] .pkg-guide-status.is-ok").inner_text()
        self.assertIn("The DMG is on the Mac", status_text)
        self.assertEqual(self.page.locator('[data-action="pkg-send-to-mac"]').count(), 0)
        self.assertIn("The DMG is on the Mac", self.page.locator("#toast-root").inner_text())
        self.assertIn(("send", "Install Demo.dmg", "MacRunner"), self.host_calls)
        self.assertTrue(any(kind == "run" and "open " in text for kind, text, _ in self.host_calls))
        self.page.wait_for_function(
            "() => document.querySelector('[data-install-logs]')?.textContent.includes('Install Demo.dmg')"
        )

        guide_picker = self.page.locator('[data-pkg-guide] [data-action="open-mac-app-picker"]')
        self.assertEqual(guide_picker.count(), 1)
        self.assertIn("Get app from Mac", guide_picker.inner_text())
        guide_picker.click()
        self.page.wait_for_function("() => document.querySelector('#modal-title')?.textContent === 'Get an app from the Mac'")
        self.page.wait_for_selector(".mac-app-row")
        self.page.locator('#modal-foot [data-action="close-modal"]').click()
        self.page.wait_for_function("() => document.querySelector('#modal-title')?.textContent === 'Install an app'")
        self.page.wait_for_selector("[data-pkg-guide]")
        self.assert_clean_console()

    def test_mac_app_picker_returns_installed_app_to_library(self):
        self.open_app()
        self.page.locator('button[data-action="install"]').first.click()
        self.page.wait_for_function("() => document.querySelector('#modal-title')?.textContent === 'Install an app'")
        get_button = self.page.locator('#modal-body [data-action="open-mac-app-picker"]')
        self.assertEqual(get_button.count(), 1)
        self.assertIn("Get app from Mac", get_button.inner_text())

        get_button.click()
        self.page.wait_for_function("() => document.querySelector('#modal-title')?.textContent === 'Get an app from the Mac'")
        self.page.wait_for_selector(".mac-app-row")
        self.assertEqual(self.page.locator(".mac-app-row").count(), 2)
        self.assertIn("Demo.app", self.page.locator("#modal-body").inner_text())
        return_button = self.page.locator("#return-mac-app-btn")
        self.assertTrue(return_button.is_disabled())

        # Cancel returns to the Install dialog.
        self.page.locator('#modal-foot [data-action="close-modal"]').click()
        self.page.wait_for_function("() => document.querySelector('#modal-title')?.textContent === 'Install an app'")

        self.page.locator('#modal-body [data-action="open-mac-app-picker"]').click()
        self.page.wait_for_selector(".mac-app-row")
        self.page.locator("#mac-app-search").fill("Other")
        self.page.wait_for_function("() => document.querySelectorAll('.mac-app-row').length === 1")
        self.assertIn("Other.app", self.page.locator(".mac-app-row").inner_text())
        self.assertTrue(self.page.locator("#return-mac-app-btn").is_disabled())
        self.page.locator("#mac-app-search").fill("")
        self.page.wait_for_function("() => document.querySelectorAll('.mac-app-row').length === 2")

        self.page.locator(".mac-app-row", has_text="Demo.app").click()
        self.page.wait_for_function("() => !document.querySelector('#return-mac-app-btn')?.disabled")
        return_button = self.page.locator("#return-mac-app-btn")
        self.assertIn("Bring app to library", return_button.inner_text())

        # A failed install keeps the picker open and links its saved log.
        self.fail_demo_install = True
        return_button.click()
        self.page.wait_for_selector(".mac-app-return-error", timeout=15000)
        error_box = self.page.locator(".mac-app-return-error")
        self.assertIn("Demo bundle is not valid.", error_box.inner_text())
        log_link = error_box.locator('a[href*="/api/install/logs/"][download]')
        self.assertEqual(log_link.count(), 1)
        self.assertIn(self.failed_log_id, log_link.get_attribute("href"))
        self.assertTrue(self.page.locator('#modal-title').inner_text() == "Get an app from the Mac")
        self.page.wait_for_function("() => document.querySelector('#return-mac-app-btn') && !document.querySelector('#return-mac-app-btn').disabled")
        # Chromium logs the expected 400 response as a resource error.
        self.console_errors = [message for message in self.console_errors if "status of 400" not in message]

        self.fail_demo_install = False
        self.page.locator("#return-mac-app-btn").click()
        self.page.wait_for_function("() => !document.querySelector('#modal-root .modal')", timeout=15000)
        self.page.wait_for_function("() => document.querySelector('#toast-root')?.textContent.includes('Demo was added to your library')")
        _wait_until(lambda: len(self.app.library.list_apps()) == 1, timeout=10, label="returned app in library")
        self.assertEqual(self.mac_downloads, ["/Applications/Demo.app", "/Applications/Demo.app"])
        bundle = self.app.library.bundle_path(self.app.library.list_apps()[0])
        self.assertIsNotNone(bundle)
        self.assertEqual((bundle / "Contents" / "Resources" / "note.txt").read_text(encoding="utf-8"), "demo resource")

        self.page.locator('a[href="#/library"]').click()
        self.page.wait_for_function("() => document.querySelector('#page')?.textContent.includes('Demo')")
        self.assert_clean_console()


if __name__ == "__main__":
    unittest.main()
