"""Tests for the job event stream endpoint and server-side redaction."""

from __future__ import annotations

import copy
import http.client
import io
import json
import os
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from macrunner import cli, jobwait
from macrunner.server import ACCESS_KEY_HEADER, JOB_STREAM_MAX_CONCURRENT, AppContext, make_server

GOOD_ID = "1111111111111111"
OTHER_ID = "2222222222222222"
BAD_ID = "3333333333333333"
UNKNOWN_ID = "abcdefabcdefabcd"


class FakeJobStore:
    def __init__(self) -> None:
        self.jobs: dict[str, dict] = {}

    def set(self, job: dict) -> None:
        self.jobs[str(job["id"])] = copy.deepcopy(job)

    def list(self, active_only: bool = False) -> list[dict]:
        return [
            copy.deepcopy(job)
            for job in self.jobs.values()
            if not active_only or job.get("status") == "running"
        ]

    def status(self, job_id: str) -> dict | None:
        job = self.jobs.get(job_id)
        return copy.deepcopy(job) if job is not None else None


def wait_until(predicate, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("Timed out waiting for stream state.")


class JobStreamServerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmp.name)
        self._env = mock.patch.dict(os.environ, {"MACRUNNER_HOME": str(self.data_dir)})
        self._env.start()
        self.app = AppContext(self.data_dir)
        self._real_install_jobs = self.app.install_jobs
        self._real_launch_jobs = self.app.launch_jobs
        self.install_jobs = FakeJobStore()
        self.launch_jobs = FakeJobStore()
        self.app.install_jobs = self.install_jobs
        self.app.launch_jobs = self.launch_jobs
        self.server = make_server("127.0.0.1", 0, app_context=self.app)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        try:
            self.app.install_jobs = self._real_install_jobs
            self.app.launch_jobs = self._real_launch_jobs
            self.app.close()
        finally:
            self.server.shutdown()
            self.server.server_close()
            self.thread.join(5)
            self._env.stop()
            time.sleep(0.05)
            self._tmp.cleanup()

    def _request(
        self,
        method: str,
        path: str,
        *,
        key: bool | str = True,
        headers: dict[str, str] | None = None,
        body: bytes | None = None,
        timeout: float = 3.0,
    ) -> tuple[int, dict[str, str], bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        request_headers = dict(headers or {})
        if key is True:
            request_headers[ACCESS_KEY_HEADER] = self.server.access_key
        elif isinstance(key, str):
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

    def _stream(self, query: str, *, headers: dict[str, str] | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5.0)
        request_headers = {"Accept": "text/event-stream", **(headers or {})}
        request_headers[ACCESS_KEY_HEADER] = self.server.access_key
        conn.request("GET", "/api/jobs/stream?" + query, headers=request_headers)
        response = conn.getresponse()
        return conn, response

    def _next_frame(self, response) -> tuple[str, dict, str] | None:
        event = ""
        event_id = ""
        data_lines: list[str] = []
        while True:
            raw = response.readline()
            if not raw:
                return None
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if line == "":
                if data_lines:
                    return event or "message", json.loads("\n".join(data_lines)), event_id
                continue
            if line.startswith(":"):
                continue
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("id:"):
                event_id = line[3:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip())

    def _next_event(self, response) -> tuple[str, dict] | None:
        frame = self._next_frame(response)
        return (frame[0], frame[1]) if frame is not None else None

    def _collect_until(self, response, stop=("end", "missing", "closed")) -> list[tuple[str, dict]]:
        events: list[tuple[str, dict]] = []
        while True:
            item = self._next_event(response)
            if item is None:
                break
            events.append(item)
            if item[0] in stop:
                break
        return events

    def test_stream_requires_access_key_and_hides_unknown_jobs(self):
        self.install_jobs.set(
            {
                "id": GOOD_ID,
                "kind": "install",
                "status": "done",
                "name": "Good.dmg",
                "steps": [],
                "error": None,
                "result": None,
                "message": "",
            }
        )
        for key in (False, "wrong-key"):
            status, headers, body = self._request("GET", f"/api/jobs/stream?ids={GOOD_ID}", key=key)
            self.assertEqual(status, 401)
            self.assertIn("application/json", headers.get("Content-Type", ""))
            payload = json.loads(body)
            self.assertEqual(payload["error"]["code"], "access_key_required")
            self.assertNotIn("Good.dmg", body.decode("utf-8"))

        for query in ("", "?ids=", f"?ids={GOOD_ID}&all=1", "?ids=not-a-job-id", "?ids=" + "z" * 16):
            status, headers, body = self._request("GET", "/api/jobs/stream" + query)
            self.assertEqual(status, 400, query)
            payload = json.loads(body)
            self.assertEqual(payload["error"]["code"], "bad_request")
            self.assertNotIn("not-a-job-id", payload["error"]["message"])

        too_many = ",".join(f"{index:016x}" for index in range(1, 52))
        status, headers, body = self._request("GET", "/api/jobs/stream?ids=" + too_many)
        self.assertEqual(status, 400)
        self.assertEqual(json.loads(body)["error"]["code"], "bad_request")

        status, headers, body = self._request("GET", f"/api/jobs/stream?ids={UNKNOWN_ID}")
        self.assertEqual(status, 404)
        payload = json.loads(body)
        self.assertEqual(payload["error"]["code"], "job_not_found")
        self.assertEqual(payload["error"]["message"], "This job was not found. It may have expired.")
        text = body.decode("utf-8")
        self.assertNotIn(UNKNOWN_ID, text)
        self.assertNotIn("install", text.lower())
        self.assertNotIn("launch", text.lower())

        status, headers, body = self._request("HEAD", f"/api/jobs/stream?ids={GOOD_ID}")
        self.assertEqual(status, 405)
        self.assertEqual(body, b"")
        for method in ("POST", "DELETE"):
            status, headers, body = self._request(method, f"/api/jobs/stream?ids={GOOD_ID}")
            self.assertIn(status, (404, 405), method)
            self.assertIn("error", json.loads(body))
            self.assertNotIn("Good.dmg", body.decode("utf-8"))

        status, headers, body = self._request(
            "GET",
            f"/api/jobs/stream?ids={GOOD_ID}",
            headers={"Origin": "http://evil.example", "Sec-Fetch-Site": "cross-site"},
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(body)["error"]["code"], "cross_origin_blocked")
        self.assertNotIn("Good.dmg", body.decode("utf-8"))

    def test_stream_emits_job_changes_then_ends_for_ids_and_all(self):
        running = {
            "id": GOOD_ID,
            "kind": "launch",
            "status": "running",
            "app_id": "aaaaaaaaaaaa",
            "message": "Starting the launch…",
            "steps": [],
            "error": None,
            "result": None,
        }
        done = {
            "id": OTHER_ID,
            "kind": "install",
            "status": "done",
            "name": "Done.dmg",
            "message": "Installed",
            "steps": ["Installed"],
            "error": None,
            "result": None,
        }
        self.launch_jobs.set(running)
        self.install_jobs.set(done)
        with mock.patch("macrunner.server.JOB_STREAM_POLL_SECONDS", 0.02):
            conn, response = self._stream(f"ids={GOOD_ID},{OTHER_ID}")
            try:
                self.assertEqual(response.status, 200)
                self.assertIn("text/event-stream", response.getheader("Content-Type") or "")
                first = self._next_event(response)
                second = self._next_event(response)
                self.assertEqual([first[0], second[0]], ["job", "job"])
                self.assertEqual([first[1]["id"], second[1]["id"]], [GOOD_ID, OTHER_ID])
                self.assertEqual(second[1]["status"], "done")
                updated = dict(
                    running,
                    status="done",
                    message="Launched",
                    result={"app": {"id": "aaaaaaaaaaaa", "name": "App One"}},
                )
                self.launch_jobs.set(updated)
                rest = self._collect_until(response)
                self.assertEqual([event for event, _data in rest], ["job", "end"])
                self.assertEqual(rest[0][1]["status"], "done")
                self.assertEqual(rest[0][1]["result"]["app"]["name"], "App One")
                self.assertTrue(rest[1][1]["ok"])
            finally:
                response.close()
                conn.close()
            wait_until(lambda: self.server.stream_count == 0)

            conn, response = self._stream("all=1")
            try:
                events = self._collect_until(response)
            finally:
                response.close()
                conn.close()
            self.assertEqual([event for event, _data in events], ["job", "job", "end"])
            self.assertEqual({data["id"] for _event, data in events[:-1]}, {GOOD_ID, OTHER_ID})
            wait_until(lambda: self.server.stream_count == 0)

    def test_stream_missing_event_when_job_disappears_mid_stream(self):
        running = {
            "id": GOOD_ID,
            "kind": "install",
            "status": "running",
            "name": "Vanishing.dmg",
            "message": "Working",
            "steps": [],
            "error": None,
            "result": None,
        }
        self.install_jobs.set(running)
        with mock.patch("macrunner.server.JOB_STREAM_POLL_SECONDS", 0.02):
            conn, response = self._stream(f"ids={GOOD_ID}")
            try:
                self.assertEqual(self._next_event(response)[0], "job")
                self.install_jobs.jobs.pop(GOOD_ID)
                events = self._collect_until(response)
            finally:
                response.close()
                conn.close()
        self.assertEqual(events, [("missing", {"id": GOOD_ID})])

    def test_stream_redacts_secrets_and_local_paths_everywhere(self):
        access_key = self.server.access_key
        osk = "OSK-STREAM-SECRET"
        proxy_password = "PROXY-STREAM-SECRET"
        config_secret = "CONFIG-STREAM-SECRET"
        env_secret = "ENV-STREAM-SECRET"
        posix_path = str(self.data_dir / "Private" / "App.dmg")
        win_path = r"C:\Users\Alice\Secret\App.dmg"
        session_id = "abcdefabcdefabcdefabcdef"
        (self.data_dir / "config.json").write_text(
            json.dumps(
                {
                    "runtime": {"qemu": {"osk": osk}},
                    "network": {
                        "proxy_url": "http://proxy.example:8080",
                        "proxy_username": "alice",
                        "proxy_password": proxy_password,
                    },
                    "secrets": {"api": config_secret},
                }
            ),
            encoding="utf-8",
        )
        install_job = {
            "id": GOOD_ID,
            "kind": "install",
            "status": "error",
            "name": f"App at {win_path}",
            "message": f"Failed at {posix_path} key={access_key} token={env_secret}",
            "steps": [
                f"Checking {posix_path}",
                f"Using password={proxy_password}",
                f"osk={osk}",
                f"secret={config_secret}",
                f"access {access_key}",
                f"win {win_path}",
            ],
            "error": {
                "code": "install_failed",
                "message": f"Could not read {posix_path} token={env_secret}",
                "status": 500,
                "data": {"session_id": session_id, "source_name": f"Source {posix_path}", "path": posix_path},
            },
            "result": {
                "app": {"id": "abcdef012345", "name": f"App {posix_path}"},
                "warnings": [f"Warning at {posix_path}"],
                "log_id": "a" * 16,
            },
            "session_id": session_id,
        }
        launch_job = {
            "id": BAD_ID,
            "kind": "launch",
            "status": "error",
            "app_id": "aaaaaaaaaaaa",
            "message": f"Launch failed for {win_path}",
            "steps": [f"Opening App at {posix_path}"],
            "error": {"code": "launch_failed", "message": f"Path {posix_path} key={access_key}", "status": 502},
            "result": {"app": {"id": "aaaaaaaaaaaa", "name": f"App {posix_path}"}},
        }
        self.install_jobs.set(install_job)
        self.launch_jobs.set(launch_job)
        log_id = self.app.install_logs.start(source_name=f"Install {posix_path}", kind="install")
        self.app.install_logs.append(
            log_id,
            f"Copying {posix_path} token={env_secret} key={access_key} osk={osk} "
            f"proxy_password={proxy_password} config={config_secret} win={win_path}",
        )
        self.app.install_logs.finish(
            log_id,
            status="error",
            app={"id": "abcdef012345", "name": f"App {posix_path}"},
            error_code="install_failed",
            error_message=f"Failed at {win_path} token={env_secret}",
        )
        raw_log = (self.data_dir / "logs" / "installs" / f"{log_id}.log").read_text(encoding="utf-8")
        self.assertIn(env_secret, raw_log)
        qemu_log = self.data_dir / "logs" / "qemu.log"
        qemu_log.parent.mkdir(parents=True, exist_ok=True)
        qemu_log.write_text(
            f"VM-MARKER {posix_path} token={env_secret} proxy_password={proxy_password} win={win_path}\n",
            encoding="utf-8",
        )
        self.app.provisioner._log(
            f"SETUP-MARKER {posix_path} token={env_secret} key={access_key}"
        )

        secrets = (access_key, osk, proxy_password, config_secret, env_secret, posix_path, win_path)
        with mock.patch.dict(os.environ, {"MACRUNNER_TEST_TOKEN": env_secret}):
            with mock.patch("macrunner.server.JOB_STREAM_POLL_SECONDS", 0.02):
                conn, response = self._stream(f"ids={GOOD_ID},{BAD_ID}")
                try:
                    events = self._collect_until(response)
                finally:
                    response.close()
                    conn.close()
            self.assertEqual([event for event, _data in events], ["job", "job", "end"])
            stream_text = json.dumps(events)
            for secret in secrets:
                self.assertNotIn(secret, stream_text)
            shown = next(data for _event, data in events if data["id"] == GOOD_ID)
            self.assertEqual(shown["session_id"], session_id)
            self.assertEqual(shown["error"]["data"]["session_id"], session_id)
            self.assertIn("[local path]", stream_text)
            self.assertIn("***", stream_text)

            for path in (
                f"/api/install/jobs/{GOOD_ID}",
                "/api/install/jobs",
                f"/api/launch/jobs/{BAD_ID}",
                "/api/launch/jobs",
            ):
                status, headers, body = self._request("GET", path)
                self.assertEqual(status, 200, path)
                text = body.decode("utf-8")
                for secret in secrets:
                    self.assertNotIn(secret, text, path)
                if path.endswith(GOOD_ID):
                    payload = json.loads(text)
                    self.assertEqual(payload["job"]["session_id"], session_id)
                    self.assertEqual(payload["job"]["error"]["data"]["session_id"], session_id)

            for path in ("/api/install/logs", f"/api/install/logs/{log_id}", f"/api/install/logs/{log_id}/export"):
                status, headers, body = self._request("GET", path)
                self.assertEqual(status, 200, path)
                text = body.decode("utf-8")
                for secret in secrets:
                    self.assertNotIn(secret, text, path)
                self.assertIn("[local path]", text)
                self.assertIn("***", text)

            for path in ("/api/runtime/qemu/logs", "/api/runtime/vm/setup", "/api/diagnostics"):
                status, headers, body = self._request("GET", path)
                self.assertEqual(status, 200, path)
                text = body.decode("utf-8")
                for secret in secrets:
                    self.assertNotIn(secret, text, path)
                self.assertIn("[local path]", text, path)
                self.assertIn("***", text, path)

            (self.data_dir / "server_state.json").write_text(
                json.dumps(
                    {
                        "pid": os.getpid(),
                        "port": self.port,
                        "host": "127.0.0.1",
                        "url": f"http://127.0.0.1:{self.port}/",
                        "access_key": access_key,
                    }
                ),
                encoding="utf-8",
            )
            out = io.StringIO()
            err = io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = cli.main(["logs", "--export", log_id, "-o", "-"])
            self.assertEqual(code, 0, err.getvalue())
            for secret in secrets:
                self.assertNotIn(secret, out.getvalue())
            target = self.data_dir / "cli-export.log"
            out = io.StringIO()
            err = io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = cli.main(["logs", "--export", log_id, "-o", str(target)])
            self.assertEqual(code, 0, err.getvalue())
            exported = target.read_text(encoding="utf-8")
            for secret in secrets:
                self.assertNotIn(secret, exported)
            self.assertIn("[local path]", exported)

            out = io.StringIO()
            err = io.StringIO()
            with redirect_stdout(out), redirect_stderr(err):
                code = cli.main(["vm", "logs"])
            self.assertEqual(code, 0, err.getvalue())
            for secret in secrets:
                self.assertNotIn(secret, out.getvalue())
            self.assertIn("[local path]", out.getvalue())

    def test_stream_tracks_active_count_and_frees_resources_on_close_and_limit(self):
        running = {
            "id": GOOD_ID,
            "kind": "install",
            "status": "running",
            "name": "Slow.dmg",
            "message": "Working",
            "steps": [],
            "error": None,
            "result": None,
        }
        self.install_jobs.set(running)
        with mock.patch("macrunner.server.JOB_STREAM_POLL_SECONDS", 0.02):
            conn, response = self._stream(f"ids={GOOD_ID}")
            try:
                self.assertEqual(response.status, 200)
                self.assertEqual(self._next_event(response)[0], "job")
                wait_until(lambda: self.server.stream_count == 1)
            finally:
                response.close()
                conn.close()
            wait_until(lambda: self.server.stream_count == 0)

            with mock.patch("macrunner.server.JOB_STREAM_MAX_SECONDS", 0.15):
                conn, response = self._stream(f"ids={GOOD_ID}")
                try:
                    events = self._collect_until(response)
                finally:
                    response.close()
                    conn.close()
            self.assertEqual([event for event, _data in events], ["job", "closed"])
            self.assertEqual(events[-1][1]["reason"], "stream_limit")
            wait_until(lambda: self.server.stream_count == 0)
    def test_stream_replays_last_event_id_only_for_its_job_scope_and_rejects_bad_ids(self):
        good = {
            "id": GOOD_ID,
            "kind": "install",
            "status": "running",
            "name": "Good.dmg",
            "message": "Good one",
            "steps": ["Good one"],
            "error": None,
            "result": None,
        }
        other = {
            "id": OTHER_ID,
            "kind": "install",
            "status": "running",
            "name": "Other.dmg",
            "message": "OTHER-ONLY-SECRET",
            "steps": ["OTHER-ONLY-SECRET"],
            "error": None,
            "result": None,
        }
        self.install_jobs.set(good)
        self.install_jobs.set(other)
        with mock.patch("macrunner.server.JOB_STREAM_POLL_SECONDS", 0.02):
            conn, response = self._stream(f"ids={GOOD_ID}")
            try:
                first = self._next_frame(response)
                self.assertIsNotNone(first)
                good_id_1 = first[2]
                self.assertRegex(good_id_1, r"^[0-9a-f]{12}-[0-9a-f]{16}$")
                self.install_jobs.set({**good, "message": "Good two", "steps": ["Good one", "Good two"]})
                second = self._next_frame(response)
                self.assertIsNotNone(second)
                good_id_2 = second[2]
                self.assertNotEqual(good_id_2, good_id_1)
                self.assertEqual(second[1]["steps"], ["Good one", "Good two"])
            finally:
                response.close()
                conn.close()
            wait_until(lambda: self.server.stream_count == 0)

            conn, response = self._stream(f"ids={OTHER_ID}")
            try:
                other_first = self._next_frame(response)
                self.assertEqual(other_first[1]["id"], OTHER_ID)
                self.install_jobs.set({**other, "steps": ["OTHER-ONLY-SECRET", "OTHER-STEP-TWO"]})
                other_second = self._next_frame(response)
                self.assertIn("OTHER-STEP-TWO", other_second[1]["steps"])
            finally:
                response.close()
                conn.close()
            wait_until(lambda: self.server.stream_count == 0)

            conn, response = self._stream(
                f"ids={GOOD_ID}", headers={"Last-Event-ID": good_id_1}
            )
            try:
                self.assertEqual(response.status, 200)
                replayed = self._next_frame(response)
                self.assertEqual(replayed[2], good_id_2)
                self.assertEqual(replayed[1]["id"], GOOD_ID)
                self.assertEqual(replayed[1]["steps"], ["Good one", "Good two"])
                self.assertNotIn("OTHER-ONLY-SECRET", json.dumps(replayed))
                self.assertNotIn("OTHER-STEP-TWO", json.dumps(replayed))
                self.install_jobs.set(
                    {**good, "message": "Good three", "steps": ["Good one", "Good two", "Good three"]}
                )
                next_frame = self._next_frame(response)
                self.assertNotEqual(next_frame[2], good_id_2)
                self.assertEqual(next_frame[1]["id"], GOOD_ID)
                self.assertEqual(next_frame[1]["steps"], ["Good one", "Good two", "Good three"])
                all_frames = json.dumps([replayed, next_frame])
                self.assertNotIn(OTHER_ID, all_frames)
                self.assertNotIn("OTHER-ONLY-SECRET", all_frames)
                self.assertNotIn("OTHER-STEP-TWO", all_frames)
            finally:
                response.close()
                conn.close()
            wait_until(lambda: self.server.stream_count == 0)

            for headers in (
                {"Last-Event-ID": good_id_1},
                {"Last-Event-ID": "not-an-event-id"},
                {"Last-Event-ID": "0" * 12 + "-" + "0" * 16},
                {"Last-Event-ID": "../" * 30},
            ):
                query = f"ids={OTHER_ID}" if headers["Last-Event-ID"] == good_id_1 else f"ids={GOOD_ID}"
                status, response_headers, body = self._request(
                    "GET", f"/api/jobs/stream?{query}", headers=headers
                )
                self.assertEqual(status, 400, headers)
                self.assertIn("application/json", response_headers.get("Content-Type", ""))
                payload = json.loads(body)
                self.assertEqual(payload["error"]["code"], "invalid_last_event_id")
                self.assertNotIn("Good two", body.decode("utf-8"))
                self.assertNotIn("OTHER-ONLY-SECRET", body.decode("utf-8"))
                self.assertNotIn(headers["Last-Event-ID"], body.decode("utf-8"))

            long_bad = "a" * 300
            status, _headers, body = self._request(
                "GET", f"/api/jobs/stream?ids={GOOD_ID}", headers={"Last-Event-ID": long_bad}
            )
            self.assertEqual(status, 400)
            self.assertEqual(json.loads(body)["error"]["code"], "invalid_last_event_id")

            for key in (False, "wrong-key"):
                status, _headers, body = self._request(
                    "GET",
                    f"/api/jobs/stream?ids={GOOD_ID}",
                    key=key,
                    headers={"Last-Event-ID": good_id_1},
                )
                self.assertEqual(status, 401)
                self.assertEqual(json.loads(body)["error"]["code"], "access_key_required")
                self.assertNotIn("Good two", body.decode("utf-8"))
            self.assertEqual(self.server.stream_count, 0)

            self.server.stream_replay_max = 3
            conn, response = self._stream(f"ids={GOOD_ID}")
            try:
                latest = self._next_frame(response)
                for index in range(4):
                    self.install_jobs.set(
                        {
                            **good,
                            "message": f"Good extra {index}",
                            "steps": ["Good one", f"Good extra {index}"],
                        }
                    )
                    latest = self._next_frame(response)
                self.assertIsNotNone(latest)
                self.assertLessEqual(len(self.server.stream_replay_entries()), 3)
            finally:
                response.close()
                conn.close()
            wait_until(lambda: self.server.stream_count == 0)

    def test_stream_replay_buffer_and_reconnect_redact_unkeyed_secret(self):
        secret = "REPLAY-PLAIN-VALUE-4821"
        (self.data_dir / "config.json").write_text(
            json.dumps({"secrets": {"opaque_identifier": secret}}),
            encoding="utf-8",
        )
        running = {
            "id": GOOD_ID,
            "kind": "install",
            "status": "running",
            "name": f"App {secret}",
            "message": f"Copying {secret}",
            "steps": [f"Step one {secret}"],
            "error": None,
            "result": None,
        }
        self.install_jobs.set(running)
        with mock.patch("macrunner.server.JOB_STREAM_POLL_SECONDS", 0.02):
            conn, response = self._stream(f"ids={GOOD_ID}")
            try:
                first = self._next_frame(response)
                self.assertNotIn(secret, json.dumps(first))
                self.assertIn("***", json.dumps(first))
                first_id = first[2]
                self.install_jobs.set(
                    {**running, "message": f"Copying again {secret}", "steps": [f"Step one {secret}", f"Step two {secret}"]}
                )
                second = self._next_frame(response)
                self.assertIn("Step two", json.dumps(second))
                self.assertNotIn(secret, json.dumps(second))
            finally:
                response.close()
                conn.close()
            wait_until(lambda: self.server.stream_count == 0)

            entries = self.server.stream_replay_entries()
            self.assertTrue(entries)
            self.assertNotIn(secret, json.dumps(entries))
            self.assertIn("***", json.dumps(entries))

            conn, response = self._stream(
                f"ids={GOOD_ID}", headers={"Last-Event-ID": first_id}
            )
            try:
                self.assertEqual(response.status, 200)
                replayed = self._next_frame(response)
                self.assertIsNotNone(replayed)
                self.assertNotIn(secret, json.dumps(replayed))
                self.assertIn("***", json.dumps(replayed))
                self.assertIn("Step two", json.dumps(replayed))
            finally:
                response.close()
                conn.close()
            wait_until(lambda: self.server.stream_count == 0)

    def test_stream_concurrent_limit_load_file_descriptors_and_real_install(self):
        running = {
            "id": GOOD_ID,
            "kind": "install",
            "status": "running",
            "name": "Load.dmg",
            "message": "Working",
            "steps": ["Working"],
            "error": None,
            "result": None,
        }
        self.install_jobs.set(running)
        proc_fd = Path("/proc/self/fd")
        can_count_fds = proc_fd.is_dir()
        baseline_fds = len(list(proc_fd.iterdir())) if can_count_fds else 0
        opened: list[tuple[http.client.HTTPConnection, http.client.HTTPResponse]] = []
        limit = JOB_STREAM_MAX_CONCURRENT
        with mock.patch("macrunner.server.JOB_STREAM_POLL_SECONDS", 0.02):
            try:
                for _index in range(limit):
                    conn, response = self._stream(f"ids={GOOD_ID}")
                    self.assertEqual(response.status, 200)
                    self.assertEqual(self._next_event(response)[0], "job")
                    opened.append((conn, response))
                wait_until(lambda: self.server.stream_count == limit)
                self.assertEqual(len(self.server.stream_replay_entries()), 1)
                if can_count_fds:
                    open_fds = len(list(proc_fd.iterdir()))
                    self.assertGreaterEqual(open_fds - baseline_fds, limit)
                    self.assertLessEqual(open_fds - baseline_fds, limit * 4 + 20)

                status, _headers, body = self._request("GET", f"/api/jobs/stream?ids={GOOD_ID}")
                self.assertEqual(status, 429)
                self.assertEqual(json.loads(body)["error"]["code"], "too_many_streams")
                self.assertNotIn("Load.dmg", body.decode("utf-8"))
                self.assertEqual(self.server.stream_count, limit)

                def quick_install(path, *, log=None, progress=None, cancel=None, **kwargs):
                    if callable(log):
                        log("Installing while streams are open…")
                    return {
                        "app": {
                            "id": "abcdef012345",
                            "name": "While Busy",
                            "bundle_name": "WhileBusy.app",
                            "version": "1.0",
                        },
                        "warnings": [],
                        "log_id": "f" * 16,
                    }

                session = self.app.uploads.create("file", "Busy.dmg")
                session_id = str(session["session_id"])
                self.app.uploads.write_chunk(
                    session_id, None, 0, io.BytesIO(b"busy"), 4, total=4
                )
                with mock.patch.object(self.app.installer, "install_path", side_effect=quick_install):
                    started = self._real_install_jobs.start(session_id)
                    finished = self._real_install_jobs.wait(started["id"], 5)
                self.assertEqual(finished["status"], "done")
                self.assertEqual(finished["app"]["name"], "While Busy")

                status, _headers, body = self._request("GET", "/api/health")
                self.assertEqual(status, 200)
                self.assertTrue(json.loads(body)["ok"])
                self.assertEqual(self.server.stream_count, limit)
            finally:
                for conn, response in opened:
                    response.close()
                    conn.close()
            wait_until(lambda: self.server.stream_count == 0)
            conn, response = self._stream(f"ids={GOOD_ID}")
            try:
                self.assertEqual(response.status, 200)
                self.assertEqual(self._next_event(response)[0], "job")
            finally:
                response.close()
                conn.close()
            wait_until(lambda: self.server.stream_count == 0)
            if can_count_fds:
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline:
                    if len(list(proc_fd.iterdir())) <= baseline_fds + 8:
                        break
                    time.sleep(0.02)
                self.assertLessEqual(len(list(proc_fd.iterdir())), baseline_fds + 8)
    def test_real_http_reconnect_sends_last_event_id_and_replays_missed_step(self):
        running = {
            "id": GOOD_ID,
            "kind": "install",
            "status": "running",
            "name": "Reconnect.dmg",
            "message": "Step one",
            "steps": ["Step one"],
            "error": None,
            "result": None,
        }
        self.install_jobs.set(running)
        server = {
            "base": f"http://127.0.0.1:{self.port}/",
            "access_key": self.server.access_key,
        }
        with mock.patch("macrunner.server.JOB_STREAM_POLL_SECONDS", 0.02):
            conn, response = self._stream(f"ids={GOOD_ID}")
            try:
                first = self._next_frame(response)
                self.assertIsNotNone(first)
                first_id = first[2]
            finally:
                response.close()
                conn.close()
            wait_until(lambda: self.server.stream_count == 0)
            self.install_jobs.set(
                {**running, "message": "Step two missed", "steps": ["Step one", "Step two missed"]}
            )
            stream_response = jobwait.open_job_event_stream(
                server, [GOOD_ID], False, timeout=3.0, last_event_id=first_id
            )
            stream = jobwait.ServerJobStream(stream_response)
            try:
                event, payload, event_id = stream.next_event(2.0)
            finally:
                stream.close()
        self.assertEqual(event, "job")
        self.assertIsInstance(payload, dict)
        self.assertEqual(payload["id"], GOOD_ID)
        self.assertEqual(payload["steps"], ["Step one", "Step two missed"])
        self.assertNotEqual(event_id, first_id)
        self.assertRegex(event_id, r"^[0-9a-f]{12}-[0-9a-f]{16}$")


if __name__ == "__main__":
    unittest.main()
