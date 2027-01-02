"""Build the guided first-boot state for the MacRunner web UI."""

from __future__ import annotations

import os
import shlex
from pathlib import Path
from typing import Any


PUBLIC_KEY_PREFIXES = ("ssh-", "ecdsa-", "sk-ssh-", "sk-ecdsa-")


def _same_path(first: str, second: str) -> bool:
    if not first or not second:
        return False
    left = os.path.normcase(os.path.abspath(os.path.expanduser(first)))
    right = os.path.normcase(os.path.abspath(os.path.expanduser(second)))
    return left == right


def _file_exists(path_text: str) -> bool:
    if not path_text:
        return False
    try:
        return Path(path_text).expanduser().is_file()
    except OSError:
        return False


def _public_key_from_file(private_path: Path) -> str:
    public_path = private_path.with_name(private_path.name + ".pub")
    try:
        if not public_path.is_file():
            return ""
        text = public_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    for line in text.splitlines():
        candidate = line.strip()
        if not candidate or len(candidate) > 4096:
            continue
        parts = candidate.split()
        if len(parts) >= 2 and parts[0].startswith(PUBLIC_KEY_PREFIXES):
            return candidate
    return ""


def authorize_key_command(public_key: str) -> str:
    """Return a shell snippet that adds the public key to authorized_keys on macOS."""
    key = (public_key or "").strip()
    if not key or any(char in key for char in "\r\n\x00"):
        return ""
    quoted = shlex.quote(key)
    lines = [
        "mkdir -p ~/.ssh && chmod 700 ~/.ssh",
        "touch ~/.ssh/authorized_keys",
        f"grep -qxF {quoted} ~/.ssh/authorized_keys || printf '%s\\n' {quoted} >> ~/.ssh/authorized_keys",
        "chmod 600 ~/.ssh/authorized_keys",
    ]
    return "\n".join(lines)


