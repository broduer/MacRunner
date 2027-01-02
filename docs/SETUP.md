# MacRunner setup guide

This guide covers the Windows installer, the automatic macOS VM setup, the first macOS installation inside the VM, the Apple OSK, and common problems.

## 1. Before you start

You need:

- **Windows 10 or 11, 64-bit.** The automatic VM presets target Windows. The library and the remote-Mac mode also run on macOS and Linux.
- **Hardware virtualization** turned on in the BIOS/UEFI (Intel VT-x or AMD-V). Most PCs have it on; if QEMU reports that WHPX is not available, check this first.
- **Windows Hypervisor Platform.** Open an administrator terminal and run:
  ```
  dism /online /enable-feature /featurename:HypervisorPlatform /all /norestart
  ```
  Restart the PC after it finishes. You can also tick **Windows Hypervisor Platform** in **Turn Windows features on or off**.
- **RAM and disk:** 8 GB of RAM or more (the VM uses 8 GB by default), and about 20 GB of free disk space. The 80 GB QEMU disk is sparse and grows as macOS stores data.
- **Internet:** the first setup downloads about 1 GB (QEMU ~190 MB, Apple recovery image ~750 MB, OpenCore and kexts ~10 MB, and 7-Zip ~2 MB if 7-Zip is missing).
- **Python 3.10+:** `install.cmd` finds it, or installs it with winget when winget is available. **7-Zip** is optional: VM setup downloads a checked copy into the MacRunner tools folder if 7-Zip is missing. No winget and no administrator rights are needed for 7-Zip.

Test the PC at any time with:

```
macrunner doctor
```

The **System checks** section in Runtime (the Doctor panel) or `macrunner doctor --json` lists what works and what needs a fix. If you need help, click **Copy diagnostics** on the Runtime page or run `macrunner diagnostics`. The JSON report hides the Apple OSK, proxy password, private SSH keys, and uploaded files.

To check the Mac connection before an install, click **Check all apps** in the **Readiness** panel on the Runtime page. You can also run `macrunner preflight`, `macrunner preflight --all`, `macrunner preflight --recheck-failed`, or `macrunner preflight <app>`. Each check shows a `PASS` or `FAIL` badge and one short line with a clear reason. The check also covers `pbcopy` and `pbpaste`, so you can test the clipboard path over SSH. The `pbcopy` check does not change the Mac clipboard. Click **Copy report** to copy plain Markdown text for `docs/VERIFICATION.md`. MacRunner saves the latest result to `preflight.json`, including the report text. For the real Mac and Screen Sharing clipboard checklist, see [VERIFICATION.md](VERIFICATION.md).

In All apps, the **Failed apps** list has a **Recheck failed apps** button that checks only those apps with one Mac probe and saves one new report. Run `macrunner preflight --recheck-failed` on the command line for the same recheck and the same lines; it exits 0 when all now pass and 1 when any still fail. The Overview page shows the latest All apps summary (time, checked, passed, failed) with a **Recheck failed apps** button when apps failed and one **Open full report** link to the latest All apps report on Runtime. The card also compares the latest two All apps runs and shows one line for each new failure and one line for each fixed app; the first run says there is nothing to compare yet. The **Runtime** item in the sidebar and the tray icon show a small red badge with the failed app count until a run passes. The tray tooltip gives the count in plain words, such as `2 failed apps in the latest All apps run`. Single app checks, All apps, the failed list, and the report messages share one limit-evaluation helper so their wording stays the same. Above **Recent reports**, **All apps history** shows the last three All apps runs as compact clickable lines (time, checked, passed, failed); click one to reopen it. The last three All apps runs are saved to `all_apps_history.json`.

The **Support bundle preview** card shows the bundle file list and sizes before download, including `jobs.json` for saved jobs. It notes that secrets are hidden. Click **Download support bundle** in that card, or run `macrunner support-bundle`, to save the ZIP. Click **Open support folder** to save the ZIP in the `support` folder inside the data folder and open that folder on this PC. The ZIP has `manifest.json`, the redacted diagnostics, `preflight.json`, `preflight_history.json`, `all_apps_history.json`, `all_apps_comparison.json`, `clipboard_status.json`, setup log, VM log, launch log, and recent install logs. The manifest lists every file with its size, and its `all_apps_history.json` row has `entry_count` with the number of runs. Each run in `all_apps_history.json` has a `label` field: `All apps` or `Recheck`. `all_apps_comparison.json` has the same new failures and fixed apps as the Overview card; its manifest row has `has_previous`, `new_failure_count`, and `fixed_count`. `clipboard_status.json` keeps every clipboard panel state with its change time, and its `state` and `line` are recomputed when the bundle is made so they match the panel.

For a quick pass/fail check, run the smoke test from the MacRunner folder (or `%LOCALAPPDATA%\Programs\MacRunner\smoke-test.cmd` after install):

```
smoke-test.cmd
```

It checks Windows 10/11 64-bit, Python 3.10+, the MacRunner files, 7-Zip, Windows Hypervisor Platform (WHPX), and VM setup readiness (QEMU, OpenCore, macOS recovery image, disk, OVMF firmware, Apple OSK). Each check prints **PASS**, **WARN**, or **FAIL** with a **Fix:** line for failures. The 7-Zip check warns when 7-Zip is not installed yet, because VM setup can download it. Warnings do not fail the test. The exit code is 0 only when no check fails. Set `MACRUNNER_NO_PAUSE=1` to skip the final key press.

## 2. Install MacRunner on Windows

1. Extract the MacRunner folder if it came as a ZIP file.
2. Double-click **`install.cmd`**. It runs `install.ps1` for the current user; no administrator rights are needed for the app itself.
   - Program files go to `%LOCALAPPDATA%\Programs\MacRunner` (change it with `install.cmd -InstallDir "D:\Apps\MacRunner"`).
   - If Python 3.10+ is missing, the installer runs `winget install Python.Python.3.12` for your user. If winget is missing or fails, install Python from python.org (tick **Add python.exe to PATH**) and run `install.cmd` again.
   - If 7-Zip is missing, the installer tries `winget install 7zip.7zip` when winget is available. If 7-Zip is still missing, no manual step is needed: during VM setup, MacRunner downloads a checked 7-Zip 26.06 x64 MSI into its tools folder. The download needs no winget and no administrator rights.
   - It adds `%LOCALAPPDATA%\Programs\MacRunner\bin` to your user PATH, so a new terminal can run `macrunner ...`.
   - It creates **MacRunner** shortcuts in the Start Menu and on the desktop, plus **Uninstall MacRunner** in the Start Menu.
   - It adds **MacRunner** to **Settings → Apps** so you can uninstall it like other apps.
   - It installs `smoke-test.cmd` and `smoke-test.ps1` in the program folder for quick pass/fail checks.
   - It starts MacRunner in the background and opens its private access link in your browser. The link has a random access key for this run.
3. Useful installer switches: `-NoShortcuts`, `-NoDesktopShortcut`, `-No7Zip`, `-NoPath`, `-NoLaunch`, `-NoRegister`, `-InstallDir <folder>`. Example:
   ```
   install.cmd -NoDesktopShortcut -NoLaunch
   ```
   To try MacRunner without shortcuts, PATH changes, launch, or a Settings > Apps entry, use a temporary install folder and data folder with `-NoRegister`:
   ```
   set "MACRUNNER_HOME=%TEMP%\MacRunnerTestData"
   install.cmd -InstallDir "%TEMP%\MacRunnerTest" -NoShortcuts -NoPath -NoLaunch -No7Zip -NoRegister
   ```
   Set `MACRUNNER_NO_PAUSE=1` to stop `install.cmd` from waiting for a key press.

MacRunner stores data separately from the program files: `%LOCALAPPDATA%\MacRunner` by default (set `MACRUNNER_HOME` to change it). Reinstalling keeps this data.

### Start without the installer

```
python -m macrunner serve
```

Copy the `Local URL` printed in the terminal into your browser. It includes the random access key for this run, for example `http://127.0.0.1:3000/?key=...`. The first load stores an HttpOnly session cookie and redirects to `http://127.0.0.1:3000/`, so the key leaves the address bar. A bare `http://127.0.0.1:3000/` without the key is refused. If MacRunner is already running, run `macrunner serve` again to print and open the current link. The installed app also writes the link to `%LOCALAPPDATA%\MacRunner\logs\server.log`.

When MacRunner is running, `macrunner install`, `logs`, `list`, `launch`, `quit`, `remove`, `preflight`, `doctor`, `diagnostics`, `support-bundle`, `runtime`, `vm`, `send`, `receive`, `jobs`, `cleanup`, `mac-apps`, and `return-app` talk to the running server instead of opening their own copy of the data folder. Installs and launches become server jobs and appear in the web UI **Saved job history**. `macrunner install` uploads the file or `.app` folder to the server with a renewable upload lease, releases the lease before install starts, and then follows the install job. `macrunner preflight` saves the same report as the Readiness panel and updates the tray badge. The `vm` commands use the server's VM setup, backup, disk, and QEMU state, so progress and status match the web UI. If MacRunner is not running, these commands use the data folder directly. Queue commands except `queue remove` and `queue prune` need a running server; `queue remove` and `queue prune` use the running server when it is up and the local queue file otherwise. `macrunner verify-windows` runs directly; local `vm` commands share the VM operation lock with the server. `macrunner send` uploads the file to the server with a renewable upload lease, then lets the server send it to the Mac through SSH. `macrunner receive` asks the server to download the file from the Mac, then receives the bytes from the server.

Use `--tray` on Windows to keep MacRunner in the system tray and skip the browser; open it later from the tray icon. When the latest All apps run has failed apps, the tray icon shows a red count badge and the tray tooltip states the count in plain words. For a real Windows check of the tray badge, icon reload, retry, tooltip, menu count, and cleanup, follow the tray badge checklist in [VERIFICATION.md](VERIFICATION.md). Use `--port` for another port. MacRunner listens only on local addresses by default and accepts only local `Host` names (`localhost`, `127.0.0.1`, `::1`). To listen on a non-local address, you must opt in with `--allow-remote`, for example `macrunner serve --host 0.0.0.0 --allow-remote`. The access key is still required, but this exposes the web UI and VM controls to your network. Use it only on a trusted network or VPN. From another device, open the same access link with this PC's IP address in place of `127.0.0.1`. A specific `--host` address only accepts that address as the host name; a wildcard bind accepts IP addresses. `MACRUNNER_HOST` also needs `--allow-remote` for a non-local value.

