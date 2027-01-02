"""Fast shell completion support for MacRunner.

This module reads only local files. It does not import the server, open a
socket, or call the running MacRunner server.
"""

from __future__ import annotations

import json
import os
import sys

from .commands import (
    APP_NAME_COMMANDS,
    APP_NAME_SUBCOMMANDS,
    COMMANDS,
    NESTED_SUBCOMMANDS,
    SUBCOMMANDS,
)

COMMAND_OPTIONS = {
    ("serve",): ("--host", "--port", "--allow-remote", "--no-browser", "--tray", "--help"),
    ("install",): ("--json", "--help"),
    ("logs",): ("--limit", "--json", "--export", "-o", "--output", "--help"),
    ("list",): ("--json", "--help"),
    ("remove",): ("--yes", "-y", "--help"),
    ("doctor",): ("--json", "--help"),
    ("preflight",): ("--all", "--recheck-failed", "--json", "--help"),
    ("verify-windows",): ("--install-dir", "--fix", "--json", "--help"),
    ("support-bundle",): ("-o", "--output", "--help"),
    ("send",): ("--folder", "--json", "--help"),
    ("receive",): ("--output", "-o", "--json", "--help"),
    ("mac-apps",): ("--json", "--help"),
    ("return-app",): ("--json", "--help"),
    ("cleanup",): ("--clean", "--ids", "--json", "--help"),
    ("runtime", "ssh-key"): ("--json", "--help"),
    ("vm", "stop"): ("--timeout", "--help"),
    ("vm", "logs"): ("--lines", "--help"),
    ("vm", "setup"): ("--macos", "--disk-gb", "--force", "--json", "--help"),
    ("vm", "import"): ("--macos", "--json", "--help"),
    ("vm", "setup-status"): ("--json", "--help"),
    ("vm", "disk-info"): ("--json", "--help"),
    ("vm", "disk-check"): ("--json", "--help"),
    ("vm", "disk-compact"): ("--json", "--help"),
    ("vm", "disk-resize"): ("--json", "--help"),
    ("vm", "backup", "list"): ("--json", "--help"),
    ("vm", "backup", "create"): ("--label", "--json", "--help"),
    ("vm", "backup", "restore"): ("--json", "--help"),
    ("vm", "backup", "remove"): ("--json", "--help"),
    ("completion",): ("--help",),
    ("jobs", "list"): ("--kind", "--json", "--help"),
    ("jobs", "show"): ("--json", "--help"),
    ("jobs", "wait"): ("--all", "--timeout", "--json", "--help"),
    ("jobs", "clear"): ("--kind", "--yes", "-y", "--json", "--help"),
    ("jobs", "retry"): ("--json", "--help"),
    ("jobs", "cancel"): ("--yes", "-y", "--json", "--help"),
    ("queue", "list"): ("--json", "--help"),
    ("queue", "add"): ("--json", "--help"),
    ("queue", "wait"): ("--timeout", "--json", "--help"),
    ("queue", "retry"): ("--json", "--help"),
    ("queue", "cancel"): ("--json", "--help"),
    ("queue", "remove"): ("--yes", "-y", "--json", "--help"),
    ("queue", "prune"): ("--finished", "--yes", "-y", "--json", "--help"),
    ("queue", "pause"): ("--off", "--resume", "--json", "--help"),
    ("queue", "move"): ("--json", "--help"),
}
OPTION_CHOICES = {
    "--kind": ("all", "install", "launch"),
    "--macos": ("sonoma", "sequoia", "tahoe"),
}
VALUE_OPTIONS = frozenset(
    {
        "--kind",
        "--macos",
        "--disk-gb",
        "--timeout",
        "--label",
        "--lines",
        "--folder",
        "--limit",
        "--ids",
        "-o",
        "--output",
        "--export",
        "--install-dir",
        "--host",
        "--port",
    }
)
QUEUE_ID_STATUSES = {
    "wait": ("waiting", "running", "done", "failed", "canceled"),
    "retry": ("failed", "canceled"),
    "cancel": ("waiting", "running"),
    "remove": ("waiting",),
    "move": ("waiting",),
}


def _data_dir() -> str:
    # Mirrors macrunner.util.default_data_dir without importing its heavier module.
    override = os.environ.get("MACRUNNER_HOME")
    if override:
        return os.path.expanduser(override)
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local")
        return os.path.join(base, "MacRunner")
    if sys.platform == "darwin":
        return os.path.join(os.path.expanduser("~"), "Library", "Application Support", "MacRunner")
    return os.path.join(os.path.expanduser("~"), ".macrunner")


def _read_json(filename: str):
    path = os.path.join(_data_dir(), filename)
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def _records(filename: str, key: str) -> list[dict]:
    payload = _read_json(filename)
    if isinstance(payload, dict):
        entries = payload.get(key)
    elif isinstance(payload, list):
        entries = payload
    else:
        entries = None
    if not isinstance(entries, list):
        return []
    return [entry for entry in entries if isinstance(entry, dict)]


