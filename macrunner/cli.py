"""Command line interface for MacRunner."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from queue import Empty as QueueEmpty, Queue
from typing import Any, Callable
from urllib.parse import quote, urlencode

from . import APP_NAME, __version__, startup
from .commands import COMMANDS
from .complete import completion_script
from .config import ConfigStore
from .library import match_app_record
from .provision import DEFAULT_DISK_GB, DEFAULT_MACOS_VERSION, MACOS_VERSIONS
from .qemu import DEFAULT_SHUTDOWN_TIMEOUT, MAX_SHUTDOWN_TIMEOUT, _is_pid_alive, normalize_shutdown_timeout
from .server import (
    ACCESS_KEY_HEADER,
    ACCESS_KEY_PARAM,
    AppContext,
    DEFAULT_PORT,
    ensure_bind_allowed,
    is_loopback_bind_host,
    make_server,
)
from .sshkey import ensure_ssh_key
from .support import (
    env_secret_values,
    redact_install_log,
    redact_job_text,
    redact_job_value,
    redact_log_meta,
    redact_queue_json,
)
from .tray import TrayController, create_tray, tray_icon_path, tray_supported
from .transfer import transfer_filename
from .util import AppError, atomic_write_json, default_data_dir, format_bytes, now_iso, read_json

def _print_error(message: str) -> None:
    print(f"Error: {message}", file=sys.stderr)


def _print_pkg_only_guide(data: Any) -> None:
    packages = data.get("packages") if isinstance(data, dict) else None
    if isinstance(packages, list) and packages:
        print("  Installer package: " + ", ".join(str(item) for item in packages[:5]), file=sys.stderr)
    print("  Next steps:", file=sys.stderr)
    print("  1. Use a ZIP or .app build from the app maker if one is available, then run macrunner install on it.", file=sys.stderr)
    print("  2. Or copy the DMG to the Mac: macrunner send <path-to-DMG> --folder MacRunner", file=sys.stderr)
    print("  3. Open the Mac display, open the DMG in Finder, and run the .pkg installer inside macOS.", file=sys.stderr)
    print("  4. Bring the installed app back from Applications: use Get app from Mac in MacRunner, or run: macrunner return-app <App>", file=sys.stderr)


def _stop_timeout(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("timeout must be a number of seconds.") from None
    try:
        return normalize_shutdown_timeout(parsed)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from None


def _wait_timeout(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("timeout must be a number of seconds.") from None
    if not (0 < parsed < float("inf")):
        raise argparse.ArgumentTypeError("timeout must be a positive number of seconds.")
    return parsed


def _check_existing_server(port: int, access_key: str | None = None, base_url: str | None = None) -> bool:
    base = (base_url or f"http://127.0.0.1:{port}/").rstrip("/") + "/"
    url = f"{base}api/health"
    headers = {ACCESS_KEY_HEADER: access_key} if access_key else {}
    request = urllib.request.Request(url, headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=1.2) as response:
            data = json.loads(response.read().decode("utf-8"))
        return bool(data.get("ok") and data.get("name") == "MacRunner")
    except urllib.error.HTTPError as exc:
        try:
            exc.close()
        except Exception:
            pass
        return False
    except (OSError, ValueError, urllib.error.URLError):
        return False


def _state_access_key(state: Any) -> str | None:
    if isinstance(state, dict):
        key = state.get("access_key")
        if isinstance(key, str) and key:
            return key
    return None


def _base_browser_url(host: str, port: int) -> str:
    if host in ("0.0.0.0", ""):
        browser_host = "127.0.0.1"
    elif host == "::":
        browser_host = "::1"
    else:
        browser_host = host
    if ":" in browser_host and not browser_host.startswith("["):
        browser_host = f"[{browser_host}]"
    return f"http://{browser_host}:{port}/"


def _url_with_access_key(url: str, access_key: str) -> str:
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}{ACCESS_KEY_PARAM}={quote(access_key, safe='')}"


def _existing_server_link(state: Any, host: str, port: int) -> str | None:
    state_dict = state if isinstance(state, dict) else {}
    base_url = str(state_dict.get("url") or _base_browser_url(host, port))
    access_key = _state_access_key(state_dict)
    if not _check_existing_server(port, access_key, base_url):
        return None
    return _url_with_access_key(base_url, access_key) if access_key else base_url


def _open_browser(url: str) -> None:
    try:
        webbrowser.open(url)
    except Exception:
        pass


def _lifecycle_config(context: AppContext) -> dict[str, Any] | None:
    try:
        cfg = context.config_store.load()
    except Exception as exc:
        print(f"Warning: MacRunner could not read its settings: {exc}", file=sys.stderr, flush=True)
        return None
    return cfg if isinstance(cfg, dict) else None


def _auto_start_vm(context: AppContext) -> bool:
    cfg = _lifecycle_config(context)
    runtime = cfg.get("runtime") if cfg else None
    runtime = runtime if isinstance(runtime, dict) else {}
    if runtime.get("mode", "qemu") != "qemu" or not runtime.get("auto_start_vm"):
        return False
    try:
        result = context.runtime.start_vm()
    except AppError as exc:
        print(f"Warning: MacRunner could not start the macOS VM automatically: {exc.message}", file=sys.stderr, flush=True)
        return False
    except Exception as exc:
        print(f"Warning: MacRunner could not start the macOS VM automatically: {exc}", file=sys.stderr, flush=True)
        return False
    if isinstance(result, dict) and result.get("already_running"):
        return False
    print("Started the macOS VM automatically.", flush=True)
    return True


def _stop_vm_on_exit(context: AppContext) -> bool:
    cfg = _lifecycle_config(context)
    runtime = cfg.get("runtime") if cfg else None
    runtime = runtime if isinstance(runtime, dict) else {}
    if runtime.get("mode", "qemu") != "qemu" or not runtime.get("stop_vm_on_exit"):
        return False
    try:
        status = context.runtime.qemu.status(cfg)
    except Exception:
        status = {}
    if not isinstance(status, dict) or not status.get("running"):
        return False
    print("Stopping the macOS VM before MacRunner exits…", flush=True)
    try:
        result = context.runtime.stop_vm()
    except AppError as exc:
        print(f"Warning: MacRunner could not stop the macOS VM on exit: {exc.message}", file=sys.stderr, flush=True)
        return False
    except Exception as exc:
        print(f"Warning: MacRunner could not stop the macOS VM on exit: {exc}", file=sys.stderr, flush=True)
        return False
    if isinstance(result, dict) and result.get("was_running"):
        if result.get("forced"):
            print("macOS did not shut down in time. MacRunner forced the VM to stop.", flush=True)
        elif result.get("shutdown") == "exited":
            print("The macOS VM exited before the shutdown request was delivered.", flush=True)
        else:
            print("The macOS VM shut down cleanly.", flush=True)
    return True


def cmd_serve(args: argparse.Namespace) -> int:
    host = str(getattr(args, "host", "127.0.0.1")).strip()
    port = int(args.port)
    allow_remote = bool(getattr(args, "allow_remote", False))
    ensure_bind_allowed(host, allow_remote)
    env_home = os.environ.get("MACRUNNER_HOME")
    data_dir = Path(env_home).expanduser() if env_home else None
    context = AppContext(data_dir)
    state_path = context.data_dir / "server_state.json"
    state = read_json(state_path, None)
    if isinstance(state, dict) and isinstance(state.get("pid"), int) and state.get("port") == port and _is_pid_alive(state["pid"]):
        url = _existing_server_link(state, host, port)
        if url:
            print(f"{APP_NAME} is already running at {url}")
            if not args.no_browser and not getattr(args, "tray", False):
                _open_browser(url)
            return 0
    cfg = _lifecycle_config(context)
    runtime_cfg = cfg.get("runtime") if cfg else None
    runtime_cfg = runtime_cfg if isinstance(runtime_cfg, dict) else {}
    sign_in_enabled = bool(runtime_cfg.get("start_at_sign_in"))
    tray_requested = bool(getattr(args, "tray", False))
    if tray_requested and not tray_supported():
        raise AppError("The MacRunner tray icon is available on Windows only.", code="tray_unsupported")
    if sign_in_enabled:
        sign_in_result = startup.sync_start_at_sign_in(True, strict=False)
        if sign_in_result.get("error"):
            print(f"Warning: {sign_in_result['error']}", file=sys.stderr, flush=True)
        elif not sign_in_result.get("supported"):
            print("Warning: Starting MacRunner at Windows sign-in is available on Windows only.", file=sys.stderr, flush=True)
    want_tray = tray_requested or (sign_in_enabled and tray_supported())
    try:
        httpd = make_server(host, port, app_context=context, allow_remote=allow_remote)
    except OSError as exc:
        if getattr(exc, "errno", None) in (48, 98, 10048) or "in use" in str(exc).lower() or "address already" in str(exc).lower():
            fallback_state = read_json(state_path, None)
            url = _existing_server_link(fallback_state, host, port)
            if url:
                print(f"{APP_NAME} is already running at {url}")
                if not args.no_browser and not getattr(args, "tray", False):
                    _open_browser(url)
                return 0
            _print_error(f"Port {port} is already in use by another program. Use --port to choose another port.")
            return 1
        _print_error(f"MacRunner could not listen on {host}:{port}: {exc}")
        return 1
    base_url = _base_browser_url(host, port)
    access_key = str(getattr(httpd, "access_key", "") or "")
    url = _url_with_access_key(base_url, access_key) if access_key else base_url
    state_payload: dict[str, Any] = {
        "pid": os.getpid(),
        "port": port,
        "host": host,
        "url": base_url,
        "started_at": now_iso(),
    }
    if access_key:
        state_payload["access_key"] = access_key
    atomic_write_json(state_path, state_payload)
    print(f"{APP_NAME} {__version__}", flush=True)
    print(f"Local URL: {url}", flush=True)
    if not is_loopback_bind_host(host):
        print("Network access is enabled for this run. Use the same link with this PC's IP address from another device.", flush=True)
    print(f"Data folder: {context.data_dir}", flush=True)
    _auto_start_vm(context)
    print("Press Ctrl+C to stop MacRunner.", flush=True)
    if not tray_requested and not args.no_browser and not os.environ.get("MACRUNNER_NO_BROWSER"):
        timer = threading.Timer(0.5, _open_browser, args=(url,))
        timer.daemon = True
        timer.start()

    tray_controller: TrayController | None = None

    def request_shutdown(*_signal_args: Any) -> None:
        threading.Thread(target=httpd.shutdown, daemon=True).start()
        if tray_controller is not None:
            tray_controller.stop()

    if tray_supported():
        tray_controller = TrayController(
            on_open=lambda: _open_browser(url),
            on_exit=request_shutdown,
            icon_path=tray_icon_path(),
            tooltip=f"{APP_NAME} - click to open",
            forced=tray_requested and not sign_in_enabled,
            supported=True,
            factory=create_tray,
        )
        context.tray_sync = tray_controller.sync

    try:
        import signal

        if hasattr(signal, "SIGTERM"):
            try:
                signal.signal(signal.SIGTERM, request_shutdown)
            except (ValueError, OSError):
                pass
    except Exception:
        pass
    try:
        if want_tray and tray_controller is not None:
            try:
                tray_controller.sync(sign_in_enabled, context.latest_preflight_failed_count())
                print("MacRunner is in the tray. Open it from the tray icon or press Ctrl+C to stop.", flush=True)
            except AppError as exc:
                if tray_requested:
                    raise
                print(f"Warning: {exc.message}", file=sys.stderr, flush=True)
            except Exception as exc:
                if tray_requested:
                    raise AppError(f"MacRunner could not show the tray icon: {exc}", code="tray_failed") from None
                print(f"Warning: MacRunner could not show the tray icon: {exc}", file=sys.stderr, flush=True)
        httpd.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        print("\nStopping MacRunner…", flush=True)
    finally:
        if tray_controller is not None:
            try:
                tray_controller.stop()
            except Exception:
                pass
        _stop_vm_on_exit(context)
        httpd.server_close()
        current = read_json(state_path, None)
        if isinstance(current, dict) and current.get("pid") == os.getpid():
            try:
                state_path.unlink(missing_ok=True)
            except OSError:
                pass
    return 0


def _context() -> AppContext:
    return AppContext()


def _live_server() -> dict[str, str] | None:
    """Return the base URL and access key of the running MacRunner server, if any."""
    state = read_json(default_data_dir() / "server_state.json", None)
    if not isinstance(state, dict):
        return None
    port = state.get("port")
    pid = state.get("pid")
    if not isinstance(port, int) or not isinstance(pid, int) or not _is_pid_alive(pid):
        return None
    base = str(state.get("url") or _base_browser_url("127.0.0.1", port)).rstrip("/") + "/"
    access_key = _state_access_key(state)
    if not _check_existing_server(port, access_key, base):
        return None
    return {"base": base, "access_key": access_key or ""}


def _server_http_error(exc: urllib.error.HTTPError) -> AppError:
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


def _server_open(
    server: dict[str, str],
    method: str,
    path: str,
    *,
    data: bytes | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 15.0,
) -> tuple[bytes, dict[str, str]]:
    url = server["base"] + path.lstrip("/")
    request_headers: dict[str, str] = {"Accept": "application/json"}
    if server["access_key"]:
        request_headers[ACCESS_KEY_HEADER] = server["access_key"]
    if headers:
        request_headers.update(headers)
    request = urllib.request.Request(url, data=data, headers=request_headers, method=method)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            body = response.read()
            return body, {key.lower(): value for key, value in response.headers.items()}
    except urllib.error.HTTPError as exc:
        raise _server_http_error(exc) from None
    except (OSError, ValueError, urllib.error.URLError) as exc:
        reason = getattr(exc, "reason", exc)
        raise AppError(f"MacRunner did not answer: {reason}", code="server_unreachable", status=503) from None


def _server_api(
    server: dict[str, str],
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    *,
    timeout: float = 15.0,
) -> dict[str, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else None
    raw, _headers = _server_open(server, method, path, data=data, headers=headers, timeout=timeout)
    try:
        payload = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise AppError("MacRunner returned an unexpected answer.", code="server_error", status=502) from None
    if not isinstance(payload, dict):
        raise AppError("MacRunner returned an unexpected answer.", code="server_error", status=502)
    return payload


def _match_app_record(apps: list[Any], identifier: str) -> dict[str, Any] | None:
    return match_app_record([record for record in apps if isinstance(record, dict)], identifier)


def _server_apps(server: dict[str, str]) -> list[dict[str, Any]]:
    payload = _server_api(server, "GET", "/api/apps")
    apps = payload.get("apps")
    return [item for item in apps if isinstance(item, dict)] if isinstance(apps, list) else []


def _resolve_server_app(server: dict[str, str], identifier: str) -> dict[str, Any]:
    record = _match_app_record(_server_apps(server), identifier)
    if record is None:
        raise AppError(
            f"No installed app matches “{identifier}”. Run `macrunner list` to see installed apps.",
            code="app_not_found",
            status=404,
        )
    return record


def _print_install_result(result: dict[str, Any], library_dir: Path) -> None:
    app = result.get("app") or {}
    print(f"Installed {app.get('name')} {app.get('version') or ''}".rstrip())
    print(f"  ID: {app.get('id')}")
    print(f"  Bundle: {app.get('bundle_name')}")
    if app.get("bundle_id"):
        print(f"  Bundle ID: {app['bundle_id']}")
    print(f"  Architectures: {', '.join(app.get('architectures') or []) or 'unknown'}")
    print(f"  Minimum macOS: {app.get('min_macos') or 'not declared'}")
    print(f"  Size: {format_bytes(app.get('size_bytes'))}")
    print(f"  Library folder: {library_dir}")
    log_id = result.get("log_id")
    if log_id:
        print(f"  Install log: {log_id} (export: macrunner logs --export {log_id} -o install.log)")
    warnings = result.get("warnings") or []
    if warnings:
        print("Warnings:")
        for warning in warnings:
            print(f"  - {warning}")


def _print_launch_progress(event: Any, state: dict[str, Any]) -> None:
    if not isinstance(event, dict):
        return
    phase = str(event.get("phase") or "")
    message = str(event.get("message") or "")
    if phase == "copying":
        if state.get("phase") != "copying":
            state["phase"] = "copying"
            state["bucket"] = -1
            print(f"  {message or 'Copying to the Mac…'}", flush=True)
        try:
            done = int(event.get("bytes_done") or 0)
            total = int(event.get("bytes_total") or 0)
        except (TypeError, ValueError):
            done = total = 0
        if total > 0:
            percent = max(0, min(100, int(done * 100 / total)))
            bucket = percent // 10
            if bucket != state.get("bucket"):
                state["bucket"] = bucket
                print(f"  Copying to the Mac: {percent}% ({format_bytes(done)} of {format_bytes(total)})", flush=True)
        return
    if phase and (phase != state.get("phase") or message != state.get("message")):
        state["phase"] = phase
        state["message"] = message
        if message:
            print(f"  {message}", flush=True)


def _print_launch_result(result: dict[str, Any], name: str) -> None:
    if result.get("started_vm"):
        print("  The macOS VM was started first.")
    if result.get("installed_now"):
        print("  The app was copied to the Mac first.")
    compatibility = result.get("compatibility")
    warning = compatibility.get("message") if isinstance(compatibility, dict) else ""
    if warning:
        print(f"  Note: {warning}")
    print(f"Launch request accepted for {name}.")


def _upload_progress_printer(name: str, total: int, *, enabled: bool) -> Any:
    last_bucket = [-1]

    def report(done: int) -> None:
        if not enabled:
            return
        percent = 100 if total <= 0 else max(0, min(100, int(done * 100 / total)))
        bucket = percent // 10
        if bucket != last_bucket[0]:
            last_bucket[0] = bucket
            print(f"  Uploading {name}: {percent}% ({format_bytes(done)} of {format_bytes(total)})", file=sys.stderr, flush=True)

    return report


def _upload_file_to_session(
    server: dict[str, str],
    session_id: str,
    relative_path: str | None,
    source: Path,
    chunk_size: int,
    on_bytes: Any,
    *,
    before_chunk: Any = None,
) -> int:
    total = source.stat().st_size
    base_path = f"/api/install/upload/{quote(session_id, safe='')}"
    offset = 0
    with source.open("rb") as handle:
        if total == 0:
            if callable(before_chunk):
                before_chunk()
            params = {"offset": "0", "total": "0"}
            if relative_path:
                params["path"] = relative_path
            _server_open(
                server,
                "PUT",
                f"{base_path}?{urlencode(params)}",
                data=b"",
                headers={"Content-Type": "application/octet-stream"},
                timeout=60.0,
            )
            on_bytes(0)
            return 0
        while offset < total:
            if callable(before_chunk):
                before_chunk()
            chunk = handle.read(chunk_size)
            if not chunk:
                raise AppError("The file changed while MacRunner uploaded it. Try again.", code="upload_failed", status=409)
            end = offset + len(chunk)
            params = {"offset": str(offset), "total": str(total)}
            if relative_path:
                params["path"] = relative_path
            _server_open(
                server,
                "PUT",
                f"{base_path}?{urlencode(params)}",
                data=chunk,
                headers={
                    "Content-Type": "application/octet-stream",
                    "Content-Range": f"bytes {offset}-{end - 1}/{total}",
                },
                timeout=120.0,
            )
            offset = end
            on_bytes(offset)
    return total


def _folder_upload_entries(folder: Path, root_name: str) -> list[tuple[str, Path]]:
    entries: list[tuple[str, Path]] = []
    for current, dirs, files in os.walk(folder):
        dirs.sort()
        for name in sorted(files):
            full = Path(current) / name
            relative = full.relative_to(folder).as_posix()
            entries.append((f"{root_name}/{relative}", full))
    return entries


def _wait_install_job(server: dict[str, str], job_id: str, *, stream: bool) -> dict[str, Any]:
    show_progress = bool(stream)
    config, secrets = _redaction_material(server=server)
    state = {"last_message": "", "step_stream": _JobStepStream()}

    def on_job(raw: dict[str, Any]) -> None:
        job = raw if isinstance(raw, dict) else {}
        status = str(job.get("status") or "")
        message = redact_job_text(str(job.get("message") or ""), config=config, extra_secrets=secrets)
        if show_progress:
            raw_steps = job.get("steps") if isinstance(job.get("steps"), list) else []
            steps = [
                redact_job_text(str(step), config=config, extra_secrets=secrets)
                for step in raw_steps
                if str(step)
            ]
            for step in state["step_stream"].next(steps):
                print(f"  {step}", file=sys.stderr, flush=True)
            if message and not steps and message != state["last_message"] and status == "running":
                print(f"  {message}", file=sys.stderr, flush=True)
        state["last_message"] = message

    try:
        return _follow_server_job_stream(server, job_id, deadline=None, timeout_error=None, on_job=on_job)
    except (_StreamUnavailable, _StreamDropped):
        pass
    path = f"/api/install/jobs/{quote(job_id, safe='')}"
    while True:
        payload = _server_api(server, "GET", path)
        job = payload.get("job") if isinstance(payload.get("job"), dict) else {}
        status = str(job.get("status") or "")
        message = redact_job_text(str(job.get("message") or ""), config=config, extra_secrets=secrets)
        if show_progress and message and message != state["last_message"] and status == "running":
            print(f"  {message}", file=sys.stderr, flush=True)
        state["last_message"] = message
        if status != "running":
            return job
        time.sleep(0.2)


def _acquire_upload_lease(server: dict[str, str], session_id: str, job_name: str) -> bool:
    path = f"/api/install/upload/{quote(session_id, safe='')}/lease"
    try:
        payload = _server_api(server, "POST", path, {"job_name": job_name}, timeout=10.0)
    except AppError:
        return False
    return bool(payload.get("leased"))


def _release_upload_lease(server: dict[str, str], session_id: str) -> None:
    path = f"/api/install/upload/{quote(session_id, safe='')}/lease"
    try:
        _server_api(server, "DELETE", path, timeout=10.0)
    except Exception:
        pass


def _install_via_server(server: dict[str, str], args: argparse.Namespace) -> int:
    source = Path(args.path)
    if not source.exists():
        raise AppError("The selected file or folder does not exist.", code="install_failed")
    resolved_name = source.resolve().name or "Install"
    is_folder = source.is_dir()
    stream = not bool(getattr(args, "json", False))
    begin = _server_api(
        server,
        "POST",
        "/api/install/begin",
        {"kind": "folder" if is_folder else "file", "filename": resolved_name},
        timeout=30.0,
    )
    session_id = str(begin.get("session_id") or "")
    if not session_id:
        raise AppError("MacRunner did not create an upload session.", code="upload_failed", status=502)
    try:
        chunk_size = max(64 * 1024, int(begin.get("chunk_size") or 2 * 1024 * 1024))
    except (TypeError, ValueError):
        chunk_size = 2 * 1024 * 1024
    session_path = f"/api/install/upload/{quote(session_id, safe='')}"
    acquired = _acquire_upload_lease(server, session_id, resolved_name)
    lease_state = {"acquired": acquired, "held": acquired, "at": time.monotonic()}

    def renew_lease() -> None:
        if not lease_state["held"]:
            return
        now = time.monotonic()
        if now - float(lease_state["at"]) < 5.0:
            return
        lease_state["at"] = now
        lease_state["held"] = _acquire_upload_lease(server, session_id, resolved_name)

    job_started = False
    try:
        if is_folder:
            root_name = str(begin.get("filename") or resolved_name)
            entries = _folder_upload_entries(source, root_name)
            total = sum(entry.stat().st_size for _relative, entry in entries)
            report = _upload_progress_printer(root_name, total, enabled=stream)
            done = 0
            for relative, entry in entries:
                base = done
                uploaded = _upload_file_to_session(
                    server,
                    session_id,
                    relative,
                    entry,
                    chunk_size,
                    lambda value, base=base: report(base + value),
                    before_chunk=renew_lease,
                )
                done = base + uploaded
        else:
            total = source.stat().st_size
            report = _upload_progress_printer(resolved_name, total, enabled=stream)
            _upload_file_to_session(server, session_id, None, source, chunk_size, report, before_chunk=renew_lease)
        if lease_state["acquired"]:
            _release_upload_lease(server, session_id)
            lease_state["acquired"] = False
            lease_state["held"] = False
        started = _server_api(
            server,
            "POST",
            "/api/install/commit",
            {"session_id": session_id, "background": True},
            timeout=60.0,
        )
        job = started.get("job") if isinstance(started.get("job"), dict) else {}
        job_id = str(job.get("id") or "")
        if not job_id:
            raise AppError("MacRunner did not start the install job.", code="install_failed", status=502)
        job_started = True
    except BaseException:
        if lease_state["acquired"]:
            _release_upload_lease(server, session_id)
        if not job_started:
            try:
                _server_api(server, "DELETE", session_path, timeout=10.0)
            except Exception:
                pass
        raise
    if lease_state["acquired"]:
        _release_upload_lease(server, session_id)
    try:
        job = _wait_install_job(server, job_id, stream=stream)
    except KeyboardInterrupt:
        try:
            _server_api(server, "POST", f"/api/install/jobs/{quote(job_id, safe='')}/cancel", timeout=10.0)
        except Exception:
            pass
        raise
    config, secrets = _redaction_material(server=server)
    status = str(job.get("status") or "")
    if status == "done":
        app = job.get("app") if isinstance(job.get("app"), dict) else {}
        result = {
            "app": app,
            "steps": list(job.get("steps") or []),
            "warnings": list(job.get("warnings") or []),
            "log_id": str(job.get("log_id") or ""),
        }
        safe_result = redact_job_value(result, config=config, extra_secrets=secrets)
        if not isinstance(safe_result, dict):
            safe_result = result
        if args.json:
            print(json.dumps(safe_result, indent=2, ensure_ascii=False))
            return 0
        _print_install_result(safe_result, default_data_dir() / "apps" / str(app.get("id") or ""))
        return 0
    if status == "canceled":
        raise AppError("The install was canceled.", code="install_canceled", status=409)
    error = job.get("error") if isinstance(job.get("error"), dict) else {}
    error_status = error.get("status")
    wrapped = AppError(
        redact_job_text(
            str(error.get("message") or "MacRunner could not install the app."),
            config=config,
            extra_secrets=secrets,
        ),
        code=str(error.get("code") or "install_failed"),
        status=error_status if isinstance(error_status, int) else 500,
        data=error.get("data") if isinstance(error.get("data"), dict) else None,
    )
    log_id = str(error.get("log_id") or job.get("log_id") or "")
    if log_id:
        wrapped.log_id = log_id  # type: ignore[attr-defined]
    raise wrapped


def _download_filename(headers: dict[str, str], fallback: str) -> str:
    match = re.search(r'filename="([^"]+)"', headers.get("content-disposition") or "")
    return match.group(1) if match else fallback


def _print_log_table(logs: list[dict[str, Any]]) -> None:
    print(f"{'ID':<16}  {'Status':<7}  {'Started':<19}  {'Source':<30}  Details")
    for item in logs:
        started = str(item.get("started_at") or "")[:19].replace("T", " ")
        status_label = str(item.get("status") or "")
        source_name = str(item.get("source_name") or "")[:30]
        details = str(item.get("app_name") or item.get("error_message") or "")
        print(f"{item.get('id', ''):<16}  {status_label:<7}  {started:<19}  {source_name:<30}  {details}")
    print("Export one: macrunner logs --export <id|latest> [-o FILE]")


def _server_log_list(server: dict[str, str], limit: int) -> list[dict[str, Any]]:
    try:
        count = max(1, int(limit))
    except (TypeError, ValueError):
        count = 20
    payload = _server_api(server, "GET", f"/api/install/logs?limit={count}")
    logs = payload.get("logs")
    if not isinstance(logs, list):
        return []
    config, secrets = _redaction_material(server=server)
    cleaned: list[dict[str, Any]] = []
    for item in logs:
        if not isinstance(item, dict):
            continue
        entry = {key: value for key, value in item.items() if key != "export_url"}
        safe = redact_log_meta(entry, config=config, extra_secrets=secrets)
        cleaned.append(safe if isinstance(safe, dict) else entry)
    return cleaned


def _logs_via_server(server: dict[str, str], args: argparse.Namespace) -> int:
    if args.export:
        log_id = str(args.export)
        if log_id == "latest":
            logs = _server_log_list(server, 1)
            if not logs:
                raise AppError("No install logs are saved yet.", code="install_log_not_found", status=404)
            log_id = str(logs[0].get("id") or "")
        raw, headers = _server_open(server, "GET", f"/api/install/logs/{quote(log_id, safe='')}/export", timeout=60.0)
        config, secrets = _redaction_material(server=server)
        safe_text = redact_job_text(raw.decode("utf-8", errors="replace"), config=config, extra_secrets=secrets)
        raw = safe_text.encode("utf-8")
        if args.output == "-":
            print(safe_text, end="")
            return 0
        filename = _download_filename(headers, f"{log_id}.log")
        if filename == f"{log_id}.log" and "filename=" not in (headers.get("content-disposition") or ""):
            meta = _server_api(server, "GET", f"/api/install/logs/{quote(log_id, safe='')}")
            log = meta.get("log") if isinstance(meta.get("log"), dict) else {}
            filename = str(log.get("filename") or filename)
        target = Path(args.output).expanduser() if args.output else Path.cwd() / filename
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(raw)
        except OSError as exc:
            raise AppError(f"MacRunner could not write the install log: {exc}", code="export_failed") from None
        print(f"Exported install log to {target}")
        return 0
    logs = _server_log_list(server, args.limit)
    if args.json:
        print(json.dumps({"logs": logs}, indent=2, ensure_ascii=False))
        return 0
    if not logs:
        print("No install logs yet. Run: macrunner install <file.dmg>")
        return 0
    _print_log_table(logs)
    return 0


def _launch_via_server(server: dict[str, str], args: argparse.Namespace) -> int:
    record = _resolve_server_app(server, args.app)
    print(f"Launching {record['name']} on the Mac…")
    started = _server_api(
        server,
        "POST",
        f"/api/apps/{quote(str(record.get('id') or ''), safe='')}/launch",
        {"background": True},
        timeout=30.0,
    )
    job = started.get("job") if isinstance(started.get("job"), dict) else {}
    job_id = str(job.get("id") or "")
    if not job_id:
        raise AppError("MacRunner did not start the launch job.", code="launch_failed", status=502)
    config, secrets = _redaction_material(server=server)
    state = {"phase": "", "message": "", "bucket": -1}

    def on_job(raw: dict[str, Any]) -> None:
        job_now = raw if isinstance(raw, dict) else {}
        if str(job_now.get("status") or "") != "running":
            return
        safe = redact_job_value(job_now, config=config, extra_secrets=secrets)
        if isinstance(safe, dict):
            _print_launch_progress(safe, state)

    job_path = f"/api/launch/jobs/{quote(job_id, safe='')}"
    final: dict[str, Any] | None = None
    try:
        try:
            final = _follow_server_job_stream(
                server, job_id, deadline=None, timeout_error=None, on_job=on_job
            )
        except (_StreamUnavailable, _StreamDropped):
            final = None
        if final is None:
            while True:
                payload = _server_api(server, "GET", job_path)
                current = payload.get("job") if isinstance(payload.get("job"), dict) else {}
                status = str(current.get("status") or "")
                if status != "running":
                    final = current
                    break
                on_job(current)
                time.sleep(0.1)
    except KeyboardInterrupt:
        try:
            _server_api(server, "POST", f"{job_path}/cancel", timeout=10.0)
        except Exception:
            pass
        raise
    job = final if isinstance(final, dict) else {}
    status = str(job.get("status") or "")
    if status == "done":
        raw_result = job.get("result") if isinstance(job.get("result"), dict) else {}
        safe_result = redact_job_value(raw_result, config=config, extra_secrets=secrets)
        _print_launch_result(
            safe_result if isinstance(safe_result, dict) else raw_result, str(record["name"])
        )
        return 0
    if status == "canceled":
        raise AppError("The launch was canceled.", code="launch_canceled", status=409)
    error = job.get("error") if isinstance(job.get("error"), dict) else {}
    error_status = error.get("status")
    raise AppError(
        redact_job_text(
            str(error.get("message") or "MacRunner could not launch the app."),
            config=config,
            extra_secrets=secrets,
        ),
        code=str(error.get("code") or "launch_failed"),
        status=error_status if isinstance(error_status, int) else 500,
    )


def cmd_install(args: argparse.Namespace) -> int:
    server = _live_server()
    if server is not None:
        return _install_via_server(server, args)
    context = _context()
    result = context.installer.install_path(Path(args.path), log=(lambda message: print(f"  {message}", file=sys.stderr)) if not args.json else None)
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    app = result["app"]
    _print_install_result(result, context.library.app_dir(app["id"]))
    return 0


def cmd_logs(args: argparse.Namespace) -> int:
    if args.output and not args.export:
        raise AppError("Use --output with --export.", code="bad_request")
    server = _live_server()
    if server is not None:
        return _logs_via_server(server, args)
    context = _context()
    config, secrets = _redaction_material(context=context)
    if args.export:
        log_id = args.export
        if log_id == "latest":
            logs = context.install_logs.list_logs(1)
            if not logs:
                raise AppError("No install logs are saved yet.", code="install_log_not_found", status=404)
            log_id = str(logs[0]["id"])
        item = context.install_logs.export_path(log_id)
        if item is None:
            raise AppError("This install log was not found. It may have been removed.", code="install_log_not_found", status=404)
        source, filename = item
        try:
            text = redact_job_text(
                source.read_text(encoding="utf-8", errors="replace"),
                config=config,
                extra_secrets=secrets,
            )
        except OSError as exc:
            raise AppError(f"MacRunner could not read the install log: {exc}", code="export_failed") from None
        if args.output == "-":
            print(text, end="")
            return 0
        target = Path(args.output).expanduser() if args.output else Path.cwd() / filename
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        except OSError as exc:
            raise AppError(f"MacRunner could not write the install log: {exc}", code="export_failed") from None
        print(f"Exported install log to {target}")
        return 0
    logs = context.install_logs.list_logs(args.limit)
    safe_logs: list[dict[str, Any]] = []
    for item in logs:
        safe = redact_log_meta(item, config=config, extra_secrets=secrets)
        safe_logs.append(safe if isinstance(safe, dict) else item)
    if args.json:
        print(json.dumps({"logs": safe_logs}, indent=2, ensure_ascii=False))
        return 0
    if not safe_logs:
        print("No install logs yet. Run: macrunner install <file.dmg>")
        return 0
    _print_log_table(safe_logs)
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    server = _live_server()
    if server is not None:
        apps = _server_apps(server)
    else:
        context = _context()
        apps = context.library.list_apps()
    if args.json:
        print(json.dumps({"apps": apps}, indent=2, ensure_ascii=False))
        return 0
    if not apps:
        print("No apps installed yet. Run: macrunner install <file.dmg>")
        return 0
    print(f"{'ID':<12}  {'Name':<28}  {'Version':<12}  {'Architectures':<18}  {'Size':>10}")
    for app in apps:
        name = str(app.get("name") or "")[:28]
        version = str(app.get("version") or "")[:12]
        archs = ",".join(app.get("architectures") or []) or "unknown"
        print(f"{app['id']:<12}  {name:<28}  {version:<12}  {archs[:18]:<18}  {format_bytes(app.get('size_bytes')):>10}")
    return 0


def _resolve_app(context: AppContext, identifier: str) -> dict[str, Any]:
    record = context.library.find_app(identifier)
    if record is None:
        raise AppError(f"No installed app matches “{identifier}”. Run `macrunner list` to see installed apps.", code="app_not_found", status=404)
    return record


def cmd_launch(args: argparse.Namespace) -> int:
    server = _live_server()
    if server is not None:
        return _launch_via_server(server, args)
    context = _context()
    record = _resolve_app(context, args.app)
    print(f"Launching {record['name']} on the Mac…")
    state = {"phase": "", "message": "", "bucket": -1}
    result = context.runtime.launch(record["id"], progress=lambda event: _print_launch_progress(event, state))
    _print_launch_result(result, str(record["name"]))
    return 0


def cmd_quit(args: argparse.Namespace) -> int:
    server = _live_server()
    if server is not None:
        record = _resolve_server_app(server, args.app)
        _server_api(server, "POST", f"/api/apps/{quote(str(record.get('id') or ''), safe='')}/quit")
        print(f"Quit request sent for {record['name']}.")
        return 0
    context = _context()
    record = _resolve_app(context, args.app)
    context.runtime.quit(record["id"])
    print(f"Quit request sent for {record['name']}.")
    return 0


def _confirm_remove(record: dict[str, Any], yes: bool) -> bool:
    if yes:
        return True
    if not sys.stdin.isatty():
        raise AppError("Use --yes to remove an app in a non-interactive session.")
    answer = input(f"Remove {record['name']} from this PC and the connected Mac? [y/N] ").strip().lower()
    if answer not in ("y", "yes"):
        print("Canceled.")
        return False
    return True


def _print_remove_note(remote: dict[str, Any]) -> None:
    if remote.get("warning"):
        print(f"  Note: {remote['warning']}")
    elif remote.get("remote_removed"):
        print("  Removed the Mac copy too.")


def cmd_remove(args: argparse.Namespace) -> int:
    server = _live_server()
    if server is not None:
        record = _resolve_server_app(server, args.app)
        if not _confirm_remove(record, args.yes):
            return 0
        payload = _server_api(server, "DELETE", f"/api/apps/{quote(str(record.get('id') or ''), safe='')}")
        print(f"Removed {record['name']} from the library.")
        _print_remove_note(payload)
        return 0
    context = _context()
    record = _resolve_app(context, args.app)
    if not _confirm_remove(record, args.yes):
        return 0
    context.library.remove_app(record["id"])
    remote = context.runtime.remove_remote(record["id"])
    print(f"Removed {record['name']} from the library.")
    _print_remove_note(remote)
    return 0


def _print_doctor_report(report: dict[str, Any], json_out: bool) -> int:
    if json_out:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        symbols = {"ok": "[OK]  ", "warn": "[WARN]", "fail": "[FAIL]", "info": "[INFO]"}
        for check in report.get("checks") or []:
            print(f"{symbols.get(check['status'], '[INFO]')} {check['label']}: {check['detail']}")
            if check.get("fix") and check["status"] in ("fail", "warn"):
                print(f"        Fix: {check['fix']}")
        summary = report.get("summary") or {}
        print(f"\n{summary.get('ok', 0)} checks passed, {summary.get('warns', 0)} warnings, {summary.get('fails', 0)} failures.")
    summary = report.get("summary") or {}
    return 1 if summary.get("fails") else 0


def cmd_doctor(args: argparse.Namespace) -> int:
    server = _live_server()
    if server is not None:
        report = _server_api(server, "GET", "/api/doctor?refresh=1", timeout=120.0)
        return _print_doctor_report(report, bool(args.json))
    context = _context()
    try:
        return _print_doctor_report(context.runtime.doctor(refresh=True), bool(args.json))
    finally:
        context.close()


def cmd_diagnostics(_args: argparse.Namespace) -> int:
    server = _live_server()
    if server is not None:
        payload = _server_api(server, "GET", "/api/diagnostics", timeout=120.0)
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0
    context = _context()
    try:
        print(json.dumps(context.diagnostics(), indent=2, ensure_ascii=False))
        return 0
    finally:
        context.close()


def _preflight_checks(args: argparse.Namespace) -> tuple[bool, bool, str | None]:
    check_all = bool(getattr(args, "all", False))
    check_recheck = bool(getattr(args, "recheck_failed", False))
    app_name = getattr(args, "app", None)
    if check_recheck and (check_all or app_name):
        raise AppError(
            "Choose one app, --all, or --recheck-failed.",
            code="bad_request",
            status=400,
        )
    if check_all and app_name:
        raise AppError("Choose one app or --all, not both.", code="bad_request", status=400)
    return check_all, check_recheck, app_name


def _print_preflight_result(result: dict[str, Any], json_out: bool) -> int:
    if json_out:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        for line in result.get("lines") or []:
            print(line)
        summary = result.get("summary") or {}
        print(f"{summary.get('passed', 0)} checks passed, {summary.get('failed', 0)} failed.")
        app_summary = result.get("app_summary")
        if isinstance(app_summary, dict):
            print(
                f"Apps: {app_summary.get('total', 0)} checked, "
                f"{app_summary.get('passed', 0)} passed, {app_summary.get('failed', 0)} failed."
            )
    return 0 if result.get("ok") else 1


def cmd_preflight(args: argparse.Namespace) -> int:
    server = _live_server()
    if server is not None:
        check_all, check_recheck, app_name = _preflight_checks(args)
        body: dict[str, Any] = {}
        if app_name:
            body["app_id"] = str(_resolve_server_app(server, app_name).get("id") or "")
        elif check_all:
            body["all_apps"] = True
            if check_recheck:
                body["recheck_failed"] = True
        elif check_recheck:
            body["recheck_failed"] = True
        payload = _server_api(server, "POST", "/api/runtime/preflight", body, timeout=300.0)
        result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
        return _print_preflight_result(result, bool(args.json))
    context = _context()
    try:
        check_all, check_recheck, app_name = _preflight_checks(args)
        app_id = None
        if app_name:
            record = context.library.find_app(app_name)
            if record is None:
                raise AppError(
                    f"No installed app matches “{app_name}”. Run `macrunner list` to see installed apps.",
                    code="app_not_found",
                    status=404,
                )
            app_id = str(record.get("id") or "")
        result = context.preflight.run(app_id, all_apps=check_all, recheck_failed=check_recheck)
        return _print_preflight_result(result, bool(args.json))
    finally:
        context.close()


def cmd_verify_windows(args: argparse.Namespace) -> int:
    context = _context()
    try:
        config: dict[str, Any] | None = None
        config_error = ""
        try:
            config = context.config_store.load_strict()
        except Exception as exc:
            config_error = str(exc) or "MacRunner could not read its settings."

        def set_sign_in(enabled: bool) -> None:
            current = context.config_store.load_strict()
            runtime = dict(current.get("runtime") or {}) if isinstance(current, dict) else {}
            runtime["start_at_sign_in"] = bool(enabled)
            context.config_store.update({"runtime": runtime})

        registry = startup.default_registry()
        install_dir = getattr(args, "install_dir", None)
        if getattr(args, "fix", False):
            outcome = startup.fix_windows_install(
                registry=registry,
                install_dir=install_dir,
                config=config,
                config_error=config_error,
                set_sign_in=set_sign_in,
            )
            checks = outcome["checks"]
            changes = outcome["changes"]
            error = outcome["error"]
            root_text = outcome["install_dir"]
        else:
            checks = startup.verify_windows_install(
                registry=registry,
                install_dir=install_dir,
                config=config,
                config_error=config_error,
            )
            changes = []
            error = ""
            root_text = str(startup.resolve_install_dir(install_dir))
        ok = all(check.get("ok") for check in checks)
        payload = {
            "ok": ok,
            "install_dir": root_text,
            "checks": checks,
            "changes": changes,
            "changed": bool(changes),
            "error": error,
        }
        if getattr(args, "json", False):
            print(json.dumps(payload, indent=2, ensure_ascii=False))
            return 0 if ok else 1
        if getattr(args, "fix", False):
            if changes:
                for change in changes:
                    print(f"FIXED {change.get('label', 'Check')}: {change.get('message', '')}")
            elif error:
                print(f"ERROR {error}")
            elif not ok:
                print("No changes made because another check still fails.")
            else:
                print("No changes needed.")
        for check in checks:
            print(check["line"])
        return 0 if ok else 1
    finally:
        context.close()


def _write_support_bundle(data: bytes, filename: str, output: str | None) -> int:
    if output == "-":
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()
        return 0
    target = Path(output).expanduser() if output else Path.cwd() / filename
    if target.is_dir():
        target = target / filename
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    print(f"Saved support bundle ({format_bytes(len(data))}) to {target}.")
    return 0


def cmd_support_bundle(args: argparse.Namespace) -> int:
    server = _live_server()
    if server is not None:
        data, headers = _server_open(server, "GET", "/api/support/bundle", timeout=300.0)
        filename = _download_filename(headers, "macrunner-support.zip")
        return _write_support_bundle(data, filename, args.output)
    context = _context()
    try:
        data, filename = context.support_bundle()
        return _write_support_bundle(data, filename, args.output)
    finally:
        context.close()


def _send_via_server(server: dict[str, str], args: argparse.Namespace) -> dict[str, Any]:
    source = Path(args.path)
    if not source.exists():
        raise AppError("The selected file does not exist.", code="transfer_failed")
    if source.is_dir():
        raise AppError("Only one file can be sent at a time. Choose a file.", code="transfer_failed")
    filename = source.resolve().name or source.name
    stream = not bool(getattr(args, "json", False))
    begin = _server_api(server, "POST", "/api/install/begin", {"kind": "file", "filename": filename}, timeout=30.0)
    session_id = str(begin.get("session_id") or "")
    if not session_id:
        raise AppError("MacRunner did not create an upload session.", code="upload_failed", status=502)
    try:
        chunk_size = max(64 * 1024, int(begin.get("chunk_size") or 2 * 1024 * 1024))
    except (TypeError, ValueError):
        chunk_size = 2 * 1024 * 1024
    session_path = f"/api/install/upload/{quote(session_id, safe='')}"
    acquired = _acquire_upload_lease(server, session_id, filename)
    lease_state = {"acquired": acquired, "held": acquired, "at": time.monotonic()}

    def renew_lease() -> None:
        if not lease_state["held"]:
            return
        now = time.monotonic()
        if now - float(lease_state["at"]) < 5.0:
            return
        lease_state["at"] = now
        lease_state["held"] = _acquire_upload_lease(server, session_id, filename)

    sent = False
    try:
        total = source.stat().st_size
        report = _upload_progress_printer(filename, total, enabled=stream)
        _upload_file_to_session(server, session_id, None, source, chunk_size, report, before_chunk=renew_lease)
        if lease_state["acquired"]:
            _release_upload_lease(server, session_id)
            lease_state["acquired"] = False
            lease_state["held"] = False
        result = _server_api(
            server,
            "POST",
            "/api/transfer/send",
            {"session_id": session_id, "folder": args.folder},
            timeout=1800.0,
        )
        sent = True
    except BaseException:
        if lease_state["acquired"]:
            _release_upload_lease(server, session_id)
        if not sent:
            try:
                _server_api(server, "DELETE", session_path, timeout=10.0)
            except Exception:
                pass
        raise
    if result.get("canceled"):
        raise AppError("The file transfer was canceled.", code="transfer_canceled", status=409)
    return result


def cmd_send(args: argparse.Namespace) -> int:
    server = _live_server()
    if server is not None:
        result = _send_via_server(server, args)
    else:
        context = _context()
        result = context.transfers.send_local(Path(args.path), args.folder)
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    print(f"Sent {result['filename']} ({format_bytes(result.get('size_bytes'))}) to {result['remote_path']} on the Mac.")
    return 0


def _receive_via_server(server: dict[str, str], args: argparse.Namespace) -> dict[str, Any]:
    filename = transfer_filename(args.remote_path)
    target = Path(args.output).expanduser() if args.output else Path.cwd() / filename
    if target.is_dir():
        target = target / filename
    prepared = _server_api(
        server,
        "POST",
        "/api/transfer/prepare-download",
        {"path": args.remote_path},
        timeout=1800.0,
    )
    token = str(prepared.get("token") or "")
    if not token:
        raise AppError("MacRunner did not prepare the download.", code="download_failed", status=502)
    filename = str(prepared.get("filename") or filename)
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_name(f".{target.name}.download-{os.getpid()}-{time.time_ns()}")
    request = urllib.request.Request(
        server["base"] + f"api/transfer/download/{quote(token, safe='')}", method="GET"
    )
    if server["access_key"]:
        request.add_header(ACCESS_KEY_HEADER, server["access_key"])
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    total = 0
    try:
        try:
            with opener.open(request, timeout=300.0) as response, part.open("wb") as handle:
                while True:
                    chunk = response.read(1024 * 256)
                    if not chunk:
                        break
                    handle.write(chunk)
                    total += len(chunk)
        except urllib.error.HTTPError as exc:
            raise _server_http_error(exc) from None
        except (OSError, ValueError, urllib.error.URLError) as exc:
            reason = getattr(exc, "reason", exc)
            raise AppError(f"MacRunner could not download the file: {reason}", code="download_failed", status=503) from None
        os.replace(part, target)
    except BaseException:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    size_field = prepared.get("size_bytes")
    size_bytes = int(size_field) if isinstance(size_field, (int, float)) else total
    return {"ok": True, "filename": filename, "path": str(target), "size_bytes": size_bytes}


def cmd_receive(args: argparse.Namespace) -> int:
    server = _live_server()
    if server is not None:
        result = _receive_via_server(server, args)
    else:
        context = _context()
        filename = transfer_filename(args.remote_path)
        target = Path(args.output).expanduser() if args.output else Path.cwd() / filename
        if target.is_dir():
            target = target / filename
        result = context.transfers.download_to(args.remote_path, target)
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    print(f"Saved {result['filename']} ({format_bytes(result.get('size_bytes'))}) to {result['path']}.")
    return 0


def _print_mac_apps(result: dict[str, Any], json_out: bool) -> int:
    if json_out:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    apps = result.get("apps") or []
    if not apps:
        print("No apps found in /Applications or ~/Applications on the Mac.")
        return 0
    print(f"{'App':<32}  {'Folder':<15}  Modified")
    for app in apps:
        name = str(app.get("name") or "")[:32]
        folder = str(app.get("folder") or "")[:15]
        modified = str(app.get("modified_at") or "")[:16].replace("T", " ")
        print(f"{name:<32}  {folder:<15}  {modified}")
    if result.get("truncated"):
        print("Showing the 300 newest apps. Use the full .app path with return-app for others.")
    print("Bring one back: macrunner return-app <app-name-or-path>")
    return 0


def cmd_mac_apps(args: argparse.Namespace) -> int:
    server = _live_server()
    if server is not None:
        result = _server_api(server, "GET", "/api/transfer/mac-apps", timeout=120.0)
        return _print_mac_apps(result, bool(args.json))
    context = _context()
    result = context.transfers.list_mac_apps()
    return _print_mac_apps(result, bool(args.json))


def _match_mac_app(apps: list[dict[str, Any]], target: str) -> dict[str, Any]:
    query = target.strip().lower()
    wanted = query if query.endswith(".app") else f"{query}.app"
    exact = [app for app in apps if str(app.get("name") or "").lower() == wanted]
    if len(exact) == 1:
        return exact[0]
    stem = query[:-4] if query.endswith(".app") else query
    matches = exact or [app for app in apps if stem and stem in str(app.get("name") or "").lower()]
    if not matches:
        raise AppError(
            f"No app on the Mac matches “{target}”. Run `macrunner mac-apps` to list apps.",
            code="app_not_found",
            status=404,
        )
    if len(matches) > 1:
        closer = [app for app in matches if str(app.get("name") or "").lower().removesuffix(".app") == stem]
        if len(closer) == 1:
            return closer[0]
        names = ", ".join(str(app.get("name") or app.get("path") or "") for app in matches[:6])
        raise AppError(
            f"More than one app on the Mac matches “{target}”: {names}. Use the full app name or path.",
            code="ambiguous_app",
            status=409,
        )
    return matches[0]


def _print_return_app_result(result: dict[str, Any], remote_path: str, json_out: bool) -> int:
    if json_out:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    app = result.get("app") or {}
    name = app.get("name") or remote_path.rstrip("/").rsplit("/", 1)[-1]
    version = app.get("version") or ""
    print(f"Added {name} {version}".rstrip() + " to the library.")
    if app.get("id"):
        print(f"  ID: {app['id']}")
    print(f"  Copied from: {result.get('remote_path') or remote_path}")
    log_id = result.get("log_id")
    if log_id:
        print(f"  Install log: {log_id} (export: macrunner logs --export {log_id} -o install.log)")
    for warning in result.get("warnings") or []:
        print(f"  Note: {warning}")
    return 0


def cmd_return_app(args: argparse.Namespace) -> int:
    server = _live_server()
    if server is not None:
        target = str(args.app or "").strip()
        if not target:
            raise AppError("Enter an app name or path in /Applications on the Mac.", code="bad_request")
        remote_path = target
        if "/" not in target and not target.startswith("~"):
            listing = _server_api(server, "GET", "/api/transfer/mac-apps", timeout=120.0)
            remote_path = str(_match_mac_app(listing.get("apps") or [], target).get("path") or "")
        result = _server_api(server, "POST", "/api/transfer/mac-app", {"path": remote_path}, timeout=1800.0)
        return _print_return_app_result(result, remote_path, bool(args.json))
    context = _context()
    target = str(args.app or "").strip()
    if not target:
        raise AppError("Enter an app name or path in /Applications on the Mac.", code="bad_request")
    remote_path = target
    if "/" not in target and not target.startswith("~"):
        listing = context.transfers.list_mac_apps()
        remote_path = str(_match_mac_app(listing.get("apps") or [], target).get("path") or "")
    result = context.transfers.import_mac_app(remote_path)
    return _print_return_app_result(result, remote_path, bool(args.json))


def _print_cleanup_result(result: dict[str, Any], args: argparse.Namespace) -> int:
    if args.json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0 if not result.get("failed") else 1
    if args.clean:
        print(
            f"Removed {format_bytes(result.get('removed_bytes'))} in {result.get('removed_files', 0)} files "
            f"({len(result.get('removed_ids') or [])} item groups)."
        )
        for failure in result.get("failed") or []:
            print(f"  Warning: {failure.get('path')}: {failure.get('error')}")
        snapshot = result.get("snapshot") or {}
        remaining = int(snapshot.get("total_reclaimable_bytes") or 0)
        if remaining:
            print(f"Still reclaimable: {format_bytes(remaining)}.")
        return 0 if not result.get("failed") else 1
    items = result.get("items") or []
    if not items:
        print("Nothing to clean up. MacRunner data looks tidy.")
        return 0
    print(f"Reclaimable: {format_bytes(result.get('total_reclaimable_bytes'))}")
    for item in items:
        status_label = "ready" if item.get("safe_to_remove") else "active"
        print(f"  {item.get('id'):<18} {format_bytes(item.get('bytes')):>10}  {status_label:<7}  {item.get('label')}")
    print("Run `macrunner cleanup --clean` to remove the safe items.")
    return 0


def cmd_cleanup(args: argparse.Namespace) -> int:
    server = _live_server()
    if server is not None:
        if args.clean:
            body = {"ids": args.ids} if args.ids else {}
            result = _server_api(server, "POST", "/api/runtime/storage/clean", body, timeout=600.0)
        else:
            result = _server_api(server, "GET", "/api/runtime/storage", timeout=60.0)
        return _print_cleanup_result(result, args)
    context = _context()
    if args.clean:
        result = context.clean_storage(args.ids if args.ids else None)
    else:
        result = context.storage_payload()
    return _print_cleanup_result(result, args)


def _print_queue_json(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2, ensure_ascii=False))


def _queue_item_name(items: Any, item_id: str, fallback: str = "") -> str:
    if isinstance(items, list):
        for entry in items:
            if isinstance(entry, dict) and entry.get("id") == item_id:
                return str(entry.get("app_name") or fallback or item_id)
    return fallback or item_id


def _queue_item(snapshot: dict[str, Any], item_id: str) -> dict[str, Any] | None:
    items = snapshot.get("items") or []
    return next((entry for entry in items if isinstance(entry, dict) and entry.get("id") == item_id), None)


def _waiting_queue_item(snapshot: dict[str, Any], item_id: str) -> dict[str, Any]:
    match = _queue_item(snapshot, item_id)
    if match is None:
        raise AppError("This queue item was not found. It may have been removed.", code="queue_item_not_found", status=404)
    status = str(match.get("status") or "")
    if status == "running":
        raise AppError(
            "This app is installing now. Wait for it to finish before you remove it.",
            code="queue_item_running",
            status=409,
        )
    if status != "waiting":
        raise AppError("Only a waiting queue item can be removed.", code="queue_item_not_waiting", status=409)
    return match


def _queue_remove_via_server(server: dict[str, str], args: argparse.Namespace, json_out: bool) -> int:
    item_id = str(args.item)
    snapshot = _server_api(server, "GET", "/api/install/queue", timeout=30.0)
    match = _waiting_queue_item(snapshot, item_id)
    name = str(match.get("app_name") or item_id)
    removed = _server_api(server, "DELETE", f"/api/install/queue/{quote(item_id, safe='')}", timeout=30.0)
    payload = {"ok": True, **removed}
    if json_out:
        _print_queue_json(payload)
        return 0
    print(f"Removed {name} from the Mac install queue.")
    return 0


def _queue_remove_local(args: argparse.Namespace, json_out: bool) -> int:
    context = _context()
    try:
        item_id = str(args.item)
        queue = context.install_queue
        match = _waiting_queue_item(queue.snapshot(), item_id)
        name = str(match.get("app_name") or item_id)
        removed = queue.remove(item_id)
        payload = {"ok": True, "removed": removed.get("id", item_id), **queue.snapshot()}
        config, secrets = _redaction_material(context=context)
        safe_payload = redact_queue_json(payload, config=config, extra_secrets=secrets)
        payload = safe_payload if isinstance(safe_payload, dict) else payload
        if json_out:
            _print_queue_json(payload)
            return 0
        print(f"Removed {name} from the Mac install queue.")
        return 0
    finally:
        close = getattr(context, "close", None)
        if callable(close):
            close()


def _queue_wait_timeout_error(item_id: str, timeout: float, item: dict[str, Any] | None) -> AppError:
    status = str(item.get("status") or "waiting") if isinstance(item, dict) else "waiting"
    detail = (
        f" Queue item {item_id} is still {status}."
        if status in ("waiting", "running")
        else f" Queue item {item_id} is {status}."
    )
    unit = "second" if timeout == 1 else "seconds"
    return AppError(
        f"Stopped waiting after {timeout:g} {unit}.{detail} Run `macrunner queue list` to check it.",
        code="queue_wait_timeout",
        status=408,
    )


def _queue_wait_view(
    item: dict[str, Any], config: dict[str, Any] | None, secrets: tuple[str, ...]
) -> dict[str, Any]:
    clean = redact_job_value(item, config=config, extra_secrets=secrets)
    if not isinstance(clean, dict):
        clean = {}
    raw_steps = clean.get("steps")
    steps = [str(step) for step in raw_steps if str(step)] if isinstance(raw_steps, list) else []
    clean["steps"] = steps
    return clean


def _print_queue_wait_result(item: dict[str, Any], json_out: bool) -> int:
    if json_out:
        _print_queue_json({"ok": True, "item": item})
        return 0
    name = _one_line(item.get("app_name") or "App")
    print(f"Queue item {item.get('id') or ''} done: {name}")
    return 0


def _wait_for_queue_item(
    item_id: str,
    snapshot_getter: Callable[[], dict[str, Any]],
    *,
    timeout: float | None,
    deadline: float | None,
    json_out: bool,
    config: dict[str, Any] | None,
    secrets: tuple[str, ...],
) -> int:
    step_stream = _JobStepStream()
    last_safe: dict[str, Any] | None = None
    while True:
        if deadline is not None and time.monotonic() >= deadline:
            raise _queue_wait_timeout_error(item_id, float(timeout), last_safe)
        try:
            snapshot = snapshot_getter()
        except AppError as exc:
            if deadline is not None and exc.code == "server_unreachable" and time.monotonic() >= deadline:
                raise _queue_wait_timeout_error(item_id, float(timeout), last_safe) from None
            raise
        item = _queue_item(snapshot, item_id)
        if item is None:
            raise AppError(
                "This queue item was not found. It may have been removed.",
                code="queue_item_not_found",
                status=404,
            )
        safe = _queue_wait_view(item, config, secrets)
        for step in step_stream.next(safe.get("steps")):
            print(f"  {step}", file=sys.stderr, flush=True)
        last_safe = safe
        status = str(safe.get("status") or "")
        if status == "done":
            return _print_queue_wait_result(safe, json_out)
        if status == "canceled":
            raise AppError("The install was canceled.", code="install_canceled", status=409)
        if status == "failed":
            raise AppError(
                str(safe.get("reason") or "MacRunner could not install the app."),
                code="install_failed",
                status=500,
            )
        if deadline is not None and time.monotonic() >= deadline:
            raise _queue_wait_timeout_error(item_id, float(timeout), safe)
        delay = JOB_WAIT_POLL_SECONDS
        if deadline is not None:
            delay = min(delay, max(0.0, deadline - time.monotonic()))
        if delay > 0:
            time.sleep(delay)


def _queue_wait_via_server(
    server: dict[str, str], item_id: str, timeout: float | None, json_out: bool
) -> int:
    deadline = time.monotonic() + timeout if timeout is not None else None
    config, secrets = _redaction_material(server=server)
    last: dict[str, Any] = {"safe": None}

    def request_timeout(default: float = 30.0) -> float:
        if deadline is None:
            return default
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _queue_wait_timeout_error(item_id, float(timeout), last["safe"])
        return min(default, max(0.05, remaining))

    def snapshot_getter() -> dict[str, Any]:
        snapshot = _server_api(server, "GET", "/api/install/queue", timeout=request_timeout())
        item = _queue_item(snapshot, item_id)
        if item is not None:
            last["safe"] = _queue_wait_view(item, config, secrets)
        return snapshot

    return _wait_for_queue_item(
        item_id,
        snapshot_getter,
        timeout=timeout,
        deadline=deadline,
        json_out=json_out,
        config=config,
        secrets=secrets,
    )


def _queue_wait_local(args: argparse.Namespace, json_out: bool) -> int:
    context = _context()
    try:
        item_id = str(args.item)
        timeout = getattr(args, "timeout", None)
        deadline = time.monotonic() + timeout if timeout is not None else None
        config, secrets = _redaction_material(context=context)
        queue = context.install_queue
        start = getattr(queue, "start", None)
        if callable(start):
            start()

        def snapshot_getter() -> dict[str, Any]:
            return queue.snapshot()

        return _wait_for_queue_item(
            item_id,
            snapshot_getter,
            timeout=timeout,
            deadline=deadline,
            json_out=json_out,
            config=config,
            secrets=secrets,
        )
    finally:
        close = getattr(context, "close", None)
        if callable(close):
            close()


def _job_name(job: dict[str, Any], app_names: dict[str, str] | None = None) -> str:
    if job.get("kind") == "install":
        return str(job.get("name") or "Install job")
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    app = result.get("app") if isinstance(result.get("app"), dict) else {}
    name = str(app.get("name") or "").strip()
    if name:
        return name
    app_id = str(job.get("app_id") or "")
    if app_names and app_names.get(app_id):
        return str(app_names[app_id])
    return app_id or "Launch job"


def _job_details(job: dict[str, Any]) -> str:
    error = job.get("error") if isinstance(job.get("error"), dict) else {}
    if error.get("message"):
        return str(error["message"])
    return str(job.get("message") or "")


def _sorted_jobs(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(jobs, key=lambda job: str(job.get("started_at") or ""), reverse=True)


def _print_jobs_list(
    jobs: list[dict[str, Any]],
    kind: str,
    json_out: bool,
    app_names: dict[str, str] | None = None,
) -> int:
    ordered = _sorted_jobs(jobs)
    if json_out:
        print(json.dumps({"ok": True, "jobs": ordered}, indent=2, ensure_ascii=False))
        return 0
    if not ordered:
        if kind == "install":
            print("No saved install jobs yet.")
        elif kind == "launch":
            print("No saved launch jobs yet.")
        else:
            print("No saved jobs yet.")
        return 0
    print(f"{'ID':<16}  {'Kind':<7}  {'Status':<9}  {'Started':<19}  {'Name':<30}  Details")
    for job in ordered:
        started = str(job.get("started_at") or "")[:19].replace("T", " ")
        print(
            f"{str(job.get('id') or ''):<16}  {str(job.get('kind') or ''):<7}  "
            f"{str(job.get('status') or ''):<9}  {started:<19}  {_job_name(job, app_names)[:30]:<30}  {_job_details(job)}"
        )
    return 0


def _print_jobs_clear(result: dict[str, Any], kind: str, json_out: bool) -> int:
    if json_out:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    cleared = int(result.get("cleared") or 0)
    kept = int(result.get("kept") or 0)
    unit = "job" if kind == "all" else f"{kind} job"
    print(f"Cleared {cleared} finished {unit}{'' if cleared == 1 else 's'}.")
    if kept:
        print(f"Kept {kept} running job{'' if kept == 1 else 's'}.")
    return 0


def _server_job(
    server: dict[str, str],
    job_id: str,
    *,
    timeout: float | Callable[[], float] = 30.0,
) -> tuple[str, dict[str, Any]]:
    quoted = quote(job_id, safe="")

    def next_timeout() -> float:
        return float(timeout()) if callable(timeout) else float(timeout)

    try:
        payload = _server_api(server, "GET", f"/api/install/jobs/{quoted}", timeout=next_timeout())
        job = payload.get("job")
        return "install", job if isinstance(job, dict) else {}
    except AppError as exc:
        if exc.status != 404:
            raise
    try:
        payload = _server_api(server, "GET", f"/api/launch/jobs/{quoted}", timeout=next_timeout())
        job = payload.get("job")
        return "launch", job if isinstance(job, dict) else {}
    except AppError as exc:
        if exc.status != 404:
            raise
    raise AppError("This job was not found. It may have expired.", code="job_not_found", status=404)


def _local_job(context: Any, job_id: str) -> tuple[str | None, dict[str, Any] | None]:
    for kind, manager in (("install", context.install_jobs), ("launch", context.launch_jobs)):
        status = getattr(manager, "status", None)
        job = status(job_id) if callable(status) else None
        if not isinstance(job, dict):
            list_jobs = getattr(manager, "list", None)
            entries = list_jobs() if callable(list_jobs) else []
            job = next(
                (entry for entry in entries if isinstance(entry, dict) and entry.get("id") == job_id),
                None,
            )
        if isinstance(job, dict):
            return kind, job
    return None, None


def _redaction_material(
    server: dict[str, str] | None = None,
    context: Any = None,
) -> tuple[dict[str, Any] | None, tuple[str, ...]]:
    """Collect saved config and environment secrets for jobs show and wait redaction."""
    config: dict[str, Any] | None = None
    store = getattr(context, "config_store", None) if context is not None else None
    if store is None or not callable(getattr(store, "load", None)):
        store = ConfigStore(default_data_dir())
    try:
        loaded = store.load()
        config = loaded if isinstance(loaded, dict) else None
    except Exception:
        config = None
    if config is None:
        raw = read_json(default_data_dir() / "config.json", None)
        if isinstance(raw, dict):
            config = raw
    secrets: list[str] = list(env_secret_values())
    if isinstance(server, dict):
        key = server.get("access_key")
        if isinstance(key, str) and key:
            secrets.append(key)
    state = read_json(default_data_dir() / "server_state.json", None)
    if isinstance(state, dict):
        key = state.get("access_key")
        if isinstance(key, str) and key:
            secrets.append(key)
    unique: list[str] = []
    seen: set[str] = set()
    for value in sorted(secrets, key=len, reverse=True):
        if value and value not in seen:
            seen.add(value)
            unique.append(value)
    return config, tuple(unique)


def _job_show_view(
    job: dict[str, Any],
    kind: str,
    *,
    config: dict[str, Any] | None,
    extra_secrets: tuple[str, ...],
) -> dict[str, Any]:
    clean = redact_job_value(job, config=config, extra_secrets=extra_secrets)
    if not isinstance(clean, dict):
        clean = {}
    clean["kind"] = str(clean.get("kind") or kind or "")
    steps_raw = clean.get("steps")
    steps = [str(item) for item in steps_raw if str(item)] if isinstance(steps_raw, list) else []
    if not steps and clean.get("message"):
        steps = [str(clean["message"])]
    clean["steps"] = steps
    if clean["kind"] == "install":
        app = clean.get("app")
        warnings = clean.get("warnings") if isinstance(clean.get("warnings"), list) else []
        result = clean.get("result")
        if not isinstance(result, dict):
            result = {"app": app, "warnings": warnings} if (app is not None or warnings) else None
        clean["result"] = result
    else:
        clean.setdefault("result", None)
    clean.setdefault("error", None)
    log_id = str(clean.get("log_id") or "").strip()
    if clean["kind"] == "install" and log_id and log_id != "***":
        quoted = quote(log_id, safe="")
        clean["log_export"] = {
            "log_id": log_id,
            "url": f"/api/install/logs/{quoted}/export",
            "command": f"macrunner logs --export {log_id} -o install.log",
        }
    else:
        clean["log_export"] = None
    return clean


def _print_job_show(job: dict[str, Any], json_out: bool, app_names: dict[str, str] | None = None) -> int:
    if json_out:
        print(json.dumps({"ok": True, "job": job}, indent=2, ensure_ascii=False))
        return 0
    print(f"Job {job.get('id') or ''}")
    print(f"  Kind: {job.get('kind') or ''}")
    print(f"  Name: {_job_name(job, app_names)}")
    print(f"  Status: {job.get('status') or ''}")
    print(f"  Phase: {job.get('phase') or ''}")
    for label, key in (("Started", "started_at"), ("Finished", "finished_at"), ("Updated", "updated_at")):
        value = job.get(key)
        if value:
            print(f"  {label}: {value}")
    try:
        progress = float(job.get("progress"))
    except (TypeError, ValueError):
        progress = None
    if progress is not None:
        print(f"  Progress: {int(round(max(0.0, min(1.0, progress)) * 100))}%")
    if job.get("message"):
        print(f"  Message: {job.get('message')}")
    print("  Steps:")
    steps = job.get("steps") if isinstance(job.get("steps"), list) else []
    if steps:
        for index, step in enumerate(steps, 1):
            print(f"    {index}. {step}")
    else:
        print("    None")
    print("  Result:")
    result = job.get("result")
    if result is None:
        print("    None")
    else:
        for line in json.dumps(result, indent=2, ensure_ascii=False).splitlines():
            print(f"    {line}")
    print("  Error:")
    error = job.get("error")
    if not error:
        print("    None")
    else:
        for line in json.dumps(error, indent=2, ensure_ascii=False).splitlines():
            print(f"    {line}")
    export = job.get("log_export")
    if isinstance(export, dict) and export.get("command"):
        print(f"  Log export: {export.get('command')}")
        if export.get("url"):
            print(f"  Log export URL: {export.get('url')}")
    else:
        print("  Log export: none")
    return 0


def _jobs_show_via_server(server: dict[str, str], job_id: str, json_out: bool) -> int:
    kind, job = _server_job(server, job_id)
    job = dict(job)
    job.setdefault("kind", kind)
    config, secrets = _redaction_material(server=server)
    safe = _job_show_view(job, kind, config=config, extra_secrets=secrets)
    app_names: dict[str, str] = {}
    if not json_out and kind == "launch":
        app_names = _server_app_name_map(server)
    return _print_job_show(safe, json_out, app_names)


def _jobs_show_local(args: argparse.Namespace, json_out: bool) -> int:
    context = _context()
    try:
        job_id = str(args.id)
        kind, job = _local_job(context, job_id)
        if kind is None or job is None:
            raise AppError("This job was not found. It may have expired.", code="job_not_found", status=404)
        job = dict(job)
        job.setdefault("kind", kind)
        config, secrets = _redaction_material(context=context)
        safe = _job_show_view(job, kind, config=config, extra_secrets=secrets)
        app_names: dict[str, str] = {}
        if not json_out and kind == "launch":
            app_names = _local_app_name_map(context)
        return _print_job_show(safe, json_out, app_names)
    finally:
        close = getattr(context, "close", None)
        if callable(close):
            close()


JOB_WAIT_POLL_SECONDS = 0.2
JOB_STREAM_TICK_SECONDS = 0.2
JOB_STREAM_CONNECT_TIMEOUT = 15.0


class _StreamUnavailable(Exception):
    pass


class _StreamDropped(Exception):
    pass


def _stream_unavailable_error(exc: AppError) -> bool:
    if exc.code == "job_not_found" or exc.status in (400, 401, 403):
        return False
    if exc.code in ("not_found", "method_not_allowed", "server_unreachable", "server_error"):
        return True
    return exc.status in (404, 405, 406, 415, 501)


def _open_job_event_stream(
    server: dict[str, str],
    ids: list[str],
    all_jobs: bool,
    *,
    timeout: float = JOB_STREAM_CONNECT_TIMEOUT,
) -> Any:
    params = {"all": "1"} if all_jobs else {"ids": ",".join(ids)}
    path = "/api/jobs/stream?" + urlencode(params)
    url = server["base"] + path.lstrip("/")
    headers = {"Accept": "text/event-stream"}
    if server.get("access_key"):
        headers[ACCESS_KEY_HEADER] = server["access_key"]
    request = urllib.request.Request(url, headers=headers, method="GET")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        response = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        raise _server_http_error(exc) from None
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


class _ServerJobStream:
    """Read job SSE events on a daemon thread so wait deadlines stay responsive."""

    def __init__(self, response: Any) -> None:
        self._response = response
        self._events: Queue = Queue()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._read, name="macrunner-job-stream", daemon=True)
        self._thread.start()

    def _read(self) -> None:
        event = ""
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
                        self._events.put((event or "message", payload))
                    event = ""
                    data_lines = []
                    continue
                if line.startswith(":"):
                    continue
                if line.startswith("event:"):
                    event = line[6:].strip()
                elif line.startswith("data:"):
                    data_lines.append(line[5:].lstrip())
            if not self._stop.is_set():
                self._events.put(("__eof__", None))
        except Exception:
            if not self._stop.is_set():
                self._events.put(("__eof__", None))

    def next_event(self, timeout: float) -> tuple[str, Any]:
        try:
            return self._events.get(timeout=max(0.0, timeout))
        except QueueEmpty:
            return ("__wait__", None)

    def close(self) -> None:
        self._stop.set()
        try:
            self._response.close()
        except Exception:
            pass


def _follow_server_job_stream(
    server: dict[str, str],
    job_id: str,
    *,
    deadline: float | None,
    timeout_error: Callable[[dict[str, Any] | None], AppError] | None,
    on_job: Callable[[dict[str, Any]], None],
) -> dict[str, Any]:
    connect_timeout = JOB_STREAM_CONNECT_TIMEOUT
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            if timeout_error is not None:
                raise timeout_error(None)
            raise AppError("Stopped waiting for the job.", code="job_wait_timeout", status=408)
        connect_timeout = min(connect_timeout, max(0.05, remaining))
    try:
        response = _open_job_event_stream(server, [job_id], False, timeout=connect_timeout)
    except AppError as exc:
        if deadline is not None and exc.code == "server_unreachable" and time.monotonic() >= deadline:
            if timeout_error is not None:
                raise timeout_error(None) from None
        if _stream_unavailable_error(exc):
            raise _StreamUnavailable() from None
        raise
    stream = _ServerJobStream(response)
    seen = False
    last_job: dict[str, Any] | None = None
    try:
        while True:
            wait = JOB_STREAM_TICK_SECONDS
            if deadline is not None:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    if timeout_error is not None:
                        raise timeout_error(last_job)
                    raise AppError("Stopped waiting for the job.", code="job_wait_timeout", status=408)
                wait = min(wait, remaining)
            event, payload = stream.next_event(wait)
            if event == "__wait__":
                continue
            if event in ("__eof__", "__error__"):
                if seen:
                    raise _StreamDropped()
                raise _StreamUnavailable()
            if event == "job" and isinstance(payload, dict):
                seen = True
                last_job = payload
                on_job(payload)
                if str(payload.get("status") or "") != "running":
                    return payload
                continue
            if event == "missing":
                raise AppError(
                    "This job was not found. It may have expired.", code="job_not_found", status=404
                )
            if event == "closed":
                if seen:
                    raise _StreamDropped()
                raise _StreamUnavailable()
            if event == "end":
                if last_job is not None and str(last_job.get("status") or "") != "running":
                    return last_job
                continue
    finally:
        stream.close()


class _JobStepStream:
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


def _wait_timeout_error(job_id: str, timeout: float, job: dict[str, Any] | None = None) -> AppError:
    detail = ""
    if isinstance(job, dict):
        status = str(job.get("status") or "running")
        detail = f" Job {job_id} is still running." if status == "running" else f" Job {job_id} is {status}."
    unit = "second" if timeout == 1 else "seconds"
    return AppError(
        f"Stopped waiting after {timeout:g} {unit}.{detail} Run `macrunner jobs show {job_id}` to check it.",
        code="job_wait_timeout",
        status=408,
    )


def _job_wait_failure(job: dict[str, Any]) -> AppError:
    kind = str(job.get("kind") or "")
    status = str(job.get("status") or "")
    if status == "canceled":
        noun = "install" if kind == "install" else "launch"
        return AppError(f"The {noun} was canceled.", code=f"{noun}_canceled", status=409)
    error = job.get("error") if isinstance(job.get("error"), dict) else {}
    if kind == "install":
        fallback_message = "MacRunner could not install the app."
        fallback_code = "install_failed"
    else:
        fallback_message = "MacRunner could not launch the app."
        fallback_code = "launch_failed"
    error_status = error.get("status")
    wrapped = AppError(
        str(error.get("message") or fallback_message),
        code=str(error.get("code") or fallback_code),
        status=error_status if isinstance(error_status, int) else 500,
    )
    log_id = str(error.get("log_id") or job.get("log_id") or "")
    if log_id and log_id != "***":
        wrapped.log_id = log_id  # type: ignore[attr-defined]
    return wrapped


def _print_job_wait_result(
    job: dict[str, Any],
    json_out: bool,
    app_names: dict[str, str] | None = None,
) -> int:
    if json_out:
        print(json.dumps({"ok": True, "job": job}, indent=2, ensure_ascii=False))
        return 0
    name = _job_name(job, app_names)
    kind = str(job.get("kind") or "")
    status = str(job.get("status") or "")
    print(f"Job {job.get('id') or ''} {status}: {name}")
    result = job.get("result") if isinstance(job.get("result"), dict) else {}
    if kind == "install":
        app = result.get("app") if isinstance(result.get("app"), dict) else {}
        if app.get("name"):
            print(f"  Installed: {app.get('name')} {app.get('version') or ''}".rstrip())
        if app.get("id"):
            print(f"  App ID: {app.get('id')}")
        for warning in result.get("warnings") or []:
            print(f"  Warning: {warning}")
    elif kind == "launch":
        _print_launch_result(result, name)
    export = job.get("log_export")
    if isinstance(export, dict) and export.get("command"):
        print(f"  Log export: {export.get('command')}")
    return 0


def _wait_for_job(
    job_id: str,
    kind: str,
    initial: dict[str, Any],
    fetch: Any,
    *,
    config: dict[str, Any] | None,
    extra_secrets: tuple[str, ...],
    timeout: float | None,
    deadline: float | None,
    json_out: bool,
    app_names: Any,
    step_stream: _JobStepStream | None = None,
) -> int:
    stream = step_stream if step_stream is not None else _JobStepStream()
    pending: dict[str, Any] | None = dict(initial)
    last_safe: dict[str, Any] | None = None
    while True:
        if deadline is not None and last_safe is not None and time.monotonic() >= deadline:
            raise _wait_timeout_error(job_id, float(timeout), last_safe)
        job = pending if pending is not None else fetch()
        pending = None
        if not isinstance(job, dict):
            raise AppError("This job was not found. It may have expired.", code="job_not_found", status=404)
        raw = dict(job)
        raw.setdefault("kind", kind)
        safe = _job_show_view(raw, kind, config=config, extra_secrets=extra_secrets)
        for step in stream.next(safe.get("steps")):
            print(f"  {step}", file=sys.stderr, flush=True)
        last_safe = safe
        status = str(safe.get("status") or "")
        if status != "running":
            if status == "done":
                names = app_names() if (kind == "launch" and not json_out) else {}
                return _print_job_wait_result(safe, json_out, names)
            raise _job_wait_failure(safe)
        if deadline is not None and time.monotonic() >= deadline:
            raise _wait_timeout_error(job_id, float(timeout), safe)
        delay = JOB_WAIT_POLL_SECONDS
        if deadline is not None:
            delay = min(delay, max(0.0, deadline - time.monotonic()))
        if delay > 0:
            time.sleep(delay)


def _server_app_name_map(server: dict[str, str]) -> dict[str, str]:
    try:
        apps = _server_apps(server)
    except AppError:
        return {}
    return {
        str(app.get("id") or ""): str(app.get("name") or "")
        for app in apps
        if app.get("id")
    }


def _local_app_name_map(context: Any) -> dict[str, str]:
    library = getattr(context, "library", None)
    list_apps = getattr(library, "list_apps", None)
    if not callable(list_apps):
        return {}
    return {
        str(app.get("id") or ""): str(app.get("name") or "")
        for app in list_apps()
        if isinstance(app, dict) and app.get("id")
    }


def _local_job_status(context: Any, kind: str, job_id: str) -> dict[str, Any] | None:
    manager = context.install_jobs if kind == "install" else context.launch_jobs
    status = getattr(manager, "status", None)
    if not callable(status):
        return None
    job = status(job_id)
    return job if isinstance(job, dict) else None


def _jobs_wait_selection(args: argparse.Namespace) -> tuple[list[str], bool]:
    raw_ids = getattr(args, "ids", None)
    if raw_ids is None:
        legacy = getattr(args, "id", None)
        raw_ids = [legacy] if legacy else []
    ids: list[str] = []
    for item in raw_ids or []:
        text = str(item or "").strip()
        if text and text not in ids:
            ids.append(text)
    all_jobs = bool(getattr(args, "all", False))
    if all_jobs and ids:
        raise AppError("Use job ids or --all, not both.", code="bad_request", status=400)
    if not all_jobs and not ids:
        raise AppError("Choose at least one job id or --all.", code="bad_request", status=400)
    return ids, all_jobs


def _one_line(value: Any) -> str:
    return " ".join(str(value or "").split())


def _jobs_wait_via_server(
    server: dict[str, str],
    job_id: str,
    timeout: float | None,
    json_out: bool,
) -> int:
    deadline = time.monotonic() + timeout if timeout is not None else None
    config, secrets = _redaction_material(server=server)
    step_stream = _JobStepStream()
    state: dict[str, Any] = {"kind": "", "raw": None, "safe": None}

    def timeout_error(last_job: dict[str, Any] | None) -> AppError:
        safe = state["safe"] if isinstance(state.get("safe"), dict) else last_job
        return _wait_timeout_error(job_id, float(timeout or 0), safe)

    def on_job(raw: dict[str, Any]) -> None:
        kind = str(raw.get("kind") or state["kind"] or "install")
        current = dict(raw)
        current["kind"] = kind
        safe = _job_show_view(current, kind, config=config, extra_secrets=secrets)
        for step in step_stream.next(safe.get("steps")):
            print(f"  {step}", file=sys.stderr, flush=True)
        state["kind"] = kind
        state["raw"] = current
        state["safe"] = safe

    final_safe: dict[str, Any] | None = None
    try:
        raw_final = _follow_server_job_stream(
            server,
            job_id,
            deadline=deadline,
            timeout_error=timeout_error if timeout is not None else None,
            on_job=on_job,
        )
        kind = str(raw_final.get("kind") or state["kind"] or "install")
        current = dict(raw_final)
        current["kind"] = kind
        safe = _job_show_view(current, kind, config=config, extra_secrets=secrets)
        state["kind"] = kind
        state["raw"] = current
        state["safe"] = safe
        final_safe = safe
    except (_StreamUnavailable, _StreamDropped):
        final_safe = None
    if final_safe is not None:
        if str(final_safe.get("status") or "") == "done":
            names = _server_app_name_map(server) if (state["kind"] == "launch" and not json_out) else {}
            return _print_job_wait_result(final_safe, json_out, names)
        raise _job_wait_failure(final_safe)

    def request_timeout(default: float = 30.0) -> float:
        if deadline is None:
            return default
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise timeout_error(None)
        return min(default, max(0.05, remaining))

    def timed_out(exc: AppError) -> bool:
        return deadline is not None and exc.code == "server_unreachable" and time.monotonic() >= deadline

    if isinstance(state.get("raw"), dict):
        kind = str(state["kind"] or "install")
        job = dict(state["raw"])
    else:
        try:
            kind, job = _server_job(server, job_id, timeout=request_timeout)
        except AppError as exc:
            if timed_out(exc):
                raise timeout_error(None) from None
            raise
        job = dict(job)
        job["kind"] = kind
    prefix = "/api/install/jobs" if kind == "install" else "/api/launch/jobs"
    path = f"{prefix}/{quote(job_id, safe='')}"

    def fetch() -> dict[str, Any] | None:
        try:
            payload = _server_api(server, "GET", path, timeout=request_timeout())
        except AppError as exc:
            if exc.status == 404:
                raise AppError(
                    "This job was not found. It may have expired.", code="job_not_found", status=404
                ) from None
            if timed_out(exc):
                raise timeout_error(None) from None
            raise
        current = payload.get("job")
        if isinstance(current, dict):
            current = dict(current)
            current.setdefault("kind", kind)
        return current if isinstance(current, dict) else None

    def names() -> dict[str, str]:
        if json_out:
            return {}
        return _server_app_name_map(server)

    return _wait_for_job(
        job_id,
        kind,
        job,
        fetch,
        config=config,
        extra_secrets=secrets,
        timeout=timeout,
        deadline=deadline,
        json_out=json_out,
        app_names=names,
        step_stream=step_stream,
    )


def _finish_jobs_wait_batch(
    ordered_ids: list[str],
    states: dict[str, dict[str, Any]],
    missing: list[str],
    *,
    timed_out: bool,
    timeout: float | None,
    json_out: bool,
    app_names: dict[str, str],
) -> int:
    missing_set = set(missing)
    failures: list[dict[str, Any]] = []
    for job_id in ordered_ids:
        safe = states.get(job_id)
        if safe is None:
            if timed_out and job_id not in missing_set:
                failures.append(
                    {
                        "id": job_id,
                        "status": "running",
                        "code": "job_wait_timeout",
                        "message": f"Stopped waiting after {float(timeout or 0):g} seconds. This job is still running.",
                    }
                )
            else:
                failures.append(
                    {
                        "id": job_id,
                        "status": "missing",
                        "code": "job_not_found",
                        "message": "This job was not found. It may have expired.",
                    }
                )
            continue
        status = str(safe.get("status") or "")
        if status == "done":
            continue
        if status == "running":
            if timed_out:
                failures.append(
                    {
                        "id": job_id,
                        "kind": str(safe.get("kind") or ""),
                        "status": "running",
                        "code": "job_wait_timeout",
                        "message": f"Stopped waiting after {float(timeout or 0):g} seconds. This job is still running.",
                    }
                )
            continue
        error = _job_wait_failure(safe)
        failures.append(
            {
                "id": job_id,
                "kind": str(safe.get("kind") or ""),
                "status": status,
                "code": error.code,
                "message": error.message,
            }
        )
    timed = [entry for entry in failures if entry["code"] == "job_wait_timeout"]
    error_payload: dict[str, Any] | None = None
    if timed:
        count = len(timed)
        unit = "job is" if count == 1 else "jobs are"
        error_payload = {
            "code": "job_wait_timeout",
            "message": f"Stopped waiting after {float(timeout or 0):g} seconds. {count} {unit} still running.",
        }
    elif failures:
        error_payload = {"code": failures[0]["code"], "message": failures[0]["message"]}
    elif timed_out:
        error_payload = {
            "code": "job_wait_timeout",
            "message": f"Stopped waiting after {float(timeout or 0):g} seconds.",
        }
    ok = error_payload is None
    if json_out:
        payload: dict[str, Any] = {
            "ok": ok,
            "jobs": [states[job_id] for job_id in ordered_ids if job_id in states],
            "failures": failures,
        }
        if error_payload is not None:
            payload["error"] = error_payload
        print(json.dumps(payload, indent=2, ensure_ascii=False))
        return 0 if ok else 1
    if not ordered_ids:
        if error_payload is not None:
            print(f"Error: {error_payload['message']}", file=sys.stderr, flush=True)
            return 1
        print("No saved jobs.")
        return 0
    for job_id in ordered_ids:
        safe = states.get(job_id)
        if safe is None:
            print(f"Job {job_id} missing: job not found")
            continue
        name = _one_line(_job_name(safe, app_names))
        status = str(safe.get("status") or "")
        if status == "error":
            error = safe.get("error") if isinstance(safe.get("error"), dict) else {}
            message = _one_line(error.get("message") or safe.get("message") or "Job failed.")
            print(f"Job {job_id} error: {name} - {message}")
        else:
            print(f"Job {job_id} {status}: {name}")
    if error_payload is not None:
        print(f"Error: {error_payload['message']}", file=sys.stderr, flush=True)
    return 0 if ok else 1


def _snapshot_jobs_batch_server(
    server: dict[str, str],
    order: list[str],
    *,
    ids: list[str],
    all_jobs: bool,
    kinds: dict[str, str],
    states: dict[str, dict[str, Any]],
    missing: list[str],
    ingest: Callable[[str, dict[str, Any]], None],
    timeout: float | Callable[[], float] = 15.0,
) -> None:
    def next_timeout() -> float:
        return float(timeout()) if callable(timeout) else float(timeout)

    if all_jobs:
        for kind, path in (("install", "/api/install/jobs"), ("launch", "/api/launch/jobs")):
            payload = _server_api(server, "GET", path, timeout=next_timeout())
            for item in payload.get("jobs") or []:
                if isinstance(item, dict):
                    current = dict(item)
                    current.setdefault("kind", kind)
                    ingest(kind, current)
        order.sort(
            key=lambda job_id: str((states.get(job_id) or {}).get("started_at") or ""),
            reverse=True,
        )
        return
    for job_id in ids:
        if job_id in states or job_id in missing:
            continue
        if job_id not in order:
            order.append(job_id)
        try:
            kind, job = _server_job(server, job_id, timeout=next_timeout())
        except AppError as exc:
            if exc.status == 404 or exc.code == "job_not_found":
                if job_id not in missing:
                    missing.append(job_id)
                continue
            raise
        current = dict(job)
        current["kind"] = kind
        ingest(kind, current)


def _poll_jobs_batch_server(
    server: dict[str, str],
    order: list[str],
    *,
    ids: list[str],
    all_jobs: bool,
    kinds: dict[str, str],
    states: dict[str, dict[str, Any]],
    missing: list[str],
    ingest: Callable[[str, dict[str, Any]], None],
    deadline: float | None,
) -> bool:
    def request_timeout(default: float = 30.0) -> float:
        if deadline is None:
            return default
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AppError("Stopped waiting.", code="job_wait_timeout", status=408)
        return min(default, max(0.05, remaining))

    def deadline_hit(exc: AppError) -> bool:
        if deadline is None:
            return False
        return exc.code == "job_wait_timeout" or (
            exc.code == "server_unreachable" and time.monotonic() >= deadline
        )

    try:
        _snapshot_jobs_batch_server(
            server,
            order,
            ids=ids,
            all_jobs=all_jobs,
            kinds=kinds,
            states=states,
            missing=missing,
            ingest=ingest,
            timeout=request_timeout,
        )
    except AppError as exc:
        if deadline_hit(exc):
            return True
        raise

    def fetch_one(kind: str, job_id: str) -> dict[str, Any] | None:
        prefix = "/api/install/jobs" if kind == "install" else "/api/launch/jobs"
        try:
            payload = _server_api(
                server,
                "GET",
                f"{prefix}/{quote(job_id, safe='')}",
                timeout=request_timeout(),
            )
        except AppError as exc:
            if exc.status == 404:
                return None
            raise
        job = payload.get("job")
        if not isinstance(job, dict):
            return None
        current = dict(job)
        current.setdefault("kind", kind)
        return current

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
                if deadline_hit(exc):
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


def _jobs_wait_batch_via_server(
    server: dict[str, str],
    ids: list[str],
    all_jobs: bool,
    timeout: float | None,
    json_out: bool,
) -> int:
    config, secrets = _redaction_material(server=server)
    deadline = time.monotonic() + timeout if timeout is not None else None
    order: list[str] = list(ids)
    kinds: dict[str, str] = {}
    states: dict[str, dict[str, Any]] = {}
    streams: dict[str, _JobStepStream] = {}
    seen_jobs: set[str] = set()
    missing: list[str] = []

    def ingest(kind: str, raw: dict[str, Any]) -> None:
        job_id = str(raw.get("id") or "")
        if not job_id:
            return
        kind = str(raw.get("kind") or kind or kinds.get(job_id) or "install")
        current = dict(raw)
        current["kind"] = kind
        kinds[job_id] = kind
        if job_id not in order:
            order.append(job_id)
        safe = _job_show_view(current, kind, config=config, extra_secrets=secrets)
        states[job_id] = safe
        if job_id in missing:
            missing.remove(job_id)
        status = str(safe.get("status") or "")
        steps = safe.get("steps") if isinstance(safe.get("steps"), list) else []
        step_stream = streams.setdefault(job_id, _JobStepStream())
        first = job_id not in seen_jobs
        seen_jobs.add(job_id)
        fresh = step_stream.next(steps)
        if status == "running" or not first:
            for step in fresh:
                print(f"[{job_id}] {step}", file=sys.stderr, flush=True)

    timed_out = False
    stream_complete = False
    stream_failed = False
    connect_timeout = JOB_STREAM_CONNECT_TIMEOUT
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            timed_out = True
        else:
            connect_timeout = min(connect_timeout, max(0.05, remaining))
    if not timed_out:
        try:
            response = _open_job_event_stream(server, list(ids), all_jobs, timeout=connect_timeout)
        except AppError as exc:
            if deadline is not None and exc.code == "server_unreachable" and time.monotonic() >= deadline:
                timed_out = True
            elif _stream_unavailable_error(exc) or exc.code == "job_not_found":
                stream_failed = True
            else:
                raise
        else:
            reader = _ServerJobStream(response)
            try:
                while True:
                    if deadline is not None and time.monotonic() >= deadline:
                        timed_out = True
                        break
                    wait = JOB_STREAM_TICK_SECONDS
                    if deadline is not None:
                        wait = min(wait, max(0.0, deadline - time.monotonic()))
                    event, payload = reader.next_event(wait)
                    if event == "__wait__":
                        continue
                    if event in ("__eof__", "__error__"):
                        stream_failed = True
                        break
                    if event == "job" and isinstance(payload, dict):
                        ingest(str(payload.get("kind") or ""), payload)
                        continue
                    if event == "missing" and isinstance(payload, dict):
                        missing_id = str(payload.get("id") or "")
                        if missing_id:
                            states.pop(missing_id, None)
                            if missing_id not in missing:
                                missing.append(missing_id)
                        stream_failed = True
                        continue
                    if event == "closed":
                        stream_failed = True
                        break
                    if event == "end":
                        stream_complete = True
                        break
            finally:
                reader.close()
    if stream_failed and not stream_complete and not timed_out:
        timed_out = _poll_jobs_batch_server(
            server,
            order,
            ids=ids,
            all_jobs=all_jobs,
            kinds=kinds,
            states=states,
            missing=missing,
            ingest=ingest,
            deadline=deadline,
        )
    if timed_out:
        try:
            _snapshot_jobs_batch_server(
                server,
                order,
                ids=ids,
                all_jobs=all_jobs,
                kinds=kinds,
                states=states,
                missing=missing,
                ingest=ingest,
                timeout=5.0,
            )
        except AppError:
            pass
    if all_jobs:
        order.sort(
            key=lambda job_id: str((states.get(job_id) or {}).get("started_at") or ""),
            reverse=True,
        )
    app_names: dict[str, str] = {}
    if not json_out and any(str((states.get(job_id) or {}).get("kind") or "") == "launch" for job_id in order):
        app_names = _server_app_name_map(server)
    return _finish_jobs_wait_batch(
        order,
        states,
        missing,
        timed_out=timed_out,
        timeout=timeout,
        json_out=json_out,
        app_names=app_names,
    )


def _jobs_wait_batch_local(
    args: argparse.Namespace,
    ids: list[str],
    all_jobs: bool,
    timeout: float | None,
    json_out: bool,
) -> int:
    context = _context()
    try:
        config, secrets = _redaction_material(context=context)
        deadline = time.monotonic() + timeout if timeout is not None else None
        order: list[str] = []
        kinds: dict[str, str] = {}
        states: dict[str, dict[str, Any]] = {}
        streams: dict[str, _JobStepStream] = {}
        seen_jobs: set[str] = set()
        missing: list[str] = []

        def ingest(kind: str, raw: dict[str, Any]) -> None:
            job_id = str(raw.get("id") or "")
            if not job_id:
                return
            kind = str(raw.get("kind") or kind or kinds.get(job_id) or "install")
            current = dict(raw)
            current["kind"] = kind
            kinds[job_id] = kind
            if job_id not in order:
                order.append(job_id)
            safe = _job_show_view(current, kind, config=config, extra_secrets=secrets)
            states[job_id] = safe
            if job_id in missing:
                missing.remove(job_id)
            status = str(safe.get("status") or "")
            steps = safe.get("steps") if isinstance(safe.get("steps"), list) else []
            step_stream = streams.setdefault(job_id, _JobStepStream())
            first = job_id not in seen_jobs
            seen_jobs.add(job_id)
            fresh = step_stream.next(steps)
            if status == "running" or not first:
                for step in fresh:
                    print(f"[{job_id}] {step}", file=sys.stderr, flush=True)

        if all_jobs:
            raw_jobs: list[tuple[str, dict[str, Any]]] = []
            for kind, manager in (("install", context.install_jobs), ("launch", context.launch_jobs)):
                for item in manager.list():
                    if isinstance(item, dict):
                        raw_jobs.append((kind, item))
            raw_jobs.sort(key=lambda pair: str(pair[1].get("started_at") or ""), reverse=True)
            for kind, item in raw_jobs:
                ingest(kind, item)
        else:
            for job_id in ids:
                if job_id not in order:
                    order.append(job_id)
                kind, raw = _local_job(context, job_id)
                if kind is None or raw is None:
                    if job_id not in missing:
                        missing.append(job_id)
                    continue
                ingest(kind, raw)

        timed_out = False
        while True:
            running = [
                job_id
                for job_id in order
                if job_id in states and str(states[job_id].get("status") or "") == "running"
            ]
            if not running:
                break
            if deadline is not None and time.monotonic() >= deadline:
                timed_out = True
                break
            for job_id in running:
                raw = _local_job_status(context, kinds[job_id], job_id)
                if raw is None:
                    states.pop(job_id, None)
                    if job_id not in missing:
                        missing.append(job_id)
                    continue
                ingest(kinds[job_id], raw)
            delay = JOB_WAIT_POLL_SECONDS
            if deadline is not None:
                delay = min(delay, max(0.0, deadline - time.monotonic()))
            if delay > 0:
                time.sleep(delay)
        app_names: dict[str, str] = {}
        if not json_out and any(
            str((states.get(job_id) or {}).get("kind") or "") == "launch" for job_id in order
        ):
            app_names = _local_app_name_map(context)
        return _finish_jobs_wait_batch(
            order,
            states,
            missing,
            timed_out=timed_out,
            timeout=timeout,
            json_out=json_out,
            app_names=app_names,
        )
    finally:
        close = getattr(context, "close", None)
        if callable(close):
            close()


def _jobs_wait_local(args: argparse.Namespace, json_out: bool) -> int:
    context = _context()
    try:
        selected, _all = _jobs_wait_selection(args)
        job_id = selected[0]
        kind, job = _local_job(context, job_id)
        if kind is None or job is None:
            raise AppError("This job was not found. It may have expired.", code="job_not_found", status=404)
        job = dict(job)
        job.setdefault("kind", kind)
        timeout = getattr(args, "timeout", None)
        deadline = time.monotonic() + timeout if timeout is not None else None
        config, secrets = _redaction_material(context=context)

        def fetch() -> dict[str, Any] | None:
            return _local_job_status(context, kind, job_id)

        def names() -> dict[str, str]:
            if json_out:
                return {}
            return _local_app_name_map(context)

        return _wait_for_job(
            job_id,
            kind,
            job,
            fetch,
            config=config,
            extra_secrets=secrets,
            timeout=timeout,
            deadline=deadline,
            json_out=json_out,
            app_names=names,
        )
    finally:
        close = getattr(context, "close", None)
        if callable(close):
            close()


def _retry_job_guard(kind: str, job: dict[str, Any]) -> None:
    status = str(job.get("status") or "")
    if status == "running":
        noun = "install" if kind == "install" else "launch"
        raise AppError(
            f"This {noun} is running now. Wait for it to finish before you retry it.",
            code="job_running",
            status=409,
        )
    if kind == "install":
        if status != "error":
            raise AppError("Only a failed install can be retried.", code="job_not_retryable", status=409)
    elif kind == "launch":
        if status not in ("error", "canceled"):
            raise AppError(
                "Only a failed or canceled launch can be retried.",
                code="job_not_retryable",
                status=409,
            )
    else:
        raise AppError("Only install and launch jobs can be retried.", code="job_not_retryable", status=409)


def _cancel_job_guard(job: dict[str, Any]) -> None:
    if str(job.get("status") or "") != "running":
        raise AppError("Only a running job can be canceled. This job is not running.", code="job_not_running", status=409)


def _print_jobs_action(
    action: str,
    result: dict[str, Any],
    job: dict[str, Any],
    json_out: bool,
    app_names: dict[str, str] | None = None,
) -> int:
    if json_out:
        print(json.dumps(result, indent=2, ensure_ascii=False))
        return 0
    name = _job_name(job, app_names)
    if action == "retry":
        print(f"Retried {name} as job {result.get('job', {}).get('id') or ''}.")
    else:
        print(f"Cancel requested for {name}. MacRunner stops the job at the next safe point.")
    return 0


def _jobs_retry_via_server(server: dict[str, str], job_id: str, json_out: bool) -> int:
    kind, job = _server_job(server, job_id)
    _retry_job_guard(kind, job)
    prefix = "/api/install/jobs" if kind == "install" else "/api/launch/jobs"
    payload = _server_api(server, "POST", f"{prefix}/{quote(job_id, safe='')}/retry", {}, timeout=30.0)
    retried = payload.get("job")
    retried = retried if isinstance(retried, dict) else {}
    result = {"ok": True, "job": retried}
    return _print_jobs_action("retry", result, retried if retried else job, json_out)


def _jobs_retry_local(args: argparse.Namespace, json_out: bool) -> int:
    context = _context()
    try:
        job_id = str(args.id)
        kind, job = _local_job(context, job_id)
        if kind is None or job is None:
            raise AppError("This job was not found. It may have expired.", code="job_not_found", status=404)
        _retry_job_guard(kind, job)
        manager = context.install_jobs if kind == "install" else context.launch_jobs
        retried = manager.retry(job_id)
        retried = retried if isinstance(retried, dict) else {}
        result = {"ok": True, "job": retried}
        return _print_jobs_action("retry", result, retried if retried else job, json_out)
    finally:
        close = getattr(context, "close", None)
        if callable(close):
            close()


def _jobs_cancel_via_server(server: dict[str, str], job_id: str, json_out: bool) -> int:
    kind, job = _server_job(server, job_id)
    _cancel_job_guard(job)
    prefix = "/api/install/jobs" if kind == "install" else "/api/launch/jobs"
    payload = _server_api(server, "POST", f"{prefix}/{quote(job_id, safe='')}/cancel", {}, timeout=30.0)
    if not payload.get("canceled"):
        raise AppError("This job is no longer running. It was not canceled.", code="job_not_running", status=409)
    after = payload.get("job")
    after = after if isinstance(after, dict) else job
    result = {"ok": True, "canceled": True, "job": after}
    app_names = _server_app_name_map(server) if not json_out and kind == "launch" else {}
    return _print_jobs_action("cancel", result, after, json_out, app_names)


def _jobs_cancel_local(args: argparse.Namespace, json_out: bool) -> int:
    context = _context()
    try:
        job_id = str(args.id)
        kind, job = _local_job(context, job_id)
        if kind is None or job is None:
            raise AppError("This job was not found. It may have expired.", code="job_not_found", status=404)
        _cancel_job_guard(job)
        manager = context.install_jobs if kind == "install" else context.launch_jobs
        if not manager.cancel(job_id):
            raise AppError("This job is no longer running. It was not canceled.", code="job_not_running", status=409)
        status = getattr(manager, "status", None)
        after = status(job_id) if callable(status) else job
        after = after if isinstance(after, dict) else job
        result = {"ok": True, "canceled": True, "job": after}
        app_names = _local_app_name_map(context) if not json_out and kind == "launch" else {}
        return _print_jobs_action("cancel", result, after, json_out, app_names)
    finally:
        close = getattr(context, "close", None)
        if callable(close):
            close()


def cmd_jobs(args: argparse.Namespace) -> int:
    action = getattr(args, "jobs_command", "")
    kind = str(getattr(args, "kind", "all") or "all")
    json_out = bool(getattr(args, "json", False))
    try:
        if action == "cancel" and not getattr(args, "yes", False):
            raise AppError("Use --yes to cancel a running saved job.", code="confirmation_required", status=400)
        if action == "clear" and not getattr(args, "yes", False):
            raise AppError("Use --yes to clear finished saved jobs.", code="confirmation_required", status=400)
        server = _live_server()
        if action == "show":
            if server is not None:
                return _jobs_show_via_server(server, str(args.id), json_out)
            return _jobs_show_local(args, json_out)
        if action == "wait":
            ids, all_jobs = _jobs_wait_selection(args)
            timeout = getattr(args, "timeout", None)
            if server is not None:
                if all_jobs or len(ids) != 1:
                    return _jobs_wait_batch_via_server(server, ids, all_jobs, timeout, json_out)
                return _jobs_wait_via_server(server, ids[0], timeout, json_out)
            if all_jobs or len(ids) != 1:
                return _jobs_wait_batch_local(args, ids, all_jobs, timeout, json_out)
            return _jobs_wait_local(args, json_out)
        if action == "retry":
            if server is not None:
                return _jobs_retry_via_server(server, str(args.id), json_out)
            return _jobs_retry_local(args, json_out)
        if action == "cancel":
            if server is not None:
                return _jobs_cancel_via_server(server, str(args.id), json_out)
            return _jobs_cancel_local(args, json_out)
        if action == "list":
            jobs: list[dict[str, Any]] = []
            app_names: dict[str, str] = {}
            if server is not None:
                if kind in ("all", "install"):
                    payload = _server_api(server, "GET", "/api/install/jobs", timeout=60.0)
                    jobs.extend(item for item in payload.get("jobs") or [] if isinstance(item, dict))
                if kind in ("all", "launch"):
                    payload = _server_api(server, "GET", "/api/launch/jobs", timeout=60.0)
                    jobs.extend(item for item in payload.get("jobs") or [] if isinstance(item, dict))
                if not json_out and any(job.get("kind") == "launch" for job in jobs):
                    app_names = {
                        str(app.get("id") or ""): str(app.get("name") or "")
                        for app in _server_apps(server)
                        if app.get("id")
                    }
                return _print_jobs_list(jobs, kind, json_out, app_names)
            context = _context()
            try:
                if kind in ("all", "install"):
                    jobs.extend(item for item in context.install_jobs.list() if isinstance(item, dict))
                if kind in ("all", "launch"):
                    jobs.extend(item for item in context.launch_jobs.list() if isinstance(item, dict))
                if not json_out and any(job.get("kind") == "launch" for job in jobs):
                    app_names = {
                        str(app.get("id") or ""): str(app.get("name") or "")
                        for app in context.library.list_apps()
                        if isinstance(app, dict) and app.get("id")
                    }
                return _print_jobs_list(jobs, kind, json_out, app_names)
            finally:
                close = getattr(context, "close", None)
                if callable(close):
                    close()
        if action == "clear":
            if server is not None:
                results: list[dict[str, Any]] = []
                after_jobs: list[dict[str, Any]] = []
                if kind in ("all", "install"):
                    payload = _server_api(server, "POST", "/api/install/jobs/clear", {}, timeout=30.0)
                    results.append(payload)
                    after_jobs.extend(item for item in payload.get("jobs") or [] if isinstance(item, dict))
                if kind in ("all", "launch"):
                    payload = _server_api(server, "POST", "/api/launch/jobs/clear", {}, timeout=30.0)
                    results.append(payload)
                    after_jobs.extend(item for item in payload.get("jobs") or [] if isinstance(item, dict))
                result = {
                    "ok": True,
                    "cleared": sum(int(item.get("cleared") or 0) for item in results),
                    "kept": sum(int(item.get("kept") or 0) for item in results),
                    "jobs": _sorted_jobs(after_jobs),
                }
                return _print_jobs_clear(result, kind, json_out)
            context = _context()
            try:
                results = []
                after_jobs = []
                if kind in ("all", "install"):
                    result = context.install_jobs.clear_history()
                    results.append(result)
                    after_jobs.extend(item for item in context.install_jobs.list() if isinstance(item, dict))
                if kind in ("all", "launch"):
                    result = context.launch_jobs.clear_history()
                    results.append(result)
                    after_jobs.extend(item for item in context.launch_jobs.list() if isinstance(item, dict))
                payload = {
                    "ok": True,
                    "cleared": sum(int(item.get("cleared") or 0) for item in results),
                    "kept": sum(int(item.get("kept") or 0) for item in results),
                    "jobs": _sorted_jobs(after_jobs),
                }
                return _print_jobs_clear(payload, kind, json_out)
            finally:
                close = getattr(context, "close", None)
                if callable(close):
                    close()
        raise AppError("Choose a jobs command: list, show, wait, clear, retry, or cancel.", code="bad_request", status=400)
    except AppError as exc:
        if json_out:
            print(json.dumps({"ok": False, "error": {"code": exc.code, "message": exc.message}}, indent=2, ensure_ascii=False))
            return 1
        raise


def cmd_completion(args: argparse.Namespace) -> int:
    shell = str(getattr(args, "shell", "") or "")
    if shell not in ("bash", "zsh", "powershell"):
        raise AppError("Choose bash, zsh, or powershell.", code="bad_request", status=400)
    print(completion_script(shell, sys.executable), end="")
    return 0


def cmd_queue(args: argparse.Namespace) -> int:
    action = getattr(args, "queue_command", "")
    json_out = bool(getattr(args, "json", False))
    try:
        if action == "remove" and not getattr(args, "yes", False):
            raise AppError(
                "Use --yes to remove a queue item from the Mac install queue.",
                code="confirmation_required",
                status=400,
            )
        if action == "prune":
            if not getattr(args, "yes", False):
                raise AppError(
                    "Use --yes to prune finished queue items from the Mac install queue.",
                    code="confirmation_required",
                    status=400,
                )
            if not getattr(args, "finished", False):
                raise AppError(
                    "Use --finished to prune done, failed, and canceled queue items.",
                    code="bad_request",
                    status=400,
                )
        server = _live_server()
        if action == "wait":
            item_id = str(args.item)
            if server is not None:
                return _queue_wait_via_server(server, item_id, getattr(args, "timeout", None), json_out)
            return _queue_wait_local(args, json_out)
        if action == "remove":
            if server is not None:
                return _queue_remove_via_server(server, args, json_out)
            return _queue_remove_local(args, json_out)
        if action == "prune":
            if server is not None:
                payload = {
                    "ok": True,
                    **_server_api(server, "POST", "/api/install/queue/prune", {"finished": True}, timeout=30.0),
                }
            else:
                context = _context()
                try:
                    payload = {"ok": True, **context.install_queue.prune_finished()}
                    config, secrets = _redaction_material(context=context)
                    safe_payload = redact_queue_json(payload, config=config, extra_secrets=secrets)
                    payload = safe_payload if isinstance(safe_payload, dict) else payload
                finally:
                    close = getattr(context, "close", None)
                    if callable(close):
                        close()
            if json_out:
                _print_queue_json(payload)
                return 0
            removed = int(payload.get("removed") or 0)
            print(
                f"Removed {removed} finished queue item{'' if removed == 1 else 's'} "
                "from the Mac install queue."
            )
            return 0
        if server is None:
            raise AppError(
                "MacRunner is not running. Start MacRunner, then run the queue command.",
                code="server_not_running",
                status=503,
            )
        if action == "list":
            payload = {"ok": True, **_server_api(server, "GET", "/api/install/queue")}
            if json_out:
                _print_queue_json(payload)
                return 0
            print("Queue is paused." if payload.get("paused") else "Queue is running.")
            items = payload.get("items") or []
            if not items:
                print("The Mac install queue is empty.")
                return 0
            print(f"{'Order':<5}  {'ID':<16}  {'Status':<8}  {'App':<24}  Reason")
            for item in items:
                reason = str(item.get("reason") or "")
                print(
                    f"{int(item.get('position') or 0):<5}  {str(item.get('id') or ''):<16}  "
                    f"{str(item.get('status') or ''):<8}  {str(item.get('app_name') or 'App')[:24]:<24}  {reason}"
                )
            return 0
        if action == "add":
            payload = {"ok": True, **_server_api(server, "POST", "/api/install/queue", {"app_id": args.app})}
            item = payload.get("item") or {}
            if json_out:
                _print_queue_json(payload)
                return 0
            print(
                f"Added {item.get('app_name') or 'the app'} to the Mac install queue "
                f"at position {item.get('position')}."
            )
            return 0
        if action == "retry":
            item_id = str(args.item)
            payload = {
                "ok": True,
                **_server_api(server, "POST", f"/api/install/queue/{quote(item_id, safe='')}/retry", {}),
            }
            item = payload.get("item") or {}
            if json_out:
                _print_queue_json(payload)
                return 0
            print(f"Queued {item.get('app_name') or 'the app'} again at position {item.get('position')}.")
            return 0
        if action == "cancel":
            item_id = str(args.item)
            snapshot = _server_api(server, "GET", "/api/install/queue")
            items = snapshot.get("items") or []
            match = next(
                (entry for entry in items if isinstance(entry, dict) and entry.get("id") == item_id),
                None,
            )
            if match is None:
                raise AppError(
                    "This queue item was not found. It may have been removed.",
                    code="queue_item_not_found",
                    status=404,
                )
            name = str(match.get("app_name") or item_id)
            status = str(match.get("status") or "")
            if status == "waiting":
                removed = _server_api(server, "DELETE", f"/api/install/queue/{quote(item_id, safe='')}")
                payload = {"ok": True, **removed, "canceled": True, "removed": removed.get("removed", item_id)}
                if json_out:
                    _print_queue_json(payload)
                    return 0
                print(f"Removed {name} from the Mac install queue.")
                return 0
            if status != "running":
                raise AppError(
                    "This Mac install queue item is not running. Only a waiting or running item can be canceled.",
                    code="queue_item_not_running",
                    status=409,
                )
            payload = {
                "ok": True,
                **_server_api(server, "POST", f"/api/install/queue/{quote(item_id, safe='')}/cancel", {}),
            }
            if not payload.get("canceled"):
                raise AppError(
                    "This Mac install queue item is not running. Only a waiting or running item can be canceled.",
                    code="queue_item_not_running",
                    status=409,
                )
            if json_out:
                _print_queue_json(payload)
                return 0
            print(f"Cancel requested for {name}. The Mac install stops at the next safe point.")
            return 0
        if action == "pause":
            paused = not bool(getattr(args, "off", False))
            payload = {
                "ok": True,
                **_server_api(server, "POST", "/api/install/queue/pause", {"paused": paused}),
            }
            if json_out:
                _print_queue_json(payload)
                return 0
            if payload.get("paused"):
                print("Paused the Mac install queue. Running installs will finish.")
            else:
                print("Resumed the Mac install queue.")
            return 0
        if action == "move":
            item_id = str(args.item)
            payload = {
                "ok": True,
                **_server_api(
                    server,
                    "POST",
                    f"/api/install/queue/{quote(item_id, safe='')}/move",
                    {"direction": args.direction},
                ),
            }
            if json_out:
                _print_queue_json(payload)
                return 0
            name = _queue_item_name(payload.get("items"), item_id)
            if payload.get("moved"):
                print(f"Moved {name} {args.direction}.")
            else:
                edge = "top" if args.direction == "up" else "bottom"
                print(f"{name} is already at the {edge} of the waiting queue.")
            return 0
        raise AppError(
            "Choose a queue command: list, add, wait, retry, cancel, remove, prune, pause, or move.",
            code="bad_request",
            status=400,
        )
    except AppError as exc:
        if json_out:
            _print_queue_json({"ok": False, "error": {"code": exc.code, "message": exc.message}})
            return 1
        raise


def _print_disk_info(info: dict[str, Any], json_out: bool) -> int:
    if json_out:
        print(json.dumps({"ok": True, "disk": info}, indent=2, ensure_ascii=False))
        return 0
    print(f"Disk: {info.get('disk_path') or 'not configured'}")
    print(f"Format: {info.get('disk_format') or 'unknown'}")
    print(f"Virtual size: {format_bytes(info.get('virtual_size_bytes'))}")
    print(f"File size on disk: {format_bytes(info.get('actual_size_bytes'))}")
    print(f"VM running: {'yes' if info.get('vm_running') else 'no'}")
    if info.get("reason"):
        print(f"Note: {info['reason']}")
    return 0


def _cmd_vm_disk(context: AppContext, args: argparse.Namespace) -> int:
    action = args.vm_command
    if action == "disk-info":
        return _print_disk_info(context.disk.info(), bool(args.json))
    if action == "disk-check":
        result = context.disk.check()
        if args.json:
            print(json.dumps({"ok": result.get("ok"), **result, "disk": context.disk.info()}, indent=2, ensure_ascii=False))
        elif result.get("ok"):
            print("Disk check passed. No errors were found.")
            if result.get("output"):
                print(result["output"])
        else:
            print("Disk check found errors:")
            print(result.get("output") or "(no details)")
        return 0 if result.get("ok") else 1
    if action == "disk-compact":
        result = context.disk.compact()
        if args.json:
            print(json.dumps({"ok": True, "compact": result, "disk": context.disk.info()}, indent=2, ensure_ascii=False))
            return 0
        print(
            f"Disk compacted: {format_bytes(result.get('before_bytes'))} -> {format_bytes(result.get('after_bytes'))} "
            f"({format_bytes(result.get('reclaimed_bytes'))} reclaimed)."
        )
        return 0
    if action == "disk-resize":
        result = context.disk.resize(args.size_gb)
        if args.json:
            print(json.dumps({"ok": True, "resize": result, "disk": context.disk.info()}, indent=2, ensure_ascii=False))
            return 0
        print(
            f"Disk virtual size changed from {format_bytes(result.get('old_virtual_size_bytes'))} "
            f"to {format_bytes(result.get('new_virtual_size_bytes'))}."
        )
        if result.get("note"):
            print(result["note"])
        return 0
    return 2


def _run_runtime_command_via_server(server: dict[str, str], args: argparse.Namespace) -> int:
    if args.runtime_command == "ssh-key":
        payload = _server_api(server, "POST", "/api/runtime/ssh-key", timeout=30.0)
        result = {key: value for key, value in payload.items() if key != "ok"}
        if args.json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0
        verb = "Created" if result.get("created") else "Using existing"
        print(f"{verb} SSH key: {result.get('key_path')}")
        print("Public key (add this line to ~/.ssh/authorized_keys in macOS):")
        print(result.get("public_key") or "")
        print("Saved this private key path in Runtime settings.")
        return 0
    if args.runtime_command == "test":
        payload = _server_api(server, "POST", "/api/runtime/test", timeout=120.0)
        status = payload.get("runtime") if isinstance(payload.get("runtime"), dict) else {}
        if status.get("online"):
            mac = status.get("macos") if isinstance(status.get("macos"), dict) else {}
            print(f"Connected to macOS {mac.get('version')} ({mac.get('arch')}) on {mac.get('hostname')}.")
            ssh = status.get("ssh") if isinstance(status.get("ssh"), dict) else {}
            print(f"SSH: {ssh.get('user')}@{ssh.get('host')}:{ssh.get('port')}")
            return 0
        print(f"Not connected: {status.get('reason')}")
        return 1
    if args.runtime_command == "status":
        payload = _server_api(server, "GET", "/api/runtime/status?refresh=1", timeout=120.0)
        status = payload.get("runtime") if isinstance(payload.get("runtime"), dict) else {}
        print(json.dumps(status, indent=2, ensure_ascii=False))
        return 0 if status.get("online") else 1
    return 2


def cmd_runtime(args: argparse.Namespace) -> int:
    server = _live_server()
    if server is not None:
        return _run_runtime_command_via_server(server, args)
    context = _context()
    try:
        return _run_runtime_command(context, args)
    finally:
        context.close()


def _run_runtime_command(context: AppContext, args: argparse.Namespace) -> int:
    if args.runtime_command == "ssh-key":
        result = ensure_ssh_key(context.data_dir)
        context.config_store.update({"runtime": {"ssh": {"key_path": result["key_path"]}}})
        context.runtime.invalidate()
        result = {**result, "saved": True}
        if args.json:
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0
        verb = "Created" if result["created"] else "Using existing"
        print(f"{verb} SSH key: {result['key_path']}")
        print("Public key (add this line to ~/.ssh/authorized_keys in macOS):")
        print(result["public_key"])
        print("Saved this private key path in Runtime settings.")
        return 0
    if args.runtime_command == "test":
        status = context.runtime.test_connection()
        if status["online"]:
            mac = status["macos"]
            print(f"Connected to macOS {mac['version']} ({mac['arch']}) on {mac['hostname']}.")
            print(f"SSH: {status['ssh']['user']}@{status['ssh']['host']}:{status['ssh']['port']}")
            return 0
        print(f"Not connected: {status['reason']}")
        return 1
    if args.runtime_command == "status":
        status = context.runtime.status(refresh=True)
        print(json.dumps(status, indent=2, ensure_ascii=False))
        return 0 if status["online"] else 1
    return 2


def _print_setup_step(step: dict[str, Any], symbol: str) -> None:
    text = step.get("message") or step.get("detail") or ""
    if not text and step.get("status") == "pending":
        text = "Not started yet"
    print(f"  [{symbol}] {step['label']}: {text}" if text else f"  [{symbol}] {step['label']}", flush=True)


def _cmd_vm_setup(context: AppContext, args: argparse.Namespace) -> int:
    provisioner = context.provisioner
    stored = context.config_store.load()["runtime"]["qemu"].get("vm_macos_version") or ""
    version = getattr(args, "macos", None) or (stored if stored in MACOS_VERSIONS else DEFAULT_MACOS_VERSION)
    disk_gb = getattr(args, "disk_gb", None)
    if disk_gb is None:
        disk_gb = DEFAULT_DISK_GB
    state = provisioner.start(version, disk_gb, bool(getattr(args, "force", False)))
    if args.json:
        provisioner.wait()
        state = provisioner.status()
        print(json.dumps(state, indent=2, ensure_ascii=False))
        return 0 if state["status"] == "done" else 1
    print(f"Preparing the local macOS VM ({state['macos_label']}, {state['disk_gb']} GB disk)…", flush=True)
    seen: set[str] = set()
    last_progress: tuple[Any, ...] | None = None
    try:
        while True:
            state = provisioner.status()
            for step in state["steps"]:
                if step["id"] not in seen and step["status"] in ("done", "error", "canceled"):
                    seen.add(step["id"])
                    symbol = {"done": "OK", "error": "FAIL", "canceled": "CANCELED"}[step["status"]]
                    _print_setup_step(step, symbol)
            if not state["running"]:
                break
            active = next((step for step in state["steps"] if step["status"] == "active"), None)
            if active is not None:
                progress = active.get("progress") or {}
                total = int(progress.get("total") or 0)
                done = int(progress.get("done") or 0)
                percent = int(done * 100 / total) if total > 0 else None
                key = (active["id"], percent // 10 if percent is not None else None)
                if key != last_progress:
                    last_progress = key
                    suffix = f" ({percent}%)" if percent is not None else ""
                    print(f"  ... {active.get('message') or active['label']}{suffix}", flush=True)
            time.sleep(0.4)
    except KeyboardInterrupt:
        print("\nStopping the VM setup…", flush=True)
        provisioner.cancel()
        provisioner.wait(30)
        print("VM setup was canceled. Finished downloads are reused next time.")
        return 130
    state = provisioner.status()
    if state["status"] == "done":
        print(f"\n{state['message']}")
        print("Next: run `macrunner vm start`, then open the MacRunner web app and click Connect display.")
        return 0
    for step in state["steps"]:
        if step["id"] not in seen and step["status"] != "pending":
            symbol = {"done": "OK", "error": "FAIL", "canceled": "CANCELED"}.get(step["status"], "INFO")
            _print_setup_step(step, symbol)
    print(f"\nError: {state.get('message') or 'VM setup did not finish.'}", file=sys.stderr)
    return 1


def _cmd_vm_import(context: AppContext, args: argparse.Namespace) -> int:
    try:
        state = context.provisioner.import_existing(args.folder, macos_version=args.macos)
    except AppError as exc:
        if not args.json:
            raise
        print(json.dumps({"ok": False, "error": {"code": exc.code, "message": exc.message}}, indent=2, ensure_ascii=False))
        return 1
    if args.json:
        print(json.dumps(state, indent=2, ensure_ascii=False))
        return 0
    qemu = context.config_store.load()["runtime"]["qemu"]
    print(f"Imported VM files: {state['macos_label']} ({state['disk_gb']} GB disk).")
    print(f"  Disk: {qemu['disk_image']}")
    print(f"  QEMU: {qemu['qemu_dir']}")
    print(f"\n{state['message']}")
    print("Next: run `macrunner vm start`, then open the MacRunner web app and click Connect display.")
    return 0


def _print_vm_setup_status(state: dict[str, Any], json_out: bool) -> int:
    if json_out:
        print(json.dumps(state, indent=2, ensure_ascii=False))
        return 0 if state.get("ready") else 1
    symbols = {"done": "OK", "error": "FAIL", "canceled": "CANCELED", "active": "WORK", "pending": "WAIT"}
    print(f"VM setup: {state.get('status')} — {state.get('message') or ('The VM is ready.' if state.get('ready') else 'Not set up yet.')}")
    for step in state.get("steps") or []:
        _print_setup_step(step, symbols.get(str(step.get("status")), "INFO"))
    print(f"Ready to start: {'yes' if state.get('ready') else 'no'}")
    return 0 if state.get("ready") else 1


def _cmd_vm_setup_status(context: AppContext, args: argparse.Namespace) -> int:
    return _print_vm_setup_status(context.provisioner.status(), bool(args.json))


def _vm_backup_progress_line(state: dict[str, Any]) -> str:
    message = state.get("message") or "Working..."
    total = int(state.get("bytes_total") or 0)
    done = int(state.get("bytes_done") or 0)
    percent = int(round(float(state.get("progress") or 0) * 100))
    if total > 0:
        return f"{message} {percent}% ({format_bytes(done)} of {format_bytes(total)})"
    return f"{message} {percent}%"


def _wait_vm_backup(context: AppContext, initial: dict[str, Any], *, quiet: bool) -> tuple[str, dict[str, Any]]:
    manager = context.backups
    state = initial
    last_bucket: Any = None
    try:
        while True:
            state = manager.operation() or state
            status = state.get("status")
            if status not in ("running", "canceling"):
                return status or "error", state
            if not quiet:
                percent = int(round(float(state.get("progress") or 0) * 100))
                bucket = (state.get("phase"), status, percent // 10)
                if bucket != last_bucket:
                    last_bucket = bucket
                    print(f"  {_vm_backup_progress_line(state)}", flush=True)
            time.sleep(0.25)
    except KeyboardInterrupt:
        action_kind = state.get("action") or "backup"
        action_label = "backup" if action_kind == "backup" else "restore"
        if not quiet:
            print(f"\nStopping the VM disk {action_label}...", flush=True)
        manager.cancel()
        manager.wait(30)
        final = manager.operation() or state
        if final.get("status") == "done":
            return "done", final
        if quiet:
            print(json.dumps({"ok": False, "canceled": True, "operation": final}, indent=2, ensure_ascii=False))
        else:
            print(final.get("message") or f"VM disk {action_label} canceled.", flush=True)
        return "interrupted", final


def _vm_backup_failure(state: dict[str, Any], *, as_json: bool, action: str) -> int:
    error = state.get("error") or {}
    message = error.get("message") or state.get("message") or f"MacRunner could not {action} the VM disk backup."
    if as_json:
        code = error.get("code") or ("backup_failed" if action == "create" else "restore_failed")
        print(
            json.dumps(
                {"ok": False, "canceled": state.get("status") == "canceled", "error": {"code": code, "message": message}, "operation": state},
                indent=2,
                ensure_ascii=False,
            )
        )
        return 1
    _print_error(message)
    return 1


def _backup_storage_lines(payload: dict[str, Any]) -> list[str]:
    storage = payload.get("storage") or {}
    used = storage.get("used_bytes", payload.get("total_bytes", 0))
    free = storage.get("free_bytes")
    keep = int(storage.get("keep_count") or 0)
    limit = int(storage.get("limit_bytes") or 0)
    parts = [f"{format_bytes(used)} used"]
    parts.append(f"{format_bytes(free)} free on drive" if free is not None else "drive free space unknown")
    parts.append("keep all backups" if keep == 0 else f"keep newest {keep}")
    parts.append("no storage limit" if limit == 0 else f"storage limit {format_bytes(limit)}")
    lines = ["Backup storage: " + " · ".join(parts) + "."]
    if storage.get("over_limit"):
        lines.append("Warning: backup storage is above the configured limit. Delete old backups or raise the limit in Runtime settings.")
    return lines


def _print_backup_cleanup(cleanup: dict[str, Any] | None) -> None:
    cleanup = cleanup or {}
    pruned = cleanup.get("pruned") or []
    if pruned:
        noun = "backup" if len(pruned) == 1 else "backups"
        print(f"Removed {len(pruned)} old {noun} to stay within the retention or storage limits:")
        for item in pruned:
            print(f"  - {item.get('id') or 'unknown'}: {item.get('label') or 'Backup'} ({format_bytes(item.get('bytes'))})")
    if cleanup.get("warning"):
        print(f"Warning: {cleanup['warning']}")


def _print_vm_backup_list(payload: dict[str, Any], json_out: bool) -> int:
    if json_out:
        print(json.dumps({"ok": True, **payload}, indent=2, ensure_ascii=False))
        return 0
    items = payload.get("backups") or []
    if not items:
        print("No VM disk backups yet. Run: macrunner vm backup create")
        for line in _backup_storage_lines(payload):
            print(line)
        return 0
    print(f"{'ID':<21}  {'Name':<32}  {'Size':>10}  {'Checksum':<9}  Created")
    for item in items:
        checksum = "SHA-256" if item.get("sha256") else "missing"
        print(
            f"{item['id']:<21}  {str(item.get('label') or '')[:32]:<32}  {format_bytes(item.get('bytes')):>10}  "
            f"{checksum:<9}  {item.get('created_at') or ''}"
        )
    for line in _backup_storage_lines(payload):
        print(line)
    return 0


def _cmd_vm_backup(context: AppContext, args: argparse.Namespace) -> int:
    action = args.backup_command
    if action == "list":
        return _print_vm_backup_list(context.backups_payload(), bool(args.json))
    if action == "create":
        state = context.backups.start_create(getattr(args, "label", None))
        status, state = _wait_vm_backup(context, state, quiet=args.json)
        if status == "interrupted":
            return 130
        if status != "done":
            return _vm_backup_failure(state, as_json=args.json, action="create")
        backup = state.get("backup") or {}
        if args.json:
            print(json.dumps({"ok": True, "backup": backup, **context.backups_payload()}, indent=2, ensure_ascii=False))
            return 0
        print(f"Created VM disk backup {backup['id']}: {backup['label']} ({format_bytes(backup['bytes'])}).")
        if backup.get("sha256"):
            print(f"Recorded SHA-256 checksum: {backup['sha256']}")
        print(f"Folder: {context.backups.backups_dir / backup['id']}")
        _print_backup_cleanup(state.get("cleanup"))
        return 0
    if action == "restore":
        state = context.backups.start_restore(args.id)
        status, state = _wait_vm_backup(context, state, quiet=args.json)
        if status == "interrupted":
            return 130
        if status != "done":
            return _vm_backup_failure(state, as_json=args.json, action="restore")
        result = {
            "restored": state.get("restored"),
            "safety_backup": state.get("safety_backup"),
            "checksum": state.get("checksum"),
        }
        if args.json:
            print(json.dumps({"ok": True, **result, **context.backups_payload()}, indent=2, ensure_ascii=False))
            return 0
        restored = result["restored"]
        if (result.get("checksum") or {}).get("verified"):
            print("Verified the backup checksum (SHA-256).")
        print(f"Restored the macOS disk from backup {restored['id']} ({restored['label']}).")
        safety = result.get("safety_backup")
        if safety:
            print(f"Saved the previous disk as safety backup {safety['id']}.")
        _print_backup_cleanup(state.get("cleanup"))
        return 0
    if action == "remove":
        removed = context.backups.remove(args.id)
        if args.json:
            print(json.dumps({"ok": True, "removed_backup": removed, **context.backups_payload()}, indent=2, ensure_ascii=False))
            return 0
        print(f"Removed VM disk backup {removed['id']} ({removed['label']}).")
        return 0
    return 2


def _print_vm_stop_result(result: dict[str, Any]) -> int:
    if not result.get("was_running"):
        print("The VM was not running.")
    elif result.get("forced"):
        waited = result.get("timeout_seconds", DEFAULT_SHUTDOWN_TIMEOUT)
        print(f"macOS did not shut down within {waited:g} seconds. Forced the macOS VM to stop.")
    elif result.get("shutdown") == "exited":
        print("The macOS VM exited before the shutdown request was delivered.")
    else:
        print("The macOS VM shut down cleanly.")
    return 0


def _run_vm_disk_via_server(server: dict[str, str], args: argparse.Namespace) -> int:
    action = args.vm_command
    if action == "disk-info":
        payload = _server_api(server, "GET", "/api/runtime/vm/disk", timeout=60.0)
        disk = payload.get("disk") if isinstance(payload.get("disk"), dict) else {}
        return _print_disk_info(disk, bool(args.json))
    if action == "disk-check":
        payload = _server_api(server, "POST", "/api/runtime/vm/disk/check", {}, timeout=1800.0)
        result = payload.get("check") if isinstance(payload.get("check"), dict) else {}
        disk = payload.get("disk") if isinstance(payload.get("disk"), dict) else {}
        if args.json:
            print(json.dumps({"ok": result.get("ok"), **result, "disk": disk}, indent=2, ensure_ascii=False))
        elif result.get("ok"):
            print("Disk check passed. No errors were found.")
            if result.get("output"):
                print(result["output"])
        else:
            print("Disk check found errors:")
            print(result.get("output") or "(no details)")
        return 0 if result.get("ok") else 1
    if action == "disk-compact":
        payload = _server_api(server, "POST", "/api/runtime/vm/disk/compact", {}, timeout=1800.0)
        result = payload.get("compact") if isinstance(payload.get("compact"), dict) else {}
        disk = payload.get("disk") if isinstance(payload.get("disk"), dict) else {}
        if args.json:
            print(json.dumps({"ok": True, "compact": result, "disk": disk}, indent=2, ensure_ascii=False))
            return 0
        print(
            f"Disk compacted: {format_bytes(result.get('before_bytes'))} -> {format_bytes(result.get('after_bytes'))} "
            f"({format_bytes(result.get('reclaimed_bytes'))} reclaimed)."
        )
        return 0
    if action == "disk-resize":
        payload = _server_api(server, "POST", "/api/runtime/vm/disk/resize", {"size_gb": args.size_gb}, timeout=120.0)
        result = payload.get("resize") if isinstance(payload.get("resize"), dict) else {}
        disk = payload.get("disk") if isinstance(payload.get("disk"), dict) else {}
        if args.json:
            print(json.dumps({"ok": True, "resize": result, "disk": disk}, indent=2, ensure_ascii=False))
            return 0
        print(
            f"Disk virtual size changed from {format_bytes(result.get('old_virtual_size_bytes'))} "
            f"to {format_bytes(result.get('new_virtual_size_bytes'))}."
        )
        if result.get("note"):
            print(result["note"])
        return 0
    return 2


def _run_vm_setup_via_server(server: dict[str, str], args: argparse.Namespace) -> int:
    body: dict[str, Any] = {}
    if getattr(args, "macos", None):
        body["macos_version"] = args.macos
    if getattr(args, "disk_gb", None) is not None:
        body["disk_gb"] = args.disk_gb
    if getattr(args, "force", False):
        body["force"] = True
    payload = _server_api(server, "POST", "/api/runtime/vm/setup", body, timeout=60.0)
    state = payload.get("setup") if isinstance(payload.get("setup"), dict) else {}
    if args.json:
        try:
            while state.get("running"):
                time.sleep(0.25)
                state = _server_api(server, "GET", "/api/runtime/vm/setup", timeout=60.0)
        except KeyboardInterrupt:
            try:
                _server_api(server, "POST", "/api/runtime/vm/setup/cancel", {}, timeout=30.0)
            except Exception:
                pass
            raise
        print(json.dumps(state, indent=2, ensure_ascii=False))
        return 0 if state.get("status") == "done" else 1
    print(f"Preparing the local macOS VM ({state.get('macos_label')}, {state.get('disk_gb')} GB disk)…", flush=True)
    seen: set[str] = set()
    last_progress: tuple[Any, ...] | None = None
    try:
        while True:
            state = _server_api(server, "GET", "/api/runtime/vm/setup", timeout=60.0)
            for step in state.get("steps") or []:
                if step["id"] not in seen and step.get("status") in ("done", "error", "canceled"):
                    seen.add(str(step["id"]))
                    symbol = {"done": "OK", "error": "FAIL", "canceled": "CANCELED"}[str(step.get("status"))]
                    _print_setup_step(step, symbol)
            if not state.get("running"):
                break
            active = next((step for step in state.get("steps") or [] if step.get("status") == "active"), None)
            if active is not None:
                progress = active.get("progress") or {}
                total = int(progress.get("total") or 0)
                done = int(progress.get("done") or 0)
                percent = int(done * 100 / total) if total > 0 else None
                key = (active["id"], percent // 10 if percent is not None else None)
                if key != last_progress:
                    last_progress = key
                    suffix = f" ({percent}%)" if percent is not None else ""
                    print(f"  ... {active.get('message') or active['label']}{suffix}", flush=True)
            time.sleep(0.4)
    except KeyboardInterrupt:
        print("\nStopping the VM setup…", flush=True)
        try:
            _server_api(server, "POST", "/api/runtime/vm/setup/cancel", {}, timeout=30.0)
        except Exception:
            pass
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            try:
                state = _server_api(server, "GET", "/api/runtime/vm/setup", timeout=30.0)
            except AppError:
                break
            if not state.get("running"):
                break
            time.sleep(0.4)
        print("VM setup was canceled. Finished downloads are reused next time.")
        return 130
    if state.get("status") == "done":
        print(f"\n{state.get('message')}")
        print("Next: run `macrunner vm start`, then open the MacRunner web app and click Connect display.")
        return 0
    for step in state.get("steps") or []:
        if step["id"] not in seen and step.get("status") != "pending":
            symbol = {"done": "OK", "error": "FAIL", "canceled": "CANCELED"}.get(str(step.get("status")), "INFO")
            _print_setup_step(step, symbol)
    print(f"\nError: {state.get('message') or 'VM setup did not finish.'}", file=sys.stderr)
    return 1


def _run_vm_import_via_server(server: dict[str, str], args: argparse.Namespace) -> int:
    body: dict[str, Any] = {"path": args.folder}
    if getattr(args, "macos", None):
        body["macos_version"] = args.macos
    try:
        payload = _server_api(server, "POST", "/api/runtime/vm/import", body, timeout=1800.0)
    except AppError as exc:
        if not args.json:
            raise
        print(json.dumps({"ok": False, "error": {"code": exc.code, "message": exc.message}}, indent=2, ensure_ascii=False))
        return 1
    state = payload.get("setup") if isinstance(payload.get("setup"), dict) else {}
    if args.json:
        print(json.dumps(state, indent=2, ensure_ascii=False))
        return 0
    settings = _server_api(server, "GET", "/api/settings", timeout=60.0)
    runtime = settings.get("runtime") if isinstance(settings.get("runtime"), dict) else {}
    qemu = runtime.get("qemu") if isinstance(runtime.get("qemu"), dict) else {}
    print(f"Imported VM files: {state.get('macos_label')} ({state.get('disk_gb')} GB disk).")
    print(f"  Disk: {qemu.get('disk_image')}")
    print(f"  QEMU: {qemu.get('qemu_dir')}")
    print(f"\n{state.get('message')}")
    print("Next: run `macrunner vm start`, then open the MacRunner web app and click Connect display.")
    return 0


def _wait_server_vm_backup(
    server: dict[str, str], initial_payload: dict[str, Any], *, quiet: bool
) -> tuple[str, dict[str, Any], dict[str, Any]]:
    payload = initial_payload
    state = payload.get("operation") if isinstance(payload.get("operation"), dict) else {}
    last_bucket: Any = None
    try:
        while True:
            status = str(state.get("status") or "")
            if status not in ("running", "canceling"):
                return status or "error", state, payload
            if not quiet:
                percent = int(round(float(state.get("progress") or 0) * 100))
                bucket = (state.get("phase"), status, percent // 10)
                if bucket != last_bucket:
                    last_bucket = bucket
                    print(f"  {_vm_backup_progress_line(state)}", flush=True)
            time.sleep(0.25)
            payload = _server_api(server, "GET", "/api/runtime/vm/backups", timeout=60.0)
            state = payload.get("operation") if isinstance(payload.get("operation"), dict) else state
    except KeyboardInterrupt:
        action_kind = state.get("action") or "backup"
        action_label = "backup" if action_kind == "backup" else "restore"
        if not quiet:
            print(f"\nStopping the VM disk {action_label}...", flush=True)
        try:
            canceled_payload = _server_api(server, "POST", "/api/runtime/vm/backups/cancel", {}, timeout=30.0)
            if isinstance(canceled_payload.get("operation"), dict):
                payload = canceled_payload
                state = canceled_payload["operation"]
        except Exception:
            pass
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            try:
                payload = _server_api(server, "GET", "/api/runtime/vm/backups", timeout=30.0)
            except AppError:
                break
            current = payload.get("operation")
            if isinstance(current, dict):
                state = current
            if str(state.get("status") or "") not in ("running", "canceling"):
                break
            time.sleep(0.25)
        status = str(state.get("status") or "")
        if status == "done":
            return "done", state, payload
        if quiet:
            print(json.dumps({"ok": False, "canceled": True, "operation": state}, indent=2, ensure_ascii=False))
        else:
            print(state.get("message") or f"VM disk {action_label} canceled.", flush=True)
        return "interrupted", state, payload


def _run_vm_backup_via_server(server: dict[str, str], args: argparse.Namespace) -> int:
    action = args.backup_command
    if action == "list":
        payload = _server_api(server, "GET", "/api/runtime/vm/backups", timeout=60.0)
        return _print_vm_backup_list(payload, bool(args.json))
    if action == "create":
        payload = _server_api(
            server,
            "POST",
            "/api/runtime/vm/backups",
            {"background": True, "label": getattr(args, "label", None)},
            timeout=120.0,
        )
        status, state, final_payload = _wait_server_vm_backup(server, payload, quiet=bool(args.json))
        if status == "interrupted":
            return 130
        if status != "done":
            return _vm_backup_failure(state, as_json=bool(args.json), action="create")
        backup = state.get("backup") or {}
        if args.json:
            print(
                json.dumps(
                    {"ok": True, "backup": backup, **{k: v for k, v in final_payload.items() if k != "ok"}},
                    indent=2,
                    ensure_ascii=False,
                )
            )
            return 0
        print(f"Created VM disk backup {backup.get('id')}: {backup.get('label')} ({format_bytes(backup.get('bytes'))}).")
        if backup.get("sha256"):
            print(f"Recorded SHA-256 checksum: {backup['sha256']}")
        folder = Path(str(final_payload.get("dir") or default_data_dir() / "vm" / "backups")) / str(backup.get("id") or "")
        print(f"Folder: {folder}")
        _print_backup_cleanup(state.get("cleanup"))
        return 0
    if action == "restore":
        backup_id = quote(str(args.id), safe="")
        payload = _server_api(
            server,
            "POST",
            f"/api/runtime/vm/backups/{backup_id}/restore",
            {"background": True},
            timeout=120.0,
        )
        status, state, final_payload = _wait_server_vm_backup(server, payload, quiet=bool(args.json))
        if status == "interrupted":
            return 130
        if status != "done":
            return _vm_backup_failure(state, as_json=bool(args.json), action="restore")
        result = {
            "restored": state.get("restored"),
            "safety_backup": state.get("safety_backup"),
            "checksum": state.get("checksum"),
        }
        if args.json:
            print(
                json.dumps(
                    {"ok": True, **result, **{k: v for k, v in final_payload.items() if k != "ok"}},
                    indent=2,
                    ensure_ascii=False,
                )
            )
            return 0
        restored = result.get("restored") or {}
        if (result.get("checksum") or {}).get("verified"):
            print("Verified the backup checksum (SHA-256).")
        print(f"Restored the macOS disk from backup {restored.get('id')} ({restored.get('label')}).")
        safety = result.get("safety_backup")
        if safety:
            print(f"Saved the previous disk as safety backup {safety.get('id')}.")
        _print_backup_cleanup(state.get("cleanup"))
        return 0
    if action == "remove":
        backup_id = quote(str(args.id), safe="")
        payload = _server_api(server, "DELETE", f"/api/runtime/vm/backups/{backup_id}", timeout=600.0)
        removed = payload.get("removed_backup") or {}
        if args.json:
            print(
                json.dumps(
                    {"ok": True, "removed_backup": removed, **{k: v for k, v in payload.items() if k != "ok"}},
                    indent=2,
                    ensure_ascii=False,
                )
            )
            return 0
        print(f"Removed VM disk backup {removed.get('id')} ({removed.get('label')}).")
        return 0
    return 2


def _run_vm_command_via_server(server: dict[str, str], args: argparse.Namespace) -> int:
    action = args.vm_command
    if action == "backup":
        return _run_vm_backup_via_server(server, args)
    if action in ("disk-info", "disk-check", "disk-compact", "disk-resize"):
        return _run_vm_disk_via_server(server, args)
    if action == "setup":
        return _run_vm_setup_via_server(server, args)
    if action == "import":
        return _run_vm_import_via_server(server, args)
    if action == "setup-status":
        payload = _server_api(server, "GET", "/api/runtime/vm/setup", timeout=120.0)
        state = payload.get("setup") if isinstance(payload.get("setup"), dict) else payload
        return _print_vm_setup_status(state, bool(args.json))
    if action == "start":
        payload = _server_api(server, "POST", "/api/runtime/qemu/start", {}, timeout=120.0)
        if payload.get("already_running"):
            print(f"The VM is already running (process {payload.get('pid')}).")
        else:
            print(f"Started the macOS VM (process {payload.get('pid')}). Log: {payload.get('log_path')}")
        return 0
    if action == "stop":
        timeout_value = getattr(args, "timeout", None)
        body = {"timeout_seconds": timeout_value} if timeout_value is not None else {}
        wait = float(timeout_value if timeout_value is not None else DEFAULT_SHUTDOWN_TIMEOUT) + 30.0
        payload = _server_api(server, "POST", "/api/runtime/qemu/stop", body, timeout=max(30.0, wait))
        return _print_vm_stop_result(payload)
    if action == "status":
        payload = _server_api(server, "GET", "/api/runtime/status?refresh=1", timeout=120.0)
        runtime = payload.get("runtime") if isinstance(payload.get("runtime"), dict) else {}
        vm = runtime.get("vm") if isinstance(runtime.get("vm"), dict) else {}
        print("running" if vm.get("running") else "stopped")
        if vm.get("running"):
            print(f"pid: {vm.get('pid')}")
            print(f"started: {vm.get('started_at')}")
        print(f"log: {default_data_dir() / 'logs' / 'qemu.log'}")
        return 0
    if action == "logs":
        payload = _server_api(server, "GET", f"/api/runtime/qemu/logs?lines={int(args.lines)}", timeout=60.0)
        config, secrets = _redaction_material(server=server)
        text = redact_job_text(
            payload.get("logs") or "", config=config, extra_secrets=secrets
        )
        print(text or "(no VM log output yet)")
        return 0
    if action == "command":
        payload = _server_api(server, "GET", "/api/runtime/qemu/command", timeout=60.0)
        print(payload.get("command") or "")
        return 0
    return 2


def cmd_vm(args: argparse.Namespace) -> int:
    server = _live_server()
    if server is not None:
        return _run_vm_command_via_server(server, args)
    context = _context()
    action = args.vm_command
    if action == "backup":
        return _cmd_vm_backup(context, args)
    if action in ("disk-info", "disk-check", "disk-compact", "disk-resize"):
        return _cmd_vm_disk(context, args)
    if action == "setup":
        return _cmd_vm_setup(context, args)
    if action == "import":
        return _cmd_vm_import(context, args)
    if action == "setup-status":
        return _cmd_vm_setup_status(context, args)
    if action == "start":
        result = context.runtime.start_vm()
        if result.get("already_running"):
            print(f"The VM is already running (process {result.get('pid')}).")
        else:
            print(f"Started the macOS VM (process {result.get('pid')}). Log: {result.get('log_path')}")
        return 0
    if action == "stop":
        return _print_vm_stop_result(context.runtime.stop_vm(timeout=getattr(args, "timeout", None)))
    if action == "status":
        state = context.qemu.status()
        print("running" if state["running"] else "stopped")
        if state["running"]:
            print(f"pid: {state['pid']}")
            print(f"started: {state['started_at']}")
        print(f"log: {state['log_path']}")
        return 0
    if action == "logs":
        config, secrets = _redaction_material(context=context)
        text = redact_job_text(
            context.qemu.logs(args.lines) or "", config=config, extra_secrets=secrets
        )
        print(text or "(no VM log output yet)")
        return 0
    if action == "command":
        print(context.qemu.command_preview())
        return 0
    return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="macrunner",
        description="Install and run macOS apps from Windows through a local macOS VM (remote Mac optional).",
        epilog=(
            "When MacRunner is running, install, logs, list, launch, quit, remove, preflight, doctor, "
            "diagnostics, support-bundle, runtime, vm, send, receive, jobs, cleanup, mac-apps, and return-app "
            "use the running server. The jobs and VM commands also work from the local data folder. "
            "Queue commands except `queue remove` and `queue prune` need a running server."
        ),
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command")

    serve = sub.add_parser("serve", help="Start the MacRunner web app (default command)")
    serve.add_argument("--host", default=os.environ.get("MACRUNNER_HOST", "127.0.0.1"), help="Address to listen on (default: 127.0.0.1). A non-local address needs --allow-remote.")
    serve.add_argument("--port", type=int, default=int(os.environ.get("MACRUNNER_PORT", str(DEFAULT_PORT))), help=f"Port to listen on (default: {DEFAULT_PORT})")
    serve.add_argument("--allow-remote", action="store_true", help="Allow listening on a non-local address such as 0.0.0.0. The access key is still required.")
    serve.add_argument("--no-browser", action="store_true", help="Do not open the web browser")
    serve.add_argument("--tray", action="store_true", help="Keep MacRunner in the Windows tray and do not open the browser")
    serve.set_defaults(func=cmd_serve)

    server_note = "Uses the running MacRunner server when it is up."
    install = sub.add_parser("install", help="Install a .dmg, .zip, or .app into the library (uses the running server when it is up)", epilog=server_note)
    install.add_argument("path", help="Path to a DMG, ZIP, or .app bundle")
    install.add_argument("--json", action="store_true", help="Print the result as JSON")
    install.set_defaults(func=cmd_install)

    logs_cmd = sub.add_parser("logs", help="List or export saved install logs (uses the running server when it is up)", epilog=server_note)
    logs_cmd.add_argument("--limit", type=int, default=20, help="Number of recent logs to show")
    logs_cmd.add_argument("--json", action="store_true", help="Print the log list as JSON")
    logs_cmd.add_argument("--export", metavar="ID", help="Export one log id or 'latest'")
    logs_cmd.add_argument("-o", "--output", metavar="FILE", help="Output file for --export, or - for stdout")
    logs_cmd.set_defaults(func=cmd_logs)

    list_cmd = sub.add_parser("list", help="List installed apps (uses the running server when it is up)", epilog=server_note)
    list_cmd.add_argument("--json", action="store_true", help="Print JSON")
    list_cmd.set_defaults(func=cmd_list)

    launch = sub.add_parser("launch", help="Launch an installed app on the Mac (uses the running server when it is up)", epilog=server_note)
    launch.add_argument("app", help="App id, name, or bundle id")
    launch.set_defaults(func=cmd_launch)

    quit_cmd = sub.add_parser("quit", help="Quit a running app on the Mac (uses the running server when it is up)", epilog=server_note)
    quit_cmd.add_argument("app", help="App id, name, or bundle id")
    quit_cmd.set_defaults(func=cmd_quit)

    remove = sub.add_parser("remove", help="Remove an app from this PC and the Mac (uses the running server when it is up)", epilog=server_note)
    remove.add_argument("app", help="App id, name, or bundle id")
    remove.add_argument("--yes", "-y", action="store_true", help="Do not ask for confirmation")
    remove.set_defaults(func=cmd_remove)

    doctor = sub.add_parser("doctor", help="Check MacRunner, DMG tools, SSH, QEMU, and the Mac connection (uses the running server when it is up)", epilog=server_note)
    doctor.add_argument("--json", action="store_true", help="Print JSON")
    doctor.set_defaults(func=cmd_doctor)

    diagnostics = sub.add_parser("diagnostics", help="Print a redacted diagnostic report as JSON (uses the running server when it is up)", epilog=server_note)
    diagnostics.set_defaults(func=cmd_diagnostics)

    preflight = sub.add_parser("preflight", help="Check the Mac connection before installing an app (uses the running server when it is up)", epilog=server_note)
    preflight.add_argument("app", nargs="?", help="Optional app id, name, or bundle id to check against the Mac")
    preflight.add_argument("--all", action="store_true", help="Check every library app with one Mac target")
    preflight.add_argument(
        "--recheck-failed",
        action="store_true",
        help="Recheck only the apps that failed the last All apps run",
    )
    preflight.add_argument("--json", action="store_true", help="Print the preflight result as JSON")
    preflight.set_defaults(func=cmd_preflight)

    verify_windows = sub.add_parser(
        "verify-windows", help="Check the Windows Run key, install folder, and tray start flag"
    )
    verify_windows.add_argument(
        "--install-dir", default=None, help="MacRunner install folder (default: this install folder)"
    )
    verify_windows.add_argument(
        "--fix", action="store_true", help="Repair a stale Run key or tray start flag when no other check fails"
    )
    verify_windows.add_argument("--json", action="store_true", help="Print the checks as JSON")
    verify_windows.set_defaults(func=cmd_verify_windows)

    support_bundle = sub.add_parser(
        "support-bundle",
        help="Save one redacted ZIP with diagnostics, setup, VM, launch, and install logs (uses the running server when it is up)",
        epilog=server_note,
    )
    support_bundle.add_argument("-o", "--output", metavar="FILE", help="Output file, or - for stdout (default: current folder)")
    support_bundle.set_defaults(func=cmd_support_bundle)

    send = sub.add_parser("send", help="Send one file to the Mac through SSH (uses the running server when it is up)", epilog=server_note)
    send.add_argument("path", help="Local file to send")
    send.add_argument("--folder", default="MacRunner", help="Destination folder inside the Mac user's home (default: MacRunner)")
    send.add_argument("--json", action="store_true", help="Print JSON")
    send.set_defaults(func=cmd_send)

    receive = sub.add_parser("receive", help="Download one file from the Mac through SSH (uses the running server when it is up)", epilog=server_note)
    receive.add_argument("remote_path", help="File path on the Mac, such as ~/Documents/report.pdf")
    receive.add_argument("--output", "-o", default=None, help="Local file or folder path (default: current folder)")
    receive.add_argument("--json", action="store_true", help="Print JSON")
    receive.set_defaults(func=cmd_receive)

    mac_apps = sub.add_parser("mac-apps", help="List apps in /Applications and ~/Applications on the Mac (uses the running server when it is up)", epilog=server_note)
    mac_apps.add_argument("--json", action="store_true", help="Print JSON")
    mac_apps.set_defaults(func=cmd_mac_apps)

    return_app = sub.add_parser("return-app", help="Copy an installed app from the Mac into the library (uses the running server when it is up)", epilog=server_note)
    return_app.add_argument("app", help="App name or path in /Applications on the Mac")
    return_app.add_argument("--json", action="store_true", help="Print JSON")
    return_app.set_defaults(func=cmd_return_app)

    cleanup = sub.add_parser("cleanup", help="Show or remove old MacRunner caches and temporary files (uses the running server when it is up)", epilog=server_note)
    cleanup.add_argument("--clean", action="store_true", help="Remove safe reclaimable items")
    cleanup.add_argument("--ids", nargs="*", default=None, help="Limit cleanup to these item ids")
    cleanup.add_argument("--json", action="store_true", help="Print JSON")
    cleanup.set_defaults(func=cmd_cleanup)

    queue = sub.add_parser("queue", help="Manage the Mac install queue")
    queue_sub = queue.add_subparsers(dest="queue_command", required=True)
    queue_list = queue_sub.add_parser("list", help="List the Mac install queue and its pause state")
    queue_list.add_argument("--json", action="store_true", help="Print the queue as JSON")
    queue_list.set_defaults(func=cmd_queue)
    queue_add = queue_sub.add_parser("add", help="Add a library app to the Mac install queue")
    queue_add.add_argument("app", help="App id, name, or bundle id")
    queue_add.add_argument("--json", action="store_true", help="Print the added item and queue as JSON")
    queue_add.set_defaults(func=cmd_queue)
    queue_wait = queue_sub.add_parser("wait", help="Follow a queue item until its install finishes and stream its steps")
    queue_wait.add_argument("item", help="Queue item id from `macrunner queue list`")
    queue_wait.add_argument(
        "--timeout",
        type=_wait_timeout,
        default=None,
        metavar="SECONDS",
        help="Stop waiting after this many seconds (default: wait until the install finishes)",
    )
    queue_wait.add_argument("--json", action="store_true", help="Print the final redacted queue item as JSON")
    queue_wait.set_defaults(func=cmd_queue)
    queue_retry = queue_sub.add_parser("retry", help="Put a failed or canceled item at the end of the waiting queue")
    queue_retry.add_argument("item", help="Queue item id from `macrunner queue list`")
    queue_retry.add_argument("--json", action="store_true", help="Print the item and queue as JSON")
    queue_retry.set_defaults(func=cmd_queue)
    queue_cancel = queue_sub.add_parser("cancel", help="Cancel the running install or remove a waiting item")
    queue_cancel.add_argument("item", help="Queue item id from `macrunner queue list`")
    queue_cancel.add_argument("--json", action="store_true", help="Print the result and queue as JSON")
    queue_cancel.set_defaults(func=cmd_queue)
    queue_remove = queue_sub.add_parser("remove", help="Remove a waiting item from the Mac install queue")
    queue_remove.add_argument("item", help="Queue item id from `macrunner queue list`")
    queue_remove.add_argument("--yes", "-y", action="store_true", help="Confirm removal of the waiting queue item")
    queue_remove.add_argument("--json", action="store_true", help="Print the result and queue as JSON")
    queue_remove.set_defaults(func=cmd_queue)
    queue_prune = queue_sub.add_parser("prune", help="Remove done, failed, and canceled items from the Mac install queue")
    queue_prune.add_argument("--finished", action="store_true", help="Remove done, failed, and canceled queue items; waiting and running items stay")
    queue_prune.add_argument("--yes", "-y", action="store_true", help="Confirm removal of finished queue items")
    queue_prune.add_argument("--json", action="store_true", help="Print the removed count and queue as JSON")
    queue_prune.set_defaults(func=cmd_queue)
    queue_pause = queue_sub.add_parser("pause", help="Pause new installs from starting, or resume with --off")
    queue_pause.add_argument("--off", "--resume", dest="off", action="store_true", help="Resume the queue instead of pausing it")
    queue_pause.add_argument("--json", action="store_true", help="Print the queue as JSON")
    queue_pause.set_defaults(func=cmd_queue)
    queue_move = queue_sub.add_parser("move", help="Move a waiting item up or down in the install queue")
    queue_move.add_argument("item", help="Queue item id from `macrunner queue list`")
    queue_move.add_argument("direction", choices=("up", "down"), help="Move the waiting item up or down")
    queue_move.add_argument("--json", action="store_true", help="Print the result and queue as JSON")
    queue_move.set_defaults(func=cmd_queue)

    jobs = sub.add_parser(
        "jobs",
        help="List, show, wait, clear, retry, or cancel saved install and launch jobs (uses the running server when it is up)",
        epilog=server_note,
    )
    jobs_sub = jobs.add_subparsers(dest="jobs_command", required=True)
    jobs_show = jobs_sub.add_parser("show", help="Show one saved job with steps, result, error, and log export")
    jobs_show.add_argument("id", help="Job id from `macrunner jobs list`")
    jobs_show.add_argument("--json", action="store_true", help="Print redacted JSON")
    jobs_show.set_defaults(func=cmd_jobs)
    jobs_wait = jobs_sub.add_parser("wait", help="Follow one or more install or launch jobs in parallel and stream their steps")
    jobs_wait.add_argument("ids", nargs="*", metavar="ID", help="Job ids from `macrunner jobs list`")
    jobs_wait.add_argument("--all", action="store_true", help="Follow all saved install and launch jobs")
    jobs_wait.add_argument(
        "--timeout",
        type=_wait_timeout,
        default=None,
        metavar="SECONDS",
        help="Stop waiting after this many seconds (default: wait until the jobs finish)",
    )
    jobs_wait.add_argument("--json", action="store_true", help="Print the final redacted jobs as JSON")
    jobs_wait.set_defaults(func=cmd_jobs)
    jobs_list = jobs_sub.add_parser("list", help="List saved install and launch jobs")
    jobs_list.add_argument("--kind", choices=("all", "install", "launch"), default="all", help="Show all jobs, only install jobs, or only launch jobs")
    jobs_list.add_argument("--json", action="store_true", help="Print JSON")
    jobs_list.set_defaults(func=cmd_jobs)
    jobs_clear = jobs_sub.add_parser("clear", help="Remove finished saved jobs; running jobs stay")
    jobs_clear.add_argument("--kind", choices=("all", "install", "launch"), default="all", help="Clear all finished jobs, only install jobs, or only launch jobs")
    jobs_clear.add_argument("--yes", "-y", action="store_true", help="Confirm removal of finished saved jobs")
    jobs_clear.add_argument("--json", action="store_true", help="Print JSON")
    jobs_clear.set_defaults(func=cmd_jobs)
    jobs_retry = jobs_sub.add_parser("retry", help="Retry a failed install job or a failed or canceled launch job")
    jobs_retry.add_argument("id", help="Job id from `macrunner jobs list`")
    jobs_retry.add_argument("--json", action="store_true", help="Print JSON")
    jobs_retry.set_defaults(func=cmd_jobs)
    jobs_cancel = jobs_sub.add_parser("cancel", help="Cancel a running install or launch job")
    jobs_cancel.add_argument("id", help="Job id from `macrunner jobs list`")
    jobs_cancel.add_argument("--yes", "-y", action="store_true", help="Confirm canceling the running job")
    jobs_cancel.add_argument("--json", action="store_true", help="Print JSON")
    jobs_cancel.set_defaults(func=cmd_jobs)

    completion = sub.add_parser("completion", help="Print a bash, zsh, or PowerShell completion script")
    completion.add_argument("shell", choices=("bash", "zsh", "powershell"), help="Shell to print the completion script for")
    completion.set_defaults(func=cmd_completion)

    runtime = sub.add_parser("runtime", help="Test or inspect the configured Mac runtime (uses the running server when it is up)", epilog=server_note)
    runtime_sub = runtime.add_subparsers(dest="runtime_command", required=True)
    runtime_test = runtime_sub.add_parser("test", help="Test the connection to the Mac or VM")
    runtime_test.set_defaults(func=cmd_runtime)
    runtime_status = runtime_sub.add_parser("status", help="Print runtime status as JSON")
    runtime_status.set_defaults(func=cmd_runtime)
    runtime_ssh_key = runtime_sub.add_parser("ssh-key", help="Create or show the SSH key MacRunner uses for the Mac")
    runtime_ssh_key.add_argument("--json", action="store_true", help="Print JSON")
    runtime_ssh_key.set_defaults(func=cmd_runtime)

    vm = sub.add_parser("vm", help="Control the managed QEMU macOS VM (uses the running server when it is up)", epilog=server_note)
    vm_sub = vm.add_subparsers(dest="vm_command", required=True)
    for name, help_text in (("start", "Start the VM"), ("status", "Show VM status"), ("command", "Show the QEMU command (OSK hidden)")):
        vm_sub.add_parser(name, help=help_text).set_defaults(func=cmd_vm)
    vm_stop = vm_sub.add_parser("stop", help="Shut down the VM cleanly, then force stop after a timeout")
    vm_stop.add_argument(
        "--timeout",
        type=_stop_timeout,
        default=None,
        metavar="SECONDS",
        help=f"Seconds to wait for a clean macOS shutdown before a forced stop (default: {DEFAULT_SHUTDOWN_TIMEOUT:g}, max: {MAX_SHUTDOWN_TIMEOUT:g})",
    )
    vm_stop.set_defaults(func=cmd_vm)
    vm_logs = vm_sub.add_parser("logs", help="Show recent VM log lines")
    vm_logs.add_argument("--lines", type=int, default=80)
    vm_logs.set_defaults(func=cmd_vm)
    vm_setup = vm_sub.add_parser("setup", help="Download and prepare QEMU, OpenCore, the macOS recovery image, disk, and OSK")
    vm_setup.add_argument("--macos", choices=("sonoma", "sequoia", "tahoe"), default=None, help="macOS version to download (default: macOS Sonoma, or the last version used)")
    vm_setup.add_argument("--disk-gb", type=int, default=None, help=f"Size of a new macOS disk in GB (default: {DEFAULT_DISK_GB}; an existing disk is kept)")
    vm_setup.add_argument("--force", action="store_true", help="Download tools and recovery image again; the existing macOS disk is kept")
    vm_setup.add_argument("--json", action="store_true", help="Print the final setup state as JSON")
    vm_setup.set_defaults(func=cmd_vm)
    vm_import = vm_sub.add_parser("import", help="Use existing VM files in place, without downloading")
    vm_import.add_argument("folder", help="MacRunner data folder (with vm/ and tools/qemu/) or VM folder with macOS.qcow2, OpenCore.img, BaseSystem.img, and QEMU/OVMF files")
    vm_import.add_argument("--macos", choices=("sonoma", "sequoia", "tahoe"), default=None, help="macOS version for the imported VM (default: recovery.json, saved setting, or Sonoma)")
    vm_import.add_argument("--json", action="store_true", help="Print the final setup state as JSON")
    vm_import.set_defaults(func=cmd_vm)
    vm_setup_status = vm_sub.add_parser("setup-status", help="Show the VM setup steps and readiness")
    vm_setup_status.add_argument("--json", action="store_true", help="Print JSON")
    vm_setup_status.set_defaults(func=cmd_vm)
    for name, help_text in (
        ("disk-info", "Show the managed macOS disk size and maintenance options"),
        ("disk-check", "Check the stopped macOS disk image for errors"),
        ("disk-compact", "Reclaim unused space in the stopped macOS disk image"),
    ):
        disk_cmd = vm_sub.add_parser(name, help=help_text)
        disk_cmd.add_argument("--json", action="store_true", help="Print JSON")
        disk_cmd.set_defaults(func=cmd_vm)
    disk_resize = vm_sub.add_parser("disk-resize", help="Grow the stopped macOS disk virtual size in GB")
    disk_resize.add_argument("size_gb", type=int, help="New disk size in GB (32 to 1024; grow only)")
    disk_resize.add_argument("--json", action="store_true", help="Print JSON")
    disk_resize.set_defaults(func=cmd_vm)
    vm_backup = vm_sub.add_parser("backup", help="Create, list, restore, or remove VM disk backups")
    backup_sub = vm_backup.add_subparsers(dest="backup_command", required=True)
    backup_list = backup_sub.add_parser("list", help="List VM disk backups")
    backup_list.add_argument("--json", action="store_true", help="Print JSON")
    backup_list.set_defaults(func=cmd_vm)
    backup_create = backup_sub.add_parser("create", help="Copy the stopped macOS disk to a new backup (Ctrl+C cancels)")
    backup_create.add_argument("--label", default=None, help="Backup name (default: current date and time)")
    backup_create.add_argument("--json", action="store_true", help="Print JSON")
    backup_create.set_defaults(func=cmd_vm)
    backup_restore = backup_sub.add_parser("restore", help="Replace the stopped macOS disk with a backup (Ctrl+C cancels)")
    backup_restore.add_argument("id", help="Backup ID from `macrunner vm backup list`")
    backup_restore.add_argument("--json", action="store_true", help="Print JSON")
    backup_restore.set_defaults(func=cmd_vm)
    backup_remove = backup_sub.add_parser("remove", help="Delete a saved VM disk backup")
    backup_remove.add_argument("id", help="Backup ID from `macrunner vm backup list`")
    backup_remove.add_argument("--json", action="store_true", help="Print JSON")
    backup_remove.set_defaults(func=cmd_vm)

    version = sub.add_parser("version", help="Print the MacRunner version")
    version.set_defaults(func=lambda _args: (print(__version__), 0)[1])

    return parser


def main(argv: list[str] | None = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    if not args_list:
        args_list = ["serve"]
    elif args_list[0] not in COMMANDS and args_list[0] not in ("-h", "--help", "--version"):
        # Allow `macrunner --port 3000` as a shortcut for serve.
        args_list = ["serve"] + args_list
    parser = build_parser()
    args = parser.parse_args(args_list)
    if not hasattr(args, "func"):
        parser.print_help()
        return 0
    try:
        return int(args.func(args) or 0)
    except AppError as exc:
        _print_error(exc.message)
        if exc.code == "pkg_only_dmg":
            _print_pkg_only_guide(getattr(exc, "data", None))
        log_id = getattr(exc, "log_id", "")
        if log_id:
            print(f"  Install log: {log_id}. Export with: macrunner logs --export {log_id} -o install.log", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("", file=sys.stderr)
        return 130
    except OSError as exc:
        _print_error(str(exc))
        return 1
