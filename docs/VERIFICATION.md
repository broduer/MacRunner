# Verification record

This file records checks that ran on real hardware. It does not replace the automated test suite.

## Windows sign-in and tray checks

The automated tests use a fake Windows sign-in list and a fake tray object. They do not show a real Win32 tray icon or change a real Run key. Run this checklist on a real Windows PC and record the result and date at the end.

- [ ] **Sign-in item:** in **Runtime → Windows sign-in and tray**, turn on **Start MacRunner at Windows sign-in and keep it in the tray** and click **Save changes**. Run `reg query "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v MacRunner`. Confirm the value points to the install folder, uses `pythonw.exe`, and includes `--tray --no-browser`. Confirm the tray icon appears as soon as you save. If it does not, restart MacRunner and confirm again.
- [ ] **Windows install check:** run the `macrunner verify-windows` steps in the next section. Confirm all three lines start with `PASS` and the exit code is 0.
- [ ] **Sign-in start:** turn on **Start the VM when MacRunner opens** and **Connect the display automatically** in local VM mode. Save, sign out of Windows, and sign in again. Confirm no browser window opens by itself, the MacRunner tray icon appears, and the VM starts. If Explorer is not ready yet, confirm the tray icon appears after the desktop loads.
- [ ] **Tray open and browser close:** click or double-click the tray icon (or right-click and choose **Open MacRunner**). Confirm only one browser tab opens with the access link, Overview loads, and the display connects when auto-connect is on. Close the browser. Confirm the tray icon stays, the server still answers, and the VM keeps running. Open MacRunner again from the tray.
- [ ] **Tray exit:** right-click the tray icon and choose **Exit MacRunner**. Confirm the tray icon disappears, the server stops, and the VM stops cleanly when **Stop the VM when MacRunner exits** is on. Repeat with that option off and confirm the VM keeps running.
- [ ] **Turn off and uninstall:** turn the setting off and save. Confirm the tray icon disappears as soon as you save and the `MacRunner` value is gone from the Run key. Restart MacRunner and confirm no tray icon appears. Install again, turn the setting on, run the uninstaller, and confirm the `MacRunner` Run value is removed.
- [ ] **Command line:** run `macrunner serve --tray --no-browser`. Confirm the tray icon appears and no browser opens. On a non-Windows PC, confirm `--tray` exits with a Windows-only error and the sign-in checkbox is disabled.

### Windows sign-in and tray result record

| Date | Tester | Windows version | Result (pass / fail) | Notes |
| --- | --- | --- | --- | --- |
|  |  |  |  |  |

## Windows install check (`verify-windows`)

The automated tests use a fake Windows Run key and a temporary install folder. They do not touch a real registry key. Run these steps on a real Windows PC and paste the output into the record below.

Before you start, install MacRunner with `install.cmd`. Open MacRunner and go to **Runtime → Windows sign-in and tray**. Turn on **Start MacRunner at Windows sign-in and keep it in the tray** and click **Save changes**. Confirm the tray icon appears.

1. Open a new PowerShell window. Run:

   ```powershell
   macrunner verify-windows
   Write-Output "Exit code: $LASTEXITCODE"
   ```

   If PowerShell cannot find `macrunner`, run the installed copy directly:

   ```powershell
   & "$env:LOCALAPPDATA\Programs\MacRunner\bin\macrunner.cmd" verify-windows
   Write-Output "Exit code: $LASTEXITCODE"
   ```

   If MacRunner is installed in another folder, add `--install-dir "D:\Apps\MacRunner"` with your real path. The command reads the Run key, the install folder, and the tray start flag. It changes nothing.

2. Confirm the output has three lines and the exit code is 0:

   ```
   PASS Run key: MacRunner is set to start from C:\Users\<you>\AppData\Local\Programs\MacRunner.
   PASS Install folder: C:\Users\<you>\AppData\Local\Programs\MacRunner has the MacRunner program files.
   PASS Tray start flag: The sign-in setting is on and the Run command uses --tray --no-browser.
   ```