def app_names() -> list[str]:
    """Return installed app names from the local library index."""
    payload = _read_json("library.json")
    apps = payload.get("apps") if isinstance(payload, dict) else None
    if not isinstance(apps, dict):
        return []
    names: set[str] = set()
    for record in apps.values():
        if not isinstance(record, dict):
            continue
        name = str(record.get("name") or "").strip()
        if name:
            names.add(name)
    return sorted(names, key=lambda value: value.casefold())


def job_ids(action: str) -> list[str]:
    """Return saved job ids that the given jobs action can use."""
    install_jobs = _records("install_jobs.json", "jobs")
    launch_jobs = _records("launch_jobs.json", "jobs")
    if action in ("show", "wait"):
        ids = {
            str(job.get("id") or "").strip()
            for job in install_jobs + launch_jobs
            if str(job.get("id") or "").strip()
        }
        return sorted(ids)
    if action == "retry":
        ids: set[str] = set()
        for job in install_jobs:
            if str(job.get("status") or "") != "error":
                continue
            error = job.get("error") if isinstance(job.get("error"), dict) else {}
            if str(error.get("code") or "") == "pkg_only_dmg":
                continue
            if job.get("retryable") is False:
                continue
            if not str(job.get("session_id") or "").strip():
                continue
            job_id = str(job.get("id") or "").strip()
            if job_id:
                ids.add(job_id)
        for job in launch_jobs:
            if str(job.get("status") or "") not in ("error", "canceled"):
                continue
            job_id = str(job.get("id") or "").strip()
            if job_id:
                ids.add(job_id)
        return sorted(ids)
    ids = set()
    for job in install_jobs + launch_jobs:
        if str(job.get("status") or "") != "running":
            continue
        job_id = str(job.get("id") or "").strip()
        if job_id:
            ids.add(job_id)
    return sorted(ids)


def queue_ids(action: str) -> list[str]:
    """Return local queue item ids valid for the given queue action."""
    statuses = QUEUE_ID_STATUSES.get(action, ())
    if not statuses:
        return []
    ids: list[str] = []
    seen: set[str] = set()
    for item in _records("install_queue.json", "items"):
        if str(item.get("status") or "") not in statuses:
            continue
        item_id = str(item.get("id") or "").strip()
        if item_id and item_id not in seen:
            seen.add(item_id)
            ids.append(item_id)
    return ids


def _matching(values: tuple[str, ...] | list[str], current: str) -> list[str]:
    prefix = current.casefold()
    return [value for value in values if value.casefold().startswith(prefix)]


def _parse_positionals(before: list[str]) -> tuple[list[str], str]:
    positionals: list[str] = []
    pending_option = ""
    index = 0
    while index < len(before):
        word = str(before[index])
        if not word:
            index += 1
            continue
        if word.startswith("-"):
            if "=" in word:
                index += 1
                continue
            if word in VALUE_OPTIONS:
                if index + 1 < len(before):
                    index += 2
                    continue
                pending_option = word
            index += 1
            continue
        positionals.append(word)
        index += 1
    return positionals, pending_option


def complete(words: list[str], cword: int) -> list[str]:
    """Return completion candidates for the word at cword (program name at 0)."""
    if cword < 0 or cword >= len(words):
        current = ""
        before = [str(word) for word in words[1:]]
    else:
        current = str(words[cword])
        before = [str(word) for word in words[1:cword]]
    positionals, pending_option = _parse_positionals(before)
    for option, choices in OPTION_CHOICES.items():
        prefix = option + "="
        if current.startswith(prefix):
            return [prefix + choice for choice in _matching(choices, current[len(prefix):])]
    if current.startswith("-"):
        if not positionals:
            return _matching(("--help", "--version"), current)
        command = positionals[0]
        sub = positionals[1] if len(positionals) > 1 else ""
        if command == "vm" and sub == "backup" and len(positionals) > 2:
            path = (command, sub, positionals[2])
        else:
            path = (command, sub) if sub else (command,)
        return _matching(COMMAND_OPTIONS.get(path, ("--help",)), current)
    if pending_option:
        choices = OPTION_CHOICES.get(pending_option)
        return _matching(choices, current) if choices is not None else []
    if not positionals:
        return _matching(COMMANDS, current)
    command = positionals[0]
    if command in SUBCOMMANDS:
        if len(positionals) == 1:
            return _matching(SUBCOMMANDS[command], current)
        sub = positionals[1]
        if len(positionals) == 2:
            if command == "jobs" and sub in ("show", "retry", "cancel", "wait"):
                return _matching(job_ids(sub), current)
            if command == "queue" and sub in QUEUE_ID_STATUSES:
                return _matching(queue_ids(sub), current)
            if (command, sub) in APP_NAME_SUBCOMMANDS:
                return _matching(app_names(), current)
            if (command, sub) in NESTED_SUBCOMMANDS:
                return _matching(NESTED_SUBCOMMANDS[(command, sub)], current)
            return []
        if len(positionals) == 3 and command == "queue" and sub == "move":
            return _matching(("up", "down"), current)
        if command == "jobs" and sub == "wait" and len(positionals) >= 3:
            used = set(positionals[2:])
            return _matching([job_id for job_id in job_ids("wait") if job_id not in used], current)
        return []
    if command in APP_NAME_COMMANDS and len(positionals) == 1:
        return _matching(app_names(), current)
    return []


