"""Tests for the persistent serial Mac install queue."""

from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from macrunner import cli, jobwait
from macrunner.installjobs import InstallJobManager
from macrunner.installlogs import InstallLogStore
from macrunner.installqueue import InstallQueueManager
from macrunner.server import AppContext, make_server
from macrunner.util import AppError


def make_record(app_id: str, name: str, **overrides) -> dict:
    record = {
        "id": app_id,
        "name": name,
        "bundle_name": f"{name}.app",
        "executable": name.replace(" ", ""),
        "architectures": ["arm64"],
        "min_macos": "13.0",
        "size_bytes": 1024,
        "fingerprint": "a" * 64,
        "app_dir": "app",
    }
    record.update(overrides)
    return record


def wait_until(predicate, timeout: float = 5.0, label: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError(f"Timed out waiting for {label}.")


class FakeLibrary:
    def __init__(self, records: list[dict]):
        self.records = {record["id"]: dict(record) for record in records}
        self.fail_ids: set[str] = set()
        self._lock = threading.Lock()

    def get_app(self, app_id: str):
        if app_id in self.fail_ids:
            raise RuntimeError("library read failed")
        with self._lock:
            record = self.records.get(app_id)
            return dict(record) if record else None

    def find_app(self, identifier: str):
        if identifier in self.fail_ids:
            raise RuntimeError("library read failed")
        with self._lock:
            for record in self.records.values():
                if identifier in (record["id"], record.get("name"), record.get("bundle_id")):
                    return dict(record)
            return None


class FakePreflight:
    def __init__(self):
        self.calls: list[str | None] = []
        self.fail_reasons: dict[str, str] = {}
        self.fail_all_reason = ""
        self._lock = threading.Lock()

    def run(self, app_id=None):
        with self._lock:
            self.calls.append(app_id)
        if self.fail_all_reason:
            return {
                "ok": False,
                "checks": [
                    {
                        "id": "host_reachable",
                        "label": "Host reachable",
                        "ok": False,
                        "message": self.fail_all_reason,
                    }
                ],
            }
        if app_id in self.fail_reasons:
            return {
                "ok": False,
                "checks": [
                    {
                        "id": "ssh_login",
                        "label": "SSH login",
                        "ok": False,
                        "message": self.fail_reasons[app_id],
                    }
                ],
            }
        return {"ok": True, "checks": [{"id": "host_reachable", "ok": True, "message": "ok"}]}


class FakeHost:
    def __init__(self, *, library=None):
        self.calls: list[str] = []
        self.observed_reasons: list[str] = []
        self.active = 0
        self.max_active = 0
        self.gates: dict[str, threading.Event] = {}
        self.reached: dict[str, threading.Event] = {}
        self.fail_errors: dict[str, Exception] = {}
        self.already_installed: set[str] = set()
        self.library = library
        self.queue = None
        self._lock = threading.Lock()

    def _wait_for_gate(self, app_id: str, progress=None, name: str = "") -> None:
        progress and progress(
            {
                "phase": "copying",
                "message": f"Copying {name} to the Mac…",
                "bytes_done": 5,
                "bytes_total": 10,
            }
        )
        if self.queue is not None:
            snapshot = self.queue.snapshot()
            match = next((item for item in snapshot["items"] if item["app_id"] == app_id and item["status"] == "running"), None)
            if match:
                self.observed_reasons.append(match["reason"])
        if app_id in self.reached:
            self.reached[app_id].set()
        gate = self.gates.get(app_id)
        if gate is not None:
            gate.wait(5)

    def ensure_installed(self, record, library, progress=None, cancel_event=None) -> bool:
        app_id = str(record["id"])
        name = str(record.get("name") or "App")
        with self._lock:
            self.calls.append(app_id)
            self.active += 1
            self.max_active = max(self.max_active, self.active)
        try:
            if app_id in self.fail_errors:
                if progress:
                    progress({"phase": "installing", "message": f"Installing {name} on the Mac…"})
                raise self.fail_errors[app_id]
            self._wait_for_gate(app_id, progress, name)
            if cancel_event is not None and cancel_event.is_set():
                raise AppError("The install was canceled.", code="operation_canceled", status=409)
            return app_id not in self.already_installed
        finally:
            with self._lock:
                self.active -= 1


class FakeRuntime:
    def __init__(self, host: FakeHost):
        self.host = host
        self.get_host_calls = 0

    def get_host(self, cfg=None):
        self.get_host_calls += 1
        return self.host


class InstallQueueTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.records = [
            make_record("aaaaaaaaaaaa", "App One"),
            make_record("bbbbbbbbbbbb", "App Two"),
            make_record("cccccccccccc", "App Three"),
            make_record("dddddddddddd", "App Four"),
        ]
        self.library = FakeLibrary(self.records)
        self.host = FakeHost(library=self.library)
        self.runtime = FakeRuntime(self.host)
        self.preflight = FakePreflight()
        self.managers: list[InstallQueueManager] = []

    def tearDown(self):
        for manager in self.managers:
            manager.close()
        for gate in self.host.gates.values():
            gate.set()
        time.sleep(0.05)
        self._tmp.cleanup()

    def _manager(self) -> InstallQueueManager:
        manager = InstallQueueManager(self.data_dir, self.library, self.runtime, self.preflight)
        self.host.queue = manager
        self.managers.append(manager)
        return manager

    def test_queue_runs_installs_one_at_a_time_in_order(self):
        queue = self._manager()
        gate = threading.Event()
        reached = threading.Event()
        self.host.gates["aaaaaaaaaaaa"] = gate
        self.host.reached["aaaaaaaaaaaa"] = reached

        first = queue.add("aaaaaaaaaaaa")
        reached.wait(5)
        wait_until(lambda: queue.items()[0]["status"] == "running", label="first app running")
        second = queue.add("bbbbbbbbbbbb")
        third = queue.add("cccccccccccc")
        fourth = queue.add("dddddddddddd")

        snapshot = queue.snapshot()
        self.assertTrue(snapshot["active"])
        self.assertEqual([item["app_id"] for item in snapshot["items"]], [
            "aaaaaaaaaaaa",
            "bbbbbbbbbbbb",
            "cccccccccccc",
            "dddddddddddd",
        ])
        self.assertEqual([item["position"] for item in snapshot["items"]], [1, 2, 3, 4])
        self.assertEqual([item["status"] for item in snapshot["items"]], ["running", "waiting", "waiting", "waiting"])
        self.assertIn("Copying App One to the Mac… 50%", snapshot["items"][0]["reason"])
        for waiting in snapshot["items"][1:]:
            self.assertEqual(waiting["reason"], "Waiting for an earlier install.")
        self.assertEqual(self.preflight.calls, ["aaaaaaaaaaaa"])
        self.assertEqual(self.host.calls, ["aaaaaaaaaaaa"])

        with self.assertRaises(AppError) as caught:
            queue.add("bbbbbbbbbbbb")
        self.assertEqual(caught.exception.code, "already_queued")
        self.assertEqual(caught.exception.status, 409)

        gate.set()
        finished = queue.wait(10)
        self.assertFalse(finished["active"])
        self.assertEqual([item["status"] for item in finished["items"]], ["done", "done", "done", "done"])
        self.assertEqual([item["reason"] for item in finished["items"]], ["Installed on the Mac."] * 4)
        self.assertEqual(self.preflight.calls, [
            "aaaaaaaaaaaa",
            "bbbbbbbbbbbb",
            "cccccccccccc",
            "dddddddddddd",
        ])
        self.assertEqual(self.host.calls, [
            "aaaaaaaaaaaa",
            "bbbbbbbbbbbb",
            "cccccccccccc",
            "dddddddddddd",
        ])
        self.assertEqual(self.host.max_active, 1)
        self.assertIn(first["id"], {item["id"] for item in finished["items"]})
        self.assertNotEqual(second["id"], third["id"])
        self.assertNotEqual(third["id"], fourth["id"])

    def test_queue_finishes_item_then_runs_next_after_failure(self):
        queue = self._manager()
        self.preflight.fail_reasons["bbbbbbbbbbbb"] = "SSH login failed."
        self.host.fail_errors["cccccccccccc"] = AppError("The Mac disk is full.", code="remote_error")
        self.host.already_installed.add("dddddddddddd")
        for app_id in ("aaaaaaaaaaaa", "bbbbbbbbbbbb", "cccccccccccc", "dddddddddddd"):
            queue.add(app_id)
        finished = queue.wait(10)

        by_app = {item["app_id"]: item for item in finished["items"]}
        self.assertEqual(by_app["aaaaaaaaaaaa"]["status"], "done")
        self.assertEqual(by_app["aaaaaaaaaaaa"]["reason"], "Installed on the Mac.")
        self.assertEqual(by_app["bbbbbbbbbbbb"]["status"], "failed")
        self.assertIn("Preflight failed (SSH login): SSH login failed.", by_app["bbbbbbbbbbbb"]["reason"])
        self.assertEqual(by_app["cccccccccccc"]["status"], "failed")
        self.assertEqual(by_app["cccccccccccc"]["reason"], "The Mac disk is full.")
        self.assertEqual(by_app["dddddddddddd"]["status"], "done")
        self.assertEqual(by_app["dddddddddddd"]["reason"], "Already installed on the Mac.")
        self.assertEqual(self.host.calls, ["aaaaaaaaaaaa", "cccccccccccc", "dddddddddddd"])
        self.assertEqual(self.preflight.calls, [
            "aaaaaaaaaaaa",
            "bbbbbbbbbbbb",
            "cccccccccccc",
            "dddddddddddd",
        ])
        self.assertEqual(self.host.max_active, 1)

    def test_preflight_failure_stops_install_with_a_reason(self):
        queue = self._manager()
        self.preflight.fail_all_reason = "Could not reach the Mac."
        queue.add("aaaaaaaaaaaa")
        finished = queue.wait(5)

        item = finished["items"][0]
        self.assertEqual(item["status"], "failed")
        self.assertEqual(item["reason"], "Preflight failed (Host reachable): Could not reach the Mac.")
        self.assertEqual(self.host.calls, [])
        self.assertEqual(self.runtime.get_host_calls, 0)

    def test_queue_persists_items_and_resumes_waiting_work_after_restart(self):
        queue = self._manager()
        gate = threading.Event()
        reached = threading.Event()
        self.host.gates["aaaaaaaaaaaa"] = gate
        self.host.reached["aaaaaaaaaaaa"] = reached
        queue.add("aaaaaaaaaaaa")
        reached.wait(5)
        wait_until(lambda: queue.items()[0]["status"] == "running", label="first app running")
        queue.add("bbbbbbbbbbbb")

        saved = json.loads((self.data_dir / "install_queue.json").read_text(encoding="utf-8"))
        self.assertEqual([item["status"] for item in saved["items"]], ["running", "waiting"])
        self.assertEqual(self.host.calls, ["aaaaaaaaaaaa"])

        queue.close()
        gate.set()
        queue.wait(5)
        self.assertEqual([item["status"] for item in queue.items()], ["done", "waiting"])

        restarted = self._manager()
        snapshot = restarted.snapshot()
        self.assertTrue(snapshot["active"])
        self.assertEqual([item["status"] for item in snapshot["items"]], ["done", "waiting"])
        self.assertEqual(snapshot["items"][0]["reason"], "Installed on the Mac.")
        restarted.start()
        finished = restarted.wait(10)
        self.assertEqual([item["status"] for item in finished["items"]], ["done", "done"])
        self.assertEqual(self.host.calls, ["aaaaaaaaaaaa", "bbbbbbbbbbbb"])
        self.assertEqual(self.host.max_active, 1)

    def test_running_item_becomes_waiting_after_restart(self):
        records = [
            make_record("aaaaaaaaaaaa", "App One"),
            make_record("bbbbbbbbbbbb", "App Two"),
        ]
        (self.data_dir / "install_queue.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "items": [
                        {
                            "id": "0123456789abcdef",
                            "app_id": "aaaaaaaaaaaa",
                            "app_name": "App One",
                            "status": "running",
                            "reason": "Installing on the Mac…",
                            "created_at": "2026-12-24T10:00:00Z",
                            "started_at": "2026-12-24T10:00:01Z",
                            "finished_at": "",
                            "updated_at": "2026-12-24T10:00:01Z",
                        },
                        {
                            "id": "fedcba9876543210",
                            "app_id": "bbbbbbbbbbbb",
                            "app_name": "App Two",
                            "status": "waiting",
                            "reason": "Waiting for an earlier install.",
                            "created_at": "2026-12-24T10:00:02Z",
                            "started_at": "",
                            "finished_at": "",
                            "updated_at": "2026-12-24T10:00:02Z",
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )
        restarted = self._manager()
        snapshot = restarted.snapshot()
        self.assertEqual([item["status"] for item in snapshot["items"]], ["running", "waiting"])
        saved = json.loads((self.data_dir / "install_queue.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["items"][0]["status"], "running")

        gate = threading.Event()
        reached = threading.Event()
        self.host.gates["aaaaaaaaaaaa"] = gate
        self.host.reached["aaaaaaaaaaaa"] = reached
        restarted.start()
        self.assertTrue(reached.wait(5))
        self.assertEqual([item["status"] for item in restarted.snapshot()["items"]], ["running", "waiting"])
        gate.set()
        finished = restarted.wait(10)
        self.assertEqual([item["status"] for item in finished["items"]], ["done", "done"])
        self.assertEqual([item["reason"] for item in finished["items"]], ["Installed on the Mac.", "Installed on the Mac."])
        self.assertEqual(self.host.calls, ["aaaaaaaaaaaa", "bbbbbbbbbbbb"])
        self.assertEqual(records[0]["id"], "aaaaaaaaaaaa")

    def test_read_only_manager_does_not_rewrite_running_item(self):
        queue = self._manager()
        gate = threading.Event()
        reached = threading.Event()
        self.host.gates["aaaaaaaaaaaa"] = gate
        self.host.reached["aaaaaaaaaaaa"] = reached
        queue.add("aaaaaaaaaaaa")
        reached.wait(5)
        wait_until(lambda: queue.items()[0]["status"] == "running", label="first app running")
        before = (self.data_dir / "install_queue.json").read_text(encoding="utf-8")
        observer = InstallQueueManager(self.data_dir, self.library, self.runtime, self.preflight)
        try:
            snapshot = observer.snapshot()
            self.assertEqual(snapshot["items"][0]["status"], "running")
            self.assertTrue(snapshot["active"])
        finally:
            observer.close()
        after = (self.data_dir / "install_queue.json").read_text(encoding="utf-8")
        self.assertEqual(after, before)
        gate.set()
        finished = queue.wait(10)
        self.assertEqual([item["status"] for item in finished["items"]], ["done"])

    def test_library_error_fails_item_instead_of_leaving_it_running(self):
        queue = self._manager()
        gate = threading.Event()
        reached = threading.Event()
        self.host.gates["aaaaaaaaaaaa"] = gate
        self.host.reached["aaaaaaaaaaaa"] = reached
        queue.add("aaaaaaaaaaaa")
        reached.wait(5)
        queue.add("bbbbbbbbbbbb")
        queue.add("cccccccccccc")
        self.library.fail_ids.add("bbbbbbbbbbbb")
        gate.set()
        finished = queue.wait(10)
        by_app = {item["app_id"]: item for item in finished["items"]}
        self.assertEqual(by_app["aaaaaaaaaaaa"]["status"], "done")
        self.assertEqual(by_app["bbbbbbbbbbbb"]["status"], "failed")
        self.assertEqual(
            by_app["bbbbbbbbbbbb"]["reason"],
            "MacRunner could not install the app on the Mac. Check the server console for details.",
        )
        self.assertEqual(by_app["cccccccccccc"]["status"], "done")
        self.assertFalse(finished["active"])
        self.assertEqual(self.host.calls, ["aaaaaaaaaaaa", "cccccccccccc"])

    def test_add_accepts_app_name_and_uses_the_app_id(self):
        queue = self._manager()
        item = queue.add("App One")
        self.assertEqual(item["app_id"], "aaaaaaaaaaaa")
        self.assertEqual(item["app_name"], "App One")
        finished = queue.wait(10)
        self.assertEqual(finished["items"][0]["status"], "done")
        self.assertEqual(self.host.calls, ["aaaaaaaaaaaa"])

    def test_remove_waiting_and_finished_items_but_not_running(self):
        queue = self._manager()
        gate = threading.Event()
        reached = threading.Event()
        self.host.gates["aaaaaaaaaaaa"] = gate
        self.host.reached["aaaaaaaaaaaa"] = reached
        queue.add("aaaaaaaaaaaa")
        reached.wait(5)
        queue.add("bbbbbbbbbbbb")
        queue.add("cccccccccccc")
        snapshot = queue.snapshot()
        running = snapshot["items"][0]
        waiting_b = snapshot["items"][1]
        waiting_c = snapshot["items"][2]

        with self.assertRaises(AppError) as caught:
            queue.remove(running["id"])
        self.assertEqual(caught.exception.code, "queue_item_running")
        self.assertEqual(caught.exception.status, 409)

        removed = queue.remove(waiting_b["id"])
        self.assertEqual(removed["id"], waiting_b["id"])
        snapshot = queue.snapshot()
        self.assertEqual([item["app_id"] for item in snapshot["items"]], ["aaaaaaaaaaaa", "cccccccccccc"])
        self.assertEqual([item["position"] for item in snapshot["items"]], [1, 2])
        with self.assertRaises(AppError) as caught:
            queue.remove(waiting_b["id"])
        self.assertEqual(caught.exception.code, "queue_item_not_found")

        gate.set()
        finished = queue.wait(10)
        self.assertEqual([item["app_id"] for item in finished["items"]], ["aaaaaaaaaaaa", "cccccccccccc"])
        self.assertEqual(self.host.calls, ["aaaaaaaaaaaa", "cccccccccccc"])
        done_c = finished["items"][1]
        removed_done = queue.remove(done_c["id"])
        self.assertEqual(removed_done["id"], waiting_c["id"])
        self.assertEqual([item["app_id"] for item in queue.snapshot()["items"]], ["aaaaaaaaaaaa"])

        restarted = self._manager()
        self.assertEqual([item["app_id"] for item in restarted.snapshot()["items"]], ["aaaaaaaaaaaa"])

    def test_prune_finished_removes_only_done_failed_canceled_and_keeps_active(self):
        self.library.records["eeeeeeeeeeee"] = make_record("eeeeeeeeeeee", "App Five")
        queue = self._manager()
        done_item = queue.add("aaaaaaaaaaaa")
        queue.wait(10)
        self.assertEqual(next(item for item in queue.items() if item["id"] == done_item["id"])["status"], "done")
        self.host.fail_errors["bbbbbbbbbbbb"] = AppError("The Mac disk is full.", code="remote_error")
        failed_item = queue.add("bbbbbbbbbbbb")
        queue.wait(10)
        self.assertEqual(next(item for item in queue.items() if item["id"] == failed_item["id"])["status"], "failed")

        gate = threading.Event()
        reached = threading.Event()
        self.host.gates["cccccccccccc"] = gate
        self.host.reached["cccccccccccc"] = reached
        cancel_item = queue.add("cccccccccccc")
        self.assertTrue(reached.wait(5))
        wait_until(
            lambda: next(item for item in queue.items() if item["id"] == cancel_item["id"])["status"] == "running",
            label="cancel item running before prune",
        )
        self.assertTrue(queue.cancel(cancel_item["id"]))
        gate.set()
        canceled = queue.wait(10)
        self.assertEqual(next(item for item in canceled["items"] if item["id"] == cancel_item["id"])["status"], "canceled")

        running_gate = threading.Event()
        running_reached = threading.Event()
        self.host.gates["dddddddddddd"] = running_gate
        self.host.reached["dddddddddddd"] = running_reached
        running_item = queue.add("dddddddddddd")
        try:
            self.assertTrue(running_reached.wait(5))
            wait_until(
                lambda: next(item for item in queue.items() if item["id"] == running_item["id"])["status"] == "running",
                label="running item before prune",
            )
            queue.set_paused(True)
            waiting_item = queue.add("eeeeeeeeeeee")
            before = queue.snapshot()
            self.assertEqual(
                [item["status"] for item in before["items"]],
                ["done", "failed", "canceled", "running", "waiting"],
            )
            finished_ids = {
                item["id"] for item in before["items"] if item["status"] in ("done", "failed", "canceled")
            }
            result = queue.prune_finished()
            self.assertEqual(result["removed"], 3)
            self.assertEqual(set(result["removed_ids"]), finished_ids)
            self.assertEqual(
                [(item["id"], item["status"], item["position"]) for item in result["items"]],
                [(running_item["id"], "running", 1), (waiting_item["id"], "waiting", 2)],
            )
            saved = json.loads((self.data_dir / "install_queue.json").read_text(encoding="utf-8"))
            self.assertEqual([item["id"] for item in saved["items"]], [running_item["id"], waiting_item["id"]])
            second = queue.prune_finished()
            self.assertEqual(second["removed"], 0)
            self.assertEqual([item["id"] for item in second["items"]], [running_item["id"], waiting_item["id"]])
        finally:
            running_gate.set()
        finished = queue.wait(10)
        statuses = {item["id"]: item["status"] for item in finished["items"]}
        self.assertEqual(statuses[running_item["id"]], "done")
        self.assertEqual(statuses[waiting_item["id"]], "waiting")

    def test_add_rejects_unknown_or_invalid_app(self):
        queue = self._manager()
        for app_id, code in (("", "bad_request"), ("deadbeefcafe", "app_not_found")):
            with self.subTest(app_id=app_id):
                with self.assertRaises(AppError) as caught:
                    queue.add(app_id)
                self.assertEqual(caught.exception.code, code)
        self.assertEqual(queue.snapshot()["items"], [])

    def test_pause_keeps_running_item_and_holds_waiting_items_until_resumed(self):
        queue = self._manager()
        gate = threading.Event()
        reached = threading.Event()
        self.host.gates["aaaaaaaaaaaa"] = gate
        self.host.reached["aaaaaaaaaaaa"] = reached
        queue.add("aaaaaaaaaaaa")
        self.assertTrue(reached.wait(5))
        wait_until(lambda: queue.items()[0]["status"] == "running", label="first app running")
        queue.add("bbbbbbbbbbbb")

        paused = queue.set_paused(True)
        self.assertTrue(paused["paused"])
        self.assertEqual(paused["items"][0]["status"], "running")
        self.assertEqual(paused["items"][1]["status"], "waiting")
        self.assertEqual(paused["items"][1]["reason"], "Queue is paused. Resume it to continue.")
        saved = json.loads((self.data_dir / "install_queue.json").read_text(encoding="utf-8"))
        self.assertTrue(saved["paused"])

        gate.set()
        finished_running = queue.wait(10)
        self.assertTrue(finished_running["active"])
        self.assertTrue(finished_running["paused"])
        self.assertEqual([item["status"] for item in finished_running["items"]], ["done", "waiting"])
        self.assertEqual(self.host.calls, ["aaaaaaaaaaaa"])
        self.assertEqual(self.preflight.calls, ["aaaaaaaaaaaa"])

        queue.close()
        restarted = self._manager()
        self.assertTrue(restarted.snapshot()["paused"])
        restarted.start()
        time.sleep(0.1)
        self.assertEqual(self.host.calls, ["aaaaaaaaaaaa"])
        self.assertEqual([item["status"] for item in restarted.snapshot()["items"]], ["done", "waiting"])

        resumed = restarted.set_paused(False)
        self.assertFalse(resumed["paused"])
        done = restarted.wait(10)
        self.assertEqual([item["status"] for item in done["items"]], ["done", "done"])
        self.assertEqual(self.host.calls, ["aaaaaaaaaaaa", "bbbbbbbbbbbb"])
        saved = json.loads((self.data_dir / "install_queue.json").read_text(encoding="utf-8"))
        self.assertFalse(saved["paused"])

    def test_paused_queue_holds_new_items(self):
        queue = self._manager()
        queue.set_paused(True)
        item = queue.add("aaaaaaaaaaaa")
        self.assertEqual(item["status"], "waiting")
        self.assertEqual(item["reason"], "Queue is paused. Resume it to continue.")
        time.sleep(0.1)
        self.assertEqual(self.host.calls, [])
        self.assertEqual(self.preflight.calls, [])
        queue.set_paused(False)
        finished = queue.wait(10)
        self.assertEqual(finished["items"][0]["status"], "done")

    def test_retry_failed_items_puts_them_back_in_order(self):
        queue = self._manager()
        self.preflight.fail_reasons["aaaaaaaaaaaa"] = "SSH login failed."
        self.host.fail_errors["bbbbbbbbbbbb"] = AppError("The Mac disk is full.", code="remote_error")
        first = queue.add("aaaaaaaaaaaa")
        second = queue.add("bbbbbbbbbbbb")
        failed = queue.wait(10)
        self.assertEqual([item["status"] for item in failed["items"]], ["failed", "failed"])
        self.preflight.fail_reasons.clear()
        self.host.fail_errors.clear()

        gate = threading.Event()
        reached = threading.Event()
        self.host.gates["aaaaaaaaaaaa"] = gate
        self.host.reached["aaaaaaaaaaaa"] = reached
        retried = queue.retry(first["id"])
        self.assertEqual(retried["status"], "waiting")
        self.assertEqual(retried["started_at"], "")
        self.assertEqual(retried["finished_at"], "")
        self.assertTrue(reached.wait(5))
        wait_until(
            lambda: next(item for item in queue.items() if item["id"] == first["id"])["status"] == "running",
            label="retried app running",
        )
        waiting = queue.retry(second["id"])
        self.assertEqual(waiting["status"], "waiting")
        self.assertEqual(waiting["reason"], "Waiting for an earlier install.")
        snapshot = queue.snapshot()
        self.assertEqual([item["id"] for item in snapshot["items"]], [first["id"], second["id"]])

        gate.set()
        finished = queue.wait(10)
        self.assertEqual([item["status"] for item in finished["items"]], ["done", "done"])
        self.assertEqual([item["reason"] for item in finished["items"]], ["Installed on the Mac."] * 2)
        self.assertEqual(self.host.calls, ["bbbbbbbbbbbb", "aaaaaaaaaaaa", "bbbbbbbbbbbb"])
        self.assertEqual(self.preflight.calls, ["aaaaaaaaaaaa", "bbbbbbbbbbbb", "aaaaaaaaaaaa", "bbbbbbbbbbbb"])
        with self.assertRaises(AppError) as caught:
            queue.retry(first["id"])
        self.assertEqual(caught.exception.code, "queue_item_not_retryable")
        self.assertEqual(caught.exception.status, 409)

    def test_retry_canceled_item_runs_again(self):
        queue = self._manager()
        gate = threading.Event()
        reached = threading.Event()
        self.host.gates["cccccccccccc"] = gate
        self.host.reached["cccccccccccc"] = reached
        added = queue.add("cccccccccccc")
        self.assertTrue(reached.wait(5))
        wait_until(lambda: queue.items()[0]["status"] == "running", label="cancel target running")
        self.assertTrue(queue.cancel(added["id"]))
        gate.set()
        canceled = queue.wait(10)
        self.assertEqual(canceled["items"][0]["status"], "canceled")
        self.host.gates.pop("cccccccccccc", None)
        self.host.reached.pop("cccccccccccc", None)

        retried = queue.retry(added["id"])
        self.assertEqual(retried["status"], "waiting")
        finished = queue.wait(10)
        self.assertEqual(finished["items"][0]["status"], "done")
        self.assertEqual(self.host.calls, ["cccccccccccc", "cccccccccccc"])

    def test_retry_rejects_duplicate_done_missing_and_waiting_items(self):
        queue = self._manager()
        self.preflight.fail_reasons["aaaaaaaaaaaa"] = "SSH login failed."
        self.preflight.fail_reasons["dddddddddddd"] = "SSH login failed."
        failed_a = queue.add("aaaaaaaaaaaa")
        failed_d = queue.add("dddddddddddd")
        finished = queue.wait(10)
        self.assertEqual([item["status"] for item in finished["items"]], ["failed", "failed"])
        queue.set_paused(True)
        queued_a = queue.add("aaaaaaaaaaaa")
        with self.assertRaises(AppError) as caught:
            queue.retry(failed_a["id"])
        self.assertEqual(caught.exception.code, "already_queued")
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.data["item"]["id"], queued_a["id"])
        with self.assertRaises(AppError) as caught:
            queue.retry(queued_a["id"])
        self.assertEqual(caught.exception.code, "queue_item_not_retryable")
        self.library.records.pop("dddddddddddd", None)
        with self.assertRaises(AppError) as caught:
            queue.retry(failed_d["id"])
        self.assertEqual(caught.exception.code, "app_not_found")
        self.assertEqual(caught.exception.status, 404)
        with self.assertRaises(AppError) as caught:
            queue.retry("0123456789abcdef")
        self.assertEqual(caught.exception.code, "queue_item_not_found")

    def test_move_reorders_waiting_items_and_changes_install_order(self):
        queue = self._manager()
        gate = threading.Event()
        reached = threading.Event()
        self.host.gates["aaaaaaaaaaaa"] = gate
        self.host.reached["aaaaaaaaaaaa"] = reached
        a = queue.add("aaaaaaaaaaaa")
        self.assertTrue(reached.wait(5))
        wait_until(lambda: queue.items()[0]["status"] == "running", label="first app running")
        b = queue.add("bbbbbbbbbbbb")
        c = queue.add("cccccccccccc")
        with self.assertRaises(AppError) as caught:
            queue.move(a["id"], "down")
        self.assertEqual(caught.exception.code, "queue_item_not_waiting")
        self.assertEqual(caught.exception.status, 409)
        with self.assertRaises(AppError) as caught:
            queue.move(b["id"], "left")
        self.assertEqual(caught.exception.code, "bad_request")
        with self.assertRaises(AppError) as caught:
            queue.move("0123456789abcdef", "up")
        self.assertEqual(caught.exception.code, "queue_item_not_found")
        self.assertFalse(queue.move(b["id"], "up")["moved"])
        moved = queue.move(c["id"], "up")
        self.assertTrue(moved["moved"])
        self.assertEqual(
            [item["app_id"] for item in moved["items"]],
            ["aaaaaaaaaaaa", "cccccccccccc", "bbbbbbbbbbbb"],
        )
        self.assertEqual([item["position"] for item in moved["items"]], [1, 2, 3])
        saved = json.loads((self.data_dir / "install_queue.json").read_text(encoding="utf-8"))
        self.assertEqual(
            [entry["app_id"] for entry in saved["items"]],
            ["aaaaaaaaaaaa", "cccccccccccc", "bbbbbbbbbbbb"],
        )
        self.assertFalse(queue.move(c["id"], "up")["moved"])
        self.assertFalse(queue.move(b["id"], "down")["moved"])

        gate.set()
        finished = queue.wait(10)
        self.assertEqual([item["status"] for item in finished["items"]], ["done", "done", "done"])
        self.assertEqual(self.host.calls, ["aaaaaaaaaaaa", "cccccccccccc", "bbbbbbbbbbbb"])
        with self.assertRaises(AppError) as caught:
            queue.move(b["id"], "up")
        self.assertEqual(caught.exception.code, "queue_item_not_waiting")

    def test_retry_appends_item_to_end_of_waiting_queue(self):
        queue = self._manager()
        self.preflight.fail_reasons["aaaaaaaaaaaa"] = "SSH login failed."
        failed_a = queue.add("aaaaaaaaaaaa")
        failed = queue.wait(10)
        self.assertEqual(failed["items"][0]["status"], "failed")
        self.preflight.fail_reasons.clear()
        queue.set_paused(True)
        queue.add("bbbbbbbbbbbb")

        retried = queue.retry(failed_a["id"])
        self.assertEqual(retried["status"], "waiting")
        self.assertEqual(retried["position"], 2)
        self.assertEqual(retried["reason"], "Queue is paused. Resume it to continue.")
        snapshot = queue.snapshot()
        self.assertEqual(
            [item["app_id"] for item in snapshot["items"]],
            ["bbbbbbbbbbbb", "aaaaaaaaaaaa"],
        )
        self.assertEqual(
            [item["app_id"] for item in snapshot["items"] if item["status"] == "waiting"],
            ["bbbbbbbbbbbb", "aaaaaaaaaaaa"],
        )

        queue.set_paused(False)
        finished = queue.wait(10)
        self.assertEqual([item["status"] for item in finished["items"]], ["done", "done"])
        self.assertEqual(self.host.calls, ["bbbbbbbbbbbb", "aaaaaaaaaaaa"])

    def test_queue_steps_follow_progress_and_reset_on_retry(self):
        queue = self._manager()
        gate = threading.Event()
        reached = threading.Event()
        self.host.gates["aaaaaaaaaaaa"] = gate
        self.host.reached["aaaaaaaaaaaa"] = reached
        item = queue.add("aaaaaaaaaaaa")
        self.assertTrue(reached.wait(5))
        wait_until(
            lambda: next(entry for entry in queue.items() if entry["id"] == item["id"])["status"] == "running",
            label="queue item running with steps",
        )
        running = next(entry for entry in queue.snapshot()["items"] if entry["id"] == item["id"])
        self.assertEqual(running["steps"][0], "Starting the install…")
        self.assertTrue(any("Copying App One to the Mac… 50%" in step for step in running["steps"]))
        gate.set()
        finished = queue.wait(10)
        final = next(entry for entry in finished["items"] if entry["id"] == item["id"])
        self.assertEqual(final["status"], "done")
        self.assertEqual(final["steps"], running["steps"])

        reloaded = self._manager()
        saved = next(entry for entry in reloaded.snapshot()["items"] if entry["id"] == item["id"])
        self.assertEqual(saved["steps"], final["steps"])

        self.preflight.fail_reasons["bbbbbbbbbbbb"] = "SSH login failed."
        failed = queue.add("bbbbbbbbbbbb")
        failed_done = queue.wait(10)
        failed_item = next(entry for entry in failed_done["items"] if entry["id"] == failed["id"])
        self.assertEqual(failed_item["status"], "failed")
        self.assertTrue(failed_item["steps"])
        self.preflight.fail_reasons.clear()
        queue.set_paused(True)
        retried = queue.retry(failed["id"])
        self.assertEqual(retried["steps"], [])
        self.assertEqual(retried["status"], "waiting")

    def test_queue_refuses_unknown_apps_and_skips_items_removed_from_library(self):
        queue = self._manager()
        with self.assertRaises(AppError) as caught:
            queue.add("000000000000")
        self.assertEqual(caught.exception.code, "app_not_found")
        self.assertEqual(self.host.calls, [])
        self.assertEqual(queue.snapshot()["items"], [])

        self.preflight.fail_reasons["aaaaaaaaaaaa"] = "SSH login failed."
        failed = queue.add("aaaaaaaaaaaa")
        finished = queue.wait(10)
        self.assertEqual(finished["items"][0]["status"], "failed")
        self.library.records.pop("aaaaaaaaaaaa")
        with self.assertRaises(AppError) as caught:
            queue.retry(failed["id"])
        self.assertEqual(caught.exception.code, "app_not_found")
        self.assertEqual(self.host.calls, [])
        self.assertEqual(queue.snapshot()["items"][0]["status"], "failed")

        (self.data_dir / "install_queue.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "paused": False,
                    "items": [
                        {
                            "id": "1111111111111111",
                            "app_id": "999999999999",
                            "app_name": "Ghost App",
                            "bundle_name": "Ghost.app",
                            "status": "waiting",
                            "reason": "Waiting to start.",
                            "steps": ["Starting the install…"],
                            "created_at": "2026-12-30T00:00:00Z",
                            "started_at": "",
                            "finished_at": "",
                            "updated_at": "2026-12-30T00:00:00Z",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        tampered = self._manager()
        tampered.start()
        finished = tampered.wait(10)
        self.assertEqual(finished["items"][0]["status"], "failed")
        self.assertEqual(finished["items"][0]["reason"], "The app is no longer in the library.")
        self.assertEqual(self.host.calls, [])
        self.assertEqual(self.runtime.get_host_calls, 0)

    def test_snapshot_survives_corrupt_queue_file(self):
        (self.data_dir / "install_queue.json").write_text("{not json", encoding="utf-8")
        queue = self._manager()
        self.assertEqual(queue.snapshot(), {"items": [], "active": False, "paused": False})


    def test_queue_items_link_install_jobs_and_logs_and_job_cancel(self):
        logs = InstallLogStore(self.data_dir)
        jobs = InstallJobManager(None, None, self.data_dir)
        queue = InstallQueueManager(
            self.data_dir,
            self.library,
            self.runtime,
            self.preflight,
            install_jobs=jobs,
            install_logs=logs,
        )
        self.host.queue = queue
        self.managers.append(queue)

        item = queue.add("aaaaaaaaaaaa")
        finished = queue.wait(10)
        done_item = next(entry for entry in finished["items"] if entry["id"] == item["id"])
        self.assertRegex(done_item["job_id"], r"^[a-f0-9]{16}$")
        self.assertRegex(done_item["log_id"], r"^[a-f0-9]{16}$")
        job = jobs.status(done_item["job_id"])
        self.assertIsNotNone(job)
        self.assertEqual(job["kind"], "install")
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["name"], "App One")
        self.assertEqual(job["app"]["id"], "aaaaaaaaaaaa")
        self.assertEqual(job["log_id"], done_item["log_id"])
        self.assertEqual(job["steps"], done_item["steps"])
        entry = logs.read(done_item["log_id"])
        self.assertIsNotNone(entry)
        self.assertEqual(entry["log"]["status"], "done")
        self.assertEqual(entry["log"]["kind"], "queue")
        self.assertIn("Starting the install…", entry["content"])
        self.assertIn("Copying App One to the Mac… 50%", entry["content"])
        self.assertIn("Status: done", entry["content"])
        self.assertTrue(logs.export_path(done_item["log_id"]) is not None)

        self.host.fail_errors["bbbbbbbbbbbb"] = AppError("The disk is full.", code="remote_error", status=500)
        failed = queue.add("bbbbbbbbbbbb")
        finished = queue.wait(10)
        failed_item = next(entry for entry in finished["items"] if entry["id"] == failed["id"])
        failed_job = jobs.status(failed_item["job_id"])
        self.assertEqual(failed_job["status"], "error")
        self.assertEqual(failed_job["error"]["code"], "install_failed")
        self.assertEqual(failed_job["error"]["message"], "The disk is full.")
        self.assertEqual(failed_job["log_id"], failed_item["log_id"])
        failed_entry = logs.read(failed_item["log_id"])
        self.assertEqual(failed_entry["log"]["status"], "error")
        self.assertEqual(failed_entry["log"]["error_code"], "install_failed")
        self.assertIn("Error (install_failed): The disk is full.", failed_entry["content"])

        queue.set_paused(True)
        retried = queue.retry(failed_item["id"])
        self.assertEqual(retried["job_id"], "")
        self.assertEqual(retried["log_id"], "")
        self.assertEqual(jobs.status(failed_item["job_id"])["status"], "error")

        gate = threading.Event()
        reached = threading.Event()
        self.host.gates["cccccccccccc"] = gate
        self.host.reached["cccccccccccc"] = reached
        queue.set_paused(False)
        canceled = queue.add("cccccccccccc")
        self.assertTrue(reached.wait(5))
        wait_until(
            lambda: bool(next(entry for entry in queue.items() if entry["id"] == canceled["id"]).get("job_id")),
            label="queue item linked to install job",
        )
        canceled_item = next(entry for entry in queue.items() if entry["id"] == canceled["id"])
        self.assertTrue(jobs.cancel(canceled_item["job_id"]))
        gate.set()
        finished = queue.wait(10)
        canceled_final = next(entry for entry in finished["items"] if entry["id"] == canceled["id"])
        self.assertEqual(canceled_final["status"], "canceled")
        canceled_job = jobs.status(canceled_item["job_id"])
        self.assertEqual(canceled_job["status"], "canceled")
        self.assertEqual(canceled_job["log_id"], canceled_item["log_id"])
        canceled_log = logs.read(canceled_item["log_id"])
        self.assertEqual(canceled_log["log"]["status"], "error")
        self.assertEqual(canceled_log["log"]["error_code"], "install_canceled")


    def test_load_ignores_invalid_linked_job_and_log_ids(self):
        (self.data_dir / "install_queue.json").write_text(
            json.dumps(
                {
                    "paused": False,
                    "items": [
                        {
                            "id": "abcdef0123456789",
                            "app_id": "aaaaaaaaaaaa",
                            "app_name": "App One",
                            "status": "done",
                            "job_id": "../other-job",
                            "log_id": "not-a-log-id",
                            "steps": ["Done"],
                        },
                        {
                            "id": "abcdef012345678a",
                            "app_id": "aaaaaaaaaaaa",
                            "app_name": "App Two",
                            "status": "done",
                            "job_id": "1234567890abcdef",
                            "log_id": "ABCDEF0123456789",
                        },
                    ],
                }
            ),
            encoding="utf-8",
        )
        queue = self._manager()
        items = {item["id"]: item for item in queue.snapshot()["items"]}
        self.assertEqual(items["abcdef0123456789"]["job_id"], "")
        self.assertEqual(items["abcdef0123456789"]["log_id"], "")
        self.assertEqual(items["abcdef012345678a"]["job_id"], "1234567890abcdef")
        self.assertEqual(items["abcdef012345678a"]["log_id"], "")
        view = cli._queue_wait_view(items["abcdef0123456789"], None, ())
        self.assertEqual(view["job_id"], "")
        self.assertIsNone(view["log_export"])


class CliQueueTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self.records = [
            make_record("aaaaaaaaaaaa", "App One"),
            make_record("bbbbbbbbbbbb", "App Two"),
            make_record("cccccccccccc", "App Three"),
            make_record("dddddddddddd", "App Four"),
        ]
        self.library = FakeLibrary(self.records)
        self.host = FakeHost(library=self.library)
        self.runtime = FakeRuntime(self.host)
        self.preflight = FakePreflight()
        self._env = mock.patch.dict(os.environ, {"MACRUNNER_HOME": str(self.data_dir)})
        self._env.start()
        self.app = AppContext(self.data_dir)
        self.queue = InstallQueueManager(
            self.data_dir,
            self.library,
            self.runtime,
            self.preflight,
            install_jobs=self.app.install_jobs,
            install_logs=self.app.install_logs,
        )
        self.host.queue = self.queue
        self.app.install_queue = self.queue
        self.server = make_server("127.0.0.1", 0, app_context=self.app)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        (self.data_dir / "server_state.json").write_text(
            json.dumps(
                {
                    "pid": os.getpid(),
                    "port": self.port,
                    "host": "127.0.0.1",
                    "url": f"http://127.0.0.1:{self.port}/",
                    "access_key": self.server.access_key,
                }
            ),
            encoding="utf-8",
        )

    def tearDown(self):
        for gate in self.host.gates.values():
            gate.set()
        self.queue.close()
        self.app.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)
        self._env.stop()
        time.sleep(0.05)
        self._tmp.cleanup()

    def _run(self, argv: list[str]) -> tuple[int, str]:
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(argv)
        return code, out.getvalue()

    def test_queue_parser_and_help_lists_all_commands(self):
        parser = cli.build_parser()
        self.assertIn("queue", cli.COMMANDS)
        list_args = parser.parse_args(["queue", "list", "--json"])
        self.assertEqual(list_args.queue_command, "list")
        self.assertTrue(list_args.json)
        add_args = parser.parse_args(["queue", "add", "App One"])
        self.assertEqual((add_args.queue_command, add_args.app), ("add", "App One"))
        retry_args = parser.parse_args(["queue", "retry", "0123456789abcdef", "--json"])
        self.assertEqual((retry_args.queue_command, retry_args.item), ("retry", "0123456789abcdef"))
        cancel_args = parser.parse_args(["queue", "cancel", "0123456789abcdef"])
        self.assertEqual((cancel_args.queue_command, cancel_args.item), ("cancel", "0123456789abcdef"))
        remove_args = parser.parse_args(["queue", "remove", "0123456789abcdef", "--yes", "--json"])
        self.assertEqual(
            (remove_args.queue_command, remove_args.item, remove_args.yes, remove_args.json),
            ("remove", "0123456789abcdef", True, True),
        )
        prune_args = parser.parse_args(["queue", "prune", "--finished", "--yes", "--json"])
        self.assertEqual(
            (prune_args.queue_command, prune_args.finished, prune_args.yes, prune_args.json),
            ("prune", True, True, True),
        )
        self.assertEqual(prune_args.func, cli.cmd_queue)
        self.assertFalse(parser.parse_args(["queue", "pause"]).off)
        self.assertTrue(parser.parse_args(["queue", "pause", "--off"]).off)
        self.assertTrue(parser.parse_args(["queue", "pause", "--resume"]).off)
        move_args = parser.parse_args(["queue", "move", "0123456789abcdef", "down"])
        self.assertEqual((move_args.queue_command, move_args.item, move_args.direction), ("move", "0123456789abcdef", "down"))
        wait_args = parser.parse_args(["queue", "wait", "0123456789abcdef", "--timeout", "2.5", "--json"])
        self.assertEqual(
            (wait_args.queue_command, wait_args.item, wait_args.timeout, wait_args.json),
            ("wait", "0123456789abcdef", 2.5, True),
        )
        self.assertEqual(wait_args.func, cli.cmd_queue)
        self.assertEqual(parser.parse_args(["queue", "list"]).func, cli.cmd_queue)
        help_out = io.StringIO()
        with redirect_stdout(help_out), self.assertRaises(SystemExit) as caught:
            parser.parse_args(["queue", "--help"])
        self.assertEqual(caught.exception.code, 0)
        help_text = help_out.getvalue()
        for marker in ("list", "add", "retry", "cancel", "remove", "prune", "pause", "move", "wait", "--off"):
            self.assertIn(marker, help_text)
        wait_help = io.StringIO()
        with redirect_stdout(wait_help), self.assertRaises(SystemExit) as caught:
            cli.build_parser().parse_args(["queue", "wait", "--help"])
        self.assertEqual(caught.exception.code, 0)
        for marker in ("Queue item id", "--timeout", "Stop waiting", "--json"):
            self.assertIn(marker, wait_help.getvalue())
        pause_help = io.StringIO()
        with redirect_stdout(pause_help), self.assertRaises(SystemExit) as caught:
            cli.build_parser().parse_args(["queue", "pause", "--help"])
        self.assertEqual(caught.exception.code, 0)
        for marker in ("--off", "--resume", "Resume the queue", "--json"):
            self.assertIn(marker, pause_help.getvalue())

    def test_cli_queue_commands_drive_the_real_queue(self):
        code, out = self._run(["queue", "list"])
        self.assertEqual(code, 0)
        self.assertIn("Queue is running.", out)
        self.assertIn("empty", out)
        code, out = self._run(["queue", "pause", "--json"])
        self.assertEqual(code, 0)
        self.assertTrue(json.loads(out)["paused"])
        code, out = self._run(["queue", "pause"])
        self.assertEqual(code, 0)
        self.assertIn("Paused the Mac install queue", out)

        code, out = self._run(["queue", "add", "App One", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["item"]["app_name"], "App One")
        self.assertEqual(payload["item"]["position"], 1)
        self.assertEqual([item["app_name"] for item in payload["items"]], ["App One"])
        one_id = payload["item"]["id"]
        code, out = self._run(["queue", "add", "App Two"])
        self.assertEqual(code, 0)
        self.assertIn("Added App Two to the Mac install queue at position 2.", out)
        code, out = self._run(["queue", "add", "App Three", "--json"])
        three_id = json.loads(out)["item"]["id"]
        self.assertEqual(
            [item["app_id"] for item in self.queue.snapshot()["items"]],
            ["aaaaaaaaaaaa", "bbbbbbbbbbbb", "cccccccccccc"],
        )
        code, out = self._run(["queue", "add", "App One", "--json"])
        self.assertEqual(code, 1)
        error = json.loads(out)
        self.assertFalse(error["ok"])
        self.assertEqual(error["error"]["code"], "already_queued")

        code, out = self._run(["queue", "move", three_id, "up", "--json"])
        self.assertEqual(code, 0)
        moved = json.loads(out)
        self.assertTrue(moved["moved"])
        self.assertEqual([item["app_name"] for item in moved["items"]], ["App One", "App Three", "App Two"])
        code, out = self._run(["queue", "move", three_id, "up"])
        self.assertEqual(code, 0)
        self.assertIn("Moved App Three up.", out)
        code, out = self._run(["queue", "move", three_id, "up", "--json"])
        self.assertFalse(json.loads(out)["moved"])
        code, out = self._run(["queue", "move", three_id, "up"])
        self.assertEqual(code, 0)
        self.assertIn("already at the top", out)

        code, out = self._run(["queue", "add", "App Four", "--json"])
        four_id = json.loads(out)["item"]["id"]
        code, out = self._run(["queue", "cancel", four_id, "--json"])
        self.assertEqual(code, 0)
        removed = json.loads(out)
        self.assertTrue(removed["canceled"])
        self.assertEqual(removed["removed"], four_id)
        self.assertNotIn(four_id, [item["id"] for item in removed["items"]])
        self.assertNotIn(four_id, [item["id"] for item in self.queue.snapshot()["items"]])
        code, out = self._run(["queue", "add", "App Four", "--json"])
        four_id = json.loads(out)["item"]["id"]
        code, out = self._run(["queue", "cancel", four_id])
        self.assertEqual(code, 0)
        self.assertIn("Removed App Four from the Mac install queue.", out)

        gate = threading.Event()
        reached = threading.Event()
        self.host.gates["cccccccccccc"] = gate
        self.host.reached["cccccccccccc"] = reached
        code, out = self._run(["queue", "pause", "--resume", "--json"])
        self.assertEqual(code, 0)
        self.assertFalse(json.loads(out)["paused"])
        self.assertTrue(reached.wait(5))
        wait_until(
            lambda: next(item for item in self.queue.items() if item["id"] == three_id)["status"] == "running",
            label="CLI resumed app running",
        )
        code, out = self._run(["queue", "list"])
        self.assertEqual(code, 0)
        self.assertIn("Queue is running.", out)
        self.assertIn("App Three", out)
        self.assertIn("running", out)
        code, out = self._run(["queue", "list", "--json"])
        listed = json.loads(out)
        self.assertEqual([item["position"] for item in listed["items"]], [1, 2, 3])

        code, out = self._run(["queue", "cancel", three_id, "--json"])
        self.assertEqual(code, 0)
        canceled = json.loads(out)
        self.assertTrue(canceled["ok"])
        self.assertTrue(canceled["canceled"])
        gate.set()
        finished = self.queue.wait(10)
        statuses = {item["id"]: item["status"] for item in finished["items"]}
        self.assertEqual(statuses[three_id], "canceled")
        self.assertEqual(statuses[one_id], "done")

        code, out = self._run(["queue", "pause", "--json"])
        self.assertTrue(json.loads(out)["paused"])
        code, out = self._run(["queue", "retry", three_id, "--json"])
        self.assertEqual(code, 0)
        retried = json.loads(out)
        self.assertEqual(retried["item"]["status"], "waiting")
        code, out = self._run(["queue", "pause", "--off"])
        self.assertEqual(code, 0)
        self.assertIn("Resumed the Mac install queue.", out)
        finished = self.queue.wait(10)
        self.assertEqual(next(item for item in finished["items"] if item["id"] == three_id)["status"], "done")
        code, out = self._run(["queue", "retry", "0000000000000000", "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["error"]["code"], "queue_item_not_found")
        code, out = self._run(["queue", "cancel", one_id, "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["error"]["code"], "queue_item_not_running")

        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            code = cli.main(["queue", "cancel", one_id])
        self.assertEqual(code, 1)
        self.assertIn("not running", err.getvalue())

    def test_cli_queue_remove_requires_yes_and_only_removes_waiting_items(self):
        self._run(["queue", "pause", "--json"])
        payload = json.loads(self._run(["queue", "add", "App One", "--json"])[1])
        waiting_id = payload["item"]["id"]
        snapshot_before = self.queue.snapshot()

        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            code = cli.main(["queue", "remove", waiting_id])
        self.assertEqual(code, 1)
        self.assertIn("Use --yes", err.getvalue())
        code, out = self._run(["queue", "remove", waiting_id, "--json"])
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "confirmation_required")
        self.assertEqual(
            [item["id"] for item in self.queue.snapshot()["items"]],
            [item["id"] for item in snapshot_before["items"]],
        )

        code, out = self._run(["queue", "remove", waiting_id, "--yes"])
        self.assertEqual(code, 0)
        self.assertIn("Removed App One from the Mac install queue.", out)
        self.assertEqual(self.queue.snapshot()["items"], [])

        payload = json.loads(self._run(["queue", "add", "App Two", "--json"])[1])
        second_id = payload["item"]["id"]
        code, out = self._run(["queue", "remove", second_id, "--yes", "--json"])
        self.assertEqual(code, 0)
        removed = json.loads(out)
        self.assertTrue(removed["ok"])
        self.assertEqual(removed["removed"], second_id)
        self.assertNotIn(second_id, [item["id"] for item in removed["items"]])

        gate = threading.Event()
        reached = threading.Event()
        self.host.gates["cccccccccccc"] = gate
        self.host.reached["cccccccccccc"] = reached
        payload = json.loads(self._run(["queue", "add", "App Three", "--json"])[1])
        running_id = payload["item"]["id"]
        self._run(["queue", "pause", "--resume", "--json"])
        self.assertTrue(reached.wait(5))
        wait_until(
            lambda: next(item for item in self.queue.items() if item["id"] == running_id)["status"] == "running",
            label="queue item running before remove",
        )
        code, out = self._run(["queue", "remove", running_id, "--yes", "--json"])
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertEqual(payload["error"]["code"], "queue_item_running")
        self.assertIn("installing now", payload["error"]["message"])
        self.assertTrue(
            any(item["id"] == running_id and item["status"] == "running" for item in self.queue.snapshot()["items"])
        )
        gate.set()
        finished = self.queue.wait(10)
        self.assertEqual(next(item for item in finished["items"] if item["id"] == running_id)["status"], "done")

        code, out = self._run(["queue", "remove", running_id, "--yes", "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["error"]["code"], "queue_item_not_waiting")
        code, out = self._run(["queue", "remove", "0000000000000000", "--yes", "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["error"]["code"], "queue_item_not_found")

    def test_cli_queue_add_unknown_app_is_rejected_without_starting_install(self):
        code, out = self._run(["queue", "add", "App That Does Not Exist", "--json"])
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertEqual(payload["error"]["code"], "app_not_found")
        self.assertEqual(self.queue.snapshot()["items"], [])
        self.assertEqual(self.host.calls, [])
        self.assertEqual(self.preflight.calls, [])

    def test_cli_queue_wait_follows_queued_item_through_server(self):
        gate = threading.Event()
        reached = threading.Event()
        self.host.gates["aaaaaaaaaaaa"] = gate
        self.host.reached["aaaaaaaaaaaa"] = reached
        payload = json.loads(self._run(["queue", "add", "App One", "--json"])[1])
        first_id = payload["item"]["id"]
        self.assertTrue(reached.wait(5))
        payload = json.loads(self._run(["queue", "add", "App Two", "--json"])[1])
        second_id = payload["item"]["id"]
        self.assertEqual(payload["item"]["status"], "waiting")
        result: dict[str, object] = {}

        def run_wait() -> None:
            out = io.StringIO()
            err = io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = cli.main(["queue", "wait", second_id, "--json"])
            result.update(code=code, out=out.getvalue(), err=err.getvalue())

        worker = threading.Thread(target=run_wait)
        worker.start()
        time.sleep(0.1)
        self.assertTrue(worker.is_alive())
        gate.set()
        worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(result.get("code"), 0, result)
        payload = json.loads(str(result.get("out")))
        self.assertTrue(payload["ok"])
        item = payload["item"]
        self.assertEqual(item["id"], second_id)
        self.assertEqual(item["status"], "done")
        self.assertEqual(item["reason"], "Installed on the Mac.")
        self.assertIn("Starting the install…", item["steps"])
        self.assertTrue(any("Copying App Two to the Mac… 50%" in step for step in item["steps"]))
        self.assertTrue(str(result.get("out")).lstrip().startswith("{"))
        finished = self.queue.wait(10)
        statuses = {entry["id"]: entry["status"] for entry in finished["items"]}
        self.assertEqual(statuses[first_id], "done")
        self.assertEqual(statuses[second_id], "done")

        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["queue", "wait", second_id])
        self.assertEqual(code, 0)
        self.assertIn(f"Queue item {second_id} done: App Two", out.getvalue())
        self.assertIn("Starting the install…", err.getvalue())

    def test_cli_queue_wait_fails_with_redacted_reason_and_json_error(self):
        secret = "QUEUE-WAIT-SECRET"
        local_path = str(self.data_dir / "Private Folder" / "Broken.dmg")
        self.host.fail_errors["bbbbbbbbbbbb"] = AppError(
            f"Install failed at {local_path} token={secret}", code="remote_error", status=500
        )
        payload = json.loads(self._run(["queue", "add", "App Two", "--json"])[1])
        item_id = payload["item"]["id"]
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["queue", "wait", item_id])
        self.assertEqual(code, 1)
        self.assertEqual(out.getvalue(), "")
        self.assertNotIn(secret, err.getvalue())
        self.assertNotIn(local_path, err.getvalue())
        self.assertIn("token=***", err.getvalue())
        self.assertIn("[local path]", err.getvalue())

        code, out_text = self._run(["queue", "wait", item_id, "--json"])
        self.assertEqual(code, 1)
        payload = json.loads(out_text)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "install_failed")
        self.assertNotIn(secret, out_text + err.getvalue())
        self.assertNotIn(local_path, out_text + err.getvalue())

        code, snapshot_text = self._run(["queue", "list", "--json"])
        self.assertEqual(code, 0)
        self.assertNotIn(secret, snapshot_text)
        self.assertNotIn(local_path, snapshot_text)
        failed = next(item for item in json.loads(snapshot_text)["items"] if item["id"] == item_id)
        self.assertTrue(failed["steps"])
        self.assertTrue(all(secret not in step and local_path not in step for step in failed["steps"]))

    def test_cli_queue_wait_times_out_without_stopping_the_install(self):
        self._run(["queue", "pause", "--json"])
        payload = json.loads(self._run(["queue", "add", "App One", "--json"])[1])
        item_id = payload["item"]["id"]
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            started = time.monotonic()
            code = cli.main(["queue", "wait", item_id, "--timeout", "0.1", "--json"])
            elapsed = time.monotonic() - started
        self.assertEqual(code, 1)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["error"]["code"], "queue_wait_timeout")
        self.assertIn("still waiting", payload["error"]["message"])
        self.assertLess(elapsed, 2.0)
        self.assertEqual(self.queue.snapshot()["items"][0]["status"], "waiting")

        self._run(["queue", "pause", "--resume", "--json"])
        gate = threading.Event()
        reached = threading.Event()
        self.host.gates["bbbbbbbbbbbb"] = gate
        self.host.reached["bbbbbbbbbbbb"] = reached
        payload = json.loads(self._run(["queue", "add", "App Two", "--json"])[1])
        running_id = payload["item"]["id"]
        try:
            self.assertTrue(reached.wait(5))
            wait_until(
                lambda: next(item for item in self.queue.items() if item["id"] == running_id)["status"] == "running",
                label="App Two running before wait timeout",
            )
            out = io.StringIO()
            err = io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = cli.main(["queue", "wait", running_id, "--timeout", "0.1", "--json"])
            self.assertEqual(code, 1)
            payload = json.loads(out.getvalue())
            self.assertEqual(payload["error"]["code"], "queue_wait_timeout")
            self.assertIn("still running", payload["error"]["message"])
            self.assertIn("Copying App Two to the Mac… 50%", err.getvalue())
            running = next(item for item in self.queue.items() if item["id"] == running_id)
            self.assertEqual(running["status"], "running")
        finally:
            gate.set()
        finished = self.queue.wait(10)
        self.assertEqual(next(item for item in finished["items"] if item["id"] == running_id)["status"], "done")

    def test_cli_queue_wait_server_timeout_caps_slow_polls(self):
        self._run(["queue", "pause", "--json"])
        payload = json.loads(self._run(["queue", "add", "App One", "--json"])[1])
        item_id = payload["item"]["id"]
        calls: list[float] = []
        original_api = cli._server_api

        def slow_get(server, method, path, body=None, *, timeout=15.0):
            calls.append(timeout)
            if len(calls) == 1:
                return original_api(server, method, path, body, timeout=timeout)
            time.sleep(timeout)
            raise AppError("MacRunner did not answer: timed out", code="server_unreachable", status=503)

        out = io.StringIO()
        err = io.StringIO()
        with mock.patch(
            "macrunner.cli._open_queue_event_stream",
            side_effect=jobwait.StreamUnavailable,
        ), mock.patch("macrunner.cli._server_api", side_effect=slow_get), redirect_stdout(out), redirect_stderr(err):
            started = time.monotonic()
            code = cli.main(["queue", "wait", item_id, "--timeout", "0.3", "--json"])
            elapsed = time.monotonic() - started
        self.assertEqual(code, 1)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["error"]["code"], "queue_wait_timeout")
        self.assertLess(elapsed, 2.0)
        self.assertEqual(len(calls), 2)
        self.assertLessEqual(calls[1], 0.16)

    def test_cli_queue_wait_local_fallback_reports_done_failed_and_timeout(self):
        local_context = SimpleNamespace(install_queue=self.queue, closed=False)

        def close():
            local_context.closed = True

        local_context.close = close
        self.queue.set_paused(True)
        first = self.queue.add("aaaaaaaaaaaa")["id"]
        self.host.fail_errors["bbbbbbbbbbbb"] = AppError("The disk is full.", code="remote_error")
        second = self.queue.add("bbbbbbbbbbbb")["id"]
        try:
            with tempfile.TemporaryDirectory() as other, mock.patch.dict(os.environ, {"MACRUNNER_HOME": other}), mock.patch(
                "macrunner.cli._context", return_value=local_context
            ):
                out = io.StringIO()
                with redirect_stdout(out):
                    code = cli.main(["queue", "wait", first, "--timeout", "0.05", "--json"])
                self.assertEqual(code, 1)
                self.assertEqual(json.loads(out.getvalue())["error"]["code"], "queue_wait_timeout")
                self.assertTrue(local_context.closed)

                local_context.closed = False
                self.queue.set_paused(False)
                result: dict[str, object] = {}

                def wait_first() -> None:
                    out_stream = io.StringIO()
                    err_stream = io.StringIO()
                    with redirect_stdout(out_stream), redirect_stderr(err_stream):
                        wait_code = cli.main(["queue", "wait", first, "--json"])
                    result.update(code=wait_code, out=out_stream.getvalue(), err=err_stream.getvalue())

                worker = threading.Thread(target=wait_first)
                worker.start()
                worker.join(10)
                self.assertFalse(worker.is_alive())
                self.assertEqual(result.get("code"), 0, result)
                payload = json.loads(str(result.get("out")))
                self.assertEqual(payload["item"]["id"], first)
                self.assertEqual(payload["item"]["status"], "done")
                self.assertTrue(payload["item"]["steps"])
                self.assertTrue(local_context.closed)

                self.queue.wait(10)
                local_context.closed = False
                out = io.StringIO()
                with redirect_stdout(out):
                    code = cli.main(["queue", "wait", second, "--json"])
                self.assertEqual(code, 1)
                payload = json.loads(out.getvalue())
                self.assertEqual(payload["error"]["code"], "install_failed")
                self.assertEqual(payload["error"]["message"], "The disk is full.")
                self.assertTrue(local_context.closed)
        finally:
            self.queue.set_paused(False)

    def test_cli_queue_wait_local_starts_saved_queue_and_finishes_item(self):
        local_dir = self.data_dir / "local-wait"
        local_dir.mkdir()
        paused_queue = InstallQueueManager(local_dir, self.library, self.runtime, self.preflight)
        self.host.queue = paused_queue
        try:
            paused_queue.set_paused(True)
            item_id = paused_queue.add("aaaaaaaaaaaa")["id"]
        finally:
            paused_queue.close()
        raw_path = local_dir / "install_queue.json"
        saved = json.loads(raw_path.read_text(encoding="utf-8"))
        saved["paused"] = False
        raw_path.write_text(json.dumps(saved), encoding="utf-8")

        local_queue = InstallQueueManager(local_dir, self.library, self.runtime, self.preflight)
        self.host.queue = local_queue
        local_context = SimpleNamespace(install_queue=local_queue, closed=False)

        def close():
            local_context.closed = True
            local_queue.close()

        local_context.close = close
        try:
            with tempfile.TemporaryDirectory() as other, mock.patch.dict(
                os.environ, {"MACRUNNER_HOME": other}
            ), mock.patch("macrunner.cli._context", return_value=local_context):
                result: dict[str, object] = {}

                def wait_local() -> None:
                    out_stream = io.StringIO()
                    err_stream = io.StringIO()
                    with redirect_stdout(out_stream), redirect_stderr(err_stream):
                        wait_code = cli.main(["queue", "wait", item_id, "--json"])
                    result.update(code=wait_code, out=out_stream.getvalue(), err=err_stream.getvalue())

                worker = threading.Thread(target=wait_local)
                worker.start()
                worker.join(10)
                self.assertFalse(worker.is_alive())
            self.assertEqual(result.get("code"), 0, result)
            payload = json.loads(str(result.get("out")))
            self.assertEqual(payload["item"]["status"], "done")
            self.assertIn("Copying App One to the Mac… 50%", " ".join(payload["item"]["steps"]))
            self.assertTrue(local_context.closed)
            self.assertEqual(self.host.calls, ["aaaaaaaaaaaa"])
        finally:
            local_queue.close()
            self.host.queue = self.queue

    def test_cli_queue_prune_requires_yes_and_finished_flag(self):
        self._run(["queue", "pause", "--json"])
        payload = json.loads(self._run(["queue", "add", "App One", "--json"])[1])
        waiting_id = payload["item"]["id"]
        with mock.patch("macrunner.cli._live_server", side_effect=AssertionError("server must not be checked")):
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                code = cli.main(["queue", "prune", "--finished"])
            self.assertEqual(code, 1)
            self.assertIn("Use --yes", err.getvalue())
            code, out = self._run(["queue", "prune", "--finished", "--json"])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)["error"]["code"], "confirmation_required")
            code, out = self._run(["queue", "prune", "--yes", "--json"])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)["error"]["code"], "bad_request")
            self.assertIn("--finished", json.loads(out)["error"]["message"])
        self.assertEqual([item["id"] for item in self.queue.snapshot()["items"]], [waiting_id])

    def test_cli_queue_prune_removes_finished_through_server(self):
        self.library.records["eeeeeeeeeeee"] = make_record("eeeeeeeeeeee", "App Five")
        code, out = self._run(["queue", "add", "App One", "--json"])
        self.assertEqual(code, 0)
        one_id = json.loads(out)["item"]["id"]
        finished = self.queue.wait(10)
        self.assertEqual(next(item for item in finished["items"] if item["id"] == one_id)["status"], "done")

        self.host.fail_errors["bbbbbbbbbbbb"] = AppError("The Mac disk is full.", code="remote_error")
        code, out = self._run(["queue", "add", "App Two", "--json"])
        self.assertEqual(code, 0)
        two_id = json.loads(out)["item"]["id"]
        finished = self.queue.wait(10)
        self.assertEqual(next(item for item in finished["items"] if item["id"] == two_id)["status"], "failed")

        gate = threading.Event()
        reached = threading.Event()
        self.host.gates["cccccccccccc"] = gate
        self.host.reached["cccccccccccc"] = reached
        code, out = self._run(["queue", "add", "App Three", "--json"])
        self.assertEqual(code, 0)
        three_id = json.loads(out)["item"]["id"]
        self.assertTrue(reached.wait(5))
        wait_until(
            lambda: next(item for item in self.queue.items() if item["id"] == three_id)["status"] == "running",
            label="App Three running before prune",
        )
        self.assertTrue(self.queue.cancel(three_id))
        gate.set()
        finished = self.queue.wait(10)
        self.assertEqual(next(item for item in finished["items"] if item["id"] == three_id)["status"], "canceled")

        running_gate = threading.Event()
        running_reached = threading.Event()
        self.host.gates["dddddddddddd"] = running_gate
        self.host.reached["dddddddddddd"] = running_reached
        code, out = self._run(["queue", "add", "App Four", "--json"])
        self.assertEqual(code, 0)
        four_id = json.loads(out)["item"]["id"]
        try:
            self.assertTrue(running_reached.wait(5))
            wait_until(
                lambda: next(item for item in self.queue.items() if item["id"] == four_id)["status"] == "running",
                label="App Four running before prune",
            )
            self._run(["queue", "pause", "--json"])
            code, out = self._run(["queue", "add", "App Five", "--json"])
            self.assertEqual(code, 0)
            five_id = json.loads(out)["item"]["id"]
            code, out = self._run(["queue", "prune", "--finished", "--yes", "--json"])
            self.assertEqual(code, 0)
            payload = json.loads(out)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["removed"], 3)
            self.assertEqual(set(payload["removed_ids"]), {one_id, two_id, three_id})
            self.assertEqual(
                [(item["id"], item["status"], item["position"]) for item in payload["items"]],
                [(four_id, "running", 1), (five_id, "waiting", 2)],
            )
        finally:
            running_gate.set()
        finished = self.queue.wait(10)
        statuses = {item["id"]: item["status"] for item in finished["items"]}
        self.assertEqual(statuses[four_id], "done")
        self.assertEqual(statuses[five_id], "waiting")

    def test_cli_queue_prune_local_fallback_reports_count_and_keeps_active(self):
        self._run(["queue", "pause", "--json"])
        items = [
            ("1111111111111111", "aaaaaaaaaaaa", "App One", "done"),
            ("2222222222222222", "bbbbbbbbbbbb", "App Two", "failed"),
            ("3333333333333333", "cccccccccccc", "App Three", "canceled"),
            ("4444444444444444", "dddddddddddd", "App Four", "running"),
            ("5555555555555555", "aaaaaaaaaaaa", "App One", "waiting"),
        ]
        (self.data_dir / "install_queue.json").write_text(
            json.dumps(
                {
                    "version": 1,
                    "paused": True,
                    "updated_at": "2026-12-30T00:00:00Z",
                    "items": [
                        {
                            "id": item_id,
                            "app_id": app_id,
                            "app_name": app_name,
                            "bundle_name": f"{app_name}.app",
                            "status": status,
                            "reason": "status",
                            "created_at": "2026-12-30T00:00:00Z",
                            "started_at": "",
                            "finished_at": "",
                            "updated_at": "2026-12-30T00:00:00Z",
                        }
                        for item_id, app_id, app_name, status in items
                    ],
                }
            ),
            encoding="utf-8",
        )
        local_queue = InstallQueueManager(self.data_dir, self.library, self.runtime, self.preflight)
        local_context = SimpleNamespace(install_queue=local_queue, closed=False)

        def close():
            local_context.closed = True

        local_context.close = close
        try:
            with tempfile.TemporaryDirectory() as other, mock.patch.dict(os.environ, {"MACRUNNER_HOME": other}), mock.patch(
                "macrunner.cli._context", return_value=local_context
            ):
                code, out = self._run(["queue", "prune", "--finished", "--yes"])
            self.assertEqual(code, 0)
            self.assertIn("Removed 3 finished queue items from the Mac install queue.", out)
            self.assertTrue(local_context.closed)
            remaining = local_queue.snapshot()["items"]
            self.assertEqual(
                [(item["id"], item["status"], item["position"]) for item in remaining],
                [("4444444444444444", "running", 1), ("5555555555555555", "waiting", 2)],
            )
            saved = json.loads((self.data_dir / "install_queue.json").read_text(encoding="utf-8"))
            self.assertEqual([item["id"] for item in saved["items"]], ["4444444444444444", "5555555555555555"])
        finally:
            local_queue.close()

    def test_cli_queue_remove_local_fallback_uses_local_queue(self):
        self._run(["queue", "pause", "--json"])
        payload = json.loads(self._run(["queue", "add", "App One", "--json"])[1])
        waiting_id = payload["item"]["id"]
        local_context = SimpleNamespace(install_queue=self.queue, closed=False)

        def close():
            local_context.closed = True

        local_context.close = close
        with tempfile.TemporaryDirectory() as other, mock.patch.dict(os.environ, {"MACRUNNER_HOME": other}), mock.patch(
            "macrunner.cli._context", return_value=local_context
        ):
            code, out = self._run(["queue", "remove", waiting_id, "--yes", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["removed"], waiting_id)
        self.assertNotIn(waiting_id, [item["id"] for item in self.queue.snapshot()["items"]])
        self.assertTrue(local_context.closed)

    def test_cli_queue_remove_local_fallback_refuses_running_done_and_missing(self):
        local_context = SimpleNamespace(install_queue=self.queue, closed=False)

        def close():
            local_context.closed = True

        local_context.close = close
        gate = threading.Event()
        reached = threading.Event()
        self.host.gates["cccccccccccc"] = gate
        self.host.reached["cccccccccccc"] = reached
        payload = json.loads(self._run(["queue", "add", "App Three", "--json"])[1])
        item_id = payload["item"]["id"]
        self.assertTrue(reached.wait(5))
        wait_until(
            lambda: next(item for item in self.queue.items() if item["id"] == item_id)["status"] == "running",
            label="queue item running before local remove",
        )
        with tempfile.TemporaryDirectory() as other, mock.patch.dict(os.environ, {"MACRUNNER_HOME": other}), mock.patch(
            "macrunner.cli._context", return_value=local_context
        ):
            code, out = self._run(["queue", "remove", item_id, "--yes", "--json"])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)["error"]["code"], "queue_item_running")
            self.assertTrue(local_context.closed)
            self.assertTrue(any(item["id"] == item_id and item["status"] == "running" for item in self.queue.snapshot()["items"]))

            local_context.closed = False
            gate.set()
            finished = self.queue.wait(10)
            self.assertEqual(next(item for item in finished["items"] if item["id"] == item_id)["status"], "done")
            code, out = self._run(["queue", "remove", item_id, "--yes", "--json"])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)["error"]["code"], "queue_item_not_waiting")
            self.assertTrue(local_context.closed)

            local_context.closed = False
            code, out = self._run(["queue", "remove", "0000000000000000", "--yes", "--json"])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)["error"]["code"], "queue_item_not_found")
            self.assertTrue(local_context.closed)

    def test_queue_commands_need_a_running_server(self):
        with tempfile.TemporaryDirectory() as other, mock.patch.dict(os.environ, {"MACRUNNER_HOME": other}):
            code, out = self._run(["queue", "list", "--json"])
            self.assertEqual(code, 1)
            payload = json.loads(out)
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["error"]["code"], "server_not_running")
            err = io.StringIO()
            with redirect_stdout(io.StringIO()), redirect_stderr(err):
                code = cli.main(["queue", "pause"])
            self.assertEqual(code, 1)
            self.assertIn("MacRunner is not running", err.getvalue())

    def test_queue_wait_shows_linked_job_log_export_and_job_history(self):
        payload = json.loads(self._run(["queue", "add", "App One", "--json"])[1])
        item_id = payload["item"]["id"]
        self.queue.wait(10)
        item = next(entry for entry in self.queue.snapshot()["items"] if entry["id"] == item_id)
        job_id = item["job_id"]
        log_id = item["log_id"]
        self.assertRegex(job_id, r"^[a-f0-9]{16}$")
        self.assertRegex(log_id, r"^[a-f0-9]{16}$")

        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["queue", "wait", item_id])
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn(f"Queue item {item_id} done: App One", out.getvalue())
        self.assertIn(f"  Job: {job_id}", out.getvalue())
        self.assertIn(f"  Log export: macrunner logs --export {log_id} -o install.log", out.getvalue())
        self.assertIn("Starting the install…", err.getvalue())

        code, out_text = self._run(["queue", "wait", item_id, "--json"])
        self.assertEqual(code, 0)
        waited = json.loads(out_text)["item"]
        self.assertEqual(waited["job_id"], job_id)
        self.assertEqual(waited["log_id"], log_id)
        self.assertEqual(waited["log_export"]["log_id"], log_id)
        self.assertEqual(
            waited["log_export"]["command"],
            f"macrunner logs --export {log_id} -o install.log",
        )

        code, out_text = self._run(["jobs", "show", job_id, "--json"])
        self.assertEqual(code, 0)
        job = json.loads(out_text)["job"]
        self.assertEqual(job["kind"], "install")
        self.assertEqual(job["status"], "done")
        self.assertEqual(job["name"], "App One")
        self.assertEqual(job["app"]["id"], "aaaaaaaaaaaa")
        self.assertEqual(job["log_id"], log_id)
        self.assertEqual(job["steps"], waited["steps"])
        self.assertEqual(job["log_export"]["command"], waited["log_export"]["command"])

        code, out_text = self._run(["jobs", "list", "--kind", "install", "--json"])
        self.assertEqual(code, 0)
        self.assertIn(job_id, [entry["id"] for entry in json.loads(out_text)["jobs"]])
        code, out_text = self._run(["jobs", "wait", job_id, "--json"])
        self.assertEqual(code, 0)
        waited_job = json.loads(out_text)["job"]
        self.assertEqual(waited_job["id"], job_id)
        self.assertEqual(waited_job["status"], "done")
        self.assertEqual(waited_job["log_export"]["command"], f"macrunner logs --export {log_id} -o install.log")

        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["logs", "--export", log_id, "-o", "-"])
        self.assertEqual(code, 0, err.getvalue())
        self.assertIn("Starting the install…", out.getvalue())
        self.assertIn("Status: done", out.getvalue())

    def test_queue_wait_failure_links_job_and_redacts_unkeyed_log_secret(self):
        secret = "QUEUE-PLAIN-VALUE-7F3A9"
        (self.data_dir / "config.json").write_text(
            json.dumps({"secrets": {"opaque_identifier": secret}}),
            encoding="utf-8",
        )
        self.host.fail_errors["bbbbbbbbbbbb"] = AppError(
            f"Install failed while reading {secret}", code="remote_error", status=500
        )
        payload = json.loads(self._run(["queue", "add", "App Two", "--json"])[1])
        item_id = payload["item"]["id"]
        self.queue.wait(10)
        item = next(entry for entry in self.queue.snapshot()["items"] if entry["id"] == item_id)
        job_id = item["job_id"]
        log_id = item["log_id"]
        self.assertRegex(job_id, r"^[a-f0-9]{16}$")
        self.assertRegex(log_id, r"^[a-f0-9]{16}$")

        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            code = cli.main(["queue", "wait", item_id])
        self.assertEqual(code, 1)
        self.assertNotIn(secret, err.getvalue())
        self.assertIn("***", err.getvalue())
        self.assertIn(f"Install log: {log_id}. Export with: macrunner logs --export {log_id} -o install.log", err.getvalue())

        out_buf = io.StringIO()
        err_buf = io.StringIO()
        with redirect_stdout(out_buf), redirect_stderr(err_buf):
            code = cli.main(["queue", "wait", item_id, "--json"])
        self.assertEqual(code, 1)
        out_text = out_buf.getvalue()
        self.assertNotIn(secret, out_text + err_buf.getvalue())
        failure = json.loads(out_text)["error"]
        self.assertEqual(failure["code"], "install_failed")
        self.assertEqual(failure["job_id"], job_id)
        self.assertEqual(failure["log_id"], log_id)
        self.assertEqual(failure["log_export"]["command"], f"macrunner logs --export {log_id} -o install.log")

        code, out_text = self._run(["jobs", "show", job_id, "--json"])
        self.assertEqual(code, 0)
        self.assertNotIn(secret, out_text)
        job = json.loads(out_text)["job"]
        self.assertEqual(job["status"], "error")
        self.assertEqual(job["error"]["code"], "install_failed")
        self.assertEqual(job["log_id"], log_id)

        raw_log = (self.data_dir / "logs" / "installs" / f"{log_id}.log").read_text(encoding="utf-8")
        self.assertIn(secret, raw_log)
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["logs", "--export", log_id, "-o", "-"])
        self.assertEqual(code, 0, err.getvalue())
        self.assertNotIn(secret, out.getvalue())
        self.assertIn("Status: error", out.getvalue())


if __name__ == "__main__":
    unittest.main()
