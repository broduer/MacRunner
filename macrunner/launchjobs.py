"""Background launch jobs with progress for the web UI and API."""

from __future__ import annotations

import secrets
import threading
import time
from typing import Any

from .util import AppError, now_iso

JOB_MAX_AGE_SECONDS = 3600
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


class LaunchJobManager:
    def __init__(self, runtime: Any):
        self.runtime = runtime
        self._lock = threading.RLock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._threads: dict[str, threading.Thread] = {}

    def _public(self, job: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": job["id"],
            "app_id": job.get("app_id", ""),
            "status": job["status"],
            "phase": job.get("phase", ""),
            "progress": float(job.get("progress") or 0.0),
            "message": job.get("message", ""),
            "bytes_done": int(job.get("bytes_done") or 0),
            "bytes_total": int(job.get("bytes_total") or 0),
            "started_at": job.get("started_at"),
            "updated_at": job.get("updated_at"),
            "finished_at": job.get("finished_at"),
            "error": job.get("error"),
            "result": job.get("result"),
        }

    def _prune_locked(self) -> None:
        cutoff = time.time() - JOB_MAX_AGE_SECONDS
        for job_id, job in list(self._jobs.items()):
            finished = job.get("_finished_ts")
            if finished is not None and finished < cutoff:
                thread = self._threads.get(job_id)
                if thread is None or not thread.is_alive():
                    self._jobs.pop(job_id, None)
                    self._threads.pop(job_id, None)

    def prune(self) -> None:
        with self._lock:
            self._prune_locked()

    def start(self, app_id: str) -> dict[str, Any]:
        job_id = secrets.token_hex(8)
        with self._lock:
            self._prune_locked()
            for existing in self._jobs.values():
                if existing.get("app_id") == app_id and existing.get("status") == "running":
                    return self._public(existing)
            job: dict[str, Any] = {
                "id": job_id,
                "app_id": app_id,
                "status": "running",
                "phase": "starting",
                "progress": 0.02,
                "message": "Starting the launch…",
                "bytes_done": 0,
                "bytes_total": 0,
                "started_at": now_iso(),
                "updated_at": now_iso(),
                "finished_at": None,
                "error": None,
                "result": None,
                "_finished_ts": None,
            }
            self._jobs[job_id] = job
            thread = threading.Thread(
                target=self._run,
                args=(job_id, app_id),
                name=f"launch-{job_id}",
                daemon=True,
            )
            self._threads[job_id] = thread
        thread.start()
        return self._public(job)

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
            if message:
                job["message"] = message[:300]
            job["bytes_done"] = done
            job["bytes_total"] = total
            job["progress"] = max(float(job.get("progress") or 0.0), min(0.99, max(0.0, progress)))
            job["updated_at"] = now_iso()

    def _run(self, job_id: str, app_id: str) -> None:
        try:
            result = self.runtime.launch(
                app_id,
                progress=lambda event: self._apply_progress(job_id, event),
            )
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
                        }
                    )
        except AppError as exc:
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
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
        except Exception:
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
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

    def status(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            self._prune_locked()
            job = self._jobs.get(job_id)
            return self._public(job) if job is not None else None

    def wait(self, job_id: str, timeout: float = 30.0) -> dict[str, Any] | None:
        with self._lock:
            thread = self._threads.get(job_id)
        if thread is not None:
            thread.join(timeout)
        return self.status(job_id)
