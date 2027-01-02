"""Shared job wait state, SSE stream reading, replay reconnect, and polling fallback."""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from queue import Empty as QueueEmpty
from queue import Queue
from typing import Any, Callable
from urllib.parse import urlencode

from .server import ACCESS_KEY_HEADER
from .util import AppError

JOB_WAIT_POLL_SECONDS = 0.2
JOB_STREAM_TICK_SECONDS = 0.2
JOB_STREAM_CONNECT_TIMEOUT = 15.0
JOB_STREAM_RECONNECT_ATTEMPTS = 2
JOB_STREAM_RECONNECT_DELAY = 0.1


class StreamUnavailable(Exception):
    pass


class StreamDropped(Exception):
    pass


def server_http_error(exc: urllib.error.HTTPError) -> AppError:
    try:
        raw = exc.read()
    except OSError:
        raw = b""
    finally:
        try:
            exc.close()
        except Exception:
            pass
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        payload = None
    error = payload.get("error") if isinstance(payload, dict) else None
    error = error if isinstance(error, dict) else {}
    message = str(error.get("message") or f"MacRunner returned HTTP {exc.code}.")
    code = str(error.get("code") or "server_error")
    detail = str(error.get("detail") or "")
    data_field = error.get("data")
    data_dict = dict(data_field) if isinstance(data_field, dict) else {}
    wrapped = AppError(message, code=code, status=int(exc.code), detail=detail, data=data_dict)
    log_id = str(error.get("log_id") or data_dict.get("log_id") or "")
    if log_id:
        wrapped.log_id = log_id  # type: ignore[attr-defined]
    return wrapped


def stream_unavailable_error(exc: AppError) -> bool:
    if exc.code in ("job_not_found", "invalid_last_event_id") or exc.status in (401, 403):
        return False
    if exc.status == 400:
        return False
    if exc.code in ("not_found", "method_not_allowed", "too_many_streams", "server_unreachable", "server_error"):
        return True
    return exc.status in (404, 405, 406, 415, 429, 501)