Existing setups keep the single full-scope access key in `<data folder>/server_state.json`. Extra scoped keys live in `<data folder>/access_keys.json` as `{"keys":[{"id":"a1b2c3d4e5f6","key":"a-long-random-token","scope":"team-a","role":"operator"}]}` (on Windows the default folder is `%LOCALAPPDATA%\MacRunner`). Legacy entries without `id` or `role` still load as operator keys. Scope names use lowercase letters, digits, dots, dashes, or underscores, up to 32 characters; a file key cannot use the full scope `*` or the owner role. Manage keys with `macrunner access list [--json]`, `macrunner access add --scope SCOPE [--role operator|read-only] [--json]`, `macrunner access rotate <id-or-unique-scope> [--scope SCOPE] [--role ROLE] [--json]`, `macrunner access revoke <id-or-unique-scope> [--json]`, and `macrunner access audit [--limit N] [--json]`. Each add or rotate prints the new key value once; list and audit never print key values. On POSIX/Linux/macOS the CLI writes the file atomically with mode `0600` for the current user. On Windows, `os.chmod` does not set a full ACL; keep the data folder in your private user profile or restrict `access_keys.json` with `icacls`. Windows ACL enforcement is untested. The server reloads the file on every request and on each stream poll, so add, rotate, revoke, a fixed permission, or a broken file take effect without a restart. On POSIX the strict loader fails closed on group/other permission bits, a different file owner, a symlink or non-regular file, malformed JSON, an invalid scope or role, or duplicate keys or ids: it drops every extra scoped key (the primary full-scope owner key still works). The main key from `server_state.json` has full scope `*` and role `owner`, and old job, log, and queue records without a scope belong to full scope only. A scoped key can read and change only records and streams in its own scope; cross-scope reads and actions return the same generic 404 as an unknown id, and admin routes return a generic 403. Scope values in a request body, query string, or extra header cannot widen a key's scope. A `read-only` key can use only GET/HEAD and SSE GET routes and gets 403 `access_denied` for every start, launch, queue add, cancel, retry, move, or remove request. Scoped keys (operator and read-only) cannot use admin routes or the `/ws/vnc` display bridge; those return 403 `access_denied`. The web page reads `/api/health` first: for a scoped key it hides the admin navigation and machine panels, shows only a scoped workspace built from allowed app, queue, and job endpoints, and hides every action button for a read-only key. The full owner key keeps the admin UI.

## 3. Prepare the macOS VM automatically

1. Open **Runtime**.
2. In the **Local macOS VM** card, click **Prepare macOS VM**.
3. Pick a version:
   - **macOS Sonoma 14** (recommended for most Intel Mac apps),
   - **macOS Sequoia 15**,
   - **macOS Tahoe 26**.
4. Pick the size of a **new** disk (64 GB, 80 GB, 128 GB, or a value from 32 to 1024 GB). This size is used only when no disk exists yet.
5. Click **Prepare macOS VM**. Setup runs in the background; you can close the dialog, keep using MacRunner, or cancel with **Cancel setup**.

Before setup starts, MacRunner checks free disk space, memory, CPU cores, the accelerator, and 7-Zip. Less than 512 MB free stops setup with a fix. Less than 6 GB free, a large VM memory or core count, or a mismatched accelerator shows a warning in the Local macOS VM card and the setup dialog; warnings do not stop setup. Missing 7-Zip is not a warning on Windows because setup downloads a checked copy automatically during the QEMU step. If that download or check fails, setup stops and shows the error. A verified MSI is reused if unpacking or startup fails, and an interrupted transfer resumes from its partial file when the server supports it. Run `macrunner vm setup-status` to see the same checks as JSON.

On Windows, MacRunner asks Windows to stay awake while setup runs, and releases the request when setup ends. The screen can still turn off. The same sleep block is used while a backup or restore runs and while the VM is running.

The same flow is available on the command line:

```
macrunner vm setup
macrunner vm setup --macos sequoia --disk-gb 96
macrunner vm setup-status
```

The app and terminal commands share one VM operation lock at `<data folder>/vm/operation.lock`. VM start, stop, setup, backup, restore, and backup removal cannot run at the same time from two MacRunner processes. If another process is doing one of these actions, MacRunner refuses the new action with a clear message. The operating system releases the lock when the action ends or if the process stops.

### Restricted networks and offline import

For a restricted network that allows downloads only through an HTTP proxy:

1. Open **Runtime** and find the **Downloads and proxy** card under **On this PC**.
2. Enter the **HTTP proxy URL** as `http://host:port`. Only HTTP proxy URLs are supported; HTTPS downloads use CONNECT through that proxy. Do not put credentials in the URL.
3. Optional: enter a **Proxy user name** and **Proxy password**. Set both or leave both empty. The password is kept in local `config.json` and is hidden from settings, diagnostics, and logs. Leave the password blank to keep the saved one, or tick **Remove the saved proxy password and user name** to remove saved credentials.
4. Optional: set a **Proxy bypass list** of host names, IP addresses, or suffixes separated by commas or spaces, for example `localhost, 127.0.0.1, .corp.example`. Use `*` to bypass the proxy for all hosts.
5. Click **Save changes**, then run **Prepare macOS VM** as usual.

With no proxy URL, MacRunner uses the normal system network settings. The proxy applies to QEMU, 7-Zip, OpenCore, and the Apple recovery image downloads.

For a PC with no Internet access, import existing VM files instead. This does not download anything:

