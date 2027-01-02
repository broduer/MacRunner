"""Windows sign-in startup entry for MacRunner."""

from __future__ import annotations

import copy
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Callable

from .util import AppError

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "MacRunner"
INSTALL_MARKER = ".macrunner-install"
REQUIRED_INSTALL_FILES = (
    "MacRunner.pyw",
    "bin/macrunner_cli.py",
    "bin/macrunner.cmd",
    "macrunner/__init__.py",
)


class WindowsRunRegistry:
    """Small wrapper around the current user's Windows Run key."""

    def supported(self) -> bool:
        return os.name == "nt"

    def read(self) -> str | None:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_QUERY_VALUE) as key:
                value, _kind = winreg.QueryValueEx(key, RUN_VALUE_NAME)
        except FileNotFoundError:
            return None
        except OSError as exc:
            if getattr(exc, "winerror", None) == 2:
                return None
            raise
        return value if isinstance(value, str) else None

    def write(self, command: str) -> None:
        import winreg

        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, RUN_VALUE_NAME, 0, winreg.REG_SZ, str(command))

    def delete(self) -> None:
        import winreg

        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.DeleteValue(key, RUN_VALUE_NAME)
        except FileNotFoundError:
            pass
        except OSError as exc:
            if getattr(exc, "winerror", None) != 2:
                raise


def default_registry() -> Any:
    return WindowsRunRegistry()


def _pythonw_executable(executable: str | Path | None = None) -> Path:
    exe = Path(executable) if executable is not None else Path(sys.executable)
    if exe.name.lower() == "python.exe":
        candidate = exe.with_name("pythonw.exe")
        if candidate.is_file():
            return candidate
    return exe


def build_tray_command(
    *,
    install_dir: str | Path | None = None,
    executable: str | Path | None = None,
) -> str:
    """Return the Run-key command that starts MacRunner hidden in the tray."""
    root = Path(install_dir) if install_dir is not None else Path(__file__).resolve().parent.parent
    pythonw = _pythonw_executable(executable)
    launcher = root / "MacRunner.pyw"
    helper = root / "bin" / "macrunner_cli.py"
    launcher_forwards_args = False
    if launcher.is_file():
        try:
            launcher_forwards_args = "sys.argv[1:]" in launcher.read_text(encoding="utf-8", errors="replace")
        except OSError:
            launcher_forwards_args = False
    if launcher_forwards_args:
        args = [str(pythonw), str(launcher), "serve", "--tray", "--no-browser"]
    elif helper.is_file():
        args = [str(pythonw), str(helper), "serve", "--tray", "--no-browser"]
    else:
        args = [str(pythonw), "-m", "macrunner", "serve", "--tray", "--no-browser"]
    return subprocess.list2cmdline(args)


def startup_status(registry: Any = None) -> dict[str, Any]:
    """Describe the Windows sign-in entry without changing it."""
    reg = registry if registry is not None else default_registry()
    expected = build_tray_command()
    result: dict[str, Any] = {
        "supported": bool(reg.supported()),
        "registered": False,
        "matches": False,
        "command": expected,
        "value_name": RUN_VALUE_NAME,
        "error": "",
    }
    if not result["supported"]:
        return result
    try:
        existing = reg.read()
    except Exception as exc:
        result["error"] = f"MacRunner could not read the Windows sign-in list: {exc}"
        return result
    if isinstance(existing, str) and existing:
        result["registered"] = True
        result["matches"] = existing == expected
    return result


def sync_start_at_sign_in(
    enabled: bool,
    *,
    registry: Any = None,
    strict: bool = True,
    command: str | None = None,
) -> dict[str, Any]:
    """Add or remove MacRunner in the current user's Run key."""
    reg = registry if registry is not None else default_registry()
    if not reg.supported():
        if enabled and strict:
            raise AppError(
                "Starting MacRunner at Windows sign-in is available on Windows only.",
                code="startup_unsupported",
                status=400,
            )
        return startup_status(reg)
    try:
        if enabled:
            reg.write(command or build_tray_command())
        else:
            reg.delete()
    except Exception as exc:
        if strict:
            raise AppError(
                f"MacRunner could not update the Windows sign-in list: {exc}",
                code="startup_failed",
                status=500,
            ) from None
        status = startup_status(reg)
        if not status.get("error"):
            status["error"] = f"MacRunner could not update the Windows sign-in list: {exc}"
        return status
    return startup_status(reg)


