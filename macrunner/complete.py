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


def app_names() -> list[str]:
    """Return installed app names from the local library index."""
    path = os.path.join(_data_dir(), "library.json")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return []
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


def _matching(values: tuple[str, ...] | list[str], current: str) -> list[str]:
    prefix = current.casefold()
    return [value for value in values if value.casefold().startswith(prefix)]


def complete(words: list[str], cword: int) -> list[str]:
    """Return completion candidates for the word at cword (program name at 0)."""
    if cword < 0 or cword >= len(words):
        current = ""
        before = words[1:]
    else:
        current = str(words[cword])
        before = words[1:cword]
    if current.startswith("-"):
        if not [word for word in before if word and not word.startswith("-")]:
            return _matching(("--help", "--version"), current)
        return _matching(("--help",), current)
    args = [word for word in before if word and not word.startswith("-")]
    if not args:
        return _matching(COMMANDS, current)
    command = args[0]
    rest = args[1:]
    if command in SUBCOMMANDS:
        if not rest:
            return _matching(SUBCOMMANDS[command], current)
        if (command, rest[0]) in APP_NAME_SUBCOMMANDS and len(rest) == 1:
            return _matching(app_names(), current)
        if (command, rest[0]) in NESTED_SUBCOMMANDS and len(rest) == 1:
            return _matching(NESTED_SUBCOMMANDS[(command, rest[0])], current)
    if command in APP_NAME_COMMANDS and not rest:
        return _matching(app_names(), current)
    return []


def _python_value(python_executable: str) -> str:
    value = str(python_executable or "python3").replace("\\", "/")
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")


def completion_script(shell: str, python_executable: str) -> str:
    """Return a bash or zsh completion script for the macrunner command."""
    if shell not in ("bash", "zsh"):
        raise ValueError("shell must be bash or zsh")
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
