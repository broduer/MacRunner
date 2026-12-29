"""Shared helpers to run and stop local programs safely."""

from __future__ import annotations

import os
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable


def creation_flags() -> int:
    if os.name == "nt":
        return getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return 0


def stop_process(proc: Any, timeout: float = 5.0) -> None:
    """Stop a local process and close its pipes."""
    try:
        proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=timeout)
    except Exception:
        pass
    for name in ("stdin", "stdout", "stderr"):
        stream = getattr(proc, name, None)
        try:
            if stream is not None and not getattr(stream, "closed", True):
                stream.close()
        except Exception:
            pass


@dataclass
class CapturedProcess:
    returncode: int
    stdout: bytes
    stderr: bytes
    timed_out: bool = False


def run_captured(
    args: list[str],
    *,
    input_bytes: bytes | None = None,
    timeout: float | None = None,
    cancel: Callable[[], None] | None = None,
    creationflags: int = 0,
    poll_interval: float = 0.05,
    stop_timeout: float = 5.0,
) -> CapturedProcess:
    """Run one program, capture its output, and stop it on timeout or cancel.

    A cancel callback may raise an error. That error is raised again after the
    process is stopped. A timeout returns timed_out=True with no output.
    """
    if callable(cancel):
        cancel()
    try:
        proc = subprocess.Popen(
            list(args),
            stdin=subprocess.PIPE if input_bytes is not None else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=creationflags,
        )
    except OSError:
        raise
    done = threading.Event()
    result: dict[str, Any] = {}

    def communicate() -> None:
        try:
            result["value"] = proc.communicate(input=input_bytes)
        except Exception as exc:  # noqa: BLE001 - keep the wait error for the caller
            result["error"] = exc
        finally:
            done.set()

    threading.Thread(target=communicate, name="macrunner-process-run", daemon=True).start()
    deadline = time.monotonic() + timeout if timeout and timeout > 0 else None
    timed_out = False
    while not done.is_set():
        try:
            if callable(cancel):
                cancel()
        except BaseException:
            stop_process(proc, timeout=stop_timeout)
            done.wait(stop_timeout)
            raise
        if deadline is not None and time.monotonic() >= deadline:
            timed_out = True
            stop_process(proc, timeout=stop_timeout)
            done.wait(stop_timeout)
            break
        done.wait(poll_interval)
    if timed_out:
        return CapturedProcess(124, b"", b"", timed_out=True)
    if result.get("error") is not None:
        raise result["error"]
    stdout, stderr = result.get("value", (b"", b""))
    return CapturedProcess(int(proc.returncode), stdout or b"", stderr or b"")