def resolve_install_dir(install_dir: str | Path | None = None) -> Path:
    """Return the MacRunner install folder for a Windows install check."""
    if install_dir is not None:
        return Path(install_dir).expanduser().resolve()
    root = Path(__file__).resolve().parent.parent
    try:
        marker = json.loads((root / INSTALL_MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        marker = None
    if isinstance(marker, dict) and isinstance(marker.get("install_dir"), str) and marker["install_dir"].strip():
        candidate = Path(marker["install_dir"]).expanduser().resolve()
        if candidate.is_dir():
            return candidate
    return root


def _read_install_marker(root: Path) -> tuple[dict[str, Any] | None, str]:
    path = root / INSTALL_MARKER
    if not path.is_file():
        return None, "The install marker is missing. Run install.cmd again."
    try:
        marker = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        return None, f"MacRunner could not read the install marker: {exc}"
    except ValueError:
        return None, "The install marker is not valid. Run install.cmd again."
    if not isinstance(marker, dict):
        return None, "The install marker is not valid. Run install.cmd again."
    return marker, ""


def _same_command(left: str, right: str) -> bool:
    return " ".join(left.split()).casefold() == " ".join(right.split()).casefold()


def verify_windows_install(
    *,
    registry: Any = None,
    install_dir: str | Path | None = None,
    config: dict[str, Any] | None = None,
    config_error: str = "",
) -> list[dict[str, Any]]:
    """Check the Run key, install folder, and tray start flag without changing them."""
    reg = registry if registry is not None else default_registry()
    root = resolve_install_dir(install_dir)
    marker, marker_error = _read_install_marker(root)
    checks: list[dict[str, Any]] = []

    def add(check_id: str, label: str, ok: bool, message: str, code: str) -> None:
        checks.append(
            {
                "id": check_id,
                "label": label,
                "ok": bool(ok),
                "status": "pass" if ok else "fail",
                "code": code,
                "message": message,
                "line": f"{'PASS' if ok else 'FAIL'} {label}: {message}",
            }
        )

    supported = False
    try:
        supported = bool(reg.supported())
    except Exception as exc:
        supported = False
        read_error = str(exc)
    else:
        read_error = ""
    run_value: str | None = None
    if not supported:
        if not read_error:
            read_error = "This check needs Windows."
    else:
        try:
            run_value = reg.read()
        except Exception as exc:
            read_error = str(exc)
    expected = build_tray_command(
        install_dir=root,
        executable=(marker.get("python_exe") if marker else None) or None,
    )
    if not supported:
        add("run_key", "Run key", False, read_error or "This check needs Windows.", "unsupported")
    elif read_error:
        add(
            "run_key",
            "Run key",
            False,
            f"MacRunner could not read the Windows Run key: {read_error}",
            "read_error",
        )
    elif not isinstance(run_value, str) or not run_value.strip():
        add(
            "run_key",
            "Run key",
            False,
            "The MacRunner value is missing from the Windows Run key. Turn on the sign-in setting and save.",
            "missing",
        )
    elif not _same_command(run_value, expected):
        add(
            "run_key",
            "Run key",
            False,
            "The MacRunner value does not match this install folder. Turn the sign-in setting off and on, then save.",
            "stale",
        )
    else:
        add("run_key", "Run key", True, f"MacRunner is set to start from {root}.", "ok")

    install_ok = True
    if not root.is_dir():
        install_ok = False
        install_message = f"{root} does not exist."
        install_code = "missing_dir"
    elif marker_error:
        install_ok = False
        install_message = marker_error
        install_code = "bad_marker"
    else:
        marker_dir = str(marker.get("install_dir") or "").strip() if marker else ""
        if marker_dir and Path(marker_dir).expanduser().resolve() != root:
            install_ok = False
            install_message = f"The install marker points to another folder: {marker_dir}."
            install_code = "marker_mismatch"
        else:
            missing = [name for name in REQUIRED_INSTALL_FILES if not (root / name).is_file()]
            if missing:
                install_ok = False
                install_message = f"{root} is missing MacRunner files: {', '.join(missing)}. Run install.cmd again."
                install_code = "missing_files"
            else:
                install_message = f"{root} has the MacRunner program files."
                install_code = "ok"
    add("install_folder", "Install folder", install_ok, install_message, install_code)

    runtime = config.get("runtime") if isinstance(config, dict) else None
    sign_in = bool(runtime.get("start_at_sign_in")) if isinstance(runtime, dict) else False
    tokens = str(run_value or "").split()
    if not supported:
        add("tray_start_flag", "Tray start flag", False, "This check needs Windows.", "unsupported")
    elif read_error:
        add(
            "tray_start_flag",
            "Tray start flag",
            False,
            "The Run key could not be read, so the tray start flag could not be checked.",
            "read_error",
        )
    elif config_error:
        add(
            "tray_start_flag",
            "Tray start flag",
            False,
            f"MacRunner could not read its settings: {config_error}",
            "config_error",
        )
    elif not sign_in:
        add(
            "tray_start_flag",
            "Tray start flag",
            False,
            "The sign-in setting is off. Turn on Start MacRunner at Windows sign-in and keep it in the tray, then save.",
            "sign_in_off",
        )
    elif not run_value:
        add(
            "tray_start_flag",
            "Tray start flag",
            False,
            "The Run key has no MacRunner command. Turn the sign-in setting off and on, then save.",
            "missing_command",
        )
    elif "--tray" not in tokens or "--no-browser" not in tokens:
        add(
            "tray_start_flag",
            "Tray start flag",
            False,
            "The Run key command does not use --tray --no-browser. Save the sign-in setting again.",
            "missing_flags",
        )
    else:
        add(
            "tray_start_flag",
            "Tray start flag",
            True,
            "The sign-in setting is on and the Run command uses --tray --no-browser.",
            "ok",
        )
    return checks


def fix_windows_install(
    *,
    registry: Any = None,
    install_dir: str | Path | None = None,
    config: dict[str, Any] | None = None,
    config_error: str = "",
    set_sign_in: Callable[[bool], None] | None = None,
) -> dict[str, Any]:
    """Repair a stale Run key or tray start flag. Make no changes when another check fails."""
    reg = registry if registry is not None else default_registry()
    root = resolve_install_dir(install_dir)
    initial = verify_windows_install(
        registry=reg,
        install_dir=root,
        config=config,
        config_error=config_error,
    )
    changes: list[dict[str, str]] = []
    error = ""
    failed = [check for check in initial if not check["ok"]]
    blocking = [
        check
        for check in failed
        if check["id"] == "install_folder"
        or check.get("code") in {"unsupported", "read_error", "config_error"}
    ]
    run_failure = next((check for check in failed if check["id"] == "run_key"), None)
    sign_in_failure = next(
        (check for check in failed if check["id"] == "tray_start_flag" and check.get("code") == "sign_in_off"),
        None,
    )
    rollback_fn: Callable[[], None] | None = None
    if failed and not blocking:
        if sign_in_failure is not None and set_sign_in is None:
            error = "MacRunner could not change the sign-in setting in this context."
        else:
            marker, _marker_error = _read_install_marker(root)
            expected = build_tray_command(
                install_dir=root,
                executable=(marker.get("python_exe") if marker else None) or None,
            )
            previous_run: str | None = None
            if run_failure is not None:
                try:
                    previous_run = reg.read()
                except Exception:
                    previous_run = None
            config_changed = False
            registry_changed = False

            def rollback() -> None:
                nonlocal config_changed, registry_changed
                if registry_changed:
                    try:
                        if previous_run is None:
                            reg.delete()
                        else:
                            reg.write(previous_run)
                    except Exception:
                        pass
                    registry_changed = False
                if config_changed and set_sign_in is not None:
                    try:
                        set_sign_in(False)
                    except Exception:
                        pass
                    config_changed = False

            rollback_fn = rollback
            try:
                if sign_in_failure is not None and set_sign_in is not None:
                    set_sign_in(True)
                    config_changed = True
                    changes.append(
                        {
                            "id": "tray_start_flag",
                            "label": "Tray start flag",
                            "message": "Turned on Start MacRunner at Windows sign-in.",
                        }
                    )
                if run_failure is not None:
                    reg.write(expected)
                    registry_changed = True
                    changes.append(
                        {
                            "id": "run_key",
                            "label": "Run key",
                            "message": f"Set the MacRunner Run key command to start from {root}.",
                        }
                    )
            except Exception as exc:
                rollback()
                changes = []
                error = str(exc) or "MacRunner could not apply the fix."

    final = initial
    if changes:
        verify_config = copy.deepcopy(config) if isinstance(config, dict) else {}
        if any(change["id"] == "tray_start_flag" for change in changes):
            runtime_cfg = verify_config.get("runtime")
            if not isinstance(runtime_cfg, dict):
                runtime_cfg = {}
                verify_config["runtime"] = runtime_cfg
            runtime_cfg["start_at_sign_in"] = True
        final = verify_windows_install(
            registry=reg,
            install_dir=root,
            config=verify_config,
            config_error=config_error,
        )
        if not all(check["ok"] for check in final):
            if rollback_fn is not None:
                rollback_fn()
            changes = []
            error = "MacRunner could not make every check pass."
            final = verify_windows_install(
                registry=reg,
                install_dir=root,
                config=config,
                config_error=config_error,
            )
    return {
        "ok": all(check["ok"] for check in final),
        "install_dir": str(root),
        "checks": final,
        "changes": changes,
        "changed": bool(changes),
        "error": error,
    }
