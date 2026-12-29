"""Browser UI and fake VNC screen tests.

These tests start the real MacRunner HTTP server on a free local port and
drive it with Playwright Chromium. They skip cleanly when Playwright or its
Chromium browser is not installed.
"""

from __future__ import annotations

import copy
import io
import json
import os
import tarfile
import tempfile
import threading
import time
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from macrunner.installer import InstallError
from macrunner.installjobs import InstallJobManager
from macrunner.launchjobs import LaunchJobManager
from macrunner.preflight import PREFLIGHT_END, PREFLIGHT_MARKER
from macrunner.remote import CommandResult, RemoteError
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
    def __init__(self) -> None:
        self.clipboard_texts: list[str] = []
        self.mac_clipboard_text = ""
        self.clipboard_reads = 0
        self.clipboard_read_error: Exception | None = None

    def copy_to_clipboard(self, text: str) -> None:
        self.clipboard_texts.append(text)

    def read_clipboard(self) -> str:
        self.clipboard_reads += 1
        if self.clipboard_read_error is not None:
            raise self.clipboard_read_error
        return self.mac_clipboard_text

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

    def open_app(self, page=None) -> None:
        target = page or self.page
        url = f"{self.base_url}/?key={self.server.access_key}"
        target.goto(url, wait_until="domcontentloaded")
        target.wait_for_selector("#page h1", timeout=10000)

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

    def test_runtime_backup_and_disk_actions(self):
        backup_id = "20260101-120000-abcdef"
        legacy_id = "20260101-110000-abcde1"
        backups = [
            {
                "id": backup_id,
                "label": "Before update",
                "created_at": "2026-01-01T12:00:00Z",
                "bytes": 1048576,
                "automatic": False,
                "sha256": "a" * 64,
                "disk_format": "qcow2",
            },
            {
                "id": legacy_id,
                "label": "Old copy",
                "created_at": "2026-01-01T11:00:00Z",
                "bytes": 2048,
                "automatic": True,
                "sha256": "",
                "disk_format": "qcow2",
            },
        ]
        disk = {
            "qemu_img": "C:/fake/qemu-img.exe",
            "available": True,
            "disk_format": "qcow2",
            "disk_path": "C:/fake/vm/macOS.qcow2",
            "disk_exists": True,
            "vm_running": False,
            "virtual_size_bytes": 80 * 1024 ** 3,
            "actual_size_bytes": 10 * 1024 ** 3,
            "min_gb": 32,
            "max_gb": 1024,
            "can_check": True,
            "can_compact": True,
            "can_resize": True,
            "reason": "",
        }
        active_operation = {
            "id": "op-1",
            "action": "backup",
            "status": "running",
            "progress": 0.5,
            "bytes_done": 1024,
            "bytes_total": 2048,
            "label": "Before update",
            "message": "Copying disk",
        }
        view = {"canceled": False, "resize_body": None}
        requests: list[tuple[str, str]] = []

        def snapshot(operation=None):
            total = sum(item["bytes"] for item in backups)
            return {
                "ok": True,
                "backups": list(backups),
                "total_bytes": total,
                "dir": "C:/fake/vm/backups",
                "storage": {
                    "used_bytes": total,
                    "keep_count": 3,
                    "limit_bytes": 0,
                    "free_bytes": 100 * 1024 ** 3,
                    "over_limit": False,
                },
                "operation": operation,
            }

        def fulfill(route, payload):
            route.fulfill(status=200, content_type="application/json", body=json.dumps(payload))

        def handle_vm_api(route):
            method = route.request.method
            path = route.request.url.split("?", 1)[0]
            tail = path.split("/api/runtime/vm/", 1)[1]
            requests.append((method, tail))
            if tail == "backups" and method == "GET":
                fulfill(route, snapshot(None if view["canceled"] else active_operation))
                return
            if tail == "backups" and method == "POST":
                fulfill(route, snapshot({
                    "id": "op-create",
                    "action": "backup",
                    "status": "done",
                    "message": "VM disk backup saved: Before update.",
                    "backup": {"id": backup_id, "label": "Before update"},
                }))
                return
            if tail == "backups/cancel" and method == "POST":
                view["canceled"] = True
                fulfill(route, snapshot({
                    "id": "op-1",
                    "action": "backup",
                    "status": "canceled",
                    "message": "The backup was canceled.",
                }))
                return
            if tail == f"backups/{backup_id}/restore" and method == "POST":
                fulfill(route, snapshot({
                    "id": "op-restore",
                    "action": "restore",
                    "status": "done",
                    "message": "The macOS disk was restored from Before update.",
                    "restored": {"id": backup_id, "label": "Before update"},
                }))
                return
            if tail == f"backups/{legacy_id}" and method == "DELETE":
                backups[:] = [item for item in backups if item["id"] != legacy_id]
                fulfill(route, snapshot())
                return
            if tail == "disk" and method == "GET":
                fulfill(route, {"ok": True, "disk": disk})
                return
            if tail == "disk/check" and method == "POST":
                fulfill(route, {"ok": True, "check": {"ok": True, "output": "No errors."}, "disk": disk})
                return
            if tail == "disk/compact" and method == "POST":
                fulfill(route, {
                    "ok": True,
                    "compact": {"reclaimed_bytes": 1048576, "before_bytes": 2097152, "after_bytes": 1048576},
                    "disk": disk,
                })
                return
            if tail == "disk/resize" and method == "POST":
                view["resize_body"] = route.request.post_data_json
                disk["virtual_size_bytes"] = 96 * 1024 ** 3
                fulfill(route, {
                    "ok": True,
                    "resize": {"new_virtual_size_bytes": 96 * 1024 ** 3, "note": "Restart the VM after resizing."},
                    "disk": disk,
                })
                return
            route.continue_()

        self.open_app()
        self.page.route("**/api/runtime/vm/**", handle_vm_api)
        self.page.locator('a.nav-item[href="#/runtime"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
        self.page.wait_for_selector('#runtime-backups-host [data-action="cancel-backup"]')
        self.page.wait_for_selector('#runtime-disk-host [data-action="check-disk"]:not([disabled])')
        self.assertIn("Creating VM disk backup", self.page.locator("#runtime-backups-host").inner_text())

        self.page.locator('#runtime-backups-host [data-action="cancel-backup"]').click()
        self.page.wait_for_function("() => !document.querySelector('#runtime-backups-host [data-action=\"cancel-backup\"]')")
        self.assertIn("The backup was canceled.", self.page.locator("#toast-root").inner_text())
        self.page.wait_for_selector('#runtime-backups-host [data-action="create-backup"]:not([disabled])')
        self.assertIn(("POST", "backups/cancel"), requests)

        before_refresh = sum(1 for method, tail in requests if method == "GET" and tail == "backups")
        self.page.locator('#runtime-backups-host [data-action="refresh-backups"]').click()
        _wait_until(
            lambda: sum(1 for method, tail in requests if method == "GET" and tail == "backups") > before_refresh,
            label="backup refresh request",
        )

        self.page.locator('#runtime-backups-host [data-action="create-backup"]').click()
        self.page.wait_for_function("() => document.querySelector('#toast-root')?.textContent.includes('VM disk backup saved: Before update.')")
        self.assertIn(("POST", "backups"), requests)

        restore_button = self.page.locator('#runtime-backups-host .backup-row').first.locator('[data-action="restore-backup"]')
        restore_button.click()
        self.page.wait_for_selector("#modal-root .modal")
        self.assertEqual(self.page.locator("#modal-title").inner_text(), "Restore this VM disk backup?")
        self.page.locator('#modal-foot [data-action="close-modal"]').click()
        self.page.wait_for_function("() => !document.querySelector('#modal-root .modal')")
        restore_button.click()
        self.page.wait_for_selector('#modal-root [data-action="confirm-restore-backup"]')
        self.page.locator('#modal-root [data-action="confirm-restore-backup"]').click()
        self.page.wait_for_function("() => document.querySelector('#toast-root')?.textContent.includes('The macOS disk was restored from Before update.')")
        self.assertIn(("POST", f"backups/{backup_id}/restore"), requests)

        delete_button = self.page.locator('#runtime-backups-host .backup-row').nth(1).locator('[data-action="delete-backup"]')
        delete_button.click()
        self.page.wait_for_selector("#modal-root .modal")
        self.assertEqual(self.page.locator("#modal-title").inner_text(), "Delete this VM disk backup?")
        self.page.locator('#modal-foot [data-action="close-modal"]').click()
        self.page.wait_for_function("() => !document.querySelector('#modal-root .modal')")
        delete_button.click()
        self.page.wait_for_selector('#modal-root [data-action="confirm-delete-backup"]')
        self.page.locator('#modal-root [data-action="confirm-delete-backup"]').click()
        self.page.wait_for_function("() => document.querySelectorAll('#runtime-backups-host .backup-row').length === 1")
        self.assertIn("VM disk backup deleted.", self.page.locator("#toast-root").inner_text())
        self.assertIn(("DELETE", f"backups/{legacy_id}"), requests)

        self.page.locator('#runtime-disk-host [data-action="check-disk"]').click()
        self.page.wait_for_function("() => document.querySelector('#runtime-disk-host')?.textContent.includes('Disk check passed. No errors were found.')")
        self.assertIn(("POST", "disk/check"), requests)

        self.page.locator('#runtime-disk-host [data-action="compact-disk"]').click()
        self.page.wait_for_selector("#modal-root .modal")
        self.assertEqual(self.page.locator("#modal-title").inner_text(), "Compact the macOS disk?")
        self.page.locator('#modal-root [data-action="confirm-compact-disk"]').click()
        self.page.wait_for_function("() => document.querySelector('#runtime-disk-host')?.textContent.includes('Disk compacted. Reclaimed 1.0 MB (2.0 MB to 1.0 MB).')")
        self.assertIn(("POST", "disk/compact"), requests)

        self.page.locator("#disk-resize-gb").fill("96")
        self.page.locator('#runtime-disk-host [data-action="resize-disk"]').click()
        self.page.wait_for_function("() => document.querySelector('#runtime-disk-host')?.textContent.includes('Disk virtual size is now 96.0 GB. Restart the VM after resizing.')")
        self.assertEqual(view["resize_body"], {"size_gb": 96})
        self.assertIn(("POST", "disk/resize"), requests)
        self.assert_clean_console()

    def test_support_bundle_link_downloads_one_zip(self):
        self.open_app()
        self.page.locator('a.nav-item[href="#/runtime"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
        self.page.wait_for_selector('#bundle-preview-card a[href="/api/support/bundle"][download]')
        link = self.page.locator('#bundle-preview-card a[href="/api/support/bundle"][download]')
        self.assertEqual(link.inner_text().strip(), "Download support bundle")
        with self.page.expect_download() as event:
            link.click()
        download = event.value
        self.assertRegex(download.suggested_filename, r"^macrunner-support-\d{8}-\d{6}\.zip$")
        path = download.path()
        self.assertIsNotNone(path)
        with zipfile.ZipFile(path) as archive:
            names = set(archive.namelist())
            for name in (
                "README.txt",
                "manifest.json",
                "diagnostics.json",
                "preflight.json",
                "preflight_history.json",
                "all_apps_history.json",
                "all_apps_comparison.json",
                "clipboard_status.json",
                "logs/setup.log",
                "logs/vm.log",
                "logs/launch.log",
            ):
                self.assertIn(name, names)
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            self.assertEqual(manifest["file_count"], len(names))
            self.assertEqual([item["path"] for item in manifest["files"]], archive.namelist())
            self.assertEqual(json.loads(archive.read("preflight_history.json").decode("utf-8")), [])
            self.assertEqual(json.loads(archive.read("all_apps_history.json").decode("utf-8")), [])
            all_apps_row = next(item for item in manifest["files"] if item["path"] == "all_apps_history.json")
            self.assertEqual(all_apps_row["entry_count"], 0)
            comparison = json.loads(archive.read("all_apps_comparison.json").decode("utf-8"))
            self.assertFalse(comparison["has_previous"])
            self.assertEqual(comparison["lines"], [])
            comparison_row = next(item for item in manifest["files"] if item["path"] == "all_apps_comparison.json")
            self.assertFalse(comparison_row["has_previous"])
            self.assertEqual(comparison_row["new_failure_count"], 0)
            self.assertEqual(comparison_row["fixed_count"], 0)
            clipboard = json.loads(archive.read("clipboard_status.json").decode("utf-8"))
            self.assertIn("No clipboard status has been saved yet.", clipboard["note"])
        self.assertEqual(
            self.page.locator('#bundle-preview-card button[data-action="open-support-folder"]').inner_text().strip(),
            "Open support folder",
        )
        self.assert_clean_console()

    def test_support_bundle_open_folder_button_saves_and_opens(self):
        self.page.set_viewport_size({"width": 390, "height": 844})
        self.open_app()
        self.page.locator('a.nav-item[href="#/runtime"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
        self.page.wait_for_selector('#bundle-preview-card button[data-action="open-support-folder"]')
        self.assertEqual(
            self.page.evaluate("() => document.documentElement.scrollWidth - window.innerWidth"),
            0,
        )
        with mock.patch("macrunner.server.open_folder_in_file_manager") as opener:
            self.page.locator('#bundle-preview-card button[data-action="open-support-folder"]').click()
            self.page.wait_for_function(
                "() => document.getElementById('toast-root')?.textContent.includes('Support folder opened:')"
            )
        folder = self.data_dir / "support"
        opener.assert_called_once_with(folder)
        self.assertTrue(folder.is_dir())
        bundles = list(folder.glob("macrunner-support-*.zip"))
        self.assertEqual(len(bundles), 1)
        expected_path = str(folder)
        _wait_until(
            lambda: expected_path in self.page.locator("#bundle-preview-card .bundle-folder-path").inner_text(),
            label="support folder path",
        )
        with zipfile.ZipFile(bundles[0]) as archive:
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            names = archive.namelist()
        self.assertEqual([item["path"] for item in manifest["files"]], names)
        self.assert_clean_console()

    def test_daily_use_settings_ui(self):
        class UnsupportedRegistry:
            def supported(self) -> bool:
                return False

            def read(self):
                raise AssertionError("read must not run")

            def write(self, _command):
                raise AssertionError("write must not run")

            def delete(self):
                raise AssertionError("delete must not run")

        startup_patch = mock.patch("macrunner.startup.default_registry", return_value=UnsupportedRegistry())
        startup_patch.start()
        self.addCleanup(startup_patch.stop)
        self.open_app()
        self.page.locator('a.nav-item[href="#/runtime"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
        self.page.wait_for_selector("#f-auto-start-vm")
        for selector in ("#f-auto-start-vm", "#f-auto-connect-display", "#f-stop-vm-on-exit"):
            self.assertFalse(self.page.locator(selector).is_checked(), selector)
        self.page.wait_for_selector("#f-start-at-sign-in")
        self.assertTrue(self.page.locator("#f-start-at-sign-in").is_disabled())
        self.assertIn("Windows only", self.page.locator("#f-start-at-sign-in").locator("xpath=ancestor::div[@class='daily-option']").inner_text())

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

    def test_start_at_sign_in_setting_saves_with_windows_registry(self):
        class FakeRegistry:
            def __init__(self) -> None:
                self.value = None
                self.writes = []

            def supported(self) -> bool:
                return True

            def read(self):
                return self.value

            def write(self, command: str) -> None:
                self.writes.append(command)
                self.value = command

            def delete(self) -> None:
                self.value = None

        registry = FakeRegistry()
        with mock.patch("macrunner.startup.default_registry", return_value=registry):
            self.open_app()
            self.page.locator('a.nav-item[href="#/runtime"]').click()
            self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
            self.page.wait_for_selector("#f-start-at-sign-in")
            self.assertFalse(self.page.locator("#f-start-at-sign-in").is_disabled())
            self.assertFalse(self.page.locator("#f-start-at-sign-in").is_checked())
            self.assertIn("tray", self.page.locator("#f-start-at-sign-in").locator("xpath=ancestor::div[@class='daily-option']").inner_text())

            self.page.locator("#f-start-at-sign-in").check()
            self.page.locator("#save-settings-btn").click()
            self.page.wait_for_function("() => document.querySelector('#toast-root')?.textContent.includes('Runtime settings saved.')")
            _wait_until(lambda: self.app.config_store.load()["runtime"]["start_at_sign_in"] is True, label="sign-in setting saved")
            self.assertIsNotNone(registry.value)
            self.assertIn("serve --tray --no-browser", registry.value)
            self.page.wait_for_function("() => document.querySelector('#f-start-at-sign-in')?.checked === true")
            self.assertIn("tray icon and sign-in item update when you save", self.page.locator("#f-start-at-sign-in").locator("xpath=ancestor::div[@class='daily-option']").inner_text())

            self.page.locator("#f-start-at-sign-in").uncheck()
            self.page.locator("#save-settings-btn").click()
            _wait_until(lambda: self.app.config_store.load()["runtime"]["start_at_sign_in"] is False, label="sign-in setting removed")
            self.assertIsNone(registry.value)
            self.page.wait_for_function("() => document.querySelector('#f-start-at-sign-in')?.checked === false")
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


class BrowserRuntimeActionsTests(BrowserTestBase):
    def configure_app(self) -> None:
        self.setup = FakeSetupProvisioner(self.app.provisioner.vm_dir, ready=True)
        self.app.provisioner = self.setup
        self.app.runtime.provisioner = self.setup
        self.app.runtime.doctor = _fake_doctor

    def test_runtime_page_actions_and_helpers(self):
        self.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.base_url)
        qemu_running = {"value": False}
        self.app.qemu.status = lambda config=None: _qemu_status(running=qemu_running["value"])
        calls = {"test": 0, "start": 0, "stop": 0}

        def fake_test():
            calls["test"] += 1
            return {
                "online": True,
                "mode": "qemu",
                "summary": "Mac is online",
                "reason": "",
                "macos": {"version": "14.5", "arch": "arm64", "hostname": "mac-test"},
                "vm": {"running": qemu_running["value"], "setup_ready": True},
                "ssh": {"configured": True, "user": "macrunner", "host": "127.0.0.1", "port": 2222},
                "display": {"ready": False, "reason": ""},
            }

        def fake_start():
            calls["start"] += 1
            qemu_running["value"] = True
            return {"already_running": False}

        def fake_stop(timeout=None):
            calls["stop"] += 1
            qemu_running["value"] = False
            return {"was_running": True, "forced": False, "shutdown": "clean"}

        self.app.runtime.test_connection = fake_test
        self.app.runtime.start_vm = fake_start
        self.app.runtime.stop_vm = fake_stop
        public_key = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAITestKey macrunner"
        key_path = str(self.data_dir / "ssh" / "macrunner_ed25519")
        created = {"exists": True, "created": True, "key_path": key_path, "public_key": public_key}
        with mock.patch("macrunner.server.ensure_ssh_key", return_value=created):
            self.open_app()
            self.page.locator('a.nav-item[href="#/runtime"]').click()
            self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
            self.page.wait_for_selector("#runtime-form")
            self.page.wait_for_selector('#runtime-live-panel [data-action="start-vm"]')

            self.page.locator("#test-runtime-btn").click()
            self.page.wait_for_function(
                "() => document.querySelector('#toast-root')?.textContent.includes('Connected to macOS 14.5 (arm64) on mac-test.')"
            )
            self.assertEqual(calls["test"], 1)

            self.page.locator('#runtime-live-panel [data-action="start-vm"]').click()
            self.page.wait_for_function(
                "() => document.querySelector('#toast-root')?.textContent.includes('Starting the macOS VM.')"
            )
            self.page.wait_for_selector('#runtime-live-panel [data-action="stop-vm"]')
            self.assertEqual(calls["start"], 1)

            self.page.locator('#runtime-live-panel [data-action="stop-vm"]').click()
            self.page.wait_for_function(
                "() => document.querySelector('#toast-root')?.textContent.includes('The macOS VM shut down cleanly.')"
            )
            self.page.wait_for_selector('#runtime-live-panel [data-action="start-vm"]')
            self.assertEqual(calls["stop"], 1)

            self.page.wait_for_selector('#ssh-key-host [data-action="create-ssh-key"]')
            self.page.locator('#ssh-key-host [data-action="create-ssh-key"]').click()
            self.page.wait_for_function(
                "() => document.querySelector('#toast-root')?.textContent.includes('SSH key created and saved in Runtime settings.')"
            )
            self.page.wait_for_selector('#ssh-key-host [data-action="copy-ssh-key"]')
            self.assertEqual(self.page.locator("#f-ssh-key").input_value(), key_path)
            self.page.locator('#ssh-key-host [data-action="copy-ssh-key"]').click()
            self.page.wait_for_function(
                "() => document.querySelector('#toast-root')?.textContent.includes('Public key copied.')"
            )
            self.assertEqual(self.page.evaluate("navigator.clipboard.readText()"), public_key)

            self.page.wait_for_selector('#first-boot-host [data-action="copy-first-boot"]')
            first_boot_copy = self.page.locator('#first-boot-host [data-action="copy-first-boot"]').first
            self.assertEqual(first_boot_copy.get_attribute("data-command-id"), "vm-start")
            first_boot_copy.click()
            self.page.wait_for_function(
                "() => document.querySelector('#toast-root')?.textContent.includes('Command copied.')"
            )
            self.assertEqual(self.page.evaluate("navigator.clipboard.readText()"), "macrunner vm start")
            self.assert_clean_console()


class BrowserMacPickerTests(BrowserTestBase):
    def configure_app(self) -> None:
        self.setup = FakeSetupProvisioner(self.app.provisioner.vm_dir, ready=True)
        self.app.provisioner = self.setup
        self.app.runtime.provisioner = self.setup
        self.app.qemu.status = lambda config=None: _qemu_status(running=True)
        self.host = FakeHost()
        self.host.list_mac_apps = lambda: {
            "apps": [
                {
                    "name": "Demo.app",
                    "path": "/Applications/Demo.app",
                    "folder": "/Applications",
                    "modified_at": "2026-12-23T12:00:00Z",
                }
            ],
            "count": 1,
            "truncated": False,
        }
        self.app.runtime.get_host = lambda *args, **kwargs: self.host
        self.app.runtime.doctor = _fake_doctor

    def test_runtime_transfer_card_picker_does_not_open_install_dialog(self):
        self.open_app()
        self.page.locator('a.nav-item[href="#/runtime"]').click()
        self.page.wait_for_selector("#runtime-transfer-host #transfer-card")
        self.page.wait_for_selector('#runtime-transfer-host [data-action="open-mac-app-picker"]:not([disabled])')
        button = self.page.locator('#runtime-transfer-host [data-action="open-mac-app-picker"]')
        self.assertIn("Get app from Mac", button.inner_text())
        button.click()
        self.page.wait_for_function("() => document.querySelector('#modal-title')?.textContent === 'Get an app from the Mac'")
        self.page.wait_for_selector(".mac-app-row")
        self.assertEqual(self.page.locator(".mac-app-row").count(), 1)
        self.page.locator('#modal-foot [data-action="close-modal"]').click()
        self.page.wait_for_function("() => !document.querySelector('#modal-root .modal')")
        self.page.wait_for_timeout(150)
        self.assertEqual(self.page.locator("#modal-root .modal").count(), 0)
        self.assert_clean_console()


class BrowserStorageTests(BrowserTestBase):
    def configure_app(self) -> None:
        self.setup = FakeSetupProvisioner(self.app.provisioner.vm_dir, ready=False)
        self.app.provisioner = self.setup
        self.app.runtime.provisioner = self.setup
        self.app.qemu.status = lambda config=None: _qemu_status(running=False)
        self.app.runtime.doctor = _fake_doctor

    def begin_upload(self, filename, data=b"partial", *, kind="file", total=None):
        created = self.app.uploads.create(kind, filename)
        session_id = created["session_id"]
        relative = "Contents/Info.plist" if kind == "folder" else None
        self.app.uploads.write_chunk(
            session_id,
            relative,
            0,
            io.BytesIO(data),
            len(data),
            total=len(data) if total is None else total,
        )
        return session_id

    def open_runtime_storage(self, page=None) -> None:
        target = page or self.page
        self.open_app(target)
        target.locator('a.nav-item[href="#/runtime"]').click()
        target.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
        target.wait_for_selector("#runtime-storage-host #storage-card")
        target.wait_for_selector("#runtime-storage-host #active-uploads")

    def new_tab(self):
        page = self.context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        return page, errors

    def age_upload(self, session_id, hours=2):
        session_dir = self.data_dir / "tmp" / "uploads" / session_id
        stamp = time.time() - hours * 3600
        os.utime(session_dir, (stamp, stamp))
        return session_dir.stat().st_mtime

    def age_upload_tree(self, session_id, hours=48):
        session_dir = self.data_dir / "tmp" / "uploads" / session_id
        stamp = time.time() - hours * 3600
        for root, dirs, files in os.walk(session_dir, topdown=False):
            base = Path(root)
            for name in [*files, *dirs]:
                try:
                    os.utime(base / name, (stamp, stamp))
                except OSError:
                    pass
        os.utime(session_dir, (stamp, stamp))
        return session_dir

    def test_active_uploads_card_lists_sessions_with_size_and_age(self):
        file_id = self.begin_upload("Report.dmg", b"hello", total=100)
        folder_id = self.begin_upload("My.app", b"<plist/>", kind="folder")
        self.open_runtime_storage()

        rows = self.page.locator("#storage-card #active-uploads .active-upload-row")
        self.assertEqual(rows.count(), 2)
        file_row = self.page.locator(f'#storage-card .active-upload-row[data-upload-session="{file_id}"]')
        self.assertEqual(file_row.get_attribute("data-upload-size"), "5")
        file_text = file_row.inner_text()
        self.assertIn("Report.dmg", file_text)
        self.assertIn("Size 5 B", file_text)
        self.assertIn("Age ", file_text)
        self.assertIn("Expires ", file_text)
        folder_row = self.page.locator(f'#storage-card .active-upload-row[data-upload-session="{folder_id}"]')
        self.assertEqual(folder_row.get_attribute("data-upload-size"), "8")
        folder_text = folder_row.inner_text()
        self.assertIn("My.app", folder_text)
        self.assertIn("Folder", folder_text)
        self.assertIn("Size 8 B", folder_text)
        self.assert_clean_console()

    def test_active_upload_row_shows_expiry_time(self):
        session_id = self.begin_upload("Long.dmg", b"abc", total=10)
        mtime = self.age_upload(session_id, hours=2)
        expires = mtime + self.app.uploads.max_age_hours * 3600
        expected_iso = (
            datetime.fromtimestamp(expires, timezone.utc)
            .replace(microsecond=0)
            .isoformat()
            .replace("+00:00", "Z")
        )
        self.open_runtime_storage()

        row = self.page.locator(f'#storage-card .active-upload-row[data-upload-session="{session_id}"]')
        self.assertEqual(row.count(), 1)
        expires_el = row.locator("time[data-upload-expires]")
        self.assertEqual(expires_el.get_attribute("datetime"), expected_iso)
        self.assertEqual(expires_el.get_attribute("data-upload-expires"), expected_iso)
        expected_text = self.page.evaluate(
            """(iso) => new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" })""",
            expected_iso,
        )
        self.assertEqual(expires_el.inner_text().strip(), expected_text)
        self.assertIn("Expires", row.inner_text())
        self.assert_clean_console()

    def test_remove_now_button_deletes_upload_session(self):
        session_id = self.begin_upload("Remove.dmg", b"123456", total=20)
        session_dir = self.data_dir / "tmp" / "uploads" / session_id
        self.open_runtime_storage()

        row = self.page.locator(f'#storage-card .active-upload-row[data-upload-session="{session_id}"]')
        button = row.locator('button[data-action="remove-active-upload"]')
        self.assertEqual(button.inner_text().strip(), "Remove now")
        button.click()
        self.page.wait_for_function("() => !document.querySelector('#storage-card .active-upload-row')")
        self.assertFalse(session_dir.exists())
        self.assertIn("No active upload sessions.", self.page.locator("#active-uploads").inner_text())
        self.page.wait_for_function("() => document.querySelector('#toast-root')?.textContent.includes('Removed Remove.dmg')")
        self.assert_clean_console()

    def test_resume_abandoned_upload_from_data_folder_card(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr(
                "Demo.app/Contents/Info.plist",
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
            )
            archive.writestr("Demo.app/Contents/MacOS/Demo", "#!/bin/sh\necho demo\n")
        data = buffer.getvalue()
        partial = data[: len(data) // 2]
        created = self.app.uploads.create("file", "Resume Demo.zip")
        session_id = created["session_id"]
        self.app.uploads.write_chunk(session_id, None, 0, io.BytesIO(partial), len(partial), total=len(data))
        source = self.data_dir / "Resume Demo.zip"
        source.write_bytes(data)

        self.open_runtime_storage()
        row = self.page.locator(f'#storage-card .active-upload-row[data-upload-session="{session_id}"]')
        resume = row.locator('button[data-action="resume-active-upload"]')
        self.assertEqual(resume.inner_text().strip(), "Resume")
        self.assertTrue(resume.is_visible())
        self.assertFalse(resume.is_disabled())
        with self.page.expect_file_chooser() as chooser_info:
            resume.click()
        chooser_info.value.set_files(str(source))
        self.page.wait_for_selector('[data-action="launch-from-job"]', timeout=15000)
        self.assertIn("Installed", self.page.locator("#modal-body").inner_text())
        self.assertIn("1 of 1 installed", self.page.locator("#modal-foot").inner_text())
        _wait_until(lambda: len(self.app.library.list_apps()) == 1, timeout=10, label="resumed app in library")
        self.assertFalse((self.data_dir / "tmp" / "uploads" / session_id).exists())
        self.page.locator('#modal-foot [data-action="close-modal"]').click()
        self.page.wait_for_function("() => !document.querySelector('#modal-root .modal')")
        self.page.wait_for_function(
            "(id) => !document.querySelector('#storage-card .active-upload-row[data-upload-session=\"' + id + '\"]')",
            arg=session_id,
        )
        self.assert_clean_console()

    def test_in_use_rows_follow_running_jobs_and_free_up(self):
        install_id = "a" * 24
        transfer_id = "b" * 24
        self.open_app()
        page = self.context.new_page()
        try:
            page.route(
                f"{self.base_url}/harness",
                lambda route: route.fulfill(
                    status=200,
                    content_type="text/html",
                    body='<!doctype html><html><body><main id="main"><div id="runtime-storage-host"></div></main></body></html>',
                ),
            )
            page.goto(f"{self.base_url}/harness")
            page.evaluate(
                r"""async (ids) => {
              const { createStorageController } = await import("/static/storage.js");
              const nowIso = new Date().toISOString();
              const makeSession = (id, filename, expires) => ({
                session_id: id, kind: "file", filename, bytes: 1024, file_count: 1,
                created_at: nowIso, last_activity_at: nowIso, expires_at: expires, age_seconds: 30,
                in_use: false, job_name: "",
              });
              const sessions = [
                makeSession(ids.installId, "Install.dmg", "2026-12-27T00:00:00Z"),
                makeSession(ids.transferId, "Transfer.zip", "2026-12-27T01:00:00Z"),
              ];
              const state = {
                storage: null, storageLoading: false, storageBusy: false, storageUploadBusy: "",
                storageError: "", storageSelected: null,
                install: {
                  running: true,
                  jobs: [{ id: "j1", name: "Install.dmg", status: "uploading", statusText: "Uploading Install.dmg…", progress: 0.35, sessionId: ids.installId }],
                  currentSessionId: ids.installId,
                },
                transfer: {
                  busy: true, mode: "send", progress: 0.4, text: "Uploading Transfer.zip…", error: "", result: "",
                  folder: "MacRunner", remotePath: "", sessionId: ids.transferId, fileName: "Transfer.zip",
                },
                modal: null,
              };
              const calls = [];
              const api = async (path, options = {}) => {
                const method = options.method || "GET";
                calls.push([method, path]);
                if (method === "DELETE") {
                  const id = path.split("/").pop();
                  const remaining = state.storage.active_uploads.filter((item) => item.session_id !== id);
                  state.storage = {
                    ...state.storage,
                    active_uploads: remaining,
                    active_uploads_bytes: remaining.reduce((sum, item) => sum + item.bytes, 0),
                  };
                  return { ok: true, filename: id === ids.installId ? "Install.dmg" : "Transfer.zip", removed_bytes: 1024, snapshot: state.storage };
                }
                return { ok: true, data_dir: "", total_reclaimable_bytes: 0, items: [], active_uploads: sessions, active_uploads_bytes: 2048 };
              };
              const controller = createStorageController({
                state, api,
                esc: (value) => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;").replaceAll("'", "&#39;"),
                icon: () => "",
                fmtBytes: (value) => `${Math.round(Number(value) || 0)} B`,
                fmtDateTime: () => "Dec 27, 2026, 12:00 AM",
                toast: () => {},
                showError: () => {},
                modalShell: () => ({}),
                openModal: () => {},
                closeModal: () => {},
              });
              document.getElementById("runtime-storage-host").addEventListener("click", (event) => {
                const button = event.target.closest?.('button[data-action="remove-active-upload"]');
                if (button && !button.disabled) controller.removeActiveUpload(button.dataset.sessionId);
              });
              window.__storageHarness = { state, controller, calls };
              await controller.loadStorage();
            }""",
                {"installId": install_id, "transferId": transfer_id},
            )
            install_row = page.locator(f'#storage-card .active-upload-row[data-upload-session="{install_id}"]')
            transfer_row = page.locator(f'#storage-card .active-upload-row[data-upload-session="{transfer_id}"]')
            self.assertIn("In use by Install.dmg", install_row.inner_text())
            self.assertIn("In use by Transfer.zip", transfer_row.inner_text())
            install_button = install_row.locator('button[data-action="remove-active-upload"]')
            self.assertEqual(install_button.inner_text().strip(), "In use")
            self.assertTrue(install_button.is_disabled())
            self.assertTrue(transfer_row.locator('button[data-action="remove-active-upload"]').is_disabled())
            self.assertEqual(install_row.locator("[data-upload-progress-text]").inner_text().strip(), "Uploading Install.dmg…")
            self.assertEqual(
                install_row.locator("[data-upload-progress-bar] span").evaluate("(el) => el.style.width"),
                "35%",
            )
            self.assertEqual(transfer_row.locator("[data-upload-progress-text]").inner_text().strip(), "Uploading Transfer.zip…")
            self.assertEqual(
                transfer_row.locator("[data-upload-progress-bar] span").evaluate("(el) => el.style.width"),
                "40%",
            )
            self.assertEqual(install_row.locator('button[data-action="cancel-active-upload"]').inner_text().strip(), "Cancel")
            self.assertTrue(transfer_row.locator('button[data-action="cancel-active-upload"]').is_visible())

            page.evaluate("(id) => window.__storageHarness.controller.removeActiveUpload(id)", install_id)
            self.assertEqual(
                page.evaluate("() => window.__storageHarness.calls"),
                [["GET", "/api/runtime/storage"]],
            )

            page.evaluate(
                """() => {
                  const harness = window.__storageHarness;
                  harness.state.install.running = false;
                  harness.state.install.jobs[0].status = "done";
                  harness.state.install.jobs[0].sessionId = null;
                  harness.controller.refreshStorageDom();
                }"""
            )
            self.assertEqual(install_button.inner_text().strip(), "Remove now")
            self.assertFalse(install_button.is_disabled())
            self.assertFalse(install_button.get_attribute("title"))
            self.assertNotIn("In use", install_row.inner_text())
            self.assertIn("In use by Transfer.zip", transfer_row.inner_text())
            install_button.click()
            page.wait_for_function(
                "(id) => !document.querySelector('#storage-card .active-upload-row[data-upload-session=\"' + id + '\"]')",
                arg=install_id,
            )
            self.assertIn("In use by Transfer.zip", transfer_row.inner_text())

            page.evaluate(
                """() => {
                  const harness = window.__storageHarness;
                  harness.state.transfer.busy = false;
                  harness.state.transfer.sessionId = "";
                  harness.controller.refreshStorageDom();
                }"""
            )
            transfer_button = transfer_row.locator('button[data-action="remove-active-upload"]')
            self.assertEqual(transfer_button.inner_text().strip(), "Remove now")
            self.assertFalse(transfer_button.is_disabled())
            self.assertNotIn("In use", transfer_row.inner_text())
            transfer_button.click()
            page.wait_for_function("() => document.querySelector('#active-uploads')?.textContent.includes('No active upload sessions.') || !document.querySelector('#storage-card .active-upload-row')")
            calls = page.evaluate("() => window.__storageHarness.calls")
            self.assertIn(["DELETE", f"/api/runtime/storage/uploads/{install_id}"], calls)
            self.assertIn(["DELETE", f"/api/runtime/storage/uploads/{transfer_id}"], calls)
            self.assertEqual(page.evaluate("() => window.__storageHarness.calls").count(["GET", "/api/runtime/storage"]), 1)
        finally:
            page.close()
        self.assert_clean_console()

    def test_batch_install_jobs_show_one_progress_line_and_cancel_all_confirmation(self):
        first_id = "c" * 24
        second_id = "d" * 24
        self.open_app()
        page = self.context.new_page()
        try:
            page.route(
                f"{self.base_url}/harness",
                lambda route: route.fulfill(
                    status=200,
                    content_type="text/html",
                    body='<!doctype html><html><body><main id="main"><div id="runtime-storage-host"></div><div id="modal-root"></div></main></body></html>',
                ),
            )
            page.goto(f"{self.base_url}/harness")
            page.evaluate(
                r"""async (ids) => {
              const { createStorageController } = await import("/static/storage.js");
              const nowIso = new Date().toISOString();
              const makeSession = (id, filename, expires) => ({
                session_id: id, kind: "file", filename, bytes: 1024, file_count: 1,
                created_at: nowIso, last_activity_at: nowIso, expires_at: expires, age_seconds: 30,
                in_use: true, job_name: filename, job_kind: "install",
              });
              const sessions = [
                makeSession(ids.firstId, "First.dmg", "2026-12-27T00:00:00Z"),
                makeSession(ids.secondId, "Second.dmg", "2026-12-27T01:00:00Z"),
              ];
              const state = {
                storage: null, storageLoading: false, storageBusy: false, storageUploadBusy: "",
                storageCancelBusy: "", storageError: "", storageSelected: null,
                install: {
                  running: true, currentSessionId: "", cancellable: false,
                  jobs: [
                    { id: "j1", name: "First.dmg", status: "uploading", statusText: "Uploading First.dmg…", progress: 0.2, sessionId: ids.firstId },
                    { id: "j2", name: "Second.dmg", status: "uploading", statusText: "Uploading Second.dmg…", progress: 0.6, sessionId: ids.secondId },
                  ],
                },
                transfer: { busy: false, sessionId: "", fileName: "", progress: 0, text: "" },
                modal: null,
              };
              const calls = [];
              const canceled = [];
              const toasts = [];
              const api = async (path, options = {}) => {
                const method = options.method || "GET";
                calls.push([method, path]);
                if (method === "GET" && path === "/api/runtime/storage") {
                  const remaining = sessions.filter((item) => !canceled.includes(item.session_id));
                  return { ok: true, data_dir: "", total_reclaimable_bytes: 0, items: [], active_uploads: remaining, active_uploads_bytes: remaining.length * 1024 };
                }
                return { ok: true };
              };
              const esc = (value) => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;").replaceAll("'", "&#39;");
              const controller = createStorageController({
                state, api, esc,
                icon: () => "",
                fmtBytes: (value) => `${Math.round(Number(value) || 0)} B`,
                fmtDateTime: () => "Dec 27, 2026, 12:00 AM",
                toast: (message, kind) => { toasts.push({ message, kind }); },
                showError: () => {},
                modalShell: (options) => `<div class="modal" role="dialog"><h2 id="modal-title">${esc(options.title)}</h2><div id="modal-body">${options.body}</div><div id="modal-foot">${options.footer}</div></div>`,
                openModal: (html) => { document.getElementById("modal-root").innerHTML = html; state.modal = { type: "confirm" }; },
                closeModal: () => { document.getElementById("modal-root").innerHTML = ""; state.modal = null; },
                cancelUploadJob: async (sessionId) => { canceled.push(sessionId); return { handled: true }; },
                cancelAllJobs: async () => {
                  const ids = sessions.map((item) => item.session_id);
                  for (const id of ids) {
                    if (!canceled.includes(id)) canceled.push(id);
                  }
                  return { ok: true, canceled: ids.length, job_ids: ["j1", "j2"], session_ids: ids };
                },
              });
              document.addEventListener("click", (event) => {
                const button = event.target.closest?.("button[data-action]");
                if (!button || button.disabled) return;
                if (button.dataset.action === "cancel-all-install-jobs") controller.openCancelAllDialog();
                else if (button.dataset.action === "confirm-cancel-all-uploads") controller.cancelAllInstallJobs();
                else if (button.dataset.action === "close-modal") { document.getElementById("modal-root").innerHTML = ""; state.modal = null; }
              });
              window.__batchHarness = { state, controller, calls, canceled, toasts };
              await controller.loadStorage();
            }""",
                {"firstId": first_id, "secondId": second_id},
            )
            batch = page.locator("#storage-card [data-upload-batch]")
            self.assertEqual(batch.count(), 1)
            self.assertEqual(batch.get_attribute("data-upload-batch-count"), "2")
            batch_text = batch.inner_text()
            self.assertIn("Install jobs (2)", batch_text)
            self.assertIn("Installing 2 jobs · 40%", batch_text)
            self.assertEqual(batch.locator("[data-upload-progress-text]").count(), 1)
            self.assertEqual(batch.locator("[data-upload-progress-bar] span").evaluate("(el) => el.style.width"), "40%")
            cancel_all = batch.locator('button[data-action="cancel-all-install-jobs"]')
            self.assertEqual(cancel_all.inner_text().strip(), "Cancel all")
            for session_id in (first_id, second_id):
                row = page.locator(f'#storage-card .active-upload-row[data-upload-session="{session_id}"]')
                self.assertIn("In use by", row.inner_text())
                self.assertFalse(row.locator("[data-upload-job]").is_visible())
                self.assertFalse(row.locator('button[data-action="cancel-active-upload"]').is_visible())
                remove = row.locator('button[data-action="remove-active-upload"]')
                self.assertEqual(remove.inner_text().strip(), "In use")
                self.assertTrue(remove.is_disabled())

            page.evaluate(
                """() => {
                  const harness = window.__batchHarness;
                  window.__batchNode = document.querySelector('#storage-card [data-upload-batch]');
                  harness.state.install.jobs[0].progress = 0.8;
                  harness.state.install.jobs[1].progress = 0.6;
                  harness.controller.refreshStorageDom();
                }"""
            )
            self.assertEqual(page.evaluate("() => window.__batchNode === document.querySelector('#storage-card [data-upload-batch]')"), True)
            self.assertIn("Installing 2 jobs · 70%", batch.locator("[data-upload-progress-text]").inner_text())
            self.assertEqual(batch.locator("[data-upload-progress-bar] span").evaluate("(el) => el.style.width"), "70%")

            cancel_all.click()
            page.wait_for_function("() => document.querySelector('#modal-title')?.textContent === 'Cancel all install jobs?'")
            modal_text = page.locator("#modal-body").inner_text()
            self.assertIn("First.dmg", modal_text)
            self.assertIn("Second.dmg", modal_text)
            self.assertEqual(page.evaluate("() => window.__batchHarness.canceled"), [])
            page.locator('#modal-foot [data-action="close-modal"]').click()
            self.assertEqual(page.evaluate("() => window.__batchHarness.canceled"), [])

            cancel_all.click()
            page.wait_for_selector('[data-action="confirm-cancel-all-uploads"]')
            page.locator('[data-action="confirm-cancel-all-uploads"]').click()
            page.wait_for_function(
                "() => window.__batchHarness.toasts.some((item) => item.message === 'Canceled 2 jobs. The upload sessions are free.')"
            )
            self.assertEqual(page.evaluate("() => window.__batchHarness.canceled"), [first_id, second_id])
            page.wait_for_function("() => !document.querySelector('#storage-card [data-upload-batch]')")
            page.wait_for_function("() => !document.querySelector('#storage-card .active-upload-row')")
            self.assertEqual(page.evaluate("() => window.__batchHarness.state.storage.active_uploads"), [])
            self.assertEqual(page.evaluate("() => window.__batchHarness.calls.filter(([m, p]) => m === 'POST' && p.endsWith('/cancel'))"), [])
        finally:
            page.close()
        self.assert_clean_console()

    def test_batch_background_install_jobs_cancel_all_through_real_server(self):
        entered = threading.Event()
        lock = threading.Lock()
        seen: set[str] = set()

        def fake_install(target, move_source=False, log=None, progress=None, cancel=None):
            name = Path(target).name
            with lock:
                seen.add(name)
                if len(seen) >= 2:
                    entered.set()
            deadline = time.time() + 8
            while time.time() < deadline:
                if callable(cancel):
                    cancel()
                if progress:
                    progress(0.5, f"Installing {name}…")
                time.sleep(0.03)
            return {"app": {"id": "abc123abc123", "name": "Batch", "bundle_name": "Batch.app"}, "warnings": []}

        first_id = self.begin_upload("Batch One.dmg", b"one", total=3)
        second_id = self.begin_upload("Batch Two.dmg", b"two", total=3)
        session_ids = [first_id, second_id]
        with mock.patch.object(self.app.installer, "install_path", side_effect=fake_install):
            jobs = [self.app.install_jobs.start(session_id) for session_id in session_ids]
            try:
                self.assertTrue(entered.wait(3))
                self.open_app()
                self.page.wait_for_selector("#modal-root .modal", timeout=10000)
                self.assertIn("Hide", self.page.locator("#modal-foot").inner_text())
                self.page.locator('#modal-foot [data-action="close-modal"]').click()
                self.page.wait_for_function("() => !document.querySelector('#modal-root .modal')")
                self.page.locator('a.nav-item[href="#/runtime"]').click()
                self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
                self.page.wait_for_selector("#runtime-storage-host #storage-card")
                self.page.wait_for_selector("#runtime-storage-host #active-uploads")
                batch = self.page.locator("#storage-card [data-upload-batch]")
                batch.wait_for(timeout=5000)
                self.assertEqual(batch.get_attribute("data-upload-batch-count"), "2")
                self.assertIn("Installing 2 jobs · 50%", batch.inner_text())
                for session_id in session_ids:
                    row = self.page.locator(f'#storage-card .active-upload-row[data-upload-session="{session_id}"]')
                    self.assertIn("In use by Batch", row.inner_text())
                    self.assertFalse(row.locator('button[data-action="cancel-active-upload"]').is_visible())
                    remove = row.locator('button[data-action="remove-active-upload"]')
                    self.assertEqual(remove.inner_text().strip(), "In use")
                    self.assertTrue(remove.is_disabled())

                batch.locator('button[data-action="cancel-all-install-jobs"]').click()
                self.page.wait_for_function(
                    "() => document.querySelector('#modal-title')?.textContent === 'Cancel all install jobs?'"
                )
                self.page.locator('[data-action="confirm-cancel-all-uploads"]').click()
                self.page.wait_for_function(
                    "() => document.querySelector('#toast-root')?.textContent.includes('Canceled 2 jobs. The upload sessions are free.')",
                    timeout=10000,
                )
                self.page.wait_for_function("() => !document.querySelector('#storage-card [data-upload-batch]')")
                self.page.wait_for_function("() => !document.querySelector('#storage-card .active-upload-row')")
                for job, session_id in zip(jobs, session_ids):
                    final = self.app.install_jobs.wait(job["id"], 5) or {}
                    self.assertEqual(final.get("status"), "canceled")
                    self.assertFalse((self.data_dir / "tmp" / "uploads" / session_id).exists())
            finally:
                for session_id in session_ids:
                    self.app.install_jobs.cancel_session(session_id)
        self.assert_clean_console()

    def test_transfer_job_shows_in_use_row_in_app_and_frees_after_end(self):
        started = threading.Event()
        release = threading.Event()
        host = mock.Mock()

        def fake_send(source, folder="MacRunner"):
            started.set()
            self.assertTrue(release.wait(8))
            return {
                "filename": "Wiring.zip",
                "folder": folder,
                "remote_path": "~/MacRunner/Wiring.zip",
                "size_bytes": 9,
            }

        host.send_file.side_effect = fake_send
        with mock.patch.object(self.app.runtime, "require_online"), mock.patch.object(
            self.app.runtime, "get_host", return_value=host
        ):
            try:
                self.open_runtime_storage()
                self.page.wait_for_selector("#transfer-card")
                self.page.set_input_files(
                    "#transfer-file-input",
                    {"name": "Wiring.zip", "mimeType": "application/zip", "buffer": b"zip-bytes"},
                )
                self.assertTrue(started.wait(5))
                self.page.wait_for_function(
                    """() => Array.from(document.querySelectorAll('#storage-card .active-upload-row'))
                      .some((row) => row.textContent.includes('Wiring.zip') && row.textContent.includes('In use by Wiring.zip'))""",
                    timeout=5000,
                )
                row = self.page.locator("#storage-card .active-upload-row").filter(has_text="Wiring.zip")
                button = row.locator('button[data-action="remove-active-upload"]')
                self.assertEqual(button.inner_text().strip(), "In use")
                self.assertTrue(button.is_disabled())
                active = self.app.uploads.active_sessions()
                self.assertEqual(len(active), 1)
                self.assertTrue(active[0]["in_use"])
                self.assertEqual(active[0]["job_name"], "Wiring.zip")
                with self.assertRaises(AppError) as ctx:
                    self.app.uploads.remove_session(active[0]["session_id"])
                self.assertEqual(ctx.exception.code, "upload_in_use")
                self.assertEqual(ctx.exception.status, 409)
            finally:
                release.set()
        self.page.wait_for_function(
            "() => !document.querySelector('#storage-card .active-upload-row')",
            timeout=10000,
        )
        self.assertEqual(self.app.uploads.active_sessions(), [])
        self.assert_clean_console()

    def test_cleanup_reports_skipped_in_use_upload_session(self):
        keep_id = self.begin_upload("Running job.dmg", b"busy", total=100)
        keep_dir = self.age_upload_tree(keep_id, 48)
        self.app.uploads.claim_owner(keep_id, "Running job.dmg")
        drop_id = self.begin_upload("Old upload.dmg", b"old", total=100)
        drop_dir = self.age_upload_tree(drop_id, 48)
        self.open_runtime_storage()

        self.assertIn("Abandoned upload sessions", self.page.locator("#storage-card").inner_text())
        self.page.locator('[data-action="clean-storage"]').click()
        self.page.wait_for_function(
            "() => document.querySelector('#modal-title')?.textContent === 'Remove old MacRunner files?'"
        )
        self.page.locator('[data-action="confirm-clean-storage"]').click()
        self.page.wait_for_function(
            "() => document.querySelector('.storage-clean-skipped')?.textContent.includes('Skipped 1 in-use upload session')",
            timeout=10000,
        )
        line = self.page.locator(".storage-clean-skipped").inner_text()
        self.assertIn("Skipped 1 in-use upload session", line)
        self.assertIn("Running job.dmg", line)
        self.assertEqual(self.page.locator(".storage-clean-skipped").get_attribute("data-clean-skipped"), "1")
        self.assertFalse(drop_dir.exists())
        self.assertTrue(keep_dir.exists())
        row = self.page.locator(f'#storage-card .active-upload-row[data-upload-session="{keep_id}"]')
        self.assertIn("In use by Running job.dmg", row.inner_text())
        self.assert_clean_console()

    def test_remove_now_restores_focus_to_next_row_and_refresh_button(self):
        first_id = self.begin_upload("First.dmg", b"1", total=10)
        second_id = self.begin_upload("Second.dmg", b"2", total=10)
        self.open_runtime_storage()

        first_button = self.page.locator(
            f'#storage-card .active-upload-row[data-upload-session="{first_id}"] button[data-action="remove-active-upload"]'
        )
        first_button.focus()
        first_button.click()
        self.page.wait_for_function(
            "(id) => !document.querySelector('#storage-card .active-upload-row[data-upload-session=\"' + id + '\"]')",
            arg=first_id,
        )
        self.page.wait_for_function(
            """(id) => document.activeElement?.dataset?.action === 'remove-active-upload'
                && document.activeElement?.dataset?.sessionId === id""",
            arg=second_id,
        )
        second_button = self.page.locator(
            f'#storage-card .active-upload-row[data-upload-session="{second_id}"] button[data-action="remove-active-upload"]'
        )
        second_button.click()
        self.page.wait_for_function("() => !document.querySelector('#storage-card .active-upload-row')")
        self.page.wait_for_function("() => document.activeElement?.dataset?.action === 'refresh-storage'")
        self.assert_clean_console()

    def test_active_upload_live_region_announces_age_and_expiry_updates(self):
        session_id = self.begin_upload("Live.dmg", b"abc", total=200)
        session_dir = self.data_dir / "tmp" / "uploads" / session_id
        old_mtime = time.time() - 3 * 3600
        os.utime(session_dir, (old_mtime, old_mtime))
        self._rewrite_upload_created_at(session_id, 2)
        self.open_runtime_storage()

        live = self.page.locator("#active-uploads-live")
        self.assertEqual(live.get_attribute("role"), "status")
        self.assertEqual(live.get_attribute("aria-live"), "polite")
        self.assertEqual(live.get_attribute("aria-atomic"), "true")
        self.assertEqual(live.inner_text().strip(), "")

        self.app.uploads.write_chunk(session_id, None, 3, io.BytesIO(b"def"), 3, total=200)
        self._rewrite_upload_created_at(session_id, 4)
        self.page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
        self.page.wait_for_function(
            """() => {
              const text = document.querySelector('#active-uploads-live')?.textContent || '';
              return text.includes('Active uploads updated') && text.includes('Live.dmg')
                && text.includes('Age 4h') && text.includes('Expires ');
            }""",
            timeout=15000,
        )
        announcement = self.page.locator("#active-uploads-live").text_content()
        self.assertIn("Active uploads updated", announcement)
        self.assertIn("Age 4h", announcement)
        self.assertIn("Expires ", announcement)
        self.assert_clean_console()

    def test_in_use_row_shows_progress_and_cancel_frees_upload(self):
        self.open_runtime_storage()
        self.page.wait_for_selector("#transfer-card")
        self.page.evaluate(
            """() => {
              const realXhr = window.XMLHttpRequest;
              window.__realXhr = realXhr;
              window.__uploadAborted = false;
              window.__holdingXhr = null;
              class HoldingXhr {
                constructor() { this.upload = {}; }
                open(method, url) { this.method = method; this.url = url; window.__holdingXhr = this; }
                setRequestHeader() {}
                abort() { window.__uploadAborted = true; if (this.onabort) this.onabort(); }
                send() {}
              }
              window.XMLHttpRequest = HoldingXhr;
            }"""
        )
        try:
            self.page.set_input_files(
                "#transfer-file-input",
                {"name": "Hold.dmg", "mimeType": "application/octet-stream", "buffer": b"hold-me"},
            )
            self.page.wait_for_function(
                """() => Array.from(document.querySelectorAll('#storage-card .active-upload-row'))
                  .some((row) => row.textContent.includes('Hold.dmg') && row.textContent.includes('In use by Hold.dmg'))""",
                timeout=10000,
            )
            row = self.page.locator("#storage-card .active-upload-row").filter(has_text="Hold.dmg")
            self.assertIn("Hold.dmg", row.locator("[data-upload-progress-text]").inner_text())
            self.assertEqual(row.locator("[data-upload-progress-bar]").count(), 1)
            cancel_button = row.locator('button[data-action="cancel-active-upload"]')
            self.assertEqual(cancel_button.inner_text().strip(), "Cancel")
            session_id = self.app.uploads.active_sessions()[0]["session_id"]
            session_dir = self.data_dir / "tmp" / "uploads" / session_id
            self.assertTrue(session_dir.is_dir())

            cancel_button.click()
            self.page.wait_for_function(
                "() => document.querySelector('#modal-title')?.textContent === 'Cancel this job?'"
            )
            self.assertIn("Hold.dmg", self.page.locator("#modal-body").inner_text())
            self.assertTrue(session_dir.is_dir())
            self.page.locator('[data-action="confirm-cancel-upload"]').click()
            self.page.wait_for_function(
                "() => !document.querySelector('#storage-card .active-upload-row')", timeout=15000
            )
            self.assertTrue(self.page.evaluate("() => window.__uploadAborted"))
            self.assertFalse(session_dir.exists())
            self.page.wait_for_function(
                "() => document.querySelector('#toast-root')?.textContent.includes('Canceled the job')", timeout=5000
            )
        finally:
            self.page.evaluate("() => { if (window.__realXhr) window.XMLHttpRequest = window.__realXhr; }")
        self.assert_clean_console()

    def test_second_tab_sees_in_use_lease_conflict_then_clears_when_first_tab_cancels(self):
        tab1, tab1_errors = self.new_tab()
        try:
            self.open_runtime_storage(tab1)
            tab1.evaluate(
                """() => {
                  const realXhr = window.XMLHttpRequest;
                  window.__realXhr = realXhr;
                  window.__holdingXhr = null;
                  class HoldingXhr {
                    constructor() { this.upload = {}; }
                    open(method, url) { this.url = url; window.__holdingXhr = this; }
                    setRequestHeader() {}
                    abort() { if (this.onabort) this.onabort(); }
                    send() {}
                  }
                  window.XMLHttpRequest = HoldingXhr;
                }"""
            )
            try:
                tab1.set_input_files(
                    "#transfer-file-input",
                    {"name": "Conflict.dmg", "mimeType": "application/octet-stream", "buffer": b"hold-me"},
                )
                tab1.wait_for_function("() => Boolean(window.__holdingXhr)", timeout=10000)
                active = self.app.uploads.active_sessions()
                self.assertEqual(len(active), 1)
                session_id = active[0]["session_id"]
                self.assertTrue(active[0]["in_use"])
                self.assertEqual(active[0]["job_name"], "Conflict.dmg")
                self.assertEqual(active[0]["job_kind"], "upload")
                session_dir = self.data_dir / "tmp" / "uploads" / session_id
                self.assertTrue(session_dir.is_dir())

                self.open_runtime_storage()
                row = self.page.locator(f'#storage-card .active-upload-row[data-upload-session="{session_id}"]')
                row.wait_for(timeout=5000)
                self.assertIn("In use by Conflict.dmg", row.inner_text())
                remove = row.locator('button[data-action="remove-active-upload"]')
                self.assertEqual(remove.inner_text().strip(), "In use")
                self.assertTrue(remove.is_disabled())
                self.assertTrue(row.locator('button[data-action="cancel-active-upload"]').is_visible())

                conflict = self.page.evaluate(
                    """async (id) => {
                      const response = await fetch(`/api/runtime/storage/uploads/${id}`, { method: "DELETE" });
                      const body = await response.json();
                      return { status: response.status, body };
                    }""",
                    session_id,
                )
                self.assertEqual(conflict["status"], 409)
                self.assertEqual(conflict["body"]["error"]["code"], "upload_in_use")
                self.assertTrue(session_dir.is_dir())
                self.page.wait_for_timeout(100)
                self.console_errors = [message for message in self.console_errors if "409" not in message]

                first_row = tab1.locator(f'#storage-card .active-upload-row[data-upload-session="{session_id}"]')
                first_row.locator('button[data-action="cancel-active-upload"]').click()
                tab1.wait_for_function("() => document.querySelector('#modal-title')?.textContent === 'Cancel this job?'")
                tab1.locator('[data-action="confirm-cancel-upload"]').click()
                tab1.wait_for_function("() => !document.querySelector('#storage-card .active-upload-row')", timeout=15000)
                _wait_until(lambda: not session_dir.exists(), timeout=10, label="conflict upload session removed")

                self.page.locator('[data-action="refresh-storage"]').click()
                self.page.wait_for_function("() => !document.querySelector('#storage-card .active-upload-row')", timeout=10000)
                self.assertIn("No active upload sessions.", self.page.locator("#active-uploads").inner_text())
            finally:
                tab1.evaluate("() => { if (window.__realXhr) window.XMLHttpRequest = window.__realXhr; }")
        finally:
            tab1.close()
        self.assertEqual(tab1_errors, [])
        self.assert_clean_console()

    def test_second_tab_sees_in_use_then_clears_when_lease_expires(self):
        self.app.uploads.lease_seconds = 5.0
        session_id = self.begin_upload("Expire.dmg", b"lease-bytes", total=100)
        session_dir = self.data_dir / "tmp" / "uploads" / session_id
        tab1, tab1_errors = self.new_tab()
        try:
            self.open_app(tab1)
            self.open_runtime_storage()
            lease = tab1.evaluate(
                """async (id) => {
                  const response = await fetch(`/api/install/upload/${id}/lease`, {
                    method: "POST",
                    headers: { "Content-Type": "application/json" },
                    body: JSON.stringify({ job_name: "Expire.dmg" }),
                  });
                  return { status: response.status, body: await response.json() };
                }""",
                session_id,
            )
            self.assertEqual(lease["status"], 200)
            self.assertTrue(lease["body"]["leased"])

            self.page.locator('[data-action="refresh-storage"]').click()
            row = self.page.locator(f'#storage-card .active-upload-row[data-upload-session="{session_id}"]')
            row.wait_for(timeout=5000)
            self.assertIn("In use by Expire.dmg", row.inner_text())
            remove = row.locator('button[data-action="remove-active-upload"]')
            self.assertEqual(remove.inner_text().strip(), "In use")
            self.assertTrue(remove.is_disabled())

            self.page.wait_for_timeout(5200)
            active = {item["session_id"]: item for item in self.app.uploads.active_sessions()}
            self.assertFalse(active[session_id]["in_use"])
            self.assertEqual(active[session_id]["job_kind"], "")
            self.page.locator('[data-action="refresh-storage"]').click()
            self.page.wait_for_function(
                """(id) => {
                  const row = document.querySelector(`#storage-card .active-upload-row[data-upload-session="${id}"]`);
                  if (!row) return false;
                  const button = row.querySelector('button[data-action="remove-active-upload"]');
                  return !row.textContent.includes("In use") && button && !button.disabled && button.textContent.includes("Remove now");
                }""",
                arg=session_id,
                timeout=10000,
            )
            row.locator('button[data-action="remove-active-upload"]').click()
            self.page.wait_for_function(
                "(id) => !document.querySelector(`#storage-card .active-upload-row[data-upload-session=\"${id}\"]`)",
                arg=session_id,
                timeout=10000,
            )
            self.assertFalse(session_dir.exists())
        finally:
            tab1.close()
        self.assertEqual(tab1_errors, [])
        self.assert_clean_console()

    def test_second_tab_sees_in_use_then_clears_when_first_tab_releases_lease(self):
        session_id = self.begin_upload("Release.dmg", b"release!", total=8)
        session_dir = self.data_dir / "tmp" / "uploads" / session_id
        tab1, tab1_errors = self.new_tab()
        try:
            self.open_app(tab1)
            tab1.evaluate(
                """async (id) => {
                  const realXhr = window.XMLHttpRequest;
                  window.__realXhr = realXhr;
                  window.__holdingXhr = null;
                  window.__leaseCalls = [];
                  class HoldingXhr {
                    constructor() { this.upload = {}; }
                    open(method, url) { this.method = method; this.url = url; window.__holdingXhr = this; }
                    setRequestHeader() {}
                    abort() { if (this.onabort) this.onabort(); }
                    send(body) { this.body = body; }
                    complete() {
                      this.status = 200;
                      this.responseText = JSON.stringify({ uploaded: 8, complete: true });
                      if (this.onload) this.onload();
                    }
                  }
                  window.XMLHttpRequest = HoldingXhr;
                  const api = async (path, options = {}) => {
                    const headers = { ...(options.headers || {}) };
                    let body;
                    if (options.json !== undefined) {
                      headers["Content-Type"] = "application/json";
                      body = JSON.stringify(options.json);
                    }
                    const response = await fetch(path, { method: options.method || "GET", headers, body, cache: "no-store" });
                    let data = null;
                    try { data = await response.json(); } catch { data = null; }
                    if (!response.ok) {
                      const error = new Error(data?.error?.message || `Upload failed (HTTP ${response.status}).`);
                      error.code = data?.error?.code || "upload_failed";
                      error.status = response.status;
                      throw error;
                    }
                    return data;
                  };
                  const { createUploadTransport } = await import("/static/upload.js");
                  const transport = createUploadTransport({
                    api: async (path, options = {}) => {
                      window.__leaseCalls.push([options.method || "GET", path]);
                      return api(path, options);
                    },
                    sleep: async () => {},
                  });
                  const file = new File([new Uint8Array(8)], "Release.dmg");
                  window.__uploadDone = transport.uploadResumable(id, null, file, {
                    fileKey: "Release.dmg",
                    total: 8,
                    lease: true,
                  }).then(
                    (result) => ({ ok: true, result }),
                    (error) => ({ ok: false, code: error.code, message: error.message }),
                  );
                }""",
                session_id,
            )
            tab1.wait_for_function("() => Boolean(window.__holdingXhr)", timeout=10000)
            active = self.app.uploads.active_sessions()
            self.assertEqual(len(active), 1)
            self.assertTrue(active[0]["in_use"])
            self.assertEqual(active[0]["job_name"], "Release.dmg")
            self.assertEqual(active[0]["job_kind"], "upload")

            self.open_runtime_storage()
            row = self.page.locator(f'#storage-card .active-upload-row[data-upload-session="{session_id}"]')
            row.wait_for(timeout=5000)
            self.assertIn("In use by Release.dmg", row.inner_text())
            remove = row.locator('button[data-action="remove-active-upload"]')
            self.assertEqual(remove.inner_text().strip(), "In use")
            self.assertTrue(remove.is_disabled())

            tab1.evaluate("() => window.__holdingXhr.complete()")
            outcome = tab1.evaluate("() => window.__uploadDone")
            self.assertTrue(outcome["ok"], outcome)
            self.assertEqual(outcome["result"], {"ok": True, "uploaded": 8, "complete": True})
            lease_calls = tab1.evaluate("() => window.__leaseCalls")
            self.assertIn(["POST", f"/api/install/upload/{session_id}/lease"], lease_calls)
            self.assertIn(["DELETE", f"/api/install/upload/{session_id}/lease"], lease_calls)

            active = {item["session_id"]: item for item in self.app.uploads.active_sessions()}
            self.assertIn(session_id, active)
            self.assertFalse(active[session_id]["in_use"])
            self.assertEqual(active[session_id]["job_kind"], "")
            self.assertTrue(session_dir.is_dir())

            self.page.locator('[data-action="refresh-storage"]').click()
            self.page.wait_for_function(
                """(id) => {
                  const row = document.querySelector(`#storage-card .active-upload-row[data-upload-session="${id}"]`);
                  if (!row) return false;
                  const button = row.querySelector('button[data-action="remove-active-upload"]');
                  return !row.textContent.includes("In use") && button && !button.disabled && button.textContent.includes("Remove now");
                }""",
                arg=session_id,
                timeout=10000,
            )
            row.locator('button[data-action="remove-active-upload"]').click()
            self.page.wait_for_function(
                "(id) => !document.querySelector(`#storage-card .active-upload-row[data-upload-session=\"${id}\"]`)",
                arg=session_id,
                timeout=10000,
            )
            self.assertFalse(session_dir.exists())
            tab1.evaluate("() => { if (window.__realXhr) window.XMLHttpRequest = window.__realXhr; }")
        finally:
            tab1.close()
        self.assertEqual(tab1_errors, [])
        self.assert_clean_console()

    def _rewrite_upload_created_at(self, session_id, hours_ago):
        meta_path = self.data_dir / "tmp" / "uploads" / session_id / "meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        stamp = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
        meta["created_at"] = stamp.replace(microsecond=0).isoformat().replace("+00:00", "Z")
        meta_path.write_text(json.dumps(meta), encoding="utf-8")

    def test_active_upload_meta_refreshes_in_place_and_keeps_focus_and_scroll(self):
        session_id = self.begin_upload("Refresh.dmg", b"abc", total=200)
        session_dir = self.data_dir / "tmp" / "uploads" / session_id
        old_mtime = time.time() - 3 * 3600
        os.utime(session_dir, (old_mtime, old_mtime))
        self._rewrite_upload_created_at(session_id, 2)
        self.open_runtime_storage()

        row = self.page.locator(f'#storage-card .active-upload-row[data-upload-session="{session_id}"]')
        age_el = row.locator("[data-upload-age]")
        expires_el = row.locator("time[data-upload-expires]")
        self.assertIn("2h", age_el.inner_text())
        initial_expiry_iso = expires_el.get_attribute("datetime")
        initial_expiry_text = expires_el.inner_text().strip()
        button = row.locator('button[data-action="remove-active-upload"]')
        button.focus()
        before_scroll = self.page.evaluate(
            """() => {
              document.documentElement.style.scrollBehavior = "auto";
              window.scrollTo(0, 160);
              return window.scrollY;
            }"""
        )
        self.assertGreater(before_scroll, 0)
        self.page.evaluate(
            """() => {
              window.__storageCardNode = document.querySelector('#storage-card');
              window.__storageRowNode = document.querySelector('#storage-card .active-upload-row');
              window.__storageButtonNode = document.querySelector('#storage-card .active-upload-row button[data-action="remove-active-upload"]');
            }"""
        )

        self.app.uploads.write_chunk(session_id, None, 3, io.BytesIO(b"def"), 3, total=200)
        self._rewrite_upload_created_at(session_id, 4)
        self.page.evaluate("() => document.dispatchEvent(new Event('visibilitychange'))")
        self.page.wait_for_function(
            """({ id, oldExpiry }) => {
              const row = Array.from(document.querySelectorAll('#storage-card .active-upload-row'))
                .find((item) => item.dataset.uploadSession === id);
              if (!row) return false;
              const age = row.querySelector('[data-upload-age]')?.textContent || '';
              const expires = row.querySelector('time[data-upload-expires]');
              return age.includes('4h') && expires && expires.getAttribute('datetime') !== oldExpiry;
            }""",
            arg={"id": session_id, "oldExpiry": initial_expiry_iso},
            timeout=15000,
        )

        state = self.page.evaluate(
            """(id) => {
              const row = window.__storageRowNode;
              const age = row?.querySelector('[data-upload-age]');
              const expires = row?.querySelector('time[data-upload-expires]');
              return {
                card: window.__storageCardNode === document.querySelector('#storage-card'),
                row: row === document.querySelector('#storage-card .active-upload-row'),
                button: window.__storageButtonNode === document.querySelector('#storage-card .active-upload-row button[data-action="remove-active-upload"]'),
                focused: document.activeElement === window.__storageButtonNode,
                windowScroll: window.scrollY,
                rowText: row?.textContent || '',
                ageText: age?.textContent || '',
                expiresIso: expires?.getAttribute('datetime') || '',
                expiresText: expires?.textContent || '',
              };
            }""",
            session_id,
        )
        self.assertTrue(state["card"])
        self.assertTrue(state["row"])
        self.assertTrue(state["button"])
        self.assertTrue(state["focused"])
        self.assertIn("4h", state["ageText"])
        self.assertIn("Size 6 B", state["rowText"])
        self.assertNotEqual(state["expiresIso"], initial_expiry_iso)
        self.assertNotEqual(state["expiresText"].strip(), initial_expiry_text)
        self.assertEqual(state["windowScroll"], before_scroll)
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

    def _send_display_clipboard(self, text: str) -> None:
        self.assertEqual(self.fake_vnc.send_clipboard(text), 1)
        expected_length = len(text.encode("utf-16-le")) // 2
        self.page.wait_for_function(
            "(length) => document.getElementById('vnc-clipboard-panel')?.dataset.displayClipboardLength === String(length)",
            arg=expected_length,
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

    def _connect_display(self) -> None:
        self.open_app()
        self.page.wait_for_function(
            "() => document.querySelector('#stage-body')?.textContent.includes('Your Mac is ready.')"
        )
        self.page.wait_for_timeout(250)
        self.page.locator('[data-action="connect-vnc"]').first.click()
        self.page.wait_for_selector("#vnc-target canvas")
        self.page.wait_for_function("() => document.getElementById('vnc-connecting')?.hidden === true")
        _wait_until(
            lambda: self.fake_vnc.snapshot()["handshakes"] >= 1
            and self.fake_vnc.snapshot()["active_connections"] == 1,
            label="fake VNC connection",
        )

    def test_display_clipboard_sends_long_text_and_keeps_the_display_connected(self):
        self._connect_display()
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        panel_text = self.page.locator("#vnc-clipboard-panel").inner_text()
        self.assertIn("Mac clipboard", panel_text)
        self.assertIn("Paste from PC", panel_text)
        self.assertIn("Copy from Mac", panel_text)
        self.assertIn("Send to Mac", panel_text)

        text = "sudo softwareupdate --install-rosetta --agree-to-license\nLicense: 'A1-B2' \"C3\" ; | & café 🔑\n"
        self.page.locator("#vnc-clipboard-text").fill(text)
        self.page.locator('[data-action="send-to-mac"]').click()
        _wait_until(lambda: self.host.clipboard_texts == [text], label="first clipboard send")
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-status')?.textContent.includes('Press Command+V in macOS.')"
        )
        self.assertIn("is-success", self.page.locator("#vnc-clipboard-status").get_attribute("class"))
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), "")
        self.assertIn("Text copied to the Mac clipboard. Press Command+V in macOS.", self.page.locator("#toast-root").inner_text())

        second = "echo second command"
        self.page.locator("#vnc-clipboard-text").fill(second)
        self.page.locator("#vnc-clipboard-text").press("Control+Enter")
        _wait_until(lambda: self.host.clipboard_texts == [text, second], label="second clipboard send")

        self.page.locator('[data-action="close-vnc-clipboard"]').click()
        self.page.wait_for_function("() => document.getElementById('vnc-clipboard-panel')?.hidden === true")
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), "")
        self.assertEqual(self.page.locator("#vnc-clipboard-status").text_content(), "")
        self.page.wait_for_timeout(200)
        self.assertEqual(self.fake_vnc.snapshot()["handshakes"], 1)
        self.assertEqual(self.fake_vnc.snapshot()["active_connections"], 1)
        self.assertEqual(self.page.locator("#vnc-target canvas").count(), 1)
        self.assertIn("Live screen", self.page.locator("#stage-chip").inner_text())
        self.assertEqual(self.fake_vnc.snapshot()["keys"], [])
        self.assert_clean_console()

    def test_display_clipboard_falls_back_to_the_display_when_ssh_fails(self):
        def fail(text: str) -> None:
            raise RemoteError("SSH login was rejected.")

        self.host.copy_to_clipboard = fail
        self._connect_display()
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        text = "fallback text 123"
        self.page.locator("#vnc-clipboard-text").fill(text)
        self.page.locator('[data-action="send-to-mac"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-status')?.textContent.includes('through the display instead')"
        )
        _wait_until(
            lambda: self.fake_vnc.snapshot()["clipboard"] == [text],
            label="fake VNC clipboard message",
        )
        status = self.page.locator("#vnc-clipboard-status")
        self.assertIn("is-warn", status.get_attribute("class"))
        self.assertIn("could not copy through SSH", status.inner_text())
        self.assertIn("check SSH and try again", status.inner_text())
        self.assertNotIn("special characters", status.inner_text())
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), text)
        self.assertEqual(self.host.clipboard_texts, [])
        self.assertEqual(self.page.locator("#vnc-target canvas").count(), 1)

        special = "echo café 🔑"
        self.page.locator("#vnc-clipboard-text").fill(special)
        self.page.locator('[data-action="send-to-mac"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-status')?.textContent.includes('special characters may arrive')"
        )
        _wait_until(
            lambda: self.fake_vnc.snapshot()["clipboard"] == [text, "echo café ?"],
            label="fake VNC special-character fallback",
        )
        status = self.page.locator("#vnc-clipboard-status")
        self.assertIn("Some special characters may arrive as '?'.", status.inner_text())
        self.assertEqual(self.host.clipboard_texts, [])
        self.assertEqual(self.page.locator("#vnc-target canvas").count(), 1)

        self.page.locator('[data-action="close-vnc-clipboard"]').click()
        self.page.wait_for_function("() => document.getElementById('vnc-clipboard-panel')?.hidden === true")
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), "")
        self.assertEqual(self.page.locator("#vnc-clipboard-status").text_content(), "")
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), "")
        self.assertEqual(self.page.locator("#vnc-clipboard-status").text_content(), "")
        self.assertEqual(self.fake_vnc.snapshot()["active_connections"], 1)
        self.assertTrue(any("502" in error for error in self.console_errors))
        self.console_errors.clear()
        self.assert_clean_console()

    def test_display_clipboard_copy_from_mac_reads_ssh_text(self):
        self._connect_display()
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        text = "echo 'from the Mac' && sw_vers\nKey: café 🔑\n"
        self.host.mac_clipboard_text = text
        self.page.locator('[data-action="copy-from-mac"]').click()
        self.page.wait_for_function(
            "(text) => document.getElementById('vnc-clipboard-text')?.value === text",
            arg=text,
        )
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-status')?.textContent.includes('Copied the Mac clipboard into the box.')"
        )
        status = self.page.locator("#vnc-clipboard-status")
        self.assertIn("is-success", status.get_attribute("class"))
        self.assertIn("Press Ctrl+C (or Command+C) to copy it to this PC.", status.inner_text())
        self.assertIn("Text copied from the Mac into the box.", self.page.locator("#toast-root").inner_text())
        self.assertGreaterEqual(self.host.clipboard_reads, 1)
        selection = self.page.evaluate(
            """() => {
                const area = document.getElementById('vnc-clipboard-text');
                return { active: document.activeElement === area, start: area.selectionStart, end: area.selectionEnd };
            }"""
        )
        expected_end = len(text.encode("utf-16-le")) // 2
        self.assertEqual(selection, {"active": True, "start": 0, "end": expected_end})
        self.assertEqual(self.page.locator("#vnc-target canvas").count(), 1)

        self.page.locator('[data-action="close-vnc-clipboard"]').click()
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        self.host.mac_clipboard_text = ""
        reads_before = self.host.clipboard_reads
        self.page.locator('[data-action="copy-from-mac"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-status')?.textContent === 'The Mac clipboard is empty.'"
        )
        self.assertIn("is-warn", self.page.locator("#vnc-clipboard-status").get_attribute("class"))
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), "")
        self.assertGreaterEqual(self.host.clipboard_reads, reads_before + 1)

        self.host.mac_clipboard_text = "x" * 64001
        self.page.locator('[data-action="copy-from-mac"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-status')?.textContent === 'The clipboard text is too long. Use 64,000 characters or fewer.'"
        )
        self.assertIn("is-error", self.page.locator("#vnc-clipboard-status").get_attribute("class"))
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), "")
        self.assertTrue(any("400" in error for error in self.console_errors))
        self.console_errors.clear()

        self.host.mac_clipboard_text = "bad\x00text"
        self.page.locator('[data-action="copy-from-mac"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-status')?.textContent === 'The clipboard text has a null character. Remove it and try again.'"
        )
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), "")
        self.assertTrue(any("400" in error for error in self.console_errors))
        self.console_errors.clear()
        self.assert_clean_console()

    def test_display_clipboard_copy_from_mac_falls_back_to_the_display(self):
        self.host.clipboard_read_error = RemoteError("SSH login was rejected.")
        self._connect_display()
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        text = "echo from the display"
        self._send_display_clipboard(text)
        self.page.locator('[data-action="copy-from-mac"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-status')?.textContent.includes('used the display clipboard instead')"
        )
        status = self.page.locator("#vnc-clipboard-status")
        self.assertIn("is-warn", status.get_attribute("class"))
        self.assertIn("could not read the clipboard through SSH", status.inner_text())
        self.assertIn("Some special characters may be missing or wrong.", status.inner_text())
        self.assertIn("Press Ctrl+C (or Command+C) to copy it to this PC.", status.inner_text())
        self.assertIn("check SSH and try again", status.inner_text())
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), text)
        self.assertIn("Used the display clipboard instead of SSH.", self.page.locator("#toast-root").inner_text())
        self.assertEqual(self.page.locator("#vnc-target canvas").count(), 1)

        self._send_display_clipboard("bad\x00text")
        self.page.locator('[data-action="copy-from-mac"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-status')?.textContent === 'The clipboard text has a null character. Remove it and try again.'"
        )
        self.assertIn("is-error", self.page.locator("#vnc-clipboard-status").get_attribute("class"))
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), text)

        self._send_display_clipboard("x" * 64001)
        self.page.locator('[data-action="copy-from-mac"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-status')?.textContent === 'The clipboard text is too long. Use 64,000 characters or fewer.'"
        )
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), text)
        self.assertTrue(any("502" in error for error in self.console_errors))
        self.console_errors.clear()
        self.assert_clean_console()

    def test_display_clipboard_copy_from_mac_shows_error_without_display_text(self):
        self.host.clipboard_read_error = RemoteError("SSH login was rejected.")
        self._connect_display()
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        self.page.locator('[data-action="copy-from-mac"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-status')?.textContent === 'Could not read the clipboard from the Mac. SSH login was rejected.'"
        )
        status = self.page.locator("#vnc-clipboard-status")
        self.assertIn("is-error", status.get_attribute("class"))
        self.assertNotIn("display clipboard instead", status.inner_text())
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), "")
        self.assertFalse(self.page.locator('[data-action="copy-from-mac"]').is_disabled())
        self.assertIn("Could not read the clipboard from the Mac. SSH login was rejected.", self.page.locator("#toast-root").inner_text())
        self.assertGreaterEqual(self.host.clipboard_reads, 1)
        self.assertTrue(any("502" in error for error in self.console_errors))
        self.console_errors.clear()
        self.assert_clean_console()

    def test_display_clipboard_copy_from_mac_rejects_invalid_unicode_response(self):
        self._connect_display()
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        self.page.route(
            "**/api/display/clipboard",
            lambda route: route.fulfill(
                status=200,
                content_type="application/json",
                body='{"ok": true, "text": "bad\\ud800text", "characters": 10}',
            )
            if route.request.method == "GET"
            else route.continue_(),
        )
        self.page.locator('[data-action="copy-from-mac"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-status')?.textContent === 'The clipboard text has invalid characters. Remove them and try again.'"
        )
        self.assertIn("is-error", self.page.locator("#vnc-clipboard-status").get_attribute("class"))
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), "")
        self.assertFalse(self.page.locator('[data-action="copy-from-mac"]').is_disabled())
        self.assertIn(
            "The clipboard text has invalid characters. Remove them and try again.",
            self.page.locator("#toast-root").inner_text(),
        )
        self.assert_clean_console()

    def test_display_clipboard_disconnect_during_read_does_not_leave_stale_state(self):
        gate = threading.Event()
        started = threading.Event()
        self.addCleanup(gate.set)

        def slow_read() -> str:
            self.host.clipboard_reads += 1
            started.set()
            gate.wait(3)
            return "late display text"

        self.host.read_clipboard = slow_read
        self._connect_display()
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        self.page.locator('[data-action="copy-from-mac"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-status')?.textContent === 'Reading the Mac clipboard…'"
        )
        self.assertTrue(started.wait(3.0), "slow clipboard read did not start")
        self.assertTrue(self.page.locator('[data-action="copy-from-mac"]').is_disabled())
        self.assertTrue(self.page.locator('[data-action="send-to-mac"]').is_disabled())
        self.assertTrue(self.page.locator('[data-action="paste-from-pc"]').is_disabled())

        self.page.locator('[data-action="disconnect-vnc"]').click()
        self.page.wait_for_function(
            "() => document.querySelector('#stage-body')?.textContent.includes('Your Mac is ready.')"
        )
        _wait_until(
            lambda: self.fake_vnc.snapshot()["active_connections"] == 0,
            label="display close during clipboard read",
        )
        gate.set()
        self.page.wait_for_timeout(150)

        self.page.locator('[data-action="connect-vnc"]').first.click()
        self.page.wait_for_selector("#vnc-target canvas")
        self.page.wait_for_function("() => document.getElementById('vnc-connecting')?.hidden === true")
        _wait_until(
            lambda: self.fake_vnc.snapshot()["handshakes"] >= 2
            and self.fake_vnc.snapshot()["active_connections"] == 1,
            label="fake VNC reconnect after clipboard read",
        )
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        self.assertEqual(self.page.locator("#vnc-clipboard-status").text_content(), "")
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), "")
        self.assertFalse(self.page.locator('[data-action="copy-from-mac"]').is_disabled())
        self.assertFalse(self.page.locator('[data-action="send-to-mac"]').is_disabled())
        self.assertEqual(self.page.locator("#vnc-target canvas").count(), 1)
        self.assert_clean_console()

    def test_display_clipboard_refreshes_mac_clipboard_while_connected(self):
        self._connect_display()
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        self._send_display_clipboard("old display text")
        self.host.mac_clipboard_text = "fresh from SSH"
        _wait_until(lambda: self.host.clipboard_reads >= 1, timeout=8.0, label="background clipboard refresh")
        expected_length = len("fresh from SSH")
        self.page.wait_for_function(
            "(length) => document.getElementById('vnc-clipboard-panel')?.dataset.displayClipboardLength === String(length)",
            arg=expected_length,
            timeout=5000,
        )
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), "")

        self.host.clipboard_read_error = RemoteError("SSH login was rejected.")
        self.page.locator('[data-action="copy-from-mac"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-status')?.textContent.includes('used the last clipboard text read from the Mac over SSH')"
        )
        status = self.page.locator("#vnc-clipboard-status")
        self.assertIn("is-warn", status.get_attribute("class"))
        self.assertNotIn("display clipboard instead", status.inner_text())
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), "fresh from SSH")
        self.assertIn("Used the last clipboard text read from the Mac over SSH.", self.page.locator("#toast-root").inner_text())
        self.assertTrue(any("502" in error for error in self.console_errors))
        self.console_errors.clear()
        self.assert_clean_console()

    def test_display_clipboard_panel_paused_bundle_matches_the_panel_line(self):
        self._connect_display()
        self.page.evaluate(
            """() => {
                document.querySelector('[data-action="toggle-vnc-clipboard"]').click();
                document.querySelector('[data-action="toggle-clipboard-refresh-pause"]').click();
            }"""
        )
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-refresh')?.dataset.refreshState === 'paused'"
        )
        status_path = self.data_dir / "clipboard_status.json"
        _wait_until(
            lambda: status_path.is_file()
            and json.loads(status_path.read_text(encoding="utf-8")).get("state") == "paused",
            label="paused clipboard status saved",
        )
        panel_line = self.page.locator("#vnc-clipboard-refresh").inner_text()
        self.assertEqual(panel_line, "Refresh paused. Mac clipboard has not refreshed yet.")
        raw, _filename = self.app.support_bundle()
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            clipboard = json.loads(archive.read("clipboard_status.json").decode("utf-8"))
        self.assertEqual(clipboard["state"], "paused")
        self.assertEqual(clipboard["line"], panel_line)
        self.assertTrue(clipboard["changed_at"])
        self.assertTrue(clipboard["paused_at"])
        self.assertEqual(clipboard["history"][-1]["state"], "paused")
        self.assertTrue(clipboard["history"][-1]["changed_at"])
        self.page.locator('[data-action="disconnect-vnc"]').click()
        self.page.wait_for_function(
            "() => document.querySelector('#stage-body')?.textContent.includes('Your Mac is ready.')"
        )
        self.assert_clean_console()

    def test_display_clipboard_refresh_stops_on_disconnect(self):
        self._connect_display()
        _wait_until(lambda: self.host.clipboard_reads >= 1, timeout=8.0, label="background clipboard refresh")
        self.page.wait_for_timeout(150)
        self.page.locator('[data-action="disconnect-vnc"]').click()
        self.page.wait_for_function(
            "() => document.querySelector('#stage-body')?.textContent.includes('Your Mac is ready.')"
        )
        _wait_until(
            lambda: self.fake_vnc.snapshot()["active_connections"] == 0,
            label="display close for clipboard refresh stop",
        )
        reads = self.host.clipboard_reads
        self.page.wait_for_timeout(3600)
        self.assertEqual(self.host.clipboard_reads, reads)
        self.assert_clean_console()

    def test_display_clipboard_refresh_recovers_after_a_failure(self):
        self.host.mac_clipboard_text = "first good text"
        self._connect_display()
        _wait_until(lambda: self.host.clipboard_reads >= 1, timeout=8.0, label="first background clipboard refresh")
        self.page.wait_for_function(
            "(length) => document.getElementById('vnc-clipboard-panel')?.dataset.displayClipboardLength === String(length)",
            arg=len("first good text"),
            timeout=5000,
        )
        self.console_errors.clear()

        self.host.clipboard_read_error = RemoteError("SSH login was rejected.")
        reads_before_failure = self.host.clipboard_reads
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline and not (
            any("502" in error for error in self.console_errors)
            and self.host.clipboard_reads > reads_before_failure
        ):
            self.page.wait_for_timeout(200)
        self.assertTrue(any("502" in error for error in self.console_errors))
        self.assertGreater(self.host.clipboard_reads, reads_before_failure)
        self.assertEqual(self.page.locator("#vnc-target canvas").count(), 1)
        self.console_errors.clear()

        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        self.page.locator('[data-action="copy-from-mac"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-status')?.textContent.includes('used the last clipboard text read from the Mac over SSH')"
        )
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), "first good text")
        self.assertTrue(any("502" in error for error in self.console_errors))
        self.console_errors.clear()

        self.host.clipboard_read_error = None
        self.host.mac_clipboard_text = "recovered after failure"
        reads_before_recovery = self.host.clipboard_reads
        _wait_until(
            lambda: self.host.clipboard_reads > reads_before_recovery,
            timeout=8.0,
            label="background clipboard refresh after failure",
        )
        self.page.wait_for_function(
            "(length) => document.getElementById('vnc-clipboard-panel')?.dataset.displayClipboardLength === String(length)",
            arg=len("recovered after failure"),
            timeout=5000,
        )
        self.page.locator('[data-action="copy-from-mac"]').click()
        self.page.wait_for_function(
            "(text) => document.getElementById('vnc-clipboard-text')?.value === text",
            arg="recovered after failure",
        )
        self.assertEqual(
            self.page.locator("#vnc-clipboard-status").text_content(),
            "Copied the Mac clipboard into the box. Press Ctrl+C (or Command+C) to copy it to this PC.",
        )
        self.assertFalse(any("502" in error for error in self.console_errors))
        self.assertEqual(self.page.locator("#vnc-target canvas").count(), 1)
        self.assert_clean_console()

    def test_display_clipboard_refresh_status_shows_fresh_state(self):
        self.host.mac_clipboard_text = "fresh from SSH"
        self._connect_display()
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-refresh')?.dataset.refreshState === 'fresh'",
            timeout=8000,
        )
        line = self.page.locator("#vnc-clipboard-refresh")
        self.assertRegex(line.inner_text(), r"^Mac clipboard refreshed (just now|\d+s ago)\.$")
        self.assertIn("is-fresh", line.get_attribute("class"))
        self.assert_clean_console()

    def test_display_clipboard_refresh_status_shows_stale_state(self):
        self.host.mac_clipboard_text = "fresh from SSH"
        self._connect_display()
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-refresh')?.dataset.refreshState === 'fresh'",
            timeout=8000,
        )
        gate = threading.Event()
        self.addCleanup(gate.set)
        reads_before = self.host.clipboard_reads

        def slow_read() -> str:
            self.host.clipboard_reads += 1
            gate.wait(8)
            return "slow text"

        self.host.read_clipboard = slow_read
        _wait_until(
            lambda: self.host.clipboard_reads > reads_before,
            timeout=8000,
            label="slow background clipboard refresh",
        )
        self.page.evaluate(
            """() => {
                const realNow = Date.now.bind(Date);
                window.__macrunnerRealDateNow = realNow;
                Date.now = () => realNow() + 12000;
            }"""
        )
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-refresh')?.dataset.refreshState === 'stale'",
            timeout=3000,
        )
        line = self.page.locator("#vnc-clipboard-refresh")
        self.assertIn("Mac clipboard refresh is stale. Last refreshed", line.inner_text())
        self.assertIn("is-stale", line.get_attribute("class"))

        gate.set()
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-refresh')?.dataset.refreshState === 'fresh'",
            timeout=3000,
        )
        self.page.evaluate("() => { if (window.__macrunnerRealDateNow) Date.now = window.__macrunnerRealDateNow; }")
        self.assert_clean_console()

    def test_display_clipboard_refresh_status_shows_failed_state(self):
        self.host.clipboard_read_error = RemoteError("SSH login was rejected.")
        self._connect_display()
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-refresh')?.dataset.refreshState === 'failed'",
            timeout=8000,
        )
        line = self.page.locator("#vnc-clipboard-refresh")
        failed_text = line.inner_text()
        self.assertIn("Refresh failed:", failed_text)
        self.assertIn("SSH login was rejected.", failed_text)
        self.assertIn("is-failed", line.get_attribute("class"))

        self.host.clipboard_read_error = None
        self.host.mac_clipboard_text = "back online"
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-refresh')?.dataset.refreshState === 'fresh'",
            timeout=8000,
        )
        self.assertNotIn("Refresh failed", line.inner_text())
        self.assertIn("Mac clipboard refreshed", line.inner_text())
        self.console_errors.clear()
        self.assert_clean_console()

    def test_display_clipboard_pause_and_resume_refresh(self):
        self.host.mac_clipboard_text = "first from SSH"
        self._connect_display()
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-refresh')?.dataset.refreshState === 'fresh'",
            timeout=8000,
        )
        line = self.page.locator("#vnc-clipboard-refresh")
        pause = self.page.locator('[data-action="toggle-clipboard-refresh-pause"]')
        refresh_now = self.page.locator('[data-action="refresh-clipboard-now"]')
        self.assertEqual(pause.inner_text().strip(), "Pause refresh")
        self.assertEqual(refresh_now.inner_text().strip(), "Refresh now")

        pause.click()
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-refresh')?.dataset.refreshState === 'paused'"
        )
        self.assertRegex(line.inner_text(), r"^Refresh paused\. Last refreshed (just now|\d+s ago)\.$")
        self.assertIn("is-paused", line.get_attribute("class"))
        self.assertEqual(pause.inner_text().strip(), "Resume refresh")
        self.assertEqual(pause.get_attribute("aria-pressed"), "true")
        self.page.wait_for_timeout(200)
        reads = self.host.clipboard_reads
        self.page.wait_for_timeout(3400)
        self.assertEqual(self.host.clipboard_reads, reads)
        self.assertEqual(line.get_attribute("data-refresh-state"), "paused")

        self.page.locator('[data-action="close-vnc-clipboard"]').click()
        self.page.wait_for_function("() => document.getElementById('vnc-clipboard-panel')?.hidden === true")
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        self.assertEqual(line.get_attribute("data-refresh-state"), "paused")
        self.assertIn("Refresh paused.", line.inner_text())
        self.assertEqual(pause.inner_text().strip(), "Resume refresh")
        self.assertEqual(pause.get_attribute("aria-pressed"), "true")

        self.host.mac_clipboard_text = "second from SSH"
        reads = self.host.clipboard_reads
        pause.click()
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-refresh')?.dataset.refreshState === 'fresh'",
            timeout=8000,
        )
        self.assertRegex(line.inner_text(), r"^Mac clipboard refreshed (just now|\d+s ago)\.$")
        self.assertIn("is-fresh", line.get_attribute("class"))
        self.assertEqual(pause.inner_text().strip(), "Pause refresh")
        self.assertEqual(pause.get_attribute("aria-pressed"), "false")
        self.assertGreater(self.host.clipboard_reads, reads)
        self.page.wait_for_function(
            "(length) => document.getElementById('vnc-clipboard-panel')?.dataset.displayClipboardLength === String(length)",
            arg=len("second from SSH"),
            timeout=5000,
        )
        self.assert_clean_console()

    def test_display_clipboard_manual_refresh_works_while_paused(self):
        self.host.mac_clipboard_text = "before pause"
        self._connect_display()
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-refresh')?.dataset.refreshState === 'fresh'",
            timeout=8000,
        )
        self.page.locator('[data-action="toggle-clipboard-refresh-pause"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-refresh')?.dataset.refreshState === 'paused'"
        )
        new_text = "manual refresh while paused"
        self.host.mac_clipboard_text = new_text
        reads = self.host.clipboard_reads
        self.page.locator('[data-action="refresh-clipboard-now"]').click()
        self.page.wait_for_function(
            "(length) => document.getElementById('vnc-clipboard-panel')?.dataset.displayClipboardLength === String(length)",
            arg=len(new_text),
            timeout=5000,
        )
        line = self.page.locator("#vnc-clipboard-refresh")
        self.page.wait_for_function(
            r"() => /^Refresh paused\. Last refreshed (just now|\d+s ago)\.$/.test(document.getElementById('vnc-clipboard-refresh')?.textContent || '')"
        )
        self.assertEqual(line.get_attribute("data-refresh-state"), "paused")
        self.assertIn("is-paused", line.get_attribute("class"))
        self.assertGreaterEqual(self.host.clipboard_reads, reads + 1)
        status = self.page.locator("#vnc-clipboard-status")
        self.assertEqual(status.text_content(), "Mac clipboard refreshed.")
        self.assertIn("is-success", status.get_attribute("class"))
        refresh_now = self.page.locator('[data-action="refresh-clipboard-now"]')
        self.assertFalse(refresh_now.is_disabled())
        self.assertEqual(refresh_now.inner_text().strip(), "Refresh now")
        self.assert_clean_console()

    def test_display_clipboard_manual_refresh_failure_shows_failed_status(self):
        self.host.mac_clipboard_text = "last good text"
        self._connect_display()
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-refresh')?.dataset.refreshState === 'fresh'",
            timeout=8000,
        )
        self.host.clipboard_read_error = RemoteError("SSH login was rejected.")
        reads = self.host.clipboard_reads
        self.page.locator('[data-action="refresh-clipboard-now"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-refresh')?.dataset.refreshState === 'failed'",
            timeout=5000,
        )
        line = self.page.locator("#vnc-clipboard-refresh")
        self.assertTrue(line.inner_text().startswith("Refresh failed:"))
        self.assertIn("SSH login was rejected.", line.inner_text())
        self.assertIn("is-failed", line.get_attribute("class"))
        self.assertGreaterEqual(self.host.clipboard_reads, reads + 1)
        status = self.page.locator("#vnc-clipboard-status")
        self.assertIn("SSH login was rejected.", status.text_content())
        self.assertIn("is-error", status.get_attribute("class"))
        self.assertEqual(
            self.page.locator("#vnc-clipboard-panel").get_attribute("data-display-clipboard-length"),
            str(len("last good text")),
        )
        self.assertFalse(self.page.locator('[data-action="refresh-clipboard-now"]').is_disabled())
        self.console_errors.clear()
        self.assert_clean_console()

    def test_display_clipboard_shortcut_opens_panel(self):
        self._connect_display()
        self.assertFalse(self.page.locator("#vnc-clipboard-panel").is_visible())
        self.page.keyboard.press("Control+Shift+X")
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        self.assertEqual(self.page.evaluate("() => document.activeElement?.id"), "vnc-clipboard-text")
        self.assertEqual(self.page.locator('[data-action="toggle-vnc-clipboard"]').get_attribute("aria-expanded"), "true")
        self.assertIn("Ctrl+Shift+X", self.page.locator('[data-action="toggle-vnc-clipboard"]').get_attribute("title"))

        self.page.keyboard.press("Escape")
        self.page.wait_for_function("() => document.getElementById('vnc-clipboard-panel')?.hidden === true")
        self.page.keyboard.press("Control+Shift+X")
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        self.assertEqual(self.page.evaluate("() => document.activeElement?.id"), "vnc-clipboard-text")
        self.assert_clean_console()

    def test_display_clipboard_history_is_opt_in_ordered_and_limited(self):
        self._connect_display()
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        checkbox = self.page.locator("#vnc-clipboard-history-enabled")
        self.assertFalse(checkbox.is_checked())
        self.assertFalse(self.page.locator("#vnc-clipboard-history-box").is_visible())

        self.page.locator("#vnc-clipboard-text").fill("before opt in")
        self.page.locator('[data-action="send-to-mac"]').click()
        _wait_until(lambda: self.host.clipboard_texts == ["before opt in"], label="send before opt in")
        self.page.wait_for_function("() => !document.querySelector('[data-action=\"send-to-mac\"]').disabled")
        self.assertEqual(self.page.locator(".vnc-clipboard-history-item").count(), 0)

        checkbox.check()
        self.assertTrue(self.page.locator("#vnc-clipboard-history-box").is_visible())
        self.assertEqual(self.page.locator("#vnc-clipboard-history-list").inner_text(), "No recent entries yet.")
        for index in range(1, 12):
            text = f"history entry {index}"
            self.page.locator("#vnc-clipboard-text").fill(text)
            self.page.locator('[data-action="send-to-mac"]').click()
            _wait_until(lambda i=index: len(self.host.clipboard_texts) == i + 1, label=f"history send {index}")
            self.page.wait_for_function("() => !document.querySelector('[data-action=\"send-to-mac\"]').disabled")
        items = self.page.locator(".vnc-clipboard-history-item")
        self.assertEqual(items.count(), 10)
        self.assertEqual(
            items.all_inner_texts(),
            [f"history entry {index}" for index in range(11, 1, -1)],
        )

        items.nth(1).click()
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), "history entry 10")
        self.page.locator('[data-action="send-to-mac"]').click()
        _wait_until(
            lambda: len(self.host.clipboard_texts) == 13 and self.host.clipboard_texts[-1] == "history entry 10",
            label="repeat history send",
        )
        self.page.wait_for_function("() => !document.querySelector('[data-action=\"send-to-mac\"]').disabled")
        labels = self.page.locator(".vnc-clipboard-history-item").all_inner_texts()
        self.assertEqual(labels[0], "history entry 10")
        self.assertEqual(labels[1], "history entry 11")
        self.assertEqual(len(labels), 10)
        self.assertEqual(labels[-1], "history entry 2")
        self.assert_clean_console()

    def test_display_clipboard_history_clear_and_disconnect_wipe(self):
        self._connect_display()
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        self.page.locator("#vnc-clipboard-history-enabled").check()
        expected: list[str] = []
        for text in ("first", "second"):
            self.page.locator("#vnc-clipboard-text").fill(text)
            self.page.locator('[data-action="send-to-mac"]').click()
            expected.append(text)
            _wait_until(lambda want=tuple(expected): tuple(self.host.clipboard_texts) == want, label=f"history send {text}")
            self.page.wait_for_function("() => !document.querySelector('[data-action=\"send-to-mac\"]').disabled")
        self.assertEqual(self.page.locator(".vnc-clipboard-history-item").all_inner_texts(), ["second", "first"])

        self.page.locator('[data-action="clear-clipboard-history"]').click()
        self.assertEqual(self.page.locator(".vnc-clipboard-history-item").count(), 0)
        self.assertEqual(self.page.locator("#vnc-clipboard-history-list").inner_text(), "No recent entries yet.")
        self.assertEqual(self.page.locator("#vnc-clipboard-status").text_content(), "Cleared the clipboard history.")
        self.assertTrue(self.page.locator("#vnc-clipboard-history-enabled").is_checked())

        for text in ("third", "fourth"):
            self.page.locator("#vnc-clipboard-text").fill(text)
            self.page.locator('[data-action="send-to-mac"]').click()
            expected.append(text)
            _wait_until(lambda want=tuple(expected): tuple(self.host.clipboard_texts) == want, label=f"history send {text}")
            self.page.wait_for_function("() => !document.querySelector('[data-action=\"send-to-mac\"]').disabled")
        self.assertEqual(self.page.locator(".vnc-clipboard-history-item").all_inner_texts(), ["fourth", "third"])

        self.page.locator('[data-action="disconnect-vnc"]').click()
        self.page.wait_for_function(
            "() => document.querySelector('#stage-body')?.textContent.includes('Your Mac is ready.')"
        )
        _wait_until(
            lambda: self.fake_vnc.snapshot()["active_connections"] == 0,
            label="display close for history wipe",
        )
        self.page.locator('[data-action="connect-vnc"]').first.click()
        self.page.wait_for_selector("#vnc-target canvas")
        self.page.wait_for_function("() => document.getElementById('vnc-connecting')?.hidden === true")
        _wait_until(
            lambda: self.fake_vnc.snapshot()["handshakes"] >= 2
            and self.fake_vnc.snapshot()["active_connections"] == 1,
            label="fake VNC reconnect for history wipe",
        )
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        self.assertTrue(self.page.locator("#vnc-clipboard-history-enabled").is_checked())
        self.assertTrue(self.page.locator("#vnc-clipboard-history-box").is_visible())
        self.assertEqual(self.page.locator(".vnc-clipboard-history-item").count(), 0)
        self.assertEqual(self.page.locator("#vnc-clipboard-history-list").inner_text(), "No recent entries yet.")
        self.assert_clean_console()

    def test_display_clipboard_history_keyboard_delete_and_focus_outline(self):
        self._connect_display()
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        self.page.locator("#vnc-clipboard-history-enabled").check()
        expected: list[str] = []
        for text in ("first", "second", "third"):
            self.page.locator("#vnc-clipboard-text").fill(text)
            self.page.locator('[data-action="send-to-mac"]').click()
            expected.append(text)
            _wait_until(lambda want=tuple(expected): tuple(self.host.clipboard_texts) == want, label=f"history send {text}")
            self.page.wait_for_function("() => !document.querySelector('[data-action=\"send-to-mac\"]').disabled")
        items = self.page.locator(".vnc-clipboard-history-item")
        self.assertEqual(items.all_inner_texts(), ["third", "second", "first"])
        self.assertEqual(self.page.locator(".vnc-clipboard-history-delete").count(), 3)
        self.assertIn("Focus a history entry, then use Up and Down to select", self.page.locator("#vnc-clipboard-panel").inner_text())

        self.page.locator(".vnc-clipboard-history-item").nth(0).focus()
        self.page.keyboard.press("ArrowDown")

        def active_info() -> dict:
            return self.page.evaluate(
                """() => {
                    const el = document.activeElement;
                    const style = getComputedStyle(el);
                    return {
                        className: el?.className || "",
                        index: el?.dataset?.index || "",
                        text: el?.textContent || "",
                        outlineStyle: style.outlineStyle,
                        outlineWidth: style.outlineWidth,
                        outlineColor: style.outlineColor,
                    };
                }"""
            )

        active = active_info()
        self.assertIn("vnc-clipboard-history-item", active["className"])
        self.assertEqual(active["index"], "1")
        self.assertEqual(active["text"], "second")
        self.assertEqual(active["outlineStyle"], "solid")
        self.assertEqual(active["outlineWidth"], "2px")
        self.assertNotIn("rgba(0, 0, 0, 0)", active["outlineColor"])

        self.page.keyboard.press("ArrowDown")
        self.assertEqual(active_info()["text"], "first")
        self.page.keyboard.press("ArrowDown")
        self.assertEqual(active_info()["text"], "first")
        self.page.keyboard.press("ArrowUp")
        active = active_info()
        self.assertEqual(active["text"], "second")
        self.assertEqual(active["outlineStyle"], "solid")

        self.page.keyboard.press("Tab")
        active = active_info()
        self.assertIn("vnc-clipboard-history-delete", active["className"])
        self.assertEqual(active["index"], "1")
        self.assertEqual(active["outlineStyle"], "solid")
        self.page.keyboard.press("Shift+Tab")
        self.assertIn("vnc-clipboard-history-item", active_info()["className"])

        self.page.keyboard.press("Enter")
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), "second")
        self.assertEqual(self.page.locator("#vnc-clipboard-status").text_content(), "Put a recent entry in the box.")
        self.assertEqual(self.page.evaluate("() => document.activeElement?.id"), "vnc-clipboard-text")

        self.page.locator(".vnc-clipboard-history-item").nth(1).focus()
        self.page.keyboard.press("Delete")
        self.assertEqual(self.page.locator(".vnc-clipboard-history-item").all_inner_texts(), ["third", "first"])
        self.assertEqual(self.page.locator("#vnc-clipboard-status").text_content(), "Deleted a recent entry.")
        active = active_info()
        self.assertEqual(active["text"], "first")
        self.assertEqual(active["outlineStyle"], "solid")

        self.page.locator(".vnc-clipboard-history-delete").nth(0).click()
        self.assertEqual(self.page.locator(".vnc-clipboard-history-item").all_inner_texts(), ["first"])
        self.assertEqual(self.page.locator("#vnc-clipboard-status").text_content(), "Deleted a recent entry.")

        self.page.locator(".vnc-clipboard-history-item").first.focus()
        self.page.keyboard.press("Delete")
        self.assertEqual(self.page.locator(".vnc-clipboard-history-item").count(), 0)
        self.assertEqual(self.page.locator("#vnc-clipboard-history-list").inner_text(), "No recent entries yet.")
        self.assertEqual(self.page.evaluate("() => document.activeElement?.id"), "vnc-clipboard-text")
        self.assert_clean_console()

    def test_display_clipboard_paste_from_pc_validation_and_escape(self):
        self._connect_display()
        self.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.base_url)
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")

        self.page.locator('[data-action="send-to-mac"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-status')?.textContent === 'Paste or type text to send to the Mac.'"
        )
        self.assertIn("is-error", self.page.locator("#vnc-clipboard-status").get_attribute("class"))
        self.assertEqual(self.host.clipboard_texts, [])
        self.assertEqual(self.fake_vnc.snapshot()["clipboard"], [])

        self.page.locator("#vnc-clipboard-text").fill("x" * 64001)
        self.page.locator('[data-action="send-to-mac"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-status')?.textContent === 'The clipboard text is too long. Use 64,000 characters or fewer.'"
        )
        self.assertEqual(self.host.clipboard_texts, [])
        self.assertEqual(self.fake_vnc.snapshot()["clipboard"], [])
        self.assertTrue(any("400" in error for error in self.console_errors))
        self.console_errors.clear()
        self.page.locator("#vnc-clipboard-text").fill("")

        self.page.evaluate("() => navigator.clipboard.writeText('')")
        self.page.locator('[data-action="paste-from-pc"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-status')?.textContent === 'The clipboard on this PC is empty.'"
        )

        text = "echo 'pasted from pc' && sw_vers 🔑"
        expected_ready = f"{len(text)} characters ready to send."
        self.page.evaluate("(text) => navigator.clipboard.writeText(text)", text)
        self.page.locator('[data-action="paste-from-pc"]').click()
        self.page.wait_for_function(
            "(expected) => document.getElementById('vnc-clipboard-status')?.textContent === expected",
            arg=expected_ready,
        )
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), text)
        self.assertIn("is-info", self.page.locator("#vnc-clipboard-status").get_attribute("class"))

        self.page.locator('[data-action="send-to-mac"]').click()
        _wait_until(lambda: self.host.clipboard_texts == [text], label="clipboard send after paste")
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-status')?.textContent.includes('Press Command+V in macOS.')"
        )
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), "")

        self.page.evaluate(
            """() => {
                Object.defineProperty(navigator, "clipboard", {
                    configurable: true,
                    value: { readText: () => Promise.reject(new Error("Clipboard permission denied")) },
                });
            }"""
        )
        self.page.locator('[data-action="paste-from-pc"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-status')?.textContent === 'Press Ctrl+V (or Command+V) in the text box to paste.'"
        )
        self.assertIn("is-info", self.page.locator("#vnc-clipboard-status").get_attribute("class"))
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), "")

        self.page.locator("#vnc-clipboard-text").focus()
        self.page.keyboard.press("Escape")
        self.page.wait_for_function("() => document.getElementById('vnc-clipboard-panel')?.hidden === true")
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), "")
        self.assertEqual(self.page.locator("#vnc-clipboard-status").text_content(), "")
        self.assertEqual(self.page.locator("#vnc-target canvas").count(), 1)
        self.assertEqual(self.fake_vnc.snapshot()["active_connections"], 1)
        self.assertIn("Live screen", self.page.locator("#stage-chip").inner_text())
        self.assert_clean_console()

    def test_display_clipboard_disconnect_during_send_does_not_leave_stale_state(self):
        gate = threading.Event()
        self.addCleanup(gate.set)

        def slow_copy(text: str) -> None:
            gate.wait(3)
            self.host.clipboard_texts.append(text)

        self.host.copy_to_clipboard = slow_copy
        self._connect_display()
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        text = "slow secret text"
        self.page.locator("#vnc-clipboard-text").fill(text)
        self.page.locator('[data-action="send-to-mac"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('vnc-clipboard-status')?.textContent === 'Sending to the Mac…'"
        )
        self.assertTrue(self.page.locator('[data-action="send-to-mac"]').is_disabled())

        self.page.locator('[data-action="disconnect-vnc"]').click()
        self.page.wait_for_function(
            "() => document.querySelector('#stage-body')?.textContent.includes('Your Mac is ready.')"
        )
        _wait_until(
            lambda: self.fake_vnc.snapshot()["active_connections"] == 0,
            label="display close during clipboard send",
        )
        gate.set()
        _wait_until(lambda: self.host.clipboard_texts == [text], label="slow clipboard copy completes")
        self.page.wait_for_function(
            "() => document.getElementById('toast-root')?.textContent.includes('Text copied to the Mac clipboard.')"
        )

        self.page.locator('[data-action="connect-vnc"]').first.click()
        self.page.wait_for_selector("#vnc-target canvas")
        self.page.wait_for_function("() => document.getElementById('vnc-connecting')?.hidden === true")
        _wait_until(
            lambda: self.fake_vnc.snapshot()["handshakes"] >= 2
            and self.fake_vnc.snapshot()["active_connections"] == 1,
            label="fake VNC reconnect after clipboard send",
        )
        self.page.locator('[data-action="toggle-vnc-clipboard"]').click()
        self.page.wait_for_selector("#vnc-clipboard-panel:not([hidden])")
        self.assertEqual(self.page.locator("#vnc-clipboard-status").text_content(), "")
        self.assertEqual(self.page.locator("#vnc-clipboard-text").input_value(), "")
        self.assertFalse(self.page.locator('[data-action="send-to-mac"]').is_disabled())
        self.assertEqual(self.page.locator("#vnc-target canvas").count(), 1)
        self.assertEqual(self.page_errors, [])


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

    def test_interrupted_saved_launch_opens_error_dialog(self):
        job_id = "b" * 16
        (self.data_dir / "launch_jobs.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "jobs": [
                        {
                            "id": job_id,
                            "app_id": self.record["id"],
                            "status": "running",
                            "phase": "copying",
                            "progress": 0.5,
                            "message": "Copying Test App to the Mac…",
                            "bytes_done": 5,
                            "bytes_total": 10,
                            "started_at": "2026-01-01T00:00:00Z",
                            "updated_at": "2026-01-01T00:00:00Z",
                            "finished_at": None,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        self.app.launch_jobs = LaunchJobManager(self.app.runtime, self.data_dir)
        self.open_app()
        self.page.wait_for_function(
            "() => document.querySelector('#modal-title')?.textContent === 'Could not launch Test App'",
            timeout=10000,
        )
        self.assertIn(
            "MacRunner restarted while this launch was running. Try again.",
            self.page.locator("#modal-body").inner_text(),
        )
        self.assertIn("Close", self.page.locator("#modal-foot").inner_text())
        self.page.locator('#modal-foot [data-action="close-modal"]').click()
        self.page.wait_for_function("() => !document.querySelector('#modal-root .modal')")
        launch = self.page.locator('button[data-action="launch"]').first
        launch.wait_for()
        self.assertFalse(launch.is_disabled())
        self.assertEqual(self.app.launch_jobs.list()[0]["error"]["code"], "launch_interrupted")
        self.assert_clean_console()

    def test_cancel_launch_from_modal(self):
        reached = threading.Event()

        def cancellable_launch(app_id, *, progress=None, cancel_event=None):
            progress({"phase": "waiting_ssh", "message": "Waiting for macOS SSH to answer…"})
            reached.set()
            if cancel_event is not None and cancel_event.wait(5):
                raise AppError("The launch was canceled.", code="launch_canceled", status=409)
            return {"app": self.record, "installed_now": False, "started_vm": False}

        self.app.runtime.launch = cancellable_launch
        self.open_app()
        launch = self.page.locator('button[data-action="launch"]').first
        launch.wait_for()
        launch.click()
        self.page.wait_for_function("() => document.querySelector('#modal-title')?.textContent === 'Launching Test App'")
        self.assertTrue(reached.wait(3))
        cancel_button = self.page.locator('#modal-foot [data-action="cancel-launch"]')
        cancel_button.wait_for()
        self.assertIn("Cancel launch", cancel_button.inner_text())
        cancel_button.click()
        self.page.wait_for_function("() => !document.querySelector('#modal-root .modal')")
        self.page.wait_for_function(
            "() => document.querySelector('#toast-root')?.textContent.includes('Canceled launching Test App.')"
        )
        jobs = self.app.launch_jobs.list()
        self.assertEqual(jobs[0]["status"], "canceled")
        launch.wait_for()
        self.page.wait_for_function(
            "() => { const b = document.querySelector('button[data-action=\"launch\"]'); return b && !b.disabled; }"
        )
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

    def test_app_detail_remove_dialog_and_confirm_remove(self):
        self.app.runtime.remove_remote = lambda app_id: {"remote_removed": False}
        self.open_app()
        self.page.locator('a.nav-item[href="#/library"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Library'")
        card = self.page.locator("[data-app-card]", has_text="Test App")
        card.wait_for()
        card.locator('button[data-action="detail"]').last.click()
        self.page.wait_for_function("() => document.querySelector('#modal-title')?.textContent === 'Test App'")
        body_text = self.page.locator("#modal-body").inner_text()
        self.assertIn("Bundle ID", body_text)
        self.assertIn("com.example.test", body_text)
        self.assertIn("v1.0", self.page.locator("#modal-root").inner_text())
        self.page.locator('#modal-foot [data-action="remove"]').click()
        self.page.wait_for_function("() => document.querySelector('#modal-title')?.textContent === 'Remove this app?'")
        self.assertIn("Test App", self.page.locator("#modal-body").inner_text())
        keep_button = self.page.locator('#modal-foot [data-action="close-modal"]')
        self.assertIn("Keep app", keep_button.inner_text())
        keep_button.click()
        self.page.wait_for_function("() => !document.querySelector('#modal-root .modal')")
        self.assertEqual(len(self.app.library.list_apps()), 1)

        card.locator('button[data-action="remove"]').click()
        self.page.wait_for_function("() => document.querySelector('#modal-title')?.textContent === 'Remove this app?'")
        self.page.locator('#modal-foot [data-action="confirm-remove"]').click()
        self.page.wait_for_function("() => document.querySelector('#toast-root')?.textContent.includes('Removed Test App from this PC')")
        self.page.wait_for_function("() => document.querySelector('#page')?.textContent.includes('No apps installed yet.')")
        self.page.wait_for_function("() => !document.querySelector('#modal-root .modal')")
        self.assertEqual(self.app.library.list_apps(), [])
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

        def fake_install(target, move_source=False, log=None, progress=None, cancel=None):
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
                return self.original_install_path(target, move_source=move_source, log=log, progress=progress, cancel=cancel)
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

    def test_interrupted_saved_install_opens_retry_dialog(self):
        bundle = self.data_dir / "MacAppsSource" / "Demo.app"
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            for path in sorted(bundle.rglob("*")):
                if path.is_file():
                    archive.write(path, "Demo.app/" + path.relative_to(bundle).as_posix())
        data = buffer.getvalue()
        created = self.app.uploads.create("file", "Demo.app.zip")
        session_id = created["session_id"]
        self.app.uploads.write_chunk(session_id, None, 0, io.BytesIO(data), len(data), total=len(data))
        job_id = "a" * 16
        (self.data_dir / "install_jobs.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "jobs": [
                        {
                            "id": job_id,
                            "name": "Demo.app.zip",
                            "source_kind": "file",
                            "size_bytes": len(data),
                            "status": "running",
                            "phase": "installing",
                            "progress": 0.5,
                            "message": "Installing…",
                            "started_at": "2026-01-01T00:00:00Z",
                            "updated_at": "2026-01-01T00:00:00Z",
                            "finished_at": None,
                            "error": None,
                            "app": None,
                            "warnings": [],
                            "log_id": "",
                            "steps": [],
                            "session_id": session_id,
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        self.app.installer.install_path = self.original_install_path
        self.app.install_jobs = InstallJobManager(self.app.uploads, self.app.installer, self.data_dir)
        self.open_app()
        self.page.wait_for_selector("#modal-root .modal", timeout=10000)
        self.assertIn(
            "MacRunner restarted while this install was running. Retry the install.",
            self.page.locator("#modal-body").inner_text(),
        )
        retry = self.page.locator('#modal-body button[data-action="retry-install"]')
        self.assertEqual(retry.count(), 1)
        self.assertIn("Retry install", retry.inner_text())
        retry.click()
        self.page.wait_for_selector('[data-action="launch-from-job"]', timeout=15000)
        _wait_until(lambda: len(self.app.library.list_apps()) == 1, timeout=10, label="retried interrupted app")
        self.assertFalse((self.data_dir / "tmp" / "uploads" / session_id).exists())
        jobs = self.app.install_jobs.list()
        self.assertEqual(len([job for job in jobs if job["status"] == "done"]), 1)
        self.assert_clean_console()

    def test_retry_failed_install_without_uploading_again(self):
        self.fail_demo_install = True
        self.open_app()
        self.page.locator('button[data-action="install"]').first.click()
        self.page.wait_for_function("() => document.querySelector('#modal-title')?.textContent === 'Install an app'")
        bundle = self.data_dir / "MacAppsSource" / "Demo.app"
        self.page.set_input_files("#folder-input", str(bundle))
        self.page.wait_for_selector('#modal-body .job-row.is-error', timeout=15000)
        error_row = self.page.locator("#modal-body .job-row.is-error")
        self.assertIn("Demo bundle is not valid.", error_row.inner_text())
        retry = error_row.locator('button[data-action="retry-install"]')
        self.assertEqual(retry.count(), 1)
        self.assertIn("Retry install", retry.inner_text())
        _wait_until(lambda: len(self.app.uploads.active_sessions()) == 1, timeout=5, label="saved upload session")
        saved = self.app.uploads.active_sessions()[0]
        self.fail_demo_install = False
        retry.click()
        self.page.wait_for_selector('[data-action="launch-from-job"]', timeout=15000)
        self.assertIn("Installed", self.page.locator("#modal-body").inner_text())
        _wait_until(lambda: len(self.app.library.list_apps()) == 1, timeout=10, label="retried app in library")
        self.assertFalse((self.data_dir / "tmp" / "uploads" / saved["session_id"]).exists())
        jobs = self.app.install_jobs.list()
        self.assertEqual(len([job for job in jobs if job["status"] == "done"]), 1)
        self.assert_clean_console()

    def test_folder_upload_drag_drop_overlay_and_drop_paths(self):
        self.open_app()
        self.page.locator('button[data-action="install"]').first.click()
        self.page.wait_for_function("() => document.querySelector('#modal-title')?.textContent === 'Install an app'")

        bundle = self.data_dir / "MacAppsSource" / "Demo.app"
        self.page.set_input_files("#folder-input", str(bundle))
        self.page.wait_for_selector('[data-action="launch-from-job"]', timeout=15000)
        body_text = self.page.locator("#modal-body").inner_text()
        self.assertIn("Demo.app", body_text)
        self.assertIn("Installed", body_text)
        self.assertIn("1 of 1 installed", self.page.locator("#modal-foot").inner_text())
        _wait_until(lambda: len(self.app.library.list_apps()) == 1, timeout=10, label="folder app in library")
        self.page.locator('#modal-foot [data-action="close-modal"]').click()
        self.page.wait_for_function("() => !document.querySelector('#modal-root .modal')")

        overlay = self.page.evaluate("""() => {
          const dt = new DataTransfer();
          dt.items.add(new File(["hello"], "notes.txt", {type: "text/plain"}));
          const fire = (type) => window.dispatchEvent(new DragEvent(type, {bubbles: true, cancelable: true, dataTransfer: dt}));
          fire("dragenter");
          const first = document.getElementById("drop-overlay").hidden;
          fire("dragenter");
          fire("dragleave");
          const nested = document.getElementById("drop-overlay").hidden;
          fire("dragleave");
          const done = document.getElementById("drop-overlay").hidden;
          return {first, nested, done};
        }""")
        self.assertEqual(overlay, {"first": False, "nested": False, "done": True})

        self.page.evaluate("""() => {
          const dt = new DataTransfer();
          dt.items.add(new File(["hello"], "notes.txt", {type: "text/plain"}));
          window.dispatchEvent(new DragEvent("drop", {bubbles: true, cancelable: true, dataTransfer: dt}));
        }""")
        self.page.wait_for_selector("#modal-body .job-row.is-error", timeout=10000)
        self.assertIn("Unsupported file type", self.page.locator("#modal-body .job-row.is-error").inner_text())
        self.assertIn("0 of 1 installed", self.page.locator("#modal-foot").inner_text())
        self.page.locator('#modal-foot [data-action="close-modal"]').click()
        self.page.wait_for_function("() => !document.querySelector('#modal-root .modal')")

        self.page.evaluate("""() => {
          const dt = new DataTransfer();
          dt.items.add(new File([new Uint8Array([1, 2, 3, 4])], "Drop Demo.dmg", {type: "application/octet-stream"}));
          window.dispatchEvent(new DragEvent("drop", {bubbles: true, cancelable: true, dataTransfer: dt}));
        }""")
        self.page.wait_for_selector("[data-pkg-guide]", timeout=15000)
        self.assertIn("Drop Demo.dmg", self.page.locator("#modal-body").inner_text())
        self.assert_clean_console()

    def test_failed_upload_then_close_and_reopen_dialog(self):
        self.open_app()
        self.page.locator('button[data-action="install"]').first.click()
        self.page.wait_for_function("() => document.querySelector('#modal-title')?.textContent === 'Install an app'")
        self.page.evaluate(
            """() => {
              window.__realXhr = window.XMLHttpRequest;
              window.XMLHttpRequest = class {
                constructor() {
                  this.upload = {};
                  this.status = 0;
                  this.responseText = "";
                }
                open() {}
                setRequestHeader() {}
                abort() {}
                send() {
                  setTimeout(() => {
                    this.status = 500;
                    this.responseText = JSON.stringify({ error: { message: "The upload failed on purpose.", code: "upload_failed" } });
                    this.onload?.();
                  }, 0);
                }
              };
            }"""
        )
        broken = self.data_dir / "Broken.dmg"
        broken.write_bytes(b"broken-dmg")
        self.page.set_input_files("#file-input", str(broken))
        self.page.wait_for_selector("#modal-body .job-row.is-error", timeout=10000)
        self.assertIn("The upload failed on purpose.", self.page.locator("#modal-body .job-row.is-error").inner_text())
        self.assertIn("0 of 1 installed", self.page.locator("#modal-foot").inner_text())
        self.page.locator('#modal-foot [data-action="close-modal"]').click()
        self.page.wait_for_function("() => !document.querySelector('#modal-root .modal')")
        self.assertEqual(len(self.app.library.list_apps()), 0)

        self.page.locator('button[data-action="install"]').first.click()
        self.page.wait_for_function("() => document.querySelector('#modal-title')?.textContent === 'Install an app'")
        self.assertEqual(self.page.locator("#modal-body .job-row").count(), 0)
        self.assertIn("Drop a DMG or .app here", self.page.locator("#modal-body").inner_text())
        self.page.evaluate("() => { window.XMLHttpRequest = window.__realXhr; }")
        bundle = self.data_dir / "MacAppsSource" / "Demo.app"
        self.page.set_input_files("#folder-input", str(bundle))
        self.page.wait_for_selector('[data-action="launch-from-job"]', timeout=15000)
        self.assertIn("1 of 1 installed", self.page.locator("#modal-foot").inner_text())
        _wait_until(lambda: len(self.app.library.list_apps()) == 1, timeout=10, label="folder app in library")
        self.assert_clean_console()

    def test_shared_upload_transport_chunks_resumes_and_aborts(self):
        self.open_app()
        result = self.page.evaluate(
            """async () => {
              const realXhr = window.XMLHttpRequest;
              const requests = [];
              let behavior = "ok";
              let hold = null;
              class FakeXhr {
                constructor() {
                  this.upload = {};
                  this.status = 0;
                  this.responseText = "";
                  this.headers = {};
                  this.aborted = false;
                }
                open(method, url) { this.method = method; this.url = url; }
                setRequestHeader(name, value) { this.headers[name] = value; }
                abort() {
                  this.aborted = true;
                  if (this.onabort) this.onabort();
                }
                send(body) {
                  const url = new URL(this.url, window.location.origin);
                  const offset = Number(url.searchParams.get("offset"));
                  const total = Number(url.searchParams.get("total"));
                  const size = body && typeof body.size === "number" ? body.size : 0;
                  this.upload.onprogress?.({ lengthComputable: true, loaded: size });
                  requests.push({
                    offset, total, size,
                    contentRange: this.headers["Content-Range"] || "",
                    path: url.searchParams.get("path") || "",
                  });
                  if (behavior === "abort") { hold = this; return; }
                  if (behavior === "drop-always") {
                    setTimeout(() => this.onerror?.(), 0);
                    return;
                  }
                  if (behavior === "drop-once" && requests.length === 2) {
                    behavior = "ok";
                    setTimeout(() => this.onerror?.(), 0);
                    return;
                  }
                  const uploaded = offset + size;
                  setTimeout(() => {
                    this.status = 200;
                    this.responseText = JSON.stringify({ uploaded, complete: uploaded >= total });
                    this.onload?.();
                  }, 0);
                }
              }
              window.XMLHttpRequest = FakeXhr;
              try {
                const { createUploadTransport } = await import("/static/upload.js");
                const apiCalls = [];
                const sleepCalls = [];
                const transport = createUploadTransport({
                  api: async (path) => {
                    apiCalls.push(path);
                    return { files: { "big.bin": { uploaded: 65536, complete: false } } };
                  },
                  sleep: async (ms) => { sleepCalls.push(ms); },
                });
                const file = new File([new Uint8Array(256 * 1024)], "big.bin");
                const progress = [];
                const chunked = await transport.uploadResumable("session-1", "Demo.app/big.bin", file, {
                  fileKey: "big.bin",
                  total: 256 * 1024,
                  chunkSize: 64 * 1024,
                  onProgress: (loaded) => progress.push(loaded),
                });
                const chunkedRequests = requests.slice();

                requests.length = 0;
                behavior = "drop-once";
                const resumed = await transport.uploadResumable("session-1", null, file, {
                  fileKey: "big.bin",
                  total: 256 * 1024,
                  chunkSize: 64 * 1024,
                });
                const resumedRequests = requests.slice();
                const resumeApiCalls = apiCalls.slice();
                const resumeSleepCalls = sleepCalls.slice();

                requests.length = 0;
                apiCalls.length = 0;
                sleepCalls.length = 0;
                behavior = "drop-always";
                const retryCap = await transport.uploadResumable("session-1", null, file, {
                  fileKey: "big.bin",
                  total: 256 * 1024,
                  chunkSize: 64 * 1024,
                }).then(() => null, (error) => ({ code: error.code, message: error.message }));
                const retryCapRequests = requests.length;
                const retryCapApiCalls = apiCalls.length;
                const retryCapSleeps = sleepCalls.slice();

                requests.length = 0;
                behavior = "ok";
                const empty = await transport.uploadResumable("session-1", null, new File([], "empty.bin"), {
                  fileKey: "empty.bin",
                  total: 0,
                  chunkSize: 64 * 1024,
                });
                const emptyRequest = requests[0];

                requests.length = 0;
                behavior = "abort";
                const controller = new AbortController();
                const pending = transport.uploadResumable("session-1", null, file, {
                  fileKey: "big.bin",
                  total: 256 * 1024,
                  chunkSize: 64 * 1024,
                  signal: controller.signal,
                }).then(() => null, (error) => ({ code: error.code, message: error.message }));
                const held = hold;
                controller.abort();
                const canceled = await pending;
                const afterAbort = await transport.uploadResumable("session-1", null, file, {
                  fileKey: "big.bin",
                  total: 256 * 1024,
                  chunkSize: 64 * 1024,
                  signal: controller.signal,
                }).then(() => null, (error) => error.code);
                return {
                  chunked, chunkedRequests, progress,
                  resumed, resumedRequests, apiCalls: resumeApiCalls, sleepCalls: resumeSleepCalls,
                  retryCap, retryCapRequests, retryCapApiCalls, retryCapSleeps,
                  empty, emptyRequest,
                  canceled, afterAbort, aborted: held ? held.aborted : false,
                };
              } finally {
                window.XMLHttpRequest = realXhr;
              }
            }"""
        )
        self.assertEqual(result["chunked"], {"ok": True, "uploaded": 262144, "complete": True})
        self.assertEqual([item["offset"] for item in result["chunkedRequests"]], [0, 65536, 131072, 196608])
        self.assertEqual(result["chunkedRequests"][0]["path"], "Demo.app/big.bin")
        self.assertEqual(result["chunkedRequests"][0]["contentRange"], "bytes 0-65535/262144")
        self.assertEqual(result["chunkedRequests"][0]["size"], 65536)
        self.assertEqual(result["progress"][-1], 262144)
        self.assertEqual(result["resumed"], {"ok": True, "uploaded": 262144, "complete": True})
        self.assertEqual([item["offset"] for item in result["resumedRequests"]], [0, 65536, 65536, 131072, 196608])
        self.assertEqual(result["apiCalls"], ["/api/install/upload/session-1"])
        self.assertEqual(result["sleepCalls"], [400])
        self.assertEqual(result["canceled"], {"code": "upload_canceled", "message": "The upload was canceled."})
        self.assertTrue(result["aborted"])
        self.assertEqual(result["afterAbort"], "upload_canceled")
        self.assertEqual(result["retryCap"]["code"], "upload_resume_failed")
        self.assertEqual(
            result["retryCap"]["message"],
            "The upload could not be resumed. Check that MacRunner is still running, then try again.",
        )
        self.assertEqual(result["retryCapRequests"], 6)
        self.assertEqual(result["retryCapApiCalls"], 5)
        self.assertEqual(result["retryCapSleeps"], [400, 800, 1200, 1600, 2000])
        self.assertEqual(result["empty"], {"ok": True, "uploaded": 0, "complete": True})
        self.assertEqual(
            result["emptyRequest"],
            {"offset": 0, "total": 0, "size": 0, "contentRange": "", "path": ""},
        )
        self.assert_clean_console()

    def test_cancel_install_upload_aborts_active_chunk(self):
        self.open_app()
        self.page.evaluate(
            """() => {
              const realXhr = window.XMLHttpRequest;
              window.__realXhr = realXhr;
              window.__uploadAborted = false;
              window.__uploadStarted = false;
              class HoldingXhr {
                constructor() { this.upload = {}; }
                open(method, url) { this.url = url; }
                setRequestHeader() {}
                abort() { window.__uploadAborted = true; if (this.onabort) this.onabort(); }
                send() { window.__uploadStarted = true; }
              }
              window.XMLHttpRequest = HoldingXhr;
            }"""
        )
        dmg = self.data_dir / "Cancel Demo.dmg"
        dmg.write_bytes(b"cancel-me")
        self.page.locator('button[data-action="install"]').first.click()
        self.page.wait_for_function("() => document.querySelector('#modal-title')?.textContent === 'Install an app'")
        self.page.set_input_files("#file-input", str(dmg))
        self.page.wait_for_function("() => window.__uploadStarted === true", timeout=10000)
        self.page.wait_for_selector('[data-action="cancel-install"]', timeout=10000)
        self.page.locator('[data-action="cancel-install"]').click()
        self.page.wait_for_selector("#modal-body .job-row.is-canceled", timeout=10000)
        self.page.wait_for_function("() => document.querySelector('#modal-foot')?.textContent.includes('0 of 1 installed')", timeout=10000)
        self.assertTrue(self.page.evaluate("() => window.__uploadAborted"))
        self.assertIn("Upload canceled", self.page.locator("#modal-body .job-row.is-canceled").inner_text())
        self.page.evaluate("() => { window.XMLHttpRequest = window.__realXhr; }")
        self.page.locator('#modal-foot [data-action="close-modal"]').click()
        self.page.wait_for_function("() => !document.querySelector('#modal-root .modal')")
        self.assert_clean_console()

    def test_transfer_send_uses_shared_upload_without_install_state(self):
        self.open_app()
        self.page.locator('a.nav-item[href="#/runtime"]').click()
        self.page.wait_for_selector("#runtime-transfer-host #transfer-card")
        source = self.data_dir / "notes.txt"
        source.write_text("hello from pc", encoding="utf-8")
        self.page.set_input_files("#transfer-file-input", str(source))
        self.page.wait_for_function(
            "() => document.querySelector('#runtime-transfer-host')?.textContent.includes('Sent notes.txt')",
            timeout=15000,
        )
        self.assertIn(
            "Sent notes.txt (13 B) to ~/MacRunner/notes.txt.",
            self.page.locator("#runtime-transfer-host").inner_text(),
        )
        self.assertIn(("send", "notes.txt", "MacRunner"), self.host_calls)
        self.assertEqual(self.page.locator("#modal-root .modal").count(), 0)
        self.assertEqual(self.app.library.list_apps(), [])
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
        self.page.locator("#mac-app-search").fill("   ")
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

        self.page.locator('a.nav-item[href="#/library"]').click()
        self.page.wait_for_function("() => document.querySelector('#page')?.textContent.includes('Demo')")
        self.assert_clean_console()



class BrowserJobHistoryTests(BrowserTestBase):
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
        staging = self.app.data_dir / "tmp" / "seed-browser-history"
        (staging / "Contents" / "MacOS").mkdir(parents=True)
        (staging / "Contents" / "Info.plist").write_text("<plist/>", encoding="utf-8")
        (staging / "Contents" / "MacOS" / "Test").write_text("#!/bin/sh\n", encoding="utf-8")
        self.record = self.app.library.finalize_install(self.record["id"], staging, self.record)
        (self.data_dir / "install_jobs.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "jobs": [
                        {
                            "id": "a" * 16,
                            "name": "Test App.app.zip",
                            "source_kind": "file",
                            "size_bytes": 2048,
                            "status": "done",
                            "phase": "done",
                            "progress": 1.0,
                            "message": "Installed on the Mac.",
                            "started_at": "2026-12-28T12:00:00Z",
                            "updated_at": "2026-12-28T12:00:05Z",
                            "finished_at": "2026-12-28T12:00:05Z",
                            "error": None,
                            "app": {"id": self.record["id"], "name": "Test App", "bundle_name": "Test App.app"},
                            "warnings": [],
                            "log_id": "",
                            "steps": [],
                            "session_id": "",
                        },
                        {
                            "id": "b" * 16,
                            "name": "Broken.app.zip",
                            "source_kind": "file",
                            "size_bytes": 1024,
                            "status": "error",
                            "phase": "error",
                            "progress": 0.5,
                            "message": "Install failed",
                            "started_at": "2026-12-28T11:00:00Z",
                            "updated_at": "2026-12-28T11:00:05Z",
                            "finished_at": "2026-12-28T11:00:05Z",
                            "error": {"code": "install_failed", "message": "Temporary install error.", "status": 500},
                            "app": None,
                            "warnings": [],
                            "log_id": "",
                            "steps": [],
                            "session_id": "",
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )
        (self.data_dir / "launch_jobs.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "jobs": [
                        {
                            "id": "c" * 16,
                            "app_id": self.record["id"],
                            "status": "done",
                            "phase": "done",
                            "progress": 1.0,
                            "message": "Launched",
                            "bytes_done": 0,
                            "bytes_total": 0,
                            "started_at": "2026-12-28T12:00:00Z",
                            "updated_at": "2026-12-28T12:00:02Z",
                            "finished_at": "2026-12-28T12:00:02Z",
                            "error": None,
                            "result": {
                                "app": {"id": self.record["id"], "name": "Test App"},
                                "installed_now": False,
                                "started_vm": False,
                            },
                        },
                        {
                            "id": "d" * 16,
                            "app_id": self.record["id"],
                            "status": "error",
                            "phase": "error",
                            "progress": 0.4,
                            "message": "Launch failed",
                            "bytes_done": 0,
                            "bytes_total": 0,
                            "started_at": "2026-12-28T11:00:00Z",
                            "updated_at": "2026-12-28T11:00:04Z",
                            "finished_at": "2026-12-28T11:00:04Z",
                            "error": {
                                "code": "ssh_timeout",
                                "message": "SSH did not answer within 180 seconds.",
                                "status": 504,
                            },
                            "result": None,
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )
        self.app.install_jobs = InstallJobManager(self.app.uploads, self.app.installer, self.data_dir)
        self.app.launch_jobs = LaunchJobManager(self.app.runtime, self.data_dir)

    def test_saved_job_history_view_and_clear_controls(self):
        self.open_app()
        self.page.locator('a.nav-item[href="#/runtime"]').click()
        self.page.wait_for_selector(
            '#runtime-job-history-host [data-job-history-section="install"] [data-job-id="aaaaaaaaaaaaaaaa"]',
            timeout=10000,
        )
        host = self.page.locator("#runtime-job-history-host")
        install_section = host.locator('[data-job-history-section="install"]')
        launch_section = host.locator('[data-job-history-section="launch"]')
        self.page.wait_for_selector(
            '#runtime-job-history-host [data-job-history-section="launch"] [data-job-id="dddddddddddddddd"]',
            timeout=10000,
        )
        self.assertIn("Saved job history", host.inner_text())
        self.assertIn("Install jobs (2)", install_section.inner_text())
        install_text = install_section.inner_text()
        self.assertIn("Test App", install_text)
        self.assertIn("Broken.app.zip", install_text)
        self.assertIn("Temporary install error.", install_text)
        self.assertIn("Installed", install_text)
        self.assertIn("Failed", install_text)
        self.assertEqual(install_section.locator("[data-job-id]").count(), 2)
        launch_text = launch_section.inner_text()
        self.assertIn("Launch jobs (2)", launch_text)
        self.assertIn("Test App", launch_text)
        self.assertIn("Launched", launch_text)
        self.assertIn("SSH did not answer within 180 seconds.", launch_text)
        self.assertEqual(launch_section.locator("[data-job-id]").count(), 2)

        install_section.locator('[data-action="clear-install-history"]').click()
        self.page.wait_for_selector("#modal-root .modal")
        self.assertEqual(self.page.locator("#modal-title").inner_text(), "Clear saved install jobs?")
        self.assertIn("2 finished install jobs", self.page.locator("#modal-body").inner_text())
        self.page.locator('#modal-foot [data-action="close-modal"]').click()
        self.page.wait_for_function("() => !document.querySelector('#modal-root .modal')")
        self.assertEqual(install_section.locator("[data-job-id]").count(), 2)
        self.assertEqual(len(self.app.install_jobs.list()), 2)

        install_section.locator('[data-action="clear-install-history"]').click()
        self.page.wait_for_selector(
            '#modal-root [data-action="confirm-clear-job-history"][data-job-kind="install"]'
        )
        self.page.locator(
            '#modal-root [data-action="confirm-clear-job-history"][data-job-kind="install"]'
        ).click()
        self.page.wait_for_function("() => !document.querySelector('#modal-root .modal')")
        self.page.wait_for_function(
            """() => document.querySelector('[data-job-history-section="install"]')?.textContent.includes('No saved install jobs yet.')"""
        )
        self.page.wait_for_function(
            "() => document.querySelector('#toast-root')?.textContent.includes('Cleared 2 finished install jobs.')"
        )
        self.assertEqual(install_section.locator("[data-job-id]").count(), 0)
        self.assertIn("Install jobs (0)", install_section.inner_text())
        self.assertTrue(install_section.locator('[data-action="clear-install-history"]').is_disabled())
        self.assertEqual(self.app.install_jobs.list(), [])
        self.assertEqual(len(self.app.launch_jobs.list()), 2)
        self.assertEqual(launch_section.locator("[data-job-id]").count(), 2)

        launch_section.locator('[data-action="clear-launch-history"]').click()
        self.page.wait_for_selector(
            '#modal-root [data-action="confirm-clear-job-history"][data-job-kind="launch"]'
        )
        self.assertEqual(self.page.locator("#modal-title").inner_text(), "Clear saved launch jobs?")
        self.page.locator(
            '#modal-root [data-action="confirm-clear-job-history"][data-job-kind="launch"]'
        ).click()
        self.page.wait_for_function("() => !document.querySelector('#modal-root .modal')")
        self.page.wait_for_function(
            """() => document.querySelector('[data-job-history-section="launch"]')?.textContent.includes('No saved launch jobs yet.')"""
        )
        self.page.wait_for_function(
            "() => document.querySelector('#toast-root')?.textContent.includes('Cleared 2 finished launch jobs.')"
        )
        self.assertEqual(launch_section.locator("[data-job-id]").count(), 0)
        self.assertIn("Launch jobs (0)", launch_section.inner_text())
        self.assertTrue(launch_section.locator('[data-action="clear-launch-history"]').is_disabled())
        self.assertEqual(self.app.launch_jobs.list(), [])
        host.locator('[data-action="refresh-job-history"]').click()
        self.page.wait_for_function(
            "() => { const b = document.querySelector('[data-action=\"refresh-job-history\"]'); return b && !b.disabled; }"
        )
        self.assertEqual(install_section.locator("[data-job-id]").count(), 0)
        self.assertEqual(launch_section.locator("[data-job-id]").count(), 0)
        self.assert_clean_console()

    def test_saved_job_history_load_failure_shows_retry_state(self):
        self.open_app()
        fail = lambda route: route.fulfill(
            status=500,
            content_type="application/json",
            body=json.dumps({"error": {"code": "server_error", "message": "History test failure."}}),
        )
        self.page.route("**/api/install/jobs", fail)
        self.page.route("**/api/launch/jobs", fail)
        self.page.locator('a.nav-item[href="#/runtime"]').click()
        self.page.wait_for_function(
            "() => document.querySelector('#runtime-job-history-host')?.textContent.includes('MacRunner could not load saved job history.')"
        )
        host = self.page.locator("#runtime-job-history-host")
        text = host.inner_text()
        self.assertIn("Try again", text)
        self.assertIn("Saved job history could not load.", text)
        self.assertNotIn("No saved install jobs yet.", text)
        self.assertNotIn("No saved launch jobs yet.", text)
        self.assertEqual(host.locator("[data-job-history-section]").count(), 0)
        self.page.unroute("**/api/install/jobs")
        self.page.unroute("**/api/launch/jobs")
        self.page.evaluate("() => { document.querySelector('#toast-root').innerHTML = ''; }")
        self.console_errors.clear()
        host.locator('.job-history-empty [data-action="refresh-job-history"]').click()
        self.page.wait_for_selector(
            '#runtime-job-history-host [data-job-history-section="install"] [data-job-id="aaaaaaaaaaaaaaaa"]',
            timeout=10000,
        )
        self.page.wait_for_selector(
            '#runtime-job-history-host [data-job-history-section="launch"] [data-job-id="dddddddddddddddd"]'
        )
        self.assertEqual(host.locator("[data-job-history-section]").count(), 2)
        self.assert_clean_console()


class BrowserInstallFlowHardeningTests(BrowserTestBase):
    def configure_app(self) -> None:
        self.setup = FakeSetupProvisioner(self.app.provisioner.vm_dir, ready=False)
        self.app.provisioner = self.setup
        self.app.runtime.provisioner = self.setup
        self.app.qemu.status = lambda config=None: _qemu_status(running=False)
        self.app.runtime.doctor = _fake_doctor

    def open_harness(self) -> None:
        self.open_app()
        self.page.evaluate(
            r"""async () => {
              const { createUploadTransport } = await import("/static/upload.js");
              const { createInstallFlowController, freshInstallState } = await import("/static/install-flow.js");
              const toasts = [];
              const errors = [];
              const apiCalls = [];
              const requests = [];
              let mode = "ok";
              let heldInfo = null;
              const heldItems = [];
              let beginCount = 0;

              class FakeXhr {
                constructor() {
                  this.upload = {};
                  this.status = 0;
                  this.responseText = "";
                  this.headers = {};
                }
                open(method, url) { this.method = method; this.url = url; }
                setRequestHeader(name, value) { this.headers[name] = value; }
                abort() { if (this.onabort) this.onabort(); }
                send(body) {
                  const url = new URL(this.url, window.location.origin);
                  const offset = Number(url.searchParams.get("offset"));
                  const total = Number(url.searchParams.get("total"));
                  const size = body && typeof body.size === "number" ? body.size : 0;
                  const session = url.pathname.split("/").pop();
                  requests.push({ offset, total, size, session });
                  if (mode === "hold") {
                    heldInfo = { xhr: this, offset, size, total };
                    return;
                  }
                  if (mode === "hold-all") {
                    heldItems.push({ xhr: this, offset, size, total });
                    return;
                  }
                  if (mode === "fail" || mode === "fail-once") {
                    if (mode === "fail-once") mode = "ok";
                    setTimeout(() => {
                      this.status = 500;
                      this.responseText = JSON.stringify({ error: { message: "The upload failed on purpose.", code: "upload_failed" } });
                      this.onload?.();
                    }, 0);
                    return;
                  }
                  const uploaded = offset + size;
                  setTimeout(() => {
                    this.status = 200;
                    this.responseText = JSON.stringify({ uploaded, complete: uploaded >= total });
                    this.onload?.();
                  }, 0);
                }
              }
              window.XMLHttpRequest = FakeXhr;

              const api = async (path, options = {}) => {
                const method = options.method || "GET";
                apiCalls.push([method, path]);
                if (path === "/api/install/logs?limit=8") return { logs: [] };
                if (path === "/api/install/begin") {
                  beginCount += 1;
                  return { session_id: `sess-${beginCount}`, filename: options.json?.filename || "app", chunk_size: 262144 };
                }
                if (method === "DELETE" && path.startsWith("/api/install/upload/")) return { ok: true };
                if (path === "/api/install/commit") {
                  return {
                    job: {
                      id: `commit-${beginCount}`,
                      status: "done",
                      app: { id: `app-${beginCount}`, name: "Demo", bundle_name: "Demo.app" },
                      warnings: [],
                      log_id: `log-${beginCount}`,
                    },
                  };
                }
                if (path.startsWith("/api/install/jobs/")) return { job: { id: "job", status: "done" } };
                if (path.startsWith("/api/install/upload/")) return { files: {} };
                return {};
              };
              const state = {
                route: "library",
                install: freshInstallState(),
                installLogs: [],
                modal: null,
                vnc: { status: "idle" },
              };
              const { uploadError, uploadResumable } = createUploadTransport({ api, sleep: async () => {} });
              const flow = createInstallFlowController({
                state,
                api,
                esc: (value) => String(value ?? ""),
                icon: () => "",
                appIcon: () => "",
                fmtBytes: (value) => `${Math.round(Number(value) || 0)} B`,
                fmtDateTime: () => "",
                sleep: async () => {},
                toast: (message, kind) => toasts.push({ message, kind }),
                showError: (error, fallback) => errors.push(error?.message || fallback),
                modalShell: ({ body = "", footer = "" } = {}) => body + footer,
                openModal: (html, meta = {}) => { state.modal = { type: meta.type || "generic" }; },
                bindAppIcons: () => {},
                refreshOverview: async () => {},
                refreshAppsAfterInstall: () => {},
                loadDoctor: () => {},
                uploadError,
                uploadResumable,
              });

              const terminal = new Set(["done", "error", "canceled"]);
              const waitFor = async (check, label) => {
                for (let i = 0; i < 400; i += 1) {
                  if (check()) return;
                  await new Promise((resolve) => setTimeout(resolve, 5));
                }
                throw new Error(`Timed out waiting for ${label}`);
              };
              window.__installHarness = {
                state,
                toasts,
                errors,
                apiCalls,
                requests,
                setMode(value) { mode = value; },
                startFile(name, bytes = 1024) {
                  const file = new File([new Uint8Array(bytes)], name, { type: "application/octet-stream" });
                  flow.handleFileInputChange({ target: { files: [file], value: "" } });
                },
                startFiles(names, bytes = 1024) {
                  const files = names.map((name) => new File([new Uint8Array(bytes)], name, { type: "application/octet-stream" }));
                  flow.handleFileInputChange({ target: { files, value: "" } });
                },
                startFolder(paths, bytes = 256) {
                  const files = paths.map((path) => {
                    const file = new File([new Uint8Array(bytes)], path.split("/").pop(), { type: "application/octet-stream" });
                    Object.defineProperty(file, "webkitRelativePath", { value: path });
                    return file;
                  });
                  flow.handleFolderInputChange({ target: { files, value: "" } });
                },
                waitRequests(count) {
                  return waitFor(() => requests.length >= count, `${count} upload requests`);
                },
                releaseHeld() {
                  if (!heldInfo) return false;
                  const { xhr, offset, size, total } = heldInfo;
                  heldInfo = null;
                  const uploaded = offset + size;
                  xhr.status = 200;
                  xhr.responseText = JSON.stringify({ uploaded, complete: uploaded >= total });
                  xhr.onload?.();
                  return true;
                },
                releaseAll() {
                  const items = heldItems.splice(0, heldItems.length);
                  for (const { xhr, offset, size, total } of items) {
                    const uploaded = offset + size;
                    xhr.status = 200;
                    xhr.responseText = JSON.stringify({ uploaded, complete: uploaded >= total });
                    xhr.onload?.();
                  }
                  return items.length;
                },
                async waitIdle() {
                  await waitFor(() => {
                    const jobs = state.install.jobs || [];
                    return !state.install.running && jobs.length > 0 && jobs.every((job) => terminal.has(job.status));
                  }, "install idle");
                },
                clearJobs() {
                  flow.clearInstallJobs();
                },
                snapshot() {
                  return {
                    install: {
                      running: state.install.running,
                      cancellable: state.install.cancellable,
                      cancelRequested: state.install.cancelRequested,
                      abortController: state.install.abortController ? "set" : null,
                      currentSessionId: state.install.currentSessionId,
                      jobs: (state.install.jobs || []).map((job) => ({
                        id: job.id,
                        name: job.name,
                        kind: job.kind,
                        status: job.status,
                        error: job.error,
                        hasFile: Boolean(job.file),
                        fileCount: job.fileCount ?? null,
                        entryCount: Array.isArray(job.entries) ? job.entries.length : null,
                        sessionId: job.sessionId ?? null,
                        logId: job.logId || "",
                      })),
                    },
                    toasts: toasts.slice(),
                    errors: errors.slice(),
                    apiCalls: apiCalls.slice(),
                    requests: requests.slice(),
                  };
                },
              };
            }"""
        )

    def test_failed_chunk_upload_cleans_up_job_and_abort_controller(self):
        self.open_harness()
        result = self.page.evaluate(
            """async () => {
              const h = window.__installHarness;
              h.setMode("fail");
              h.startFile("Broken.dmg");
              await h.waitIdle();
              const before = h.snapshot();
              h.clearJobs();
              return { before, cleared: h.snapshot() };
            }"""
        )
        snap = result["before"]
        install = snap["install"]
        self.assertFalse(install["running"])
        self.assertFalse(install["cancellable"])
        self.assertIsNone(install["abortController"])
        self.assertIsNone(install["currentSessionId"])
        self.assertEqual(len(install["jobs"]), 1)
        job = install["jobs"][0]
        self.assertEqual(job["name"], "Broken.dmg")
        self.assertEqual(job["status"], "error")
        self.assertEqual(job["error"], "The upload failed on purpose.")
        self.assertFalse(job["hasFile"])
        self.assertIsNone(job["sessionId"])
        self.assertEqual(snap["errors"], [])
        self.assertEqual(len(snap["requests"]), 1)
        self.assertEqual(snap["requests"][0]["session"], "sess-1")
        self.assertIn(["DELETE", "/api/install/upload/sess-1"], snap["apiCalls"])
        self.assertEqual(result["cleared"]["install"]["jobs"], [])
        self.assert_clean_console()

    def test_second_upload_after_failure_succeeds_and_cleans_up(self):
        self.open_harness()
        result = self.page.evaluate(
            """async () => {
              const h = window.__installHarness;
              h.setMode("fail");
              h.startFile("Broken.dmg");
              await h.waitIdle();
              const failed = h.snapshot();
              h.setMode("ok");
              h.startFile("Good.dmg");
              await h.waitIdle();
              return { failed, after: h.snapshot() };
            }"""
        )
        self.assertEqual(result["failed"]["install"]["jobs"][0]["status"], "error")
        after = result["after"]["install"]
        self.assertFalse(after["running"])
        self.assertFalse(after["cancellable"])
        self.assertIsNone(after["abortController"])
        self.assertIsNone(after["currentSessionId"])
        self.assertEqual(len(after["jobs"]), 1)
        job = after["jobs"][0]
        self.assertEqual(job["name"], "Good.dmg")
        self.assertEqual(job["status"], "done")
        self.assertFalse(job["hasFile"])
        self.assertIsNone(job["sessionId"])
        self.assertIn(["POST", "/api/install/commit"], result["after"]["apiCalls"])
        self.assertEqual([item["session"] for item in result["after"]["requests"]], ["sess-1", "sess-2"])
        self.assert_clean_console()

    def test_two_installs_at_once_rejects_second_and_cleans_up(self):
        self.open_harness()
        result = self.page.evaluate(
            """async () => {
              const h = window.__installHarness;
              h.setMode("hold");
              h.startFile("First.dmg");
              await h.waitRequests(1);
              h.startFile("Second.zip");
              await new Promise((resolve) => setTimeout(resolve, 20));
              const during = h.snapshot();
              const released = h.releaseHeld();
              await h.waitIdle();
              const after = h.snapshot();
              h.setMode("ok");
              h.startFile("Third.dmg");
              await h.waitIdle();
              return { during, released, after, final: h.snapshot() };
            }"""
        )
        during = result["during"]
        self.assertTrue(during["install"]["running"])
        self.assertEqual(during["install"]["abortController"], "set")
        self.assertEqual([job["name"] for job in during["install"]["jobs"]], ["First.dmg"])
        self.assertEqual(len(during["requests"]), 1)
        self.assertEqual(
            [(item["message"], item["kind"]) for item in during["toasts"]],
            [("Another install is still running. Wait for it to finish, then try again.", "warn")],
        )
        self.assertTrue(result["released"])
        after = result["after"]["install"]
        self.assertFalse(after["running"])
        self.assertFalse(after["cancellable"])
        self.assertIsNone(after["abortController"])
        self.assertIsNone(after["currentSessionId"])
        self.assertEqual([job["name"] for job in after["jobs"]], ["First.dmg"])
        self.assertEqual(after["jobs"][0]["status"], "done")
        self.assertFalse(after["jobs"][0]["hasFile"])
        final = result["final"]["install"]
        self.assertFalse(final["running"])
        self.assertIsNone(final["abortController"])
        self.assertEqual([job["name"] for job in final["jobs"]], ["Third.dmg"])
        self.assertEqual(final["jobs"][0]["status"], "done")
        self.assert_clean_console()

    def test_two_dropped_files_install_at_once_and_third_waits(self):
        self.open_harness()
        result = self.page.evaluate(
            """async () => {
              const h = window.__installHarness;
              h.setMode("hold-all");
              h.startFiles(["One.dmg", "Two.dmg", "Three.dmg"]);
              await h.waitRequests(2);
              await new Promise((resolve) => setTimeout(resolve, 30));
              const during = h.snapshot();
              const released = h.releaseAll();
              h.setMode("ok");
              await h.waitIdle();
              return { during, released, after: h.snapshot() };
            }"""
        )
        during = result["during"]["install"]
        self.assertTrue(during["running"])
        self.assertEqual([job["status"] for job in during["jobs"]], ["uploading", "uploading", "pending"])
        self.assertEqual([item["session"] for item in result["during"]["requests"]], ["sess-1", "sess-2"])
        self.assertEqual(result["released"], 2)
        after = result["after"]["install"]
        self.assertFalse(after["running"])
        self.assertEqual([job["status"] for job in after["jobs"]], ["done", "done", "done"])
        self.assertEqual([item["session"] for item in result["after"]["requests"]], ["sess-1", "sess-2", "sess-3"])
        self.assertEqual([job["name"] for job in after["jobs"]], ["One.dmg", "Two.dmg", "Three.dmg"])
        self.assert_clean_console()

    def test_folder_and_multi_job_cleanup_paths(self):
        self.open_harness()
        result = self.page.evaluate(
            """async () => {
              const h = window.__installHarness;
              h.setMode("fail");
              h.startFolder([
                "Demo.app/Contents/Info.plist",
                "Demo.app/Contents/MacOS/Demo",
              ]);
              await h.waitIdle();
              const folder = h.snapshot();
              h.setMode("fail-once");
              h.startFiles(["Bad.dmg", "Good.dmg"]);
              await h.waitIdle();
              return { folder, batch: h.snapshot() };
            }"""
        )
        folder_install = result["folder"]["install"]
        self.assertFalse(folder_install["running"])
        self.assertIsNone(folder_install["abortController"])
        self.assertIsNone(folder_install["currentSessionId"])
        self.assertEqual(len(folder_install["jobs"]), 1)
        folder_job = folder_install["jobs"][0]
        self.assertEqual(folder_job["kind"], "folder")
        self.assertEqual(folder_job["name"], "Demo.app")
        self.assertEqual(folder_job["status"], "error")
        self.assertEqual(folder_job["error"], "The upload failed on purpose.")
        self.assertFalse(folder_job["hasFile"])
        self.assertEqual(folder_job["fileCount"], 2)
        self.assertEqual(folder_job["entryCount"], 0)
        self.assertIsNone(folder_job["sessionId"])
        self.assertIn(["DELETE", "/api/install/upload/sess-1"], result["folder"]["apiCalls"])

        batch = result["batch"]
        batch_install = batch["install"]
        self.assertFalse(batch_install["running"])
        self.assertFalse(batch_install["cancellable"])
        self.assertIsNone(batch_install["abortController"])
        self.assertIsNone(batch_install["currentSessionId"])
        self.assertEqual([job["name"] for job in batch_install["jobs"]], ["Bad.dmg", "Good.dmg"])
        self.assertEqual([job["status"] for job in batch_install["jobs"]], ["error", "done"])
        for job in batch_install["jobs"]:
            self.assertFalse(job["hasFile"])
            self.assertIsNone(job["sessionId"])
        self.assertEqual([item["session"] for item in batch["requests"]], ["sess-1", "sess-2", "sess-3"])
        self.assertIn(["DELETE", "/api/install/upload/sess-2"], batch["apiCalls"])
        self.assertNotIn(["DELETE", "/api/install/upload/sess-3"], batch["apiCalls"])
        self.assertIn(["POST", "/api/install/commit"], batch["apiCalls"])
        self.assert_clean_console()


class BrowserPreflightPreviewQueueTests(BrowserTestBase):
    HOST = "mac.example.test"
    PREFLIGHT_OUTPUT = (
        f"{PREFLIGHT_MARKER}\n"
        "OS=Darwin\n"
        "VERSION=14.5\n"
        "ARCH=arm64\n"
        "CPU=Apple M2\n"
        "FREE_KB=204800\n"
        "APPS=ok\n"
        "PBCOPY=ok\n"
        "PBPASTE=ok\n"
        f"{PREFLIGHT_END}\n"
    )

    def configure_app(self) -> None:
        self.setup = FakeSetupProvisioner(self.app.provisioner.vm_dir, ready=False)
        self.app.provisioner = self.setup
        self.app.runtime.provisioner = self.setup
        self.app.qemu.status = lambda config=None: _qemu_status(running=False)
        self.app.runtime.doctor = _fake_doctor
        self.app.config_store.update(
            {
                "runtime": {
                    "mode": "remote",
                    "ssh": {"host": self.HOST, "port": 22, "user": "tester", "key_path": ""},
                }
            }
        )
        self.install_host = _BrowserQueueHost(self.PREFLIGHT_OUTPUT)
        self.app.runtime.get_host = lambda cfg=None: self.install_host
        self._sock_patch = mock.patch("macrunner.preflight.create_connection")
        self._sock_patch.start()
        self.records = []
        for app_id, name in (("abcdef012345", "Test App"), ("abcdef012346", "Second App")):
            record = {
                "id": app_id,
                "name": name,
                "bundle_id": f"com.example.{app_id}",
                "bundle_name": f"{name}.app",
                "executable": name.replace(" ", ""),
                "fingerprint": "a" * 64,
                "architectures": ["arm64"],
                "min_macos": "13.0",
                "size_bytes": 1024 * 1024,
                "version": "1.0",
                "added_at": now_iso(),
                "app_dir": "app",
            }
            staging = self.app.data_dir / "tmp" / f"seed-{app_id}"
            (staging / "Contents" / "MacOS").mkdir(parents=True, exist_ok=True)
            (staging / "Contents" / "Info.plist").write_text("<plist version=\"1.0\"/>", encoding="utf-8")
            (staging / "Contents" / "MacOS" / record["executable"]).write_text("#!/bin/sh\n", encoding="utf-8")
            self.records.append(self.app.library.finalize_install(app_id, staging, record))

    def tearDown(self):
        self.install_host.release.set()
        try:
            super().tearDown()
        finally:
            self._sock_patch.stop()

    def test_runtime_preflight_and_bundle_preview_list_lines_files_and_sizes(self):
        self.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.base_url)
        self.open_app()
        self.page.locator('a.nav-item[href="#/runtime"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
        self.page.wait_for_selector("#preflight-card")
        self.assertIn("Readiness", self.page.locator("#readiness-title").inner_text())
        self.assertIn("macrunner preflight", self.page.locator("#preflight-card").inner_text())
        self.assertTrue(self.page.locator('button[data-action="copy-preflight-report"]').is_disabled())
        self.page.wait_for_selector("#bundle-preview-card .bundle-file-row")
        self.assertIn("Secrets are hidden", self.page.locator("#bundle-preview-card").inner_text())

        self.page.locator('button[data-action="run-preflight"]').click()
        self.page.wait_for_function(
            "() => document.querySelectorAll('#preflight-card .preflight-line').length === 10"
        )
        lines = self.page.locator("#preflight-card .preflight-line").all_inner_texts()
        self.assertEqual(
            lines,
            [
                f"PASS Host reachable: {self.HOST}:22 answered.",
                f"PASS SSH login: Logged in as tester@{self.HOST}.",
                "PASS macOS version: macOS 14.5.",
                "PASS Free disk space: 200.0 MB free.",
                "PASS CPU type: arm64 (Apple M2).",
                "PASS Applications folder: ~/Applications/MacRunner is writable.",
                "PASS Clipboard copy (pbcopy): pbcopy is available over SSH.",
                "PASS Clipboard paste (pbpaste): pbpaste read the Mac clipboard over SSH.",
                "PASS Second App: fits this Mac.",
                "PASS Test App: fits this Mac.",
            ],
        )
        self.assertEqual(self.page.locator("#preflight-card .preflight-badge").all_inner_texts(), ["PASS"] * 10)
        self.assertIn("Ready: all checks passed.", self.page.locator("#preflight-card .preflight-summary").inner_text())
        self.assertEqual(
            self.page.locator("#preflight-card .preflight-app-total").inner_text(),
            "All apps: 2 checked · 2 passed · 0 failed",
        )
        self.assertEqual(self.page.locator("#preflight-card .preflight-failure-row").count(), 0)
        self.assertTrue((self.data_dir / "preflight.json").is_file())

        copy_button = self.page.locator('button[data-action="copy-preflight-report"]')
        self.assertTrue(copy_button.is_enabled())
        copy_button.click()
        self.page.wait_for_function(
            "() => document.getElementById('toast-root')?.textContent.includes('Readiness report copied.')"
        )
        report = self.page.evaluate("() => navigator.clipboard.readText()")
        self.assertTrue(report.startswith("## MacRunner readiness report\n"))
        self.assertIn(f"- Target: remote tester@{self.HOST}:22", report)
        self.assertIn("- Apps: 2 checked, 2 passed, 0 failed", report)
        self.assertIn("- Result: PASS (10 passed, 0 failed)", report)
        self.assertNotIn("- App:", report)
        self.assertNotIn("- Failed apps:", report)
        for line in lines:
            self.assertIn(f"- [x] {line}", report)
        self.assertNotIn("- [ ]", report)
        self.assertTrue(report.endswith("\n"))

        rows = self.page.locator("#bundle-preview-card .bundle-file-row")
        paths = [rows.nth(index).locator(".bundle-file-path").inner_text() for index in range(rows.count())]
        sizes = [rows.nth(index).locator(".bundle-file-size").inner_text() for index in range(rows.count())]
        for path in (
            "README.txt",
            "manifest.json",
            "diagnostics.json",
            "preflight.json",
            "preflight_history.json",
            "all_apps_history.json",
            "all_apps_comparison.json",
            "clipboard_status.json",
            "logs/setup.log",
            "logs/vm.log",
            "logs/launch.log",
        ):
            self.assertIn(path, paths)
        self.assertEqual(len(sizes), len(paths))
        for size in sizes:
            self.assertRegex(size, r"^\d+(\.\d+)? (B|KB|MB)$")

        download = self.page.locator('#bundle-preview-card a[href="/api/support/bundle"][download]')
        self.assertEqual(download.count(), 1)
        self.assertEqual(download.inner_text().strip(), "Download support bundle")
        with self.page.expect_download() as event:
            download.click()
        path = event.value.path()
        self.assertIsNotNone(path)
        with zipfile.ZipFile(path) as archive:
            saved = json.loads(archive.read("preflight.json").decode("utf-8"))
            history = json.loads(archive.read("preflight_history.json").decode("utf-8"))
            all_apps = json.loads(archive.read("all_apps_history.json").decode("utf-8"))
            comparison = json.loads(archive.read("all_apps_comparison.json").decode("utf-8"))
            manifest = json.loads(archive.read("manifest.json").decode("utf-8"))
            clipboard = json.loads(archive.read("clipboard_status.json").decode("utf-8"))
            names = archive.namelist()
        self.assertTrue(saved["ok"])
        self.assertEqual(saved["lines"], lines)
        self.assertEqual(len(history), 1)
        self.assertEqual(history[0]["lines"], lines)
        self.assertTrue(history[0]["all_apps"])
        self.assertEqual(len(all_apps), 1)
        self.assertEqual(all_apps[0]["label"], "All apps")
        self.assertEqual(all_apps[0]["lines"], lines)
        self.assertEqual([item["path"] for item in manifest["files"]], names)
        all_apps_row = next(item for item in manifest["files"] if item["path"] == "all_apps_history.json")
        self.assertEqual(all_apps_row["entry_count"], 1)
        self.assertFalse(comparison["has_previous"])
        self.assertEqual(comparison["lines"], [])
        comparison_row = next(item for item in manifest["files"] if item["path"] == "all_apps_comparison.json")
        self.assertFalse(comparison_row["has_previous"])
        self.assertEqual(comparison_row["new_failure_count"], 0)
        self.assertEqual(comparison_row["fixed_count"], 0)
        self.assertEqual(clipboard["note"], "No clipboard status has been saved yet.")
        self.assert_clean_console()

    def test_readiness_panel_shows_failed_check_and_copies_failed_report(self):
        self.install_host.preflight_output = (
            f"{PREFLIGHT_MARKER}\n"
            "OS=Darwin\n"
            "VERSION=14.5\n"
            "ARCH=arm64\n"
            "CPU=Apple M2\n"
            "FREE_KB=204800\n"
            "APPS=ok\n"
            "PBCOPY=missing\n"
            "PBPASTE=fail\n"
            f"{PREFLIGHT_END}\n"
        )
        self.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.base_url)
        self.open_app()
        self.page.locator('a.nav-item[href="#/runtime"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
        self.page.wait_for_selector("#preflight-card")
        self.page.locator('button[data-action="run-preflight"]').click()
        self.page.wait_for_function(
            "() => document.querySelectorAll('#preflight-card .preflight-line').length === 10"
        )
        failed = self.page.locator("#preflight-card .preflight-line.is-fail")
        self.assertEqual(failed.count(), 2)
        failed_texts = failed.all_inner_texts()
        self.assertIn("FAIL Clipboard copy (pbcopy): pbcopy is not available on the Mac.", failed_texts)
        self.assertIn(
            "FAIL Clipboard paste (pbpaste): pbpaste is available, but it could not read the Mac clipboard. Check that the Mac has an active user session.",
            failed_texts,
        )
        self.assertEqual(self.page.locator('#preflight-card .preflight-line[data-status="pass"]').count(), 8)
        self.assertEqual(self.page.locator('#preflight-card .preflight-line[data-status="fail"]').count(), 2)
        self.assertIn("Not ready: one or more checks failed.", self.page.locator("#preflight-card .preflight-summary").inner_text())
        self.assertEqual(
            self.page.locator("#preflight-card .preflight-app-total").inner_text(),
            "All apps: 2 checked · 2 passed · 0 failed",
        )
        self.assertEqual(self.page.locator("#preflight-card .preflight-failure-row").count(), 0)

        self.page.locator('button[data-action="copy-preflight-report"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('toast-root')?.textContent.includes('Readiness report copied.')"
        )
        report = self.page.evaluate("() => navigator.clipboard.readText()")
        self.assertIn("- Apps: 2 checked, 2 passed, 0 failed", report)
        self.assertIn("- Result: FAIL (8 passed, 2 failed)", report)
        self.assertIn("- [ ] FAIL Clipboard copy (pbcopy): pbcopy is not available on the Mac.", report)
        self.assertIn(
            "- [ ] FAIL Clipboard paste (pbpaste): pbpaste is available, but it could not read the Mac clipboard. Check that the Mac has an active user session.",
            report,
        )
        self.assertIn(f"- [x] PASS Host reachable: {self.HOST}:22 answered.", report)
        self.assertEqual(report.count("- [x] PASS "), 8)
        self.assertEqual(report.count("- [ ] FAIL "), 2)
        self.assertNotIn("- [x] FAIL", report)
        self.assert_clean_console()

    def test_all_apps_failed_list_rechecks_only_failed_apps_until_they_pass(self):
        self.app.library.update_app("abcdef012346", min_macos="15.0")
        self.open_app()
        self.page.locator('a.nav-item[href="#/runtime"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
        self.page.wait_for_selector("#preflight-card")
        self.page.locator('button[data-action="run-preflight"]').click()
        self.page.wait_for_function("() => document.querySelectorAll('#preflight-card .preflight-line').length === 10")
        self.page.wait_for_selector('#preflight-card button[data-action="recheck-preflight-failed"]')
        recheck_button = self.page.locator('#preflight-card button[data-action="recheck-preflight-failed"]')
        self.assertEqual(recheck_button.inner_text().strip(), "Recheck failed apps")
        failures = self.page.locator("#preflight-card .preflight-failures")
        self.assertIn("Second App", failures.inner_text())
        self.assertEqual(
            self.page.locator("#preflight-card .preflight-app-total").inner_text(),
            "All apps: 2 checked · 1 passed · 1 failed",
        )
        self.assertEqual(self.install_host.preflight_calls, 1)
        first_history = self.page.locator("#preflight-card .preflight-history-row").first
        self.assertEqual(first_history.locator(".preflight-history-count").inner_text(), "9 passed, 1 failed")

        self.install_host.preflight_output = self.PREFLIGHT_OUTPUT.replace("VERSION=14.5", "VERSION=15.0")
        recheck_button.click()
        self.page.wait_for_function("() => document.querySelectorAll('#preflight-card .preflight-line').length === 9")
        self.page.wait_for_function(
            "() => document.getElementById('toast-root')?.textContent.includes('Rechecked failed apps. All passed.')"
        )
        lines = self.page.locator("#preflight-card .preflight-line").all_inner_texts()
        self.assertEqual(lines[-1], "PASS Second App: fits this Mac.")
        self.assertEqual(self.install_host.preflight_calls, 2)
        self.assertEqual(self.page.locator("#preflight-card .preflight-failure-row").count(), 0)
        self.assertEqual(self.page.locator('#preflight-card button[data-action="recheck-preflight-failed"]').count(), 0)
        self.assertEqual(
            self.page.locator("#preflight-card .preflight-app-total").inner_text(),
            "All apps: 1 checked · 1 passed · 0 failed",
        )
        first_history = self.page.locator("#preflight-card .preflight-history-row").first
        self.assertEqual(first_history.locator(".preflight-history-count").inner_text(), "9 passed")
        compact = self.page.locator("#preflight-card .preflight-allapps-item").first
        self.assertEqual(compact.locator(".preflight-allapps-tag").inner_text(), "Recheck")
        self.assertEqual(
            compact.locator(".preflight-allapps-counts").inner_text(),
            "1 checked · 1 passed · 0 failed",
        )
        saved = json.loads((self.data_dir / "preflight_history.json").read_text(encoding="utf-8"))
        self.assertEqual(len(saved), 2)
        self.assertTrue(saved[0]["recheck_failed"])
        self.assertEqual(saved[0]["app_summary"]["total"], 1)
        self.assertEqual(saved[0]["app_summary"]["passed"], 1)
        self.assert_clean_console()

    def test_overview_all_apps_summary_shows_no_runs_yet(self):
        self.open_app()
        self.page.wait_for_selector("#overview-preflight-summary-card")
        card = self.page.locator("#overview-preflight-summary-card")
        self.assertIn("All apps readiness", card.inner_text())
        self.assertIn("No All apps run yet.", card.inner_text())
        self.assertEqual(card.locator('button[data-action="recheck-overview-failed"]').count(), 0)
        link = card.locator('a[href="#/runtime"]')
        self.assertEqual(link.count(), 1)
        self.assertIn("Run a readiness check", link.inner_text())
        link.click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
        self.assert_clean_console()

    def test_overview_all_apps_summary_rechecks_failed_apps_and_opens_full_report(self):
        self.app.library.update_app("abcdef012346", min_macos="15.0")
        self.open_app()
        self.page.wait_for_selector("#overview-preflight-summary-card")
        self.assertIn("No All apps run yet.", self.page.locator("#overview-preflight-summary-card").inner_text())

        self.page.locator('a.nav-item[href="#/runtime"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
        self.page.wait_for_selector('#preflight-card button[data-action="run-preflight"]')
        self.page.locator('button[data-action="run-preflight"]').click()
        self.page.wait_for_function("() => document.querySelectorAll('#preflight-card .preflight-line').length === 10")
        self.page.wait_for_function(
            "() => document.querySelector('#preflight-card .preflight-app-total')?.textContent === 'All apps: 2 checked · 1 passed · 1 failed'"
        )
        self.assertEqual(self.install_host.preflight_calls, 1)

        self.page.locator('a.nav-item[href="#/overview"]').click()
        self.page.wait_for_function(
            "() => document.querySelector('#page h1')?.textContent === 'Run Mac apps without leaving this PC.'"
        )
        self.page.wait_for_function(
            "() => document.querySelector('#overview-preflight-summary-card .overview-allapps-failed')?.textContent === '1 failed'"
        )
        card = self.page.locator("#overview-preflight-summary-card")
        self.assertIn("Latest All apps readiness", card.inner_text())
        self.assertEqual(card.locator(".overview-allapps-checked").inner_text(), "2 checked")
        self.assertEqual(card.locator(".overview-allapps-passed").inner_text(), "1 passed")
        self.assertEqual(card.locator(".overview-allapps-failed").inner_text(), "1 failed")
        stored = json.loads((self.data_dir / "all_apps_history.json").read_text(encoding="utf-8"))
        when = card.locator(".overview-allapps-time")
        self.assertTrue(when.inner_text().strip())
        self.assertEqual(when.get_attribute("datetime"), stored[0]["generated_at"])
        button = card.locator('button[data-action="recheck-overview-failed"]')
        self.assertEqual(button.count(), 1)
        self.assertEqual(button.inner_text().strip(), "Recheck failed apps")
        link = card.locator('a[data-action="open-overview-preflight-report"]')
        self.assertEqual(link.count(), 1)
        self.assertIn("Open full report", link.inner_text())
        self.assertEqual(link.get_attribute("href"), "#/runtime")
        button.focus()
        self.page.wait_for_timeout(6500)
        self.assertEqual(
            self.page.evaluate("() => document.activeElement?.dataset?.action || ''"),
            "recheck-overview-failed",
        )

        self.install_host.preflight_output = self.PREFLIGHT_OUTPUT.replace("VERSION=14.5", "VERSION=15.0")
        button.click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
        self.page.wait_for_function("() => document.querySelectorAll('#preflight-card .preflight-line').length === 9")
        self.page.wait_for_function(
            "() => document.getElementById('toast-root')?.textContent.includes('Rechecked failed apps. All passed.')"
        )
        lines = self.page.locator("#preflight-card .preflight-line").all_inner_texts()
        self.assertEqual(lines[-1], "PASS Second App: fits this Mac.")
        self.assertEqual(self.install_host.preflight_calls, 2)
        self.assertEqual(
            self.page.locator("#preflight-card .preflight-app-total").inner_text(),
            "All apps: 1 checked · 1 passed · 0 failed",
        )
        self.assertEqual(
            self.page.locator("#preflight-card .preflight-allapps-item").first.locator(".preflight-allapps-tag").inner_text(),
            "Recheck",
        )
        stored = json.loads((self.data_dir / "all_apps_history.json").read_text(encoding="utf-8"))
        self.assertTrue(stored[0]["recheck_failed"])

        self.page.locator("#preflight-app").select_option("abcdef012345")
        self.page.wait_for_function(
            "() => document.querySelector('#preflight-card button[data-action=\"run-preflight\"]')?.textContent.includes('Check app')"
        )
        self.page.locator('button[data-action="run-preflight"]').click()
        self.page.wait_for_function("() => document.querySelectorAll('#preflight-card .preflight-line').length === 8")
        self.page.wait_for_function("() => !document.querySelector('#preflight-card .preflight-app-total')")
        self.page.wait_for_function("() => document.querySelectorAll('#preflight-card .preflight-history-row').length === 3")

        self.page.locator('a.nav-item[href="#/overview"]').click()
        self.page.wait_for_function(
            "() => document.querySelector('#page h1')?.textContent === 'Run Mac apps without leaving this PC.'"
        )
        self.page.wait_for_function(
            "() => document.querySelector('#overview-preflight-summary-card .overview-allapps-failed')?.textContent === '0 failed'"
        )
        card = self.page.locator("#overview-preflight-summary-card")
        self.assertEqual(card.locator('button[data-action="recheck-overview-failed"]').count(), 0)
        self.assertEqual(card.locator(".preflight-allapps-tag").inner_text(), "Recheck")
        self.assertEqual(card.locator(".overview-allapps-checked").inner_text(), "1 checked")
        self.assertEqual(card.locator(".overview-allapps-passed").inner_text(), "1 passed")
        card.locator('a[data-action="open-overview-preflight-report"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
        self.page.wait_for_function("() => document.querySelectorAll('#preflight-card .preflight-line').length === 9")
        self.page.wait_for_function(
            "() => document.querySelector('#preflight-card .preflight-app-total')?.textContent === 'All apps: 1 checked · 1 passed · 0 failed'"
        )
        lines = self.page.locator("#preflight-card .preflight-line").all_inner_texts()
        self.assertEqual(lines[-1], "PASS Second App: fits this Mac.")
        self.assertEqual(self.install_host.preflight_calls, 3)
        self.assert_clean_console()

    def test_sidebar_readiness_badge_shows_failed_count_and_clears_after_pass(self):
        self.app.library.update_app("abcdef012345", min_macos="15.0")
        self.app.library.update_app("abcdef012346", min_macos="15.0")
        self.open_app()
        badge = self.page.locator("#nav-readiness-badge")
        self.assertTrue(badge.evaluate("(el) => el.hidden"))
        self.assertEqual(badge.inner_text(), "")

        self.page.locator('a.nav-item[href="#/runtime"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
        self.page.wait_for_selector('#preflight-card button[data-action="run-preflight"]')
        self.page.locator('button[data-action="run-preflight"]').click()
        self.page.wait_for_function(
            "() => document.querySelector('#preflight-card .preflight-app-total')?.textContent === 'All apps: 2 checked · 0 passed · 2 failed'"
        )
        self.page.wait_for_function(
            "() => { const el = document.getElementById('nav-readiness-badge'); return el && !el.hidden && el.textContent === '2'; }"
        )
        self.assertEqual(badge.get_attribute("title"), "2 failed apps in the latest All apps run")
        self.assertEqual(badge.get_attribute("aria-label"), "2 failed apps in the latest All apps run")

        self.page.locator('a.nav-item[href="#/overview"]').click()
        self.page.wait_for_function(
            "() => document.querySelector('#page h1')?.textContent === 'Run Mac apps without leaving this PC.'"
        )
        self.page.wait_for_function(
            "() => { const el = document.getElementById('nav-readiness-badge'); return el && !el.hidden && el.textContent === '2'; }"
        )

        self.app.library.update_app("abcdef012345", min_macos="13.0")
        self.app.library.update_app("abcdef012346", min_macos="13.0")
        self.page.locator('a.nav-item[href="#/runtime"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
        self.page.wait_for_selector('#preflight-card button[data-action="run-preflight"]')
        self.page.wait_for_function(
            "() => { const btn = document.querySelector('#preflight-card button[data-action=\"recheck-preflight-failed\"]'); return btn && !btn.disabled; }"
        )
        self.page.locator('button[data-action="recheck-preflight-failed"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('toast-root')?.textContent.includes('Rechecked failed apps. All passed.')"
        )
        self.page.wait_for_function(
            "() => { const el = document.getElementById('nav-readiness-badge'); return el && el.hidden && el.textContent === ''; }"
        )
        self.assertEqual(badge.get_attribute("title"), "")
        self.assertIsNone(badge.get_attribute("aria-label"))

        self.app.library.update_app("abcdef012346", min_macos="15.0")
        self.page.locator('button[data-action="run-preflight"]').click()
        self.page.wait_for_function(
            "() => document.querySelector('#preflight-card .preflight-app-total')?.textContent === 'All apps: 2 checked · 1 passed · 1 failed'"
        )
        self.page.wait_for_function(
            "() => { const el = document.getElementById('nav-readiness-badge'); return el && !el.hidden && el.textContent === '1'; }"
        )
        self.assertEqual(badge.get_attribute("title"), "1 failed app in the latest All apps run")
        self.assert_clean_console()

    def test_overview_comparison_first_run_new_failure_fixed_and_both(self):
        def open_overview_card():
            self.page.locator('a.nav-item[href="#/overview"]').click()
            self.page.wait_for_function(
                "() => document.querySelector('#page h1')?.textContent === 'Run Mac apps without leaving this PC.'"
            )
            self.page.wait_for_selector("#overview-preflight-summary-card")

        def run_all_apps(expected_total):
            self.page.locator('a.nav-item[href="#/runtime"]').click()
            self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
            self.page.wait_for_selector('#preflight-card button[data-action="run-preflight"]')
            self.page.wait_for_function(
                "() => { const select = document.getElementById('preflight-app'); return select && select.value === ''; }"
            )
            self.page.locator('button[data-action="run-preflight"]').click()
            expected_json = json.dumps(expected_total)
            self.page.wait_for_function(
                f"() => {{ const btn = document.querySelector('#preflight-card button[data-action=\"run-preflight\"]'); return btn && !btn.disabled && document.querySelector('#preflight-card .preflight-app-total')?.textContent === {expected_json}; }}"
            )

        self.open_app()
        self.page.wait_for_selector("#overview-preflight-summary-card")
        self.assertIn("No All apps run yet.", self.page.locator("#overview-preflight-summary-card").inner_text())
        self.assertEqual(self.page.locator("#overview-preflight-summary-card .overview-allapps-compare").count(), 0)

        self.app.library.update_app("abcdef012345", min_macos="15.0")
        run_all_apps("All apps: 2 checked · 1 passed · 1 failed")
        open_overview_card()
        self.page.wait_for_function(
            "() => document.querySelector('#overview-preflight-summary-card .overview-allapps-compare')?.dataset.compare === 'first-run'"
        )
        first = self.page.locator("#overview-preflight-summary-card .overview-allapps-compare")
        self.assertIn("First All apps run. Run it again to compare changes.", first.inner_text())
        self.assertEqual(first.locator(".overview-allapps-change").count(), 0)

        self.app.library.update_app("abcdef012346", min_macos="15.0")
        run_all_apps("All apps: 2 checked · 0 passed · 2 failed")
        open_overview_card()
        self.page.wait_for_function(
            "() => document.querySelector('#overview-preflight-summary-card .overview-allapps-compare')?.dataset.compare === 'changes'"
        )
        card = self.page.locator("#overview-preflight-summary-card")
        self.assertEqual(card.locator(".overview-allapps-change").count(), 1)
        new_row = card.locator('.overview-allapps-change[data-change="new-failure"]')
        self.assertEqual(new_row.count(), 1)
        self.assertEqual(card.locator('.overview-allapps-change[data-change="fixed"]').count(), 0)
        self.assertIn("New failure: Second App: This app needs macOS 15.0 or newer.", new_row.inner_text())
        self.assertIn("The connected Mac has macOS 14.5.", new_row.inner_text())

        self.app.library.update_app("abcdef012346", min_macos="13.0")
        run_all_apps("All apps: 2 checked · 1 passed · 1 failed")
        open_overview_card()
        self.page.wait_for_function(
            "() => document.querySelector('#overview-preflight-summary-card .overview-allapps-change[data-change=\"fixed\"]')?.textContent.includes('Fixed: Second App')"
        )
        card = self.page.locator("#overview-preflight-summary-card")
        self.assertEqual(card.locator(".overview-allapps-change").count(), 1)
        fixed_row = card.locator('.overview-allapps-change[data-change="fixed"]')
        self.assertEqual(fixed_row.count(), 1)
        self.assertEqual(card.locator('.overview-allapps-change[data-change="new-failure"]').count(), 0)
        self.assertEqual(fixed_row.inner_text().strip(), "Fixed: Second App")

        self.app.library.update_app("abcdef012345", min_macos="13.0")
        self.app.library.update_app("abcdef012346", min_macos="15.0")
        run_all_apps("All apps: 2 checked · 1 passed · 1 failed")
        open_overview_card()
        self.page.wait_for_function(
            "() => document.querySelectorAll('#overview-preflight-summary-card .overview-allapps-change').length === 2"
        )
        card = self.page.locator("#overview-preflight-summary-card")
        self.assertEqual(card.locator(".overview-allapps-change").count(), 2)
        self.assertEqual(card.locator('.overview-allapps-change[data-change="new-failure"]').count(), 1)
        self.assertEqual(card.locator('.overview-allapps-change[data-change="fixed"]').count(), 1)
        self.assertIn("New failure: Second App:", card.locator('.overview-allapps-change[data-change="new-failure"]').inner_text())
        self.assertEqual(card.locator('.overview-allapps-change[data-change="fixed"]').inner_text().strip(), "Fixed: Test App")
        self.assert_clean_console()

    def test_readiness_panel_backfills_and_copies_an_old_saved_report(self):
        old_result = {
            "generated_at": "2026-01-01T00:00:00Z",
            "ok": False,
            "summary": {"passed": 0, "failed": 1},
            "lines": ["FAIL Host reachable: Could not reach the old Mac."],
            "checks": [
                {
                    "id": "host_reachable",
                    "label": "Host reachable",
                    "ok": False,
                    "status": "fail",
                    "message": "Could not reach the old Mac.",
                    "line": "FAIL Host reachable: Could not reach the old Mac.",
                }
            ],
            "target": {"mode": "remote", "host": "old-mac.example.test", "port": 22, "user": "tester"},
        }
        (self.data_dir / "preflight.json").write_text(json.dumps(old_result), encoding="utf-8")
        self.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.base_url)
        self.open_app()
        self.page.locator('a.nav-item[href="#/runtime"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
        self.page.wait_for_selector("#preflight-card .preflight-line")
        self.assertEqual(
            self.page.locator("#preflight-card .preflight-line").all_inner_texts(),
            ["FAIL Host reachable: Could not reach the old Mac."],
        )
        self.assertEqual(self.page.locator("#preflight-card .preflight-badge").inner_text(), "FAIL")
        copy_button = self.page.locator('button[data-action="copy-preflight-report"]')
        self.assertTrue(copy_button.is_enabled())
        copy_button.click()
        self.page.wait_for_function(
            "() => document.getElementById('toast-root')?.textContent.includes('Readiness report copied.')"
        )
        report = self.page.evaluate("() => navigator.clipboard.readText()")
        self.assertIn("## MacRunner readiness report", report)
        self.assertIn("- Target: remote tester@old-mac.example.test:22", report)
        self.assertIn("- Result: FAIL (0 passed, 1 failed)", report)
        self.assertIn("- [ ] FAIL Host reachable: Could not reach the old Mac.", report)
        self.assert_clean_console()

    def test_readiness_selector_runs_one_app_and_history_copies_each_report(self):
        self.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.base_url)
        self.open_app()
        self.page.locator('a.nav-item[href="#/runtime"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
        self.page.wait_for_selector("#preflight-card")
        selector = self.page.locator("#preflight-app")
        self.assertEqual(
            selector.locator("option").all_inner_texts(),
            ["All apps", "Second App", "Test App"],
        )
        self.assertEqual(
            selector.locator("option").evaluate_all("(options) => options.map((option) => option.value)"),
            ["", "abcdef012346", "abcdef012345"],
        )

        self.page.select_option("#preflight-app", "abcdef012345")
        self.page.wait_for_function("() => document.querySelector('#preflight-card [data-action=\"run-preflight\"]')?.textContent.includes('Check app')")
        self.page.locator('button[data-action="run-preflight"]').click()
        self.page.wait_for_function("() => document.querySelectorAll('#preflight-card .preflight-line').length === 8")
        self.page.wait_for_function("() => document.querySelectorAll('#preflight-card .preflight-history-row').length === 1")
        lines = self.page.locator("#preflight-card .preflight-line").all_inner_texts()
        self.assertIn("PASS Free disk space: 200.0 MB free. Test App needs 1.0 MB.", lines)
        row = self.page.locator("#preflight-card .preflight-history-row").nth(0)
        self.assertEqual(row.locator(".preflight-history-target").inner_text(), "Test App")
        self.assertEqual(row.locator(".preflight-history-count").inner_text(), "8 passed")
        self.assertEqual(row.locator(".preflight-history-count").get_attribute("data-passed"), "8")
        self.assertIn(f"remote tester@{self.HOST}:22", row.inner_text())
        self.assertTrue(row.locator(".preflight-history-date").inner_text().strip())

        self.page.select_option("#preflight-app", "abcdef012346")
        self.page.wait_for_function("() => document.querySelector('#preflight-app')?.value === 'abcdef012346'")
        self.page.locator('button[data-action="run-preflight"]').click()
        self.page.wait_for_function("() => document.querySelectorAll('#preflight-card .preflight-history-row').length === 2")
        lines = self.page.locator("#preflight-card .preflight-line").all_inner_texts()
        self.assertIn("PASS Free disk space: 200.0 MB free. Second App needs 1.0 MB.", lines)
        self.assertEqual(
            self.page.locator("#preflight-card .preflight-history-target").all_inner_texts(),
            ["Second App", "Test App"],
        )

        self.page.select_option("#preflight-app", "")
        self.page.wait_for_function("() => document.querySelector('#preflight-card [data-action=\"run-preflight\"]')?.textContent.includes('Check all apps')")
        self.page.locator('button[data-action="run-preflight"]').click()
        self.page.wait_for_function("() => document.querySelectorAll('#preflight-card .preflight-line').length === 10")
        self.page.wait_for_function("() => document.querySelectorAll('#preflight-card .preflight-history-row').length === 3")
        lines = self.page.locator("#preflight-card .preflight-line").all_inner_texts()
        self.assertIn("PASS Free disk space: 200.0 MB free.", lines)
        self.assertIn("PASS Second App: fits this Mac.", lines)
        self.assertIn("PASS Test App: fits this Mac.", lines)
        self.assertEqual(
            self.page.locator("#preflight-card .preflight-app-total").inner_text(),
            "All apps: 2 checked · 2 passed · 0 failed",
        )
        targets = self.page.locator("#preflight-card .preflight-history-target").all_inner_texts()
        self.assertEqual(targets, ["All apps", "Second App", "Test App"])
        counts = self.page.locator("#preflight-card .preflight-history-count").all_inner_texts()
        self.assertEqual(counts, ["10 passed", "8 passed", "8 passed"])
        dates = self.page.locator("#preflight-card .preflight-history-date").all_inner_texts()
        self.assertTrue(all(date.strip() for date in dates))
        self.assertEqual(
            self.page.locator('#preflight-card button[data-action="copy-preflight-history"]').count(),
            3,
        )
        saved = json.loads((self.data_dir / "preflight_history.json").read_text(encoding="utf-8"))
        self.assertEqual(len(saved), 3)
        self.assertTrue(saved[0]["all_apps"])
        self.assertEqual(saved[0]["app_summary"], {"total": 2, "passed": 2, "failed": 0, "failures": []})
        self.assertEqual(
            self.page.locator("#preflight-card .preflight-history-date").evaluate_all(
                "(nodes) => nodes.map((node) => node.getAttribute('datetime'))"
            ),
            [item["generated_at"] for item in saved],
        )

        self.page.locator('#preflight-card button[data-action="copy-preflight-history"][data-index="2"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('toast-root')?.textContent.includes('Readiness report copied.')"
        )
        report = self.page.evaluate("() => navigator.clipboard.readText()")
        self.assertEqual(report, saved[2]["report"])
        self.assertIn("- App: Test App (abcdef012345)", report)
        self.assertIn("- Target: remote tester@mac.example.test:22", report)
        self.assertIn("- Result: PASS (8 passed, 0 failed)", report)
        self.assertIn("- [x] PASS Free disk space: 200.0 MB free. Test App needs 1.0 MB.", report)

        self.page.locator('#preflight-card button[data-action="copy-preflight-history"][data-index="0"]').click()
        _wait_until(
            lambda: self.page.evaluate("() => navigator.clipboard.readText()") == saved[0]["report"],
            label="all apps readiness report",
        )
        all_report = self.page.evaluate("() => navigator.clipboard.readText()")
        self.assertEqual(all_report, saved[0]["report"])
        self.assertTrue(all_report.startswith("## MacRunner readiness report\n\n- Apps: 2 checked, 2 passed, 0 failed\n"))
        self.assertNotIn("- App:", all_report)
        self.assertIn("- Result: PASS (10 passed, 0 failed)", all_report)
        self.assertIn("- [x] PASS Free disk space: 200.0 MB free.", all_report)
        self.assertIn("- [x] PASS Second App: fits this Mac.", all_report)
        self.assertIn("- [x] PASS Test App: fits this Mac.", all_report)
        self.assert_clean_console()

    def test_all_apps_short_history_shows_last_three_and_reopens_one(self):
        self.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.base_url)
        self.open_app()
        self.page.locator('a.nav-item[href="#/runtime"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
        self.page.wait_for_selector("#preflight-card")

        def run_all(expected_total: str, history_count: int) -> None:
            self.page.locator('button[data-action="run-preflight"]').click()
            self.page.wait_for_function(
                "(count) => document.querySelectorAll('#preflight-card .preflight-history-row').length === count",
                arg=history_count,
            )
            self.page.wait_for_function(
                "(expected) => document.querySelector('#preflight-card .preflight-app-total')?.textContent === expected",
                arg=expected_total,
            )

        run_all("All apps: 2 checked · 2 passed · 0 failed", 1)
        self.assertEqual(self.page.locator("#preflight-card .preflight-allapps-item").count(), 1)

        self.app.library.update_app("abcdef012346", min_macos="15.0")
        run_all("All apps: 2 checked · 1 passed · 1 failed", 2)
        self.app.library.update_app("abcdef012345", min_macos="15.0")
        run_all("All apps: 2 checked · 0 passed · 2 failed", 3)
        self.app.library.update_app("abcdef012346", min_macos="13.0")
        self.app.library.update_app("abcdef012345", min_macos="13.0")
        run_all("All apps: 2 checked · 2 passed · 0 failed", 4)

        rows = self.page.locator("#preflight-card .preflight-allapps-item")
        self.assertEqual(rows.count(), 3)
        self.assertEqual(
            [rows.nth(index).locator(".preflight-allapps-checked").inner_text() for index in range(3)],
            ["2 checked", "2 checked", "2 checked"],
        )
        self.assertEqual(
            [rows.nth(index).locator(".preflight-allapps-passed").inner_text() for index in range(3)],
            ["2 passed", "0 passed", "1 passed"],
        )
        self.assertEqual(
            [rows.nth(index).locator(".preflight-allapps-failed").inner_text() for index in range(3)],
            ["0 failed", "2 failed", "1 failed"],
        )
        times = self.page.locator("#preflight-card .preflight-allapps-time")
        self.assertEqual(times.count(), 3)
        self.assertTrue(all(times.nth(index).inner_text().strip() for index in range(3)))
        stored_all_apps = json.loads(
            (self.data_dir / "all_apps_history.json").read_text(encoding="utf-8")
        )
        self.assertEqual(len(stored_all_apps), 3)
        self.assertEqual(
            [times.nth(index).get_attribute("datetime") for index in range(3)],
            [item["generated_at"] for item in stored_all_apps],
        )
        self.assertIn("is-selected", rows.nth(0).get_attribute("class"))
        self.assertEqual(rows.nth(0).get_attribute("aria-current"), "true")

        rows.nth(1).click()
        self.page.wait_for_function(
            "() => document.querySelector('#preflight-card .preflight-app-total')?.textContent === 'All apps: 2 checked · 0 passed · 2 failed'"
        )
        self.assertEqual(self.page.locator("#preflight-card .preflight-failure-row").count(), 2)
        lines = self.page.locator("#preflight-card .preflight-allapps-item")
        self.assertIn("is-selected", lines.nth(1).get_attribute("class"))
        self.assertEqual(lines.nth(1).get_attribute("aria-current"), "true")
        self.assertNotIn("is-selected", lines.nth(0).get_attribute("class") or "")
        self.page.wait_for_function(
            "() => document.getElementById('toast-root')?.textContent.includes('Opened readiness report from')"
        )
        stored_history = json.loads(
            (self.data_dir / "preflight_history.json").read_text(encoding="utf-8")
        )
        self.assertEqual(len(stored_history), 4)
        self.assertEqual(stored_history[1]["app_summary"]["passed"], 0)
        self.assertEqual(stored_history[1]["app_summary"]["failed"], 2)

        self.page.locator('button[data-action="copy-preflight-report"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('toast-root')?.textContent.includes('Readiness report copied.')"
        )
        report = self.page.evaluate("() => navigator.clipboard.readText()")
        self.assertEqual(report, stored_history[1]["report"])
        self.assertIn("- Apps: 2 checked, 0 passed, 2 failed", report)

        lines.nth(2).click()
        self.page.wait_for_function(
            "() => document.querySelector('#preflight-card .preflight-app-total')?.textContent === 'All apps: 2 checked · 1 passed · 1 failed'"
        )
        self.assertEqual(self.page.locator("#preflight-card .preflight-failure-row").count(), 1)
        self.assertIn("Second App", self.page.locator("#preflight-card .preflight-failures").inner_text())
        self.assertIn("is-selected", lines.nth(2).get_attribute("class"))

        lines.nth(0).click()
        self.page.wait_for_function(
            "() => document.querySelector('#preflight-card .preflight-app-total')?.textContent === 'All apps: 2 checked · 2 passed · 0 failed'"
        )
        self.assertEqual(self.page.locator("#preflight-card .preflight-failure-row").count(), 0)
        self.assertIn("is-selected", lines.nth(0).get_attribute("class"))
        self.assert_clean_console()

    def test_all_apps_combined_report_shows_total_and_failure_list(self):
        self.app.library.update_app("abcdef012345", min_macos="15.0")
        self.context.grant_permissions(["clipboard-read", "clipboard-write"], origin=self.base_url)
        self.open_app()
        self.page.locator('a.nav-item[href="#/runtime"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
        self.page.wait_for_selector("#preflight-card")
        self.assertTrue(self.page.locator('button[data-action="run-preflight"]').inner_text().strip().endswith("Check all apps"))
        self.page.locator('button[data-action="run-preflight"]').click()
        self.page.wait_for_function("() => document.querySelectorAll('#preflight-card .preflight-line').length === 10")
        self.page.wait_for_function("() => document.querySelectorAll('#preflight-card .preflight-history-row').length === 1")
        reason = "This app needs macOS 15.0 or newer. The connected Mac has macOS 14.5."
        lines = self.page.locator("#preflight-card .preflight-line").all_inner_texts()
        self.assertEqual(lines[8:], ["PASS Second App: fits this Mac.", f"FAIL Test App: {reason}"])
        failed = self.page.locator("#preflight-card .preflight-line.is-fail")
        self.assertEqual(failed.count(), 1)
        self.assertEqual(failed.inner_text(), f"FAIL Test App: {reason}")
        total = self.page.locator("#preflight-card .preflight-app-total")
        self.assertEqual(total.inner_text(), "All apps: 2 checked · 1 passed · 1 failed")
        self.assertEqual(total.get_attribute("data-app-total"), "2")
        self.assertEqual(total.get_attribute("data-app-passed"), "1")
        self.assertEqual(total.get_attribute("data-app-failed"), "1")
        failures = self.page.locator("#preflight-card .preflight-failures")
        self.assertIn("Failed apps", failures.inner_text())
        self.assertEqual(failures.locator(".preflight-failure-row").count(), 1)
        self.assertEqual(failures.locator(".preflight-failure-row").inner_text(), f"Test App: {reason}")
        self.assertIn("Not ready: one or more checks failed.", self.page.locator("#preflight-card .preflight-summary").inner_text())
        row = self.page.locator("#preflight-card .preflight-history-row").nth(0)
        self.assertEqual(row.locator(".preflight-history-target").inner_text(), "All apps")
        self.assertEqual(row.locator(".preflight-history-count").inner_text(), "9 passed, 1 failed")
        saved = json.loads((self.data_dir / "preflight_history.json").read_text(encoding="utf-8"))
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0]["app_summary"]["failures"][0]["name"], "Test App")
        self.assertIn("- Apps: 2 checked, 1 passed, 1 failed", saved[0]["report"])
        self.assertIn(f"- Failed apps:\n  - Test App: {reason}", saved[0]["report"])
        self.page.locator('button[data-action="copy-preflight-report"]').click()
        self.page.wait_for_function(
            "() => document.getElementById('toast-root')?.textContent.includes('Readiness report copied.')"
        )
        report = self.page.evaluate("() => navigator.clipboard.readText()")
        self.assertEqual(report, saved[0]["report"])
        self.assertIn("- Result: FAIL (9 passed, 1 failed)", report)
        self.assert_clean_console()

    def test_library_queue_ui_runs_in_order_with_reasons(self):
        self.open_app()
        self.page.locator('a.nav-item[href="#/library"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Library'")
        self.page.wait_for_selector("#install-queue-card")
        self.assertIn("No apps in the Mac install queue.", self.page.locator("#install-queue-card").inner_text())

        self.page.locator('button[data-action="queue-install"][data-app-id="abcdef012345"]').click()
        self.page.wait_for_function(
            "() => document.querySelector('[data-queue-id]')?.dataset.queueStatus === 'running'",
            timeout=10000,
        )
        self.page.wait_for_function(
            "() => document.querySelector('[data-queue-id] .queue-reason')?.textContent.includes('Copying Test App to the Mac… 50%')",
            timeout=10000,
        )
        self.assertTrue(self.install_host.started.wait(5))
        self.page.locator('button[data-action="queue-install"][data-app-id="abcdef012346"]').click()
        self.page.wait_for_function(
            "() => document.querySelectorAll('[data-queue-id]').length === 2"
        )
        self.page.wait_for_function(
            "() => { const rows = [...document.querySelectorAll('[data-queue-id]')]; return rows.length === 2 && rows[0].dataset.queueStatus === 'running' && rows[1].dataset.queueStatus === 'waiting'; }"
        )
        names = self.page.locator("[data-queue-id] .queue-main strong").all_inner_texts()
        self.assertEqual([name.split("\n")[0].strip() for name in names], ["Test App", "Second App"])
        statuses = self.page.locator("[data-queue-id] .queue-status").all_inner_texts()
        self.assertEqual(statuses, ["Running", "Waiting"])
        reasons = self.page.locator("[data-queue-id] .queue-reason").all_inner_texts()
        self.assertIn("Copying Test App to the Mac… 50%", reasons[0])
        self.assertEqual(reasons[1], "Waiting for an earlier install.")
        self.assertTrue(self.page.locator('button[data-action="queue-install"][data-app-id="abcdef012346"]').is_disabled())
        self.assertEqual(self.install_host.calls, ["abcdef012345"])

        self.install_host.release.set()
        self.page.wait_for_function(
            "() => { const rows = [...document.querySelectorAll('[data-queue-id]')]; return rows.length === 2 && rows.every((row) => row.dataset.queueStatus === 'done'); }",
            timeout=15000,
        )
        statuses = self.page.locator("[data-queue-id] .queue-status").all_inner_texts()
        self.assertEqual(statuses, ["Done", "Done"])
        reasons = self.page.locator("[data-queue-id] .queue-reason").all_inner_texts()
        self.assertEqual(reasons, ["Installed on the Mac.", "Installed on the Mac."])
        self.assertEqual(self.install_host.calls, ["abcdef012345", "abcdef012346"])
        self.assertEqual(self.install_host.max_active, 1)
        self.assert_clean_console()

    def test_running_queue_item_can_be_canceled_from_ui(self):
        started = threading.Event()
        base = self.install_host

        class CancellableQueueHost:
            def run(self, script, timeout=30):
                return base.run(script, timeout=timeout)

            def probe(self):
                return base.probe()

            def ensure_installed(self, record, library, progress=None, cancel_event=None):
                if progress:
                    progress({
                        "phase": "copying",
                        "message": f"Copying {record['name']} to the Mac…",
                        "bytes_done": 5,
                        "bytes_total": 10,
                    })
                started.set()
                if cancel_event is not None and cancel_event.wait(5):
                    raise AppError("The install was canceled.", code="operation_canceled", status=409)
                return True

        self.app.runtime.get_host = lambda cfg=None: CancellableQueueHost()
        self.open_app()
        self.page.locator('a.nav-item[href="#/library"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Library'")
        self.page.locator('button[data-action="queue-install"][data-app-id="abcdef012345"]').click()
        self.page.wait_for_function(
            "() => document.querySelector('[data-queue-id]')?.dataset.queueStatus === 'running'",
            timeout=10000,
        )
        self.assertTrue(started.wait(5))
        cancel = self.page.locator('[data-queue-id] button[data-action="cancel-queue-item"]')
        cancel.wait_for(timeout=5000)
        cancel.click()
        self.page.wait_for_function(
            "() => document.querySelector('[data-queue-id]')?.dataset.queueStatus === 'canceled'",
            timeout=10000,
        )
        self.assertIn("Canceled", self.page.locator("[data-queue-id] .queue-status").inner_text())
        self.assertIn("Canceled.", self.page.locator("[data-queue-id] .queue-reason").inner_text())
        self.page.wait_for_function(
            "() => document.getElementById('toast-root')?.textContent.includes('Cancel requested. The Mac install stops at the next safe point.')"
        )
        saved = self.app.install_queue.snapshot()
        self.assertEqual(saved["items"][0]["status"], "canceled")
        self.assert_clean_console()

    def test_queue_pause_and_resume_from_ui(self):
        self.open_app()
        self.page.locator('a.nav-item[href="#/library"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Library'")
        self.page.wait_for_selector('button[data-action="queue-install"][data-app-id="abcdef012345"]')
        self.page.locator('button[data-action="queue-install"][data-app-id="abcdef012345"]').click()
        self.page.wait_for_function(
            "() => document.querySelector('[data-queue-id]')?.dataset.queueStatus === 'running'",
            timeout=10000,
        )
        self.assertTrue(self.install_host.started.wait(5))
        self.page.locator('button[data-action="queue-install"][data-app-id="abcdef012346"]').click()
        self.page.wait_for_function("() => document.querySelectorAll('[data-queue-id]').length === 2")
        pause = self.page.locator('#install-queue-card button[data-action="toggle-queue-pause"]')
        self.assertEqual(pause.inner_text().strip(), "Pause queue")
        pause.click()
        self.page.wait_for_function(
            "() => document.querySelector('#install-queue-card')?.dataset.queuePaused === 'true'"
        )
        self.page.wait_for_function(
            "() => document.querySelector('#install-queue-card .queue-paused-note')?.textContent.includes('The queue is paused')"
        )
        self.assertEqual(
            self.page.locator('#install-queue-card button[data-action="toggle-queue-pause"]').inner_text().strip(),
            "Resume queue",
        )
        self.page.wait_for_function(
            "() => document.querySelectorAll('[data-queue-id]')[1]?.querySelector('.queue-reason')?.textContent === 'Queue is paused. Resume it to continue.'"
        )
        self.assertTrue(self.app.install_queue.snapshot()["paused"])

        self.install_host.release.set()
        self.page.wait_for_function(
            "() => { const rows = [...document.querySelectorAll('[data-queue-id]')]; return rows.length === 2 && rows[0].dataset.queueStatus === 'done' && rows[1].dataset.queueStatus === 'waiting'; }",
            timeout=15000,
        )
        self.assertEqual(self.install_host.calls, ["abcdef012345"])
        self.page.locator('#install-queue-card button[data-action="toggle-queue-pause"]').click()
        self.page.wait_for_function(
            "() => document.querySelector('#install-queue-card')?.dataset.queuePaused === 'false'"
        )
        self.page.wait_for_function(
            "() => { const rows = [...document.querySelectorAll('[data-queue-id]')]; return rows.length === 2 && rows.every((row) => row.dataset.queueStatus === 'done'); }",
            timeout=15000,
        )
        self.assertEqual(self.install_host.calls, ["abcdef012345", "abcdef012346"])
        self.assert_clean_console()

    def test_queue_failed_item_can_be_retried_from_ui(self):
        self.install_host.fail_once.add("abcdef012345")
        self.open_app()
        self.page.locator('a.nav-item[href="#/library"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Library'")
        self.page.wait_for_selector('button[data-action="queue-install"][data-app-id="abcdef012345"]')
        self.page.locator('button[data-action="queue-install"][data-app-id="abcdef012345"]').click()
        self.page.wait_for_function(
            "() => document.querySelector('[data-queue-id]')?.dataset.queueStatus === 'failed'",
            timeout=10000,
        )
        self.assertIn("The Mac copy failed.", self.page.locator("[data-queue-id] .queue-reason").inner_text())
        retry = self.page.locator('[data-queue-id] button[data-action="retry-queue-item"]')
        retry.wait_for(timeout=5000)
        self.assertEqual(retry.inner_text().strip(), "Retry")
        retry.click()
        self.page.wait_for_function(
            "() => document.getElementById('toast-root')?.textContent.includes('Test App is back in the Mac install queue.')",
            timeout=5000,
        )
        self.page.wait_for_function(
            "() => document.querySelector('[data-queue-id]')?.dataset.queueStatus === 'done'",
            timeout=10000,
        )
        self.assertEqual(self.install_host.calls, ["abcdef012345", "abcdef012345"])
        self.assert_clean_console()

    def test_queue_canceled_item_can_be_retried_from_ui(self):
        calls: list[str] = []
        base = self.install_host

        class CancelThenSucceedHost:
            def run(self, script, timeout=30):
                return base.run(script, timeout=timeout)

            def probe(self):
                return base.probe()

            def ensure_installed(self, record, library, progress=None, cancel_event=None):
                calls.append(record["id"])
                if len(calls) == 1:
                    if progress:
                        progress({
                            "phase": "copying",
                            "message": f"Copying {record['name']} to the Mac…",
                            "bytes_done": 5,
                            "bytes_total": 10,
                        })
                    if cancel_event is not None and cancel_event.wait(5):
                        raise AppError("The install was canceled.", code="operation_canceled", status=409)
                return True

        self.app.runtime.get_host = lambda cfg=None: CancelThenSucceedHost()
        self.open_app()
        self.page.locator('a.nav-item[href="#/library"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Library'")
        self.page.wait_for_selector('button[data-action="queue-install"][data-app-id="abcdef012345"]')
        self.page.locator('button[data-action="queue-install"][data-app-id="abcdef012345"]').click()
        self.page.wait_for_function(
            "() => document.querySelector('[data-queue-id]')?.dataset.queueStatus === 'running'",
            timeout=10000,
        )
        cancel = self.page.locator('[data-queue-id] button[data-action="cancel-queue-item"]')
        cancel.wait_for(timeout=5000)
        cancel.click()
        self.page.wait_for_function(
            "() => document.querySelector('[data-queue-id]')?.dataset.queueStatus === 'canceled'",
            timeout=10000,
        )
        retry = self.page.locator('[data-queue-id] button[data-action="retry-queue-item"]')
        retry.wait_for(timeout=5000)
        self.assertEqual(retry.inner_text().strip(), "Retry")
        retry.click()
        self.page.wait_for_function(
            "() => document.querySelector('[data-queue-id]')?.dataset.queueStatus === 'done'",
            timeout=15000,
        )
        self.assertEqual(calls, ["abcdef012345", "abcdef012345"])
        self.assert_clean_console()

    def test_queue_waiting_items_can_be_reordered_from_ui(self):
        self.open_app()
        self.page.locator('a.nav-item[href="#/library"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Library'")
        self.page.wait_for_selector("#install-queue-card")
        self.assertIn("No apps in the Mac install queue.", self.page.locator("#install-queue-card").inner_text())
        self.page.wait_for_selector('button[data-action="queue-install"][data-app-id="abcdef012345"]')
        pause = self.page.locator('#install-queue-card button[data-action="toggle-queue-pause"]')
        self.assertEqual(pause.inner_text().strip(), "Pause queue")
        pause.click()
        self.page.wait_for_function(
            "() => document.querySelector('#install-queue-card')?.dataset.queuePaused === 'true'"
        )
        self.assertIn("The queue is paused", self.page.locator("#install-queue-card .queue-paused-note").inner_text())
        self.page.locator('button[data-action="queue-install"][data-app-id="abcdef012345"]').click()
        self.page.wait_for_function("() => document.querySelectorAll('[data-queue-id]').length === 1")
        self.page.locator('button[data-action="queue-install"][data-app-id="abcdef012346"]').click()
        self.page.wait_for_function("() => document.querySelectorAll('[data-queue-id]').length === 2")
        self.assertEqual(
            [
                name.split("\n")[0].strip()
                for name in self.page.locator("[data-queue-id] .queue-main strong").all_inner_texts()
            ],
            ["Test App", "Second App"],
        )
        first_row = self.page.locator("[data-queue-id]").nth(0)
        second_row = self.page.locator("[data-queue-id]").nth(1)
        self.assertTrue(
            first_row.locator('button[data-action="move-queue-item"][data-direction="up"]').is_disabled()
        )
        self.assertTrue(
            second_row.locator('button[data-action="move-queue-item"][data-direction="down"]').is_disabled()
        )
        up = second_row.locator('button[data-action="move-queue-item"][data-direction="up"]')
        self.assertTrue(up.is_enabled())
        up.click()
        self.page.wait_for_function(
            "() => { const rows = [...document.querySelectorAll('[data-queue-id]')]; return rows.length === 2 && rows[0].querySelector('.queue-main strong').textContent.includes('Second App'); }"
        )
        self.assertEqual(
            [item["app_id"] for item in self.app.install_queue.snapshot()["items"]],
            ["abcdef012346", "abcdef012345"],
        )
        self.page.locator('#install-queue-card button[data-action="toggle-queue-pause"]').click()
        self.page.wait_for_function(
            "() => document.querySelector('#install-queue-card')?.dataset.queuePaused === 'false'"
        )
        self.assertTrue(self.install_host.started.wait(5))
        self.assertEqual(self.install_host.calls, ["abcdef012346", "abcdef012345"])
        self.install_host.release.set()
        self.page.wait_for_function(
            "() => { const rows = [...document.querySelectorAll('[data-queue-id]')]; return rows.length === 2 && rows.every((row) => row.dataset.queueStatus === 'done'); }",
            timeout=15000,
        )
        self.assert_clean_console()

    def test_runtime_queue_card_shows_same_queue(self):
        self.open_app()
        self.page.locator('a.nav-item[href="#/library"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Library'")
        self.page.wait_for_selector("button[data-action=\"queue-install\"][data-app-id=\"abcdef012345\"]")
        self.assertTrue(self.page.locator('button[data-action="queue-install"][data-app-id="abcdef012345"]').is_enabled())
        self.page.locator('a.nav-item[href="#/runtime"]').click()
        self.page.wait_for_function("() => document.querySelector('#page h1')?.textContent === 'Runtime'")
        self.page.wait_for_selector('#page [data-queue-host="runtime"] #install-queue-card')
        self.assertIn("Mac install queue", self.page.locator('#page [data-queue-host="runtime"] #install-queue-card').inner_text())
        self.assert_clean_console()


class _BrowserQueueHost:
    def __init__(self, preflight_output: str):
        self.preflight_output = preflight_output
        self.calls: list[str] = []
        self.preflight_calls = 0
        self.active = 0
        self.max_active = 0
        self.started = threading.Event()
        self.release = threading.Event()
        self.fail_once: set[str] = set()
        self._lock = threading.Lock()

    def run(self, script: str, timeout: int = 30) -> CommandResult:
        self.preflight_calls += 1
        return CommandResult(0, self.preflight_output, "")

    def probe(self) -> dict[str, Any]:
        return {
            "online": False,
            "macos_version": "",
            "arch": "",
            "hostname": "",
            "home": "",
            "running_ids": [],
            "error": "The Mac is offline in this test.",
        }

    def ensure_installed(self, record, library, progress=None) -> bool:
        app_id = str(record["id"])
        with self._lock:
            self.calls.append(app_id)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            fail_once = app_id in self.fail_once
            if fail_once:
                self.fail_once.discard(app_id)
        try:
            if progress:
                progress(
                    {
                        "phase": "copying",
                        "message": f"Copying {record['name']} to the Mac…",
                        "bytes_done": 5,
                        "bytes_total": 10,
                    }
                )
            if fail_once:
                raise AppError("The Mac copy failed.", code="remote_error", status=502)
            if app_id == "abcdef012345":
                self.started.set()
                self.release.wait(5)
            return True
        finally:
            with self._lock:
                self.active -= 1


if __name__ == "__main__":
    unittest.main()
