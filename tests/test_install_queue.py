"""Tests for the persistent serial Mac install queue."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path

from macrunner.installqueue import InstallQueueManager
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

    def ensure_installed(self, record, library, progress=None) -> bool:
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

    def test_add_rejects_unknown_or_invalid_app(self):
        queue = self._manager()
        for app_id, code in (("", "bad_request"), ("deadbeefcafe", "app_not_found")):
            with self.subTest(app_id=app_id):
                with self.assertRaises(AppError) as caught:
                    queue.add(app_id)
                self.assertEqual(caught.exception.code, code)
        self.assertEqual(queue.snapshot()["items"], [])

    def test_snapshot_survives_corrupt_queue_file(self):
        (self.data_dir / "install_queue.json").write_text("{not json", encoding="utf-8")
        queue = self._manager()
        self.assertEqual(queue.snapshot(), {"items": [], "active": False})


if __name__ == "__main__":
    unittest.main()
