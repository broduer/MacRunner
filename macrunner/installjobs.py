"""Background install jobs with live progress for the web UI."""

from __future__ import annotations

import secrets
import threading
import time
from pathlib import Path
from typing import Any

from .util import AppError, now_iso

JOB_ID_RE_LENGTH = 16
JOB_MAX_AGE_SECONDS = 3600


class InstallJobManager:
    def __init__(self, uploads: Any, installer: Any):
        self.uploads = uploads
        self.installer = installer
        self._lock = threading.RLock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._cancel_events: dict[str, threading.Event] = {}

    @staticmethod
    def _target_for(meta: dict[str, Any], source: Path) -> tuple[Path, bool]:
        if meta.get("kind") == "file":
            return source, True
        candidate = source / str(meta.get("filename") or "")
        if str(meta.get("filename") or "").lower().endswith(".app") and candidate.is_dir():
            return candidate, False
        if candidate.is_dir() and (candidate / "Contents" / "Info.plist").is_file():
            return candidate, False
        return source, False

    def _public(self, job: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": job["id"],
            "status": job["status"],
            "phase": job.get("phase", ""),
            "progress": float(job.get("progress") or 0.0),
            "message": job.get("message", ""),
            "steps": list(job.get("steps") or []),
            "started_at": job.get("started_at"),
            "updated_at": job.get("updated_at"),
            "finished_at": job.get("finished_at"),
            "error": job.get("error"),
            "app": job.get("app"),
            "warnings": list(job.get("warnings") or []),
            "log_id": job.get("log_id", ""),
            "cancel_requested": bool(job.get("_cancel_requested")),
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

    def start(self, session_id: str) -> dict[str, Any]:
        meta, source, _directory = self.uploads.prepare_commit(session_id)
        target, move_source = self._target_for(meta, source)
        claim = getattr(self.uploads, "claim_owner", None)
        if callable(claim):
            claim(session_id, str(meta.get("filename") or "Install job"), kind="install")
        job_id = secrets.token_hex(8)
        job: dict[str, Any] = {
            "id": job_id,
            "status": "running",
            "phase": "analyzing",
            "progress": 0.04,
            "message": "Starting the install…",
            "steps": [],
            "started_at": now_iso(),
            "updated_at": now_iso(),
            "finished_at": None,
            "error": None,
            "app": None,
            "warnings": [],
            "log_id": "",
            "_finished_ts": None,
            "_session_id": session_id,
            "_cancel_requested": False,
        }
        cancel_event = threading.Event()
        with self._lock:
            self._prune_locked()
            self._jobs[job_id] = job
            self._cancel_events[job_id] = cancel_event
        thread = threading.Thread(
            target=self._run,
            args=(job_id, session_id, meta, target, move_source, cancel_event),
            name=f"install-{job_id}",
            daemon=True,
        )
        with self._lock:
            self._threads[job_id] = thread
        try:
            thread.start()
        except Exception:
            release = getattr(self.uploads, "release_owner", None)
            if callable(release):
                release(session_id)
            with self._lock:
                self._jobs.pop(job_id, None)
                self._threads.pop(job_id, None)
                self._cancel_events.pop(job_id, None)
            raise
        return self._public(job)

    def cancel_session(self, session_id: str) -> bool:
        """Ask a running install job for this upload session to stop. Returns True when found."""
        with self._lock:
            self._prune_locked()
            for job_id, job in self._jobs.items():
                if job.get("_session_id") != session_id or job.get("status") != "running":
                    continue
                event = self._cancel_events.get(job_id)
                if event is not None:
                    event.set()
                job["_cancel_requested"] = True
                job["message"] = "Canceling…"
                job["updated_at"] = now_iso()
                return True
        return False

    def _update(self, job_id: str, **fields: Any) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job.update(fields)
            job["updated_at"] = now_iso()

    def _run(
        self,
        job_id: str,
        session_id: str,
        meta: dict[str, Any],
        target: Path,
        move_source: bool,
        cancel_event: threading.Event,
    ) -> None:
        def check_cancel() -> None:
            if cancel_event.is_set():
                raise AppError("The install was canceled.", code="install_canceled", status=409)

        def progress(value: float, message: str = "") -> None:
            check_cancel()
            with self._lock:
                job = self._jobs.get(job_id)
                if job is None:
                    return
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    number = 0.0
                job["progress"] = max(0.0, min(0.99, number))
                if message:
                    job["message"] = message
                    steps = job["steps"]
                    if not steps or steps[-1] != message:
                        steps.append(message[:300])
                        if len(steps) > 60:
                            del steps[:-60]
                job["phase"] = "installing"
                job["updated_at"] = now_iso()

        def log(message: str) -> None:
            check_cancel()
            text = str(message or "").strip()
            if not text:
                return
            with self._lock:
                job = self._jobs.get(job_id)
                if job is None:
                    return
                steps = job["steps"]
                if not steps or steps[-1] != text:
                    steps.append(text[:300])
                    if len(steps) > 60:
                        del steps[:-60]
                job["message"] = text[:300]
                job["updated_at"] = now_iso()

        keep_upload = False
        try:
            check_cancel()
            result = self.installer.install_path(
                target,
                move_source=move_source,
                log=log,
                progress=progress,
                cancel=check_cancel,
            )
            app = result.get("app") if isinstance(result, dict) else None
            if not isinstance(app, dict):
                raise AppError("MacRunner could not read the installed app details.", code="install_failed")
            self.uploads.discard(session_id)
            log_id = str(result.get("log_id") or "") if isinstance(result, dict) else ""
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
                    job.update(
                        {
                            "status": "done",
                            "phase": "done",
                            "progress": 1.0,
                            "message": "Installed",
                            "app": app,
                            "warnings": list(result.get("warnings") or []),
                            "log_id": log_id,
                            "finished_at": now_iso(),
                            "updated_at": now_iso(),
                            "_finished_ts": time.time(),
                        }
                    )
        except AppError as exc:
            if exc.code == "install_canceled" or cancel_event.is_set():
                keep_upload = False
                self.uploads.discard(session_id)
                with self._lock:
                    job = self._jobs.get(job_id)
                    if job is not None:
                        job.update(
                            {
                                "status": "canceled",
                                "phase": "canceled",
                                "message": "Canceled",
                                "error": None,
                                "finished_at": now_iso(),
                                "updated_at": now_iso(),
                                "_finished_ts": time.time(),
                            }
                        )
            else:
                keep_upload = exc.code == "pkg_only_dmg"
                if not keep_upload:
                    self.uploads.discard(session_id)
                error: dict[str, Any] = {"code": exc.code, "message": exc.message, "status": exc.status}
                data = getattr(exc, "data", None)
                data = dict(data) if isinstance(data, dict) else {}
                if keep_upload:
                    data["session_id"] = session_id
                if data:
                    error["data"] = data
                log_id = str(getattr(exc, "log_id", "") or "")
                if log_id:
                    error["log_id"] = log_id
                with self._lock:
                    job = self._jobs.get(job_id)
                    if job is not None:
                        job.update(
                            {
                                "status": "error",
                                "phase": "error",
                                "message": "Not installed",
                                "error": error,
                                "log_id": log_id,
                                "finished_at": now_iso(),
                                "updated_at": now_iso(),
                                "_finished_ts": time.time(),
                            }
                        )
        except Exception:
            self.uploads.discard(session_id)
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
                    job.update(
                        {
                            "status": "error",
                            "phase": "error",
                            "message": "Not installed",
                            "error": {"code": "install_failed", "message": "MacRunner could not install the app. Check the server console for details."},
                            "finished_at": now_iso(),
                            "updated_at": now_iso(),
                            "_finished_ts": time.time(),
                        }
                    )
        finally:
            if not keep_upload:
                self.uploads.discard(session_id)
            with self._lock:
                self._cancel_events.pop(job_id, None)
            release = getattr(self.uploads, "release_owner", None)
            if callable(release):
                release(session_id)

    def status(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            self._prune_locked()
            job = self._jobs.get(job_id)
            return self._public(job) if job is not None else None

    def wait(self, job_id: str, timeout: float = 30.0) -> dict[str, Any] | None:
        thread = self._threads.get(job_id)
        if thread is not None:
            thread.join(timeout)
        return self.status(job_id)
