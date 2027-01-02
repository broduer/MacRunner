"""Tests for saved job CLI commands and their local fallback."""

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

from macrunner import cli
from macrunner.installjobs import InstallJobManager
from macrunner.launchjobs import LaunchJobManager
from macrunner.uploads import UploadStore
from macrunner.util import AppError


def make_job(job_id: str, kind: str, status: str, started: str, **overrides) -> dict:
    job = {
        "id": job_id,
        "kind": kind,
        "status": status,
        "started_at": started,
        "error": None,
        "message": "",
    }
    if kind == "install":
        job.update({"name": "Demo.dmg", "app": None})
    else:
        job.update({"app_id": "aaaaaaaaaaaa", "result": None})
    job.update(overrides)
    return job


class FakeJobs:
    def __init__(self, jobs: list[dict]):
        self.jobs = [dict(job) for job in jobs]
        self.clear_calls = 0
        self.list_calls = 0
        self.cancel_calls = 0
        self.retry_calls = 0

    def list(self, active_only: bool = False) -> list[dict]:
        self.list_calls += 1
        return [dict(job) for job in self.jobs if not active_only or job.get("status") == "running"]

    def status(self, job_id: str) -> dict | None:
        return next((dict(job) for job in self.jobs if job.get("id") == job_id), None)

    def clear_history(self) -> dict:
        self.clear_calls += 1
        kept = [job for job in self.jobs if job.get("status") == "running"]
        cleared = len(self.jobs) - len(kept)
        self.jobs = kept
        return {"cleared": cleared, "kept": len(kept)}

    def cancel(self, job_id: str) -> bool:
        self.cancel_calls += 1
        for job in self.jobs:
            if job.get("id") == job_id and job.get("status") == "running":
                job.update({"status": "canceled", "message": "Canceled", "cancel_requested": True})
                return True
        return False

    def retry(self, job_id: str) -> dict:
        self.retry_calls += 1
        job = next((entry for entry in self.jobs if entry.get("id") == job_id), None)
        if job is None:
            raise AppError("This job was not found. It may have expired.", code="job_not_found", status=404)
        status = str(job.get("status") or "")
        if status == "running":
            raise AppError("This job is running now.", code="job_running", status=409)
        if job.get("kind") == "launch":
            if status not in ("error", "canceled"):
                raise AppError("Only a failed or canceled launch can be retried.", code="job_not_retryable", status=409)
        elif status != "error":
            raise AppError("Only a failed install can be retried.", code="job_not_retryable", status=409)
        retried = dict(job)
        new_id = "fedcba9876543210"
        while any(entry.get("id") == new_id for entry in self.jobs):
            new_id = f"{int(new_id, 16) + 1:016x}"
        retried.update(
            {
                "id": new_id,
                "status": "running",
                "message": "Starting the install…" if job.get("kind") == "install" else "Starting the launch…",
                "error": None,
                "result": None,
                "steps": [],
            }
        )
        self.jobs.append(retried)
        return dict(retried)


class ScriptedJobs(FakeJobs):
    """Return a new job snapshot on each status call to test live polling."""

    def __init__(self, snapshots: list[dict]):
        super().__init__([snapshots[-1]])
        self.snapshots = [dict(item) for item in snapshots]
        self.status_calls = 0

    def status(self, job_id: str) -> dict | None:
        index = min(self.status_calls, len(self.snapshots) - 1)
        self.status_calls += 1
        return dict(self.snapshots[index])


class FakeContext:
    def __init__(self, install_jobs: FakeJobs, launch_jobs: FakeJobs, apps: list[dict] | None = None):
        self.install_jobs = install_jobs
        self.launch_jobs = launch_jobs
        self.library = SimpleNamespace(list_apps=lambda: [dict(app) for app in (apps or [])])
        self.closed = False

    def close(self) -> None:
        self.closed = True


class CliJobsLocalTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = Path(self._tmp.name)
        self._env = mock.patch.dict(os.environ, {"MACRUNNER_HOME": str(self.home)})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        self._tmp.cleanup()

    def _run(self, argv: list[str]) -> tuple[int, str, str]:
        out = io.StringIO()
        err = io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(argv)
        return code, out.getvalue(), err.getvalue()

    def _patched(self, context: FakeContext):
        return mock.patch.multiple(
            "macrunner.cli",
            _live_server=mock.Mock(return_value=None),
            _context=mock.Mock(return_value=context),
        )

    def test_jobs_list_local_fallback_shows_install_and_launch_jobs(self):
        install = FakeJobs(
            [
                make_job(
                    "1111111111111111",
                    "install",
                    "done",
                    "2026-12-30T01:00:00Z",
                    name="First.dmg",
                    message="Installed",
                    app={"name": "First App"},
                ),
                make_job(
                    "2222222222222222",
                    "install",
                    "error",
                    "2026-12-30T03:00:00Z",
                    name="Second.zip",
                    message="Failed",
                    error={"message": "Broken archive"},
                ),
            ]
        )
        launch = FakeJobs(
            [
                make_job(
                    "3333333333333333",
                    "launch",
                    "running",
                    "2026-12-30T02:00:00Z",
                    app_id="aaaaaaaaaaaa",
                    message="Copying to Mac",
                ),
                make_job(
                    "4444444444444444",
                    "launch",
                    "done",
                    "2026-12-30T00:30:00Z",
                    app_id="bbbbbbbbbbbb",
                    result={"app": {"name": "App Two"}},
                ),
            ]
        )
        context = FakeContext(install, launch, apps=[{"id": "aaaaaaaaaaaa", "name": "App One"}])

        with self._patched(context):
            code, out, err = self._run(["jobs", "list"])
        self.assertEqual(code, 0, err)
        self.assertTrue(context.closed)
        for marker in ("Second.zip", "Broken archive", "App One", "First.dmg", "App Two", "install", "launch"):
            self.assertIn(marker, out)
        self.assertLess(out.index("Second.zip"), out.index("App One"))
        self.assertLess(out.index("App One"), out.index("First.dmg"))
        self.assertLess(out.index("First.dmg"), out.index("App Two"))

        context.closed = False
        with self._patched(context):
            code, out, err = self._run(["jobs", "list", "--json"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertEqual(
            [job["id"] for job in payload["jobs"]],
            ["2222222222222222", "3333333333333333", "1111111111111111", "4444444444444444"],
        )
        self.assertTrue(context.closed)

        context.closed = False
        with self._patched(context):
            code, out, err = self._run(["jobs", "list", "--kind", "launch", "--json"])
        self.assertEqual(code, 0, err)
        self.assertEqual(
            [job["id"] for job in json.loads(out)["jobs"]],
            ["3333333333333333", "4444444444444444"],
        )
        self.assertTrue(context.closed)

    def test_jobs_list_empty_messages(self):
        context = FakeContext(FakeJobs([]), FakeJobs([]))
        with self._patched(context):
            self.assertIn("No saved jobs yet.", self._run(["jobs", "list"])[1])
        with self._patched(context):
            self.assertIn("No saved install jobs yet.", self._run(["jobs", "list", "--kind", "install"])[1])
        with self._patched(context):
            self.assertIn("No saved launch jobs yet.", self._run(["jobs", "list", "--kind", "launch"])[1])

    def test_jobs_clear_local_requires_yes_and_keeps_running_jobs(self):
        install = FakeJobs(
            [
                make_job("1111111111111111", "install", "done", "2026-12-30T01:00:00Z"),
                make_job("2222222222222222", "install", "error", "2026-12-30T02:00:00Z"),
                make_job("3333333333333333", "install", "running", "2026-12-30T03:00:00Z", name="Running.dmg"),
            ]
        )
        launch = FakeJobs(
            [
                make_job(
                    "4444444444444444",
                    "launch",
                    "done",
                    "2026-12-30T04:00:00Z",
                    result={"app": {"name": "App One"}},
                ),
                make_job("5555555555555555", "launch", "running", "2026-12-30T05:00:00Z"),
            ]
        )
        context = FakeContext(install, launch)

        with self._patched(context):
            code, _out, err = self._run(["jobs", "clear"])
            self.assertEqual(code, 1)
            self.assertIn("Use --yes", err)
            self.assertEqual(install.clear_calls, 0)
            self.assertEqual(launch.clear_calls, 0)

            code, out, err = self._run(["jobs", "clear", "--json"])
            self.assertEqual(code, 1)
            payload = json.loads(out)
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["error"]["code"], "confirmation_required")
            self.assertEqual(install.clear_calls, 0)
            self.assertEqual(launch.clear_calls, 0)

        with self._patched(context):
            code, out, err = self._run(["jobs", "clear", "--yes"])
            self.assertEqual(code, 0, err)
            self.assertIn("Cleared 3 finished jobs.", out)
            self.assertIn("Kept 2 running jobs.", out)
            self.assertEqual(install.clear_calls, 1)
            self.assertEqual(launch.clear_calls, 1)
            self.assertEqual([job["id"] for job in install.jobs], ["3333333333333333"])
            self.assertEqual([job["id"] for job in launch.jobs], ["5555555555555555"])
        self.assertTrue(context.closed)

        install = FakeJobs(
            [
                make_job("6666666666666666", "install", "done", "2026-12-30T01:00:00Z"),
                make_job("7777777777777777", "install", "running", "2026-12-30T02:00:00Z"),
            ]
        )
        launch = FakeJobs(
            [
                make_job(
                    "8888888888888888",
                    "launch",
                    "done",
                    "2026-12-30T03:00:00Z",
                    result={"app": {"name": "App Two"}},
                ),
                make_job("9999999999999999", "launch", "running", "2026-12-30T04:00:00Z"),
            ]
        )
        context = FakeContext(install, launch)
        with self._patched(context):
            code, out, err = self._run(["jobs", "clear", "--kind", "launch", "--yes", "--json"])
            self.assertEqual(code, 0, err)
            payload = json.loads(out)
            self.assertTrue(payload["ok"])
            self.assertEqual(payload["cleared"], 1)
            self.assertEqual(payload["kept"], 1)
            self.assertEqual([job["id"] for job in payload["jobs"]], ["9999999999999999"])
            self.assertEqual(install.clear_calls, 0)
            self.assertEqual(launch.clear_calls, 1)
        self.assertTrue(context.closed)

        empty_context = FakeContext(FakeJobs([]), FakeJobs([]))
        with self._patched(empty_context):
            code, out, err = self._run(["jobs", "clear", "--yes"])
            self.assertEqual(code, 0, err)
            self.assertIn("Cleared 0 finished jobs.", out)

    def test_jobs_clear_local_uses_real_launch_manager_and_keeps_running_job(self):
        gate = threading.Event()
        reached = threading.Event()

        def fake_launch(app_id, *, progress=None):
            if app_id != "done-app":
                reached.set()
                gate.wait(5)
            return {
                "app": {"id": app_id, "name": "Done App", "bundle_name": "Done App.app"},
                "installed_now": False,
                "started_vm": False,
            }

        launch_jobs = LaunchJobManager(SimpleNamespace(launch=fake_launch), self.home)
        done = launch_jobs.wait(launch_jobs.start("done-app")["id"], 5)
        self.assertEqual(done["status"], "done")
        running = launch_jobs.start("blocked-app")
        context = SimpleNamespace(install_jobs=FakeJobs([]), launch_jobs=launch_jobs, closed=False)

        def close():
            context.closed = True

        context.close = close
        try:
            self.assertTrue(reached.wait(2))
            with self._patched(context):
                code, out, err = self._run(["jobs", "clear", "--yes", "--json"])
            self.assertEqual(code, 0, err)
            payload = json.loads(out)
            self.assertTrue(payload["ok"])
            self.assertEqual((payload["cleared"], payload["kept"]), (1, 1))
            self.assertEqual([job["id"] for job in payload["jobs"]], [running["id"]])
            self.assertTrue(context.closed)
            self.assertIsNone(launch_jobs.status(done["id"]))
        finally:
            gate.set()
        finished = launch_jobs.wait(running["id"], 5)
        self.assertEqual(finished["status"], "done")
        self.assertEqual([job["id"] for job in launch_jobs.list()], [running["id"]])

    def test_jobs_cancel_local_requires_yes_refuses_finished_and_cancels_running(self):
        install = FakeJobs(
            [
                make_job("1111111111111111", "install", "done", "2026-12-30T01:00:00Z", name="Finished.dmg"),
                make_job("3333333333333333", "install", "running", "2026-12-30T02:00:00Z", name="Running.dmg"),
            ]
        )
        launch = FakeJobs(
            [
                make_job(
                    "4444444444444444",
                    "launch",
                    "done",
                    "2026-12-30T03:00:00Z",
                    result={"app": {"name": "Finished App"}},
                ),
                make_job("5555555555555555", "launch", "running", "2026-12-30T04:00:00Z"),
            ]
        )
        context = FakeContext(install, launch)

        with self._patched(context):
            code, _out, err = self._run(["jobs", "cancel", "3333333333333333"])
            self.assertEqual(code, 1)
            self.assertIn("Use --yes", err)
            self.assertEqual(install.cancel_calls, 0)
            code, out, err = self._run(["jobs", "cancel", "3333333333333333", "--json"])
            self.assertEqual(code, 1)
            payload = json.loads(out)
            self.assertEqual(payload["error"]["code"], "confirmation_required")
            self.assertEqual(install.cancel_calls, 0)

        context.closed = False
        with self._patched(context):
            code, out, err = self._run(["jobs", "cancel", "1111111111111111", "--yes", "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["error"]["code"], "job_not_running")
        self.assertEqual(install.cancel_calls, 0)
        self.assertTrue(context.closed)

        context.closed = False
        with self._patched(context):
            code, _out, err = self._run(["jobs", "cancel", "4444444444444444", "--yes"])
        self.assertEqual(code, 1)
        self.assertIn("Only a running job can be canceled", err)
        self.assertEqual(launch.cancel_calls, 0)
        self.assertTrue(context.closed)

        context.closed = False
        with self._patched(context):
            code, out, err = self._run(["jobs", "cancel", "3333333333333333", "--yes"])
        self.assertEqual(code, 0, err)
        self.assertIn("Cancel requested for Running.dmg.", out)
        self.assertEqual(install.cancel_calls, 1)
        self.assertEqual(install.status("3333333333333333")["status"], "canceled")
        self.assertTrue(context.closed)

        context.closed = False
        with self._patched(context):
            code, out, err = self._run(["jobs", "cancel", "5555555555555555", "--yes", "--json"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["canceled"])
        self.assertEqual(payload["job"]["id"], "5555555555555555")
        self.assertEqual(payload["job"]["kind"], "launch")
        self.assertEqual(payload["job"]["status"], "canceled")
        self.assertEqual(launch.cancel_calls, 1)
        self.assertEqual(install.cancel_calls, 1)
        self.assertTrue(context.closed)

        context.closed = False
        with self._patched(context):
            code, out, err = self._run(["jobs", "cancel", "0000000000000000", "--yes", "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["error"]["code"], "job_not_found")
        self.assertTrue(context.closed)

    def test_jobs_retry_local_handles_failed_running_launch_and_missing(self):
        install = FakeJobs(
            [
                make_job("2222222222222222", "install", "error", "2026-12-30T01:00:00Z", name="Failed.dmg", error={"message": "Broken"}),
                make_job("3333333333333333", "install", "running", "2026-12-30T02:00:00Z", name="Running.dmg"),
                make_job("4444444444444444", "install", "done", "2026-12-30T03:00:00Z", name="Done.dmg"),
                make_job("6666666666666666", "install", "error", "2026-12-30T04:00:00Z", name="Failed Two.dmg"),
            ]
        )
        launch = FakeJobs(
            [
                make_job(
                    "5555555555555555",
                    "launch",
                    "error",
                    "2026-12-30T05:00:00Z",
                    app_id="aaaaaaaaaaaa",
                    error={"message": "Launch failed"},
                ),
                make_job(
                    "7777777777777777",
                    "launch",
                    "canceled",
                    "2026-12-30T05:30:00Z",
                    app_id="bbbbbbbbbbbb",
                ),
                make_job("8888888888888888", "launch", "running", "2026-12-30T06:00:00Z", app_id="cccccccccccc"),
                make_job(
                    "9999999999999999",
                    "launch",
                    "done",
                    "2026-12-30T07:00:00Z",
                    app_id="dddddddddddd",
                    result={"app": {"name": "Done App"}},
                ),
            ]
        )
        context = FakeContext(install, launch, apps=[{"id": "aaaaaaaaaaaa", "name": "App One"}])

        with self._patched(context):
            code, out, err = self._run(["jobs", "retry", "2222222222222222", "--json"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["job"]["id"], "fedcba9876543210")
        self.assertEqual(payload["job"]["status"], "running")
        self.assertEqual(install.retry_calls, 1)
        self.assertEqual(launch.retry_calls, 0)
        self.assertTrue(context.closed)

        context.closed = False
        with self._patched(context):
            code, out, err = self._run(["jobs", "retry", "6666666666666666"])
        self.assertEqual(code, 0, err)
        self.assertIn("Retried Failed Two.dmg as job ", out)
        self.assertEqual(install.retry_calls, 2)
        self.assertTrue(context.closed)

        context.closed = False
        with self._patched(context):
            code, out, err = self._run(["jobs", "retry", "3333333333333333", "--json"])
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertEqual(payload["error"]["code"], "job_running")
        self.assertIn("running now", payload["error"]["message"])
        self.assertEqual(install.retry_calls, 2)
        self.assertTrue(context.closed)

        context.closed = False
        with self._patched(context):
            code, out, err = self._run(["jobs", "retry", "5555555555555555", "--json"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["job"]["kind"], "launch")
        self.assertEqual(payload["job"]["app_id"], "aaaaaaaaaaaa")
        self.assertEqual(payload["job"]["status"], "running")
        self.assertEqual(launch.retry_calls, 1)
        self.assertEqual(install.retry_calls, 2)
        self.assertTrue(context.closed)

        context.closed = False
        with self._patched(context):
            code, out, err = self._run(["jobs", "retry", "7777777777777777"])
        self.assertEqual(code, 0, err)
        self.assertIn("Retried ", out)
        self.assertIn("as job ", out)
        self.assertEqual(launch.retry_calls, 2)
        self.assertTrue(context.closed)

        context.closed = False
        with self._patched(context):
            code, out, err = self._run(["jobs", "retry", "8888888888888888", "--json"])
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertEqual(payload["error"]["code"], "job_running")
        self.assertIn("launch is running now", payload["error"]["message"])
        self.assertEqual(launch.retry_calls, 2)
        self.assertTrue(context.closed)

        for job_id in ("4444444444444444", "9999999999999999"):
            context.closed = False
            with self._patched(context):
                code, out, err = self._run(["jobs", "retry", job_id, "--json"])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)["error"]["code"], "job_not_retryable")
            self.assertTrue(context.closed)
        self.assertEqual(install.retry_calls, 2)
        self.assertEqual(launch.retry_calls, 2)

        context.closed = False
        with self._patched(context):
            code, out, err = self._run(["jobs", "retry", "0000000000000000", "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["error"]["code"], "job_not_found")
        self.assertTrue(context.closed)

    def test_jobs_retry_local_uses_real_launch_manager_and_refuses_running(self):
        gate = threading.Event()
        reached = threading.Event()
        cancel_reached = threading.Event()
        calls: list[str] = []

        def fake_launch(app_id, *, progress=None, cancel_event=None):
            calls.append(app_id)
            progress({"phase": "checking", "message": "Checking the Mac connection…"})
            if len(calls) == 1:
                raise AppError("Temporary launch error.", code="launch_failed", status=502)
            if len(calls) == 2:
                reached.set()
                gate.wait(5)
            if len(calls) == 3:
                cancel_reached.set()
                if cancel_event is not None and cancel_event.wait(3):
                    raise AppError("The launch was canceled.", code="launch_canceled", status=409)
            return {"app": {"id": app_id, "name": "App One"}, "installed_now": False, "started_vm": False}

        launch_jobs = LaunchJobManager(SimpleNamespace(launch=fake_launch), self.home)
        failed = launch_jobs.wait(launch_jobs.start("aaaaaaaaaaaa")["id"], 5)
        self.assertEqual(failed["status"], "error")
        context = SimpleNamespace(install_jobs=FakeJobs([]), launch_jobs=launch_jobs, closed=False)

        def close():
            context.closed = True

        context.close = close
        try:
            with self._patched(context):
                code, out, err = self._run(["jobs", "retry", failed["id"], "--json"])
            self.assertEqual(code, 0, err)
            payload = json.loads(out)
            self.assertTrue(payload["ok"])
            retried_id = payload["job"]["id"]
            self.assertNotEqual(retried_id, failed["id"])
            self.assertEqual(payload["job"]["app_id"], "aaaaaaaaaaaa")
            self.assertTrue(context.closed)
            self.assertTrue(reached.wait(2))

            context.closed = False
            with self._patched(context):
                code, out, err = self._run(["jobs", "retry", retried_id, "--json"])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)["error"]["code"], "job_running")
            self.assertEqual(calls, ["aaaaaaaaaaaa", "aaaaaaaaaaaa"])
            self.assertTrue(context.closed)
            gate.set()
            done = launch_jobs.wait(retried_id, 5)
            self.assertEqual(done["status"], "done")
            self.assertEqual(calls, ["aaaaaaaaaaaa", "aaaaaaaaaaaa"])

            third = launch_jobs.start("aaaaaaaaaaaa")
            self.assertTrue(cancel_reached.wait(2))
            self.assertTrue(launch_jobs.cancel(third["id"]))
            canceled = launch_jobs.wait(third["id"], 5)
            self.assertEqual(canceled["status"], "canceled")
            context.closed = False
            with self._patched(context):
                code, out, err = self._run(["jobs", "retry", third["id"], "--json"])
            self.assertEqual(code, 0, err)
            payload = json.loads(out)
            self.assertEqual(payload["job"]["kind"], "launch")
            self.assertEqual(payload["job"]["app_id"], "aaaaaaaaaaaa")
            self.assertEqual(calls, ["aaaaaaaaaaaa", "aaaaaaaaaaaa", "aaaaaaaaaaaa", "aaaaaaaaaaaa"])
            final = launch_jobs.wait(payload["job"]["id"], 5)
            self.assertEqual(final["status"], "done")
        finally:
            gate.set()

    def test_jobs_show_local_prints_details_and_redacts_secrets_and_paths(self):
        (self.home / "config.json").write_text(
            json.dumps(
                {
                    "runtime": {"qemu": {"osk": "OSK-SECRET-VALUE"}},
                    "network": {
                        "proxy_url": "http://proxy.example:8080",
                        "proxy_username": "alice",
                        "proxy_password": "PROXY-SECRET-VALUE",
                    },
                }
            ),
            encoding="utf-8",
        )
        (self.home / "server_state.json").write_text(
            json.dumps({"access_key": "STATE-ACCESS-SECRET"}), encoding="utf-8"
        )
        local_path = str(self.home / "Secret Source.dmg")
        install = FakeJobs(
            [
                make_job(
                    "2222222222222222",
                    "install",
                    "error",
                    "2026-12-30T01:00:00Z",
                    name="Secret.dmg",
                    message="Failed",
                    steps=[f"Analyzing {local_path}", "Saved token=TOKEN-IN-TEXT"],
                    warnings=[],
                    app=None,
                    log_id="a" * 16,
                    session_id="bbbbbbbbbbbbbbbbbbbbbbbb",
                    error={
                        "code": "install_failed",
                        "message": (
                            "Failed at C:\\Users\\Alice\\Secret.dmg password=PASSWORD-IN-TEXT "
                            "Authorization: Bearer AUTH-LEAK-1 access_token=ACCESS-LEAK-2 client_secret=CLIENT-LEAK-3 "
                            "C:/Users/Alice/Forward.dmg /tmp/My Folder/Spaced.dmg "
                            "C:\\Users\\Alice\\My Folder\\Windows Spaced.dmg"
                        ),
                        "status": 500,
                        "data": {
                            "session_id": "cccccccccccccccccccccccc",
                            "proxy_password": "PROXY-SECRET-VALUE",
                            "path": "/home/alice/Private/Secret.dmg",
                            "note": "OSK-SECRET-VALUE ENV-TOKEN-SECRET STATE-ACCESS-SECRET",
                        },
                    },
                ),
                make_job(
                    "3333333333333333",
                    "install",
                    "done",
                    "2026-12-30T02:00:00Z",
                    name="Done.dmg",
                    message="Installed",
                    steps=["Checking Done.dmg…", "Installing Demo App…"],
                    app={"id": "abcdef012345", "name": "Demo App", "app_dir": "App"},
                    warnings=["Sample warning"],
                    log_id="b" * 16,
                ),
            ]
        )
        launch = FakeJobs(
            [
                make_job(
                    "4444444444444444",
                    "launch",
                    "done",
                    "2026-12-30T03:00:00Z",
                    app_id="aaaaaaaaaaaa",
                    message="Launched",
                    steps=["Checking the Mac connection…", "Opening App One on the Mac…"],
                    result={"app": {"id": "aaaaaaaaaaaa", "name": "App One"}, "installed_now": True},
                )
            ]
        )
        context = FakeContext(install, launch, apps=[{"id": "aaaaaaaaaaaa", "name": "App One"}])
        with mock.patch.dict(
            os.environ,
            {"MACRUNNER_HOME": str(self.home), "MACRUNNER_TEST_TOKEN": "ENV-TOKEN-SECRET"},
        ):
            context.closed = False
            with self._patched(context):
                code, out, err = self._run(["jobs", "show", "2222222222222222", "--json"])
            self.assertEqual(code, 0, err)
            payload = json.loads(out)
            self.assertTrue(payload["ok"])
            job = payload["job"]
            self.assertEqual(job["id"], "2222222222222222")
            self.assertEqual(job["error"]["code"], "install_failed")
            self.assertEqual(job["error"]["status"], 500)
            self.assertEqual(len(job["steps"]), 2)
            self.assertEqual(job["log_export"]["log_id"], "a" * 16)
            self.assertEqual(job["log_export"]["url"], f"/api/install/logs/{'a' * 16}/export")
            self.assertEqual(job["log_export"]["command"], f"macrunner logs --export {'a' * 16} -o install.log")
            self.assertEqual(job["session_id"], "***")
            self.assertIsNone(job["result"])
            text_secrets = (
                "TOKEN-IN-TEXT",
                "PASSWORD-IN-TEXT",
                "AUTH-LEAK-1",
                "ACCESS-LEAK-2",
                "CLIENT-LEAK-3",
                "/home/alice/Private/Secret.dmg",
                "C:\\Users\\Alice\\Secret.dmg",
                "C:/Users/Alice/Forward.dmg",
                "/tmp/My Folder/Spaced.dmg",
                "C:\\Users\\Alice\\My Folder\\Windows Spaced.dmg",
            )
            for secret in (
                "OSK-SECRET-VALUE",
                "PROXY-SECRET-VALUE",
                "ENV-TOKEN-SECRET",
                "STATE-ACCESS-SECRET",
                "bbbbbbbbbbbbbbbbbbbbbbbb",
                "cccccccccccccccccccccccc",
                local_path,
                str(self.home),
                *text_secrets,
            ):
                self.assertNotIn(secret, out)
            self.assertIn("access_token=***", out)
            self.assertIn("client_secret=***", out)
            self.assertIn("Authorization: ***", out)
            self.assertTrue(context.closed)

            context.closed = False
            with self._patched(context):
                code, out, err = self._run(["jobs", "show", "2222222222222222"])
            self.assertEqual(code, 0, err)
            for marker in (
                "Steps:",
                "Analyzing [local path]",
                "Result:",
                "Error:",
                "install_failed",
                "Log export:",
                f"macrunner logs --export {'a' * 16} -o install.log",
                f"/api/install/logs/{'a' * 16}/export",
            ):
                self.assertIn(marker, out)
            for secret in (
                "OSK-SECRET-VALUE",
                "PROXY-SECRET-VALUE",
                "ENV-TOKEN-SECRET",
                "STATE-ACCESS-SECRET",
                local_path,
                *text_secrets,
            ):
                self.assertNotIn(secret, out)
            self.assertTrue(context.closed)

            context.closed = False
            with self._patched(context):
                code, out, err = self._run(["jobs", "show", "3333333333333333", "--json"])
            self.assertEqual(code, 0, err)
            job = json.loads(out)["job"]
            self.assertEqual(job["result"]["app"]["name"], "Demo App")
            self.assertEqual(job["result"]["warnings"], ["Sample warning"])
            self.assertEqual(job["log_export"]["log_id"], "b" * 16)
            self.assertTrue(context.closed)

            context.closed = False
            with self._patched(context):
                code, out, err = self._run(["jobs", "show", "4444444444444444"])
            self.assertEqual(code, 0, err)
            for marker in (
                "Kind: launch",
                "Name: App One",
                "Steps:",
                "Checking the Mac connection…",
                "Result:",
                "installed_now",
                "Error:",
                "None",
                "Log export: none",
            ):
                self.assertIn(marker, out)
            self.assertTrue(context.closed)

            context.closed = False
            with self._patched(context):
                code, out, err = self._run(["jobs", "show", "4444444444444444", "--json"])
            self.assertEqual(code, 0, err)
            job = json.loads(out)["job"]
            self.assertEqual(job["kind"], "launch")
            self.assertEqual(job["steps"], ["Checking the Mac connection…", "Opening App One on the Mac…"])
            self.assertTrue(job["result"]["installed_now"])
            self.assertIsNone(job["log_export"])
            self.assertTrue(context.closed)

            context.closed = False
            with self._patched(context):
                code, out, err = self._run(["jobs", "show", "0000000000000000", "--json"])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)["error"]["code"], "job_not_found")
            self.assertTrue(context.closed)

    def test_jobs_retry_local_uses_real_install_manager(self):
        uploads = UploadStore(self.home)
        calls: list[Path] = []

        def install_path(path, **kwargs):
            calls.append(Path(path))
            if len(calls) == 1:
                raise AppError("Temporary install error.", code="install_failed", status=500)
            return {
                "app": {"id": "abcdef012345", "name": "Demo App", "bundle_name": "Demo.app"},
                "warnings": [],
                "log_id": "a" * 16,
            }

        manager = InstallJobManager(uploads, SimpleNamespace(install_path=install_path), self.home)
        session = uploads.create("file", "Retry.dmg")
        session_id = str(session["session_id"])
        data = b"retry-data"
        uploads.write_chunk(session_id, None, 0, io.BytesIO(data), len(data), total=len(data))
        failed = manager.wait(manager.start(session_id)["id"], 5)
        self.assertEqual(failed["status"], "error")
        self.assertTrue(failed["retryable"])
        context = SimpleNamespace(install_jobs=manager, launch_jobs=FakeJobs([]), closed=False)

        def close():
            context.closed = True

        context.close = close
        with self._patched(context):
            code, out, err = self._run(["jobs", "retry", failed["id"], "--json"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertNotEqual(payload["job"]["id"], failed["id"])
        self.assertEqual(manager.wait(payload["job"]["id"], 5)["status"], "done")
        self.assertEqual(len(calls), 2)
        self.assertTrue(context.closed)

    def test_jobs_cancel_local_uses_real_launch_manager(self):
        reached = threading.Event()

        def fake_launch(app_id, *, progress=None, cancel_event=None):
            reached.set()
            if cancel_event is not None and cancel_event.wait(3):
                raise AppError("The launch was canceled.", code="launch_canceled", status=409)
            return {"app": {"id": app_id, "name": "App One"}, "installed_now": False, "started_vm": False}

        launch_jobs = LaunchJobManager(SimpleNamespace(launch=fake_launch), self.home)
        started = launch_jobs.start("aaaaaaaaaaaa")
        self.assertTrue(reached.wait(2))
        context = SimpleNamespace(install_jobs=FakeJobs([]), launch_jobs=launch_jobs, closed=False)

        def close():
            context.closed = True

        context.close = close
        with self._patched(context):
            code, out, err = self._run(["jobs", "cancel", started["id"], "--yes", "--json"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["canceled"])
        self.assertTrue(context.closed)
        finished = launch_jobs.wait(started["id"], 5)
        self.assertEqual(finished["status"], "canceled")

    def test_jobs_wait_local_streams_steps_and_reports_done_install(self):
        snapshots = [
            make_job(
                "1111111111111111",
                "install",
                "running",
                "2026-12-30T01:00:00Z",
                name="Demo.dmg",
                message="Checking Demo.dmg…",
                steps=["Checking Demo.dmg…"],
            ),
            make_job(
                "1111111111111111",
                "install",
                "running",
                "2026-12-30T01:00:00Z",
                name="Demo.dmg",
                message="Installing Demo App…",
                steps=["Checking Demo.dmg…", "Installing Demo App…"],
            ),
            make_job(
                "1111111111111111",
                "install",
                "done",
                "2026-12-30T01:00:00Z",
                name="Demo.dmg",
                message="Installed",
                steps=["Checking Demo.dmg…", "Installing Demo App…", "Installed Demo App"],
                app={"id": "abcdef012345", "name": "Demo App", "version": "1.0"},
                warnings=["Sample warning"],
                log_id="a" * 16,
            ),
        ]
        install = ScriptedJobs(snapshots)
        context = FakeContext(install, FakeJobs([]))
        with mock.patch("macrunner.cli.time.sleep", return_value=None), self._patched(context):
            code, out, err = self._run(["jobs", "wait", "1111111111111111"])
        self.assertEqual(code, 0, err)
        for step in ("Checking Demo.dmg…", "Installing Demo App…", "Installed Demo App"):
            self.assertEqual(err.count(step), 1, step)
        self.assertLess(err.index("Checking Demo.dmg…"), err.index("Installing Demo App…"))
        self.assertLess(err.index("Installing Demo App…"), err.index("Installed Demo App"))
        for marker in (
            "Job 1111111111111111 done: Demo.dmg",
            "Installed: Demo App 1.0",
            "App ID: abcdef012345",
            "Warning: Sample warning",
            f"Log export: macrunner logs --export {'a' * 16} -o install.log",
        ):
            self.assertIn(marker, out)
        self.assertTrue(context.closed)

        context.install_jobs = ScriptedJobs([snapshots[-1]])
        context.closed = False
        with mock.patch("macrunner.cli.time.sleep", return_value=None), self._patched(context):
            code, out, err = self._run(["jobs", "wait", "1111111111111111", "--json"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["job"]["kind"], "install")
        self.assertEqual(payload["job"]["result"]["app"]["name"], "Demo App")
        self.assertEqual(payload["job"]["result"]["warnings"], ["Sample warning"])
        self.assertEqual(err.count("Installed Demo App"), 1)
        self.assertTrue(context.closed)

    def test_jobs_wait_local_streams_steps_and_reports_done_launch(self):
        launch = ScriptedJobs(
            [
                make_job(
                    "2222222222222222",
                    "launch",
                    "running",
                    "2026-12-30T02:00:00Z",
                    app_id="aaaaaaaaaaaa",
                    message="Checking the Mac connection…",
                    steps=["Checking the Mac connection…"],
                ),
                make_job(
                    "2222222222222222",
                    "launch",
                    "done",
                    "2026-12-30T02:00:00Z",
                    app_id="aaaaaaaaaaaa",
                    message="Launched",
                    steps=["Checking the Mac connection…", "Opening App One on the Mac…"],
                    result={
                        "app": {"id": "aaaaaaaaaaaa", "name": "App One"},
                        "installed_now": True,
                        "started_vm": False,
                    },
                ),
            ]
        )
        context = FakeContext(FakeJobs([]), launch, apps=[{"id": "aaaaaaaaaaaa", "name": "App One"}])
        with mock.patch("macrunner.cli.time.sleep", return_value=None), self._patched(context):
            code, out, err = self._run(["jobs", "wait", "2222222222222222"])
        self.assertEqual(code, 0, err)
        self.assertEqual(err.count("Checking the Mac connection…"), 1)
        self.assertEqual(err.count("Opening App One on the Mac…"), 1)
        for marker in (
            "Job 2222222222222222 done: App One",
            "The app was copied to the Mac first.",
            "Launch request accepted for App One.",
        ):
            self.assertIn(marker, out)
        self.assertTrue(context.closed)

        context.launch_jobs = ScriptedJobs([launch.snapshots[-1]])
        context.closed = False
        with mock.patch("macrunner.cli.time.sleep", return_value=None), self._patched(context):
            code, out, err = self._run(["jobs", "wait", "2222222222222222", "--json"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)["job"]
        self.assertEqual(payload["kind"], "launch")
        self.assertEqual(payload["result"]["app"]["name"], "App One")
        self.assertIsNone(payload["log_export"])
        self.assertTrue(context.closed)

    def test_jobs_wait_local_uses_real_install_manager(self):
        uploads = UploadStore(self.home)
        gate = threading.Event()

        def install_path(path, *, log=None, progress=None, cancel=None, **kwargs):
            if callable(log):
                log("Checking Wait.dmg…")
            gate.wait(5)
            if callable(progress):
                progress(0.5, "Installing Demo App…")
            return {
                "app": {"id": "abcdef012345", "name": "Demo App", "bundle_name": "Demo.app"},
                "warnings": [],
                "log_id": "a" * 16,
            }

        manager = InstallJobManager(uploads, SimpleNamespace(install_path=install_path), self.home)
        session = uploads.create("file", "Wait.dmg")
        session_id = str(session["session_id"])
        uploads.write_chunk(session_id, None, 0, io.BytesIO(b"wait-data"), 9, total=9)
        started = manager.start(session_id)
        timer = threading.Timer(0.15, gate.set)
        timer.start()
        context = SimpleNamespace(
            install_jobs=manager,
            launch_jobs=FakeJobs([]),
            library=SimpleNamespace(list_apps=lambda: []),
            closed=False,
        )

        def close():
            context.closed = True

        context.close = close
        try:
            with self._patched(context):
                code, out, err = self._run(["jobs", "wait", started["id"], "--timeout", "5"])
        finally:
            gate.set()
            timer.cancel()
        self.assertEqual(code, 0, err)
        self.assertEqual(err.count("Checking Wait.dmg…"), 1)
        self.assertEqual(err.count("Installing Demo App…"), 1)
        self.assertIn(f"Job {started['id']} done: Wait.dmg", out)
        self.assertIn("Installed: Demo App", out)
        self.assertTrue(context.closed)
        final = manager.status(started["id"])
        self.assertEqual(final["status"], "done")

    def test_jobs_wait_local_uses_real_launch_manager(self):
        gate = threading.Event()

        def fake_launch(app_id, *, progress=None, cancel_event=None):
            progress({"phase": "checking", "message": "Checking the Mac connection…"})
            gate.wait(5)
            progress({"phase": "launching", "message": "Opening App One on the Mac…"})
            return {"app": {"id": app_id, "name": "App One"}, "installed_now": False, "started_vm": False}

        launch_jobs = LaunchJobManager(SimpleNamespace(launch=fake_launch), self.home)
        started = launch_jobs.start("aaaaaaaaaaaa")
        timer = threading.Timer(0.15, gate.set)
        timer.start()
        context = SimpleNamespace(
            install_jobs=FakeJobs([]),
            launch_jobs=launch_jobs,
            library=SimpleNamespace(list_apps=lambda: [{"id": "aaaaaaaaaaaa", "name": "App One"}]),
            closed=False,
        )

        def close():
            context.closed = True

        context.close = close
        try:
            with self._patched(context):
                code, out, err = self._run(["jobs", "wait", started["id"], "--timeout", "5"])
        finally:
            gate.set()
            timer.cancel()
        self.assertEqual(code, 0, err)
        self.assertIn("Checking the Mac connection…", err)
        self.assertIn("Opening App One on the Mac…", err)
        self.assertIn("Launch request accepted for App One.", out)
        self.assertTrue(context.closed)

    def test_jobs_wait_local_exits_nonzero_on_error_cancel_timeout_and_missing(self):
        error_job = make_job(
            "3333333333333333",
            "install",
            "error",
            "2026-12-30T03:00:00Z",
            name="Failed.dmg",
            message="Failed",
            steps=["Checking Failed.dmg…", "Installing Demo App…"],
            error={"code": "install_failed", "message": "The disk is full.", "status": 507, "log_id": "b" * 16},
            log_id="b" * 16,
        )
        context = FakeContext(FakeJobs([error_job]), FakeJobs([]))
        with self._patched(context):
            code, out, err = self._run(["jobs", "wait", "3333333333333333"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("Checking Failed.dmg…", err)
        self.assertIn("Error: The disk is full.", err)
        self.assertIn(f"Install log: {'b' * 16}", err)
        self.assertTrue(context.closed)

        context.closed = False
        with self._patched(context):
            code, out, err = self._run(["jobs", "wait", "3333333333333333", "--json"])
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error"]["code"], "install_failed")
        self.assertEqual(payload["error"]["message"], "The disk is full.")
        self.assertEqual(err.count("Checking Failed.dmg…"), 1)
        self.assertTrue(context.closed)

        canceled = make_job(
            "4444444444444444",
            "launch",
            "canceled",
            "2026-12-30T04:00:00Z",
            app_id="aaaaaaaaaaaa",
            message="Canceled",
        )
        context = FakeContext(FakeJobs([]), FakeJobs([canceled]))
        with self._patched(context):
            code, out, err = self._run(["jobs", "wait", "4444444444444444", "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["error"]["code"], "launch_canceled")
        self.assertTrue(context.closed)

        running = make_job(
            "5555555555555555",
            "install",
            "running",
            "2026-12-30T05:00:00Z",
            name="Slow.dmg",
            steps=["Still working"],
        )
        context = FakeContext(FakeJobs([running]), FakeJobs([]))
        with self._patched(context):
            started = time.monotonic()
            code, out, err = self._run(["jobs", "wait", "5555555555555555", "--timeout", "0.03", "--json"])
            elapsed = time.monotonic() - started
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertEqual(payload["error"]["code"], "job_wait_timeout")
        self.assertIn("still running", payload["error"]["message"])
        self.assertIn("Still working", err)
        self.assertLess(elapsed, 2.0)
        self.assertEqual(context.install_jobs.status("5555555555555555")["status"], "running")
        self.assertEqual(context.install_jobs.cancel_calls, 0)
        self.assertTrue(context.closed)

        context.closed = False
        with self._patched(context):
            code, out, err = self._run(["jobs", "wait", "0000000000000000", "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["error"]["code"], "job_not_found")
        self.assertTrue(context.closed)

    def test_jobs_wait_local_streams_steps_after_step_list_trims(self):
        first = [f"Step {index}" for index in range(60)]
        trimmed = [f"Step {index}" for index in range(1, 61)]
        install = ScriptedJobs(
            [
                make_job("8888888888888888", "install", "running", "2026-12-30T08:00:00Z", name="Long.dmg", steps=first),
                make_job("8888888888888888", "install", "done", "2026-12-30T08:00:00Z", name="Long.dmg", steps=trimmed, app={"id": "abcdef012345", "name": "Long App"}),
            ]
        )
        context = FakeContext(install, FakeJobs([]))
        with mock.patch("macrunner.cli.time.sleep", return_value=None), self._patched(context):
            code, out, err = self._run(["jobs", "wait", "8888888888888888", "--json"])
        self.assertEqual(code, 0, err)
        self.assertEqual(err.count("Step 0\n"), 1)
        self.assertEqual(err.count("Step 59\n"), 1)
        self.assertEqual(err.count("Step 60\n"), 1)
        self.assertLess(err.index("Step 59\n"), err.index("Step 60\n"))
        self.assertEqual(json.loads(out)["job"]["status"], "done")
        self.assertTrue(context.closed)

        previous = [f"Step {index}" for index in range(59)] + ["token=***"]
        shifted = [f"Step {index}" for index in range(1, 59)] + ["token=***", "token=***"]
        install = ScriptedJobs(
            [
                make_job("8888888888888888", "install", "running", "2026-12-30T08:30:00Z", name="Long.dmg", steps=previous),
                make_job("8888888888888888", "install", "done", "2026-12-30T08:30:00Z", name="Long.dmg", steps=shifted, app={"id": "abcdef012345", "name": "Long App"}),
            ]
        )
        context = FakeContext(install, FakeJobs([]))
        with mock.patch("macrunner.cli.time.sleep", return_value=None), self._patched(context):
            code, out, err = self._run(["jobs", "wait", "8888888888888888", "--json"])
        self.assertEqual(code, 0, err)
        self.assertEqual(err.count("token=***"), 2)
        self.assertEqual(json.loads(out)["job"]["status"], "done")
        self.assertTrue(context.closed)

    def test_jobs_wait_local_redacts_steps_and_errors(self):
        (self.home / "config.json").write_text(
            json.dumps(
                {
                    "network": {
                        "proxy_url": "http://proxy.example:8080",
                        "proxy_username": "alice",
                        "proxy_password": "WAIT-PROXY-SECRET",
                    }
                }
            ),
            encoding="utf-8",
        )
        local_path = str(self.home / "Private Folder" / "Secret.dmg")
        job = make_job(
            "6666666666666666",
            "install",
            "error",
            "2026-12-30T06:00:00Z",
            name="Secret.dmg",
            message="Failed",
            steps=[
                f"Reading {local_path}",
                "Saving token=WAIT-TOKEN-SECRET",
                "Checking proxy_password=WAIT-PROXY-SECRET",
            ],
            error={
                "code": "install_failed",
                "message": (
                    "Failed with key=WAIT-ACCESS-SECRET at C:\\Users\\Alice\\Secret.dmg "
                    "password=WAIT-PASSWORD-SECRET"
                ),
                "status": 500,
            },
        )
        context = FakeContext(FakeJobs([job]), FakeJobs([]))
        with mock.patch.dict(
            os.environ,
            {"MACRUNNER_HOME": str(self.home), "MACRUNNER_TEST_TOKEN": "WAIT-ACCESS-SECRET"},
        ):
            with self._patched(context):
                code, out, err = self._run(["jobs", "wait", "6666666666666666", "--json"])
        self.assertEqual(code, 1)
        combined = out + err
        for secret in (
            "WAIT-PROXY-SECRET",
            "WAIT-TOKEN-SECRET",
            "WAIT-ACCESS-SECRET",
            "WAIT-PASSWORD-SECRET",
            local_path,
            str(self.home),
            "C:\\Users\\Alice\\Secret.dmg",
        ):
            self.assertNotIn(secret, combined)
        self.assertIn("[local path]", err)
        self.assertIn("password=***", out)
        self.assertTrue(context.closed)

    def test_jobs_wait_local_reports_job_that_expires_mid_wait(self):
        class VanishingJobs(FakeJobs):
            def __init__(self, first: dict):
                super().__init__([first])
                self.status_calls = 0

            def status(self, job_id: str) -> dict | None:
                self.status_calls += 1
                if self.status_calls == 1:
                    return dict(self.jobs[0])
                return None

        running = make_job(
            "9999999999999999", "install", "running", "2026-12-30T09:00:00Z", name="Vanishing.dmg"
        )
        context = FakeContext(VanishingJobs(running), FakeJobs([]))
        with mock.patch("macrunner.cli.time.sleep", return_value=None), self._patched(context):
            code, out, err = self._run(["jobs", "wait", "9999999999999999", "--json"])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["error"]["code"], "job_not_found")
        self.assertTrue(context.closed)

    def test_jobs_wait_local_waits_multiple_ids_and_prints_one_line_per_job(self):
        done = make_job(
            "1111111111111111",
            "install",
            "done",
            "2026-12-30T01:00:00Z",
            name="Done.dmg",
            steps=["Installed"],
            app={"id": "abcdef012345", "name": "Done App"},
        )
        failed = make_job(
            "2222222222222222",
            "launch",
            "error",
            "2026-12-30T02:00:00Z",
            app_id="aaaaaaaaaaaa",
            message="Failed",
            error={"code": "launch_failed", "message": "The Mac did not answer.", "status": 502},
        )
        stuck = make_job(
            "3333333333333333",
            "install",
            "running",
            "2026-12-30T03:00:00Z",
            name="Stuck.dmg",
            message="Still working",
            steps=["Working on Stuck.dmg…"],
        )
        context = FakeContext(
            FakeJobs([done, stuck]),
            FakeJobs([failed]),
            apps=[{"id": "aaaaaaaaaaaa", "name": "App One"}],
        )
        with mock.patch("macrunner.cli.time.sleep", return_value=None), self._patched(context):
            started = time.monotonic()
            code, out, err = self._run(
                ["jobs", "wait", done["id"], failed["id"], stuck["id"], "--timeout", "0.05"]
            )
            elapsed = time.monotonic() - started
        self.assertEqual(code, 1)
        self.assertLess(elapsed, 2.0)
        lines = [line for line in out.splitlines() if line.strip()]
        self.assertEqual(len(lines), 3, out)
        self.assertIn(f"Job {done['id']} done: Done.dmg", out)
        self.assertIn(f"Job {failed['id']} error: App One - The Mac did not answer.", out)
        self.assertIn(f"Job {stuck['id']} running: Stuck.dmg", out)
        self.assertNotIn("Working on Stuck.dmg…", out)
        self.assertIn(f"[{stuck['id']}] Working on Stuck.dmg…", err)
        self.assertIn("Stopped waiting after 0.05 seconds.", err)
        self.assertTrue(context.closed)

        context.closed = False
        with mock.patch("macrunner.cli.time.sleep", return_value=None), self._patched(context):
            code, out, err = self._run(
                ["jobs", "wait", done["id"], failed["id"], stuck["id"], "--timeout", "0.05", "--json"]
            )
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertFalse(payload["ok"])
        self.assertEqual([job["id"] for job in payload["jobs"]], [done["id"], failed["id"], stuck["id"]])
        self.assertEqual([job["status"] for job in payload["jobs"]], ["done", "error", "running"])
        self.assertEqual(
            {(entry["id"], entry["code"]) for entry in payload["failures"]},
            {(failed["id"], "launch_failed"), (stuck["id"], "job_wait_timeout")},
        )
        self.assertEqual(payload["error"]["code"], "job_wait_timeout")
        self.assertTrue(out.lstrip().startswith("{"))
        self.assertTrue(context.closed)

    def test_jobs_wait_local_follows_multiple_running_jobs_to_completion(self):
        class FinishingJobs(FakeJobs):
            def __init__(self, first: dict, second: dict):
                super().__init__([first])
                self.snapshots = [first, second]
                self.calls = 0

            def status(self, job_id: str) -> dict | None:
                index = min(self.calls, len(self.snapshots) - 1)
                self.calls += 1
                return dict(self.snapshots[index])

        done = make_job("1111111111111111", "install", "done", "2026-12-30T01:00:00Z", name="Done.dmg")
        first = make_job(
            "2222222222222222",
            "launch",
            "running",
            "2026-12-30T02:00:00Z",
            app_id="aaaaaaaaaaaa",
            steps=["Checking the Mac connection…"],
        )
        second = make_job(
            "2222222222222222",
            "launch",
            "done",
            "2026-12-30T02:00:00Z",
            app_id="aaaaaaaaaaaa",
            steps=["Checking the Mac connection…", "Opening App One on the Mac…"],
            result={"app": {"id": "aaaaaaaaaaaa", "name": "App One"}, "started_vm": False, "installed_now": False},
        )
        context = FakeContext(FakeJobs([done]), FinishingJobs(first, second), apps=[{"id": "aaaaaaaaaaaa", "name": "App One"}])
        with mock.patch("macrunner.cli.time.sleep", return_value=None), self._patched(context):
            code, out, err = self._run(["jobs", "wait", done["id"], first["id"], "--json"])
        self.assertEqual(code, 0, err)
        payload = json.loads(out)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["failures"], [])
        self.assertEqual([job["status"] for job in payload["jobs"]], ["done", "done"])
        self.assertEqual(payload["error"] if "error" in payload else None, None)
        self.assertIn(f"[{first['id']}] Opening App One on the Mac…", err)
        self.assertTrue(context.closed)

    def test_jobs_wait_local_all_reports_every_saved_job_and_validates_flags(self):
        install = FakeJobs(
            [
                make_job("1111111111111111", "install", "done", "2026-12-30T01:00:00Z", name="Done.dmg"),
                make_job(
                    "3333333333333333",
                    "install",
                    "running",
                    "2026-12-30T03:00:00Z",
                    name="Stuck.dmg",
                    steps=["Working on Stuck.dmg…"],
                ),
            ]
        )
        launch = FakeJobs(
            [
                make_job(
                    "2222222222222222",
                    "launch",
                    "error",
                    "2026-12-30T02:00:00Z",
                    app_id="aaaaaaaaaaaa",
                    error={"code": "launch_failed", "message": "Failed launch.", "status": 500},
                )
            ]
        )
        context = FakeContext(install, launch, apps=[{"id": "aaaaaaaaaaaa", "name": "App One"}])
        with mock.patch("macrunner.cli.time.sleep", return_value=None), self._patched(context):
            code, out, err = self._run(["jobs", "wait", "--all", "--timeout", "0.05"])
        self.assertEqual(code, 1)
        lines = [line for line in out.splitlines() if line.strip()]
        self.assertEqual(len(lines), 3, out)
        self.assertLess(out.index("Stuck.dmg"), out.index("App One"))
        self.assertLess(out.index("App One"), out.index("Done.dmg"))
        self.assertIn("Job 3333333333333333 running: Stuck.dmg", out)
        self.assertIn("Job 2222222222222222 error: App One - Failed launch.", out)
        self.assertIn("Job 1111111111111111 done: Done.dmg", out)
        self.assertEqual(out.count("Working on Stuck.dmg…"), 0)
        self.assertIn("[3333333333333333] Working on Stuck.dmg…", err)

        context.closed = False
        with mock.patch("macrunner.cli.time.sleep", return_value=None), self._patched(context):
            code, out, err = self._run(["jobs", "wait", "--all", "--timeout", "0.05", "--json"])
        self.assertEqual(code, 1)
        payload = json.loads(out)
        self.assertFalse(payload["ok"])
        self.assertEqual([job["id"] for job in payload["jobs"]], ["3333333333333333", "2222222222222222", "1111111111111111"])
        self.assertEqual(payload["error"]["code"], "job_wait_timeout")

        empty_context = FakeContext(FakeJobs([]), FakeJobs([]))
        with self._patched(empty_context):
            code, out, err = self._run(["jobs", "wait", "--all"])
        self.assertEqual(code, 0, err)
        self.assertEqual(out.strip(), "No saved jobs.")
        empty_context.closed = False
        with self._patched(empty_context):
            code, out, err = self._run(["jobs", "wait", "--all", "--json"])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out), {"ok": True, "jobs": [], "failures": []})

        for argv in (["jobs", "wait", "--json"], ["jobs", "wait", "1111111111111111", "--all", "--json"]):
            code, out, err = self._run(argv)
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out)["error"]["code"], "bad_request")

    def test_new_commands_parse_and_help(self):
        parser = cli.build_parser()
        self.assertIn("jobs", cli.COMMANDS)
        self.assertIn("completion", cli.COMMANDS)
        list_args = parser.parse_args(["jobs", "list", "--kind", "launch", "--json"])
        self.assertEqual((list_args.jobs_command, list_args.kind, list_args.json), ("list", "launch", True))
        self.assertEqual(list_args.func, cli.cmd_jobs)
        clear_args = parser.parse_args(["jobs", "clear", "--yes", "--kind", "install"])
        self.assertEqual((clear_args.jobs_command, clear_args.kind, clear_args.yes), ("clear", "install", True))
        self.assertEqual(clear_args.func, cli.cmd_jobs)
        self.assertTrue(parser.parse_args(["jobs", "clear", "-y"]).yes)
        retry_args = parser.parse_args(["jobs", "retry", "0123456789abcdef", "--json"])
        self.assertEqual((retry_args.jobs_command, retry_args.id, retry_args.json), ("retry", "0123456789abcdef", True))
        self.assertEqual(retry_args.func, cli.cmd_jobs)
        cancel_args = parser.parse_args(["jobs", "cancel", "0123456789abcdef", "--yes", "--json"])
        self.assertEqual(
            (cancel_args.jobs_command, cancel_args.id, cancel_args.yes, cancel_args.json),
            ("cancel", "0123456789abcdef", True, True),
        )
        self.assertEqual(cancel_args.func, cli.cmd_jobs)
        show_args = parser.parse_args(["jobs", "show", "0123456789abcdef", "--json"])
        self.assertEqual((show_args.jobs_command, show_args.id, show_args.json), ("show", "0123456789abcdef", True))
        self.assertEqual(show_args.func, cli.cmd_jobs)
        wait_args = parser.parse_args(["jobs", "wait", "0123456789abcdef", "--timeout", "2.5", "--json"])
        self.assertEqual(
            (wait_args.jobs_command, wait_args.ids, wait_args.timeout, wait_args.json, wait_args.all),
            ("wait", ["0123456789abcdef"], 2.5, True, False),
        )
        self.assertEqual(wait_args.func, cli.cmd_jobs)
        multi_args = parser.parse_args(["jobs", "wait", "1111111111111111", "2222222222222222", "--all"])
        self.assertEqual(
            (multi_args.ids, multi_args.all, multi_args.func),
            (["1111111111111111", "2222222222222222"], True, cli.cmd_jobs),
        )
        self.assertIsNone(parser.parse_args(["jobs", "wait", "0123456789abcdef"]).timeout)
        queue_wait_args = parser.parse_args(["queue", "wait", "0123456789abcdef", "--timeout", "3", "--json"])
        self.assertEqual(
            (queue_wait_args.queue_command, queue_wait_args.item, queue_wait_args.timeout, queue_wait_args.json),
            ("wait", "0123456789abcdef", 3.0, True),
        )
        self.assertEqual(queue_wait_args.func, cli.cmd_queue)
        for bad in ("0", "-1", "soon"):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
                parser.parse_args(["queue", "wait", "0123456789abcdef", "--timeout", bad])
            self.assertEqual(caught.exception.code, 2)
        for bad in ("0", "-1", "soon", "inf", "nan"):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as caught:
                parser.parse_args(["jobs", "wait", "0123456789abcdef", "--timeout", bad])
            self.assertEqual(caught.exception.code, 2)
        completion_args = parser.parse_args(["completion", "zsh"])
        self.assertEqual(completion_args.shell, "zsh")
        self.assertEqual(completion_args.func, cli.cmd_completion)
        self.assertEqual(parser.parse_args(["completion", "powershell"]).shell, "powershell")
        remove_args = parser.parse_args(["queue", "remove", "0123456789abcdef", "--yes", "--json"])
        self.assertEqual((remove_args.queue_command, remove_args.item, remove_args.yes, remove_args.json), ("remove", "0123456789abcdef", True, True))
        self.assertEqual(remove_args.func, cli.cmd_queue)
        prune_args = parser.parse_args(["queue", "prune", "--finished", "--yes", "--json"])
        self.assertEqual(
            (prune_args.queue_command, prune_args.finished, prune_args.yes, prune_args.json),
            ("prune", True, True, True),
        )
        self.assertEqual(prune_args.func, cli.cmd_queue)
        self.assertTrue(parser.parse_args(["queue", "prune", "--finished", "-y"]).yes)

        jobs_help = io.StringIO()
        with redirect_stdout(jobs_help), self.assertRaises(SystemExit) as caught:
            parser.parse_args(["jobs", "--help"])
        self.assertEqual(caught.exception.code, 0)
        for marker in ("list", "show", "wait", "clear", "retry", "cancel", "Uses the running MacRunner server when it is up."):
            self.assertIn(marker, jobs_help.getvalue())
        queue_help = io.StringIO()
        with redirect_stdout(queue_help), self.assertRaises(SystemExit) as caught:
            parser.parse_args(["queue", "--help"])
        self.assertEqual(caught.exception.code, 0)
        for marker in ("remove", "prune"):
            self.assertIn(marker, queue_help.getvalue())


if __name__ == "__main__":
    unittest.main()
