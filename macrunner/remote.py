"""Run scripts and move files on a Mac through OpenSSH."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .archive import make_app_archive, validate_bundle_basename
from .clipboard import validate_clipboard_result, validate_clipboard_text
from .library import Library
from .util import HOST_RE, SSH_USER_RE, AppError, RemoteError, is_valid_app_id, safe_relative_path, sanitize_upload_filename, shell_quote, truncate

PROBE_MARKER = "MACRUNNER_PROBE_V1"
PS_MARKER = "MACRUNNER_PS_V1"
INSTALLED_MARKER = "MACRUNNER_INSTALLED"
REMOTE_REL_RE = re.compile(r"^\.macrunner/[A-Za-z0-9._/-]{1,120}$")
FINGERPRINT_RE = re.compile(r"^[a-f0-9]{64}$")
RUNNING_RE = re.compile(r"Applications/MacRunner/([a-f0-9]{12})/")
MAX_REMOTE_ERROR = 700
APP_LIST_MARKER = "MACRUNNER_APPS_V1"
APP_LIST_END = "MACRUNNER_APPS_END"
MAX_MAC_APPS = 300
_WINDOWS_RESERVED_APP_RE = re.compile(r"^(con|prn|aux|nul|com[1-9]|lpt[1-9])(\..*)?$", re.IGNORECASE)


def _emit_install_progress(
    progress: Callable[[dict[str, Any]], None] | None,
    phase: str,
    message: str,
    **fields: Any,
) -> None:
    if progress is None:
        return
    event: dict[str, Any] = {"phase": phase, "message": message}
    event.update(fields)
    try:
        progress(event)
    except Exception:
        pass


@dataclass
class CommandResult:
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0


def find_ssh_tool(name: str) -> str | None:
    env_key = "MACRUNNER_" + name.upper()
    override = os.environ.get(env_key)
    if override and Path(override).is_file():
        return override
    found = shutil.which(name)
    if found:
        return found
    if os.name == "nt":
        system_root = os.environ.get("SystemRoot", r"C:\Windows")
        candidate = Path(system_root) / "System32" / "OpenSSH" / f"{name}.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def _creation_flags() -> int:
    if os.name == "nt":
        return getattr(subprocess, "CREATE_NO_WINDOW", 0)
    return 0


def friendly_ssh_error(stderr: str, host: str, port: int) -> str:
    raw = (stderr or "").strip()
    lowered = raw.lower()
    if "permission denied" in lowered:
        return (
            "SSH login was rejected. Check the user name and add your public key to the Mac's "
            "~/.ssh/authorized_keys file."
        )
    if "connection refused" in lowered:
        return (
            f"SSH connection refused on {host}:{port}. Make sure the Mac is on, Remote Login is enabled, "
            "and the SSH port is correct."
        )
    if "timed out" in lowered or "operation timed out" in lowered:
        return f"SSH connection to {host}:{port} timed out. Check the Mac's address, network, and firewall."
    if "host key verification failed" in lowered or "remote host identification has changed" in lowered:
        return f"The SSH host key for {host} changed. Remove the old key with `ssh-keygen -R {host}` and try again."
    if "no route to host" in lowered:
        return f"No network route to {host}. Check that the Mac is on the same network or VPN."
    if "could not resolve hostname" in lowered or "name or service not known" in lowered:
        return f"The Mac address “{host}” could not be resolved. Check the hostname or IP address."
    if "network is unreachable" in lowered:
        return f"The network to {host} is unreachable. Check this PC's connection."
    if raw:
        return truncate(raw, MAX_REMOTE_ERROR)
    return f"SSH could not connect to {host}:{port}."


def parse_remote_error(result: CommandResult) -> str:
    combined = (result.stderr or "") + "\n" + (result.stdout or "")
    for line in combined.splitlines():
        if "MACRUNNER_ERROR:" in line:
            message = line.split("MACRUNNER_ERROR:", 1)[1].strip()
            if message:
                return message
    snippets = [line.strip() for line in (result.stderr or "").splitlines() if line.strip()]
    if snippets:
        return truncate(" ".join(snippets[-4:]), MAX_REMOTE_ERROR)
    return "The command on the Mac failed."


def _valid_mac_app_name(name: str) -> bool:
    if not name or len(name) > 200 or not name.lower().endswith(".app"):
        return False
    if name[0] in " .-" or name[-1] in " .":
        return False
    if _WINDOWS_RESERVED_APP_RE.match(name):
        return False
    for ch in name:
        if ord(ch) < 32 or ord(ch) == 127 or ch in '/\\:*?"<>|':
            return False
    return True


def validate_mac_app_path(remote_path: str) -> tuple[str, str]:
    """Return (canonical path, bundle name) for an app inside Applications on the Mac."""
    if not isinstance(remote_path, str):
        raise RemoteError("Choose an app from Applications on the Mac.", code="invalid_app_path", status=400)
    raw = remote_path.strip()
    if not raw or len(raw) > 260 or "\\" in raw or any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        raise RemoteError("Choose an app from Applications on the Mac.", code="invalid_app_path", status=400)
    if raw.endswith("/"):
        raw = raw[:-1]
    if raw.startswith("/Applications/"):
        name = raw[len("/Applications/") :]
        canonical = f"/Applications/{name}"
    elif raw.startswith("~/Applications/"):
        name = raw[len("~/Applications/") :]
        canonical = f"~/Applications/{name}"
    else:
        raise RemoteError("Choose an app from /Applications or ~/Applications on the Mac.", code="invalid_app_path", status=400)
    if not _valid_mac_app_name(name):
        raise RemoteError("Choose an app from /Applications or ~/Applications on the Mac.", code="invalid_app_path", status=400)
    return canonical, name


def _iso_utc(timestamp: int) -> str:
    if timestamp <= 0:
        return ""
    return datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _remote_path_expression(remote_path: str) -> str:
    """Return a quoted shell expression for a path in the Mac user's home."""
    if not isinstance(remote_path, str):
        raise RemoteError("Enter a file path on the Mac.")
    value = remote_path.strip()
    if not value:
        raise RemoteError("Enter a file path on the Mac.")
    if len(value) > 1024 or any(ch in value for ch in ("\x00", "\r", "\n")):
        raise RemoteError("The file path on the Mac is not valid.")
    if value == "~" or value == "~/":
        raise RemoteError("Enter a file path, not only the home folder.")
    if value.startswith("~/"):
        rest = value[2:].lstrip("/")
        if not rest:
            raise RemoteError("Enter a file path, not only the home folder.")
        return f'"$HOME"/{shell_quote(rest)}'
    if value.startswith("/"):
        return shell_quote(value)
    return f'"$HOME"/{shell_quote(value)}'


