"""Background install jobs with live progress, saved state, retry, and cancel."""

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

JOB_ID_RE_LENGTH = 16
JOB_ID_RE = re.compile(r"^[a-f0-9]{16}$")
JOB_MAX_AGE_SECONDS = 3600
JOB_MAX_RECORDS = 50
JOB_STATUSES = ("running", "done", "error", "canceled")


def _install_path_accepts_scope(func: Any) -> bool:
    side_effect = getattr(func, "side_effect", None)
    target = side_effect if callable(side_effect) else func
    try:
        parameters = inspect.signature(target).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(
        parameter.name == "scope"
        or parameter.kind == inspect.Parameter.VAR_KEYWORD
        for parameter in parameters
    )


class InstallJobManager:
    def __init__(self, uploads: Any, installer: Any, data_dir: Path | str | None = None):
        self.uploads = uploads
        self.installer = installer
        self._lock = threading.RLock()
        self._jobs: dict[str, dict[str, Any]] = {}
        self._threads: dict[str, threading.Thread] = {}
        self._cancel_events: dict[str, threading.Event] = {}
        if data_dir is None:
            root = getattr(uploads, "root", None)
            data_dir = Path(root).parent.parent if root is not None else None
        self.data_dir = Path(data_dir) if data_dir is not None else None
        self.jobs_path = (self.data_dir / "install_jobs.json") if self.data_dir is not None else None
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
                if not JOB_ID_RE.fullmatch(job_id) or job_id in self._jobs:
                    continue
                status = str(entry.get("status") or "")
                if status not in JOB_STATUSES:
                    continue
                error = entry.get("error") if isinstance(entry.get("error"), dict) else None
                app = entry.get("app") if isinstance(entry.get("app"), dict) else None
                source_kind = str(entry.get("source_kind") or "file")
                if source_kind not in ("file", "folder", "library"):
                    source_kind = "file"
                job: dict[str, Any] = {
                    "id": job_id,
                    "name": str(entry.get("name") or "Install job")[:200],
                    "source_kind": source_kind,
                    "size_bytes": max(0, int(entry.get("size_bytes") or 0)),
                    "status": status,
                    "phase": str(entry.get("phase") or status),
                    "progress": float(entry.get("progress") or 0.0),
                    "message": str(entry.get("message") or ""),
                    "steps": list(entry.get("steps") or [])[:60] if isinstance(entry.get("steps"), list) else [],
                    "started_at": entry.get("started_at") or now_iso(),
                    "updated_at": entry.get("updated_at") or now_iso(),
                    "finished_at": entry.get("finished_at"),
                    "error": error,
                    "app": app,
                    "warnings": list(entry.get("warnings") or []) if isinstance(entry.get("warnings"), list) else [],
                    "log_id": str(entry.get("log_id") or ""),
                    "scope": record_scope(entry),
                    "_finished_ts": entry.get("finished_ts"),
                    "_session_id": str(entry.get("session_id") or ""),
                    "_cancel_requested": False,
                }
                if status == "running":
                    job.update(
                        {
                            "status": "error",
                            "phase": "error",
                            "message": "Install interrupted",
                            "error": {
                                "code": "install_interrupted",
                                "message": "MacRunner restarted while this install was running. Retry the install.",
                                "status": 500,
                            },
                            "finished_at": now_iso(),
                            "updated_at": now_iso(),
                            "_finished_ts": now,
                        }
                    )
                    changed = True
                elif status in ("done", "canceled"):
                    job["_session_id"] = ""
                if job["_finished_ts"] is None and status != "running":
                    job["_finished_ts"] = now
                self._jobs[job_id] = job
            if self._prune_locked():
                changed = True
            if changed:
                self._save_locked()

    def _serialize_job(self, job: dict[str, Any]) -> dict[str, Any]:
        record = {
            key: value
            for key, value in job.items()
            if not key.startswith("_")
        }
        record["session_id"] = str(job.get("_session_id") or "")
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

    @staticmethod
    def _target_for(meta: dict[str, Any], source: Path) -> tuple[Path, bool]:
        if meta.get("kind") == "file":
            # Keep the uploaded file in its session until the install succeeds,
            # so Retry works after a late DMG failure without another upload.
            return source, False
        candidate = source / str(meta.get("filename") or "")
        if str(meta.get("filename") or "").lower().endswith(".app") and candidate.is_dir():
            return candidate, False
        if candidate.is_dir() and (candidate / "Contents" / "Info.plist").is_file():
            return candidate, False
        return source, False

    def _session_exists(self, session_id: str) -> bool:
        if not session_id:
            return False
        exists = getattr(self.uploads, "session_exists", None)
        if callable(exists):
            try:
                return bool(exists(session_id))
            except Exception:
                return False
        return False

    def _public(self, job: dict[str, Any]) -> dict[str, Any]:
        status = str(job.get("status") or "")
        session_id = str(job.get("_session_id") or "")
        error = job.get("error")
        error_code = error.get("code") if isinstance(error, dict) else ""
        has_session = bool(session_id) and self._session_exists(session_id)
        retryable = bool(
            status == "error"
            and has_session
            and error_code != "pkg_only_dmg"
        )
        return {
            "id": job["id"],
            "kind": "install",
            "name": job.get("name") or "Install job",
            "source_kind": job.get("source_kind") or "file",
            "size_bytes": int(job.get("size_bytes") or 0),
            "status": status,
            "phase": job.get("phase", ""),
            "progress": float(job.get("progress") or 0.0),
            "message": job.get("message", ""),
            "steps": list(job.get("steps") or []),
            "started_at": job.get("started_at"),
            "updated_at": job.get("updated_at"),
            "finished_at": job.get("finished_at"),
            "error": error,
            "app": job.get("app"),
            "warnings": list(job.get("warnings") or []),
            "log_id": job.get("log_id", ""),
            "cancel_requested": bool(job.get("_cancel_requested")),
            "session_id": session_id if has_session and status in ("running", "error") else "",
            "retryable": retryable,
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

    def start_external_job(
        self,
        *,
        name: str,
        cancel_event: threading.Event,
        app: dict[str, Any] | None = None,
        log_id: str = "",
        message: str = "Starting the install…",
        steps: list[str] | None = None,
        scope: str = SCOPE_FULL,
    ) -> dict[str, Any]:
        """Create a running install job that another worker, such as the queue, updates."""
        with self._lock:
            if self._prune_locked():
                self._save_locked()
            job_id = secrets.token_hex(8)
            now = now_iso()
            app_record = dict(app) if isinstance(app, dict) else None
            try:
                size_bytes = max(0, int((app_record or {}).get("size_bytes") or 0))
            except (TypeError, ValueError):
                size_bytes = 0
            clean_steps = [str(step).strip()[:300] for step in (steps or []) if str(step).strip()][-60:]
            job: dict[str, Any] = {
                "id": job_id,
                "name": str(name or "Install job")[:200],
                "source_kind": "library",
                "size_bytes": size_bytes,
                "status": "running",
                "phase": "installing",
                "progress": 0.04,
                "message": str(message or "")[:300],
                "steps": clean_steps,
                "started_at": now,
                "updated_at": now,
                "finished_at": None,
                "error": None,
                "app": app_record,
                "warnings": [],
                "log_id": str(log_id or ""),
                "scope": record_scope({"scope": scope}),
                "_finished_ts": None,
                "_session_id": "",
                "_cancel_requested": False,
            }
            self._jobs[job_id] = job
            self._cancel_events[job_id] = cancel_event
            self._save_locked()
            return self._public(job)

    def update_external_job(
        self,
        job_id: str,
        *,
        step: str | None = None,
        message: str | None = None,
        progress: float | None = None,
        log_id: str | None = None,
    ) -> None:
        """Record a step or progress change for an external worker's job."""
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None or job.get("status") != "running":
                return
            if step is not None:
                text = str(step or "").strip()[:300]
                if text:
                    steps = job.get("steps")
                    if not isinstance(steps, list):
                        steps = []
                        job["steps"] = steps
                    if not steps or steps[-1] != text:
                        steps.append(text)
                        if len(steps) > 60:
                            del steps[:-60]
                    if message is None:
                        job["message"] = text
            if message is not None:
                job["message"] = str(message or "")[:300]
            if progress is not None:
                try:
                    number = float(progress)
                except (TypeError, ValueError):
                    number = None
                if number is not None:
                    job["progress"] = max(0.0, min(0.99, number))
            if log_id is not None:
                job["log_id"] = str(log_id or "")
            job["updated_at"] = now_iso()
            self._save_locked()

    def finish_external_job(
        self,
        job_id: str,
        *,
        status: str,
        message: str = "",
        error: dict[str, Any] | None = None,
        app: dict[str, Any] | None = None,
        log_id: str | None = None,
    ) -> None:
        """Finish an external worker's job and remove its cancel hook."""
        final_status = status if status in ("done", "error", "canceled") else "error"
        with self._lock:
            job = self._jobs.get(job_id)
            if job is not None:
                now = now_iso()
                job.update(
                    {
                        "status": final_status,
                        "phase": final_status,
                        "message": str(message or "")[:300],
                        "error": error if final_status == "error" else None,
                        "finished_at": now,
                        "updated_at": now,
                        "_finished_ts": time.time(),
                        "_session_id": "",
                    }
                )
                if final_status == "done":
                    job["progress"] = 1.0
                if isinstance(app, dict):
                    job["app"] = dict(app)
                if log_id is not None:
                    job["log_id"] = str(log_id or "")
                self._save_locked()
            self._cancel_events.pop(job_id, None)

    def start(self, session_id: str, *, scope: str = SCOPE_FULL) -> dict[str, Any]:
        owner_of = getattr(self.uploads, "owner_of", None)
        if callable(owner_of):
            owner = owner_of(session_id)
            if owner:
                raise AppError(
                    f"This upload session is in use by {owner}. Wait for that job to finish.",
                    code="upload_in_use",
                    status=409,
                )
        meta, source, _directory = self.uploads.prepare_commit(session_id)
        target, move_source = self._target_for(meta, source)
        claim = getattr(self.uploads, "claim_owner", None)
        if callable(claim):
            claim(session_id, str(meta.get("filename") or "Install job"), kind="install")
        job_id = secrets.token_hex(8)
        size_bytes = 0
        try:
            if source.is_file():
                size_bytes = source.stat().st_size
        except OSError:
            size_bytes = 0
        job: dict[str, Any] = {
            "id": job_id,
            "name": str(meta.get("filename") or source.name or "Install job")[:200],
            "source_kind": "folder" if meta.get("kind") == "folder" else "file",
            "size_bytes": size_bytes,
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
            "scope": record_scope({"scope": scope}),
            "_finished_ts": None,
            "_session_id": session_id,
            "_cancel_requested": False,
        }
        cancel_event = threading.Event()
        with self._lock:
            if self._prune_locked():
                self._save_locked()
            self._jobs[job_id] = job
            self._cancel_events[job_id] = cancel_event
            self._save_locked()
        thread = threading.Thread(
            target=self._run,
            args=(job_id, session_id, meta, target, move_source, cancel_event, record_scope({"scope": scope})),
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
                self._save_locked()
            raise
        return self._public(job)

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

    def cancel_session(self, session_id: str) -> bool:
        """Ask a running install job for this upload session to stop. Returns True when found."""
        with self._lock:
            if self._prune_locked():
                self._save_locked()
            for job_id, job in self._jobs.items():
                if job.get("_session_id") != session_id or job.get("status") != "running":
                    continue
                if self.cancel(job_id):
                    return True
        return False

    def cancel_all(self) -> dict[str, Any]:
        with self._lock:
            if self._prune_locked():
                self._save_locked()
            job_ids: list[str] = []
            session_ids: list[str] = []
            for job_id, job in self._jobs.items():
                if job.get("status") != "running":
                    continue
                event = self._cancel_events.get(job_id)
                if event is not None:
                    event.set()
                job["_cancel_requested"] = True
                job["message"] = "Canceling…"
                job["updated_at"] = now_iso()
                job_ids.append(job_id)
                session_id = str(job.get("_session_id") or "")
                if session_id:
                    session_ids.append(session_id)
            if job_ids:
                self._save_locked()
        return {"canceled": len(job_ids), "job_ids": job_ids, "session_ids": session_ids}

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

    def retry(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            if self._prune_locked():
                self._save_locked()
            job = self._jobs.get(job_id)
            if job is None:
                raise AppError(
                    "This install job was not found. It may have expired.",
                    code="install_job_not_found",
                    status=404,
                )
            if job.get("status") != "error":
                raise AppError("Only a failed install can be retried.", code="job_not_retryable", status=409)
            error = job.get("error") if isinstance(job.get("error"), dict) else {}
            if error.get("code") == "pkg_only_dmg":
                raise AppError(
                    "This DMG needs the .pkg guide. It cannot be retried as an install.",
                    code="job_not_retryable",
                    status=409,
                )
            session_id = str(job.get("_session_id") or "")
            if not session_id or not self._session_exists(session_id):
                raise AppError(
                    "The uploaded file for this install is gone. Choose the file again.",
                    code="upload_not_found",
                    status=409,
                )
            owner_of = getattr(self.uploads, "owner_of", None)
            if callable(owner_of):
                owner = owner_of(session_id)
                if owner:
                    raise AppError(
                        f"This upload session is in use by {owner}. Wait for that job to finish.",
                        code="upload_in_use",
                        status=409,
                    )
            return self.start(session_id, scope=record_scope(job))

    def _update(self, job_id: str, **fields: Any) -> None:
        with self._lock:
            job = self._jobs.get(job_id)
            if job is None:
                return
            job.update(fields)
            job["updated_at"] = now_iso()
            self._save_locked()

    def _run(
        self,
        job_id: str,
        session_id: str,
        meta: dict[str, Any],
        target: Path,
        move_source: bool,
        cancel_event: threading.Event,
        scope: str = SCOPE_FULL,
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
            install_kwargs: dict[str, Any] = {
                "move_source": move_source,
                "log": log,
                "progress": progress,
                "cancel": check_cancel,
            }
            if _install_path_accepts_scope(self.installer.install_path):
                install_kwargs["scope"] = record_scope({"scope": scope})
            result = self.installer.install_path(target, **install_kwargs)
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
                            "_session_id": "",
                            "_cancel_requested": False,
                        }
                    )
                    self._save_locked()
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
                                "_session_id": "",
                            }
                        )
                        self._save_locked()
            else:
                keep_upload = True
                error: dict[str, Any] = {"code": exc.code, "message": exc.message, "status": exc.status}
                data = getattr(exc, "data", None)
                data = dict(data) if isinstance(data, dict) else {}
                if self._session_exists(session_id):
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
                        self._save_locked()
        except Exception:
            keep_upload = True
            data = {"session_id": session_id} if self._session_exists(session_id) else {}
            error = {
                "code": "install_failed",
                "message": "MacRunner could not install the app. Check the server console for details.",
            }
            if data:
                error["data"] = data
            with self._lock:
                job = self._jobs.get(job_id)
                if job is not None:
                    job.update(
                        {
                            "status": "error",
                            "phase": "error",
                            "message": "Not installed",
                            "error": error,
                            "finished_at": now_iso(),
                            "updated_at": now_iso(),
                            "_finished_ts": time.time(),
                        }
                    )
                    self._save_locked()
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
