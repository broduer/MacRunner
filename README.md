# MacRunner

MacRunner lets you install and run macOS apps from Windows. It keeps a library of `.dmg`, `.zip`, and `.app` sources and runs them inside a real macOS virtual machine on your PC, built on QEMU. A real Mac over SSH is available as an optional second mode.

> **Important:** Mac apps need macOS. MacRunner does not run macOS binaries directly on Windows. The local mode boots macOS in a QEMU virtual machine and brings only the screen and input to Windows. Apple's software license permits macOS on Apple-branded hardware only. You are responsible for using macOS in line with Apple's terms.

## Quick start (Windows 10 or 11, 64-bit)

1. Download or clone this folder and extract it if it is a ZIP file.
2. Double-click **`install.cmd`**. The installer works for your user and does not need administrator rights. It:
   - copies MacRunner to `%LOCALAPPDATA%\Programs\MacRunner`;
   - finds Python 3.10 or newer, or installs Python 3.12 for you with winget;
   - adds a `macrunner` command to your user PATH and an uninstall entry to Windows Settings → Apps;
   - creates Start Menu and desktop shortcuts;
   - checks for 7-Zip (needed to unpack QEMU and read DMG files) and tries winget when it is available; if 7-Zip is still missing, VM setup downloads a checked copy automatically;
   - installs `smoke-test.cmd`, which checks Python, 7-Zip, WHPX, and VM setup readiness;
   - starts MacRunner and opens its private access link in your browser. The link has a random access key for this run.
3. Open **Runtime** and click **Prepare macOS VM**. Choose a macOS version and disk size, then click **Prepare macOS VM**. Setup runs in the background and takes about 1 GB of downloads on the first run. On a restricted network, set an HTTP proxy in **Runtime → Downloads and proxy** first. With no network, use **Import VM files** in the same dialog to select existing MacRunner VM files.
4. When setup finishes, click **Start VM**, then **Connect to display**. The first boot shows the OpenCore boot menu: choose the macOS installer entry to open **macOS Recovery**. In Disk Utility, erase the largest disk (the QEMU HARDDISK) as APFS with GUID Partition Map, then install macOS.
5. After macOS starts, create your macOS user (for example `macrunner`). Turn on **Remote Login** in System Settings → General → Sharing and add your SSH public key to `~/.ssh/authorized_keys` inside the VM. Set the same user name and your private key path in Runtime → Mac login.
6. Drop a `.dmg`, `.zip`, or `.app` onto **Install an app**. Start it from **Library**.

### Requirements

- Windows 10 or 11, 64-bit, with hardware virtualization turned on in the BIOS/UEFI.
- **Windows Hypervisor Platform** turned on. In an administrator terminal:
  ```
  dism /online /enable-feature /featurename:HypervisorPlatform /all /norestart
  ```
  Then restart your PC. You can also use **Turn Windows features on or off**. Run `macrunner doctor` to check your PC.
- 8 GB of RAM or more (the VM uses 8 GB and 4 CPU cores by default).
- About 20 GB of free disk space. The 80 GB QEMU disk grows only as macOS uses it.
- Internet access for the first setup: QEMU is about 190 MB, 7-Zip is about 2 MB if 7-Zip is missing, and the Apple recovery image is about 750 MB. On a restricted network, use an HTTP proxy; with no network, import existing VM files instead.

### Check your PC with the smoke test

Run **`smoke-test.cmd`** from the MacRunner folder, or `%LOCALAPPDATA%\Programs\MacRunner\smoke-test.cmd` after install. It checks:

- Windows 10 or 11, 64-bit;
- Python 3.10 or newer and the MacRunner program files;
- 7-Zip (or a warning that VM setup can download it automatically);
- Windows Hypervisor Platform (WHPX);
- VM setup readiness: QEMU, OpenCore, macOS recovery image, disk, OVMF firmware, and the Apple OSK.

Every check prints **PASS**, **WARN**, or **FAIL**, with a **Fix:** line for each failure. Warnings do not fail the test. The exit code is 0 only when no check fails. Set `MACRUNNER_NO_PAUSE=1` to stop `smoke-test.cmd` from waiting for a key press.

## What automatic VM setup does

The **Prepare macOS VM** button (or `macrunner vm setup`) runs these steps:

1. **QEMU:** on Windows, if 7-Zip is missing, setup first downloads the official 7-Zip 26.06 x64 MSI (about 2 MB) from the official 7-Zip GitHub release (with a 7-zip.org fallback), checks its SHA-256, and unpacks `7z.exe` and `7z.dll` into `<data folder>/tools/7zip/` with Windows Installer. It needs no administrator rights and no winget. A working copy in `tools/7zip/` is checked when setup runs; a broken copy is downloaded again. Setup then uses a QEMU that is already installed on your PC (your saved QEMU folder, `C:\Program Files\qemu`, or `PATH`) or the copy MacRunner prepared earlier. If it finds none, it downloads the newest QEMU Windows build from `qemu.weilnetz.de` (with a pinned fallback), checks its SHA-512, and unpacks `qemu-system-x86_64.exe`, `qemu-img.exe`, the DLLs, and `share/` with 7-Zip.
2. **OpenCore boot disk:** downloads OpenCore 1.0.8, Lilu 1.7.2, VirtualSMC 1.3.8, and WhateverGreen 1.7.1 (all checked with SHA-256), builds a `config.plist` from OpenCore's official sample, adds a small `AppleMCEReporterDisabler.kext`, and writes a 32.75 MiB FAT32 `OpenCore.img`. It also creates the matching `OVMF_VARS.fd` for QEMU's OVMF firmware.
3. **macOS recovery image:** asks Apple's public recovery service for macOS Sonoma (14), Sequoia (15), or Tahoe (26), verifies Apple's chunk-list signature and every chunk's SHA-256, then converts `BaseSystem.dmg` to the raw `BaseSystem.img` that QEMU needs. Each complete chunk is saved as it passes its SHA-256 check, so an interrupted download keeps its verified pieces and resumes instead of starting the whole image again.
4. **Disk:** creates a sparse qcow2 disk when one does not exist. Setup never deletes or erases an existing macOS disk, even with **Download everything again** (`--force`).
5. **Settings:** switches the runtime to **On this PC**, saves every path, and sets the default Apple SMC OSK if you have not set your own. A custom OSK is always kept, the OSK is never shown in command previews or logs, and running setup again keeps it. Changing the macOS version downloads only the new recovery image.

Progress, logs, and errors are shown in the app and in `macrunner vm setup-status`. You can close the window while setup runs, cancel it, or run it again later; finished downloads are reused, and verified pieces of an interrupted macOS recovery download are kept for the next run. On Windows, MacRunner asks Windows to stay awake while setup, a backup or restore, or the VM is active, then releases the request when all are idle. This blocks automatic sleep only; the screen can still turn off. To change options after setup, open the setup dialog, expand **Setup details, options, and log**, pick the options, and click **Prepare again**. Stop the VM first: setup refuses to run while the VM is on.

Before setup starts, MacRunner runs readiness checks: free disk space, memory, CPU cores, accelerator, and 7-Zip. Low disk space stops setup with a clear fix. Other warnings appear in the setup card and dialog and do not stop setup. On Windows, missing 7-Zip is not a warning because setup downloads a checked copy during the QEMU step. If that download or check fails, setup stops and shows the error. A verified MSI is reused if unpacking or startup fails, and an interrupted transfer resumes from its partial file when the server supports it. The macOS recovery download also resumes from its verified chunks when the server supports byte ranges; if the server does not, the saved verified chunks are still kept and checked again.

## Restricted networks and offline import

### HTTP proxy for setup downloads

Open **Runtime → Downloads and proxy** and set:

- **HTTP proxy URL:** `http://host:port`. Only HTTP proxy URLs are supported. HTTPS downloads use CONNECT through the same proxy. Do not put a user name or password in the URL.
- **Proxy user name** and **proxy password:** optional. Set both, or leave both empty. The password is stored only in your local `config.json`, is hidden from settings, diagnostics, and logs, and is kept when you leave the password field empty while saving other settings. Tick **Remove the saved proxy password and user name** to clear the saved credentials.
- **Proxy bypass list:** optional host names, IP addresses, or suffixes that connect directly, separated by commas or spaces, such as `localhost, 127.0.0.1, .corp.example`. `*` bypasses the proxy for all hosts.

This proxy is used for QEMU, 7-Zip, OpenCore, and Apple recovery image downloads. With no proxy URL, MacRunner uses the normal system network settings.

### Import existing VM files (offline setup)

When this PC has no Internet access, use VM files that already exist on this PC or a local drive:

1. Open **Runtime → Prepare macOS VM**.
2. In **Already have VM files?**, enter the folder path and click **Import VM files**.
3. Or run:
   ```
   python -m macrunner vm import "C:\VMs\MacRunner" --macos sonoma --json
   ```

The folder can be:

