"""Windows sign-in startup entry for MacRunner."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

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

    def add(check_id: str, label: str, ok: bool, message: str) -> None:
        checks.append(
            {
                "id": check_id,
                "label": label,
                "ok": bool(ok),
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
        add("run_key", "Run key", False, read_error or "This check needs Windows.")
    elif read_error:
        add("run_key", "Run key", False, f"MacRunner could not read the Windows Run key: {read_error}")
    elif not isinstance(run_value, str) or not run_value.strip():
        add(
            "run_key",
            "Run key",
            False,
            "The MacRunner value is missing from the Windows Run key. Turn on the sign-in setting and save.",
        )
    elif not _same_command(run_value, expected):
        add(
            "run_key",
            "Run key",
            False,
            "The MacRunner value does not match this install folder. Turn the sign-in setting off and on, then save.",
        )
    else:
        add("run_key", "Run key", True, f"MacRunner is set to start from {root}.")

    install_ok = True
    if not root.is_dir():
        install_ok = False
        install_message = f"{root} does not exist."
    elif marker_error:
        install_ok = False
        install_message = marker_error
    else:
        marker_dir = str(marker.get("install_dir") or "").strip() if marker else ""
        if marker_dir and Path(marker_dir).expanduser().resolve() != root:
            install_ok = False
            install_message = f"The install marker points to another folder: {marker_dir}."
        else:
            missing = [name for name in REQUIRED_INSTALL_FILES if not (root / name).is_file()]
            if missing:
                install_ok = False
                install_message = f"{root} is missing MacRunner files: {', '.join(missing)}. Run install.cmd again."
            else:
                install_message = f"{root} has the MacRunner program files."
    add("install_folder", "Install folder", install_ok, install_message)

    runtime = config.get("runtime") if isinstance(config, dict) else None
    sign_in = bool(runtime.get("start_at_sign_in")) if isinstance(runtime, dict) else False
    tokens = str(run_value or "").split()
    if not supported:
        add("tray_start_flag", "Tray start flag", False, "This check needs Windows.")
    elif read_error:
        add(
            "tray_start_flag",
            "Tray start flag",
            False,
            "The Run key could not be read, so the tray start flag could not be checked.",
        )
    elif config_error:
        add(
            "tray_start_flag",
            "Tray start flag",
            False,
            f"MacRunner could not read its settings: {config_error}",
        )
    elif not sign_in:
        add(
            "tray_start_flag",
            "Tray start flag",
            False,
            "The sign-in setting is off. Turn on Start MacRunner at Windows sign-in and keep it in the tray, then save.",
        )
    elif not run_value:
        add(
            "tray_start_flag",
            "Tray start flag",
            False,
            "The Run key has no MacRunner command. Turn the sign-in setting off and on, then save.",
        )
    elif "--tray" not in tokens or "--no-browser" not in tokens:
        add(
            "tray_start_flag",
            "Tray start flag",
            False,
            "The Run key command does not use --tray --no-browser. Save the sign-in setting again.",
        )
    else:
        add(
            "tray_start_flag",
            "Tray start flag",
            True,
            "The sign-in setting is on and the Run command uses --tray --no-browser.",
        )
    return checks
