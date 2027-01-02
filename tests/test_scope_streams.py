"""Tests for scoped keys, queue streams, stream metrics, and wait parity."""

from __future__ import annotations

import copy
import http.client
import inspect
import io
import json
import os
import socket
import stat
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from macrunner import cli, jobwait
import macrunner.server as server_module
from macrunner.access import load_key_store, load_scoped_keys, write_key_store
from macrunner.installqueue import InstallQueueManager
from macrunner.server import ACCESS_KEY_HEADER, AppContext, make_server
from macrunner.util import AppError

TEAM_A_KEY = "opaque-key-teamA-9f3a7c1d"
TEAM_B_KEY = "opaque-key-teamB-5b2e8d4f"
OPAQUE_SECRET = "opaque-config-value-9f8e7d6c"
JOB_A = "aaaaaaaaaaaaaaaa"
JOB_B = "bbbbbbbbbbbbbbbb"
JOB_LEGACY = "cccccccccccccccc"
LAUNCH_A = "dddddddddddddddd"
LAUNCH_B = "eeeeeeeeeeeeeeee"
UNKNOWN = "ffffffffffffffff"


def wait_until(predicate, timeout: float = 5.0, label: str = "condition") -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError(f"Timed out waiting for {label}.")


def http_request(
    port: int,
    method: str,
    path: str,
    *,
    key: str | None = None,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
    timeout: float = 5.0,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    request_headers = dict(headers or {})
    if key is not None:
        request_headers[ACCESS_KEY_HEADER] = key
    if body is not None:
        request_headers.setdefault("Content-Type", "application/json")
        request_headers.setdefault("Content-Length", str(len(body)))
    conn.request(method, path, body=body, headers=request_headers)
    response = conn.getresponse()
    raw = response.read()
    status = response.status
    response_headers = {name: value for name, value in response.getheaders()}
    response.close()
    conn.close()
    return status, response_headers, raw


def json_request(port: int, method: str, path: str, **kwargs) -> tuple[int, dict]:
    status, _headers, raw = http_request(port, method, path, **kwargs)
    payload = json.loads(raw.decode("utf-8")) if raw else {}
    return status, payload


def open_stream(
    port: int, path: str, key: str, last_event_id: str = ""
) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
    headers = {"Accept": "text/event-stream", ACCESS_KEY_HEADER: key}
    if last_event_id:
        headers["Last-Event-ID"] = last_event_id
    conn.request("GET", path, headers=headers)
    response = conn.getresponse()
    return conn, response


def read_frame(response) -> tuple[str, str, str] | None:
    event = ""
    event_id = ""
    data: list[str] = []
    while True:
        raw = response.readline()
        if not raw:
            return None
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if not line:
            if event or data:
                return event, event_id, "\n".join(data)
            continue
        if line.startswith(":"):
            continue
        field, _, value = line.partition(":")
        if value.startswith(" "):
            value = value[1:]
        if field == "event":
            event = value
        elif field == "id":
            event_id = value
        elif field == "data":
            data.append(value)


def read_event(response, name: str, *, skip: tuple[str, ...] = ("job", "queue")) -> tuple[str, str, str]:
    while True:
        frame = read_frame(response)
        if frame is None:
            raise AssertionError(f"Stream closed before event {name}.")
        event, event_id, data = frame
        if event == name or event not in skip:
            return frame


class FakeLibrary:
    def __init__(self, apps: dict[str, dict]):
        self.apps = apps

    def get_app(self, app_id: str):
        app = self.apps.get(app_id)
        return dict(app) if app else None

    def list_apps(self):
        return [dict(app) for app in self.apps.values()]


class FakeJobStore:
    def __init__(self, kind: str = "install"):
        self.kind = kind
        self.jobs: dict[str, dict] = {}
        self.counter = 0
        self.canceled: list[str] = []
        self.retried: list[str] = []

    def set(self, job: dict) -> None:
        current = copy.deepcopy(job)
        current.setdefault("kind", self.kind)
        self.jobs[str(current["id"])] = current

    def list(self, active_only: bool = False) -> list[dict]:
        items = [copy.deepcopy(job) for job in self.jobs.values()]
        if active_only:
            items = [job for job in items if job.get("status") == "running"]
        return items

    def status(self, job_id: str) -> dict | None:
        job = self.jobs.get(job_id)
        return copy.deepcopy(job) if job is not None else None

    def start(self, app_id: str, *, scope: str = "*") -> dict:
        self.counter += 1
        job_id = f"{self.counter:016x}"
        job = {
            "id": job_id,
            "kind": self.kind,
            "status": "done",
            "scope": scope,
            "app_id": app_id,
            "name": "Demo",
            "steps": ["Launching Demo"],
            "warnings": [],
            "result": {"started_vm": False},
            "started_at": "2026-01-01T00:00:01",
        }
        self.set(job)
        return copy.deepcopy(job)

    def cancel(self, job_id: str) -> bool:
        self.canceled.append(job_id)
        job = self.jobs.get(job_id)
        if job is None:
            return False
        job["status"] = "canceled"
        return True

    def retry(self, job_id: str) -> dict:
        self.retried.append(job_id)
        refreshed = dict(self.jobs[job_id])
        refreshed["status"] = "running"
        self.set(refreshed)
        return copy.deepcopy(refreshed)


class FakeQueue:
    def __init__(self):
        self.items: list[dict] = []
        self.counter = 0
        self.cancel_calls: list[str] = []
        self.retry_calls: list[str] = []
        self.move_calls: list[str] = []
        self.remove_calls: list[str] = []

    def add(self, app_id: str, scope: str = "*") -> dict:
        self.counter += 1
        item = {
            "id": f"{self.counter:016x}",
            "app_id": app_id,
            "app_name": f"App {app_id}",
            "status": "waiting",
            "scope": scope,
            "steps": [],
            "reason": "",
            "message": "",
            "job_id": "",
            "log_id": "",
            "log_export": None,
            "started_at": "2026-01-01T00:00:01",
            "updated_at": "2026-01-01T00:00:01",
        }
        self.items.append(item)
        return item

    def snapshot(self) -> dict:
        return {"items": [copy.deepcopy(item) for item in self.items], "paused": True}

    def cancel(self, item_id: str) -> bool:
        self.cancel_calls.append(item_id)
        return True

    def retry(self, item_id: str) -> dict:
        self.retry_calls.append(item_id)
        return copy.deepcopy(self.items[0])

    def move(self, item_id: str, direction: str) -> dict:
        self.move_calls.append(item_id)
        return self.snapshot()

    def remove(self, item_id: str) -> dict:
        self.remove_calls.append(item_id)
        return self.items[0]

    def start(self) -> None:
        pass

    def close(self) -> None:
        pass

    def stop(self) -> None:
        pass


class ScopeStreamTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self._env = mock.patch.dict(os.environ, {"MACRUNNER_HOME": str(self.data_dir)})
        self._env.start()
        self._write_keys(
            [
                {"key": TEAM_A_KEY, "scope": "team-a"},
                {"key": TEAM_B_KEY, "scope": "team-b"},
            ],
            mode=0o600,
        )
        (self.data_dir / "config.json").write_text(
            json.dumps({"secrets": {"x9": OPAQUE_SECRET}}), encoding="utf-8"
        )
        self.app = AppContext(self.data_dir)
        self.app.library = FakeLibrary(
            {
                "abcdefabcdef": {
                    "id": "abcdefabcdef",
                    "name": "Demo",
                    "bundle_id": "com.example.demo",
                }
            }
        )
        self.real_install_jobs = self.app.install_jobs
        self.real_launch_jobs = self.app.launch_jobs
        self.real_queue = self.app.install_queue
        self.install_jobs = FakeJobStore("install")
        self.launch_jobs = FakeJobStore("launch")
        self.queue = FakeQueue()
        self.app.install_jobs = self.install_jobs
        self.app.launch_jobs = self.launch_jobs
        self.app.install_queue = self.queue
        self.server = make_server(
            "127.0.0.1", 0, app_context=self.app, max_streams=2
        )
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.full_key = self.server.access_key
        self.server_dict = {
            "base": f"http://127.0.0.1:{self.port}/",
            "access_key": self.full_key,
        }
        self._open_connections: list[tuple] = []
        self._extra_servers: list[tuple] = []

    def tearDown(self):
        for conn, response in self._open_connections:
            try:
                response.close()
            except Exception:
                pass
            try:
                conn.close()
            except Exception:
                pass
        for extra, thread in self._extra_servers:
            try:
                extra.shutdown()
                extra.server_close()
            except Exception:
                pass
            thread.join(5)
        try:
            self.app.install_jobs = self.real_install_jobs
            self.app.launch_jobs = self.real_launch_jobs
            self.app.install_queue = self.real_queue
            self.app.close()
        finally:
            try:
                self.server.shutdown()
                self.server.server_close()
            finally:
                self.thread.join(5)
                self._env.stop()
                time.sleep(0.05)
                self._tmp.cleanup()

    def _write_keys(self, entries: list[dict], *, mode: int = 0o600) -> Path:
        path = self.data_dir / "access_keys.json"
        path.write_text(json.dumps({"keys": entries}), encoding="utf-8")
        os.chmod(path, mode)
        return path

    def _stream(self, path: str, key: str, last_event_id: str = ""):
        conn, response = open_stream(self.port, path, key, last_event_id)
        self._open_connections.append((conn, response))
        return conn, response

    def _health(self, key: str | None = None, *, port: int | None = None) -> dict:
        status, payload = json_request(
            port or self.port, "GET", "/api/health", key=key or self.full_key
        )
        self.assertEqual(status, 200)
        return payload

    def _seed_scoped_jobs(self):
        common = {"steps": [], "warnings": [], "started_at": "2026-01-01T00:00:01"}
        self.install_jobs.set({**common, "id": JOB_A, "scope": "team-a", "status": "done", "name": "A"})
        self.install_jobs.set({**common, "id": JOB_B, "scope": "team-b", "status": "done", "name": "B"})
        self.install_jobs.set({**common, "id": JOB_LEGACY, "status": "done", "name": "Legacy"})
        self.launch_jobs.set({**common, "id": LAUNCH_A, "scope": "team-a", "status": "done", "name": "LA"})
        self.launch_jobs.set({**common, "id": LAUNCH_B, "scope": "team-b", "status": "done", "name": "LB"})

    # ---- scoped keys ---------------------------------------------------

    def test_scoped_keys_file_and_legacy_full_key_compatibility(self):
        loaded = load_scoped_keys(self.data_dir)
        self.assertEqual(
            sorted((entry["key"], entry["scope"]) for entry in loaded),
            [(TEAM_A_KEY, "team-a"), (TEAM_B_KEY, "team-b")],
        )
        self._seed_scoped_jobs()

        status, full = json_request(self.port, "GET", "/api/install/jobs", key=self.full_key)
        self.assertEqual(status, 200)
        self.assertEqual({job["id"] for job in full["jobs"]}, {JOB_A, JOB_B, JOB_LEGACY})
        self.assertEqual(self._health(self.full_key)["scope"], "*")

        status, team_a = json_request(self.port, "GET", "/api/install/jobs", key=TEAM_A_KEY)
        self.assertEqual(status, 200)
        self.assertEqual({job["id"] for job in team_a["jobs"]}, {JOB_A})
        self.assertEqual(self._health(TEAM_A_KEY)["scope"], "team-a")

        status, launches = json_request(self.port, "GET", "/api/launch/jobs", key=TEAM_B_KEY)
        self.assertEqual(status, 200)
        self.assertEqual({job["id"] for job in launches["jobs"]}, {LAUNCH_B})

        status, own = json_request(
            self.port, "GET", f"/api/install/jobs/{JOB_A}", key=TEAM_A_KEY
        )
        self.assertEqual(status, 200)
        self.assertEqual(own["job"]["id"], JOB_A)
        for other_id in (JOB_B, JOB_LEGACY, UNKNOWN):
            status, payload = json_request(
                self.port, "GET", f"/api/install/jobs/{other_id}", key=TEAM_A_KEY
            )
            self.assertEqual(status, 404)
            self.assertEqual(payload["error"]["code"], "install_job_not_found")
            self.assertEqual(
                payload["error"]["message"],
                "This install job was not found. It may have expired.",
            )
            self.assertNotIn(other_id, json.dumps(payload))

        for path in (
            f"/api/install/jobs/{JOB_B}/cancel",
            f"/api/install/jobs/{JOB_B}/retry",
        ):
            status, payload = json_request(self.port, "POST", path, key=TEAM_A_KEY)
            self.assertEqual(status, 404)
            self.assertEqual(payload["error"]["code"], "install_job_not_found")
        self.assertEqual(self.install_jobs.canceled, [])
        self.assertEqual(self.install_jobs.retried, [])

        for path in (
            f"/api/launch/jobs/{LAUNCH_B}/cancel",
            f"/api/launch/jobs/{LAUNCH_B}/retry",
        ):
            status, payload = json_request(self.port, "POST", path, key=TEAM_A_KEY)
            self.assertEqual(status, 404)
            self.assertEqual(payload["error"]["code"], "launch_job_not_found")
        self.assertEqual(self.launch_jobs.canceled, [])

    def test_scoped_logs_and_export_boundary(self):
        log_a = self.app.install_logs.start(source_name="Log A", scope="team-a")
        log_b = self.app.install_logs.start(source_name="Log B", scope="team-b")
        log_legacy = self.app.install_logs.start(source_name="Log Legacy")
        self.app.install_logs.append(log_a, "alpha")
        self.app.install_logs.append(log_b, "beta")
        self.app.install_logs.finish(log_a, status="done")
        self.app.install_logs.finish(log_b, status="done")

        status, payload = json_request(self.port, "GET", "/api/install/logs", key=self.full_key)
        self.assertEqual(status, 200)
        self.assertEqual({item["id"] for item in payload["logs"]}, {log_a, log_b, log_legacy})

        status, payload = json_request(self.port, "GET", "/api/install/logs", key=TEAM_A_KEY)
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in payload["logs"]], [log_a])
        body_text = json.dumps(payload)
        self.assertNotIn(log_b, body_text)
        self.assertNotIn(log_legacy, body_text)

        status, payload = json_request(
            self.port, "GET", f"/api/install/logs/{log_a}", key=TEAM_A_KEY
        )
        self.assertEqual(status, 200)
        self.assertIn("alpha", payload["content"])

        for other_log in (log_b, log_legacy, "0123456789abcdef"):
            for suffix in ("", "/export"):
                status, payload = json_request(
                    self.port,
                    "GET",
                    f"/api/install/logs/{other_log}{suffix}",
                    key=TEAM_A_KEY,
                )
                self.assertEqual(status, 404)
                self.assertEqual(payload["error"]["code"], "install_log_not_found")
                self.assertEqual(
                    payload["error"]["message"],
                    "This install log was not found. It may have been removed.",
                )
                self.assertNotIn(other_log, json.dumps(payload))

        status, _headers, raw = http_request(
            self.port, "GET", f"/api/install/logs/{log_a}/export", key=TEAM_A_KEY
        )
        self.assertEqual(status, 200)
        self.assertIn(b"alpha", raw)

    def test_scoped_streams_filter_and_reject_other_scope(self):
        self._seed_scoped_jobs()
        self.launch_jobs.jobs.clear()
        # A running job lets the scoped all=1 stream stay open while other scopes change.
        self.install_jobs.set(
            {
                "id": JOB_A,
                "scope": "team-a",
                "status": "running",
                "steps": ["A"],
                "started_at": "2026-01-01T00:00:01",
            }
        )
        self.install_jobs.set(
            {
                "id": JOB_B,
                "scope": "team-b",
                "status": "running",
                "steps": ["B"],
                "started_at": "2026-01-01T00:00:01",
            }
        )
        self.install_jobs.set(
            {
                "id": JOB_LEGACY,
                "status": "running",
                "steps": ["L"],
                "started_at": "2026-01-01T00:00:01",
            }
        )

        for path in (
            f"/api/jobs/stream?ids={JOB_B}",
            f"/api/jobs/stream?ids={JOB_A},{JOB_B}",
            f"/api/jobs/stream?ids={JOB_LEGACY}",
            f"/api/jobs/stream?ids={JOB_B}&scope=*&key={self.full_key}",
        ):
            status, payload = json_request(self.port, "GET", path, key=TEAM_A_KEY)
            self.assertEqual(status, 404, path)
            self.assertEqual(payload["error"]["code"], "job_not_found")
            self.assertNotIn(JOB_B, json.dumps(payload))
            self.assertNotIn("team-b", json.dumps(payload))

        conn, response = self._stream(
            "/api/jobs/stream?all=1&scope=*",
            TEAM_A_KEY,
            )
        self.assertEqual(response.status, 200)
        event, _eid, data = read_event(response, "job")
        self.assertEqual(event, "job")
        self.assertIn(JOB_A, data)
        self.assertNotIn(JOB_B, data)
        self.assertNotIn(JOB_LEGACY, data)
        # Change the other scope and the legacy job while team-a is watching.
        self.install_jobs.set(
            {
                "id": JOB_B,
                "scope": "team-b",
                "status": "running",
                "steps": ["B2"],
                "started_at": "2026-01-01T00:00:01",
            }
        )
        self.install_jobs.set(
            {
                "id": JOB_LEGACY,
                "status": "running",
                "steps": ["L2"],
                "started_at": "2026-01-01T00:00:01",
            }
        )
        self.install_jobs.set(
            {
                "id": JOB_A,
                "scope": "team-a",
                "status": "done",
                "steps": ["A", "A done"],
                "started_at": "2026-01-01T00:00:01",
            }
        )
        while True:
            frame = read_frame(response)
            if frame is None:
                self.fail("Stream closed before end.")
            event, _eid, data = frame
            if event == "job":
                self.assertIn(JOB_A, data)
                self.assertNotIn(JOB_B, data)
                self.assertNotIn(JOB_LEGACY, data)
            elif event == "end":
                break
        response.close()
        conn.close()

    def test_old_stream_id_cannot_widen_scope_or_kind(self):
        self._seed_scoped_jobs()
        conn, response = self._stream(f"/api/jobs/stream?ids={JOB_A}", self.full_key)
        event_id_a = ""
        while True:
            frame = read_frame(response)
            self.assertIsNotNone(frame)
            event, event_id, _data = frame
            if event == "job":
                event_id_a = event_id
            if event == "end":
                break
        self.assertTrue(event_id_a)
        response.close()
        conn.close()

        queue_a = self.queue.add("app-demo", scope="team-a")
        queue_b = self.queue.add("app-demo", scope="team-b")
        conn, response = self._stream(
            f"/api/queue/stream?ids={queue_a['id']}", self.full_key
        )
        event_id_q = ""
        while not event_id_q:
            frame = read_frame(response)
            self.assertIsNotNone(frame)
            event, event_id, _data = frame
            if event == "queue":
                event_id_q = event_id
        self.assertTrue(event_id_q)
        response.close()
        conn.close()

        before = self._health(self.full_key)["streams"]["refused_reasons"].get(
            "invalid_last_event_id", 0
        )
        for path, key, last_id in (
            (f"/api/jobs/stream?ids={JOB_B}", TEAM_B_KEY, event_id_a),
            (f"/api/jobs/stream?all=1", TEAM_B_KEY, event_id_a),
            (f"/api/jobs/stream?all=1", TEAM_A_KEY, event_id_q),
            (f"/api/jobs/stream?ids={JOB_B}", TEAM_B_KEY, "not-an-event-id"),
            (f"/api/jobs/stream?ids={JOB_B}", TEAM_B_KEY, "000000000001-0011223344556677"),
            (f"/api/queue/stream?ids={queue_b['id']}", TEAM_B_KEY, event_id_a),
            (f"/api/queue/stream?ids={queue_b['id']}", TEAM_B_KEY, event_id_q),
        ):
            status, payload = json_request(
                self.port,
                "GET",
                path,
                key=key,
                headers={"Last-Event-ID": last_id},
            )
            self.assertEqual(status, 400, (path, key, last_id))
            self.assertEqual(payload["error"]["code"], "invalid_last_event_id")
            self.assertNotIn("B", json.dumps(payload))

        # A key can still reconnect with its own scope's anchor.
        conn, response = self._stream(
            f"/api/jobs/stream?ids={JOB_A}", TEAM_A_KEY, event_id_a
        )
        self.assertEqual(response.status, 200)
        frame = read_frame(response)
        self.assertIsNotNone(frame)
        self.assertEqual(frame[0], "end")
        response.close()
        conn.close()
        conn, response = self._stream(
            f"/api/queue/stream?ids={queue_a['id']}", TEAM_A_KEY, event_id_q
        )
        self.assertEqual(response.status, 200)
        response.close()
        conn.close()
        after = self._health(self.full_key)["streams"]["refused_reasons"].get(
            "invalid_last_event_id", 0
        )
        self.assertGreaterEqual(after, before + 7)

    def test_cross_scope_duplicate_queue_is_allowed_and_private(self):
        manager = InstallQueueManager(
            self.data_dir / "queue-scope",
            FakeLibrary(
                {
                    "app-demo": {
                        "id": "app-demo",
                        "name": "Demo",
                        "bundle_name": "Demo.app",
                    }
                }
            ),
            SimpleNamespace(),
            SimpleNamespace(),
        )
        manager.set_paused(True)
        try:
            first = manager.add("app-demo", scope="team-a")
            second = manager.add("app-demo", scope="team-b")
            self.assertNotEqual(first["id"], second["id"])
            self.assertEqual((first["scope"], second["scope"]), ("team-a", "team-b"))
            with self.assertRaises(AppError) as caught:
                manager.add("app-demo", scope="team-a")
            self.assertEqual(caught.exception.code, "already_queued")
            error_data = getattr(caught.exception, "data", None)
            self.assertEqual(error_data["item"]["scope"], "team-a")
            self.assertEqual(error_data["item"]["id"], first["id"])

            for item in manager._items:
                if item["id"] == second["id"]:
                    item["status"] = "canceled"
            retried = manager.retry(second["id"])
            self.assertEqual(retried["status"], "waiting")
            self.assertEqual(retried["scope"], "team-b")

            for item in manager._items:
                if item["id"] == second["id"]:
                    item["status"] = "canceled"
            third = manager.add("app-demo", scope="team-b")
            self.assertEqual(third["scope"], "team-b")
            with self.assertRaises(AppError) as caught_retry:
                manager.retry(second["id"])
            self.assertEqual(caught_retry.exception.code, "already_queued")
            retry_data = getattr(caught_retry.exception, "data", None)
            self.assertEqual(retry_data["item"]["scope"], "team-b")
            self.assertEqual(retry_data["item"]["id"], third["id"])
        finally:
            manager.close()

    def test_scoped_logs_limit_counts_own_logs(self):
        own = self.app.install_logs.start(source_name="Own log", scope="team-a")
        self.app.install_logs.append(own, "own line")
        self.app.install_logs.finish(own, status="done")
        newest_other = ""
        for index in range(25):
            newest_other = self.app.install_logs.start(
                source_name=f"Other {index}", scope="team-b"
            )
            self.app.install_logs.finish(newest_other, status="done")
        status, payload = json_request(
            self.port, "GET", "/api/install/logs?limit=1", key=TEAM_A_KEY
        )
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in payload["logs"]], [own])
        status, payload = json_request(
            self.port, "GET", "/api/install/logs?limit=1", key=self.full_key
        )
        self.assertEqual(status, 200)
        self.assertEqual([item["id"] for item in payload["logs"]], [newest_other])

    def test_crafted_request_cannot_widen_scope(self):
        self._seed_scoped_jobs()
        queue_a = self.queue.add("app-demo", scope="team-a")
        queue_b = self.queue.add("app-demo", scope="team-b")

        status, payload = json_request(
            self.port,
            "POST",
            "/api/install/queue",
            key=TEAM_A_KEY,
            body=json.dumps({"app_id": "app-demo", "scope": "*", "access_scope": "*"}).encode(),
        )
        self.assertEqual(status, 202)
        self.assertEqual(payload["item"]["scope"], "team-a")
        self.assertEqual(self.queue.items[-1]["scope"], "team-a")
        self.assertNotIn(queue_b["id"], json.dumps(payload["items"]))

        for path in (
            "/api/install/jobs?scope=*",
            "/api/install/jobs?scope=team-b",
            "/api/install/jobs?key=" + self.full_key,
        ):
            status, payload = json_request(
                self.port,
                "GET",
                path,
                key=TEAM_A_KEY,
                headers={"X-MacRunner-Scope": "*"},
            )
            self.assertEqual(status, 200, path)
            self.assertEqual({job["id"] for job in payload["jobs"]}, {JOB_A})
            self.assertNotIn(JOB_B, json.dumps(payload))

        status, payload = json_request(
            self.port, "GET", f"/api/install/queue?scope=*", key=TEAM_A_KEY
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            {item["id"] for item in payload["items"]},
            {queue_a["id"], self.queue.items[-1]["id"]},
        )
        self.assertNotIn(queue_b["id"], json.dumps(payload))

        for path in (
            f"/api/install/queue/{queue_b['id']}/cancel",
            f"/api/install/queue/{queue_b['id']}/retry",
            f"/api/install/queue/{queue_b['id']}/move",
            f"/api/install/queue/{queue_b['id']}",
        ):
            method = "DELETE" if path.endswith(queue_b["id"]) else "POST"
            body = json.dumps({"direction": "up"}).encode() if path.endswith("/move") else None
            status, payload = json_request(
                self.port, method, path, key=TEAM_A_KEY, body=body
            )
            self.assertEqual(status, 404, path)
            self.assertEqual(payload["error"]["code"], "queue_item_not_found")
            self.assertEqual(
                payload["error"]["message"],
                "This queue item was not found. It may have been removed.",
            )
        self.assertEqual(self.queue.cancel_calls, [])
        self.assertEqual(self.queue.retry_calls, [])
        self.assertEqual(self.queue.move_calls, [])
        self.assertEqual(self.queue.remove_calls, [])

        for method, path in (
            ("GET", "/api/settings"),
            ("GET", "/api/overview"),
            ("GET", "/api/runtime/status"),
            ("POST", "/api/install/jobs/cancel-all"),
        ):
            status, payload = json_request(self.port, method, path, key=TEAM_A_KEY)
            self.assertEqual(status, 403, path)
            self.assertEqual(payload["error"]["code"], "access_denied")
            self.assertEqual(
                payload["error"]["message"],
                "This access key is not allowed to use this resource.",
            )

        # The query key works only for browser bootstrap, and that cookie keeps the key's scope.
        status, payload = json_request(
            self.port, "GET", f"/api/install/jobs?key={self.full_key}"
        )
        self.assertEqual(status, 401)
        self.assertEqual(payload["error"]["code"], "access_key_required")

        status, headers, _raw = http_request(
            self.port, "GET", f"/?key={TEAM_A_KEY}"
        )
        self.assertEqual(status, 303)
        cookie = headers.get("Set-Cookie", "").split(";", 1)[0]
        self.assertTrue(cookie.startswith("macrunner_access="))
        status, payload = json_request(
            self.port,
            "GET",
            "/api/install/jobs",
            headers={"Cookie": cookie},
        )
        self.assertEqual(status, 200)
        self.assertEqual({job["id"] for job in payload["jobs"]}, {JOB_A})

    # ---- queue stream --------------------------------------------------

    def test_queue_stream_reconnect_and_scope_filter(self):
        item = self.queue.add("app-demo", scope="team-a")
        item["status"] = "running"
        item["steps"] = ["one"]
        conn, response = self._stream(
            f"/api/queue/stream?ids={item['id']}", TEAM_A_KEY
        )
        self.assertEqual(response.status, 200)
        event, first_id, data = read_event(response, "queue")
        self.assertEqual(event, "queue")
        self.assertEqual(json.loads(data)["status"], "running")
        self.assertTrue(first_id)

        item["steps"] = ["one", "two"]
        event, second_id, data = read_event(response, "queue")
        self.assertEqual(event, "queue")
        self.assertIn("two", data)
        self.assertNotEqual(first_id, second_id)
        response.close()
        conn.close()

        item["steps"] = ["one", "two", "three"]
        item["status"] = "done"
        conn, response = self._stream(
            f"/api/queue/stream?ids={item['id']}",
            TEAM_A_KEY,
            last_event_id=second_id,
        )
        self.assertEqual(response.status, 200)
        event, replay_id, data = read_event(response, "queue")
        self.assertEqual(event, "queue")
        self.assertNotEqual(replay_id, second_id)
        self.assertEqual(json.loads(data)["status"], "done")
        self.assertIn("three", data)
        event, _eid, _data = read_event(response, "end")
        self.assertEqual(event, "end")
        response.close()
        conn.close()

        # A queue stream watches only its scope, and all=1 hides another scope.
        other = self.queue.add("app-demo", scope="team-b")
        status, payload = json_request(
            self.port,
            "GET",
            f"/api/queue/stream?ids={other['id']}",
            key=TEAM_A_KEY,
        )
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"]["code"], "queue_item_not_found")
        for path in (
            f"/api/queue/stream?ids={item['id']}",
            f"/api/queue/stream?ids={item['id']}&scope=*",
        ):
            status, payload = json_request(self.port, "GET", path, key=TEAM_B_KEY)
            self.assertEqual(status, 404)
            self.assertEqual(payload["error"]["code"], "queue_item_not_found")

    def test_queue_stream_and_snapshot_redact_opaque_secrets(self):
        secret_text = f"token {OPAQUE_SECRET} key {TEAM_A_KEY}"
        self.install_jobs.set(
            {
                "id": JOB_A,
                "scope": "team-a",
                "status": "done",
                "name": "A",
                "message": secret_text,
                "steps": [secret_text],
                "started_at": "2026-01-01T00:00:01",
            }
        )
        item = self.queue.add("app-demo", scope="team-a")
        item["status"] = "done"
        item["app_name"] = f"Install {OPAQUE_SECRET}"
        item["reason"] = secret_text
        item["steps"] = [secret_text]

        conn, response = self._stream(f"/api/jobs/stream?ids={JOB_A}", TEAM_A_KEY)
        raw = b""
        while True:
            frame_raw = response.readline()
            if not frame_raw:
                break
            raw += frame_raw
            if b"event: end" in raw:
                break
        response.close()
        conn.close()
        self.assertNotIn(OPAQUE_SECRET.encode(), raw)
        self.assertNotIn(TEAM_A_KEY.encode(), raw)
        self.assertIn(b"***", raw)

        conn, response = self._stream(
            f"/api/queue/stream?ids={item['id']}", TEAM_A_KEY
        )
        queue_raw = b""
        while True:
            frame_raw = response.readline()
            if not frame_raw:
                break
            queue_raw += frame_raw
            if b"event: end" in queue_raw:
                break
        response.close()
        conn.close()
        self.assertNotIn(OPAQUE_SECRET.encode(), queue_raw)
        self.assertNotIn(TEAM_A_KEY.encode(), queue_raw)
        self.assertIn(b"***", queue_raw)

        status, _headers, snapshot_raw = http_request(
            self.port, "GET", "/api/install/queue", key=TEAM_A_KEY
        )
        self.assertEqual(status, 200)
        self.assertNotIn(OPAQUE_SECRET.encode(), snapshot_raw)
        self.assertNotIn(TEAM_A_KEY.encode(), snapshot_raw)

        status, _headers, health_raw = http_request(
            self.port, "GET", "/api/health", key=TEAM_A_KEY
        )
        self.assertEqual(status, 200)
        self.assertNotIn(OPAQUE_SECRET.encode(), health_raw)
        self.assertNotIn(TEAM_A_KEY.encode(), health_raw)

        with mock.patch.dict(os.environ, {"MACRUNNER_HOME": str(self.data_dir)}):
            config, secrets = cli._redaction_material()
        self.assertEqual(config["secrets"]["x9"], OPAQUE_SECRET)
        self.assertIn(TEAM_A_KEY, secrets)

    # ---- stream metrics and slow reader --------------------------------

    def test_stream_metrics_health_and_refusals(self):
        self.install_jobs.set(
            {
                "id": JOB_A,
                "scope": "team-a",
                "status": "running",
                "steps": ["one"],
                "started_at": "2026-01-01T00:00:01",
            }
        )
        conn1, response1 = self._stream(f"/api/jobs/stream?ids={JOB_A}", TEAM_A_KEY)
        self.assertEqual(response1.status, 200)
        read_event(response1, "job")
        wait_until(lambda: self._health()["streams"]["active"] >= 1, label="first active stream")
        metrics = self._health()["streams"]
        self.assertEqual(metrics["max_concurrent"], 2)
        self.assertGreaterEqual(metrics["opened_total"], 1)
        active_entries = [entry for entry in metrics["streams"] if entry["active"]]
        self.assertEqual(len(active_entries), metrics["active"])
        self.assertTrue(any(entry["kind"] == "job" and entry["wait_seconds"] >= 0 for entry in active_entries))

        conn2, response2 = self._stream(f"/api/jobs/stream?ids={JOB_A}", self.full_key)
        self.assertEqual(response2.status, 200)
        read_event(response2, "job")
        wait_until(lambda: self._health()["streams"]["active"] == 2, label="two active streams")

        status, payload = json_request(
            self.port, "GET", f"/api/jobs/stream?ids={JOB_A}", key=TEAM_A_KEY
        )
        self.assertEqual(status, 429)
        self.assertEqual(payload["error"]["code"], "too_many_streams")
        metrics = self._health()["streams"]
        self.assertGreaterEqual(metrics["refused_reasons"].get("too_many_streams", 0), 1)
        self.assertGreaterEqual(metrics["refused_total"], 1)
        self.assertEqual(metrics["active"], 2)

        # Both streams finish with reason done when the job ends.
        self.install_jobs.set(
            {
                "id": JOB_A,
                "scope": "team-a",
                "status": "done",
                "steps": ["one", "done"],
                "started_at": "2026-01-01T00:00:01",
            }
        )
        for response in (response1, response2):
            while True:
                event, _eid, _data = read_event(response, "end", skip=("job",))
                if event == "end":
                    break
        response1.close()
        conn1.close()
        response2.close()
        conn2.close()
        wait_until(lambda: self._health()["streams"]["active"] == 0, label="closed streams")
        metrics = self._health()["streams"]
        closed = [entry for entry in metrics["streams"] if not entry["active"]]
        self.assertTrue(any(entry["kind"] == "job" and entry["reason"] == "done" for entry in closed))
        self.assertTrue(all(isinstance(entry["wait_seconds"], (int, float)) for entry in closed))
        self.assertGreaterEqual(metrics["closed_total"], 2)

        before = self._health()["streams"]["refused_reasons"].copy()
        status, payload = json_request(
            self.port,
            "GET",
            f"/api/jobs/stream?ids={JOB_A}",
            key=TEAM_A_KEY,
            headers={"Last-Event-ID": "bad"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"]["code"], "invalid_last_event_id")
        status, payload = json_request(
            self.port, "GET", f"/api/jobs/stream?ids={UNKNOWN}", key=TEAM_A_KEY
        )
        self.assertEqual(status, 404)
        queue_unknown = "0123456789abcdef"
        status, payload = json_request(
            self.port,
            "GET",
            f"/api/queue/stream?ids={queue_unknown}",
            key=TEAM_A_KEY,
        )
        self.assertEqual(status, 404)
        after = self._health()["streams"]["refused_reasons"]
        self.assertGreater(after.get("invalid_last_event_id", 0), before.get("invalid_last_event_id", 0))
        self.assertGreater(after.get("job_not_found", 0), before.get("job_not_found", 0))
        self.assertGreater(
            after.get("queue_item_not_found", 0), before.get("queue_item_not_found", 0)
        )

        scoped_health = self._health(TEAM_A_KEY)
        self.assertEqual(scoped_health["scope"], "team-a")
        self.assertIn("streams", scoped_health)

    def test_stream_metrics_counts_all_refused_reasons(self):
        before = self._health()["streams"]
        cases = [
            ("GET", "/api/jobs/stream?ids=" + JOB_A, None, None, 401, "access_key_required"),
            ("GET", "/api/jobs/stream?ids=" + JOB_A, "wrong-key", None, 401, "access_key_required"),
            (
                "GET",
                "/api/jobs/stream?ids=" + JOB_A,
                self.full_key,
                {"Origin": "http://evil.test"},
                403,
                "cross_origin_blocked",
            ),
            ("GET", "/api/jobs/stream", self.full_key, None, 400, "bad_request"),
            (
                "GET",
                f"/api/jobs/stream?all=1&ids={JOB_A}",
                self.full_key,
                None,
                400,
                "bad_request",
            ),
            ("POST", "/api/jobs/stream", self.full_key, None, 405, "method_not_allowed"),
            (
                "POST",
                "/api/jobs/stream",
                TEAM_A_KEY,
                None,
                403,
                "access_denied",
            ),
            (
                "GET",
                "/api/jobs/stream?ids=" + UNKNOWN,
                TEAM_A_KEY,
                None,
                404,
                "job_not_found",
            ),
            (
                "GET",
                "/api/queue/stream?ids=0123456789abcdef",
                TEAM_A_KEY,
                None,
                404,
                "queue_item_not_found",
            ),
        ]
        expected: dict[str, int] = {}
        for method, path, key, headers, status_code, reason in cases:
            status, _payload = json_request(
                self.port, method, path, key=key, headers=headers
            )
            self.assertEqual(status, status_code, (method, path, reason))
            expected[reason] = expected.get(reason, 0) + 1
        after = self._health()["streams"]
        for reason, count in expected.items():
            self.assertGreaterEqual(
                after["refused_reasons"].get(reason, 0),
                before["refused_reasons"].get(reason, 0) + count,
                reason,
            )
        self.assertGreaterEqual(
            after["refused_total"], before["refused_total"] + len(cases)
        )

    def test_slow_reader_times_out_and_releases_slot(self):
        huge = "x" * 200000
        self.install_jobs.set(
            {
                "id": JOB_LEGACY,
                "status": "running",
                "steps": ["one"],
                "message": huge,
                "started_at": "2026-01-01T00:00:01",
            }
        )
        extra = make_server(
            "127.0.0.1", 0, app_context=self.app, max_streams=1
        )
        extra_port = extra.server_address[1]
        extra_thread = threading.Thread(target=extra.serve_forever, daemon=True)
        extra_thread.start()
        self._extra_servers.append((extra, extra_thread))
        extra_key = extra.access_key
        fd_root = "/proc/self/fd"
        fd_before = len(os.listdir(fd_root)) if os.path.isdir(fd_root) else None

        with mock.patch.object(server_module, "JOB_STREAM_WRITE_TIMEOUT_SECONDS", 0.5), \
             mock.patch.object(server_module, "JOB_STREAM_POLL_SECONDS", 0.02):
            raw_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            raw_sock.settimeout(5.0)
            raw_sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
            raw_sock.connect(("127.0.0.1", extra_port))
            try:
                request = (
                    f"GET /api/jobs/stream?ids={JOB_LEGACY} HTTP/1.1\r\n"
                    f"Host: 127.0.0.1:{extra_port}\r\n"
                    f"{ACCESS_KEY_HEADER}: {extra_key}\r\n"
                    "Accept: text/event-stream\r\n"
                    "Connection: close\r\n\r\n"
                )
                raw_sock.sendall(request.encode("utf-8"))
                wait_until(
                    lambda: self._health(extra_key, port=extra_port)["streams"]["active"] == 1,
                    label="slow stream active",
                )
                status, payload = json_request(
                    extra_port,
                    "GET",
                    f"/api/jobs/stream?ids={JOB_LEGACY}",
                    key=extra_key,
                )
                self.assertEqual(status, 429)
                self.assertEqual(payload["error"]["code"], "too_many_streams")
                wait_until(
                    lambda: (
                        self._health(extra_key, port=extra_port)["streams"]["active"] == 0
                        and any(
                            entry["reason"] == "slow_reader"
                            for entry in self._health(extra_key, port=extra_port)["streams"]["streams"]
                        )
                    ),
                    timeout=6.0,
                    label="slow reader timeout",
                )
                metrics = self._health(extra_key, port=extra_port)["streams"]
                self.assertTrue(
                    any(entry["reason"] == "slow_reader" for entry in metrics["streams"])
                )
            finally:
                raw_sock.close()

            self.install_jobs.set(
                {
                    "id": JOB_LEGACY,
                    "status": "done",
                    "steps": ["one", "done"],
                    "started_at": "2026-01-01T00:00:01",
                }
            )
            conn, response = self._stream_extra(extra_port, f"/api/jobs/stream?ids={JOB_LEGACY}", extra_key)
            self.assertEqual(response.status, 200)
            frame = read_event(response, "job")
            self.assertIn("done", frame[2])
            response.close()
            conn.close()
            wait_until(
                lambda: self._health(extra_key, port=extra_port)["streams"]["active"] == 0,
                label="slot released after slow reader",
            )

        if fd_before is not None:
            wait_until(
                lambda: len(os.listdir(fd_root)) <= fd_before,
                timeout=3.0,
                label="file descriptor release",
            )

    def _stream_extra(self, port: int, path: str, key: str):
        conn, response = open_stream(port, path, key)
        self._open_connections.append((conn, response))
        return conn, response

    # ---- wait consolidation parity -------------------------------------

    def test_install_wait_stream_and_poll_parity(self):
        self.install_jobs.set(
            {
                "id": JOB_A,
                "scope": "team-a",
                "status": "done",
                "name": "A",
                "steps": ["Step one", "Step two"],
                "warnings": [],
                "started_at": "2026-01-01T00:00:01",
            }
        )
        err_stream = io.StringIO()
        with redirect_stderr(err_stream):
            via_stream = cli._wait_install_job(self.server_dict, JOB_A, stream=True)
        err_poll = io.StringIO()
        with mock.patch(
            "macrunner.cli._open_job_event_stream",
            side_effect=jobwait.StreamUnavailable,
        ), redirect_stderr(err_poll):
            via_poll = cli._wait_install_job(self.server_dict, JOB_A, stream=True)
        self.assertEqual(via_stream, via_poll)
        self.assertEqual(err_stream.getvalue(), err_poll.getvalue())
        self.assertIn("Step one", err_stream.getvalue())

    def test_launch_wait_stream_and_poll_parity(self):
        args = SimpleNamespace(app="demo")
        with mock.patch(
            "macrunner.cli._resolve_server_app",
            return_value={"id": "abcdefabcdef", "name": "Demo"},
        ):
            out_stream = io.StringIO()
            with redirect_stdout(out_stream):
                code_stream = cli._launch_via_server(self.server_dict, args)
            out_poll = io.StringIO()
            with mock.patch(
                "macrunner.cli._resolve_server_app",
                return_value={"id": "abcdefabcdef", "name": "Demo"},
            ), mock.patch(
                "macrunner.cli._open_job_event_stream",
                side_effect=jobwait.StreamUnavailable,
            ), redirect_stdout(out_poll):
                code_poll = cli._launch_via_server(self.server_dict, args)
        self.assertEqual(code_stream, 0)
        self.assertEqual(code_poll, 0)
        self.assertEqual(out_stream.getvalue(), out_poll.getvalue())
        self.assertIn("Launch request accepted for Demo.", out_stream.getvalue())
        self.assertTrue(
            any(scope == "*" for _app_id, scope in self._all_launch_scopes())
        )

    def _all_launch_scopes(self):
        return [
            (job.get("app_id"), job.get("scope"))
            for job in self.launch_jobs.list()
        ]

    def test_queue_wait_stream_and_poll_parity(self):
        item = self.queue.add("app-demo", scope="team-a")
        item["status"] = "done"
        item["app_name"] = "Demo App"
        item["steps"] = ["Step one", "Step two"]
        item["job_id"] = ""
        item["log_id"] = ""
        item["log_export"] = None
        out_stream = io.StringIO()
        err_stream = io.StringIO()
        with redirect_stdout(out_stream), redirect_stderr(err_stream):
            code_stream = cli._queue_wait_via_server(
                self.server_dict, item["id"], timeout=None, json_out=False
            )
        out_poll = io.StringIO()
        err_poll = io.StringIO()
        with mock.patch(
            "macrunner.cli._open_queue_event_stream",
            side_effect=jobwait.StreamUnavailable,
        ), redirect_stdout(out_poll), redirect_stderr(err_poll):
            code_poll = cli._queue_wait_via_server(
                self.server_dict, item["id"], timeout=None, json_out=False
            )
        self.assertEqual(code_stream, code_poll)
        self.assertEqual(out_stream.getvalue(), out_poll.getvalue())
        self.assertEqual(err_stream.getvalue(), err_poll.getvalue())
        self.assertIn(f"Queue item {item['id']} done: Demo App", out_stream.getvalue())
        self.assertIn("Step one", err_stream.getvalue())

    # ---- key management, roles, shared stream runner, audit -----------

    def _run_access_cli(self, args: list[str]):
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(["access", *args])
        text = out.getvalue()
        payload = json.loads(text) if text.strip() and text.lstrip().startswith("{") else None
        return code, payload, text, err.getvalue()

    def test_key_management_cli_live_reload_rotate_revoke(self):
        code, listed, text, _err = self._run_access_cli(["list", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(len(listed["keys"]), 2)
        self.assertEqual({entry["scope"] for entry in listed["keys"]}, {"team-a", "team-b"})
        self.assertTrue(all(entry["role"] == "operator" for entry in listed["keys"]))
        self.assertTrue(all(entry["id"] for entry in listed["keys"]))
        self.assertNotIn(TEAM_A_KEY, text)
        self.assertNotIn(TEAM_B_KEY, text)

        code, added, text, _err = self._run_access_cli(
            ["add", "--scope", "team-c", "--role", "read-only", "--json"]
        )
        self.assertEqual(code, 0)
        entry = added["key"]
        new_key = entry["key"]
        new_id = entry["id"]
        self.assertNotEqual(new_key, TEAM_A_KEY)
        self.assertEqual((entry["scope"], entry["role"]), ("team-c", "read-only"))
        key_path = self.data_dir / "access_keys.json"
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(key_path.stat().st_mode) & 0o077, 0)
        self.assertIn("team-c", [item["scope"] for item in load_key_store(self.data_dir)])

        code, listed, text, _err = self._run_access_cli(["list", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(len(listed["keys"]), 3)
        self.assertNotIn(new_key, text)

        # Live reload for new key on the running server; read-only role is enforced.
        status, health = json_request(self.port, "GET", "/api/health", key=new_key)
        self.assertEqual(status, 200)
        self.assertEqual((health["scope"], health["role"]), ("team-c", "read-only"))
        self.assertTrue(health["read_only"])
        status, payload = json_request(
            self.port,
            "POST",
            "/api/install/queue",
            key=new_key,
            body=json.dumps({"app_id": "app-demo"}).encode(),
        )
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"]["code"], "access_denied")

        # Rotation keeps the id and scope, changes the secret, and reloads live.
        code, rotated, _text, _err = self._run_access_cli(
            ["rotate", new_id, "--role", "operator", "--json"]
        )
        self.assertEqual(code, 0)
        rotated_entry = rotated["key"]
        rotated_key = rotated_entry["key"]
        self.assertNotEqual(rotated_key, new_key)
        self.assertEqual(rotated_entry["id"], new_id)
        self.assertEqual((rotated_entry["scope"], rotated_entry["role"]), ("team-c", "operator"))
        status, _payload = json_request(self.port, "GET", "/api/health", key=new_key)
        self.assertEqual(status, 401)
        status, health = json_request(self.port, "GET", "/api/health", key=rotated_key)
        self.assertEqual(status, 200)
        self.assertEqual((health["scope"], health["role"]), ("team-c", "operator"))

        # Revoke by unique scope; old key stops at once and owner key still works.
        code, revoked, _text, _err = self._run_access_cli(["revoke", "team-c", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(revoked["revoked"]["id"], new_id)
        status, _payload = json_request(self.port, "GET", "/api/health", key=rotated_key)
        self.assertEqual(status, 401)
        status, health = json_request(self.port, "GET", "/api/health", key=self.full_key)
        self.assertEqual(status, 200)
        self.assertEqual((health["scope"], health["role"]), ("*", "owner"))

    def test_key_file_permissions_and_bad_file_fail_closed(self):
        self.assertEqual(self._health(TEAM_A_KEY)["scope"], "team-a")
        path = self.data_dir / "access_keys.json"
        if os.name == "posix":
            self._write_keys(
                [
                    {"key": TEAM_A_KEY, "scope": "team-a"},
                    {"key": TEAM_B_KEY, "scope": "team-b"},
                ],
                mode=0o644,
            )
            status, payload = json_request(self.port, "GET", "/api/health", key=TEAM_A_KEY)
            self.assertEqual(status, 401)
            self.assertEqual(payload["error"]["code"], "access_key_required")
            status, health = json_request(self.port, "GET", "/api/health", key=self.full_key)
            self.assertEqual(status, 200)
            self.assertEqual((health["scope"], health["role"]), ("*", "owner"))

            # A safe permission fix reloads the key without a restart.
            os.chmod(path, 0o600)
            self.assertEqual(self._health(TEAM_A_KEY)["scope"], "team-a")

        path.write_text("{not valid json", encoding="utf-8")
        os.chmod(path, 0o600)
        status, _payload = json_request(self.port, "GET", "/api/health", key=TEAM_A_KEY)
        self.assertEqual(status, 401)
        self.assertEqual(self._health(self.full_key)["scope"], "*")

        # One bad entry rejects the whole file, not just that entry.
        self._write_keys(
            [
                {"key": TEAM_A_KEY, "scope": "team-a"},
                {"key": "bad-scope-key", "scope": "*"},
            ],
            mode=0o600,
        )
        status, _payload = json_request(self.port, "GET", "/api/health", key=TEAM_A_KEY)
        self.assertEqual(status, 401)
        self.assertEqual(self._health(self.full_key)["scope"], "*")

        code, _payload, text, err = self._run_access_cli(["list"])
        self.assertEqual(code, 1)
        self.assertIn("Error:", err)
        self.assertNotIn(TEAM_A_KEY, text + err)

        if os.name == "posix":
            self._write_keys(
                [{"key": TEAM_A_KEY, "scope": "team-a"}],
                mode=0o644,
            )
            code, _payload, text, err = self._run_access_cli(["list"])
            self.assertEqual(code, 1)
            self.assertIn("permissions", err)
            self.assertNotIn(TEAM_A_KEY, text + err)

    def test_open_stream_stops_on_revoke_rotate_and_bad_key_file(self):
        self.install_jobs.set(
            {
                "id": JOB_A,
                "scope": "team-a",
                "status": "running",
                "steps": ["one"],
                "started_at": "2026-01-01T00:00:01",
            }
        )
        conn, response = self._stream(f"/api/jobs/stream?all=1", TEAM_A_KEY)
        self.assertEqual(response.status, 200)
        read_event(response, "job")
        wait_until(lambda: self._health()["streams"]["active"] == 1, label="open team-a stream")

        code, _revoked, _text, _err = self._run_access_cli(["revoke", "team-a", "--json"])
        self.assertEqual(code, 0)
        frame = read_frame(response)
        self.assertIsNotNone(frame)
        self.assertEqual(frame[0], "closed")
        self.assertEqual(json.loads(frame[2])["reason"], "key_revoked")
        self.assertIsNone(read_frame(response))
        response.close()
        conn.close()
        wait_until(lambda: self._health()["streams"]["active"] == 0, label="revoked stream closed")
        closed = self._health(self.full_key)["streams"]["streams"]
        self.assertTrue(any(row["reason"] == "key_revoked" for row in closed if not row["active"]))
        status, _payload = json_request(self.port, "GET", "/api/health", key=TEAM_A_KEY)
        self.assertEqual(status, 401)

        # Rotation also ends an open stream using the old key.
        self.install_jobs.set(
            {
                "id": JOB_B,
                "scope": "team-b",
                "status": "running",
                "steps": ["b"],
                "started_at": "2026-01-01T00:00:01",
            }
        )
        conn, response = self._stream(f"/api/jobs/stream?all=1", TEAM_B_KEY)
        self.assertEqual(response.status, 200)
        read_event(response, "job")
        wait_until(lambda: self._health()["streams"]["active"] == 1, label="open team-b stream")
        code, rotated, _text, _err = self._run_access_cli(["rotate", "team-b", "--json"])
        self.assertEqual(code, 0)
        rotated_key = rotated["key"]["key"]
        frame = read_frame(response)
        self.assertIsNotNone(frame)
        self.assertEqual(frame[0], "closed")
        self.assertEqual(json.loads(frame[2])["reason"], "key_revoked")
        self.assertIsNone(read_frame(response))
        response.close()
        conn.close()
        status, _payload = json_request(self.port, "GET", "/api/health", key=TEAM_B_KEY)
        self.assertEqual(status, 401)
        self.assertEqual(self._health(rotated_key)["scope"], "team-b")

        # Changing the same key's role ends its open stream with key_changed.
        conn, response = self._stream(f"/api/jobs/stream?all=1", rotated_key)
        self.assertEqual(response.status, 200)
        read_event(response, "job")
        wait_until(lambda: self._health()["streams"]["active"] == 1, label="open changed-role stream")
        entries = load_key_store(self.data_dir)
        for entry in entries:
            if entry["key"] == rotated_key:
                entry["role"] = "read-only"
        write_key_store(self.data_dir, entries)
        frame = read_frame(response)
        self.assertIsNotNone(frame)
        self.assertEqual(frame[0], "closed")
        self.assertEqual(json.loads(frame[2])["reason"], "key_changed")
        self.assertIsNone(read_frame(response))
        response.close()
        conn.close()
        status, health = json_request(self.port, "GET", "/api/health", key=rotated_key)
        self.assertEqual(status, 200)
        self.assertEqual((health["scope"], health["role"]), ("team-b", "read-only"))

        # A bad key file also closes its open stream.
        code, added, _text, _err = self._run_access_cli(
            ["add", "--scope", "team-c", "--role", "operator", "--json"]
        )
        self.assertEqual(code, 0)
        key_c = added["key"]["key"]
        job_c = "1111111111111111"
        self.install_jobs.set(
            {
                "id": job_c,
                "scope": "team-c",
                "status": "running",
                "steps": ["c"],
                "started_at": "2026-01-01T00:00:01",
            }
        )
        conn, response = self._stream(f"/api/jobs/stream?all=1", key_c)
        self.assertEqual(response.status, 200)
        read_event(response, "job")
        wait_until(lambda: self._health()["streams"]["active"] == 1, label="open team-c stream")
        key_path = self.data_dir / "access_keys.json"
        key_path.write_text("{not valid json", encoding="utf-8")
        os.chmod(key_path, 0o600)
        frame = read_frame(response)
        self.assertIsNotNone(frame)
        self.assertEqual(frame[0], "closed")
        self.assertEqual(json.loads(frame[2])["reason"], "key_revoked")
        response.close()
        conn.close()
        status, _payload = json_request(self.port, "GET", "/api/health", key=key_c)
        self.assertEqual(status, 401)
        self.assertEqual(self._health(self.full_key)["scope"], "*")

    def test_read_only_role_cannot_start_cancel_or_retry(self):
        code, added, _text, _err = self._run_access_cli(
            ["add", "--scope", "team-a", "--role", "read-only", "--json"]
        )
        self.assertEqual(code, 0)
        read_only_key = added["key"]["key"]
        self.install_jobs.set(
            {"id": JOB_A, "scope": "team-a", "status": "running", "name": "A", "started_at": "2026-01-01T00:00:01"}
        )
        self.install_jobs.set(
            {"id": JOB_B, "scope": "team-b", "status": "done", "name": "B", "started_at": "2026-01-01T00:00:01"}
        )
        self.launch_jobs.set(
            {"id": LAUNCH_A, "scope": "team-a", "status": "running", "name": "LA", "started_at": "2026-01-01T00:00:01"}
        )
        queue_item = self.queue.add("app-demo", scope="team-a")
        queue_item["status"] = "running"

        for path in (
            "/api/health",
            "/api/apps",
            "/api/install/jobs",
            f"/api/install/jobs/{JOB_A}",
            "/api/launch/jobs",
            "/api/install/queue",
            "/api/install/logs",
        ):
            status, _headers, _raw = http_request(self.port, "GET", path, key=read_only_key)
            self.assertEqual(status, 200, path)

        mutations = (
            ("POST", "/api/apps/abcdefabcdef/launch", {"background": True}),
            ("POST", f"/api/install/jobs/{JOB_A}/cancel", {}),
            ("POST", f"/api/install/jobs/{JOB_A}/retry", {}),
            ("POST", f"/api/launch/jobs/{LAUNCH_A}/cancel", {}),
            ("POST", f"/api/launch/jobs/{LAUNCH_A}/retry", {}),
            ("POST", "/api/install/queue", {"app_id": "app-demo"}),
            ("POST", f"/api/install/queue/{queue_item['id']}/cancel", {}),
            ("POST", f"/api/install/queue/{queue_item['id']}/retry", {}),
            ("POST", f"/api/install/queue/{queue_item['id']}/move", {"direction": "up"}),
            ("DELETE", f"/api/install/queue/{queue_item['id']}", None),
        )
        for method, path, body in mutations:
            status, payload = json_request(
                self.port,
                method,
                path,
                key=read_only_key,
                body=json.dumps(body).encode() if body is not None else None,
            )
            self.assertEqual(status, 403, (method, path))
            self.assertEqual(payload["error"]["code"], "access_denied", (method, path))
        for key in (read_only_key, TEAM_A_KEY):
            status, payload = json_request(self.port, "GET", "/ws/vnc", key=key)
            self.assertEqual(status, 403)
            self.assertEqual(payload["error"]["code"], "access_denied")
        self.assertEqual(self.install_jobs.canceled, [])
        self.assertEqual(self.install_jobs.retried, [])
        self.assertEqual(self.launch_jobs.canceled, [])
        self.assertEqual(self.launch_jobs.retried, [])
        self.assertEqual(self.queue.cancel_calls, [])
        self.assertEqual(self.queue.retry_calls, [])
        self.assertEqual(self.queue.move_calls, [])
        self.assertEqual(self.queue.remove_calls, [])
        self.assertEqual(self.queue.counter, 1)
        self.assertEqual(self.launch_jobs.jobs[LAUNCH_A]["status"], "running")

        # Operator can queue in the same scope; read-only can still read a stream.
        status, payload = json_request(
            self.port,
            "POST",
            "/api/install/queue",
            key=TEAM_A_KEY,
            body=json.dumps({"app_id": "app-demo"}).encode(),
        )
        self.assertEqual(status, 202)
        self.assertEqual(payload["item"]["scope"], "team-a")
        self.install_jobs.set(
            {"id": JOB_A, "scope": "team-a", "status": "done", "name": "A", "started_at": "2026-01-01T00:00:01"}
        )
        conn, response = self._stream(f"/api/jobs/stream?ids={JOB_A}", read_only_key)
        self.assertEqual(response.status, 200)
        event, _eid, _data = read_event(response, "end", skip=("job",))
        self.assertEqual(event, "end")
        response.close()
        conn.close()

        # Static UI wiring: scoped boot checks role, hides admin navigation,
        # renders the scoped workspace, and gates action buttons with canWrite.
        static_root = Path(__file__).resolve().parents[1] / "macrunner" / "static"
        js = (static_root / "app.js").read_text(encoding="utf-8")
        html = (static_root / "index.html").read_text(encoding="utf-8")
        self.assertIn('data-route-link="workspace"', html)
        self.assertIn('api("/api/health")', js)
        self.assertIn("function bootScoped", js)
        self.assertIn("function scopedWorkspaceHtml", js)
        self.assertIn("function scopedCanWrite", js)
        self.assertIn('state.access?.role === "operator"', js)
        self.assertIn("scoped-access", js)

    def test_shared_stream_runner_counts_and_single_runner(self):
        self.install_jobs.set(
            {"id": JOB_A, "scope": "team-a", "status": "running", "name": "A", "started_at": "2026-01-01T00:00:01"}
        )
        self.launch_jobs.set(
            {"id": LAUNCH_A, "scope": "team-a", "status": "running", "name": "LA", "started_at": "2026-01-01T00:00:01"}
        )
        self.install_jobs.set(
            {"id": JOB_B, "scope": "team-b", "status": "running", "name": "B", "started_at": "2026-01-01T00:00:01"}
        )
        conn, response = self._stream("/api/jobs/stream?all=1", TEAM_A_KEY)
        self.assertEqual(response.status, 200)
        read_event(response, "job")
        read_event(response, "job")
        wait_until(
            lambda: any(
                row["active"] and row["kind"] == "job" and row["job_count"] == 2
                and row["item_count"] == 0
                for row in self._health()["streams"]["streams"]
            ),
            label="job stream counts",
        )
        for job_id in (JOB_A, LAUNCH_A):
            store = self.install_jobs if job_id == JOB_A else self.launch_jobs
            job = store.status(job_id)
            job["status"] = "done"
            store.set(job)
        while True:
            frame = read_frame(response)
            self.assertIsNotNone(frame)
            if frame[0] == "end":
                break
        response.close()
        conn.close()
        wait_until(
            lambda: any(
                not row["active"] and row["kind"] == "job" and row["reason"] == "done"
                and row["job_count"] == 2 and row["item_count"] == 0
                for row in self._health()["streams"]["streams"]
            ),
            label="closed job stream counts",
        )

        item1 = self.queue.add("app-demo", scope="team-a")
        item2 = self.queue.add("app-demo", scope="team-a")
        self.queue.add("app-demo", scope="team-b")
        conn, response = self._stream("/api/queue/stream?all=1", TEAM_A_KEY)
        self.assertEqual(response.status, 200)
        read_event(response, "queue")
        read_event(response, "queue")
        wait_until(
            lambda: any(
                row["active"] and row["kind"] == "queue" and row["item_count"] == 2
                and row["job_count"] == 0
                for row in self._health()["streams"]["streams"]
            ),
            label="queue stream counts",
        )
        for item in (item1, item2):
            item["status"] = "done"
        while True:
            frame = read_frame(response)
            self.assertIsNotNone(frame)
            if frame[0] == "end":
                break
        response.close()
        conn.close()
        wait_until(
            lambda: any(
                not row["active"] and row["kind"] == "queue" and row["reason"] == "done"
                and row["item_count"] == 2 and row["job_count"] == 0
                for row in self._health()["streams"]["streams"]
            ),
            label="closed queue stream counts",
        )
        source = inspect.getsource(server_module.MacRunnerHandler)
        self.assertEqual(source.count("def _stream_events("), 1)
        self.assertEqual(source.count("def _handle_stream("), 1)
        for old_name in (
            "def _stream_job_events",
            "def _stream_queue_events",
            "def _handle_job_stream",
            "def _handle_queue_stream",
        ):
            self.assertNotIn(old_name, source)

    def test_scoped_audit_log_records_scope_action_result_and_no_secrets(self):
        code, added, _text, _err = self._run_access_cli(
            ["add", "--scope", "team-a", "--role", "read-only", "--json"]
        )
        self.assertEqual(code, 0)
        read_only_key = added["key"]["key"]
        self.install_jobs.set(
            {"id": JOB_A, "scope": "team-a", "status": "running", "name": "A", "started_at": "2026-01-01T00:00:01"}
        )
        self.install_jobs.set(
            {"id": JOB_B, "scope": "team-b", "status": "done", "name": "B", "started_at": "2026-01-01T00:00:01"}
        )

        status, _payload = json_request(
            self.port,
            "POST",
            "/api/install/queue",
            key=TEAM_A_KEY,
            body=json.dumps({"app_id": "app-demo"}).encode(),
        )
        self.assertEqual(status, 202)
        status, _payload = json_request(
            self.port, "POST", f"/api/install/jobs/{JOB_A}/cancel", key=TEAM_A_KEY
        )
        self.assertEqual(status, 200)
        status, _payload = json_request(
            self.port, "GET", f"/api/install/jobs/{JOB_B}", key=TEAM_A_KEY
        )
        self.assertEqual(status, 404)
        status, _payload = json_request(
            self.port,
            "POST",
            "/api/install/queue",
            key=read_only_key,
            body=json.dumps({"app_id": "app-demo"}).encode(),
        )
        self.assertEqual(status, 403)

        # Owner actions are not scoped actions and must not add audit entries.
        before_owner = len(self.app.audit_log.list(1000))
        status, _payload = json_request(
            self.port,
            "POST",
            "/api/install/queue",
            key=self.full_key,
            body=json.dumps({"app_id": "app-demo"}).encode(),
        )
        self.assertEqual(status, 202)
        self.assertEqual(len(self.app.audit_log.list(1000)), before_owner)

        self.install_jobs.set(
            {"id": JOB_A, "scope": "team-a", "status": "done", "name": "A", "started_at": "2026-01-01T00:00:01"}
        )
        conn, response = self._stream(f"/api/jobs/stream?ids={JOB_A}", TEAM_A_KEY)
        self.assertEqual(response.status, 200)
        read_event(response, "end", skip=("job",))
        response.close()
        conn.close()
        wait_until(
            lambda: any(
                entry["action"] == "GET /api/jobs/stream" and entry["result"] == "done"
                for entry in self.app.audit_log.list(1000)
            ),
            label="stream audit entry",
        )

        status, payload = json_request(
            self.port, "GET", "/api/audit?limit=100", key=self.full_key
        )
        self.assertEqual(status, 200)
        entries = payload["entries"]
        self.assertTrue(entries)
        self.assertTrue(all(entry["scope"] == "team-a" for entry in entries))
        self.assertTrue(all(entry.get("key_id") for entry in entries))
        signatures = {
            (entry["scope"], entry["action"], entry["result"], entry["role"], entry["status"])
            for entry in entries
        }
        self.assertIn(("team-a", "POST /api/install/queue", "ok", "operator", 202), signatures)
        self.assertIn(
            ("team-a", f"POST /api/install/jobs/{JOB_A}/cancel", "ok", "operator", 200),
            signatures,
        )
        self.assertIn(
            ("team-a", f"GET /api/install/jobs/{JOB_B}", "install_job_not_found", "operator", 404),
            signatures,
        )
        self.assertIn(("team-a", "POST /api/install/queue", "access_denied", "read-only", 403), signatures)
        self.assertIn(("team-a", "GET /api/jobs/stream", "done", "operator", 200), signatures)

        status, payload = json_request(self.port, "GET", "/api/audit", key=TEAM_A_KEY)
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"]["code"], "access_denied")
        self.assertNotIn("team-b", json.dumps(payload))
        self.assertNotIn(TEAM_A_KEY, json.dumps(payload))

        for key, forbidden in (
            (TEAM_A_KEY, "team-b"),
            (TEAM_B_KEY, "team-a"),
        ):
            status, _headers, raw = http_request(self.port, "GET", "/api/health", key=key)
            self.assertEqual(status, 200)
            text = raw.decode("utf-8")
            self.assertNotIn(forbidden, text)
            for secret in (TEAM_A_KEY, TEAM_B_KEY, self.full_key, read_only_key):
                self.assertNotIn(secret, text)

        audit_path = self.data_dir / "access_audit.json"
        self.assertTrue(audit_path.is_file())
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(audit_path.stat().st_mode) & 0o077, 0)
        raw_audit = audit_path.read_text(encoding="utf-8")
        for secret in (TEAM_A_KEY, TEAM_B_KEY, self.full_key, read_only_key):
            self.assertNotIn(secret, raw_audit)
        self.assertNotIn(self.full_key, json.dumps(payload))

        code, audit_cli, text, err = self._run_access_cli(["audit", "--json"])
        self.assertEqual(code, 0)
        self.assertTrue(audit_cli["entries"])
        for secret in (TEAM_A_KEY, TEAM_B_KEY, self.full_key, read_only_key):
            self.assertNotIn(secret, text + err)

        # Server log lines from scoped or rejected requests do not show a key
        # value or another scope name to a key that does not own it.
        with self.assertLogs("macrunner.server", level="DEBUG") as captured:
            json_request(self.port, "GET", "/api/health", key="wrong-secret-value")
            json_request(self.port, "GET", f"/api/install/jobs/{JOB_B}", key=TEAM_A_KEY)
            json_request(self.port, "GET", "/api/health", key=TEAM_A_KEY)
            json_request(self.port, "GET", "/api/audit", key=TEAM_A_KEY)
        logs = "\n".join(captured.output)
        self.assertNotIn("team-b", logs)
        for secret in (TEAM_A_KEY, TEAM_B_KEY, self.full_key, read_only_key, "wrong-secret-value"):
            self.assertNotIn(secret, logs)

    def test_batch_ingest_server_and_local_parity(self):
        self._seed_scoped_jobs()
        ids = [JOB_A, LAUNCH_A]
        out_server = io.StringIO()
        err_server = io.StringIO()
        with redirect_stdout(out_server), redirect_stderr(err_server):
            code_server = cli._jobs_wait_batch_via_server(
                self.server_dict, ids, False, None, True
            )
        context = SimpleNamespace(
            install_jobs=self.install_jobs,
            launch_jobs=self.launch_jobs,
            config_store=None,
            data_dir=self.data_dir,
            close=lambda: None,
        )
        out_local = io.StringIO()
        err_local = io.StringIO()
        with mock.patch("macrunner.cli._context", return_value=context), \
             redirect_stdout(out_local), redirect_stderr(err_local):
            code_local = cli._jobs_wait_batch_local(
                SimpleNamespace(), ids, False, None, True
            )
        self.assertEqual(code_server, 0)
        self.assertEqual(code_local, 0)
        self.assertEqual(json.loads(out_server.getvalue()), json.loads(out_local.getvalue()))
        self.assertEqual(err_server.getvalue(), err_local.getvalue())


if __name__ == "__main__":
    unittest.main()
