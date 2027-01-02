"""Background launch jobs with progress, saved state, and cancel."""

from __future__ import annotations

import inspect
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from .access import SCOPE_FULL, record_scope
from .util import AppError, atomic_write_json, now_iso, read_json

JOB_ID_RE = re.compile(r"^[a-f0-9]{16}$")
JOB_MAX_AGE_SECONDS = 3600
JOB_MAX_RECORDS = 50
JOB_STATUSES = ("running", "done", "error", "canceled")
PHASE_PROGRESS = {
    "starting_vm": 0.05,
    "waiting_ssh": 0.10,
    "checking": 0.12,
    "packing": 0.20,
    "copying": 0.25,
    "installing": 0.85,
    "launching": 0.94,
}
COPY_PROGRESS_START = 0.25
COPY_PROGRESS_SPAN = 0.60


def _launch_accepts_cancel(runtime: Any) -> bool:
    try:
        params = inspect.signature(runtime.launch).parameters
    except (TypeError, ValueError):
        return False
    return "cancel_event" in params


class LaunchJobManager:
    def __init__(self, runtime: Any, data_dir: Path | str | None = None):
        self.runtime = runtime
        self._lock = threading.RLock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        self.data_dir = Path(data_dir) if data_dir is not None else None
        self.jobs_path = (self.data_dir / "launch_jobs.json") if self.data_dir is not None else None
        self._load_jobs()

    # ---- saved state ----------------------------------------------------

    def _load_jobs(self) -> None:
        if self.jobs_path is None:
            return
        raw = read_json(self.jobs_path, None)
        entries = raw.get("jobs") if isinstance(raw, dict) else raw
        if not isinstance(entries, list):
            return
        changed = False
        now = time.time()
        with self._lock:
            for entry in entries:
                if not isinstance(entry, dict):
                    continue
                job_id = str(entry.get("id") or "")
                app_id = str(entry.get("app_id") or "")
                if not JOB_ID_RE.fullmatch(job_id) or not app_id or job_id in self._jobs:
                    continue
                status = str(entry.get("status") or "")
                if status not in JOB_STATUSES:
                    continue
                job: dict[str, Any] = {
                    "id": job_id,
                    "app_id": app_id,
                    "status": status,
                    "phase": str(entry.get("phase") or status),
                    "progress": float(entry.get("progress") or 0.0),
                    "message": str(entry.get("message") or ""),
                    "steps": list(entry.get("steps") or [])[:60] if isinstance(entry.get("steps"), list) else [],
                    "bytes_done": max(0, int(entry.get("bytes_done") or 0)),
                    "bytes_total": max(0, int(entry.get("bytes_total") or 0)),
                    "started_at": entry.get("started_at") or now_iso(),
                    "updated_at": entry.get("updated_at") or now_iso(),
                    "finished_at": entry.get("finished_at"),
                    "error": entry.get("error") if isinstance(entry.get("error"), dict) else None,
                    "result": entry.get("result") if isinstance(entry.get("result"), dict) else None,
                    "scope": record_scope(entry),
                    "_finished_ts": entry.get("finished_ts"),
                    "_cancel_requested": False,
                }
                if status == "running":
                    job.update(
                        {
                            "status": "error",
                            "phase": "error",
                            "message": "Launch interrupted",
                            "error": {
                                "code": "launch_interrupted",
                                "message": "MacRunner restarted while this launch was running. Try again.",
                                "status": 500,
                            },
                            "finished_at": now_iso(),
                            "updated_at": now_iso(),
                            "_finished_ts": now,
                        }
                    )
                    changed = True
                if job["_finished_ts"] is None and status != "running":
                    job["_finished_ts"] = now
                self._jobs[job_id] = job
            if self._prune_locked():
                changed = True
            if changed:
                self._save_locked()

    def _serialize_job(self, job: dict[str, Any]) -> dict[str, Any]:
        record = {key: value for key, value in job.items() if not key.startswith("_")}
        record["finished_ts"] = job.get("_finished_ts")
        return record

    def _save_locked(self) -> None:
        if self.jobs_path is None:
            return
        try:
            self.jobs_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(
                self.jobs_path,
                {
                    "version": 1,
                    "updated_at": now_iso(),
                    "jobs": [self._serialize_job(job) for job in self._jobs.values()],
                },
            )
        except OSError:
            pass

    def _public(self, job: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": job["id"],
            "kind": "launch",
            "app_id": job.get("app_id", ""),
            "status": job["status"],
            "phase": job.get("phase", ""),
            "progress": float(job.get("progress") or 0.0),
            "message": job.get("message", ""),
            "steps": list(job.get("steps") or []),
            "bytes_done": int(job.get("bytes_done") or 0),
            "bytes_total": int(job.get("bytes_total") or 0),
            "started_at": job.get("started_at"),
            "updated_at": job.get("updated_at"),
            "finished_at": job.get("finished_at"),
            "error": job.get("error"),
            "result": job.get("result"),
            "cancel_requested": bool(job.get("_cancel_requested")),
            "scope": record_scope(job),
        }

    def _prune_locked(self) -> bool:
        changed = False
        cutoff = time.time() - JOB_MAX_AGE_SECONDS
        for job_id, job in list(self._jobs.items()):
            finished = job.get("_finished_ts")
            if finished is not None and finished < cutoff:
                thread = self._threads.get(job_id)
                if thread is None or not thread.is_alive():
                    self._jobs.pop(job_id, None)
                    self._threads.pop(job_id, None)
                    changed = True
        finished_jobs = sorted(
            (job for job in self._jobs.values() if job.get("status") != "running"),
            key=lambda job: str(job.get("started_at") or ""),
        )
        excess = len(finished_jobs) - JOB_MAX_RECORDS
        if excess > 0:
            for job in finished_jobs[:excess]:
                job_id = str(job.get("id") or "")
                thread = self._threads.get(job_id)
                if thread is None or not thread.is_alive():
                    self._jobs.pop(job_id, None)
                    self._threads.pop(job_id, None)
                    changed = True
        return changed

    def prune(self) -> None:
        with self._lock:
            if self._prune_locked():
                self._save_locked()

    # ---- public actions -------------------------------------------------

    def list(self, active_only: bool = False) -> list[dict[str, Any]]:
        with self._lock:
            if self._prune_locked():
                self._save_locked()
            jobs = [
                self._public(job)
                for job in self._jobs.values()
                if not active_only or job.get("status") == "running"
            ]
        jobs.sort(key=lambda job: str(job.get("started_at") or ""), reverse=True)
        return jobs

    def _new_job_locked(
        self, app_id: str, *, reject_running: bool, scope: str = SCOPE_FULL
    ) -> tuple[dict[str, Any], threading.Thread | None]:
        if self._prune_locked():
            self._save_locked()
        for existing in self._jobs.values():
            if existing.get("app_id") == app_id and existing.get("status") == "running":
                if reject_running:
                    raise AppError(
                        "This app is launching now. Wait for it to finish before you retry it.",
                        code="job_running",
                        status=409,
                    )
                return self._public(existing), None
        job_id = secrets.token_hex(8)
        job: dict[str, Any] = {
            "id": job_id,
            "app_id": app_id,
            "status": "running",
            "phase": "starting",
            "progress": 0.02,
            "message": "Starting the launch…",
            "steps": [],
            "bytes_done": 0,
            "bytes_total": 0,
            "started_at": now_iso(),
            "updated_at": now_iso(),
            "finished_at": None,
            "error": None,
            "result": None,
            "scope": record_scope({"scope": scope}),
            "_finished_ts": None,
            "_cancel_requested": False,
        }
        self._jobs[job_id] = job
        cancel_event = threading.Event()
        self._cancel_events[job_id] = cancel_event
        self._save_locked()
        thread = threading.Thread(
            target=self._run,
            args=(job_id, app_id, cancel_event),
            name=f"launch-{job_id}",
            daemon=True,
        )
        self._threads[job_id] = thread
        return self._public(job), thread

    def _start_thread(self, thread: threading.Thread | None, job: dict[str, Any]) -> None:
        if thread is None:
            return
        try:
            thread.start()
        except Exception:
            job_id = str(job.get("id") or "")
            with self._lock:
                self._jobs.pop(job_id, None)
                self._threads.pop(job_id, None)
                self._cancel_events.pop(job_id, None)
                self._save_locked()
            raise

    def start(self, app_id: str, *, scope: str = SCOPE_FULL) -> dict[str, Any]:
        with self._lock:
            job, thread = self._new_job_locked(app_id, reject_running=False, scope=scope)
        self._start_thread(thread, job)
        return job

    def _saved_app_exists(self, app_id: str) -> bool:
        library = getattr(self.runtime, "library", None)
        if library is None:
            return True
        record = None
        getter = getattr(library, "get_app", None)
        if callable(getter):
            record = getter(app_id)
        if record is None:
            finder = getattr(library, "find_app", None)
            if callable(finder):
                record = finder(app_id)
        return record is not None

    def retry(self, job_id: str) -> dict[str, Any]:
        """Start a new launch job for the saved app and its saved settings."""
        with self._lock:
            if self._prune_locked():
                self._save_locked()
            job = self._jobs.get(job_id)
            if job is None:
                raise AppError(
                    "This launch job was not found. It may have expired.",
                    code="launch_job_not_found",
                    status=404,
                )
            status = str(job.get("status") or "")
            if status == "running":
                raise AppError(
                    "This launch is running now. Wait for it to finish before you retry it.",
                    code="job_running",
                    status=409,
                )
            if status not in ("error", "canceled"):
                raise AppError(
                    "Only a failed or canceled launch can be retried.",
                    code="job_not_retryable",
                    status=409,
                )
            app_id = str(job.get("app_id") or "")
            if not app_id:
                raise AppError("This launch job has no saved app.", code="job_not_retryable", status=409)
            if not self._saved_app_exists(app_id):
                raise AppError("The app is no longer in the library.", code="app_not_found", status=404)
            retried, thread = self._new_job_locked(
                app_id, reject_running=True, scope=record_scope(job)
            )
        self._start_thread(thread, retried)
        return retried

    def cancel(self, job_id: str) -> bool:
        with self._lock:
            if self._prune_locked():
                self._save_locked()
            job = self._jobs.get(job_id)
            if job is None or job.get("status") != "running":
                return False
            event = self._cancel_events.get(job_id)
            if event is not None:
                event.set()
            job["_cancel_requested"] = True
            job["message"] = "Canceling…"
            job["updated_at"] = now_iso()
            self._save_locked()
            return True

    def clear_history(self) -> dict[str, Any]:
        """Remove saved finished jobs. Running jobs stay in the list."""
        with self._lock:
            if self._prune_locked():
                self._save_locked()
            cleared = 0
            for job_id, job in list(self._jobs.items()):
                if job.get("status") == "running":
                    continue
                self._jobs.pop(job_id, None)
                self._threads.pop(job_id, None)
                self._cancel_events.pop(job_id, None)
                cleared += 1
            if cleared:
                self._save_locked()
            return {"cleared": cleared, "kept": len(self._jobs)}

    def _apply_progress(self, job_id: str, event: dict[str, Any]) -> None:
        if not isinstance(event, dict):
            return
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.get("status") != "running":
                return
            phase = str(event.get("phase") or job.get("phase") or "")
            message = str(event.get("message") or job.get("message") or "")
            done = job.get("bytes_done", 0)
            total = job.get("bytes_total", 0)
            try:
                if "bytes_done" in event:
                    done = max(0, int(event.get("bytes_done") or 0))
                if "bytes_total" in event:
                    total = max(0, int(event.get("bytes_total") or 0))
            except (TypeError, ValueError):
                pass
            if total > 0 and done > total:
                done = total
            if phase == "copying":
                ratio = (done / total) if total > 0 else 0.0
                progress = COPY_PROGRESS_START + (COPY_PROGRESS_SPAN * ratio)
            else:
                progress = PHASE_PROGRESS.get(phase, float(job.get("progress") or 0.0))
            job["phase"] = phase
            if message and not job.get("_cancel_requested"):
                job["message"] = message[:300]
                steps = job.setdefault("steps", [])
                if not steps or steps[-1] != job["message"]:
                    steps.append(job["message"])
                    if len(steps) > 60:
                        del steps[:-60]
            job["bytes_done"] = done
            job["bytes_total"] = total
            job["progress"] = max(float(job.get("progress") or 0.0), min(0.99, max(0.0, progress)))
            job["updated_at"] = now_iso()

    def _canceled_job(self, job_id: str, job: dict[str, Any] | None) -> None:
        if job is None:
            return
        job.update(
            {
                "status": "canceled",
                "phase": "canceled",
                "progress": 0.0,
                "message": "Canceled",
                "error": None,
                "finished_at": now_iso(),
                "updated_at": now_iso(),
                "_finished_ts": time.time(),
                "_cancel_requested": False,
            }
        )
        self._save_locked()

    def _run(self, job_id: str, app_id: str, cancel_event: threading.Event) -> None:
        try:
            kwargs: dict[str, Any] = {"progress": lambda event: self._apply_progress(job_id, event)}
            if _launch_accepts_cancel(self.runtime):
                kwargs["cancel_event"] = cancel_event
            try:
                result = self.runtime.launch(app_id, **kwargs)
            except AppError as exc:
                with self._lock:
                    job = self._jobs.get(job_id)
                    if job is None:
                        pass
                    elif cancel_event.is_set() or exc.code in ("launch_canceled", "operation_canceled"):
                        self._canceled_job(job_id, job)
                    else:
                        job.update(
                            {
                                "status": "error",
                                "phase": "error",
                                "message": "Launch failed",
                                "error": {"code": exc.code, "message": exc.message, "status": exc.status},
                                "finished_at": now_iso(),
                                "updated_at": now_iso(),
                                "_finished_ts": time.time(),
                            }
                        )
                        self._save_locked()
                return
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
                    job.update(
                        {
                            "status": "done",
                            "phase": "done",
                            "progress": 1.0,
                            "message": "Launched",
                            "result": result,
                            "finished_at": now_iso(),
                            "updated_at": now_iso(),
                            "_finished_ts": time.time(),
                            "_cancel_requested": False,
                        }
                    )
                    self._save_locked()
        except Exception:
            with self._lock:
                job = self._jobs.get(job_id)
                if job is None:
                    pass
                elif cancel_event.is_set():
                    self._canceled_job(job_id, job)
                else:
                    job.update(
                        {
                            "status": "error",
                            "phase": "error",
                            "message": "Launch failed",
                            "error": {
                                "code": "launch_failed",
                                "message": "MacRunner could not launch the app. Check the server console for details.",
                            },
                            "finished_at": now_iso(),
                            "updated_at": now_iso(),
                            "_finished_ts": time.time(),
                        }
                    )
                    self._save_locked()
        finally:
            with self._lock:
                self._cancel_events.pop(job_id, None)

    def status(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            if self._prune_locked():
                self._save_locked()
            job = self._jobs.get(job_id)
            return self._public(job) if job is not None else None

    def wait(self, job_id: str, timeout: float = 30.0) -> dict[str, Any] | None:
        with self._lock:
            thread = self._threads.get(job_id)
        if thread is not None:
            thread.join(timeout)
        return self.status(job_id)