3. Check the Run key by hand:

   ```powershell
   reg query "HKCU\Software\Microsoft\Windows\CurrentVersion\Run" /v MacRunner
   ```

   Confirm the value points to `pythonw.exe` and the `MacRunner.pyw` file in the install folder, and ends with `serve --tray --no-browser`.

4. Failure check. In MacRunner, turn off **Start MacRunner at Windows sign-in and keep it in the tray** and click **Save changes**. Run `macrunner verify-windows` again. Confirm the exit code is 1, the Run key line starts with `FAIL Run key:`, and the tray flag line starts with `FAIL Tray start flag:`. Turn the setting back on, save, and confirm the command exits 0 again.

5. Paste this block into the result record:

   ```
   Command: macrunner verify-windows
   Output:
   <paste the three lines here>
   Exit code: 0
   Failure check output:
   <paste the three lines here>
   Failure check exit code: 1
   reg query:
   <paste the reg query output here>
   Date:
   Windows version:
   Result (pass / fail):
   Notes:
   ```

### Windows install check result record

| Date | Tester | Windows version | Exit code (on / off) | Output pasted (yes / no) | Result (pass / fail) |
| --- | --- | --- | --- | --- | --- |
|  |  |  |  |  |  |

## Readiness panel and clipboard UI checks

These checks cover the Readiness panel, the copied readiness report, and the clipboard panel controls. The automated browser tests use a fake VNC server and fake Mac host. Run these checks in a real browser against a real Mac.

- [ ] **Readiness panel:** open Runtime and find the **Readiness** panel. With **All apps (Mac connection checks)** selected, click **Check Mac connection**. Confirm each check has a `PASS` or `FAIL` badge and one short line. Confirm the summary and check lines match `macrunner preflight`.
- [ ] **App selector:** pick one installed app in **Check for** and click **Check app**. Confirm the macOS version, CPU type, and free disk space lines include the app limits, and the report has an `- App:` line. Pick **All apps** again and confirm the result has no app limit.
- [ ] **Report history:** run checks for All apps and for at least two apps. Confirm **Recent reports** lists them newest first, up to five, and each row shows the date, the app name or **All apps**, the Mac target, and the pass count. Run six checks and confirm only the last five stay. Click **Copy** on an older row and paste it here. Confirm the copied text matches that row's date, app, target, result, and pass count. Restart MacRunner and confirm the last five rows still show.
- [ ] **Copied report:** click **Copy report** and paste the text into this file. Confirm it includes the date, target, result, and one checklist line for each check. `PASS` checks use `- [x]` and `FAIL` checks use `- [ ]`.
- [ ] **Failed check:** with the Mac offline or SSH unavailable, run **Check Mac connection** again. Confirm failed checks show `FAIL` with a reason and **Copy report** includes the failed checks as `- [ ] FAIL`.
- [ ] **Refresh status:** connect the display and open **Clipboard**. Confirm the status line says **Mac clipboard refreshed** with the time. Make SSH fail and wait for the next refresh. Confirm the line says **Refresh failed** and gives the reason. Restore SSH and confirm it returns to a fresh message. To see the stale state, make one refresh take more than 9 seconds (for example, use a network delay or a slow SSH path) and confirm the line shows the stale message with the last refresh time until the slow refresh finishes.
- [ ] **Pause, resume, and Refresh now:** in **Clipboard**, click **Pause refresh**. Confirm the status line shows **Refresh paused** and the button says **Resume refresh**. Change the Mac clipboard and wait more than 3 seconds. Confirm the status line does not get a new refresh time. Close and open the panel on the same display connection and confirm it stays paused. Click **Refresh now** and confirm the cached text and status line update at once while paused. Click **Resume refresh** and confirm the button says **Pause refresh** and the 3-second refresh runs again. Make SSH fail, click **Refresh now**, and confirm the status line shows **Refresh failed** with the reason.
- [ ] **History delete and keyboard:** turn on **Keep recent clipboard history** and add at least three entries. Click an entry's delete button and confirm only that entry is removed. Focus a history entry, press Up and Down to move the selection, Tab to its delete button, press Enter to load the entry, and press Delete to remove the selected entry. Confirm a visible outline stays around the focused entry and its delete button during keyboard navigation.

