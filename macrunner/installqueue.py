"""Persistent serial queue for installing library apps on the Mac."""

from __future__ import annotations

import inspect
import logging
import re
import secrets
import threading
import time
from pathlib import Path
from typing import Any

from .access import SCOPE_FULL, record_scope
from .installlogs import InstallLogStore
from .util import AppError, atomic_write_json, now_iso, read_json

LOG = logging.getLogger("macrunner.installqueue")
ITEM_ID_RE = re.compile(r"^[a-f0-9]{16}$")
MAX_FINISHED_ITEMS = 50
STATUSES = ("waiting", "running", "done", "failed", "canceled")


def _default_reason(status: str) -> str:
    if status == "waiting":
        return "Waiting for an earlier install."
    if status == "running":
        return "Installing on the Mac…"
    if status == "done":
        return "Installed on the Mac."
    if status == "canceled":
        return "Canceled."
    return "Install failed."


class InstallQueueManager:
    """Run Mac app installs one at a time and save the queue to disk."""

    def __init__(
        self,
        data_dir: Path,
        library: Any,
        runtime: Any,
        preflight: Any,
        *,
        install_jobs: Any = None,
        install_logs: Any = None,
    ):
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / "install_queue.json"
        self.library = library
        self.runtime = runtime
        self.preflight = preflight
        self.install_jobs = install_jobs
        self.install_logs = install_logs if install_logs is not None else InstallLogStore(self.data_dir)
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._cancel_events: dict[str, threading.Event] = {}
        self._paused = False
        self._items: list[dict[str, Any]] = self._load()

    def _load(self) -> list[dict[str, Any]]:
        raw = read_json(self.path, None)
        entries: Any = raw
        if isinstance(raw, dict):
            self._paused = bool(raw.get("paused"))
            entries = raw.get("items")
        if not isinstance(entries, list):
            return []
        items: list[dict[str, Any]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            item_id = str(entry.get("id") or "")
            app_id = str(entry.get("app_id") or "")
            if not ITEM_ID_RE.fullmatch(item_id) or not app_id:
                continue
            status = str(entry.get("status") or "waiting")
            if status not in STATUSES:
                status = "waiting"
            job_id = str(entry.get("job_id") or "")
            if not ITEM_ID_RE.fullmatch(job_id):
                job_id = ""
            log_id = str(entry.get("log_id") or "")
            if not ITEM_ID_RE.fullmatch(log_id):
                log_id = ""
            raw_steps = entry.get("steps")
            steps = (
                [str(step)[:300] for step in raw_steps if str(step)]
                if isinstance(raw_steps, list)
                else []
            )[-60:]
            items.append(
                {
                    "id": item_id,
                    "app_id": app_id,
                    "app_name": str(entry.get("app_name") or "App"),
                    "bundle_name": str(entry.get("bundle_name") or ""),
                    "status": status,
                    "reason": str(entry.get("reason") or _default_reason(status)),
                    "steps": steps,
                    "job_id": job_id,
                    "log_id": log_id,
                    "scope": record_scope(entry),
                    "created_at": str(entry.get("created_at") or now_iso()),
                    "started_at": str(entry.get("started_at") or ""),
                    "finished_at": str(entry.get("finished_at") or ""),
                    "updated_at": str(entry.get("updated_at") or now_iso()),
                }
            )
        return items

    def _recover_if_idle_locked(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        if self._recover_locked():
            self._persist_locked()

    def _recover_locked(self) -> bool:
        changed = False
        now = now_iso()
        for item in self._items:
            if item["status"] == "running":
                item["status"] = "waiting"
                item["reason"] = (
                    "Queue is paused. Resume it to continue."
                    if self._paused
                    else "Waiting to continue after MacRunner restarted."
                )
                item["started_at"] = ""
                item["steps"] = []
                item["job_id"] = ""
                item["log_id"] = ""
                item["updated_at"] = now
                changed = True
            elif item["status"] not in STATUSES:
                item["status"] = "waiting"
                item["reason"] = _default_reason("waiting")
                item["updated_at"] = now
                changed = True
        return changed

    def _prune_finished_locked(self) -> None:
        finished = [item for item in self._items if item["status"] in ("done", "failed", "canceled")]
        if len(finished) <= MAX_FINISHED_ITEMS:
            return
        excess = len(finished) - MAX_FINISHED_ITEMS
        remove_ids = {item["id"] for item in finished[:excess]}
        self._items = [item for item in self._items if item["id"] not in remove_ids]

    def _persist_locked(self) -> None:
        try:
            atomic_write_json(
                self.path,
                {"version": 1, "paused": self._paused, "updated_at": now_iso(), "items": self._items},
            )
        except OSError:
            LOG.warning("MacRunner could not save the install queue.", exc_info=True)

    def _waiting_reason_locked(self, active: bool = False) -> str:
        if self._paused:
            return "Queue is paused. Resume it to continue."
        return "Waiting for an earlier install." if active else "Waiting to start."

    @staticmethod
    def _public(item: dict[str, Any], position: int = 0) -> dict[str, Any]:
        status = str(item.get("status") or "waiting")
        job_id = str(item.get("job_id") or "")
        if not ITEM_ID_RE.fullmatch(job_id):
            job_id = ""
        log_id = str(item.get("log_id") or "")
        if not ITEM_ID_RE.fullmatch(log_id):
            log_id = ""
        return {
            "id": item["id"],
            "position": position,
            "app_id": item["app_id"],
            "app_name": item.get("app_name") or "App",
            "bundle_name": item.get("bundle_name") or "",
            "status": status,
            "reason": item.get("reason") or _default_reason(status),
            "steps": list(item.get("steps") or [])[-60:],
            "job_id": job_id,
            "log_id": log_id,
            "scope": record_scope(item),
            "created_at": item.get("created_at") or "",
            "started_at": item.get("started_at") or "",
            "finished_at": item.get("finished_at") or "",
            "updated_at": item.get("updated_at") or "",
        }

    def items(self) -> list[dict[str, Any]]:
        with self._lock:
            return [self._public(item, index + 1) for index, item in enumerate(self._items)]

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            items = [self._public(item, index + 1) for index, item in enumerate(self._items)]
            return {
                "items": items,
                "active": any(item.get("status") in ("waiting", "running") for item in items),
                "paused": bool(self._paused),
            }

    def start(self) -> None:
        """Resume waiting items, for example after the app starts again."""
        with self._lock:
            self._stop_event.clear()
            self._recover_if_idle_locked()
            if any(item.get("status") == "waiting" for item in self._items):
                self._ensure_worker_locked()

    def close(self) -> None:
        self._stop_event.set()

    def add(self, app_id: str, *, scope: str = SCOPE_FULL) -> dict[str, Any]:
        if not isinstance(app_id, str) or not app_id.strip():
            raise AppError("Choose an app to add to the Mac install queue.", code="bad_request", status=400)
        record = self.library.get_app(app_id) if self.library is not None else None
        if record is None and self.library is not None and hasattr(self.library, "find_app"):
            record = self.library.find_app(app_id)
        if record is None:
            raise AppError("That app is not in the library.", code="app_not_found", status=404)
        canonical_id = str(record.get("id") or app_id)
        item_scope = record_scope({"scope": scope})
        with self._lock:
            self._recover_if_idle_locked()
            duplicate = next(
                (
                    item
                    for item in self._items
                    if item.get("app_id") == canonical_id
                    and item.get("status") in ("waiting", "running")
                    and record_scope(item) == item_scope
                ),
                None,
            )
            if duplicate is not None:
                raise AppError(
                    "This app is already in the Mac install queue.",
                    code="already_queued",
                    status=409,
                    data={"item": self._public(duplicate)},
                )
            now = now_iso()
            has_active = any(entry.get("status") in ("waiting", "running") for entry in self._items)
            reason = self._waiting_reason_locked(active=has_active)
            item: dict[str, Any] = {
                "id": secrets.token_hex(8),
                "app_id": canonical_id,
                "app_name": str(record.get("name") or record.get("bundle_name") or "App"),
                "bundle_name": str(record.get("bundle_name") or ""),
                "status": "waiting",
                "reason": reason,
                "steps": [],
                "job_id": "",
                "log_id": "",
                "scope": item_scope,
                "created_at": now,
                "started_at": "",
                "finished_at": "",
                "updated_at": now,
            }
            self._items.append(item)
            self._prune_finished_locked()
            self._persist_locked()
            self._ensure_worker_locked()
            return self._public(item, len(self._items))

    def remove(self, item_id: str) -> dict[str, Any]:
        with self._lock:
            item = next((entry for entry in self._items if entry.get("id") == item_id), None)
            if item is None:
                raise AppError("This queue item was not found. It may have been removed.", code="queue_item_not_found", status=404)
            if item.get("status") == "running":
                raise AppError(
                    "This app is installing now. Wait for it to finish before you remove it.",
                    code="queue_item_running",
                    status=409,
                )
            self._items = [entry for entry in self._items if entry.get("id") != item_id]
            self._persist_locked()
            return self._public(item)

    def prune_finished(self) -> dict[str, Any]:
        """Remove done, failed, and canceled items. Waiting and running items stay."""
        finished_statuses = ("done", "failed", "canceled")
        with self._lock:
            removed_ids = [
                str(item.get("id") or "")
                for item in self._items
                if item.get("status") in finished_statuses
            ]
            if removed_ids:
                self._items = [
                    item for item in self._items if item.get("status") not in finished_statuses
                ]
                self._persist_locked()
            return {"removed": len(removed_ids), "removed_ids": removed_ids, **self.snapshot()}

    def cancel(self, item_id: str) -> bool:
        """Ask the running queue item to stop. Returns True when a stop request was sent."""
        with self._lock:
            item = next((entry for entry in self._items if entry.get("id") == item_id), None)
            if item is None:
                raise AppError(
                    "This queue item was not found. It may have been removed.",
                    code="queue_item_not_found",
                    status=404,
                )
            if item.get("status") != "running":
                return False
            event = self._cancel_events.get(item_id)
            if event is not None:
                event.set()
            item["reason"] = "Canceling…"
            item["updated_at"] = now_iso()
            self._persist_locked()
            return True

    def set_paused(self, paused: bool) -> dict[str, Any]:
        """Stop new waiting items from starting, or resume the queue in order."""
        with self._lock:
            self._recover_if_idle_locked()
            paused = bool(paused)
            if paused == self._paused:
                return self.snapshot()
            self._paused = paused
            now = now_iso()
            waiting = [entry for entry in self._items if entry.get("status") == "waiting"]
            if paused:
                for entry in waiting:
                    entry["reason"] = self._waiting_reason_locked()
                    entry["updated_at"] = now
            else:
                has_running = any(entry.get("status") == "running" for entry in self._items)
                for index, entry in enumerate(waiting):
                    entry["reason"] = self._waiting_reason_locked(active=has_running or index > 0)
                    entry["updated_at"] = now
            self._persist_locked()
            self._ensure_worker_locked()
            return self.snapshot()

    def retry(self, item_id: str) -> dict[str, Any]:
        """Put a failed or canceled item back into the waiting queue."""
        with self._lock:
            self._recover_if_idle_locked()
            item = next((entry for entry in self._items if entry.get("id") == item_id), None)
            if item is None:
                raise AppError(
                    "This queue item was not found. It may have been removed.",
                    code="queue_item_not_found",
                    status=404,
                )
            if item.get("status") not in ("failed", "canceled"):
                raise AppError(
                    "Only a failed or canceled install can be retried.",
                    code="queue_item_not_retryable",
                    status=409,
                )
            record = self.library.get_app(item["app_id"]) if self.library is not None else None
            if record is None and self.library is not None and hasattr(self.library, "find_app"):
                record = self.library.find_app(item["app_id"])
            if self.library is not None and record is None:
                raise AppError("The app is no longer in the library.", code="app_not_found", status=404)
            item_scope = record_scope(item)
            duplicate = next(
                (
                    entry
                    for entry in self._items
                    if entry is not item
                    and entry.get("app_id") == item["app_id"]
                    and entry.get("status") in ("waiting", "running")
                    and record_scope(entry) == item_scope
                ),
                None,
            )
            if duplicate is not None:
                raise AppError(
                    "This app is already in the Mac install queue.",
                    code="already_queued",
                    status=409,
                    data={"item": self._public(duplicate, self._items.index(duplicate) + 1)},
                )
            now = now_iso()
            if record is not None:
                item["app_name"] = str(record.get("name") or record.get("bundle_name") or item.get("app_name") or "App")
                item["bundle_name"] = str(record.get("bundle_name") or item.get("bundle_name") or "")
            has_active = any(
                entry is not item and entry.get("status") in ("waiting", "running") for entry in self._items
            )
            self._items = [entry for entry in self._items if entry is not item]
            self._items.append(item)
            item["status"] = "waiting"
            item["reason"] = self._waiting_reason_locked(active=has_active)
            item["steps"] = []
            item["job_id"] = ""
            item["log_id"] = ""
            item["started_at"] = ""
            item["finished_at"] = ""
            item["updated_at"] = now
            self._persist_locked()
            self._ensure_worker_locked()
            return self._public(item, len(self._items))

    def move(self, item_id: str, direction: str) -> dict[str, Any]:
        """Move a waiting item up or down among the waiting items."""
        if direction not in ("up", "down"):
            raise AppError("direction must be up or down.", code="bad_request", status=400)
        with self._lock:
            self._recover_if_idle_locked()
            item = next((entry for entry in self._items if entry.get("id") == item_id), None)
            if item is None:
                raise AppError(
                    "This queue item was not found. It may have been removed.",
                    code="queue_item_not_found",
                    status=404,
                )
            if item.get("status") != "waiting":
                raise AppError(
                    "Only a waiting install can be moved.",
                    code="queue_item_not_waiting",
                    status=409,
                )
            waiting = [entry for entry in self._items if entry.get("status") == "waiting"]
            waiting_index = waiting.index(item)
            target = waiting_index - 1 if direction == "up" else waiting_index + 1
            moved = False
            if 0 <= target < len(waiting):
                other = waiting[target]
                item_index = self._items.index(item)
                other_index = self._items.index(other)
                self._items[item_index], self._items[other_index] = other, item
                now = now_iso()
                item["updated_at"] = now
                other["updated_at"] = now
                self._persist_locked()
                moved = True
            return {"moved": moved, **self.snapshot()}

    def wait(self, timeout: float = 30.0) -> dict[str, Any]:
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            with self._lock:
                thread = self._thread
                running = any(item.get("status") == "running" for item in self._items)
                active = running or (
                    not self._paused and any(item.get("status") == "waiting" for item in self._items)
                )
            if not active and (thread is None or not thread.is_alive()):
                return self.snapshot()
            if time.monotonic() >= deadline:
                return self.snapshot()
            time.sleep(0.02)

    def _ensure_worker_locked(self) -> None:
        if self._paused:
            return
        if self._thread is not None and self._thread.is_alive():
            return
        thread = threading.Thread(target=self._worker_loop, name="macrunner-install-queue", daemon=True)
        self._thread = thread
        thread.start()

    def _worker_loop(self) -> None:
        try:
            while True:
                with self._lock:
                    if self._stop_event.is_set() or self._paused:
                        self._thread = None
                        return
                    item = next((entry for entry in self._items if entry.get("status") == "waiting"), None)
                    if item is None:
                        self._thread = None
                        return
                    item["status"] = "running"
                    item["reason"] = "Starting the install…"
                    item["steps"] = ["Starting the install…"]
                    item["started_at"] = now_iso()
                    item["finished_at"] = ""
                    item["updated_at"] = now_iso()
                    item_id = str(item["id"])
                    app_id = str(item["app_id"])
                    cancel_event = threading.Event()
                    self._cancel_events[item_id] = cancel_event
                    for waiting in self._items:
                        if waiting is not item and waiting.get("status") == "waiting":
                            waiting["reason"] = "Waiting for an earlier install."
                            waiting["updated_at"] = item["updated_at"]
                    self._persist_locked()
                self._start_tracking(item_id, app_id, cancel_event)
                try:
                    self._run_item(item_id, app_id, cancel_event)
                except Exception:
                    if cancel_event.is_set():
                        self._finish(item_id, "canceled", "Canceled.")
                    else:
                        LOG.error("MacRunner install queue item %s failed with an error.", item_id, exc_info=True)
                        self._finish(
                            item_id,
                            "failed",
                            "MacRunner could not install the app on the Mac. Check the server console for details.",
                        )
                finally:
                    with self._lock:
                        self._cancel_events.pop(item_id, None)
        except Exception:
            LOG.error("The Mac install queue worker stopped with an error.", exc_info=True)
        finally:
            with self._lock:
                if self._thread is threading.current_thread():
                    self._thread = None

    @staticmethod
    def _append_step_locked(item: dict[str, Any], text: str) -> bool:
        clean = str(text or "").strip()[:300]
        if not clean:
            return False
        steps = item.get("steps")
        if not isinstance(steps, list):
            steps = []
            item["steps"] = steps
        if steps and steps[-1] == clean:
            return False
        steps.append(clean)
        if len(steps) > 60:
            del steps[:-60]
        return True

    def _sync_step(self, job_id: str, log_id: str, text: str) -> None:
        if job_id and self.install_jobs is not None:
            try:
                self.install_jobs.update_external_job(job_id, step=text)
            except Exception:
                LOG.warning("MacRunner could not update the install job for a queue item.", exc_info=True)
        if log_id and self.install_logs is not None:
            try:
                self.install_logs.append(log_id, text)
            except Exception:
                LOG.warning("MacRunner could not write to the install log for a queue item.", exc_info=True)

    def _sync_finish(
        self,
        job_id: str,
        log_id: str,
        status: str,
        reason: str,
        record: dict[str, Any] | None,
    ) -> None:
        if job_id and self.install_jobs is not None:
            try:
                if status == "failed":
                    error = {"code": "install_failed", "message": reason, "status": 500}
                    self.install_jobs.finish_external_job(
                        job_id,
                        status="error",
                        message=reason,
                        error=error,
                        app=record if isinstance(record, dict) else None,
                        log_id=log_id or None,
                    )
                elif status == "canceled":
                    self.install_jobs.finish_external_job(
                        job_id,
                        status="canceled",
                        message=reason,
                        error=None,
                        app=None,
                        log_id=log_id or None,
                    )
                else:
                    self.install_jobs.finish_external_job(
                        job_id,
                        status="done",
                        message=reason,
                        error=None,
                        app=record if isinstance(record, dict) else None,
                        log_id=log_id or None,
                    )
            except Exception:
                LOG.warning("MacRunner could not finish the install job for a queue item.", exc_info=True)
        if log_id and self.install_logs is not None:
            try:
                if status == "done":
                    self.install_logs.finish(log_id, status="done", app=record if isinstance(record, dict) else None)
                elif status == "canceled":
                    self.install_logs.finish(
                        log_id, status="error", error_code="install_canceled", error_message=reason or "Canceled."
                    )
                else:
                    self.install_logs.finish(
                        log_id, status="error", error_code="install_failed", error_message=reason
                    )
            except Exception:
                LOG.warning("MacRunner could not finish the install log for a queue item.", exc_info=True)

    def _start_tracking(self, item_id: str, app_id: str, cancel_event: threading.Event) -> None:
        with self._lock:
            item = next((entry for entry in self._items if entry.get("id") == item_id), None)
            app_name = str(item.get("app_name") or "App") if item is not None else "App"
            item_scope = record_scope(item) if item is not None else SCOPE_FULL
        record: dict[str, Any] | None = None
        if self.library is not None:
            try:
                record = self.library.get_app(app_id)
                if record is None and hasattr(self.library, "find_app"):
                    record = self.library.find_app(app_id)
            except Exception:
                record = None
        log_id = ""
        if self.install_logs is not None:
            try:
                log_id = self.install_logs.start(source_name=app_name, kind="queue", scope=item_scope)
                self.install_logs.append(log_id, "Starting the install…")
            except Exception:
                LOG.warning("MacRunner could not start an install log for queue item %s.", item_id, exc_info=True)
                log_id = ""
        job_id = ""
        if self.install_jobs is not None:
            try:
                job = self.install_jobs.start_external_job(
                    name=app_name,
                    cancel_event=cancel_event,
                    app=record if isinstance(record, dict) else None,
                    log_id=log_id,
                    steps=["Starting the install…"],
                    scope=item_scope,
                )
                if isinstance(job, dict):
                    job_id = str(job.get("id") or "")
            except Exception:
                LOG.warning("MacRunner could not create an install job for queue item %s.", item_id, exc_info=True)
        if not job_id and not log_id:
            return
        with self._lock:
            item = next((entry for entry in self._items if entry.get("id") == item_id), None)
            if item is None:
                return
            item["job_id"] = job_id
            item["log_id"] = log_id
            item["updated_at"] = now_iso()
            self._persist_locked()

    def _set_reason(self, item_id: str, reason: str) -> None:
        text = str(reason or "").strip()
        if not text:
            return
        job_id = ""
        log_id = ""
        appended = False
        with self._lock:
            event = self._cancel_events.get(item_id)
            if event is not None and event.is_set():
                return
            item = next((entry for entry in self._items if entry.get("id") == item_id), None)
            if item is None:
                return
            if item.get("reason") == text:
                return
            item["reason"] = text[:500]
            appended = self._append_step_locked(item, text)
            item["updated_at"] = now_iso()
            self._persist_locked()
            job_id = str(item.get("job_id") or "")
            log_id = str(item.get("log_id") or "")
        if appended:
            self._sync_step(job_id, log_id, text)

    def _finish(self, item_id: str, status: str, reason: str) -> None:
        final_reason = str(reason or _default_reason(status))[:1000]
        with self._lock:
            item = next((entry for entry in self._items if entry.get("id") == item_id), None)
            if item is None:
                return
            job_id = str(item.get("job_id") or "")
            log_id = str(item.get("log_id") or "")
            app_id = str(item.get("app_id") or "")
        record: dict[str, Any] | None = None
        if status == "done" and self.library is not None:
            try:
                record = self.library.get_app(app_id)
            except Exception:
                record = None
        if job_id or log_id:
            self._sync_finish(job_id, log_id, status, final_reason, record)
        with self._lock:
            item = next((entry for entry in self._items if entry.get("id") == item_id), None)
            if item is None:
                return
            item["status"] = status
            item["reason"] = final_reason
            item["updated_at"] = now_iso()
            item["finished_at"] = now_iso()
            self._prune_finished_locked()
            self._persist_locked()

    def _run_item(self, item_id: str, app_id: str, cancel_event: threading.Event | None = None) -> None:
        def check_cancel() -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise AppError("The install was canceled.", code="operation_canceled", status=409)

        check_cancel()
        record = self.library.get_app(app_id) if self.library is not None else None
        if record is None:
            self._finish(item_id, "failed", "The app is no longer in the library.")
            return
        try:
            result = self.preflight.run(app_id)
        except AppError as exc:
            self._finish(item_id, "failed", exc.message)
            return
        except Exception:
            LOG.error("MacRunner preflight failed for queue item %s.", item_id, exc_info=True)
            self._finish(item_id, "failed", "MacRunner could not check the Mac connection before this install.")
            return
        if not isinstance(result, dict) or not result.get("ok"):
            failed_check = next(
                (
                    check
                    for check in (result.get("checks") if isinstance(result, dict) else []) or []
                    if isinstance(check, dict) and not check.get("ok")
                ),
                None,
            )
            if failed_check:
                reason = f"Preflight failed ({failed_check.get('label') or 'check'}): {failed_check.get('message') or ''}".rstrip(": ")
            else:
                reason = "Preflight failed. Check the Mac connection before installing again."
            self._finish(item_id, "failed", reason)
            return

        check_cancel()
        self._set_reason(item_id, "Preflight passed. Checking the app on the Mac…")
        try:
            host = self.runtime.get_host()
        except Exception as exc:
            if cancel_event is not None and cancel_event.is_set():
                self._finish(item_id, "canceled", "Canceled.")
                return
            message = exc.message if isinstance(exc, AppError) else str(exc)
            self._finish(item_id, "failed", message or "Could not connect to the Mac.")
            return

        last: dict[str, Any] = {"phase": "", "bucket": None, "text": ""}

        def progress(event: Any) -> None:
            if not isinstance(event, dict):
                return
            phase = str(event.get("phase") or "")
            message = str(event.get("message") or "")
            bucket: int | None = None
            text = message
            if phase == "copying":
                try:
                    done = max(0, int(event.get("bytes_done") or 0))
                    total = max(0, int(event.get("bytes_total") or 0))
                except (TypeError, ValueError):
                    done = total = 0
                if total > 0:
                    percent = max(0, min(100, int(done * 100 / total)))
                    bucket = percent // 10
                    text = f"{message} {percent}%".strip()
                else:
                    bucket = -1
            elif not text and phase == "installing":
                text = "Installing on the Mac…"
            if not text:
                return
            if phase == last["phase"] and bucket == last["bucket"] and text == last["text"]:
                return
            last.update(phase=phase, bucket=bucket, text=text)
            self._set_reason(item_id, text)

        kwargs: dict[str, Any] = {"progress": progress}
        try:
            params = inspect.signature(host.ensure_installed).parameters
        except (TypeError, ValueError):
            params = {}
        if "cancel_event" in params:
            kwargs["cancel_event"] = cancel_event
        try:
            check_cancel()
            installed_now = host.ensure_installed(record, self.library, **kwargs)
        except AppError as exc:
            if (cancel_event is not None and cancel_event.is_set()) or exc.code in ("operation_canceled", "transfer_canceled"):
                self._finish(item_id, "canceled", "Canceled.")
            else:
                self._finish(item_id, "failed", exc.message)
            return
        except Exception:
            if cancel_event is not None and cancel_event.is_set():
                self._finish(item_id, "canceled", "Canceled.")
                return
            LOG.error("MacRunner install queue item %s failed.", item_id, exc_info=True)
            self._finish(
                item_id,
                "failed",
                "MacRunner could not install the app on the Mac. Check the server console for details.",
            )
            return
        if installed_now:
            self._finish(item_id, "done", "Installed on the Mac.")
        else:
            self._finish(item_id, "done", "Already installed on the Mac.")