- a MacRunner data folder with `vm\` and `tools\qemu\`, or
- a VM folder with `macOS.qcow2`, `OpenCore.img`, `BaseSystem.img`, optional `OVMF_CODE.fd` and `OVMF_VARS.fd`, and QEMU in a sibling `tools\qemu\` or `qemu\` folder (or installed on the PC).

MacRunner checks the files, uses them in place, and does not copy, move, delete, or download them. It verifies that `macOS.qcow2` is a qcow2 disk, saves absolute paths in `config.json`, sets the default Apple OSK if none is set, and creates `OVMF_VARS.fd` in `<data folder>\vm` if the folder has none. Setup becomes ready at once. The VM must be stopped, and no setup, backup, restore, or other VM operation can be active. The macOS version comes from `--macos` (or the selected version in the dialog), then `vm\recovery.json`, then the saved version, then macOS Sonoma.

## Optional: Remote Mac

Open **Runtime → Remote Mac** to use a real Mac or another macOS VM instead of the local VM. MacRunner uses the OpenSSH client (`ssh`, `scp`) with key login (it never asks for a password) and connects to Screen Sharing/VNC on port 5900 by default. Set the host, SSH port, user, private key path, and VNC port in Runtime.

In remote mode, the Mac screen always goes through an SSH local-port tunnel on `127.0.0.1`, so VNC traffic stays inside SSH. The tunnel starts when the display is needed and stops when MacRunner exits or the server closes. If Remote Login is off or the tunnel cannot open, the display panel shows the reason.

Before launch, MacRunner also compares the app's minimum macOS version with the connected Mac's version. If the app needs a newer macOS, launch stops with a clear message instead of opening a broken app.

## SSH key and first-boot guide

In **Runtime → Mac login**, click **Create SSH key** (or run `macrunner runtime ssh-key`). MacRunner creates an ed25519 key in `<data folder>/ssh/macrunner_ed25519`, never overwrites an existing key, saves the private key path in Runtime settings, and shows the public key line.

The **First-boot guide** on the Runtime page is a live five-step flow: VM files ready, VM running, Display ready, SSH key ready, and SSH online. MacRunner checks the VM, display, SSH key, and SSH connection after each status refresh, marks finished steps, and expands the current step. The current step shows its buttons and copyable commands: `macrunner vm setup`, `macrunner vm start`, `macrunner runtime ssh-key`, a command that adds the public key to `~/.ssh/authorized_keys` inside macOS, and `macrunner runtime test`. Click **Copy** to put a command on the clipboard, then paste it into a terminal on this PC or inside macOS. If a configured key already logs in over SSH, the guide counts SSH as online.

## Stopping the macOS VM

**Stop VM** (or `macrunner vm stop`) first asks macOS to shut down cleanly with an ACPI power-button event. MacRunner waits up to 30 seconds for macOS and QEMU to exit. If the VM does not exit in time, MacRunner sends QEMU a quit command, waits up to 3 seconds, and then force-kills QEMU if needed. The forced fallback can add a few more seconds for QEMU control connection timeouts and process exit, so a full stop can take about 40 seconds. macOS can show a confirmation dialog or ignore the request while an installer or app is busy; the timeout then ends the wait. Use `macrunner vm stop --timeout SECONDS` (0 to 300) to change the clean-shutdown wait. `--timeout 0` sends the shutdown request and forces the VM to stop at once if it does not exit immediately. A forced stop can lose unsaved work inside macOS, so save your work first.

## Daily-use settings

In **Runtime**, the **Daily use** card has three options for the local macOS VM. The **Windows sign-in and tray** card has one option. All four are off by default:

| Setting | Config key | What it does |
| --- | --- | --- |
| Start the VM when MacRunner opens | `runtime.auto_start_vm` | When the MacRunner server starts, it starts the local macOS VM if the VM files are ready. If starting fails, MacRunner stays open and prints a warning. |
| Connect the display automatically | `runtime.auto_connect_display` | When the local VM is running, the MacRunner page opens the display and switches to Overview once. If you disconnect by hand, it stays disconnected. Starting the VM again connects the display again. |
| Stop the VM when MacRunner exits | `runtime.stop_vm_on_exit` | When the MacRunner server stops with Ctrl+C, the tray **Exit MacRunner** item, or a normal stop signal, it asks macOS to shut down cleanly and waits up to the usual timeout before forcing the VM to stop. |
| Start MacRunner at Windows sign-in and keep it in the tray | `runtime.start_at_sign_in` | Adds a `MacRunner` value to the current user's Windows `Run` key. At sign-in, MacRunner starts without a browser window and shows a tray icon. The tray menu opens MacRunner or exits cleanly. Open MacRunner from the tray when you want the page; the display connects automatically when that option is on. Closing the browser does not stop MacRunner or the VM. Turn the setting off to remove the sign-in value. |

The Daily use options apply only to the local macOS VM mode. Auto-start runs only when `macrunner serve` (or the installed app) starts; other CLI commands do not start the VM. Stop-on-exit needs a clean server exit. A forced kill, closing a crashed process, or a PC power loss cannot run the cleanup. The uninstaller stops the VM separately or asks you to stop it first. A clean VM stop can take up to about 40 seconds if macOS does not answer the shutdown request.

The Windows sign-in option is available on Windows only, in local VM mode and Remote Mac mode. With **Start the VM when MacRunner opens** also on, the VM starts at sign-in. MacRunner does not open the browser at sign-in; the tray keeps the server and VM ready. Click the tray icon, or right-click it and choose **Open MacRunner**, to open the page. Right-click and choose **Exit MacRunner** for a clean stop. Turn on **Stop the VM when MacRunner exits** to stop the VM with that exit. The tray icon and sign-in item update when you save. If the tray icon does not appear, restart MacRunner. If the install folder moves, save the setting again to repair the sign-in command. The uninstaller removes the sign-in value. `macrunner serve --tray` shows the tray icon from a console and skips the browser. On other systems the setting is disabled and `--tray` reports an error.

When the latest All apps run has failed apps, the tray icon shows a small red count badge. Its tooltip says the count in plain words, for example `MacRunner - click to open - 2 failed apps in the latest All apps run`, and the tray menu shows the same count. The **Runtime** item in the sidebar also shows the count. The badge clears when a later All apps run has no failures. For the real Windows tray badge check, including icon reload, retry after a failed refresh, tooltip text, menu count, and cleanup, follow the tray badge checklist in `docs/VERIFICATION.md`.

Run `macrunner verify-windows` on the Windows PC to check the sign-in setup. It reads the Run key, the install folder, and the tray start flag. It prints three plain lines, one for each check, and changes nothing. It exits with code 0 when all three checks pass and with code 1 when one fails. Add `--install-dir PATH` if MacRunner is installed in another folder. Add `--fix` to repair a stale Run key or tray start flag. `--fix` prints one `FIXED` line for each change it makes, and it makes no changes when another check still fails, such as a missing install folder. Add `--json` to print the checks and changes as JSON for support. The real-PC steps are in `docs/VERIFICATION.md`.

## VM disk backups

The **VM disk backups** card on the Runtime page (or `macrunner vm backup ...`) copies the stopped macOS disk to `<data folder>/vm/backups/<id>/`. Create, list, restore, and delete backups from the card or the command line. Backups need the VM to be stopped and setup idle.

The app and terminal commands share one VM operation lock at `<data folder>/vm/operation.lock`. VM start, stop, setup, backup, restore, and backup removal cannot run at the same time from two MacRunner processes. If another process is doing one of these actions, MacRunner refuses the new action with a clear message. The operating system releases the lock when the action ends or if the process stops.

- **Checksums:** MacRunner records a SHA-256 checksum for each new backup in `meta.json`. Before a restore changes anything, MacRunner reads the backup again and checks the checksum. If the file is damaged or was changed, the restore stops with a clear error, and the current disk and backups stay as they were. A failed check makes no safety backup. Backups made by an older version that have no saved checksum cannot be verified; the card marks them **No checksum**, and MacRunner refuses to restore them. Create a new backup instead.
- **Progress and cancel:** The Runtime card shows a progress bar, byte progress, and a **Cancel** button while a backup or restore runs. Cancel stops the copy or checksum check and removes temporary files. `macrunner vm backup create` and `macrunner vm backup restore` show progress on the command line; press Ctrl+C to cancel safely.
- **Free-space checks:** Before a copy starts, MacRunner checks free space on the drive that holds the target. A restore checks for both the automatic safety backup and the temporary restore copy. If space is low, MacRunner stops before it changes the disk and shows how much space is needed and free.
- **Retention and storage controls:** In **Runtime settings**, set **Backups to keep** (default 5, 0 keeps all) and **Backup storage limit (GB)** (0 means no limit). After a successful backup or restore, MacRunner removes the oldest other backups until it meets both limits. The new or restored backup and the restore safety backup are always kept. If a new backup cannot fit under the storage limit, or a restore cannot fit with its safety backup, MacRunner refuses before it copies or changes the disk. The backup card and `macrunner vm backup list` show total backup use, free space on the drive, the retention count, the storage limit, and a checksum status for each backup.
- **Restore** replaces the macOS disk with the backup and first saves the current disk as an automatic safety backup. If you cancel a restore, the current disk is not changed and a completed safety backup is kept. The disk format must match the backup. A full backup can be large because it copies the whole disk.
- **Sleep:** On Windows, MacRunner keeps the PC awake while a backup or restore runs and lets Windows sleep again when the operation finishes. The running VM also keeps Windows awake until the VM stops, even if the MacRunner window is closed. A small background helper watches the VM process and releases the request when the VM stops.

## VM disk maintenance

The **VM disk** card on the Runtime page (or `macrunner vm disk-info | disk-check | disk-compact | disk-resize`) shows the virtual size, real size on disk, and free space. Check and compact need the VM to be stopped. Resize grows a stopped qcow2 or raw disk to a larger size in GB (32 to 1024) and never shrinks it. After a resize, macOS still needs Disk Utility or `diskutil` inside the guest to grow its APFS container into the new space.

## Uploads and install progress

App uploads use resumable chunks. If the connection drops, MacRunner asks the server how many bytes it already has and continues from that offset. **Cancel upload** stops the transfer and deletes the partial upload session. To continue a saved upload after a reload or restart, open **Runtime → Data folder**, find the upload row, click **Resume**, and choose the same file or folder. An abandoned row also has **Remove now**. A row in use by a running job keeps its progress and **Cancel** button.

MacRunner installs up to two dropped files at once. Other files wait and start as a worker becomes free. While jobs run, **Hide** closes the progress window and the jobs continue in the background. The install dialog shows live progress and steps until the app is in the library.

Install jobs are saved to `<data folder>/install_jobs.json`. After a page reload or server restart, the dialog shows the running job again. A job that was running when the server stopped shows as interrupted. When an install fails after the upload, the dialog keeps the saved upload and shows **Retry install**. Retry starts the install again without another upload. A `.pkg`-only DMG still uses the copy guide and is not retryable. **Cancel all** stops every running install job and frees its upload session.

MacRunner checks free disk space before it starts an upload chunk or an install copy. It keeps a 64 MiB reserve. Uploads return HTTP 507 with `insufficient_space` when the drive is too full. Installs stop with the needed and free space before they copy. The CLI `macrunner install` also runs the job as a background job with the same cancel support.

## Launching apps

In local VM mode, **Launch** (or `macrunner launch <app>`) starts the macOS VM when it is stopped, waits for SSH, copies the app to the Mac when it is missing or changed, installs it, and opens it. The web UI opens a progress window with the current step, the copy percent, and the bytes copied. Choose **Hide** to keep the launch running while you use another page; a toast shows when it finishes. Choose **Cancel launch** to stop the launch at the next safe point, including during VM start, SSH wait, the app archive, the copy to the Mac, or the final open step. Launch jobs are saved to `<data folder>/launch_jobs.json`. After a reload, the progress window returns for a running launch; a launch that was running when the server stopped shows as interrupted. The command line prints the same steps and copy progress, and Ctrl+C cancels safely.

Launch waits up to 180 seconds for SSH after the VM starts. It stops early when SSH login is rejected or when the VM stops before SSH is ready. If SSH does not answer in time, Launch shows a message about Remote Login and the SSH user and key in Runtime settings. A VM that is already running waits for SSH in the same way. Remote Mac mode still needs the Mac to be online; Launch does not start a remote Mac.

## Clipboard in the Mac display

Open the display and click **Clipboard** in the display toolbar, or press Ctrl+Shift+X (Command+Shift+X on a Mac). The panel sends text to the Mac and copies text from the Mac.

To send text to the Mac, paste or type it in the box. Click **Send to Mac**, or press Ctrl+Enter (Command+Enter on a Mac). With SSH, MacRunner copies the text to the Mac clipboard exactly, including long text and special characters. Then press Command+V in macOS.

To copy text from the Mac, click **Copy from Mac**. MacRunner reads the Mac clipboard over SSH with `pbpaste` and puts the text in the box. Click in the box and press Ctrl+C (or Command+C) to copy it to this PC. The box keeps the text until you close the panel. While the display is connected, MacRunner refreshes the cached Mac clipboard text over SSH every 3 seconds. The refresh stops when the display disconnects. **Copy from Mac** also reads the Mac clipboard again when you click it.

A small status line above the box shows when the Mac clipboard last refreshed, such as **Mac clipboard refreshed just now** or **Mac clipboard refreshed 4s ago**. If a refresh is slow or delayed for 9 seconds, it changes to a stale message with the last refresh time. If the last refresh failed, it shows **Refresh failed** and the reason, such as an SSH login error. This shows a stale or broken refresh before you click **Copy from Mac**.

Click **Pause refresh** to stop the 3-second background refresh. The status line shows **Refresh paused** with the last refresh time or the last error. The pause choice stays while the panel is open, including after you close and open the panel on the same display connection. Click **Resume refresh** to start the background refresh again. **Refresh now** reads the Mac clipboard at once, even while paused, and updates the cached text and status line. If **Refresh now** fails, the status line shows **Refresh failed** with the reason. A new display connection clears the pause choice.

Every state the status line can show is saved to `<data folder>/clipboard_status.json` with the time of each change: waiting (`idle`), `fresh`, `stale`, `failed` (refresh failed), `paused`, and `paused_failed` (paused with a failure). The file has `state`, `line`, `changed_at`, `paused`, `last_refresh_at`, and `last_error`; `paused_at` and `error_at` record when the pause or failure started, and `history` keeps up to 20 state and error changes with their times. The panel sends each change to `POST /api/display/clipboard/status`. When a support bundle is made, MacRunner recomputes `state` and `line` for that moment, so `clipboard_status.json` in the bundle matches the line on the panel, including while paused or paused with a failure. If a fresh state becomes `stale` when the bundle is made, MacRunner records `stale` with that change time in `changed_at` and `history`.

Click **Paste from PC** to fill the text box from the clipboard on this PC. If the browser blocks clipboard access, click the text box and press Ctrl+V. The text box accepts multiple lines and up to 64,000 characters. Text to send must not be blank. In both directions, the text must not contain a null character or invalid Unicode. The box clears after **Send to Mac** succeeds with SSH and when you close the panel.

To keep a short list, turn on **Keep recent clipboard history** in the panel. The list keeps the last 10 entries for the current display connection, newest first, and removes duplicates. Click an entry to put it in the box. Each entry has a delete button. Focus a history entry, then press Up or Down to select, Enter to load, and Delete to remove. Tab moves to the selected entry's delete button. A light outline stays around the focused item as you move through the list. Click **Clear history** to empty the list by hand. The list clears when the display disconnects. History is off by default. The entries are kept in memory only and are not saved. The on/off choice is saved in this browser.

If SSH is not ready, **Send to Mac** tries the display clipboard instead. This can work on a remote Mac with Screen Sharing. The display clipboard replaces characters above Latin-1, such as emoji, with `?`. It usually does not reach the local QEMU VM. For **Copy from Mac**, if the 3-second SSH refresh read the clipboard before SSH failed, MacRunner uses that last SSH text and says so. Else it uses the last clipboard text sent by the display and warns that special characters may be missing or wrong. If the display has not sent clipboard text and no SSH refresh succeeded, **Copy from Mac** shows an error. If the text is missing, wrong, or does not paste, wait until SSH is online and try again.

The API serves `GET /api/display/clipboard` to read the Mac clipboard. The response is `{"ok": true, "text": "...", "characters": N}`. It serves `POST /api/display/clipboard` with `{"text": "..."}` to write the Mac clipboard. The response is `{"ok": true, "characters": N}`. Both directions reject null characters, invalid Unicode, and text longer than 64,000 characters.

## Readiness panel and Mac connection preflight

In the **Readiness** panel on the Runtime page, use **Check for** to pick **All apps** or one app. Pick one app to include its macOS version, CPU type, and disk space limits. Click **Check all apps** for All apps, or **Check app** for one app. The panel runs the same checks as `macrunner preflight [app] [--json]`, `macrunner preflight --all [--json]`, and `macrunner preflight --recheck-failed [--json]`. Each check shows a `PASS` or `FAIL` badge with one short line and a clear reason. Click **Copy report** to copy plain Markdown text with the date, target, result, and one checklist line per check. You can paste that report into `docs/VERIFICATION.md`. The command prints the same checks as one plain line each:

- **Host reachable:** the Mac host and SSH port answer.
- **SSH login:** MacRunner logs in over SSH and confirms that the target is a Mac.
- **macOS version:** shows the macOS version. With an app argument, it also checks the app's minimum macOS version.
- **Free disk space:** shows free space in the Mac user's home folder. With an app argument, it checks that the app fits.
- **CPU type:** shows the CPU architecture and model. With an app argument, it checks the app's supported architectures.
- **Applications folder:** checks that MacRunner can write to `~/Applications/MacRunner`, where it saves installed apps.
- **Clipboard copy (pbcopy):** checks that `pbcopy` is available over SSH. It does not change the Mac clipboard.
- **Clipboard paste (pbpaste):** checks that `pbpaste` is available and can read the Mac clipboard over SSH.

**All apps** runs one probe against the Mac target and checks every library app against its minimum macOS version, CPU architectures, and app size. The result has a total at the top (`- Apps: 3 checked, 2 passed, 1 failed`), one PASS or FAIL line per app, and a short **Failed apps** list with the reason for each failure. The panel shows the same total and failed list. One All apps run is saved as one entry in the report history. On the **Overview** page, the **All apps readiness** card shows the latest All apps summary: the time, checked, passed, and failed counts. When apps failed, it has a **Recheck failed apps** button that runs the failed-app recheck and opens the new report in **Readiness** on Runtime. It also has one **Open full report** link that opens the latest All apps report in the Readiness panel. The same card compares the latest All apps run with the previous All apps run: it shows one line for each new failure and one line for each app that got fixed. A first run says `First All apps run. Run it again to compare changes.` and a run with no changes says `No changes since the previous All apps run.` The sidebar **Runtime** item and the tray icon show the failed app count until a run passes. The Readiness and Overview readiness code lives in `readiness.js`; both paths use one shared submit and recheck helper.

The **Failed apps** list has a **Recheck failed apps** button. It runs only the apps in that list with one Mac probe and saves one new All apps report. If an app now passes, its line shows PASS and it leaves the failed list. The single app check, All apps, the failed list, and the report messages use one shared limit-evaluation helper, so the macOS version, free disk space, CPU, and missing-value wording is the same everywhere. For example, a disk failure says `This app needs 50.0 MB free. The Mac has 10.0 MB free.` in every place.

From the command line, run `macrunner preflight --recheck-failed` to do the same failed-app recheck. It runs only the apps that failed the last All apps run, even when a later single app check ran, with one Mac probe and prints the same lines as the button. It exits with code 0 when all now pass and code 1 when any still fail. When there is no All apps run to read, it prints a message and exits with code 1.

Above **Recent reports**, a compact **All apps history** section shows the last three All apps runs, newest first, as one clickable line each with the time, checked, passed, and failed counts. A line for a failed-app recheck is marked **Recheck**. Click a line to reopen that run in the panel; the result lines, failed list, and **Copy report** then use the reopened report. MacRunner keeps these runs in `<data folder>/all_apps_history.json`, reconciled with `preflight_history.json` so newer reports still appear.

The panel keeps the last five reports, newest first. Each row shows the date, the app name or **All apps**, the Mac target, and the pass count. Click **Copy** on any row to copy that report with one click.

The command exits with code 0 when every check passes. It exits with code 1 when a check fails. For `macrunner preflight --recheck-failed`, exit code 0 means all rechecked apps pass, and exit code 1 means any still fail or no All apps run exists. The latest result is saved to `<data folder>/preflight.json` and includes a `report` field with the same Markdown report text. It is included in the support bundle as `preflight.json`. The last five results are saved to `<data folder>/preflight_history.json`, newest first, and the last three All apps runs are saved to `<data folder>/all_apps_history.json`. `GET /api/runtime/preflight` returns the last `result`, the `history` list, the `all_apps_history` list, the `comparison`, and the `apps` list for the selector. `POST /api/runtime/preflight` runs a new check and returns the same fields with the new result. The JSON body can be `{"app_id": "..."}` to check one app, `{"all_apps": true}` to check every library app with one Mac target, `{"all_apps": true, "recheck_failed": true}` to recheck the failed apps from the last All apps run, `{"all_apps": true, "app_ids": ["..."]}` to check only those apps as an All apps run, or empty for the Mac connection checks alone. Recheck reads the last All apps run even when a later single app check ran. It returns `409` with `no_all_apps_report` when there is no All apps run to recheck, or `no_failed_apps` when the last All apps run had no failed apps. `GET /api/overview` includes `preflight.latest_all_apps` and `preflight.comparison`. The comparison has `has_previous`, `latest_generated_at`, `previous_generated_at`, `new_failures` (each with `id`, `name`, and `reason`), `fixed` (each with `id` and `name`), and `lines`. The same comparison is saved in the support bundle as `all_apps_comparison.json`; its manifest row has `has_previous`, `new_failure_count`, and `fixed_count`. Each preflight run updates the tray and sidebar readiness badge with the latest failed app count, and a passing run clears it.

## Install queue

Open **Library** and click **Install on Mac** on an app card. This adds the app to the **Mac install queue** for the same Mac. The queue card is on the Library and Runtime pages. It shows each item in order with **Waiting**, **Running**, **Done**, **Failed**, or **Canceled** and its reason. A running item has a **Cancel** button. Cancel stops the install at the next safe point and marks the item **Canceled**. A failed or canceled item has **Retry**, which puts it back at the end of the waiting queue.

Use **Pause queue** to stop waiting items from starting. A running install finishes. **Resume queue** continues in the saved order. Waiting items have up and down buttons to change which app installs next.

From the command line, `macrunner queue list`, `queue add <app>`, `queue wait <item-id> [--timeout SECONDS]`, `queue retry <item-id>`, `queue cancel <item-id>`, `queue remove <item-id> --yes`, `queue prune --finished --yes`, `queue pause [--off|--resume]`, and `queue move <item-id> up|down` run the same queue actions. `queue wait` follows a waiting or running item to its install result, streams each new step to standard error, and uses the same exit codes as `jobs wait`: 0 when done, 1 when the item fails, is canceled, or the timeout ends first. A timeout stops only the wait and does not cancel the install. It works with the running server and from the local queue file when MacRunner is not running. Each queue item keeps its latest steps (up to 60) so `queue wait`, the API, and the queue card can show progress. A started item is also linked to its install job id and install log id (`job_id` and `log_id` in the queue JSON). The job appears in `jobs list`, `jobs show`, and `jobs wait` with the same steps and log export, and the log appears in `macrunner logs`. On success, `queue wait` prints `Job: <job-id>` and `Log export: macrunner logs --export <log-id> -o install.log`; with `--json` it adds `log_export` with `log_id`, `url`, and `command`. On failure or cancel, `queue wait` prints the same `Install log: <log-id>` export line as `jobs wait`, and its `--json` error envelope includes `job_id`, `log_id`, and `log_export`. A failed or canceled item links to its failed job and log. `macrunner jobs cancel <job-id>` also cancels the linked queue item. Retry and restart recovery of a running item clear the old links before the next run starts; loaded done, failed, and canceled items keep their valid links for history. With `--json`, `queue wait` prints the final redacted item as `{"ok": true, "item": {...}}`, or an error envelope with code `queue_wait_timeout`, `install_failed`, or `install_canceled`. `queue remove` needs `--yes`, removes only a waiting item, and refuses a running item. `queue prune` needs `--finished` and `--yes`, removes only done, failed, and canceled items, reports the removed count, and keeps waiting and running items. `queue cancel` keeps its existing behavior: it cancels a running item or removes a waiting item without a flag. Queue commands talk to the running MacRunner server, so start MacRunner first. `queue remove`, `queue prune`, and `queue wait` also work from the local queue file when MacRunner is not running. Without a running server the other queue commands exit 1 with `server_not_running`. `queue list` prints each item id. `queue cancel` stops the running item at the next safe point or removes a waiting item. Add `--json` to any queue command for JSON output that matches the API. Run `macrunner queue --help` for command help.

Only one install runs at a time. MacRunner runs the Mac connection preflight before each app starts. If preflight fails, the item shows **Failed** with the failed check reason.

The queue and its pause state are saved to `<data folder>/install_queue.json`. It survives a MacRunner restart. Finished and canceled items stay unless you prune them with `queue prune`. Waiting items resume when the queue is not paused. An item that was running goes back to **Waiting** and runs again. You can remove waiting, done, failed, or canceled items. You cannot remove the item that is running now; cancel it first. The API serves `GET /api/install/queue`, `POST /api/install/queue` with `{"app_id": "..."}`, `POST /api/install/queue/pause` with `{"paused": true}` or `{"paused": false}`, `POST /api/install/queue/prune` with `{"finished": true}`, `DELETE /api/install/queue/<item-id>`, `POST /api/install/queue/<item-id>/cancel`, `POST /api/install/queue/<item-id>/retry`, and `POST /api/install/queue/<item-id>/move` with `{"direction": "up"}` or `{"direction": "down"}`. The install job API also serves `GET /api/install/jobs`, `GET /api/install/jobs/<id>`, `GET /api/launch/jobs`, `GET /api/launch/jobs/<id>`, `POST /api/install/jobs/<id>/cancel`, `POST /api/install/jobs/<id>/retry`, `POST /api/install/jobs/cancel-all`, `POST /api/install/jobs/clear`, `POST /api/launch/jobs/<id>/cancel`, `POST /api/launch/jobs/<id>/retry`, and `POST /api/launch/jobs/clear`. The job event stream is `GET /api/jobs/stream?ids=<id1>,<id2>` or `GET /api/jobs/stream?all=1`; queue items use `GET /api/queue/stream?ids=<id>` or `GET /api/queue/stream?all=1` with `event: queue`, `event: end`, `event: missing`, and `event: closed`. Both streams use the same access-key check as the rest of the API and refuse cross-site browser requests. `queue wait` follows the queue stream, reconnects with `Last-Event-ID` like `jobs wait`, and falls back to polling when the stream is unavailable. It sends `event: job` with redacted job JSON when a job changes, `event: end` when all watched jobs finish, `event: missing` when a watched job disappears, and `event: closed` when the stream reaches its one-hour limit. Unknown job ids return a generic 404 `job_not_found` with no job details. Ids must be 16 lowercase hex characters, with at most 50 ids per stream. Each `event: job` has an `id: <12 hex>-<16 hex>` field. A reconnect sends `Last-Event-ID`; the server replays the missed `event: job` frames for the same watched ids (or `all=1`), up to 256 events and one hour old. A malformed, unknown, or out-of-scope `Last-Event-ID` gets a generic 400 `invalid_last_event_id` with no job data; a request with no `Last-Event-ID` starts a fresh stream. The replay buffer stores only encoded JSON after redaction (secrets known at record time are removed before storage), and every replayed payload is redacted again with the current config before sending. The server allows 16 open streams at once; the next stream gets a generic 429 `too_many_streams`, and a slot frees as soon as a stream closes. Queue items expose `job_id` and `log_id` (16 lowercase hex or empty); hand-edited invalid values are ignored, and links are cleared on retry or recovery. `GET /api/health` includes `scope`, `role`, `read_only`, and `streams`. Job and queue streams use one shared SSE runner (`_handle_stream` and `_stream_events`). Each active or recent stream row has `kind`, `active`, `wait_seconds`, `reason`, `job_count`, and `item_count`; see **Stream metric meanings** below for each field. Every refused stream request is counted once under its error code, including auth, origin, method, id, replay, and stream-limit refusals. A stream whose socket write blocks for 10 seconds ends with reason `slow_reader` and frees its slot. A revoked or rotated key ends its open stream with `event: closed` and reason `key_revoked` or `key_changed` on the next poll.

## Saved job history

The **Saved job history** card on the Runtime page lists recent install jobs and launch jobs, newest first. Each row shows the app or file name, finish time, status, and error message when a job failed. The card shows running jobs too. **Refresh** reloads both lists. **Clear history** asks for confirmation, then removes finished jobs from `install_jobs.json` or `launch_jobs.json`. Running jobs stay in the list. Upload sessions and installed apps are not changed. `POST /api/install/jobs/clear` and `POST /api/launch/jobs/clear` return `{"ok": true, "cleared": n, "kept": m, "jobs": [...]}`.

From the command line, `macrunner jobs list [--kind all|install|launch] [--json]` prints the same saved jobs. Each row shows the job id, kind, status, start time, name, and details. `macrunner jobs show <id> [--json]` prints one job's steps, result, error, and install log export command and URL. It hides access keys, tokens, passwords, and local full paths before output. `macrunner jobs wait <id> [<id> ...] [--all] [--timeout SECONDS] [--json]` follows one or more install or launch jobs in parallel. With several ids or `--all`, it prints one result line per job on standard output and streams new steps to standard error with a `[<id>]` prefix. It exits 0 when every job is done and exits 1 when any job fails, is canceled, or the timeout ends first. A timeout stops only the wait and does not cancel running jobs. Press Ctrl+C to stop waiting with exit code 130; jobs keep running. With `--json`, single-id output keeps `{ok, job}` and multi-id or `--all` output prints one clean JSON object `{ok, jobs, failures, error}` on standard output. The steps, job JSON, and final error hide access keys, tokens, passwords, and local full paths. `macrunner jobs wait`, `macrunner install`, `macrunner launch`, and `macrunner queue wait` use the event stream when the server supports it. After a dropped connection, they reconnect with `Last-Event-ID` up to two times so missed steps arrive once; after an invalid replay id they clear the id and start a fresh stream. If the server has no stream or returns 429 `too_many_streams`, they fall back to polling. The wait state, generic wait loop, install, launch, and queue polling, batch ingest helper, stream reader, reconnect logic, and polling fallback live in one module, `macrunner/jobwait.py`, shared by the server and local waits with the same exit codes and output shape. `macrunner jobs clear --yes [--kind all|install|launch] [--json]` removes finished jobs, keeps running jobs, and reports how many finished jobs it removed. `jobs clear` needs `--yes`. `macrunner jobs retry <id> [--json]` retries a failed install job with its saved upload, or a failed or canceled launch job with its saved app and settings. It refuses a running install or launch. `macrunner jobs cancel <id> --yes [--json]` cancels one running install or launch job. It needs `--yes`, refuses a finished job, and never cancels a job that is not running. When MacRunner is running, `jobs` uses the running server. When MacRunner is not running, `jobs` reads, shows, waits, clears, retries, or cancels with the local job files and managers directly.

### Job event stream security notes

- **Risk:** steps, queue progress, logs, job JSON, and the event stream could expose tokens, passwords, OSKs, proxy passwords, or local full paths. **Fix:** the server redacts all job JSON, queue snapshots, install log lists and content, install log exports, VM and setup logs, diagnostics log fields, support bundle log and job files, and every `event: job` payload. Remote Mac paths such as `/Applications/...` and `~/...` stay readable. The CLI redacts again before output. Every value in the config `secrets` object is redacted whatever its key name is, including list entries, and this covers live job and queue stream frames, snapshots, wait output, `/api/health`, the in-memory replay buffer, and reconnect responses. Scoped access-key values from `access_keys.json` and the saved server key are also redacted in those paths. The replay buffer stores only encoded JSON after redaction; secrets configured at record time are removed before storage, and each replayed payload is redacted again with the current config before sending. Support bundle tests cover an unkeyed config secret in the launch log, an install log, and job JSON. Opaque `session_id` values stay in job JSON so retry and the UI still work. Raw log files on disk stay unchanged. **Not tested:** secrets that appear in free text with no recognizable key name and are not in config, environment variables, or the access-key files cannot be detected; a secret added to config only after an event was recorded may sit in the in-memory replay buffer until replay redacts it; files read directly from the data folder are outside this protection; and secrets embedded in uploaded app files or binary logs were not tested.
- **Risk:** the stream could bypass access control or reveal whether an unknown job is an install or launch job, and `Last-Event-ID` replay could show another job's steps. **Fix:** `GET /api/jobs/stream` and `GET /api/queue/stream` use the same access-key check as the rest of the API before they read `Last-Event-ID`, refuse cross-site browser requests, validate ids, cap a stream at 50 ids, and return the same generic 404 `job_not_found` or `queue_item_not_found` for an unknown or other-scope id with no details. The server checks the event id format, kind, and scope, finds it in the replay buffer, and requires its target id to be in the current stream's watched ids (or `all=1`). A malformed, unknown, cross-kind, or out-of-scope id returns a generic 400 `invalid_last_event_id` with no data, and replay only returns events for the same kind, scope, and watched ids. **Not tested:** non-browser clients without an `Origin` header are allowed, as with the rest of the API, and a reverse proxy that strips or changes origin headers was not tested.
- **Risk:** one access key could see every job, log, queue item, or stream, and a crafted request, query parameter, header, or old stream id could widen its scope. **Fix:** existing setups keep one full-scope key in `server_state.json`. Extra scoped keys live in `<data folder>/access_keys.json` as `{"keys":[{"key":"...","scope":"team-a"}]}`; the primary key still has full scope `*`. Each job, log, and queue item saves the scope of the key that started it, and old records without a scope belong to full scope only. A scoped key sees only its own jobs, logs, queue items, and stream items; `all=1` filters to its scope, and cross-scope reads, cancellation, retry, move, remove, and log export return the same generic 404 as an unknown id. Scope comes only from the authenticated key. Scope fields in the query string, request body, or extra headers are ignored, and a new queue item or job is tagged with the key's own scope. Duplicate-app checks are per scope, so another scope's queued app does not block a key or reveal that item. Other admin routes return a generic 403 `access_denied`. Replay checks entry kind, scope, anchor id, and watched ids, so an old job or queue event id never widens a scope or crosses kinds. Live reload, roles, the scoped workspace, and the audit log are covered in the scoped-access security notes below. **Not tested:** more than one full-scope key; hand-edited records with invalid scope text, which are never widened and load as inaccessible empty scope; and cross-scope timing or ordering beyond the scope-filter tests.
- **Risk:** a hand-edited queue file or linked id could start an install the user did not choose or point at an arbitrary path or job. **Fix:** `queue add` and `queue retry` resolve the app in the library and reject unknown apps. The worker reads the library again before each item, so an app removed from the library, or an item copied into `install_queue.json` by hand, fails with `The app is no longer in the library.` without starting preflight or an install. Duplicate waiting or running apps are refused, and a paused queue does not start waiting items. `job_id` and `log_id` must match 16 lowercase hex characters on load and in output; invalid values are cleared and ignored, and all links are server-generated ids used through the existing job and log APIs, not file paths. Retry and recovery of a running item clear old links; loaded done, failed, and canceled items keep valid links. A scoped key only sees and changes queue items in its own scope; the full-scope key sees all items. **Not tested:** a valid-looking 16 hex id typed by hand can point at another job or log in the same scope, and a scoped key trying to use a hand-edited queue item with invalid scope text was not tested beyond rejecting the invalid scope on load. Concurrent changes to the library file while a queue worker starts the same item were not tested.
- **Risk:** many open or timed-out streams could exhaust the server and stop a real install. **Fix:** the server caps active streams at 16 and its request queue at 64; stream 17 gets 429 `too_many_streams` with no job details, and clients fall back to polling. A client timeout closes the stream response and reader thread, the server detects the closed socket on its next poll and ends the handler, the active stream count drops, and slots are reused. Streams also end at the one-hour limit and emit `event: closed`. Queue wait timeouts leave the install running and cap HTTP request timeouts to the remaining deadline; the local queue wait closes its context. The load test holds 16 streams open, gets 429 for number 17, completes a real install job, checks `/api/health`, and checks that process file descriptors return near the baseline after close. A slow-reader timeout is 10 seconds per socket write, and the test covers a client that connects with a small receive buffer and never reads: the stream ends with `slow_reader`, its slot frees, and a new stream works. **Not tested:** counts on Windows rather than Linux, long soaks beyond the one-hour limit, a client that reads one byte at a time slowly, and a host whose OS file-descriptor limit is lower than the stream cap plus normal server use.

## Scoped keys, roles, and audit log

Scoped keys live in `<data folder>/access_keys.json` and reload while the server runs; no restart is needed. Each entry is `{"id":"...","key":"...","scope":"team-a","role":"operator|read-only"}`. Legacy entries without `id` or `role` still load as operator keys, and the primary key in `server_state.json` stays the full-access owner key. The CLI writes the file atomically with mode `0600` on POSIX/Linux/macOS and shows a new key value once. On Windows, `os.chmod` does not set a full ACL; keep the data folder in your private user profile or restrict `access_keys.json` with `icacls`. Windows ACL enforcement is untested:

```
macrunner access list [--json]                                  # ids, scopes, roles; never key values
macrunner access add --scope team-a [--role operator|read-only] # prints the new key once
macrunner access rotate <id-or-unique-scope> [--scope SCOPE] [--role ROLE]
macrunner access revoke <id-or-unique-scope>
macrunner access audit [--limit N] [--json]                    # newest first
```

A key can be addressed by its id or by its scope when one key has that scope. `rotate` replaces the secret and keeps the id; `revoke` removes the entry. Both take effect on new requests and on already-open streams after the next stream poll. `GET /api/audit?limit=N` returns the same audit entries for the full owner key only.

**Roles and the scoped browser view.** The file roles are `operator` (default) and `read-only`; `owner` belongs only to the primary full key. A `read-only` key can use only GET/HEAD and SSE GET routes in its scope. Every start, launch, queue add, cancel, retry, move, and remove request returns 403 `access_denied` before it changes anything. Scoped keys (operator and read-only) cannot use admin routes or the `/ws/vnc` display bridge; those return 403 `access_denied`. The web page asks `/api/health` for the key's scope and role first. For a scoped key it hides the admin navigation (Overview, Runtime, Setup guide) and machine panels and shows only a scoped workspace built from allowed app, queue, and job endpoints. Read-only keys see no action buttons; operator keys see launch, queue, cancel, retry, move, and remove controls. The full owner key keeps the admin UI.

**Stream metric meanings.** The same definitions apply to `/api/health` stream metrics:

- `active`: stream slots open now.
- `max_concurrent`: stream slot limit (16 by default).
- `opened_total`: accepted streams that got a slot since start.
- `closed_total`: streams that ended since start.
- `refused_total`: rejected stream requests; each request counts once.
- `refused_reasons`: rejected request counts keyed by error code (`too_many_streams`, `job_not_found`, `queue_item_not_found`, `invalid_last_event_id`, `access_denied`, `bad_request`, and other error codes).
- `streams`: up to 50 recent closed rows plus active rows. Each row has `id`, `kind` (`job` or `queue`), `active`, `job_count`, `item_count`, `wait_seconds` (open time for active rows, total lifetime for closed rows), and `reason`. `job_count` is the number of job targets this stream sees in its scope at the last poll; `item_count` is the number of queue items this stream sees in its scope at the last poll. The count for the other kind is 0. `reason` is empty while active, or the close reason: `done`, `missing`, `stream_limit`, `client_closed`, `slow_reader`, `server_stopping`, `key_revoked`, `key_changed`, or `closed`.

**Scoped-access security notes:**

- **Risk:** another local user could read `access_keys.json`, or a damaged or hand-edited key file could load partial keys or keep old keys active. **Fix:** on POSIX, `macrunner access add/rotate/revoke` writes the file atomically with mode `0600`, and the strict loader fails closed on group or other permission bits, a different file owner, a symlink or non-regular file, malformed JSON, a missing `keys` list, an invalid or full (`*`) scope, an invalid role, or duplicate keys or ids. On any file error or missing file the server drops all extra scoped keys; the primary key still works. The server logs only a generic rejection reason and never a key value. **Not tested:** Windows ACL enforcement (the test host is Linux; `os.chmod` on Windows does not set a full ACL, and the POSIX permission check is skipped there), a local administrator or root reading the file, read-only or network-share data folders, and a file change that races the stat-and-read window.
- **Risk:** a revoked or rotated key could keep reading an already-open SSE stream, long after new requests are refused. **Fix:** the server reloads the key file on every request and on every stream poll (about 0.2 seconds). Each stream records a fingerprint of the key that opened it, never the key value, and checks that grant before any replay frame is sent. If the key is gone (revoked, rotated, deleted file, or failed-closed file), the stream sends `event: closed` with reason `key_revoked` and ends; if the same key's scope or role changed, it sends `key_changed` and ends. The slot is freed and the close reason appears in stream metrics. **Not tested:** latency below one poll interval, frames already buffered in the socket before the next poll, multiple server processes, and streams opened through the static test-only `scoped_keys` override (which does not watch a file).
- **Risk:** a read-only key could start, cancel, or retry work, or a scoped browser could show admin panels that then fail with 403 errors. **Fix:** roles are checked before route handling: read-only keys allow only GET/HEAD and SSE GET routes, and every POST/DELETE gets 403 `access_denied` without touching jobs or the queue. The web client reads its scope and role from `/api/health`, skips all admin boot requests for scoped keys, hides admin navigation, renders the scoped workspace, and omits action buttons for read-only keys. **Not tested:** a real browser visual, keyboard, screen-reader, and responsive pass for the scoped workspace (only static wiring and backend role tests ran here); more granular roles than operator/read-only.
- **Risk:** scoped actions might not be recorded, or the audit file could leak key values or another scope's name. **Fix:** `<data folder>/access_audit.json` (mode `0600`, newest 1,000 entries) records `time`, `scope`, `role`, `key_id`, `action`, `result`, and `status`. It logs scoped non-GET/HEAD requests including denied attempts, failed scoped GETs, and stream close results. It never stores key values, query strings, or headers. Owner actions and successful plain GET reads are not recorded, and stream reads are recorded when the stream closes. `GET /api/audit` and `macrunner access audit` are full-owner only; scoped keys never receive audit entries. **Not tested:** tamper-evident or remote log shipping, concurrent writers from more than one server process, retention beyond 1,000 entries, and records lost if the process stops during an atomic write.
- **Risk:** a metric, error, or log line could show a key value or another scope's name to a scoped key. **Fix:** `/api/health` returns only the caller's `scope`, `role`, and `read_only`; stream metrics contain no scope or key fields; cross-scope errors are the generic 404/403 messages; redaction includes every currently known key value and previously seen keys in the running server; the unhandled-error log line uses only the path, never the query string, and the server logs no key values or scope names. **Not tested:** logs written directly to disk by other tools, reverse-proxy logs, and secrets or scope names that a user puts inside app names, job steps, or free text.
- **Risk:** separate job and queue SSE loops could drift apart or report wrong per-stream counts. **Fix:** both endpoints use the one `_handle_stream` / `_stream_events` runner, with per-kind callbacks for fetch, redaction, active state, and counts. Active and closed metrics rows carry `job_count` and `item_count` in the stream's visible scope. **Not tested:** long soaks beyond the one-hour stream limit, Windows timing, and count changes between poll ticks.

## File transfer with the Mac

In remote mode, use the **File transfer** card on the Runtime page to send a file from this PC to a folder inside the Mac user's home (default `MacRunner`) or to download a file from the Mac through SSH. Downloads are prepared to a temporary file and removed after the browser fetches them. The same actions are `macrunner send <file> [--folder NAME]` and `macrunner receive <remote-path> [-o LOCAL]`.

The same card has **Get app from Mac…**. It lists the `.app` bundles in `/Applications` and `~/Applications` on the Mac, newest first. Pick one and MacRunner downloads the app folder as a compressed stream, checks the archive, and adds the app to your library. The original app stays on the Mac. The picker is also in the **Install an app** dialog and in the `.pkg` guide. On the command line, use `macrunner mac-apps [--json]` to list apps and `macrunner return-app <app-name-or-path> [--json]` to bring one back. The API serves `GET /api/transfer/mac-apps` and `POST /api/transfer/mac-app` with `{"path": "/Applications/Name.app"}`.

## Data-folder cleanup

The **Data folder** card on the Runtime page scans safe, disposable locations: setup download cache, old setup staging folders, abandoned upload sessions, old install staging, old removal trash, and old temporary files. It shows each item's size and lets you select what to remove. The same card lists active upload sessions with their size, age, and expiry time, plus **Remove now** to delete a session and its files. The size, age, and expiry text refresh in place, so keyboard focus and the scroll position stay, and a status region announces the changed age and expiry text to screen readers. After **Remove now** removes a row, focus moves to the next **Remove now** button, or to **Refresh** when no rows remain. Cleanup never removes a session in use; it reports the skipped count and names in one line. During an upload, the client holds a server-side upload lease that renews while the tab is open and expires 20 seconds after the tab stops. Another tab or a direct delete request cannot remove the session while the lease holds. A session used by a running install or transfer job shows **In use** with the job name, progress, and **Cancel**; **Remove now** stays disabled until the job finishes. A second tab sees **In use** while another tab holds the lease, then **Remove now** returns when the lease expires, is released, or the job ends. An abandoned upload session has **Resume** beside **Remove now**. **Resume** asks for the same file or folder, checks the name and size, and sends only the missing bytes. **Cancel** asks for confirmation and answers at once. It stops the upload, install, or transfer job at the next safe point, including during a copy, app inspection, library save, or the final remote move, then cleans up and frees the session. When two or more install jobs use sessions, the card shows one progress line for all of them and **Cancel all**. **Cancel all** asks for confirmation, then sends one request to stop each job and free its session. `storage.js` holds the Data folder cleanup card and active uploads UI. `macrunner cleanup` lists items; `macrunner cleanup --clean` removes all safe items, or add `--ids tools-cache stale-tmp` to limit it. Installed apps, VM disks, backups, keys, and settings are never included.

## Diagnostics and support bundle

Click **Copy diagnostics** on the Runtime page or run `macrunner diagnostics` to get a JSON report with the version, platform, runtime status, settings, doctor checks, setup state, masked QEMU command and log, backups, SSH key status, and a `jobs` snapshot. The `jobs` snapshot lists saved install jobs, launch jobs, queue items, and active transfers with their saved state and errors. The report hides the Apple OSK, proxy password, private SSH keys, and uploaded files. It helps when you ask for support.

The **Support bundle preview** card on the Runtime page shows the bundle contents before download. It lists each file path and size. It notes that secrets are hidden. Click **Download support bundle** in that card or in the Runtime header to save the ZIP in one click. Click **Open support folder** to save the bundle in `<data folder>/support/` and open that folder on this PC. The preview API is `GET /api/support/bundle/preview`. The open-folder API is `POST /api/support/bundle/open-folder`.

Click **Download support bundle** on the Runtime page or run `macrunner support-bundle [-o FILE]` to save one ZIP file for support. It contains `README.txt`, `manifest.json`, `diagnostics.json`, `jobs.json`, `preflight.json`, `preflight_history.json`, `all_apps_history.json`, `all_apps_comparison.json`, `clipboard_status.json`, the setup log, the VM log, the launch log, and up to 10 recent install logs under `logs/installs/`. `jobs.json` has the saved install jobs, launch jobs, queue items, and active transfers. Its manifest row has `install_count`, `launch_count`, `queue_count`, and `transfer_count`. `preflight_history.json` keeps the last five Readiness reports, newest first, and is `[]` when no report exists yet. `all_apps_history.json` keeps the last three All apps runs, newest first, each with a `label` field (`All apps` or `Recheck`), and is `[]` when no All apps run exists yet. `all_apps_comparison.json` has the same comparison as the Overview card: `has_previous`, the two run times, `new_failures`, `fixed`, and `lines`. On a first run it has `has_previous: false` and empty lists. `clipboard_status.json` keeps every clipboard panel state with the time of each change (`idle`, `fresh`, `stale`, `failed`, `paused`, `paused_failed`), the latest read or send result, and the panel line computed when the bundle is made so it matches the panel. With no saved status yet it has a note that says so. `manifest.json` lists every file in the bundle, including itself, with its size in bytes; its row for `all_apps_history.json` also has `entry_count` with the number of runs in that file, and its row for `all_apps_comparison.json` has `has_previous`, `new_failure_count`, and `fixed_count`. The bundle hides the Apple OSK, proxy password, private keys, the access key, and URL key values. It does not include uploaded app files or VM disks. The preview and download use `GET /api/support/bundle/preview` and `GET /api/support/bundle`.

## Install sources

- **DMG:** the original `.dmg` is best. MacRunner keeps the image intact and mounts it inside macOS, so icons, signatures, and links stay valid.
- **ZIP:** extracted and installed from the app bundle inside it.
- **APP:** a macOS `.app` folder, uploaded from the browser (folders are supported).

Uploads are resumable and can be canceled. After upload, MacRunner reads the app as a background job with live progress in the install dialog. Up to two dropped files install at once. A failed install can use **Retry install** without another upload.

### `.pkg`-only DMGs

Some DMGs contain only a `.pkg` installer and no `.app` bundle. MacRunner cannot unpack a `.pkg` on Windows, so it stops with a guide instead of a general error:

1. In the install dialog, click **Copy DMG to Mac and open**. MacRunner uploads the DMG you already sent to `~/MacRunner/` and opens it inside macOS. In the VM, open **Open display** first.
2. Run the `.pkg` installer in the macOS display.
3. Click **Get app from Mac** in the guide (or in **Install an app** or the Runtime **File transfer** card), choose the installed app, and click **Bring app to library**. You can also run `macrunner return-app <App>` or drop the `.app` folder into **Install an app**.

If the vendor offers a ZIP or `.app` build, use that instead; it installs in one step. The uploaded DMG is kept so you can retry the guide without uploading it again.

### Install logs

Every install attempt is saved as a plain-text log under `<data folder>/logs/installs/`. MacRunner keeps the newest 100 logs and limits each log to 512 KB; a cut log ends with a truncation note. A log records the source name, steps, final status, app name, and error code or message. The saved file is raw, and MacRunner redacts tokens, passwords, secrets, and local full paths when it lists, reads, or exports a log through the CLI or API. It does not contain uploaded file contents or SSH keys.

- In the **Install an app** dialog, **Saved install logs** lists recent attempts. Click **Export install log** to download one, or use the link on a failed job.
- `macrunner logs [--limit N] [--json]` lists saved logs. When MacRunner is running, `macrunner logs` reads the logs from the running server.
- `macrunner logs --export <id|latest> [-o FILE|-]` exports one log. Without `-o`, it writes `<filename>` in the current folder; `-o -` prints it.
- The API also serves `GET /api/install/logs`, `GET /api/install/logs/<id>`, and `GET /api/install/logs/<id>/export`.

## Command line

```
python -m macrunner serve [--host 127.0.0.1] [--port 3000] [--allow-remote] [--no-browser] [--tray]
python -m macrunner vm setup [--macos sonoma|sequoia|tahoe] [--disk-gb 80] [--force] [--json]
python -m macrunner vm setup-status [--json]
python -m macrunner vm import <folder> [--macos sonoma|sequoia|tahoe] [--json]
python -m macrunner vm start | stop [--timeout SECONDS] | status | logs | command
python -m macrunner vm backup list [--json]
python -m macrunner vm backup create [--label NAME] [--json]
python -m macrunner vm backup restore <id> [--json]
python -m macrunner vm backup remove <id> [--json]
python -m macrunner vm disk-info [--json]
python -m macrunner vm disk-check [--json]
python -m macrunner vm disk-compact [--json]
python -m macrunner vm disk-resize <size-gb> [--json]
python -m macrunner install <path> [--json]
python -m macrunner logs [--limit N] [--json]
python -m macrunner logs --export <id|latest> [-o FILE|-]
python -m macrunner list [--json]
python -m macrunner launch <app> | quit <app>
python -m macrunner remove <app> [-y]
python -m macrunner doctor [--json]
python -m macrunner diagnostics
python -m macrunner preflight [app | --all | --recheck-failed] [--json]
python -m macrunner verify-windows [--install-dir PATH] [--fix] [--json]
python -m macrunner support-bundle [-o FILE]
python -m macrunner runtime status | test | ssh-key [--json]
python -m macrunner send <file> [--folder NAME] [--json]
python -m macrunner receive <remote-path> [-o LOCAL] [--json]
python -m macrunner mac-apps [--json]
python -m macrunner return-app <app-name-or-path> [--json]
python -m macrunner cleanup [--clean] [--ids ITEM ...] [--json]
python -m macrunner queue list [--json]
python -m macrunner queue add <app> [--json]
python -m macrunner queue wait <item-id> [--timeout SECONDS] [--json]
python -m macrunner queue retry <item-id> [--json]
python -m macrunner queue cancel <item-id> [--json]
python -m macrunner queue remove <item-id> --yes [--json]
python -m macrunner queue prune --finished --yes [--json]
python -m macrunner queue pause [--off|--resume] [--json]
python -m macrunner queue move <item-id> up|down [--json]
python -m macrunner jobs list [--kind all|install|launch] [--json]
python -m macrunner jobs show <id> [--json]
python -m macrunner jobs wait <id> [<id> ...] [--all] [--timeout SECONDS] [--json]
python -m macrunner jobs clear --yes [--kind all|install|launch] [--json]
python -m macrunner jobs retry <id> [--json]
python -m macrunner jobs cancel <id> --yes [--json]
python -m macrunner access list [--json]
python -m macrunner access add --scope SCOPE [--role operator|read-only] [--json]
python -m macrunner access rotate <id-or-unique-scope> [--scope SCOPE] [--role operator|read-only] [--json]
python -m macrunner access revoke <id-or-unique-scope> [--json]
python -m macrunner access audit [--limit N] [--json]
python -m macrunner completion bash|zsh|powershell
```

When MacRunner is running (`macrunner serve`, the tray, or the installed app), these commands send their work to the running server: `install`, `logs`, `list`, `launch`, `quit`, `remove`, `preflight`, `doctor`, `diagnostics`, `support-bundle`, `runtime`, `vm`, `send`, `receive`, `jobs`, `cleanup`, `mac-apps`, and `return-app`. Installs and launches become server jobs, so they appear in the web UI **Saved job history** and use the same install and launch state. `macrunner install` uploads the file or `.app` folder to the server with a renewable upload lease, releases the lease before install starts, then follows the install job over the job event stream and prints its steps. If the server has no event stream, it falls back to polling. `macrunner launch` and `macrunner jobs wait` use the event stream too, with the same polling fallback. A `.pkg`-only DMG error keeps the upload session, so you can continue with the web UI guide. `macrunner preflight` saves the same report and updates the tray badge. The `vm` commands use the server's VM setup, backup, disk, and QEMU state, so progress and status match the web UI. When MacRunner is not running, these commands use the data folder directly. Queue commands except `queue remove`, `queue prune`, and `queue wait` need a running server; those three use the running server when it is up and the local queue file otherwise. `macrunner verify-windows` runs directly; local `vm` commands share the VM operation lock with the server. `macrunner send` uploads the file to the server with a renewable upload lease, then lets the server send it to the Mac through SSH. `macrunner receive` asks the server to download the file from the Mac, then receives the bytes from the server.

### Shell completion

Print and load completion for bash, zsh, or PowerShell (7.2 or newer):

```
# bash
eval "$(macrunner completion bash)"
# zsh (load the zsh completion system first when it is not loaded)
autoload -Uz compinit && compinit
eval "$(macrunner completion zsh)"
# PowerShell 7.2 or newer
macrunner completion powershell | Out-String | Invoke-Expression
```

To keep completion in new shells, add the matching line to `~/.bashrc` for bash, after `compinit` in `~/.zshrc` for zsh, or to your PowerShell profile (`$PROFILE`). Completion offers command names, subcommands, flags, choices such as `--kind` (`all`, `install`, `launch`), saved job and queue item ids, and library app names for `launch`, `quit`, `remove`, `preflight`, and `queue add`. It reads local files only: `library.json`, `install_jobs.json`, `launch_jobs.json`, and `install_queue.json`. It does not call the running server or the network, and it returns no candidates when a file is missing or invalid. Set `MACRUNNER_PYTHON` to a Python interpreter path if the printed path is not valid.

After `install.cmd`, the `macrunner` command works in a new terminal. Lines like these also work without installing:

```
python -m macrunner serve
python -m macrunner vm setup
```

## Local web access

MacRunner listens on `127.0.0.1` by default. Each run creates a random access key. The address printed by `macrunner serve` and opened in your browser contains the key (`?key=...`). On the first load, MacRunner sets an HttpOnly session cookie and redirects to `/`, so the key is removed from the address bar. Other programs can call the API with the `X-MacRunner-Key` header. The key changes when MacRunner restarts. If the browser does not open, run `macrunner serve` again to print and open the current link, or read `%LOCALAPPDATA%\MacRunner\logs\server.log` for the installed app.

MacRunner rejects requests whose `Host` header is not `localhost`, `127.0.0.1`, or `::1` on the chosen port. It ignores `X-Forwarded-Host`, rejects cross-site browser requests, and returns HTTP 401 for requests without the current access key.

**Non-local binding is opt-in.** `--host` accepts a non-local address or wildcard only when you add `--allow-remote`, for example `macrunner serve --host 0.0.0.0 --allow-remote`. This lets other devices on your network reach MacRunner. The access key is still required, but the web UI can control the VM and apps, so use a trusted network or VPN. When remote access is enabled, use this PC's IP address (or a specific host name given to `--host`) with the same link and key. A specific `--host` address only accepts that address; a wildcard bind accepts IP-literal host names. `MACRUNNER_HOST` needs the same flag for a non-local value.

## Files and folders

| What | Where |
| --- | --- |
| Program files (installed) | `%LOCALAPPDATA%\Programs\MacRunner` |
| Data folder | `%LOCALAPPDATA%\MacRunner` (override with `MACRUNNER_HOME`) |
| Running web server state | `%LOCALAPPDATA%\MacRunner\server_state.json` (PID, port, and current access key; removed on a normal stop) |
| Installed apps | `%LOCALAPPDATA%\MacRunner\apps` |
| VM files (QEMU, OpenCore, recovery, disk) | `%LOCALAPPDATA%\MacRunner\vm` |
| VM disk backups | `%LOCALAPPDATA%\MacRunner\vm\backups` |
| VM operation lock | `%LOCALAPPDATA%\MacRunner\vm\operation.lock` |
| Latest Mac connection preflight result | `%LOCALAPPDATA%\MacRunner\preflight.json` |
| Last five readiness reports (newest first) | `%LOCALAPPDATA%\MacRunner\preflight_history.json` |
| Last three All apps runs (newest first) | `%LOCALAPPDATA%\MacRunner\all_apps_history.json` |
| Clipboard panel states, change times, and latest status | `%LOCALAPPDATA%\MacRunner\clipboard_status.json` |
| Saved support bundles (Open support folder) | `%LOCALAPPDATA%\MacRunner\support` |
| Mac install queue | `%LOCALAPPDATA%\MacRunner\install_queue.json` |
| Saved install jobs | `%LOCALAPPDATA%\MacRunner\install_jobs.json` |
| Saved launch jobs | `%LOCALAPPDATA%\MacRunner\launch_jobs.json` |
| Upload sessions | `%LOCALAPPDATA%\MacRunner\tmp\uploads` (expired sessions are removed after 24 hours without activity; set `MACRUNNER_UPLOAD_TTL_HOURS` from 1 to 720 to change the limit; the Data folder cleanup card shows active sessions and uses the same limit, and blocks **Remove now** while a job uses a session) |
| Managed SSH key | `%LOCALAPPDATA%\MacRunner\ssh` (private key stays on this PC) |
| Tools and downloads | `%LOCALAPPDATA%\MacRunner\tools` |
| Smoke test (installed) | `%LOCALAPPDATA%\Programs\MacRunner\smoke-test.cmd` |

To remove MacRunner, open **Settings → Apps → MacRunner → Uninstall**, or run `uninstall.cmd`. The uninstaller stops MacRunner and its VM first. Your apps, macOS disk, and settings stay by default. Run `uninstall.cmd -PurgeData` to remove them too. If the macOS VM is still running, stop it first or run `uninstall.cmd -Force`. Running `install.cmd` again updates the program files and keeps your data.

## Tests and development

MacRunner needs only Python 3.10 or newer; the backend uses the standard library and the frontend uses plain ES modules with vendored noVNC and fonts.

```
python3 -m unittest discover -s tests
```

GitHub Actions runs the static checks and both test suites on each push in `.github/workflows/ci.yml`. The system Python job runs without Playwright, so the browser tests skip there. The browser job installs Chromium and runs all tests.

Set `OCVALIDATE` to an OpenCore `ocvalidate` binary to also check the generated `config.plist`:

```
OCVALIDATE=/path/to/ocvalidate python3 -m unittest discover -s tests
```

### Browser and screen tests

The browser tests use Playwright and headless Chromium. They start the real MacRunner server and a small fake VNC server, then check the main web UI flows: page navigation and the install dialog; VM setup dialog start, progress polling, finish, and cancel; and screen connect, fake VNC frame rendering, keyboard and mouse input, disconnect, and reconnect. They do not start a real VM.

The tests skip cleanly when Playwright or Chromium is not installed. Install the optional dependency and the browser, then run the browser tests:

```
python3 -m pip install ".[browser-tests]"
python3 -m playwright install chromium
python3 -m unittest tests.test_browser_ui
```

The automated tests also cover the Windows sign-in registry command, the sign-in value with a fake registry, the tray menu actions, the click debounce, live tray start and stop, and the settings and CLI flows with a fake tray. They do not run the real Win32 tray icon or change a real Run key; use the Windows sign-in and tray checks in `docs/VERIFICATION.md` on a real PC.

The fake VNC protocol also has a standalone test that needs no browser:

```
python3 -m unittest tests.test_fake_vnc
```

The test suite covers the FAT32 writer (with an independent FAT32 reader), the OVMF variable store, the OpenCore config and boot image, the Apple recovery protocol and download checks (with a mock server), the provisioner steps and readiness checks, SSH key creation, clean and forced VM stop, VM disk backups, the shared VM operation lock, diagnostics redaction, support bundle redaction, preview, and download, Mac connection preflight result lines, clipboard checks, and CLI, the persistent serial install queue and its order, the QEMU command line, the HTTP API, `.pkg`-only DMG guidance, persistent install logs and export, Mac app listing, folder download, safe archive extraction and app return, the browser UI with a fake VNC display, Mac display clipboard in both directions over SSH, background refresh and its fresh, stale, and failed status line, every saved clipboard panel state (`idle`, `fresh`, `stale`, `failed`, `paused`, `paused_failed`) with change times, a bundle made while paused that matches the panel line, pause and resume, manual refresh success and failure, its VNC fallback, clipboard shortcuts, opt-in history with per-entry delete, keyboard navigation, and a visible focus outline, the Readiness panel, app selector, one shared app-limit wording helper for single-app, All apps, and report messages, All apps combined reports for all pass, one fail, and three failing apps, Recheck failed apps that runs only failed apps and reports an app that now passes, CLI `--recheck-failed` exit codes, missing-run errors, and recheck after an intervening single-app check, the Overview readiness summary with its recheck button, report link, and focus across an idle poll, the Overview comparison for a first run, one new failure, one fixed app, and both at once, the sidebar readiness badge on, off, with 1 and 2 failed apps, the tray tooltip count and tray badge icon bytes, last-three All apps short history order and click-to-reopen, last-five report history, and copied reports, the Windows Run key, install folder, and tray start flag checks with a fake registry, `verify-windows --fix` and `--json`, the support bundle manifest, history, labeled `all_apps_history.json` with its manifest `entry_count`, `all_apps_comparison.json` with its manifest counts for first-run, new-failure, fixed, and both-at-once cases, clipboard status, and open-folder button, WebSocket close handling, the local host check, the per-run access key, non-local bind opt-in, and static and PowerShell helper checks for the Windows scripts. The suite does not boot macOS: a real first boot needs a Windows PC with Windows Hypervisor Platform and takes several minutes. The Windows scripts target Windows PowerShell 5.1 (the version that ships with Windows 10 and 11). Run `smoke-test.cmd` on Windows to check the real PC.

### Project layout

- `macrunner/` backend package (`provision.py` runs the automatic VM setup; `qemu.py` builds the QEMU command; `opencore.py`, `fatimg.py`, `macrecovery.py` build the boot disk and fetch Apple's image; `clipboard.py` validates clipboard text and serves the clipboard API; `traybadge.py` draws the tray count badge PNG and ICO icons).
- `macrunner/static/` web interface (`app.js`, `app-actions.js`, `clipboard.js`, `display.js`, `install-flow.js`, `mac-picker.js`, `readiness.js`, `runtime.js`, `storage.js`, `upload.js`, `vm-maintenance.js`, `vm-setup.js`, `styles.css`, `index.html`) and vendored assets. `app-actions.js` holds the app detail and remove dialogs, the launch progress modal, and the launch, quit, and remove actions. `display.js` holds the Overview stage, VNC display connection, fullscreen action, and Screen Sharing password dialog. `runtime.js` holds the Runtime page, settings form, SSH key and first-boot panels, readiness checks, and the connection test, VM start, and VM stop actions. `install-flow.js` holds the install dialog, install jobs, saved log list, drag-and-drop, and the `.pkg` copy guide. `mac-picker.js` holds the Get app from Mac picker and the return-app dialog. `upload.js` holds the shared resumable upload transport for installs and SSH file transfer, including the optional upload lease and heartbeat. `readiness.js` holds the Readiness panel and Overview readiness card, with one shared submit and recheck helper for both paths. `storage.js` holds the Data folder cleanup card, active uploads list, **In use** guard, job progress and **Cancel** action, batch install progress and **Cancel all** confirmation, in-place age and expiry refresh, live-region updates, focus restore, and the skipped in-use cleanup line. `vm-maintenance.js` holds the VM disk backups and disk maintenance cards, dialogs, polling, and actions. `vm-setup.js` holds the local macOS VM setup card, setup dialog, import form, and setup actions.
- `install.cmd`, `install.ps1`, `uninstall.cmd`, `uninstall.ps1`, `smoke-test.cmd`, `smoke-test.ps1` Windows installer, uninstaller, and smoke test.
- `docs/SETUP.md` detailed setup, first macOS install, OSK, and troubleshooting guide.
- `docs/VERIFICATION.md` checks and results from the real Windows run and the real Mac and Screen Sharing clipboard checklist.
- `tests/` automated tests, including browser UI tests and the fake VNC display.

## Third-party software

MacRunner downloads and uses QEMU, OpenCorePkg, Lilu, VirtualSMC, WhateverGreen, Apple's recovery images, 7-Zip (installed or downloaded on demand), and includes noVNC and open fonts in `macrunner/static`. Each component keeps its own license; see the project sites for details.