### Readiness panel and clipboard UI result record

| Date | Tester | Browser and Mac | Result (pass / fail) | Notes |
| --- | --- | --- | --- | --- |
|  |  |  |  |  |

## Real Mac and Screen Sharing clipboard checks

The automated tests use a fake SSH host, fake `pbcopy` and `pbpaste` commands, and a fake VNC server. Run this checklist on a real Mac in remote Mac mode and through Screen Sharing. Record the date and result in the table at the end.

- [ ] `macrunner preflight` prints `PASS Clipboard copy (pbcopy)` and `PASS Clipboard paste (pbpaste)`. The preflight `pbcopy` check only confirms the command exists; the **Send to Mac** check below confirms a real write.
- [ ] **Copy from Mac** over SSH: copy text with lines, quotes, and non-Latin-1 symbols such as emoji. Confirm the box has the exact text, and Ctrl+C copies it to this PC.
- [ ] **Send to Mac** over SSH: send text with lines, quotes, and emoji. Confirm Command+V in macOS pastes the exact text.
- [ ] Limits and errors: 64,000 characters pass. 64,001 characters fail. A null character and invalid Unicode fail with clear messages. An empty Mac clipboard shows the empty message.
- [ ] Display refresh and fallback: with the display connected, change the Mac clipboard and wait about 3 seconds. Confirm the status line shows a fresh refresh time. Make SSH fail, then click **Copy from Mac**. Confirm the box gets the new text with the warning that it used the last clipboard text read from the Mac over SSH, and the status line shows **Refresh failed** with the reason. Restore SSH, wait for another refresh, and confirm the next text arrives and the status line returns to fresh. Disconnect the display and confirm SSH clipboard reads stop.
- [ ] Screen Sharing display fallback: make SSH fail before you connect the display (for example, stop Remote Login or use a wrong port). Connect the display, copy text on the Mac so Screen Sharing sends it, then click **Copy from Mac**. Confirm it uses the display clipboard and shows the warning about `?` for characters above Latin-1.
- [ ] Local QEMU VM display: confirm display clipboard text usually does not cross into the VM, and SSH is used instead.
- [ ] Shortcut and history: Ctrl+Shift+X (Command+Shift+X on a Mac) opens the panel. Turn on **Keep recent clipboard history**, add more than 10 entries, and confirm the order and the 10-entry limit. Click an entry, use the per-entry delete button, test Up, Down, Enter, Delete, and Tab to the delete button, click **Clear history**, and disconnect the display to confirm the list clears.

### Result record

| Date | Tester | Mac model and macOS | Mode (remote Mac / Screen Sharing / local QEMU) | Result (pass / fail) | Notes |
| --- | --- | --- | --- | --- | --- |
|  |  |  |  |  |  |

## Windows verification: 2026-12-23 safe install, smoke test, and doctor

### Test PC

| Item | Value |
| --- | --- |
| OS | Windows 11, 64-bit, build 26300 |
| PowerShell | Windows PowerShell 5.1.26100.10248 |
| Python | 3.12.10 |
| 7-Zip | 26.04 (x64), `C:\Program Files\7-Zip\7z.exe` |
| WHPX | `HypervisorPlatform` enabled and Windows hypervisor running |
| OpenSSH | `ssh.exe` and `scp.exe` found on `PATH` |

### Safe install

The install used a temporary program folder and a temporary data folder. It did not create shortcuts, change the user PATH, launch MacRunner, change 7-Zip, or add a Windows Settings > Apps entry.