def open_job_event_stream(
    server: dict[str, str],
    ids: list[str],
    all_jobs: bool,
    *,
    timeout: float = JOB_STREAM_CONNECT_TIMEOUT,
    last_event_id: str = "",
) -> Any:
    params = {"all": "1"} if all_jobs else {"ids": ",".join(ids)}
    path = "/api/jobs/stream?" + urlencode(params)
    url = server["base"] + path.lstrip("/")
    headers = {"Accept": "text/event-stream"}
    if server.get("access_key"):
        headers[ACCESS_KEY_HEADER] = server["access_key"]
    if last_event_id:
        headers["Last-Event-ID"] = last_event_id
    request = urllib.request.Request(url, headers=headers, method="GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        response = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        raise server_http_error(exc) from None
    except (OSError, ValueError, urllib.error.URLError) as exc:
        reason = getattr(exc, "reason", exc)
        raise AppError(f"MacRunner did not answer: {reason}", code="server_unreachable", status=503) from None
    content_type = str(response.headers.get("Content-Type") or "").lower()
    if "text/event-stream" not in content_type:
        try:
            response.close()
        except Exception:
            pass
        raise AppError("MacRunner returned an unexpected answer.", code="server_error", status=502)
    return response


class ServerJobStream:
    """Read job SSE events on a daemon thread so wait deadlines stay responsive."""

    def __init__(self, response: Any) -> None:
        self._response = response
        self._events: Queue = Queue()
        self._stop = threading.Event()
        self.last_event_id = ""
        self._thread = threading.Thread(target=self._read, name="macrunner-job-stream", daemon=True)
        self._thread.start()

    def _read(self) -> None:
        event = ""
        event_id = ""
        data_lines: list[str] = []
        try:
            while not self._stop.is_set():
                raw = self._response.readline()
                if not raw:
                    break
                line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
                if line == "":
                    if data_lines:
                        text = "\n".join(data_lines)
                        try:
                            payload = json.loads(text)
                        except ValueError:
                            payload = None
                        published_id = event_id
                        if published_id:
                            self.last_event_id = published_id
                        self._events.put((event or "message", payload, published_id))
                    event = ""
                    event_id = ""
                    data_lines = []
                    continue
                if line.startswith(":"):
                    continue
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("id:"):
                    event_id = line[3:].strip()
                elif line.startswith("data:"):
                    data_lines.append(line[5:].lstrip())
            if not self._stop.is_set():
                self._events.put(("__eof__", None, ""))
        except Exception:
            if not self._stop.is_set():
                self._events.put(("__eof__", None, ""))

    def next_event(self, timeout: float) -> tuple[str, Any, str]:
        try:
            return self._events.get(timeout=max(0.0, timeout))
        except QueueEmpty:
            return ("__wait__", None, "")

    def close(self) -> None:
        self._stop.set()
        try:
            self._response.close()
        except Exception:
            pass


class JobStepStream:
    """Track new job steps across polls, even when the saved list drops old steps."""

    def __init__(self) -> None:
        self._seen: list[str] = []

    def next(self, steps: Any) -> list[str]:
        texts = [str(step) for step in steps if str(step)] if isinstance(steps, list) else []
        if not texts:
            return []
        if not self._seen:
            fresh = texts
        else:
            limit = min(len(self._seen), len(texts))
            overlap = 0
            for size in range(limit, 0, -1):
                if self._seen[-size:] == texts[:size]:
                    overlap = size
                    break
            fresh = texts[overlap:]
        self._seen = texts[-60:]
        return fresh


def follow_job_stream(
    server: dict[str, str],
    open_stream: Callable[..., Any],
    ids: list[str],
    all_jobs: bool,
    *,
    deadline: float | None,
    on_job: Callable[[dict[str, Any]], bool | None] | None = None,
    on_missing: Callable[[Any], None] | None = None,
    on_end: Callable[[Any], None] | None = None,
    on_closed: Callable[[Any], None] | None = None,
    reconnect: bool = True,
    reconnect_attempts: int = JOB_STREAM_RECONNECT_ATTEMPTS,
    reconnect_delay: float = JOB_STREAM_RECONNECT_DELAY,
) -> str:
    """Follow a job stream, reconnecting with Last-Event-ID after a drop.

    Returns one of "done", "end", "missing", or "timeout". Raises StreamUnavailable
    or StreamDropped when the caller should switch to polling.
    """
    last_event_id = ""
    saw_event = False
    attempts = 0
    while True:
        if deadline is not None and time.monotonic() >= deadline:
            return "timeout"
        connect_timeout = JOB_STREAM_CONNECT_TIMEOUT
        if deadline is not None:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return "timeout"
            connect_timeout = max(0.05, min(connect_timeout, remaining))
        try:
            response = open_stream(
                server,
                list(ids),
                bool(all_jobs),
                timeout=connect_timeout,
                last_event_id=last_event_id,
            )
        except AppError as exc:
            if deadline is not None and exc.code == "server_unreachable" and time.monotonic() >= deadline:
                return "timeout"
            if last_event_id and exc.code == "invalid_last_event_id":
                last_event_id = ""
                continue
            if stream_unavailable_error(exc):
                raise (StreamDropped if saw_event else StreamUnavailable) from None
            raise
        stream = ServerJobStream(response)
        saw_connection_event = False
        try:
            while True:
                wait = JOB_STREAM_TICK_SECONDS
                if deadline is not None:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return "timeout"
                    wait = min(wait, max(0.0, remaining))
                event, payload, event_id = stream.next_event(wait)
                if event == "__wait__":
                    continue
                if event in ("__eof__", "__error__"):
                    break
                if event == "job" and isinstance(payload, dict):
                    if event_id:
                        last_event_id = event_id
                    saw_event = True
                    saw_connection_event = True
                    attempts = 0
                    if on_job is not None and on_job(payload) is False:
                        return "done"
                    continue
                if event == "missing":
                    if on_missing is not None:
                        on_missing(payload)
                    return "missing"
                if event == "closed":
                    if on_closed is not None:
                        on_closed(payload)
                    break
                if event == "end":
                    if on_end is not None:
                        on_end(payload)
                    return "end"
            if not reconnect or not last_event_id:
                raise (StreamDropped if (saw_event or saw_connection_event) else StreamUnavailable)
            attempts += 1
            if attempts > reconnect_attempts:
                raise StreamDropped
            if deadline is not None and time.monotonic() >= deadline:
                return "timeout"
            if reconnect_delay > 0:
                delay = reconnect_delay
                if deadline is not None:
                    delay = min(delay, max(0.0, deadline - time.monotonic()))
                if delay > 0:
                    time.sleep(delay)
        finally:
            stream.close()


def wait_for_job(
    job_id: str,
    kind: str,
    initial: dict[str, Any] | None,
    fetch: Callable[[], dict[str, Any] | None],
    *,
    view: Callable[[dict[str, Any]], dict[str, Any]],
    on_step: Callable[[dict[str, Any], list[str]], None],
    timeout: float | None,
    deadline: float | None,
    timeout_error: Callable[[dict[str, Any] | None], AppError],
    open_stream: Callable[..., Any] | None = None,
    server: dict[str, str] | None = None,
    stream_ids: list[str] | None = None,
    stream_all: bool = False,
    step_stream: JobStepStream | None = None,
) -> dict[str, Any]:
    """Wait for one job through SSE when available, then polling as fallback."""
    steps = step_stream if step_stream is not None else JobStepStream()
    state: dict[str, Any] = {"raw": None, "safe": None}

    def accept(raw: dict[str, Any]) -> dict[str, Any]:
        current = dict(raw)
        current.setdefault("kind", kind)
        safe = view(current)
        if not isinstance(safe, dict):
            safe = {}
        fresh = steps.next(safe.get("steps"))
        if fresh:
            on_step(safe, fresh)
        state["raw"] = current
        state["safe"] = safe
        return safe

    if open_stream is not None and server is not None:
        final_from_stream: dict[str, Any] | None = None

        def on_job(raw: dict[str, Any]) -> bool:
            nonlocal final_from_stream
            safe = accept(raw)
            if str(safe.get("status") or "") != "running":
                final_from_stream = safe
                return False
            return True

        def on_missing(_payload: Any) -> None:
            raise AppError("This job was not found. It may have expired.", code="job_not_found", status=404)

        try:
            outcome = follow_job_stream(
                server,
                open_stream,
                list(stream_ids or [job_id]),
                stream_all,
                deadline=deadline,
                on_job=on_job,
                on_missing=on_missing,
            )
        except (StreamUnavailable, StreamDropped):
            outcome = "fallback"
        if final_from_stream is not None:
            return final_from_stream
        if outcome == "timeout":
            raise timeout_error(state["safe"] if isinstance(state["safe"], dict) else None)
        if isinstance(state["safe"], dict) and str(state["safe"].get("status") or "") != "running":
            return state["safe"]
        pending = None if isinstance(state["raw"], dict) else initial
    else:
        pending = initial

    while True:
        if deadline is not None and state["safe"] is not None and time.monotonic() >= deadline:
            raise timeout_error(state["safe"])
        raw = pending if pending is not None else fetch()
        pending = None
        if not isinstance(raw, dict):
            raise AppError("This job was not found. It may have expired.", code="job_not_found", status=404)
        safe = accept(raw)
        status = str(safe.get("status") or "")
        if status != "running":
            return safe
        if deadline is not None and time.monotonic() >= deadline:
            raise timeout_error(safe)
        delay = JOB_WAIT_POLL_SECONDS
        if deadline is not None:
            delay = min(delay, max(0.0, deadline - time.monotonic()))
        if delay > 0:
            time.sleep(delay)


def deadline_hit_error(exc: AppError, deadline: float | None) -> bool:
    if deadline is None:
        return False
    return exc.code == "job_wait_timeout" or (
        exc.code == "server_unreachable" and time.monotonic() >= deadline
    )


def poll_jobs_batch(
    order: list[str],
    kinds: dict[str, str],
    states: dict[str, dict[str, Any]],
    missing: list[str],
    *,
    fetch_one: Callable[[str, str], dict[str, Any] | None],
    ingest: Callable[[str, dict[str, Any]], None],
    deadline: float | None,
) -> bool:
    """Poll running jobs in one batch. Returns True when the deadline was reached."""
    while True:
        running = [
            job_id
            for job_id in order
            if job_id in states and str(states[job_id].get("status") or "") == "running"
        ]
        if not running:
            return False
        if deadline is not None and time.monotonic() >= deadline:
            return True
        for job_id in running:
            kind = kinds.get(job_id, "install")
            try:
                raw = fetch_one(kind, job_id)
            except AppError as exc:
                if deadline_hit_error(exc, deadline):
                    return True
                raise
            if raw is None:
                states.pop(job_id, None)
                if job_id not in missing:
                    missing.append(job_id)
                continue
            ingest(kind, raw)
        delay = JOB_WAIT_POLL_SECONDS
        if deadline is not None:
            delay = min(delay, max(0.0, deadline - time.monotonic()))
        if delay > 0:
            time.sleep(delay)


def wait_for_jobs_batch(
    order: list[str],
    kinds: dict[str, str],
    states: dict[str, dict[str, Any]],
    missing: list[str],
    *,
    ingest: Callable[[str, dict[str, Any]], None],
    fetch_one: Callable[[str, str], dict[str, Any] | None],
    deadline: float | None,
    server: dict[str, str] | None = None,
    open_stream: Callable[..., Any] | None = None,
    stream_ids: list[str] | None = None,
    stream_all: bool = False,
    fetch_initial: Callable[[], None] | None = None,
    snapshot_on_timeout: Callable[[], None] | None = None,
) -> bool:
    """Wait for a batch of jobs using the shared stream and polling fallback.

    Returns True when the wait hit its deadline. Local waits pass no stream and
    call the same polling loop as server fallback waits.
    """
    timed_out = False
    stream_failed = False
    stream_complete = False
    if server is not None and open_stream is not None:
        def on_stream_job(raw: dict[str, Any]) -> bool:
            ingest(str(raw.get("kind") or ""), raw)
            return True

        def on_stream_missing(payload: Any) -> None:
            if isinstance(payload, dict):
                missing_id = str(payload.get("id") or "")
                if missing_id:
                    states.pop(missing_id, None)
                    if missing_id not in missing:
                        missing.append(missing_id)

        try:
            outcome = follow_job_stream(
                server,
                open_stream,
                list(stream_ids or []),
                stream_all,
                deadline=deadline,
                on_job=on_stream_job,
                on_missing=on_stream_missing,
            )
        except (StreamUnavailable, StreamDropped):
            stream_failed = True
        except AppError as exc:
            if exc.code == "job_not_found":
                stream_failed = True
            else:
                raise
        else:
            if outcome in ("end", "done"):
                stream_complete = True
            elif outcome == "timeout":
                timed_out = True
            else:
                stream_failed = True
    else:
        stream_failed = True

    if stream_failed and not stream_complete and not timed_out:
        if fetch_initial is not None:
            try:
                fetch_initial()
            except AppError as exc:
                if deadline_hit_error(exc, deadline):
                    timed_out = True
                else:
                    raise
        if not timed_out:
            timed_out = poll_jobs_batch(
                order,
                kinds,
                states,
                missing,
                fetch_one=fetch_one,
                ingest=ingest,
                deadline=deadline,
            )
    if timed_out and snapshot_on_timeout is not None:
        try:
            snapshot_on_timeout()
        except AppError:
            pass
    return timed_out
