"""Windows sign-in startup entry for MacRunner."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from .util import AppError

RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_VALUE_NAME = "MacRunner"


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