def _transfer_folder(folder: str | None) -> str:
    raw = str(folder or "").strip().replace("\\", "/") or "MacRunner"
    try:
        safe = safe_relative_path(raw)
    except AppError as exc:
        raise RemoteError("The destination folder must be a relative folder inside the Mac user's home, such as MacRunner or Downloads.") from None
    text = safe.as_posix()
    if len(text) > 240:
        raise RemoteError("The destination folder path is too long.")
    return text


def _validate_bundle_component(name: str, label: str) -> None:
    if (
        not isinstance(name, str)
        or not name
        or "/" in name
        or "\\" in name
        or "\x00" in name
        or name in (".", "..")
        or any(ord(ch) < 32 for ch in name)
        or len(name) > 200
    ):
        raise RemoteError(f"The app has an invalid {label}. Reinstall it to fix the bundle.")


class MacHost:
    def __init__(self, *, host: str, port: int, user: str, key_path: str, tmp_dir: Path):
        self.host = (host or "").strip()
        self.port = int(port)
        self.user = (user or "").strip()
        self.key_path = (key_path or "").strip()
        self.tmp_dir = Path(tmp_dir)
        self.ssh_path = find_ssh_tool("ssh")
        self.scp_path = find_ssh_tool("scp")

    def validate(self, *, need_upload: bool = False) -> None:
        if not self.host or not HOST_RE.fullmatch(self.host):
            raise RemoteError("Set a valid Mac host name or IP address in Runtime settings.")
        if not self.user or not SSH_USER_RE.fullmatch(self.user):
            raise RemoteError("Set a valid SSH user name in Runtime settings.")
        if not (1 <= self.port <= 65535):
            raise RemoteError("The SSH port must be between 1 and 65535.")
        if not self.ssh_path:
            raise RemoteError(
                "The OpenSSH client (ssh) was not found. Install the Windows OpenSSH Client optional feature, then try again."
            )
        if need_upload and not self.scp_path:
            raise RemoteError(
                "The OpenSSH file copy tool (scp) was not found. Install the Windows OpenSSH Client optional feature, then try again."
            )
        if self.key_path:
            key = Path(self.key_path).expanduser()
            if not key.is_file():
                raise RemoteError(f"SSH key file not found: {key}")

    @property
    def destination(self) -> str:
        return f"{self.user}@{self.host}"

    def _common_opts(self) -> list[str]:
        opts = [
            "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=8",
            "-o", "ServerAliveInterval=15",
            "-o", "ServerAliveCountMax=2",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", "LogLevel=ERROR",
        ]
        if self.key_path:
            opts.extend(["-i", str(Path(self.key_path).expanduser())])
        return opts

    @staticmethod
    def _stop_process(proc: Any) -> None:
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:
            pass

    def _run_ssh(
        self,
        script: str,
        timeout: int = 120,
        cancel_event: Any = None,
    ) -> tuple[int, bytes, bytes]:
        self.validate()
        args = [self.ssh_path or "ssh", "-T", "-p", str(self.port), *self._common_opts(), self.destination, "sh -s"]
        if cancel_event is None:
            try:
                proc = subprocess.run(
                    args,
                    input=script.encode("utf-8"),
                    capture_output=True,
                    timeout=timeout,
                    creationflags=_creation_flags(),
                )
            except subprocess.TimeoutExpired:
                return 124, b"", b"The command on the Mac timed out."
            except OSError as exc:
                raise RemoteError(f"Could not start SSH: {exc}") from None
            return proc.returncode, proc.stdout, proc.stderr
        if cancel_event.is_set():
            return 499, b"", b""
        try:
            proc = subprocess.Popen(
                args,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                creationflags=_creation_flags(),
            )
        except OSError as exc:
            raise RemoteError(f"Could not start SSH: {exc}") from None
        done = threading.Event()
        result: dict[str, Any] = {}

        def communicate() -> None:
            try:
                result["value"] = proc.communicate(input=script.encode("utf-8"))
            except Exception as exc:  # noqa: BLE001 - keep the wait error for the caller
                result["error"] = exc
            finally:
                done.set()

        threading.Thread(target=communicate, name="macrunner-ssh-run", daemon=True).start()
        deadline = time.monotonic() + timeout if timeout and timeout > 0 else None
        while not done.is_set():
            if cancel_event.is_set():
                self._stop_process(proc)
                done.wait(5)
                return 499, b"", b""
            if deadline is not None and time.monotonic() >= deadline:
                self._stop_process(proc)
                done.wait(5)
                return 124, b"", b"The command on the Mac timed out."
            done.wait(0.05)
        if result.get("error") is not None:
            return 1, b"", str(result["error"]).encode("utf-8", "replace")
        stdout, stderr = result.get("value", (b"", b""))
        return proc.returncode, stdout, stderr

    def run(self, script: str, timeout: int = 120, cancel_event: Any = None) -> CommandResult:
        code, stdout, stderr = self._run_ssh(script, timeout, cancel_event=cancel_event)
        return CommandResult(
            code,
            stdout.decode("utf-8", "replace"),
            stderr.decode("utf-8", "replace"),
        )

    def copy_to_clipboard(self, text: str) -> None:
        """Put plain text on the Mac clipboard with pbcopy."""
        text = validate_clipboard_text(text)
        script = (
            "command -v pbcopy >/dev/null 2>&1 || "
            "{ echo 'MACRUNNER_ERROR:pbcopy is not available on the Mac.' >&2; exit 127; }\n"
            f"printf '%s' {shell_quote(text)} | pbcopy\n"
        )
        result = self.run(script, timeout=20)
        if result.returncode != 0:
            combined = f"{result.stderr or ''}\n{result.stdout or ''}"
            if "MACRUNNER_ERROR:" in combined:
                raise RemoteError(parse_remote_error(result))
            raw = (result.stderr or result.stdout or "").strip()
            if raw:
                raise RemoteError(friendly_ssh_error(raw, self.host, self.port))
            raise RemoteError("The Mac did not accept the clipboard text. Check that pbcopy works in Terminal on the Mac.")

    def read_clipboard(self) -> str:
        """Read plain text from the Mac clipboard with pbpaste."""
        script = (
            "command -v pbpaste >/dev/null 2>&1 || "
            "{ echo 'MACRUNNER_ERROR:pbpaste is not available on the Mac.' >&2; exit 127; }\n"
            "pbpaste\n"
        )
        code, stdout, stderr = self._run_ssh(script, timeout=20)
        if code != 0:
            result = CommandResult(code, stdout.decode("utf-8", "replace"), stderr.decode("utf-8", "replace"))
            combined = f"{result.stderr}\n{result.stdout}"
            if "MACRUNNER_ERROR:" in combined:
                raise RemoteError(parse_remote_error(result))
            if code == 124:
                raise RemoteError("The Mac did not return the clipboard text in time. Check that pbpaste works in Terminal on the Mac.")
            raw = (result.stderr or result.stdout or "").strip()
            if raw:
                raise RemoteError(friendly_ssh_error(raw, self.host, self.port))
            raise RemoteError("The Mac did not return the clipboard text. Check that pbpaste works in Terminal on the Mac.")
        try:
            text = stdout.decode("utf-8")
        except UnicodeDecodeError:
            raise ValueError("The clipboard text has invalid characters. Remove them and try again.") from None
        return validate_clipboard_result(text)

    def upload(
        self,
        local_path: Path,
        remote_relative: str,
        timeout: int = 1800,
        progress: Callable[[int, int], None] | None = None,
        cancel_event: Any = None,
    ) -> None:
        def check_cancel() -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise RemoteError("The file transfer was canceled.", code="transfer_canceled", status=409)

        self.validate(need_upload=True)
        if not REMOTE_REL_RE.fullmatch(remote_relative) or ".." in remote_relative:
            raise RemoteError("The remote upload path is not valid.")
        local_path = Path(local_path)
        if not local_path.is_file():
            raise RemoteError(f"The file to upload is missing: {local_path}")
        if not self.ssh_path:
            raise RemoteError(
                "The OpenSSH client (ssh) was not found. Install the Windows OpenSSH Client optional feature, then try again."
            )
        quoted_rel = shell_quote(remote_relative)
        remote_command = f'TARGET="$HOME"/{quoted_rel}; mkdir -p "$(dirname "$TARGET")" && cat > "$TARGET"'
        args = [
            self.ssh_path,
            "-T",
            "-p", str(self.port),
            *self._common_opts(),
            self.destination,
            remote_command,
        ]
        total = local_path.stat().st_size

        def report(done: int) -> None:
            if progress is None:
                return
            try:
                progress(max(0, min(done, total)), total)
            except Exception:
                pass

        def stop_process() -> None:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                proc.wait(timeout=5)
            except Exception:
                pass

        check_cancel()
        report(0)
        try:
            proc = subprocess.Popen(
                args,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=_creation_flags(),
            )
        except OSError as exc:
            raise RemoteError(f"Could not start SSH: {exc}") from None

        deadline = time.monotonic() + timeout if timeout and timeout > 0 else None
        sent = 0
        timed_out = False
        try:
            assert proc.stdin is not None
            with local_path.open("rb") as handle:
                while True:
                    check_cancel()
                    if deadline is not None and time.monotonic() > deadline:
                        timed_out = True
                        break
                    chunk = handle.read(256 * 1024)
                    if not chunk:
                        break
                    try:
                        proc.stdin.write(chunk)
                        proc.stdin.flush()
                    except (BrokenPipeError, OSError):
                        break
                    sent += len(chunk)
                    report(sent)
            try:
                proc.stdin.close()
            except OSError:
                pass
            if timed_out:
                stop_process()
                raise RemoteError("Uploading the app to the Mac timed out.")
            finished = threading.Event()
            wait_result: dict[str, Any] = {}

            def wait_for_exit() -> None:
                try:
                    proc.wait()
                except subprocess.TimeoutExpired:
                    wait_result["timeout"] = True
                except Exception as exc:  # noqa: BLE001 - keep the wait error for the caller
                    wait_result["error"] = exc
                finally:
                    finished.set()

            threading.Thread(target=wait_for_exit, name="macrunner-upload-wait", daemon=True).start()
            while not finished.is_set():
                check_cancel()
                if deadline is not None and time.monotonic() >= deadline:
                    stop_process()
                    raise RemoteError("Uploading the app to the Mac timed out.")
                finished.wait(0.1)
            if wait_result.get("timeout"):
                stop_process()
                raise RemoteError("Uploading the app to the Mac timed out.")
            if wait_result.get("error") is not None:
                raise wait_result["error"]
            stderr = proc.stderr.read().decode("utf-8", "replace") if proc.stderr is not None else ""
            if proc.returncode != 0:
                raise RemoteError(friendly_ssh_error(stderr, self.host, self.port))
        except RemoteError as exc:
            if exc.code == "transfer_canceled":
                stop_process()
            raise
        except OSError as exc:
            stop_process()
            raise RemoteError(f"Could not upload the app to the Mac: {exc}") from None
        finally:
            for stream in (proc.stdin, proc.stderr):
                try:
                    if stream is not None and not stream.closed:
                        stream.close()
                except Exception:
                    pass

    def probe(self) -> dict[str, Any]:
        base: dict[str, Any] = {
            "online": False,
            "macos_version": "",
            "arch": "",
            "hostname": "",
            "home": "",
            "running_ids": [],
            "error": "",
        }
        try:
            self.validate()
        except RemoteError as exc:
            base["error"] = exc.message
            return base
        script = f"""set -e
[ "$(uname -s 2>/dev/null)" = "Darwin" ] || {{ echo "{PROBE_MARKER}"; echo "NOT_MACOS"; exit 20; }}
echo "{PROBE_MARKER}"
sw_vers -productVersion 2>/dev/null || echo ""
uname -m 2>/dev/null || echo ""
hostname 2>/dev/null || echo ""
printf '%s\\n' "$HOME"
echo "{PS_MARKER}"
ps -axo pid=,command= 2>/dev/null || true
"""
        result = self.run(script, timeout=20)
        if result.returncode != 0:
            if "NOT_MACOS" in result.stdout:
                base["error"] = "The SSH target is not a Mac (uname did not report Darwin)."
            else:
                base["error"] = friendly_ssh_error(result.stderr, self.host, self.port)
            return base
        stdout = result.stdout.replace("\r\n", "\n")
        if PROBE_MARKER not in stdout:
            base["error"] = "SSH connected, but the probe did not return a response. Check that the remote shell can run `sh`."
            return base
        tail = stdout.split(PROBE_MARKER, 1)[1].lstrip("\n")
        lines = tail.split("\n")
        if lines and lines[0].strip() == "NOT_MACOS":
            base["error"] = "The SSH target is not a Mac (uname did not report Darwin)."
            return base
        version = lines[0].strip() if len(lines) > 0 else ""
        arch = lines[1].strip() if len(lines) > 1 else ""
        hostname = lines[2].strip() if len(lines) > 2 else ""
        home = lines[3].strip() if len(lines) > 3 else ""
        running: set[str] = set()
        if PS_MARKER in tail:
            ps_text = tail.split(PS_MARKER, 1)[1]
            for match in RUNNING_RE.finditer(ps_text):
                running.add(match.group(1))
        base.update(
            {
                "online": True,
                "macos_version": version,
                "arch": arch,
                "hostname": hostname,
                "home": home,
                "running_ids": sorted(running),
                "error": "",
            }
        )
        return base

    # ---- app lifecycle -------------------------------------------------

    def _validated_app(self, app: dict[str, Any]) -> tuple[str, str, str, str]:
        app_id = str(app.get("id") or "")
        if not is_valid_app_id(app_id):
            raise RemoteError("The app id is not valid.")
        try:
            bundle_name = validate_bundle_basename(str(app.get("bundle_name") or ""))
        except AppError as exc:
            raise RemoteError(exc.message) from None
        executable = str(app.get("executable") or "")
        if executable:
            _validate_bundle_component(executable, "main executable name")
        fingerprint = str(app.get("fingerprint") or "")
        if not FINGERPRINT_RE.fullmatch(fingerprint):
            raise RemoteError("The app fingerprint is invalid. Reinstall the app.")
        return app_id, bundle_name, executable, fingerprint

    @staticmethod
    def _marker_script(app_id: str, bundle_name: str | None = None) -> str:
        lines = [
            "set -eu",
            f'APP_DIR="$HOME/Applications/MacRunner/{app_id}"',
            'mkdir -p "$HOME/.macrunner/incoming" "$APP_DIR"',
        ]
        if bundle_name is not None:
            lines.append(f"APP=\"$APP_DIR/\"{shell_quote(bundle_name)}")
        return "\n".join(lines) + "\n"

    def ensure_installed(
        self,
        app: dict[str, Any],
        library: Library,
        progress: Callable[[dict[str, Any]], None] | None = None,
    ) -> bool:
        """Make sure the app is on the Mac. Return True if it was uploaded now."""
        app_id, bundle_name, executable, fingerprint = self._validated_app(app)
        app_name = str(app.get("name") or bundle_name or "the app")
        _emit_install_progress(progress, "checking", f"Checking {app_name} on the Mac…")
        check_script = self._marker_script(app_id) + f'cat "$HOME/.macrunner/installed/{app_id}.fingerprint" 2>/dev/null || true\n'
        check = self.run(check_script, timeout=60)
        if not check.ok:
            raise RemoteError(friendly_ssh_error(check.stderr, self.host, self.port))
        if check.stdout.strip() == fingerprint:
            return False

        has_dmg = bool(app.get("source_file"))
        if has_dmg:
            local_source = library.source_path(app)
            if local_source is None:
                raise RemoteError("The original DMG is missing from the MacRunner library. Reinstall the app.")
            remote_rel = f".macrunner/incoming/{app_id}.dmg"
            size = local_source.stat().st_size if local_source.is_file() else 0
            message = f"Copying {app_name} to the Mac…"
            _emit_install_progress(progress, "copying", message, bytes_done=0, bytes_total=size)
            self.upload(
                local_source,
                remote_rel,
                progress=lambda done, total: _emit_install_progress(
                    progress, "copying", message, bytes_done=done, bytes_total=total
                ),
            )
            _emit_install_progress(progress, "installing", f"Installing {app_name} on the Mac…")
            quoted_bundle = shell_quote(bundle_name)
            quoted_fp = shell_quote(fingerprint)
            script = f"""set -eu
APP_DIR="$HOME/Applications/MacRunner/{app_id}"
APP="$APP_DIR/"{quoted_bundle}
DEST="$APP"
DMG="$HOME/.macrunner/incoming/{app_id}.dmg"
MOUNT=""
cleanup() {{
  if [ -n "$MOUNT" ]; then hdiutil detach "$MOUNT" -quiet -force >/dev/null 2>&1 || true; rmdir "$MOUNT" 2>/dev/null || true; fi
  rm -f "$DMG"
}}
trap cleanup EXIT
mkdir -p "$APP_DIR" "$HOME/.macrunner/installed"
MOUNT=$(mktemp -d "${{TMPDIR:-/tmp}}/macrunner-dmg.XXXXXX")
hdiutil attach -nobrowse -readonly -noautoopen -acceptlicense -mountpoint "$MOUNT" "$DMG" >/dev/null
SRC=$(find "$MOUNT" -maxdepth 4 -type d -iname {quoted_bundle} -print 2>/dev/null | head -n 1 || true)
if [ -z "$SRC" ]; then
  SRC=$(find "$MOUNT" -maxdepth 4 -type d -iname '*.app' -not -path '*/__MACOSX/*' -print 2>/dev/null | head -n 1 || true)
fi
if [ -z "$SRC" ]; then echo "MACRUNNER_ERROR:No .app bundle was found in the DMG." >&2; exit 12; fi
rm -rf "$DEST"
ditto "$SRC" "$DEST"
xattr -dr com.apple.quarantine "$DEST" 2>/dev/null || true
printf '%s' {quoted_fp} > "$HOME/.macrunner/installed/{app_id}.fingerprint"
echo "{INSTALLED_MARKER}"
"""
            result = self.run(script, timeout=600)
        else:
            local_bundle = library.bundle_path(app)
            if local_bundle is None:
                raise RemoteError("The app files are missing from the MacRunner library. Reinstall the app.")
            tar_path = self.tmp_dir / f"upload-{app_id}-{uuid.uuid4().hex[:8]}.tar.gz"
            _emit_install_progress(progress, "packing", f"Packing {app_name} for copy…")
            try:
                make_app_archive(local_bundle, bundle_name, tar_path)
                remote_rel = f".macrunner/incoming/{app_id}.tar.gz"
                size = tar_path.stat().st_size if tar_path.is_file() else 0
                message = f"Copying {app_name} to the Mac…"
                _emit_install_progress(progress, "copying", message, bytes_done=0, bytes_total=size)
                self.upload(
                    tar_path,
                    remote_rel,
                    progress=lambda done, total: _emit_install_progress(
                        progress, "copying", message, bytes_done=done, bytes_total=total
                    ),
                )
                _emit_install_progress(progress, "installing", f"Installing {app_name} on the Mac…")
            finally:
                try:
                    tar_path.unlink(missing_ok=True)
                except OSError:
                    pass
            quoted_bundle = shell_quote(bundle_name)
            quoted_fp = shell_quote(fingerprint)
            exe_line = ""
            if executable:
                exe_line = f'EXE="$DEST/Contents/MacOS/"{shell_quote(executable)}\n[ -f "$EXE" ] && chmod 755 "$EXE" || true\n'
            script = f"""set -eu
APP_DIR="$HOME/Applications/MacRunner/{app_id}"
APP="$APP_DIR/"{quoted_bundle}
DEST="$APP"
STAGE="$HOME/.macrunner/staging/{app_id}"
ARCHIVE="$HOME/.macrunner/incoming/{app_id}.tar.gz"
cleanup() {{ rm -rf "$STAGE"; rm -f "$ARCHIVE"; }}
trap cleanup EXIT
mkdir -p "$APP_DIR" "$HOME/.macrunner/installed" "$STAGE"
tar -xzf "$ARCHIVE" -C "$STAGE"
SRC="$STAGE/"{quoted_bundle}
if [ ! -d "$SRC" ]; then echo "MACRUNNER_ERROR:The uploaded app archive did not contain the expected bundle." >&2; exit 12; fi
rm -rf "$DEST"
ditto "$SRC" "$DEST"
{exe_line}xattr -dr com.apple.quarantine "$DEST" 2>/dev/null || true
printf '%s' {quoted_fp} > "$HOME/.macrunner/installed/{app_id}.fingerprint"
echo "{INSTALLED_MARKER}"
"""
            result = self.run(script, timeout=600)

        if not result.ok:
            raise RemoteError(parse_remote_error(result))
        return True

    def launch(self, app: dict[str, Any]) -> None:
        app_id, bundle_name, _executable, _fingerprint = self._validated_app(app)
        quoted_bundle = shell_quote(bundle_name)
        script = f"""set -eu
APP_DIR="$HOME/Applications/MacRunner/{app_id}"
APP="$APP_DIR/"{quoted_bundle}
if [ ! -d "$APP" ]; then echo "MACRUNNER_ERROR:The app is not installed on the Mac." >&2; exit 13; fi
open -n "$APP"
echo "MACRUNNER_LAUNCHED"
"""
        result = self.run(script, timeout=60)
        if not result.ok:
            message = parse_remote_error(result)
            if "cannot be opened" in message or "damaged" in message.lower():
                message += " The app may be unsigned or blocked by Gatekeeper. Try a signed build or allow it in System Settings → Privacy & Security."
            raise RemoteError(message)

    def quit(self, app: dict[str, Any]) -> None:
        app_id, bundle_name, _executable, _fingerprint = self._validated_app(app)
        quoted_bundle = shell_quote(bundle_name)
        script = f"""set -u
APP_DIR="$HOME/Applications/MacRunner/{app_id}"
APP="$APP_DIR/"{quoted_bundle}
PAT="$APP/Contents/MacOS/"
pkill -f "$PAT" 2>/dev/null || true
echo "MACRUNNER_STOPPED"
"""
        result = self.run(script, timeout=60)
        if not result.ok:
            raise RemoteError(parse_remote_error(result))

    def uninstall(self, app_id: str) -> None:
        if not is_valid_app_id(app_id):
            raise RemoteError("The app id is not valid.")
        script = f"""set -u
rm -rf "$HOME/Applications/MacRunner/{app_id}" "$HOME/.macrunner/staging/{app_id}"
rm -f "$HOME/.macrunner/installed/{app_id}.fingerprint" "$HOME/.macrunner/incoming/{app_id}.dmg" "$HOME/.macrunner/incoming/{app_id}.tar.gz"
echo "MACRUNNER_REMOVED"
"""
        result = self.run(script, timeout=60)
        if not result.ok:
            raise RemoteError(parse_remote_error(result))

    # ---- file transfer --------------------------------------------------

    def send_file(
        self,
        local_path: Path,
        folder: str = "MacRunner",
        timeout: int = 1800,
        cancel_event: Any = None,
    ) -> dict[str, Any]:
        """Upload one file into a folder inside the Mac user's home."""
        def check_cancel() -> None:
            if cancel_event is not None and cancel_event.is_set():
                raise RemoteError("The file transfer was canceled.", code="transfer_canceled", status=409)

        check_cancel()
        self.validate(need_upload=True)
        source = Path(local_path)
        if not source.is_file():
            raise RemoteError(f"The file to send is missing: {source}")
        try:
            filename = sanitize_upload_filename(source.name)
        except AppError as exc:
            raise RemoteError(exc.message) from None
        remote_folder = _transfer_folder(folder)
        temp_name = f"transfer-{uuid.uuid4().hex[:12]}.bin"
        remote_rel = f".macrunner/incoming/{temp_name}"
        self.upload(source, remote_rel, timeout=timeout, cancel_event=cancel_event)
        quoted_dir = shell_quote(remote_folder)
        quoted_name = shell_quote(filename)
        script = f"""set -eu
TMP="$HOME/.macrunner/incoming/{temp_name}"
DEST_DIR="$HOME"/{quoted_dir}
DEST="$DEST_DIR"/{quoted_name}
DONE="$HOME/.macrunner/incoming/{temp_name}.done"
trap 'rm -f "$TMP"' EXIT
mkdir -p "$DEST_DIR"
mv -f "$TMP" "$DEST"
touch "$DONE"
echo "MACRUNNER_TRANSFER_SENT"
"""

        def cleanup_move() -> None:
            cleanup = f"""set -u
TMP="$HOME/.macrunner/incoming/{temp_name}"
DEST_DIR="$HOME"/{quoted_dir}
DEST="$DEST_DIR"/{quoted_name}
DONE="$HOME/.macrunner/incoming/{temp_name}.done"
if [ -f "$DONE" ]; then
  rm -f "$DEST"
fi
rm -f "$TMP" "$DONE"
"""
            try:
                self.run(cleanup, timeout=30)
            except RemoteError:
                pass

        try:
            check_cancel()
            result = self.run(script, timeout=120, cancel_event=cancel_event)
            check_cancel()
            if not result.ok:
                raise RemoteError(parse_remote_error(result))
        except RemoteError:
            if cancel_event is not None and cancel_event.is_set():
                cleanup_move()
                raise RemoteError("The file transfer was canceled.", code="transfer_canceled", status=409) from None
            raise
        return {
            "filename": filename,
            "folder": remote_folder,
            "remote_path": f"~/{remote_folder}/{filename}",
            "size_bytes": source.stat().st_size,
        }

    def list_mac_apps(self, timeout: int = 60) -> dict[str, Any]:
        """List .app bundles in /Applications and ~/Applications on the Mac."""
        self.validate()
        script = f"""set -u
echo "{APP_LIST_MARKER}"
for ROOT in /Applications "$HOME/Applications"; do
  [ -d "$ROOT" ] || continue
  find "$ROOT" -mindepth 1 -maxdepth 1 -type d -iname '*.app' -print 2>/dev/null | while IFS= read -r APP; do
    MTIME=$(stat -f '%m' "$APP" 2>/dev/null || echo 0)
    case "$APP" in
      "$HOME/Applications/"*) APP="~/Applications/${{APP#"$HOME/Applications/"}}" ;;
    esac
    printf '%s\\t%s\\n' "$MTIME" "$APP"
  done
done
echo "{APP_LIST_END}"
"""
        result = self.run(script, timeout=timeout)
        if not result.ok:
            raise RemoteError(parse_remote_error(result))
        lines = (result.stdout or "").splitlines()
        start = next((index for index, line in enumerate(lines) if line.strip() == APP_LIST_MARKER), None)
        if start is None:
            raise RemoteError("The Mac did not return an app list. Check the SSH connection, then try again.")
        ended = False
        apps: dict[str, dict[str, Any]] = {}
        for line in lines[start + 1 :]:
            if line.strip() == APP_LIST_END:
                ended = True
                break
            if "\t" not in line:
                continue
            raw_mtime, raw_path = line.split("\t", 1)
            try:
                canonical, name = validate_mac_app_path(raw_path)
            except RemoteError:
                continue
            try:
                modified_ts = max(0, int(float(raw_mtime.strip())))
            except ValueError:
                modified_ts = 0
            key = canonical.lower()
            existing = apps.get(key)
            if existing is not None and existing["modified_ts"] >= modified_ts:
                continue
            folder = "/Applications" if canonical.startswith("/Applications/") else "~/Applications"
            apps[key] = {
                "name": name,
                "path": canonical,
                "folder": folder,
                "modified_at": _iso_utc(modified_ts),
                "modified_ts": modified_ts,
            }
        if not ended:
            raise RemoteError("The Mac app list ended early. Try again.")
        ordered = sorted(apps.values(), key=lambda item: (-item["modified_ts"], item["name"].lower()))
        total = len(ordered)
        limited = ordered[:MAX_MAC_APPS]
        for item in limited:
            item.pop("modified_ts", None)
        return {"apps": limited, "count": len(limited), "truncated": total > MAX_MAC_APPS}

    def download_folder(self, remote_path: str, local_archive: Path, timeout: int = 1800) -> dict[str, Any]:
        """Stream one app folder from Applications on the Mac as a tar.gz archive."""
        canonical, _name = validate_mac_app_path(remote_path)
        self.validate()
        expression = _remote_path_expression(canonical)
        target = Path(local_archive)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise RemoteError(f"Could not create the local download folder: {exc}") from None
        script = f"""set -eu
SRC={expression}
if [ ! -d "$SRC" ]; then echo "MACRUNNER_ERROR:MacRunner could not find that app in Applications on the Mac." >&2; exit 44; fi
if [ ! -f "$SRC/Contents/Info.plist" ]; then echo "MACRUNNER_ERROR:That folder is not a complete app bundle (Contents/Info.plist is missing)." >&2; exit 45; fi
PARENT=$(dirname "$SRC")
NAME=$(basename "$SRC")
COPYFILE_DISABLE=1 tar -C "$PARENT" -czf - -- "$NAME"
"""
        args = [
            self.ssh_path or "ssh",
            "-T",
            "-p",
            str(self.port),
            *self._common_opts(),
            self.destination,
            script,
        ]
        proc = None
        try:
            with target.open("wb") as output:
                proc = subprocess.Popen(
                    args,
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=subprocess.PIPE,
                    creationflags=_creation_flags(),
                )
                _stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            if proc is not None:
                try:
                    proc.kill()
                    proc.wait(timeout=5)
                except (OSError, subprocess.SubprocessError):
                    pass
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            raise RemoteError("Copying the app from the Mac timed out.") from None
        except OSError as exc:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            raise RemoteError(f"Could not start the app download: {exc}") from None
        if proc.returncode != 0:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            text = (stderr or b"").decode("utf-8", "replace")
            if "MACRUNNER_ERROR:" in text:
                raise RemoteError(parse_remote_error(CommandResult(proc.returncode, "", text)))
            lowered = text.lower()
            if "no such file or directory" in lowered:
                raise RemoteError("MacRunner could not find that app in Applications on the Mac.")
            raise RemoteError(friendly_ssh_error(text, self.host, self.port))
        size = target.stat().st_size if target.is_file() else 0
        if size <= 0:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            raise RemoteError("The Mac did not send the app files. Try again.")
        return {"size_bytes": size, "archive_path": str(target), "name": canonical.rsplit("/", 1)[-1]}

    def download_app(self, remote_path: str, local_archive: Path, timeout: int = 1800) -> dict[str, Any]:
        return self.download_folder(remote_path, local_archive, timeout=timeout)

    def download(self, remote_path: str, local_path: Path, timeout: int = 1800) -> dict[str, Any]:
        """Copy one file from the Mac to a local path using SSH."""
        self.validate()
        expression = _remote_path_expression(remote_path)
        target = Path(local_path)
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise RemoteError(f"Could not create the local download folder: {exc}") from None
        args = [
            self.ssh_path or "ssh",
            "-T",
            "-p",
            str(self.port),
            *self._common_opts(),
            self.destination,
            f"cat -- {expression}",
        ]
        proc = None
        try:
            with target.open("wb") as output:
                proc = subprocess.Popen(
                    args,
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=subprocess.PIPE,
                    creationflags=_creation_flags(),
                )
                _stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            if proc is not None:
                try:
                    proc.kill()
                    proc.wait(timeout=5)
                except (OSError, subprocess.SubprocessError):
                    pass
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            raise RemoteError("Downloading the file from the Mac timed out.") from None
        except OSError as exc:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            raise RemoteError(f"Could not start the file download: {exc}") from None
        if proc.returncode != 0:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            text = (stderr or b"").decode("utf-8", "replace")
            lowered = text.lower()
            if "no such file or directory" in lowered or "not a regular file" in lowered or "is a directory" in lowered:
                raise RemoteError(f"MacRunner could not find a file at {remote_path.strip()} on the Mac.")
            raise RemoteError(friendly_ssh_error(text, self.host, self.port))
        return {"size_bytes": target.stat().st_size if target.is_file() else 0}