def _python_value(python_executable: str) -> str:
    value = str(python_executable or "python3").replace("\\", "/")
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")


def _powershell_value(python_executable: str) -> str:
    return str(python_executable or "python3").replace("'", "''")


_POWERSHELL_SCRIPT = r"""# PowerShell completion for macrunner (PowerShell 7.2 or newer)
Register-ArgumentCompleter -Native -CommandName macrunner -ScriptBlock {
    param($wordToComplete, $commandAst, $cursorPosition)

    $python = $env:MACRUNNER_PYTHON
    if (-not $python) { $python = '__MACRUNNER_PYTHON__' }
    if (-not (Test-Path -LiteralPath $python)) {
        $found = Get-Command python3 -ErrorAction SilentlyContinue
        if (-not $found) { $found = Get-Command python -ErrorAction SilentlyContinue }
        if (-not $found) { return }
        $python = $found.Source
    }

    $words = @()
    foreach ($element in $commandAst.CommandElements) {
        if ($element -is [System.Management.Automation.Language.StringConstantExpressionAst]) {
            $words += $element.Value
        } else {
            $words += $element.Extent.Text
        }
    }
    if ($words.Count -eq 0) { $words = @('macrunner') }
    if ([string]::IsNullOrEmpty($wordToComplete) -or $words[-1] -ne $wordToComplete) {
        $words += [string]$wordToComplete
    }
    $cword = $words.Count - 1

    $out = & $python -m macrunner.complete $cword @words 2>$null
    if ($LASTEXITCODE -ne 0) { return }
    foreach ($candidate in $out) {
        if ([string]::IsNullOrEmpty($candidate)) { continue }
        $text = [string]$candidate
        $insert = $text
        if ($text -match '\s') {
            $insert = "'" + ($text -replace "'", "''") + "'"
        }
        [System.Management.Automation.CompletionResult]::new($insert, $text, 'ParameterValue', $text)
    }
}
"""


def completion_script(shell: str, python_executable: str) -> str:
    """Return a bash, zsh, or PowerShell completion script for the macrunner command."""
    if shell not in ("bash", "zsh", "powershell"):
        raise ValueError("shell must be bash, zsh, or powershell")
    if shell == "powershell":
        return _POWERSHELL_SCRIPT.replace("__MACRUNNER_PYTHON__", _powershell_value(python_executable))
    python = _python_value(python_executable)
    if shell == "bash":
        return f"""# bash completion for macrunner
_macrunner_complete() {{
    local py="${{MACRUNNER_PYTHON:-{python}}}"
    if [ ! -x "$py" ]; then
        py="$(command -v python3 2>/dev/null || command -v python 2>/dev/null)"
    fi
    [ -n "$py" ] || return 0
    local out line
    out="$("$py" -m macrunner.complete "$COMP_CWORD" "${{COMP_WORDS[@]}}" 2>/dev/null)" || return 0
    COMPREPLY=()
    while IFS= read -r line; do
        [ -n "$line" ] && COMPREPLY+=("$line")
    done <<< "$out"
    compopt -o filenames 2>/dev/null || true
}}
complete -o default -F _macrunner_complete macrunner
"""
    return f"""#compdef macrunner
_macrunner_complete() {{
    local py="${{MACRUNNER_PYTHON:-{python}}}"
    if [[ ! -x "$py" ]]; then
        py="$(command -v python3 2>/dev/null || command -v python 2>/dev/null)"
    fi
    [[ -n "$py" ]] || return 0
    local out line
    out="$("$py" -m macrunner.complete "$((CURRENT - 1))" "${{words[@]}}" 2>/dev/null)" || return 0
    local -a candidates
    for line in "${{(@f)out}}"; do
        [[ -n "$line" ]] && candidates+=("$line")
    done
    if (( ${{#candidates[@]}} )); then
        compadd -- "${{candidates[@]}}"
    fi
    return 0
}}
if [[ "${{funcstack[1]}}" == "_macrunner_complete" ]]; then
    _macrunner_complete "$@"
else
    if whence -w compdef >/dev/null 2>&1; then
        compdef _macrunner_complete macrunner
    else
        print -u2 "MacRunner completion: run 'autoload -Uz compinit && compinit' before loading this script."
    fi
fi
"""


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        cword = int(args[0]) if args else 0
    except ValueError:
        cword = 0
    words = args[1:]
    for candidate in complete(words, cword):
        print(candidate)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