```
set "MACRUNNER_HOME=%TEMP%\macrunner-safe2.RgzUCJ\data"
set "MACRUNNER_NO_PAUSE=1"
install.cmd -InstallDir "%TEMP%\macrunner-safe2.RgzUCJ\app" -NoShortcuts -NoPath -NoLaunch -No7Zip -NoRegister
```

Result: exit code 0.

- Copied `macrunner`, `MacRunner.pyw`, `bin\macrunner.cmd`, `bin\macrunner_cli.py`, smoke-test scripts, and docs.
- Wrote `.macrunner-install`.
- Printed the correct start command for a no-shortcut install.
- Left the uninstall registry key absent.
- Re-running the same command over the existing temp install kept the temp data folder and exited 0.
- Running the installed `uninstall.cmd -Quiet` returned 0; the temp program folder was removed after the command returned, the temp data folder stayed, and no registry key was created.

### Smoke test

Command: `smoke-test.cmd` from the installed folder, with the temp `MACRUNNER_HOME`.

Result: exit code 1.

- PASS: Windows 11, 64-bit (build 26300).
- PASS: Python 3.12.10.
- PASS: MacRunner files (version 1.0.0 can start from the install folder).
- PASS: 7-Zip 26.04 (x64).
- PASS: WHPX enabled and the Windows hypervisor is running.
- FAIL: VM setup readiness. QEMU, OpenCore, recovery image, disk, OVMF, and Apple OSK are not set up in the empty temporary data folder. This is expected because the safe check did not download or create VM files.

### Doctor and diagnostics

Commands from the installed folder with the temp `MACRUNNER_HOME`:

```
bin\macrunner.cmd doctor
bin\macrunner.cmd doctor --json
bin\macrunner.cmd diagnostics
```

Results:

- `doctor`: exit code 1 because the VM is not set up, no traceback. 4 checks passed, 4 warnings, 6 failures. The failures are missing QEMU, macOS disk image, OpenCore boot image, OVMF firmware, macOS recovery image, and Apple OSK. The warnings are VM setup not done, VM stopped, SSH checked after VM start, and VNC not ready. The passed checks are Windows, 7-Zip, OpenSSH client, and library folder writable.
- `doctor --json`: valid JSON with the same 14 checks (4 ok, 4 warn, 6 fail); stderr was empty.
- `diagnostics`: exit code 0, valid redacted JSON; platform Windows 11 AMD64 Python 3.12.10; stderr was empty.

### Problems found and fixed

1. `macrunner doctor`, `macrunner diagnostics`, and `macrunner runtime ...` crashed after finishing when the context tried to call `AppContext.close()`. Added `AppContext.close()` to stop background helpers, used it from server shutdown, and added tests. Verified on the installed copy: `doctor` and `diagnostics` no longer print a traceback.
2. The installer printed "Open MacRunner from the Start Menu or the desktop shortcut" when `-NoShortcuts` was used. It now prints a matching next step.
3. The installer had no way to skip the Windows Settings > Apps entry for temporary test installs. Added `-NoRegister` and documented it in `docs/SETUP.md`.
4. `uninstall.cmd` returned exit code 1 with "The system cannot find the path specified." after removing its own install folder, because the running batch file was deleted with the folder. `uninstall.ps1` now defers program-folder removal when it runs from the install folder, after the caller finishes. Verified with the temp install: uninstall returned 0 and the folder was removed shortly after.
5. Closing a browser page during a request could print a Windows "connection aborted" traceback in the server log. The server now treats that close like the other disconnected-client errors.

### Not verified in this run

- Real VM setup downloads and disk creation.
- A real macOS first boot, VM display/VNC, SSH login, app launch, and app install.
- A full permanent install with shortcuts, PATH, auto-launch, and Settings > Apps entry.
- The macOS first-boot run was not started.
