# Windows verification record

This file records checks that ran on a real Windows PC. It does not replace the automated test suite.

## 2026-12-23: safe install, smoke test, and doctor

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
