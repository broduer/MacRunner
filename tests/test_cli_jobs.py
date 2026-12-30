"""Tests for saved job CLI commands and their local fallback."""

from __future__ import annotations

import io
import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from macrunner import cli
from macrunner.launchjobs import LaunchJobManager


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

    def list(self, active_only: bool = False) -> list[dict]:
        self.list_calls += 1
        return [dict(job) for job in self.jobs if not active_only or job.get("status") == "running"]

    def clear_history(self) -> dict:
        self.clear_calls += 1
        kept = [job for job in self.jobs if job.get("status") == "running"]
        cleared = len(self.jobs) - len(kept)
        self.jobs = kept
        return {"cleared": cleared, "kept": len(kept)}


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
        completion_args = parser.parse_args(["completion", "zsh"])
        self.assertEqual(completion_args.shell, "zsh")
        self.assertEqual(completion_args.func, cli.cmd_completion)
        remove_args = parser.parse_args(["queue", "remove", "0123456789abcdef", "--yes", "--json"])
        self.assertEqual((remove_args.queue_command, remove_args.item, remove_args.yes, remove_args.json), ("remove", "0123456789abcdef", True, True))
        self.assertEqual(remove_args.func, cli.cmd_queue)

        jobs_help = io.StringIO()
        with redirect_stdout(jobs_help), self.assertRaises(SystemExit) as caught:
            parser.parse_args(["jobs", "--help"])
        self.assertEqual(caught.exception.code, 0)
        for marker in ("list", "clear", "Uses the running MacRunner server when it is up."):
            self.assertIn(marker, jobs_help.getvalue())
        queue_help = io.StringIO()
        with redirect_stdout(queue_help), self.assertRaises(SystemExit) as caught:
            parser.parse_args(["queue", "--help"])
        self.assertEqual(caught.exception.code, 0)
        self.assertIn("remove", queue_help.getvalue())


if __name__ == "__main__":
    unittest.main()