def _step(
    step_id: str,
    title: str,
    detail: str,
    done: bool,
    *,
    working: bool = False,
    instructions: list[str] | None = None,
    actions: list[dict[str, str]] | None = None,
    commands: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    return {
        "id": step_id,
        "title": title,
        "detail": detail,
        "done": bool(done),
        "status": "pending",
        "working": bool(working),
        "instructions": list(instructions or []),
        "actions": list(actions or []),
        "commands": list(commands or []),
    }


def build_first_boot_state(
    *,
    setup: dict[str, Any],
    runtime: dict[str, Any],
    ssh_key: dict[str, Any],
) -> dict[str, Any]:
    """Return five live first-boot steps with actions and copyable commands."""
    setup = setup or {}
    runtime = runtime or {}
    ssh_key = ssh_key or {}
    vm = runtime.get("vm") or {}
    display = runtime.get("display") or {}
    ssh = runtime.get("ssh") or {}
    macos = runtime.get("macos") or {}

    setup_status = str(setup.get("status") or "")
    setup_running = bool(setup.get("running")) or setup_status in ("running", "canceling")
    setup_ready = bool(setup.get("ready") or vm.get("setup_ready"))
    vm_running = bool(vm.get("running"))
    display_ready = bool(vm_running and display.get("ready"))
    online = bool(runtime.get("online"))
    ssh_user = str(ssh.get("user") or "").strip()

    managed_path = str(ssh_key.get("key_path") or "")
    configured = str(ssh_key.get("configured_key_path") or "")
    managed_exists = bool(ssh_key.get("exists"))
    managed_public = str(ssh_key.get("public_key") or "").strip()
    configured_is_managed = _same_path(configured, managed_path)
    managed_saved = bool(ssh_key.get("saved")) or (managed_exists and configured_is_managed)

    custom_ready = False
    custom_public = ""
    custom_label = ""
    if configured and not configured_is_managed and _file_exists(configured):
        custom_path = Path(configured).expanduser()
        custom_ready = True
        custom_public = _public_key_from_file(custom_path)
        custom_label = custom_path.name or configured

    key_ready = custom_ready or (managed_exists and managed_saved)
    key_done = key_ready or online
    key_public = custom_public if custom_ready else (managed_public if managed_exists and managed_saved else "")
    key_error = str(ssh_key.get("error") or "").strip()
    if key_public and (any(char in key_public for char in "\r\n\x00") or len(key_public) > 4096):
        key_public = ""

    # Step 1: VM files ready.
    if setup_ready:
        prepare_detail = "QEMU, OpenCore, the recovery image, and the macOS disk are ready."
        prepare_actions: list[dict[str, str]] = []
        prepare_commands: list[dict[str, str]] = []
    elif setup_running:
        prepare_detail = str(setup.get("message") or "VM setup is running…")
        prepare_actions = [{"action": "open-vm-setup", "label": "View setup progress"}]
        prepare_commands = []
    else:
        failed = setup_status in ("error", "canceled")
        prepare_detail = str(setup.get("message") or "").strip() if failed else ""
        if not prepare_detail:
            prepare_detail = "Run Prepare macOS VM to get the QEMU files, recovery image, and macOS disk."
        prepare_actions = [{"action": "open-vm-setup", "label": "Try setup again" if failed else "Prepare macOS VM"}]
        prepare_commands = [{"id": "vm-setup", "label": "Or run this in a terminal on this PC", "text": "macrunner vm setup"}]

    # Step 2: VM running.
    if vm_running:
        start_detail = "The macOS VM is running."
        start_actions: list[dict[str, str]] = []
        start_commands: list[dict[str, str]] = []
    elif not setup_ready:
        start_detail = "Start the VM after the VM files are ready."
        start_actions = []
        start_commands = []
    else:
        start_detail = "Start the VM to boot the macOS installer."
        start_actions = [{"action": "start-vm", "label": "Start VM"}]
        start_commands = [{"id": "vm-start", "label": "Or run this in a terminal on this PC", "text": "macrunner vm start"}]

    # Step 3: Display ready.
    display_working = False
    if display_ready:
        display_detail = "The display connection is ready. Open it to install macOS from Recovery and finish Setup Assistant."
        display_actions: list[dict[str, str]] = []
        display_commands: list[dict[str, str]] = []
    elif vm_running:
        display_detail = str(display.get("reason") or "Waiting for the Mac display to open…")
        display_actions = []
        display_commands = []
        display_working = True
    else:
        display_detail = "Start the VM, then open the display to install macOS from Recovery."
        display_actions = []
        display_commands = []

    # Step 4: SSH key ready.
    public_hint = ""
    if key_public:
        public_hint = " The next step adds its public key inside macOS."
    if key_done:
        if online and not key_ready:
            key_detail = "SSH login already works with your current SSH settings. No new MacRunner key is needed."
        elif custom_ready:
            if key_public:
                key_detail = f"Using your configured SSH key ({custom_label}). The next step adds its public key inside macOS."
            else:
                key_detail = f"Using your configured SSH key ({custom_label}). The next step shows how to get its public key on this PC."
        else:
            key_detail = f"The MacRunner SSH key is saved in Runtime settings.{public_hint}"
        key_actions: list[dict[str, str]] = []
        key_commands: list[dict[str, str]] = []
    else:
        if key_error:
            key_detail = key_error
            key_label = "Create SSH key"
        elif managed_exists:
            key_detail = "A MacRunner SSH key is on this PC. Save it in Runtime settings so MacRunner uses it."
            key_label = "Use this key"
        elif configured and not configured_is_managed:
            key_detail = "The configured SSH key file is missing. Create a MacRunner SSH key to replace it."
            key_label = "Create SSH key"
        else:
            key_detail = "Create a MacRunner SSH key for macOS login. The private key stays on this PC."
            key_label = "Create SSH key"
        key_actions = [{"action": "create-ssh-key", "label": key_label}]
        key_commands = [{"id": "create-ssh-key", "label": "Or run this in a terminal on this PC", "text": "macrunner runtime ssh-key"}]

    # Step 5: SSH online.
    if online:
        version = str(macos.get("version") or "").strip()
        ssh_detail = (
            f"macOS {version} is connected. MacRunner can install and launch apps."
            if version
            else "macOS is connected. MacRunner can install and launch apps."
        )
        ssh_actions: list[dict[str, str]] = []
        ssh_commands: list[dict[str, str]] = []
        ssh_instructions: list[str] = []
        ssh_working = False
    elif not vm_running:
        ssh_detail = "Available after the VM is running."
        ssh_actions = []
        ssh_commands = []
        ssh_instructions = []
        ssh_working = False
    elif not display_ready:
        ssh_detail = "Available after the display is ready."
        ssh_actions = []
        ssh_commands = []
        ssh_instructions = []
        ssh_working = False
    elif not key_done:
        ssh_detail = "Available after the SSH key is ready."
        ssh_actions = []
        ssh_commands = []
        ssh_instructions = []
        ssh_working = False
    else:
        ssh_detail = "Finish macOS setup, turn on Remote Login, and add MacRunner's public key. Then test the connection."
        ssh_actions = [{"action": "test-runtime", "label": "Test connection"}]
        ssh_instructions = [
            f"Open the display, install macOS, and create the macOS user ({ssh_user or 'macrunner'}).",
            "In macOS, open System Settings → General → Sharing and turn on Remote Login.",
        ]
        authorize_command = authorize_key_command(key_public)
        if authorize_command:
            ssh_instructions.append(
                "Open Terminal inside macOS and run the command below. It adds MacRunner's public key to ~/.ssh/authorized_keys."
            )
            ssh_commands = [
                {"id": "authorize-ssh-key", "label": "Run in Terminal inside macOS", "text": authorize_command},
                {"id": "test-connection", "label": "Or run this test in a terminal on this PC", "text": "macrunner runtime test"},
            ]
        else:
            if custom_ready and configured:
                ssh_instructions.append(
                    f"On this PC, get the public key for {configured} (for example, run ssh-keygen -y -f \"{configured}\" in a terminal) and copy the public key line. Then add that line to ~/.ssh/authorized_keys inside macOS."
                )
            elif managed_exists:
                public_path = f"{managed_path}.pub" if managed_path else "macrunner_ed25519.pub"
                ssh_instructions.append(
                    f"On this PC, open {public_path} and copy the public key line. Then add that line to ~/.ssh/authorized_keys inside macOS."
                )
            else:
                ssh_instructions.append(
                    "On this PC, copy your SSH public key line. Then add that line to ~/.ssh/authorized_keys inside macOS."
                )
            ssh_commands = [
                {"id": "test-connection", "label": "Or run this test in a terminal on this PC", "text": "macrunner runtime test"},
            ]
        ssh_instructions.append(
            f"If Test connection fails, check that the SSH user ({ssh_user or 'macrunner'}) matches your macOS account in Runtime → Mac login."
        )
        ssh_instructions.append("Click Test connection. When SSH is online, install an app from the Library.")
        ssh_working = False

    steps = [
        _step(
            "vm_ready",
            "VM files ready",
            prepare_detail,
            setup_ready,
            working=setup_running and not setup_ready,
            actions=prepare_actions,
            commands=prepare_commands,
        ),
        _step(
            "vm_running",
            "VM running",
            start_detail,
            vm_running,
            actions=start_actions,
            commands=start_commands,
        ),
        _step(
            "display_ready",
            "Display ready",
            display_detail,
            display_ready,
            working=display_working,
            actions=display_actions,
            commands=display_commands,
        ),
        _step(
            "ssh_key_ready",
            "SSH key ready",
            key_detail,
            key_done,
            actions=key_actions,
            commands=key_commands,
        ),
        _step(
            "ssh_online",
            "SSH online",
            ssh_detail,
            online,
            working=ssh_working,
            instructions=ssh_instructions,
            actions=ssh_actions,
            commands=ssh_commands,
        ),
    ]

    current_index = next((index for index, step in enumerate(steps) if not step["done"]), None)
    for index, step in enumerate(steps):
        if step["done"]:
            step["status"] = "done"
        elif index == current_index:
            step["status"] = "current"
        else:
            step["status"] = "pending"

    completed = sum(1 for step in steps if step["done"])
    current = steps[current_index] if current_index is not None else None
    return {
        "enabled": str(runtime.get("mode") or "qemu") == "qemu",
        "complete": completed == len(steps),
        "completed": completed,
        "total": len(steps),
        "current_step": current["id"] if current else "",
        "can_connect_display": bool(vm_running and display_ready and not online),
        "steps": steps,
    }