1. Open **Prepare macOS VM** and find **Already have VM files?**.
2. Enter the path to a MacRunner data folder (with `vm\` and `tools\qemu\`), or to a VM folder with `macOS.qcow2`, `OpenCore.img`, `BaseSystem.img`, optional `OVMF_CODE.fd` and `OVMF_VARS.fd`, and QEMU in `tools\qemu\`, `qemu\`, or installed on the PC.
3. Click **Import VM files**. Or use the command line:
   ```
   macrunner vm import "C:\VMs\MacRunner" --macos sonoma
   ```

Import validates the files and uses them in place. It does not copy, move, delete, or download them. It checks that `macOS.qcow2` is a qcow2 disk, saves absolute paths in `config.json`, sets the default Apple OSK if none is set, and creates `OVMF_VARS.fd` in `<data folder>\vm` when the folder has none. Setup becomes ready at once. Stop the VM first; import is refused while the VM is running or while setup, a backup, a restore, or another VM operation is active. The macOS version comes from `--macos` (or the version selected in the dialog), then `vm\recovery.json`, then the saved version, then macOS Sonoma.

### What each step does

| Step | What MacRunner does | Where files go |
| --- | --- | --- |
| QEMU emulator | On Windows, if 7-Zip is missing, downloads the official 7-Zip 26.06 x64 MSI from the official GitHub release (with a 7-zip.org fallback), checks its SHA-256, and unpacks `7z.exe` and `7z.dll` with Windows Installer (`msiexec /a`, no administrator rights). A working copy in `tools/7zip/` is checked; a broken copy is downloaded again. Then looks for a usable QEMU that is already installed (the saved QEMU folder, `C:\Program Files\qemu`, or `PATH`) or the copy MacRunner prepared before. If it finds none, downloads the newest `qemu-w64-setup-YYYYMMDD.exe` from `qemu.weilnetz.de` (with a pinned fallback and SHA-512 check) and unpacks it with 7-Zip. | The detected QEMU folder is saved; otherwise `tools/qemu/` (`qemu-system-x86_64.exe`, `qemu-img.exe`, DLLs, `share/edk2-x86_64-code.fd`), plus `tools/7zip/` (`7z.exe`, `7z.dll`, license files) when MacRunner downloaded 7-Zip |
| OpenCore boot files | Downloads OpenCore 1.0.8, Lilu 1.7.2, VirtualSMC 1.3.8, WhateverGreen 1.7.1 (SHA-256 checked), builds the configuration, adds a codeless `AppleMCEReporterDisabler.kext`, and writes `OpenCore.img` (FAT32). Creates `OVMF_VARS.fd`. | `vm/OpenCore.img`, `vm/OpenCore/`, `vm/OVMF_VARS.fd`, `tools/cache/` |
| macOS recovery image | Contacts Apple's recovery server for the chosen version, downloads the chunk list and verifies Apple's RSA signature, downloads `BaseSystem.dmg` and checks every chunk, then converts it to raw `BaseSystem.img` with `qemu-img`. Complete verified chunks stay in `BaseSystem.dmg.part` if the download stops, so the next run checks them against the fresh signed chunk list and resumes instead of starting again. The temporary `.dmg`, `.dmg.part`, and chunk list are deleted after a good conversion. | `vm/BaseSystem.img`, `vm/recovery.json` |
| macOS disk | Runs `qemu-img create -f qcow2` for a new sparse disk. An existing `macOS.qcow2` is always kept and is never deleted by setup, not even with Force. | `vm/macOS.qcow2` |
| VM settings | Switches the runtime to **On this PC**, saves the paths, updates an old CPU model, and sets the default OSK if none is set. | `config.json` |

Setup state and the last 80 log lines are kept in `vm/setup_state.json`, so closing the app and reopening it still shows progress or the last error.

### Reusing, changing versions, and Force

- To change options after setup is ready, click **Re-prepare** on the Runtime page (or **Prepare again** in the ready dialog), expand **Setup details, options, and log**, choose options, and click **Prepare again**. Setup is refused while the VM is running; stop the VM first.
- Running setup again reuses QEMU, OpenCore, the verified recovery image, and the existing disk when they are already present.
- Changing the macOS version downloads and converts only the new recovery image. The main disk is untouched, and the current recovery installer keeps working until the new one is ready.
- **Download everything again** (`--force`) downloads QEMU, OpenCore, and the recovery image again and rebuilds `OVMF_VARS.fd`. It keeps the existing macOS disk, keeps your OSK, and keeps the current recovery installer until the new one is ready.
- If a QEMU, 7-Zip, OpenCore, or macOS recovery download stops, the next run resumes its `.part` file when the server supports it. For the Apple recovery image, only complete chunks that passed Apple's chunk list checks are kept in `BaseSystem.dmg.part`; the next run verifies them again, requests only the rest, and removes any bad or incomplete tail. If the server ignores the byte-range request, MacRunner still keeps the verified pieces and checks them again. A download that already passed its checks is reused. A verified 7-Zip MSI is reused if unpacking fails, and is deleted after the working copy is in `tools/7zip/`.
- If an existing `vm/macOS.qcow2` is not a qcow2 file, setup stops with a message instead of deleting it.

### The Apple OSK

macOS checks an Apple SMC key (the "OSK") when it boots. MacRunner uses the well-known 64-character OSK published by the OSX-KVM project when you have not set one:

```
ourhardworkbythesewordsguardedpleasedontsteal(c)AppleComputerInc
```

It is stored in `config.json` and is never written to logs or shown in the command preview. To use your own OSK, open **Runtime**, scroll to **Runtime settings → On this PC**, and enter it in the **Apple OSK** field. Setup keeps a custom OSK and only fills in the default when the field is empty.

## 4. Start the VM and install macOS (first boot only)

1. After setup says the VM is ready, click **Start VM**.
2. Click **Connect** to open the display. QEMU runs headless and MacRunner streams its VNC screen to the browser.
3. The first boot shows the OpenCore boot menu. Choose the macOS installer entry to start **macOS Recovery**. The first start can take a minute.
4. In macOS Recovery:
   - Open **Disk Utility**.
   - Choose **View → Show All Devices**.
   - Select the QEMU hard disk (the largest disk, usually about your chosen size) and click **Erase**.
   - Name it `Macintosh HD`, format **APFS**, scheme **GUID Partition Map**, then erase.
   - Close Disk Utility and choose **Reinstall macOS**, then pick that disk.
5. When installation finishes, macOS restarts into Setup Assistant. Create your account (for example `macrunner`, which matches the default SSH user in MacRunner).

The macOS disk keeps its state between runs. Later starts boot straight into macOS from OpenCore, so you do not need to install it again. The recovery image stays available for reinstalling.

### Stop the VM cleanly

Click **Stop VM** (or run `macrunner vm stop`). MacRunner first asks macOS to shut down cleanly with a power-button event and waits up to 30 seconds for macOS and QEMU to exit. If the VM does not exit in time, MacRunner sends QEMU a quit command, waits up to 3 seconds, and then force-kills QEMU if needed. The forced fallback can add a few more seconds for QEMU control connection timeouts and process exit, so a full stop can take about 40 seconds. macOS can show a shutdown confirmation dialog, or it can ignore the request while the installer or an app is busy; the timeout then ends the wait. Use `macrunner vm stop --timeout SECONDS` (0 to 300) to change the clean-shutdown wait. `--timeout 0` sends the shutdown request and forces the VM to stop at once if it does not exit immediately. A forced stop can lose unsaved work inside macOS, so save your work first. The Stop button on the Runtime page uses the 30-second default.

### Daily-use VM and Windows sign-in settings

Open **Runtime** to change the **Daily use** options for the local macOS VM and the **Windows sign-in and tray** option. All four options are off by default:

| Setting | Config key | What it does |
| --- | --- | --- |
| Start the VM when MacRunner opens | `runtime.auto_start_vm` | Starts the local macOS VM when the MacRunner server starts, if the VM files are ready. If starting fails, MacRunner stays open and prints a warning. |
| Connect the display automatically | `runtime.auto_connect_display` | When the local VM is running, the browser page opens the display and switches to Overview once. A manual disconnect stays disconnected. Starting the VM again connects the display again. |
| Stop the VM when MacRunner exits | `runtime.stop_vm_on_exit` | Asks macOS to shut down cleanly when the MacRunner server stops with Ctrl+C, the tray **Exit MacRunner** item, or a normal stop signal, then waits up to the usual timeout before forcing the VM to stop. |
| Start MacRunner at Windows sign-in and keep it in the tray | `runtime.start_at_sign_in` | Adds a `MacRunner` value to `HKCU\Software\Microsoft\Windows\CurrentVersion\Run`. At sign-in, MacRunner starts without a browser window and shows a tray icon. The tray menu opens MacRunner or exits cleanly. Turn the setting off to remove the sign-in value. |

Click **Save changes** after you change these options. The Daily use options apply only to the local macOS VM mode. Auto-start runs when `macrunner serve` or the installed app starts; other CLI commands do not start the VM. Stop-on-exit runs only when the server exits cleanly. A forced kill or a PC power loss cannot run the cleanup, and the uninstaller stops the VM separately or asks you to stop it first. A clean VM stop can take up to about 40 seconds if macOS does not answer the shutdown request.

The Windows sign-in option is available on Windows only, in local VM mode and Remote Mac mode. Turn on **Start the VM when MacRunner opens** too if you want the VM to boot at sign-in. MacRunner does not open the browser at sign-in. Open the page from the tray icon when you want it; **Connect the display automatically** then connects the display. Closing the browser does not stop the server or the VM. Right-click the tray icon and choose **Exit MacRunner** to stop them cleanly. The tray icon and sign-in item update when you save. When the latest All apps run has failed apps, the tray icon shows a red count badge, the tooltip says the count in plain words, and the tray menu lists the count; the sidebar **Runtime** item shows the same count. A later passing run clears the badge. If the tray icon does not appear, restart MacRunner. If the install folder moves, save the setting again to repair the sign-in command. The uninstaller removes the sign-in value. `macrunner serve --tray` tests the tray from a console and skips the browser. On other systems the setting is disabled and `--tray` reports an error.

Run `macrunner verify-windows [--install-dir PATH]` on the Windows PC to check the sign-in setup. It reads the Run key, the install folder, and the tray start flag. It prints one plain line for each of the three checks and changes nothing. It exits with code 0 when all checks pass and with code 1 when one fails. Add `--fix` to repair a stale Run key or tray start flag. It prints a `FIXED` line for each change, and it makes no changes when another check still fails, such as a missing install folder. Add `--json` to print the checks, changes, and error state as JSON for support. The exact real-PC steps and the output to paste back are in `docs/VERIFICATION.md`.

### Let MacRunner manage apps inside macOS

Installing and launching apps in the VM uses SSH into `127.0.0.1:2222`, which QEMU forwards to port 22 in macOS. MacRunner logs in with keys only (no password prompt).

1. In macOS, open **System Settings → General → Sharing** and turn on **Remote Login**.
2. In MacRunner, open **Runtime → Mac login** and click **Create SSH key** (or run `macrunner runtime ssh-key`). MacRunner creates an ed25519 key in `<data folder>/ssh/macrunner_ed25519`, never overwrites an existing key, saves the private key path in Runtime settings, and shows the public key line.
3. Use the **First-boot guide** on the Runtime page. When **SSH key ready** is done, the **SSH online** step shows a copyable command with **Copy**. Run that command in Terminal inside macOS. It adds the public key to `~/.ssh/authorized_keys` and sets the file permissions. You can also add the public key line by hand.
4. In **Runtime → Mac login**, check the user name (default `macrunner`). The private key path is already saved by **Create SSH key**; change it only if you use a different key.
5. Click **Test connection** (or run `macrunner runtime test`). When it shows online, use **Install an app** and **Library** as usual.

The **First-boot guide** on the Runtime page is a live five-step flow: VM files ready, VM running, Display ready, SSH key ready, and SSH online. MacRunner checks each step from the live VM, display, SSH key, and SSH state, marks finished steps, and expands the current step with its buttons and copyable commands. You can also paste a public key that you made by hand.

**Launch from a stopped VM:** In local VM mode, **Launch** (or `macrunner launch <app>`) starts the macOS VM if it is stopped, waits up to 180 seconds for SSH, copies the app to the Mac if it is missing or changed, installs it, and opens it. The progress window shows the current step, copy percent, and bytes copied. Choose **Hide** to let the launch finish in the background; a toast shows when it ends. If SSH login is rejected or the VM stops, Launch stops early with a message. If SSH does not answer in 180 seconds, check that Remote Login is on in macOS and that the SSH user and key in Runtime settings are correct.

Without SSH, the VM screen still works and you can use macOS by hand, but MacRunner cannot copy apps into it.

### Copy text between this PC and macOS

Use the **Clipboard** button in the display toolbar, or press Ctrl+Shift+X (Command+Shift+X on a Mac), to send a long command, password, or license key to macOS, or to copy the Mac clipboard into the box.

To send text to the Mac:

1. Open the display and click **Clipboard**.
2. Paste or type the text in the box. Click **Paste from PC** to fill the box from this PC, or click the box and press Ctrl+V. The box accepts multiple lines and up to 64,000 characters.
3. Click **Send to Mac**, or press Ctrl+Enter (Command+Enter on a Mac).
4. Press Command+V in macOS.

To copy text from the Mac:

1. Click **Copy from Mac**. MacRunner reads the Mac clipboard over SSH with `pbpaste` and puts the text in the box.
2. Click in the box and press Ctrl+C (or Command+C) to copy the text to this PC.

The box clears after **Send to Mac** succeeds with SSH and when you close the panel. It keeps the text from **Copy from Mac** until you close the panel.

While the display is connected, MacRunner refreshes the cached Mac clipboard text over SSH every 3 seconds. The refresh stops when the display disconnects. **Copy from Mac** also reads the Mac clipboard again when you click it. A status line above the box shows when the Mac clipboard last refreshed. It shows a stale warning with the last refresh time if a refresh is slow or delayed for 9 seconds, and shows **Refresh failed** with the reason when the last refresh failed.

Click **Pause refresh** to stop the 3-second background refresh. The status line then shows **Refresh paused** with the last refresh time or the last error. The pause choice stays while the panel is open, including after you close and open the panel on the same display connection. Click **Resume refresh** to start the background refresh again. **Refresh now** reads the Mac clipboard at once, even while paused. If **Refresh now** fails, the status line shows **Refresh failed** with the reason. A new display connection clears the pause choice.

Every state the status line can show is saved to `<data folder>/clipboard_status.json` with the time of each change: waiting (`idle`), `fresh`, `stale`, `failed` (refresh failed), `paused`, and `paused_failed` (paused with a failure). The file has `state`, `line`, `changed_at`, `paused`, `last_refresh_at`, and `last_error`; `paused_at` and `error_at` record when the pause or failure started, and `history` keeps up to 20 state and error changes with their times. The panel sends each change to `POST /api/display/clipboard/status`. When a support bundle is made, MacRunner recomputes `state` and `line` for that moment, so `clipboard_status.json` in the bundle matches the line on the panel, including while paused or paused with a failure. If a fresh state becomes `stale` when the bundle is made, MacRunner records `stale` with that change time in `changed_at` and `history`.

To keep a short list, turn on **Keep recent clipboard history** in the panel. The list keeps the last 10 entries for the current display connection, newest first, and removes duplicates. Click an entry to put it in the box. Each entry has a delete button. Focus a history entry, then press Up or Down to select, Enter to load, and Delete to remove. Tab moves to the selected entry's delete button. A light outline stays visible on the focused item. Click **Clear history** to empty the list by hand. The list clears when the display disconnects. History is off by default. The entries are kept in memory only and are not saved. The on/off choice is saved in this browser.

MacRunner uses SSH for both directions, so the Mac must be online in SSH. If SSH is not ready, **Send to Mac** tries the display clipboard instead. This can work on a remote Mac with Screen Sharing, but the display clipboard replaces characters above Latin-1, such as emoji, with `?`, and it usually does not reach the local QEMU VM because macOS in the VM has no VNC clipboard agent. For **Copy from Mac**, if the 3-second SSH refresh read the clipboard before SSH failed, MacRunner uses that last SSH text and says so. Else it uses the last clipboard text sent by the display and warns that special characters may be missing or wrong. If the display has not sent clipboard text and no SSH refresh succeeded, **Copy from Mac** shows an error. If the text is missing, wrong, or does not paste, wait until **SSH online** is done in the first-boot guide and try again.

The text must not contain a null character or invalid Unicode, and it must not exceed 64,000 characters. Text to send must not be blank. The API serves `GET /api/display/clipboard` to read the Mac clipboard and returns `{"ok": true, "text": "...", "characters": N}`. It serves `POST /api/display/clipboard` with `{"text": "..."}` to write the Mac clipboard.

## 5. Remote Mac (optional secondary mode)

If you already have a real Mac (or another macOS VM), open **Runtime → Remote Mac**:

- On the Mac: turn on **Remote Login** (SSH) and **Screen Sharing** (VNC, port 5900 by default).
- In MacRunner, click **Create SSH key** in **Runtime → Mac login** (or run `macrunner runtime ssh-key`), then add the public key line to `~/.ssh/authorized_keys` on the Mac.
- In MacRunner: choose **Remote Mac**, enter the host, SSH port (22), user, private key path (saved by **Create SSH key**), VNC host/port, and save.
- Use **Test connection** to check.

The local QEMU VM is the default and does not need a second computer. Remote mode uses the OpenSSH client from Windows (`ssh.exe`, `scp.exe`); enable the **OpenSSH Client** optional feature if `macrunner doctor` says it is missing.

Remote screen sharing uses a local SSH tunnel: MacRunner forwards a loopback port on this PC to the Mac's Screen Sharing port through SSH. VNC traffic does not go over the network in clear text. The tunnel closes when MacRunner stops.

In remote mode, the **File transfer** card on the Runtime page can send one file to a folder in the Mac user's home (`MacRunner` by default), download a file from the Mac, or bring an installed app into the library. From a terminal, use:

```
macrunner send report.pdf --folder Downloads
macrunner receive ~/Documents/report.pdf -o report.pdf
macrunner mac-apps
macrunner return-app "Demo"
```

**Get app from Mac…** on the File transfer card opens a picker with the `.app` bundles in `/Applications` and `~/Applications` on the Mac, newest first. Choose an app and click **Bring app to library**. MacRunner streams the app folder over SSH as a compressed archive, checks every path, size, and link, extracts it in a temporary folder, and adds it to your library. The original app stays on the Mac. Large apps can take a few minutes. If the app has symbolic links and Windows does not allow MacRunner to create them, MacRunner copies the linked files and folders when it can (directory links become real folders) and shows a warning.

`macrunner mac-apps [--json]` lists the apps on the Mac. `macrunner return-app <app-name-or-path> [--json]` matches an app name (for example `Demo` or `Demo.app`) or takes a full `/Applications/Demo.app` path. The API also serves `GET /api/transfer/mac-apps` and `POST /api/transfer/mac-app` with `{"path": "/Applications/Demo.app"}`.

MacRunner also checks an app's minimum macOS version before launch. If the connected Mac has an older macOS version, launch stops and tells you which version the app needs.

### `.pkg`-only DMGs

Some DMGs contain only a `.pkg` installer and no `.app` bundle. MacRunner cannot unpack a `.pkg` on Windows. When it finds only a `.pkg` in a DMG, it shows a guide in the **Install an app** dialog:

1. Click **Copy DMG to Mac and open**. MacRunner uploads the DMG to `~/MacRunner/` on the Mac and opens it. In the local VM, click **Open display** to see the macOS desktop.
2. Run the `.pkg` installer in the macOS display.
3. Click **Get app from Mac** in the guide, choose the app that the `.pkg` installed, and click **Bring app to library**. The picker is also in **Install an app** and the Runtime **File transfer** card, so you can open the display, run the installer, and return later. On the command line, use `macrunner return-app <App>`.

A ZIP or `.app` build from the vendor installs in one step when one is available. The uploaded DMG stays in its upload session so the guide can be retried without sending the file again. On the command line, `macrunner install` prints the same steps and a hint to export the install log.

### Install logs

Each install attempt writes a persistent plain-text log to `<data folder>/logs/installs/`, next to a small `.json` metadata file. MacRunner keeps the newest 100 logs and limits each log to 512 KB; extra lines are dropped and the log ends with a truncation note. The log records the source name, each install step, the final status, the installed app, and the error code and message on failure. It never contains uploaded file contents, proxy passwords, SSH private keys, or the Apple OSK.

Install jobs are saved to `<data folder>/install_jobs.json` and launch jobs to `<data folder>/launch_jobs.json`. After a reload or restart, the progress window shows running jobs again. A job that was running when the server stopped shows as interrupted. When an install fails after the upload, click **Retry install** to start the same upload again without sending it again. Up to two dropped files install at once; other files wait. MacRunner checks free disk space with a 64 MiB reserve before it writes an upload chunk or copies an app, and stops with the needed and free space when the drive is too full.

- In the **Install an app** dialog, **Saved install logs** lists recent attempts with **Export install log** links. Failed jobs also show an export link.
- `macrunner logs [--limit N] [--json]` lists saved logs, newest first.
- `macrunner logs --export <id|latest> [-o FILE|-]` writes one log to `FILE`, or to the current folder if `-o` is omitted. Use `-o -` to print it.
- The API serves `GET /api/install/logs`, `GET /api/install/logs/<id>`, and `GET /api/install/logs/<id>/export`; the export response is a `.log` download.
- **Support bundle preview** on the Runtime page lists each file in the bundle with its size. It notes that secrets are hidden. Click **Download support bundle** in that card, or run `macrunner support-bundle [-o FILE]`, to save one redacted ZIP. Click **Open support folder** to save the ZIP in `<data folder>/support/` and open that folder on this PC. The ZIP has `README.txt`, `manifest.json`, `diagnostics.json`, `jobs.json`, `preflight.json`, `preflight_history.json`, `all_apps_history.json`, `all_apps_comparison.json`, `clipboard_status.json`, the setup log, the VM log, the launch log, and up to 10 recent install logs. `jobs.json` lists saved install jobs, launch jobs, queue items, and active transfers, and its manifest row has `install_count`, `launch_count`, `queue_count`, and `transfer_count`. `all_apps_history.json` has the last three All apps runs, newest first, with a `label` field of `All apps` or `Recheck`, and is `[]` when no run exists yet. `all_apps_comparison.json` has the new failures and fixed apps compared with the previous All apps run; on a first run it has `has_previous: false` and empty lists. The manifest lists every file with its size, and its `all_apps_history.json` row has `entry_count` with the number of runs; its `all_apps_comparison.json` row has `has_previous`, `new_failure_count`, and `fixed_count`. `clipboard_status.json` keeps every clipboard panel state with the time of each change, and the bundle recomputes its `state` and `line` at bundle time to match the panel. The API serves `GET /api/support/bundle/preview`, `GET /api/support/bundle`, and `POST /api/support/bundle/open-folder`.

### Readiness panel, Mac connection preflight, and install queue

In the **Readiness** panel on the Runtime page, use **Check for** to pick **All apps** or one app. Pick one app to include its macOS version, CPU type, and disk space limits. Click **Check all apps** for All apps, or **Check app** for one app. You can also run `macrunner preflight [app] [--json]`, `macrunner preflight --all [--json]`, and `macrunner preflight --recheck-failed [--json]`. The panel and the command run the same checks. `macrunner preflight --recheck-failed` runs only the apps that failed the last All apps run, even when a later single app check ran, uses one Mac probe, and prints the same lines as the **Recheck failed apps** button. The panel shows one `PASS` or `FAIL` badge and one short line for each check. Click **Copy report** to copy the latest plain Markdown text for `docs/VERIFICATION.md`. The panel keeps the last five reports, newest first. Each row shows the date, the app name or **All apps**, the Mac target, and the pass count. Click **Copy** on any row to copy that report with one click. MacRunner checks eight connection items and prints one plain result line for each:

- **Host reachable:** the Mac host and SSH port answer.
- **SSH login:** MacRunner logs in over SSH and confirms that the target is a Mac.
- **macOS version:** shows the macOS version.
- **Free disk space:** shows free space in the Mac user's home folder.
- **CPU type:** shows the CPU architecture and model.
- **Applications folder:** checks write access to `~/Applications/MacRunner`.
- **Clipboard copy (pbcopy):** checks that `pbcopy` is available over SSH.
- **Clipboard paste (pbpaste):** checks that `pbpaste` can read the Mac clipboard over SSH.

A failed line gives a clear reason. Checks that need SSH say that they did not run when SSH fails. If you give an app id, name, or bundle id, MacRunner also compares the app with the Mac. It checks the minimum macOS version, supported CPU architectures, and app size.

**All apps** runs one probe against the Mac target and checks every library app against those limits. The result shows a total at the top (`- Apps: 3 checked, 2 passed, 1 failed`), one `PASS` or `FAIL` line for each app, and a short **Failed apps** list with the reason for each failure. The **Failed apps** list has a **Recheck failed apps** button. It runs only the apps in that list with one Mac probe and saves one new All apps report. If an app now passes, its line shows PASS and it leaves the failed list. Single app checks, All apps, the failed list, and the report messages use one shared limit-evaluation helper, so the macOS version, free disk space, CPU, and missing-value wording is the same everywhere.

Above **Recent reports**, **All apps history** shows the last three All apps runs, newest first, as one compact clickable line each with the time, checked, passed, and failed counts. A line for a failed-app recheck is marked **Recheck**. Click a line to reopen that run; the result lines, failed list, and **Copy report** then use the reopened report. MacRunner keeps these runs in `<data folder>/all_apps_history.json`, reconciled with `preflight_history.json` so newer reports still appear.

The command exits with code 0 when all checks pass. It exits with code 1 when a check fails. For `macrunner preflight --recheck-failed`, exit code 0 means all rechecked apps pass, and exit code 1 means any still fail or there is no All apps run to read. On the Overview page, the **All apps readiness** card shows the latest All apps summary (time, checked, passed, failed), a **Recheck failed apps** button when apps failed that runs the recheck and opens the new report on Runtime, and one **Open full report** link that opens the latest All apps report. `GET /api/overview` includes `preflight.latest_all_apps` and `preflight.comparison`. The latest result is saved to `<data folder>/preflight.json` and included in the support bundle. It includes a `report` field with plain Markdown text for `docs/VERIFICATION.md`. The last five results are saved to `<data folder>/preflight_history.json`, newest first, and are included in the support bundle. The last three All apps runs are saved to `<data folder>/all_apps_history.json` and included in the support bundle with a `label` field (`All apps` or `Recheck`) and a manifest `entry_count`. The same comparison is included in the support bundle as `all_apps_comparison.json`; its manifest row has `has_previous`, `new_failure_count`, and `fixed_count`. `GET /api/runtime/preflight` returns the last `result`, the `history` list, the `all_apps_history` list, the `comparison`, and the `apps` list for the selector. `POST /api/runtime/preflight` with `{"app_id": "..."}` checks one app, `{"all_apps": true}` checks every library app, `{"all_apps": true, "recheck_failed": true}` rechecks the failed apps from the last All apps run, `{"all_apps": true, "app_ids": ["..."]}` checks only those apps as an All apps run, and an empty body runs the Mac connection checks alone. It returns the same fields. Recheck reads the last All apps run even when a later single app check ran. It returns `409` with `no_all_apps_report` when there is no All apps run to recheck, or `no_failed_apps` when the last All apps run had no failed apps. Each preflight run also updates the tray and sidebar readiness badge with the latest failed app count; a passing run clears it.

Open **Library** and click **Install on Mac** on an app card to add apps to the **Mac install queue**. The queue card is on the Library and Runtime pages. Each item shows its order, app name, status (**Waiting**, **Running**, **Done**, **Failed**, or **Canceled**), and reason. MacRunner installs one app at a time. It runs the Mac connection preflight with the app before each install starts. If preflight fails, the item becomes **Failed** and shows the failed check reason. A running item has **Cancel**. Cancel stops the install at the next safe point and marks the item **Canceled**. A failed or canceled item has **Retry**, which puts it back at the end of the waiting queue. Use **Pause queue** to stop waiting items from starting while a running install finishes. **Resume queue** continues in the saved order. Waiting items have up and down buttons to change which app installs next. You can remove waiting, done, failed, or canceled items. You cannot remove the item that is installing now; cancel it first.

The queue and its pause state are saved to `<data folder>/install_queue.json` and survive a MacRunner restart. Done, failed, and canceled items stay unless you prune them with `queue prune`. Waiting items start again when the queue is not paused. An item that was running goes back to **Waiting** and runs again. Each item saves its latest steps (up to 60) for `queue wait`, the API, and the queue card. A started item is linked to its install job and log (`job_id` and `log_id`, 16 lowercase hex or empty), so `jobs list`, `jobs show`, and `jobs wait` show the same steps and log export, and `jobs cancel <job-id>` also cancels the linked queue item. Retry and recovery of a running item clear old links before the next run starts; loaded done, failed, and canceled items keep their valid links for history. Hand-edited ids that are not 16 lowercase hex are ignored. The API serves `GET /api/install/queue`, `POST /api/install/queue` with `{"app_id": "..."}`, `POST /api/install/queue/pause` with `{"paused": true}` or `{"paused": false}`, `POST /api/install/queue/prune` with `{"finished": true}`, `DELETE /api/install/queue/<item-id>`, `POST /api/install/queue/<item-id>/cancel`, `POST /api/install/queue/<item-id>/retry`, and `POST /api/install/queue/<item-id>/move` with `{"direction": "up"}` or `{"direction": "down"}`. Install and launch jobs are served by `GET /api/install/jobs`, `GET /api/install/jobs/<id>`, `GET /api/launch/jobs`, `GET /api/launch/jobs/<id>`, `POST /api/install/jobs/<id>/cancel`, `POST /api/install/jobs/<id>/retry`, `POST /api/install/jobs/cancel-all`, `POST /api/install/jobs/clear`, `POST /api/launch/jobs/<id>/cancel`, `POST /api/launch/jobs/<id>/retry`, and `POST /api/launch/jobs/clear`. Job updates are served by the event stream `GET /api/jobs/stream?ids=<id1>,<id2>` or `GET /api/jobs/stream?all=1`; queue items use `GET /api/queue/stream?ids=<id>` or `GET /api/queue/stream?all=1` with `event: queue`, `event: end`, `event: missing`, and `event: closed`. Both streams use the same access-key check as the rest of the API, refuse cross-site browser requests, and send redacted JSON with an `id: <12 hex>-<16 hex>` field. They accept at most 50 ids of 16 lowercase hex characters. Unknown or other-scope ids return the same generic 404 `job_not_found` or `queue_item_not_found` with no details. A reconnect with `Last-Event-ID` replays missed frames for the same kind, scope, and watched ids (or `all=1`), up to 256 events and one hour old. A malformed, unknown, cross-kind, or out-of-scope `Last-Event-ID` gets a generic 400 `invalid_last_event_id` with no data; a request with no `Last-Event-ID` starts a fresh stream. Only encoded JSON after redaction goes into the replay buffer (secrets known at record time are removed before storage), and each replayed payload is redacted again with the current config before sending. The server allows 16 open streams at once; stream 17 gets a generic 429 `too_many_streams`, and a slot frees after a stream closes. `GET /api/health` includes `scope`, `role`, `read_only`, and `streams`. Job and queue streams use one shared SSE runner (`_handle_stream` and `_stream_events`). Each active or recent stream row has `kind`, `active`, `wait_seconds`, `reason`, `job_count`, and `item_count`; see the metric meanings below. Every refused stream request is counted once under its error code, including auth, origin, method, id, replay, and stream-limit refusals. A stream whose socket write blocks for 10 seconds ends with reason `slow_reader` and frees its slot. A revoked or rotated key ends its open stream with `event: closed` and reason `key_revoked` or `key_changed` on the next poll.

On the command line, use `macrunner queue list`, `macrunner queue add <app>`, `macrunner queue wait <item-id> [--timeout SECONDS]`, `macrunner queue retry <item-id>`, `macrunner queue cancel <item-id>`, `macrunner queue remove <item-id> --yes`, `macrunner queue prune --finished --yes`, `macrunner queue pause [--off|--resume]`, and `macrunner queue move <item-id> up|down`. `queue wait` follows a waiting or running item to its install result, streams each new step to standard error, and exits 0 when done or 1 when the item fails, is canceled, or the timeout ends first. A timeout does not cancel the install. `queue wait` works with the running server and from the local queue file when MacRunner is not running. With the running server it follows `/api/queue/stream`, reconnects with `Last-Event-ID` like `jobs wait`, and falls back to polling when the stream is unavailable; local queue wait uses the same `jobwait.py` wait loop. With `--json`, it prints `{"ok": true, "item": {...}}` or an error envelope with code `queue_wait_timeout`, `install_failed`, or `install_canceled`. On success, `queue wait` prints `Job: <job-id>` and `Log export: macrunner logs --export <log-id> -o install.log` for a linked item, and `--json` adds `log_export` with `log_id`, `url`, and `command`. On failure or cancel, it prints the same `Install log: <log-id>` export line as `jobs wait`, and its `--json` error envelope includes `job_id`, `log_id`, and `log_export`. `queue remove` needs `--yes`, removes only a waiting item, and refuses a running item. `queue prune` needs `--finished` and `--yes`, removes only done, failed, and canceled items, reports the removed count, and keeps waiting and running items. `queue cancel` keeps its existing behavior: it cancels a running item or removes a waiting item without a flag. Queue commands talk to the running MacRunner server, so start MacRunner first. `queue remove`, `queue prune`, and `queue wait` also work from the local queue file when MacRunner is not running. Without a running server the other queue commands exit 1 with `server_not_running`. `macrunner queue list` prints each item id. `macrunner queue cancel` stops the running item at the next safe point or removes a waiting item. Add `--json` to any queue command for JSON output that matches the API. Run `macrunner queue --help` for command help.

The **Saved job history** card on the Runtime page lists recent install jobs and launch jobs, newest first. Each row shows the app or file name, finish time, status, and error message when a job failed. Running jobs appear too. **Refresh** reloads both lists. **Clear history** asks for confirmation, then removes finished jobs from `install_jobs.json` or `launch_jobs.json`. Running jobs stay in the list. Upload sessions and installed apps are not changed. `POST /api/install/jobs/clear` and `POST /api/launch/jobs/clear` return `{"ok": true, "cleared": n, "kept": m, "jobs": [...]}`.

From the command line, `macrunner jobs list [--kind all|install|launch] [--json]` prints the same saved jobs. `macrunner jobs show <id> [--json]` prints one job's steps, result, error, and install log export command and URL. It hides access keys, tokens, passwords, and local full paths before output. `macrunner jobs wait <id> [<id> ...] [--all] [--timeout SECONDS] [--json]` follows one or more install or launch jobs in parallel. With several ids or `--all`, it prints one result line per job on standard output and streams new steps to standard error with a `[<id>]` prefix. It exits 0 when every job is done and exits 1 when any job fails, is canceled, or the timeout ends first. A timeout stops only the wait and does not cancel running jobs. Press Ctrl+C to stop waiting with exit code 130; jobs keep running. With `--json`, single-id output keeps `{ok, job}`, and multi-id or `--all` output prints one clean JSON object `{ok, jobs, failures, error}` on standard output. The steps, job JSON, and final error hide access keys, tokens, passwords, and local full paths. `macrunner jobs wait`, `macrunner install`, and `macrunner launch` use the server event stream, reconnect with `Last-Event-ID` up to two times after a dropped connection so missed steps arrive once, clear the id and reconnect fresh after `invalid_last_event_id`, and fall back to polling when the server has no stream or returns 429 `too_many_streams`. Wait state, generic wait, install, launch, and queue polling, batch ingest, stream reading, reconnect, and polling fallback live in one module, `macrunner/jobwait.py`, shared by server and local waits with the same exit codes and output shape. `macrunner jobs clear --yes [--kind all|install|launch] [--json]` removes finished jobs, keeps running jobs, and reports how many finished jobs it removed. `jobs clear` needs `--yes`. `macrunner jobs retry <id> [--json]` retries a failed install job with its saved upload, or a failed or canceled launch job with its saved app and settings. It refuses a running install or launch. `macrunner jobs cancel <id> --yes [--json]` cancels one running install or launch job. It needs `--yes`, refuses a finished job, and never cancels a job that is not running. When MacRunner is running, `jobs` uses the running server. When MacRunner is not running, `jobs` uses the local job files and managers directly.

### Job event stream security notes

- **Risk:** steps, queue progress, logs, job JSON, and the event stream could leak tokens, passwords, OSKs, proxy passwords, or local full paths. **Fix:** the server redacts job JSON, queue snapshots, install log lists and content, install log exports, VM and setup logs, diagnostics log fields, support bundle log and job files, and every `event: job` payload. Remote Mac paths such as `/Applications/...` and `~/...` stay readable. The CLI redacts again. Every value in the config `secrets` object is redacted whatever its key name is, including list entries, covering live job and queue stream frames, snapshots, wait output, `/api/health`, the in-memory replay buffer, and reconnect responses. Scoped access-key values from `access_keys.json` and the saved server key are also redacted in those paths. The replay buffer stores only encoded JSON after redaction; secrets configured at record time are removed before storage, and each replayed payload is redacted again with the current config before sending. Support bundle tests cover an unkeyed config secret in the launch log, an install log, and job JSON. Opaque `session_id` values stay in job JSON so retry and the UI still work. Raw log files on disk stay unchanged. **Not tested:** secrets in free text with no recognizable key name and not in config, environment variables, or the access-key files cannot be detected; a secret added to config only after an event was recorded may sit in the in-memory replay buffer until replay redacts it; files read directly from the data folder are outside this protection; and secrets embedded in uploaded app files or binary logs were not tested.
- **Risk:** the stream could bypass access control or reveal whether an unknown job is an install or launch job, and `Last-Event-ID` replay could show another job's steps. **Fix:** both event streams use the same access-key check as the rest of the API before reading `Last-Event-ID`, refuse cross-site browser requests, validate ids, cap a stream at 50 ids, and return a generic 404 `job_not_found` or `queue_item_not_found` with no details for an unknown or other-scope id. The server checks the event id format, kind, and scope, finds it in the replay buffer, and requires its target id to be in the current stream's watched ids (or `all=1`). A malformed, unknown, cross-kind, or out-of-scope id gets a generic 400 `invalid_last_event_id` with no data; replay returns only events for the same kind, scope, and watched ids. **Not tested:** non-browser clients without an `Origin` header are allowed, as with the rest of the API, and a reverse proxy that strips or changes origin headers was not tested.
- **Risk:** one access key could see every job, log, queue item, or stream, and a crafted request, query parameter, header, or old stream id could widen its scope. **Fix:** existing setups keep one full-scope key in `server_state.json`. Extra scoped keys live in `<data folder>/access_keys.json` as `{"keys":[{"key":"...","scope":"team-a"}]}`; the primary key still has full scope `*`. Each job, log, and queue item saves the scope of the key that started it, and old records without a scope belong to full scope only. A scoped key sees only its own jobs, logs, queue items, and stream items; `all=1` filters to its scope, and cross-scope reads, cancellation, retry, move, remove, and log export return the same generic 404 as an unknown id. Scope comes only from the authenticated key. Scope fields in the query string, request body, or extra headers are ignored, and a new queue item or job is tagged with the key's own scope. Duplicate-app checks are per scope, so another scope's queued app does not block a key or reveal that item. Other admin routes return a generic 403 `access_denied`. Replay checks entry kind, scope, anchor id, and watched ids, so an old job or queue event id never widens a scope or crosses kinds. Live reload, roles, the scoped workspace, and the audit log are covered in the scoped-access security notes below. **Not tested:** more than one full-scope key; hand-edited records with invalid scope text, which are never widened and load as inaccessible empty scope; and cross-scope timing or ordering beyond the scope-filter tests.
- **Risk:** a hand-edited queue file or linked id could start an install the user did not choose or point at an arbitrary path or job. **Fix:** `queue add` and `queue retry` resolve the app in the library and reject unknown apps. The worker reads the library again before each item; an app removed from the library, or an item copied into `install_queue.json` by hand, fails with `The app is no longer in the library.` without starting preflight or an install. Duplicate waiting or running apps are refused, and a paused queue does not start waiting items. `job_id` and `log_id` must be 16 lowercase hex on load and output; invalid values are cleared and ignored, and links are server-generated ids used through the existing job and log APIs, not file paths. Retry and recovery of a running item clear old links; loaded done, failed, and canceled items keep valid links. A scoped key only sees and changes queue items in its own scope; the full-scope key sees all items. **Not tested:** a valid-looking 16 hex id typed by hand can point at another job or log in the same scope, and a scoped key trying to use a hand-edited queue item with invalid scope text was not tested beyond rejecting the invalid scope on load. Concurrent changes to the library file while a queue worker starts the same item were not tested.
- **Risk:** many open or timed-out streams could exhaust the server and stop a real install. **Fix:** the server caps active streams at 16 and its request queue at 64; stream 17 gets 429 `too_many_streams` with no job details, and clients fall back to polling. A client timeout closes the stream response and reader thread, the server detects the closed socket on its next poll and ends the handler, the active stream count drops, and slots are reused. Streams also end at the one-hour limit and emit `event: closed`. Queue wait timeouts leave the install running and cap HTTP request timeouts to the remaining deadline; the local queue wait closes its context. The load test holds 16 streams open, gets 429 for number 17, completes a real install job, checks `/api/health`, and checks that process file descriptors return near the baseline after close. A slow-reader timeout is 10 seconds per socket write, and the test covers a client that connects with a small receive buffer and never reads: the stream ends with `slow_reader`, its slot frees, and a new stream works. **Not tested:** counts on Windows rather than Linux, long soaks beyond the one-hour limit, a client that reads one byte at a time slowly, and a host whose OS file-descriptor limit is lower than the stream cap plus normal server use.

### Scoped keys, roles, audit log, and stream metrics

**Stream metric meanings.** The same fields appear in `/api/health` under `streams`:

- `active`: stream slots open now.
- `max_concurrent`: stream slot limit (16 by default).
- `opened_total`: accepted streams that got a slot since start.
- `closed_total`: streams that ended since start.
- `refused_total`: rejected stream requests, counted once each.
- `refused_reasons`: rejected request counts keyed by error code (`too_many_streams`, `job_not_found`, `queue_item_not_found`, `invalid_last_event_id`, `access_denied`, `bad_request`, and other error codes).
- `streams`: up to 50 recent closed rows plus active rows. Each row has `id`, `kind` (`job` or `queue`), `active`, `job_count`, `item_count`, `wait_seconds` (open time for active rows, total lifetime for closed rows), and `reason`. `job_count` is the number of visible job targets in the stream's scope at the last poll; `item_count` is the number of visible queue items in its scope at the last poll. The other count is 0. `reason` is empty while active, or the close reason: `done`, `missing`, `stream_limit`, `client_closed`, `slow_reader`, `server_stopping`, `key_revoked`, `key_changed`, or `closed`.

**Audit log.** `<data folder>/access_audit.json` (mode `0600`, newest 1,000 entries) records scoped actions with `time`, `scope`, `role`, `key_id`, `action`, `result`, and `status`. It logs scoped non-GET/HEAD requests including denied attempts, failed scoped GETs, and stream close results. It never stores key values, query strings, or headers. Owner actions and successful plain GET reads are not recorded, and stream reads are recorded when the stream closes. `GET /api/audit?limit=N` and `macrunner access audit [--limit N] [--json]` show entries newest first for the full owner key only; scoped keys get 403 `access_denied`.

**Scoped-access security notes:**

- **Risk:** another local user could read `access_keys.json`, or a bad key file could load partial keys or keep old keys active. **Fix:** on POSIX, the CLI writes the file atomically with mode `0600`; the strict loader fails closed on group/other permission bits, a different owner, a symlink or non-regular file, malformed JSON, a missing list, an invalid or full scope, an invalid role, or duplicate keys or ids. On any file error or missing file the server drops all extra scoped keys; the primary key still works. Server logs use only a generic rejection reason and never a key value. **Not tested:** Windows ACL enforcement (the test host is Linux; `os.chmod` on Windows does not set a full ACL, and the POSIX permission check is skipped there), a local administrator or root reading the file, read-only or network-share data folders, and a file change racing the stat-and-read window.
- **Risk:** a revoked or rotated key could keep reading an already-open SSE stream. **Fix:** the server reloads the key file on every request and every stream poll (about 0.2 seconds). Each stream records a fingerprint of the opening key, never the key value, and checks that grant before any replay frame is sent. If the key is gone (revoked, rotated, deleted file, or failed-closed file), the stream sends `event: closed` with reason `key_revoked` and ends; if the same key's scope or role changed, it sends `key_changed` and ends. The slot is freed and the reason is in stream metrics. **Not tested:** latency below one poll interval, frames already buffered in the socket before the next poll, multiple server processes, and streams opened through the static test-only `scoped_keys` override.
- **Risk:** a read-only key could start, cancel, or retry work, or a scoped browser could show admin panels that fail with 403 errors. **Fix:** roles are checked before route handling: read-only keys allow only GET/HEAD and SSE GET routes, and every POST/DELETE gets 403 `access_denied` without touching jobs or the queue. The web client reads its scope and role from `/api/health`, skips all admin boot requests for scoped keys, hides admin navigation, renders the scoped workspace, and omits action buttons for read-only keys. **Not tested:** a real browser visual, keyboard, screen-reader, and responsive pass for the scoped workspace (only static wiring and backend role tests ran here); more granular roles than operator/read-only.
- **Risk:** scoped actions might not be recorded, or the audit file could leak key values or another scope's name. **Fix:** the audit file records `time`, `scope`, `role`, `key_id`, `action`, `result`, and `status` for scoped actions, with no key values, query strings, or headers. `GET /api/audit` and `macrunner access audit` are full-owner only; scoped keys never receive audit entries. **Not tested:** tamper-evident or remote log shipping, concurrent writers from more than one server process, retention beyond 1,000 entries, and records lost if the process stops during an atomic write.
- **Risk:** a metric, error, or log line could show a key value or another scope's name to a scoped key. **Fix:** `/api/health` returns only the caller's `scope`, `role`, and `read_only`; stream metrics contain no scope or key fields; cross-scope errors are the generic 404/403 messages; redaction includes every known key value; the unhandled-error log line uses only the path, never the query string, and server logs contain no key values or scope names. **Not tested:** logs written directly to disk by other tools, reverse-proxy logs, and secrets or scope names that a user puts inside app names, job steps, or free text.
- **Risk:** separate job and queue SSE loops could drift apart or report wrong per-stream counts. **Fix:** both endpoints use the one `_handle_stream` / `_stream_events` runner, with per-kind callbacks for fetch, redaction, active state, and counts. Active and closed metrics rows carry `job_count` and `item_count` in the stream's visible scope. **Not tested:** long soaks beyond the one-hour stream limit, Windows timing, and count changes between poll ticks.

For shell completion in bash, run `eval "$(macrunner completion bash)"`. For zsh, load the completion system first when it is not loaded: `autoload -Uz compinit && compinit`, then run `eval "$(macrunner completion zsh)"`. For PowerShell 7.2 or newer, run `macrunner completion powershell | Out-String | Invoke-Expression`. To keep completion in new shells, add the matching line to `~/.bashrc`, after `compinit` in `~/.zshrc`, or to `$PROFILE` in PowerShell. Completion offers command names, subcommands, flags, choices such as `--kind` (`all`, `install`, `launch`), saved job and queue item ids, and library app names for `launch`, `quit`, `remove`, `preflight`, and `queue add`. It reads local files only (`library.json`, `install_jobs.json`, `launch_jobs.json`, and `install_queue.json`) and does not call the server or the network. It returns no candidates when a file is missing or invalid. Set `MACRUNNER_PYTHON` if the printed Python path is not valid.

## 6. VM disk backups

Use **VM disk backups** on the Runtime page, or the command line, to save a copy of the macOS disk before you update macOS or make a major change:

```
macrunner vm backup create [--label "Before update"]
macrunner vm backup list [--json]
macrunner vm backup restore <id>
macrunner vm backup remove <id>
```

- Backups go to `<data folder>/vm/backups/<id>/` with the disk copy and a `meta.json` file.
- Stop the VM and wait for setup to finish before you create or restore a backup. MacRunner refuses with a clear message if either is active.
- **Checksums:** When MacRunner creates a backup, it records the SHA-256 checksum of the backup disk in `meta.json`. Before a restore changes anything, MacRunner reads the backup disk and checks the checksum. If the file is damaged or changed, the restore stops with a checksum error before it makes a safety backup or changes the current disk. Backups from an older MacRunner version have no saved checksum. The app marks them **No checksum**, and MacRunner refuses to restore them because it cannot verify them. Create a new backup instead.
- **Progress and cancel:** The Runtime card shows a progress bar, byte progress, and a **Cancel** button while a backup or restore runs. **Cancel** stops the copy or checksum check and removes temporary files. On the command line, `macrunner vm backup create` and `macrunner vm backup restore` print progress; press Ctrl+C to cancel safely.
- **Free-space checks:** MacRunner checks free space before it starts. A backup needs room for the full disk copy. A restore needs room for the automatic safety backup and for the temporary restore copy; if both are on the same drive, MacRunner counts both. If space is low, MacRunner stops before it changes the disk and shows how much space is needed and free.
- **Retention and storage controls:** In **Runtime settings → Managed macOS VM**, set **Backups to keep** (default 5, 0 keeps all) and **Backup storage limit (GB)** (0 means no limit). After a successful backup or restore, MacRunner removes the oldest other backups until the count and storage limits are met. It never removes the new or restored backup or the restore safety backup. If a new backup alone is larger than the storage limit, or a restore plus its safety backup cannot fit, MacRunner refuses before it copies or changes the disk. Raise the limit to allow that action; deleting old backups cannot make it fit. The backup card and `macrunner vm backup list` show backup use, free drive space, the retention count, the storage limit, and a checksum column. If backups already exceed a lowered limit, the card warns you; delete old backups or raise the limit.
- **Restore** replaces the current macOS disk with the backup. Before it replaces the disk, MacRunner saves the current disk as an automatic safety backup labeled `Before restore <id>`. You can delete that safety backup later. If you cancel a restore, the current disk is not changed and a completed safety backup is kept.
- The current disk format must match the backup format. MacRunner refuses a restore when they differ.
- Backups copy the whole disk, so they can be large. Use retention and the storage limit to control disk use, or delete backups you no longer need.
- **Sleep:** On Windows, a backup or restore keeps the PC awake until it finishes. The running VM also keeps the PC awake until the VM stops. MacRunner releases the power request when none of these is active, and Windows can sleep again. A small background helper watches the VM process and keeps its request even if you close the MacRunner window. The screen can still turn off.

### Disk maintenance

The **VM disk** card on the Runtime page shows the disk path, format, virtual size, real size on disk, and free space. Stop the VM first, then you can:

- **Check** the qcow2 disk for errors (`macrunner vm disk-check`).
- **Compact** a qcow2 disk to reclaim unused space (`macrunner vm disk-compact`). MacRunner keeps the original until the new file is complete.
- **Resize** a qcow2 or raw disk to a larger virtual size in GB, from 32 to 1024 (`macrunner vm disk-resize 120`). Resizing only grows the disk. After you start macOS again, open Disk Utility and grow the APFS container to use the new space.

These actions use the same VM operation lock as setup, start, stop, and backups, so they cannot run while the VM is running or another VM action is active.

### Free disk space

Open the **Data folder** card on the Runtime page or run `macrunner cleanup`. MacRunner lists only safe disposable files: the setup download cache, old setup staging, abandoned upload sessions (older than 24 hours), old install staging, old removal trash, and old temporary files. Select the items to remove, or run `macrunner cleanup --clean` (optionally with `--ids tools-cache stale-tmp`). The same card lists active upload sessions with their size, age, and expiry time, plus **Remove now** to delete a session and its files. The size, age, and expiry text refresh in place, so focus and the scroll position stay. A status region announces the changed age and expiry text to screen readers. After **Remove now** removes a row, focus moves to the next **Remove now** button, or to **Refresh** when no rows remain. An abandoned upload session has **Resume** beside **Remove now**. **Resume** asks for the same file or folder, checks the name and size, and sends only the missing bytes. Cleanup skips in-use sessions and reports the count and names in one line. During an upload, the client holds a server-side lease that renews while the tab is open and expires after 20 seconds without renewal, so another tab or a direct delete request cannot remove the active upload. A session used by a running install or transfer job shows **In use** with the job name, progress, and **Cancel**; **Remove now** stays disabled until the job finishes. A second tab sees **In use** while another tab holds the lease, then **Remove now** returns when the lease expires, is released, or the job ends. **Cancel** asks for confirmation and answers at once. It stops the job at the next safe point, including during a copy, app inspection, library save, or the final remote move, then cleans up and frees the session. When two or more install jobs use sessions, the card shows one progress line for all of them and **Cancel all**. **Cancel all** asks for confirmation, then stops each job and frees its session. MacRunner checks free disk space before it writes an upload chunk or copies an app and keeps a 64 MiB reserve. It stops with the needed and free space when the drive is too full. Installed apps, macOS disks, backups, SSH keys, and settings are never listed or removed.

## 7. Troubleshooting

| Problem | Fix |
| --- | --- |
| `smoke-test.cmd` reports a FAIL | Read the **Fix:** line under that check. For WHPX, run the `dism` command as administrator and restart. For Python, run `install.cmd` again. For VM setup, click **Prepare macOS VM**. A 7-Zip warning before setup is normal; VM setup downloads 7-Zip when it needs it. |
| Setup stops with “Setup needs attention” or free disk space error | Free at least 6 GB on the drive that holds the MacRunner data folder, then try setup again. The setup card and dialog show the failed check and the fix. |
| Backup or restore stops with a free disk space message | Free the amount shown in the message on the drive that holds the MacRunner data folder or the VM disk, then try again. A restore needs room for both the safety backup and the temporary copy. If you cancel a restore, the current disk stays unchanged. |
| Restore stops with a SHA-256 checksum or “No checksum” message | The backup file is damaged, changed, or was made by an older MacRunner version without a saved checksum. The current disk is not changed. Keep the damaged backup if you need it, create a new backup of the current disk, or use another backup that has a checksum. |
| Backup or restore stops with a backup storage limit message | Raise **Backup storage limit (GB)** in Runtime settings. A new backup must fit under the limit by itself, and a restore must fit together with its automatic safety backup, so deleting old backups cannot make those fit. After a successful backup or restore, MacRunner removes the oldest other backups to meet the limit. |
| `macrunner doctor` says QEMU is missing | In the app, open Runtime and click **Prepare macOS VM**. The installer does not bundle QEMU. |
| Setup stops with a 7-Zip message | Check your Internet connection and click **Try setup again**. On Windows, MacRunner downloads a checked 7-Zip 26.06 copy into `tools/7zip/` automatically; a verified download is reused if unpacking failed. If the download keeps failing, install 7-Zip from 7-zip.org or set `MACRUNNER_7Z` to the full path of `7z.exe`. |
| QEMU exits at once with a WHPX or accelerator error | Turn on **Windows Hypervisor Platform**, check that virtualization is enabled in the BIOS/UEFI, and restart. On a PC without WHPX you can set the accelerator to `tcg` in Runtime settings; it is much slower. |
| Setup fails at the recovery step | Check your Internet connection and try again. Apple's server occasionally returns errors; verified parts are kept and the download resumes. Choosing another macOS version also works. |
| First boot shows a black screen or shell prompt | Wait a minute. If nothing changes, read the **QEMU log** at the bottom of the Runtime page. Make sure the OpenCore image, OVMF files, recovery image, disk, and OSK all show ready in Doctor. |
| macOS installer does not list a disk | In Disk Utility use **View → Show All Devices**, select the QEMU HARDDISK, and erase it as APFS with GUID Partition Map. |
| Setup says the disk is not qcow2 | MacRunner will never delete an existing disk. Rename or move that `macOS.qcow2` file, then run setup again. |
| VM starts but MacRunner says SSH is offline | Inside macOS, turn on Remote Login, add your public key to `~/.ssh/authorized_keys`, and set the user and key path in Runtime → Mac login. |
| Text from **Clipboard** does not paste or has `?`, or **Copy from Mac** shows no text or the wrong text | Try again after SSH is online. The display clipboard fallback usually does not reach the local VM and replaces some special characters with `?`, so use SSH. For **Send to Mac**, press Command+V inside macOS. For **Copy from Mac**, press Ctrl+C in the box. |
| Recent clipboard history is empty after reconnect | The history list clears when the display disconnects. Turn on **Keep recent clipboard history** again after you reconnect the display. |
| Stop VM waits, then says macOS did not shut down in time | macOS did not answer the clean shutdown request within the timeout, so MacRunner forced the VM to stop. Save your work before you stop, or confirm the shutdown dialog in the display. Use `macrunner vm stop --timeout SECONDS` to change the wait. |
| Browser does not open the app | Run `macrunner serve` in a terminal to print and open the full access link for the running server. Do not omit the `?key=...` part. If port 3000 is busy, run `macrunner serve --port 3001`. |
| Need to start over with downloads | Run setup with **Download everything again** (`macrunner vm setup --force`) or delete the files under `%LOCALAPPDATA%\MacRunner\tools\cache` and `%LOCALAPPDATA%\MacRunner\vm` except `macOS.qcow2` and `backups`. You can also delete `%LOCALAPPDATA%\MacRunner\tools\7zip` to make setup download 7-Zip again. |
| Setup cannot connect on a restricted network | Set an HTTP proxy in **Runtime → Downloads and proxy** and check the proxy URL, user name, and password. HTTPS downloads use CONNECT through the proxy. Check the bypass list if a download should go direct. If the PC has no Internet access, use **Import VM files** with existing VM files. |
| Import VM files says files are missing or the disk is not qcow2 | Select a folder that contains `macOS.qcow2` (a qcow2 disk), `OpenCore.img`, `BaseSystem.img`, QEMU, and OVMF firmware, or a MacRunner data folder with `vm\` and `tools\qemu\`. MacRunner does not delete or replace files during import. |
| Auto-start does not start the VM | Check that **Start the VM when MacRunner opens** is on, the mode is **On this PC**, and VM setup is ready. Read the warning in the MacRunner window or `%LOCALAPPDATA%\MacRunner\logs\server.log`. If you start at sign-in, also confirm **Start MacRunner at Windows sign-in and keep it in the tray** is on. |
| No tray icon after sign-in | Restart MacRunner, or sign out of Windows and sign in again. Confirm **Start MacRunner at Windows sign-in and keep it in the tray** is on. Run `reg query "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v MacRunner` and check that the command points to this install folder. To test the tray directly, run `macrunner serve --tray --no-browser`. |
| Tray badge does not show, update, or clear | Confirm the latest All apps run has failed apps and that the tray icon is on (turn on **Start MacRunner at Windows sign-in and keep it in the tray**, save, or run `macrunner serve --tray --no-browser`). Wait 5 seconds: MacRunner retries a failed tray update every 2 seconds. Restarting Windows Explorer reloads the icon and badge. For the full real-PC check, follow the tray badge checklist in [VERIFICATION.md](VERIFICATION.md). |
| The sign-in item is still there after you turn the setting off | Save the runtime settings again. If the entry stays, delete the `MacRunner` value under `HKCU\Software\Microsoft\Windows\CurrentVersion\Run` in Registry Editor, or run the uninstaller. |
| `macrunner verify-windows` fails | Read the three `PASS` or `FAIL` lines. `FAIL Run key` means the sign-in value is missing or points at another folder: run `macrunner verify-windows --fix` or turn the sign-in setting off and on, then save. `FAIL Install folder` means the install files are missing: run `install.cmd` again. `FAIL Tray start flag` means the setting is off or the Run command lacks `--tray --no-browser`: run `macrunner verify-windows --fix` or save the sign-in setting again. `--fix` makes no changes when another check still fails, or when `config.json` is damaged. Add `--install-dir PATH` if MacRunner is installed in another folder, and `--json` for machine-readable output. |
| A DMG contains only a `.pkg` installer | Follow the guide in the install dialog: click **Copy DMG to Mac and open**, run the `.pkg` in the macOS display, then click **Get app from Mac** and choose the installed app (or run `macrunner return-app <App>`). A ZIP or `.app` build from the vendor is faster when available. |
| Need details about a failed install | Open **Saved install logs** in the **Install an app** dialog, or run `macrunner logs --export latest -o -` and read the saved steps and error code. |
| An install or upload stops with a free disk space message | Free the amount shown in the message on the drive that holds the MacRunner data folder, then try again. MacRunner keeps a 64 MiB reserve and stops an upload chunk or install copy before it fills the drive. A failed install keeps its saved upload so **Retry install** can start it again without another upload. |
| Launch says SSH did not answer within 180 seconds | Wait for macOS to finish booting, then check that Remote Login is on in macOS and that the SSH user and key in Runtime settings are correct. Click **Test connection** on the Runtime page. |
| Launch says the VM stopped before SSH became ready | Start the VM again from Runtime or the display, then click **Launch** again. Check the QEMU log if the VM keeps stopping. |
| The VM did not stop when MacRunner exited | Stop-on-exit runs on a normal server stop, such as Ctrl+C or a stop signal. A forced kill cannot run cleanup. Stop the VM with **Stop VM** or `macrunner vm stop` instead. |

The QEMU command preview and the QEMU log in Runtime both hide the OSK automatically. For support, click **Copy diagnostics** on the Runtime page or run `macrunner diagnostics`. The report hides the OSK, proxy password, private SSH keys, and uploaded files. The **Support bundle preview** on the Runtime page shows the files, sizes, and manifest entry before download. It notes that secrets are hidden. For one file with all logs, the latest `preflight.json`, the last five reports in `preflight_history.json`, the last three All apps runs in `all_apps_history.json` (each labeled `All apps` or `Recheck`), the new failures and fixed apps in `all_apps_comparison.json`, the last clipboard status in `clipboard_status.json`, and a `manifest.json` that lists every file, its `entry_count` for `all_apps_history.json`, and its counts for `all_apps_comparison.json`, click **Download support bundle** or run `macrunner support-bundle`. Click **Open support folder** to save the ZIP in the data folder's `support` folder and open it. The ZIP hides these secrets, the access key, and URL key values.

## 8. Uninstall

Open **Settings → Apps → MacRunner → Uninstall**, or run `uninstall.cmd` from the Start Menu or the folder you installed from.

- The uninstaller stops the MacRunner app, including a server started with the `macrunner` command on the MacRunner port (3000, or `MACRUNNER_PORT` if set). If the macOS VM is running, it first asks MacRunner to stop the VM cleanly. If that fails, stop the VM in the app before uninstalling, or use `uninstall.cmd -Force` (may lose unsaved work inside macOS).
- It removes shortcuts, the `macrunner` PATH entry, the Settings → Apps entry, and the program files. If a file is still locked, it removes the folder after the uninstall window closes. If the folder is still there after a few seconds, delete it yourself.
- `uninstall.cmd` closes without waiting for a key press when it succeeds. It waits for a key press only on errors, unless `MACRUNNER_NO_PAUSE=1` is set.
- Your apps, macOS disk, downloads, and settings stay in `%LOCALAPPDATA%\MacRunner` unless you pass `-PurgeData`:
  ```
  uninstall.cmd -PurgeData
  ```
  Before deleting with `-PurgeData`, the uninstaller checks that the folder looks like MacRunner data and is not a protected folder. If the check fails, it removes nothing. Deleting data cannot be undone.

## 9. Where things are stored

```
%LOCALAPPDATA%\MacRunner\
  config.json            settings (Apple OSK, proxy password, and daily-use options)
  server_state.json      running web server PID, port, and current access key
  preflight.json         latest Mac connection preflight result (also in the support bundle)
  preflight_history.json last five readiness reports, newest first (also in the support bundle)
  all_apps_history.json  last three All apps runs, newest first, labeled in the support bundle
  (support bundle only) all_apps_comparison.json  new failures and fixed apps compared with the previous All apps run
  clipboard_status.json  last clipboard panel read or send result (also in the support bundle)
  support\               saved support bundles from Open support folder
  install_queue.json     saved Mac install queue and item states
  install_jobs.json      saved install jobs, states, and retry links
  launch_jobs.json       saved launch jobs and cancel state
  vm_state.json          PID of a running QEMU process, while it runs
  apps\                  installed app records and icons
  ssh\
    macrunner_ed25519    private SSH key (stays on this PC)
    macrunner_ed25519.pub  public SSH key line
  vm\
    OpenCore.img         FAT32 OpenCore boot disk
    OpenCore\            unpacked copy of the same EFI files
    OVMF_VARS.fd         UEFI variable store
    BaseSystem.img       raw macOS recovery image
    BaseSystem.dmg.part  verified pieces kept while a recovery download is unfinished
    recovery.json        macOS version, product ID, verification state
    macOS.qcow2          the macOS disk (your data)
    setup_state.json     setup progress and recent log lines
    operation.lock       shared VM operation lock for the app and terminal commands
    power_watch.lock     lock held by the helper that keeps Windows awake while the VM runs
    backups\
      <backup-id>\
        disk.qcow2       copy of the macOS disk
        meta.json        backup name, date, size, and disk format
  tools\
    qemu\                QEMU for Windows
    cache\               downloaded archives (reused by setup)
  logs\                  app, QEMU, and launch logs
    server.log           installed app server log and access link
    launch.log           app launch log (newest 512 KB kept)
    qemu.log             current QEMU VM log
    installs\            saved install logs (newest 100, 512 KB each)
      <id>.log           plain-text install log (export this file)
      <id>.json          log metadata (source, status, app, error)
```
