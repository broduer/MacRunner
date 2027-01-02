"""Command names shared by the CLI parser and lightweight shell completion.

Keep this module free of imports from the rest of MacRunner. Shell
completion imports it on every Tab press, so it must load fast.
"""

from __future__ import annotations

COMMANDS = (
    "serve",
    "install",
    "list",
    "launch",
    "quit",
    "remove",
    "doctor",
    "diagnostics",
    "preflight",
    "verify-windows",
    "support-bundle",
    "runtime",
    "vm",
    "send",
    "receive",
    "mac-apps",
    "return-app",
    "cleanup",
    "queue",
    "jobs",
    "access",
    "completion",
    "logs",
    "version",
)

SUBCOMMANDS = {
    "completion": ("bash", "zsh", "powershell"),
    "jobs": ("list", "show", "wait", "clear", "retry", "cancel"),
    "access": ("list", "add", "rotate", "revoke", "audit"),
    "queue": ("list", "add", "wait", "retry", "cancel", "remove", "prune", "pause", "move"),
    "runtime": ("test", "status", "ssh-key"),
    "vm": (
        "start",
        "stop",
        "status",
        "command",
        "logs",
        "setup",
        "import",
        "setup-status",
        "disk-info",
        "disk-check",
        "disk-compact",
        "disk-resize",
        "backup",
    ),
}

NESTED_SUBCOMMANDS = {
    ("vm", "backup"): ("list", "create", "restore", "remove"),
}

APP_NAME_COMMANDS = ("launch", "quit", "remove", "preflight")
APP_NAME_SUBCOMMANDS = {("queue", "add")}
