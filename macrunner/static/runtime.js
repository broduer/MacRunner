/* ---------- Runtime page and actions ---------- */

export function createRuntimeController({
  state,
  api,
  esc,
  icon,
  isBusy,
  setBusy,
  toast,
  showError,
  copyText,
  backupOpBusy,
  disconnectVNC,
  doctorSummaryHtml,
  renderCheckRow,
  runtimeCardInner,
  runtimeCardSignature,
  syncDiagnosticsButtons,
  syncDoctorButtons,
  syncStage,
  updateDirtyNote,
  refreshOverview,
  refreshOverviewChecks,
  refreshRuntimeCard,
  refreshDiskDom,
  refreshTransferDom,
  refreshStorageDom,
  refreshBackupsDom,
  renderRoute,
  loadCommandPreview,
  loadDoctor,
  loadVmLogs,
  loadVmSetup,
  maybeAutoConnectDisplay,
}) {
  /* ---------- Runtime page ---------- */

  function runtimeField({ id, label, value = "", type = "text", hint = "", optional = false, placeholder = "", mono = false, span2 = false, min, max, step, autocomplete = "off" }) {
    const attrs = [
      `id="${esc(id)}"`, `type="${esc(type)}"`, `value="${esc(value ?? "")}"`,
      `placeholder="${esc(placeholder)}"`, `autocomplete="${esc(autocomplete)}"`,
      min !== undefined ? `min="${esc(min)}"` : "",
      max !== undefined ? `max="${esc(max)}"` : "",
      step !== undefined ? `step="${esc(step)}"` : "",
    ].filter(Boolean).join(" ");
    return `
    <div class="field ${span2 ? "span-2" : ""}">
      <label for="${esc(id)}">${esc(label)}${optional ? `<span class="optional">optional</span>` : ""}</label>
      <input class="input ${mono ? "mono" : ""}" ${attrs}>
      ${hint ? `<span class="hint">${esc(hint)}</span>` : ""}
    </div>`;
  }

  function runtimeSelect({ id, label, value, options, hint = "", span2 = false }) {
    return `
    <div class="field ${span2 ? "span-2" : ""}">
      <label for="${esc(id)}">${esc(label)}</label>
      <select class="input" id="${esc(id)}">
        ${options.map(([optionValue, text]) => `<option value="${esc(optionValue)}" ${String(value) === String(optionValue) ? "selected" : ""}>${esc(text)}</option>`).join("")}
      </select>
      ${hint ? `<span class="hint">${esc(hint)}</span>` : ""}
    </div>`;
  }

  function sshKeyPanelHtml() {
    const info = state.sshKey;
    if (!info) {
      return `<div class="ssh-key-panel"><div class="doctor-loading"><span class="spinner"></span>Checking the MacRunner SSH key…</div></div>`;
    }
    const exists = Boolean(info.exists);
    const saved = Boolean(info.saved);
    const busy = isBusy("create-ssh-key");
    const keyPath = info.key_path || state.settings?.runtime?.ssh?.key_path || "";
    return `
    <div class="ssh-key-panel">
      <div class="ssh-key-head">
        <div class="ssh-key-title">
          <span class="ssh-key-icon">${icon("key")}</span>
          <div>
            <strong>${exists ? "MacRunner SSH key" : "Create a MacRunner SSH key"}</strong>
            <span>${exists ? (saved ? "This key is saved in Runtime settings. Add the public key line to ~/.ssh/authorized_keys in macOS." : "A key is on this PC. Press Use this key to save it in Runtime settings.") : "Make a new ed25519 key in the MacRunner data folder. MacRunner never overwrites an existing key."}</span>
          </div>
        </div>
        <button class="btn btn-soft btn-sm" type="button" data-action="create-ssh-key" ${busy ? "disabled" : ""}>${busy ? `<span class="spinner"></span>Working…` : `${icon("key")}${exists ? "Use this key" : "Create SSH key"}`}</button>
      </div>
      ${exists && info.public_key ? `
        <div class="ssh-key-public">
          <label for="ssh-public-key">Public key line · add it to ~/.ssh/authorized_keys in macOS</label>
          <div class="ssh-key-copy-row">
            <textarea class="input mono" id="ssh-public-key" rows="2" readonly>${esc(info.public_key)}</textarea>
            <button class="btn btn-ghost" type="button" data-action="copy-ssh-key">${icon("copy")}Copy</button>
          </div>
          <span class="hint">Private key file: <code>${esc(keyPath)}</code>. Keep it on this PC.</span>
        </div>` : ""}
    </div>`;
  }

  function sshKeySignature() {
    const info = state.sshKey;
    return JSON.stringify([info?.exists, info?.public_key, info?.key_path, info?.saved, info?.configured_key_path, state.settings?.runtime?.ssh?.key_path, isBusy("create-ssh-key")]);
  }

  function syncSshKeyPanel(force = false) {
    const host = document.getElementById("ssh-key-host");
    if (!host) return;
    const sig = sshKeySignature();
    if (!force && host.dataset.sig === sig) return;
    host.dataset.sig = sig;
    host.innerHTML = sshKeyPanelHtml();
  }

  function firstBootGuide() {
    return state.overview?.first_boot || null;
  }

  function firstBootCommand(commandId) {
    const steps = firstBootGuide()?.steps || [];
    for (const step of steps) {
      const command = (step.commands || []).find((item) => item.id === commandId);
      if (command) return command;
    }
    return null;
  }

  const FIRST_BOOT_ACTION_ICONS = {
    "open-vm-setup": "bolt",
    "start-vm": "play",
    "create-ssh-key": "key",
    "test-runtime": "plug",
    "connect-display": "desktop",
  };

  function firstBootActionBusy(action) {
    return Boolean({ "start-vm": isBusy("start-vm"), "create-ssh-key": isBusy("create-ssh-key"), "test-runtime": isBusy("test-runtime") }[action]);
  }

  function firstBootActionsHtml(step) {
    const actions = step.actions || [];
    if (!actions.length) return "";
    return `<div class="first-boot-actions">${actions.map((item, index) => {
      const busy = firstBootActionBusy(item.action);
      const disabled = busy || ((item.action === "open-vm-setup" || item.action === "start-vm") && backupOpBusy());
      let label = `${icon(FIRST_BOOT_ACTION_ICONS[item.action] || "bolt")}${esc(item.label || "")}`;
      if (busy) {
        if (item.action === "start-vm") label = `<span class="spinner"></span>Starting…`;
        else if (item.action === "create-ssh-key") label = `<span class="spinner"></span>Working…`;
        else if (item.action === "test-runtime") label = `<span class="spinner"></span>Testing…`;
      }
      return `<button class="btn ${index === 0 ? "btn-primary" : "btn-soft"} btn-sm" type="button" data-action="${esc(item.action)}"${disabled ? " disabled" : ""}>${label}</button>`;
    }).join("")}</div>`;
  }

  function firstBootCommandsHtml(step) {
    const commands = step.commands || [];
    if (!commands.length) return "";
    return `<div class="first-boot-commands">${commands.map((command) => `
    <div class="first-boot-command">
      <div class="first-boot-command-head"><span>${esc(command.label || "Copy command")}</span><button class="btn btn-ghost btn-sm" type="button" data-action="copy-first-boot" data-command-id="${esc(command.id || "")}">${icon("copy")}Copy</button></div>
      <pre class="first-boot-command-text"><code>${esc(command.text || "")}</code></pre>
    </div>`).join("")}</div>`;
  }

  function firstBootPanelHtml() {
    const guide = firstBootGuide();
    if (!guide) {
      return `<div class="first-boot-panel"><div class="doctor-loading"><span class="spinner"></span>Loading first-boot guide…</div></div>`;
    }
    const steps = guide.steps || [];
    const completed = Number(guide.completed) || 0;
    const total = Number(guide.total) || steps.length;
    const complete = Boolean(guide.complete);
    const subtitle = complete ? "First boot is complete. MacRunner can install and launch apps." : "Follow the current step. MacRunner checks each step automatically.";
    const connect = guide.can_connect_display
      ? `<button class="btn btn-soft btn-sm" type="button" data-action="connect-display">${icon("desktop")}Connect display</button>`
      : "";
    return `
    <div class="first-boot-panel${complete ? " is-complete" : ""}">
      <div class="first-boot-head">
        <div class="first-boot-title"><span class="first-boot-icon">${icon("check")}</span><div><strong>First-boot guide</strong><span>${esc(subtitle)}</span></div></div>
        <div class="first-boot-head-side">${connect}<span class="first-boot-count">${completed} of ${total} done</span></div>
      </div>
      <ol class="first-boot-steps">
        ${steps.map((step, index) => {
            const status = step.status || (step.done ? "done" : "pending");
            const isCurrent = status === "current";
            const working = Boolean(step.working);
            let mark = String(index + 1);
            let markLabel = `Step ${index + 1} not done`;
            if (step.done) {
              mark = icon("check");
              markLabel = "Done";
            } else if (isCurrent && working) {
              mark = `<span class="spinner"></span>`;
              markLabel = "In progress";
            } else if (isCurrent) {
              markLabel = `Current step, step ${index + 1}`;
            }
            const instructions = isCurrent && (step.instructions || []).length
              ? `<ol class="first-boot-instructions">${step.instructions.map((item) => `<li>${esc(item)}</li>`).join("")}</ol>`
              : "";
            const commands = isCurrent ? firstBootCommandsHtml(step) : "";
            const actions = isCurrent ? firstBootActionsHtml(step) : "";
            return `
            <li class="first-boot-step is-${esc(status)}${working ? " is-working" : ""}"${isCurrent ? ' aria-current="step"' : ""}>
              <span class="first-boot-mark" role="img" aria-label="${esc(markLabel)}">${mark}</span>
              <div class="first-boot-main">
                <div class="first-boot-step-head"><strong>${esc(step.title || "")}</strong>${isCurrent ? `<span class="first-boot-badge">${working ? "Working" : "Current step"}</span>` : ""}</div>
                <span class="first-boot-detail">${esc(step.detail || "")}</span>
                ${instructions}${commands}${actions}
              </div>
            </li>`;
          }).join("")}
      </ol>
    </div>`;
  }

  function firstBootSignature() {
    return JSON.stringify([
      firstBootGuide(),
      isBusy("create-ssh-key"), isBusy("start-vm"), isBusy("test-runtime"), isBusy("start-setup"), backupOpBusy(),
    ]);
  }

  function syncFirstBootPanel(force = false) {
    const host = document.getElementById("first-boot-host");
    if (!host) return;
    const sig = firstBootSignature();
    if (!force && host.dataset.sig === sig) return;
    host.dataset.sig = sig;
    host.innerHTML = firstBootPanelHtml();
  }

  function syncRuntimeHelperUi(force = false) {
    syncSshKeyPanel(force);
    syncFirstBootPanel(force);
  }

  async function loadSshKey({ force = true } = {}) {
    try {
      state.sshKey = await api("/api/runtime/ssh-key");
    } catch {
      if (!state.sshKey) state.sshKey = { exists: false, key_path: "", public_key: "", saved: false };
    }
    syncSshKeyPanel(force);
    syncFirstBootPanel(force);
  }

  async function createSshKey() {
    if (isBusy("create-ssh-key")) return;
    setBusy("create-ssh-key", true);
    syncSshKeyPanel(true);
    syncFirstBootPanel(true);
    try {
      const data = await api("/api/runtime/ssh-key", { method: "POST", json: {} });
      state.sshKey = { ...(state.sshKey || {}), ...data, exists: true, saved: true };
      if (state.settings?.runtime?.ssh) state.settings.runtime.ssh.key_path = data.key_path || "";
      const field = document.getElementById("f-ssh-key");
      if (field) field.value = data.key_path || "";
      await refreshOverview({ silent: true });
      syncSshKeyPanel(true);
      syncFirstBootPanel(true);
      refreshRuntimeLivePanel(true);
      toast(data.created ? "SSH key created and saved in Runtime settings." : "Existing MacRunner SSH key saved in Runtime settings.", "success", 5000);
      loadDoctor({ refresh: true, quiet: true });
    } catch (error) {
      showError(error, "MacRunner could not create the SSH key.");
    } finally {
      setBusy("create-ssh-key", false);
      syncSshKeyPanel(true);
      syncFirstBootPanel(true);
    }
  }

  async function copySshKey() {
    const text = state.sshKey?.public_key || "";
    if (!text) {
      toast("Create an SSH key first.", "warn");
      return;
    }
    const ok = await copyText(text);
    toast(ok ? "Public key copied. Add it to ~/.ssh/authorized_keys on the Mac." : "Copy failed. Select the public key and copy it manually.", ok ? "success" : "warn", 5000);
  }

  async function copyFirstBootCommand(commandId) {
    const command = firstBootCommand(commandId);
    if (!command?.text) {
      toast("There is no command to copy yet.", "warn");
      return;
    }
    const ok = await copyText(command.text);
    const copied = commandId === "authorize-ssh-key"
      ? "SSH key command copied. Paste it into Terminal inside macOS."
      : "Command copied.";
    toast(ok ? copied : "Copy failed. Select the command text and copy it manually.", ok ? "success" : "warn", 5000);
  }

  function runtimeFormHtml() {
    const rt = state.settings?.runtime;
    if (!rt) return `<div class="card form-card"><div class="doctor-loading"><span class="spinner"></span>Loading runtime settings…</div></div>`;
    const mode = state.formMode || rt.mode;
    const ssh = rt.ssh;
    const remote = rt.remote_vnc;
    const q = rt.qemu;
    const net = state.settings?.network || {};
    const startup = state.settings?.startup || {};
    const startupSupported = Boolean(startup.supported);
    const remoteHidden = mode !== "remote";
    const qemuHidden = mode !== "qemu";
    return `
    <form id="runtime-form" novalidate autocomplete="off">
      <fieldset class="mode-picker">
        <legend>Where macOS runs</legend>
        <label class="mode-option">
          <input type="radio" name="runtime-mode" value="qemu" ${mode === "qemu" ? "checked" : ""}>
          <span class="mode-card">
            <span class="mode-icon">${icon("desktop")}</span>
            <span class="mode-copy"><strong>On this PC · macOS VM <em class="mode-tag">Recommended</em></strong><span>QEMU runs macOS locally. Prepare macOS VM sets up the boot files, recovery image, disk, and OSK.</span></span>
            <span class="mode-radio" aria-hidden="true"></span>
          </span>
        </label>
        <label class="mode-option">
          <input type="radio" name="runtime-mode" value="remote" ${mode === "remote" ? "checked" : ""}>
          <span class="mode-card">
            <span class="mode-icon">${icon("globe")}</span>
            <span class="mode-copy"><strong>Remote Mac <em class="mode-tag">Optional</em></strong><span>Use a real Mac or an existing macOS VM over SSH and VNC as a second option.</span></span>
            <span class="mode-radio" aria-hidden="true"></span>
          </span>
        </label>
      </fieldset>

      <div class="form-stack">
        <section class="form-card" data-mode-panel="remote" ${remoteHidden ? "hidden" : ""}>
          <div class="form-card-head">
            <h2>Remote Mac connection</h2>
            <p>MacRunner uses SSH to copy and launch apps. The screen uses VNC (Screen Sharing on macOS).</p>
          </div>
          <div class="field-grid">
            ${runtimeField({ id: "f-remote-host", label: "Mac host name or IP", value: ssh.host, placeholder: "192.168.1.40 or mac-studio.local", hint: "Use a hostname or IPv4 address reachable from this PC on your LAN or VPN." })}
            ${runtimeField({ id: "f-remote-port", label: "SSH port", value: ssh.port, type: "number", min: 1, max: 65535, placeholder: "22" })}
            ${runtimeField({ id: "f-vnc-host", label: "VNC host", value: remote.host, optional: true, placeholder: "Same as Mac host", hint: "Leave empty to use the Mac host above." })}
            ${runtimeField({ id: "f-vnc-port", label: "VNC port", value: remote.port, type: "number", min: 1, max: 65535, placeholder: "5900", hint: "macOS Screen Sharing listens on port 5900 by default." })}
          </div>
        </section>

        <section class="form-card" data-mode-panel="qemu" ${qemuHidden ? "hidden" : ""}>
          <div class="form-card-head">
            <h2>Managed macOS VM</h2>
            <p><strong>Prepare macOS VM</strong> fills in every boot file automatically. Change memory, CPU cores, ports, and the Apple OSK here. Manual boot file paths are available under Boot files and paths.</p>
          </div>
          <div class="field-grid">
            ${runtimeSelect({ id: "f-accelerator", label: "Accelerator", value: q.accelerator, options: [["whpx", "WHPX · Windows Hypervisor Platform"], ["kvm", "KVM · Linux"], ["hvf", "HVF · macOS host"], ["tcg", "TCG · software emulation (slow)"]], hint: "Use WHPX on Windows. Turn on Windows Hypervisor Platform in Windows Features first." })}
            ${runtimeField({ id: "f-memory", label: "Memory (MB)", value: q.memory_mb, type: "number", min: 2048, max: 262144, step: 512, hint: "8192 MB is a good start for macOS." })}
            ${runtimeField({ id: "f-cores", label: "CPU cores", value: q.cpu_cores, type: "number", min: 1, max: 64, step: 1, hint: "Leave at least two cores for Windows." })}
            ${runtimeField({ id: "f-qemu-ssh-port", label: "VM SSH port", value: q.ssh_port, type: "number", min: 1, max: 65535, hint: "Forwarded from 127.0.0.1 on this PC to port 22 in macOS." })}
            ${runtimeField({ id: "f-qemu-vnc-port", label: "VM VNC port", value: q.vnc_port, type: "number", min: 5900, max: 5999, hint: "Must be between 5900 and 5999. The built-in display connects here." })}
            ${runtimeField({ id: "f-qmp-port", label: "QMP control port", value: q.qmp_port, type: "number", min: 1, max: 65535, hint: "Local control socket so MacRunner can stop QEMU cleanly." })}
            ${runtimeField({ id: "f-backup-keep", label: "Backups to keep", value: q.backup_keep, type: "number", min: 0, max: 100, step: 1, hint: "Keep at most this many newest backups. After a backup or restore, MacRunner removes the oldest other backups. The new or restored backup and its safety backup are always kept. Use 0 to keep all backups." })}
            ${runtimeField({ id: "f-backup-max-gb", label: "Backup storage limit (GB)", value: q.backup_max_gb, type: "number", min: 0, max: 4096, step: "0.5", hint: "Maximum total size of all VM disk backups. Use 0 for no limit. MacRunner removes old backups after a backup or restore, and refuses a backup that cannot fit." })}
            <div class="field span-2">
              <label for="f-osk">Apple OSK <span class="optional">${q.osk_configured ? "saved" : "set by Prepare macOS VM"}</span></label>
              <input class="input mono" id="f-osk" type="password" value="" placeholder="${q.osk_configured ? "Saved — leave blank to keep it" : "Prepare macOS VM sets a default Apple OSK"}" autocomplete="off">
              <span class="hint">Prepare macOS VM configures a default Apple OSK automatically. You can replace it with the OSK from an Apple Mac that you own. It is stored only in your local MacRunner config and always hidden in command previews and logs.</span>
              ${q.osk_configured ? `<label class="checkbox-field"><input type="checkbox" id="f-clear-osk"> Remove the saved OSK</label>` : ""}
            </div>
          </div>
          <details class="advanced">
            <summary>Boot files and paths</summary>
            <div class="advanced-body field-grid">
              ${runtimeField({ id: "f-qemu-dir", label: "QEMU folder", value: q.qemu_dir, optional: true, mono: true, placeholder: "C:\\Program Files\\qemu", hint: "Leave empty to search PATH and the default QEMU folder. You can also enter the full path to qemu-system-x86_64.exe.", span2: true })}
              ${runtimeSelect({ id: "f-disk-format", label: "Disk format", value: q.disk_format, options: [["qcow2", "qcow2 · QEMU disk image"], ["raw", "raw · raw disk image"]], hint: "Use qcow2 for a disk created with qemu-img, or raw for a raw image." })}
              ${runtimeField({ id: "f-disk", label: "macOS disk image", value: q.disk_image, mono: true, placeholder: "D:\\VMs\\macOS\\macos.qcow2", span2: true, hint: "The disk that holds your macOS installation." })}
              ${runtimeField({ id: "f-opencore", label: "OpenCore image", value: q.opencore_image, optional: true, mono: true, placeholder: "D:\\VMs\\macOS\\OpenCore.img", span2: true, hint: "The OpenCore boot disk built by Prepare macOS VM." })}
              ${runtimeField({ id: "f-ovmf-code", label: "OVMF code file", value: q.ovmf_code, optional: true, mono: true, placeholder: "D:\\VMs\\macOS\\OVMF_CODE.fd" })}
              ${runtimeField({ id: "f-ovmf-vars", label: "OVMF vars file", value: q.ovmf_vars, optional: true, mono: true, placeholder: "D:\\VMs\\macOS\\OVMF_VARS.fd" })}
              ${runtimeField({ id: "f-installer", label: "macOS recovery image", value: q.installer_image || "", optional: true, mono: true, placeholder: "C:\\Users\\you\\AppData\\Local\\MacRunner\\vm\\BaseSystem.img", span2: true, hint: "The BaseSystem.img installer attached to the VM. Prepare macOS VM downloads and converts it from Apple's recovery server." })}
            </div>
          </details>
          <details class="advanced">
            <summary>CPU model and extra QEMU arguments</summary>
            <div class="advanced-body field-grid">
              ${runtimeField({ id: "f-cpu-model", label: "CPU model", value: q.cpu_model, mono: true, span2: true, hint: "QEMU -cpu value. The default Skylake-Client profile supports AVX2 for macOS Sonoma and newer on WHPX." })}
              <div class="field span-2">
                <label for="f-extra-args">Extra QEMU arguments</label>
                <textarea class="input mono" id="f-extra-args" rows="3" placeholder="-device virtio-serial-pci">${esc(q.extra_args || "")}</textarea>
                <span class="hint">Appended to the end of the QEMU command. On Windows, wrap paths with spaces in double quotes.</span>
              </div>
            </div>
          </details>
        </section>

        <section class="form-card" data-mode-panel="qemu" ${qemuHidden ? "hidden" : ""}>
          <div class="form-card-head">
            <h2>Downloads and proxy</h2>
            <p>Use an HTTP proxy for Prepare macOS VM downloads on a restricted network. Offline import does not use the network.</p>
          </div>
          <div class="field-grid">
            ${runtimeField({ id: "f-proxy-url", label: "HTTP proxy URL", value: net.proxy_url || "", optional: true, mono: true, placeholder: "http://proxy.example.com:8080", hint: "Only http:// proxy URLs are supported. HTTPS downloads use CONNECT through this proxy. Leave empty to use the system network settings." })}
            ${runtimeField({ id: "f-no-proxy", label: "Proxy bypass list", value: net.no_proxy || "", optional: true, mono: true, placeholder: "localhost, 127.0.0.1, .corp.example", hint: "Host names, IP addresses, or suffixes that connect directly. Separate them with commas." })}
            ${runtimeField({ id: "f-proxy-username", label: "Proxy user name", value: net.proxy_username || "", optional: true, hint: "Set both the user name and password, or leave both empty." })}
            ${runtimeField({ id: "f-proxy-password", label: "Proxy password", value: "", type: "password", optional: true, placeholder: net.proxy_password_configured ? "Saved — leave blank to keep it" : "Optional proxy password", hint: "Stored only in your local MacRunner config and hidden from settings, diagnostics, and logs." })}
            <div class="field span-2">
              ${net.proxy_password_configured ? `<label class="checkbox-field"><input type="checkbox" id="f-clear-proxy-password"><span>Remove the saved proxy password and user name.</span></label>` : ""}
              <span class="hint">When this PC cannot reach Apple or the QEMU download server directly, set an HTTP proxy here. On a fully offline PC, use Import VM files in the Prepare macOS VM window.</span>
            </div>
          </div>
        </section>

        <section class="form-card" data-mode-panel="qemu" ${qemuHidden ? "hidden" : ""}>
          <div class="form-card-head">
            <h2>Daily use</h2>
            <p>Choose what MacRunner does when it starts or exits. These options apply to the local macOS VM.</p>
          </div>
          <div class="daily-options">
            <div class="daily-option">
              <label class="checkbox-field"><input type="checkbox" id="f-auto-start-vm" ${rt.auto_start_vm ? "checked" : ""}><span>Start the VM when MacRunner opens</span></label>
              <span class="hint">MacRunner starts the local macOS VM when the server starts, if the VM files are ready. If starting fails, MacRunner stays open and shows a warning.</span>
            </div>
            <div class="daily-option">
              <label class="checkbox-field"><input type="checkbox" id="f-auto-connect-display" ${rt.auto_connect_display ? "checked" : ""}><span>Connect the display automatically</span></label>
              <span class="hint">When the local VM is running, MacRunner opens the display and switches to Overview. A manual disconnect stays disconnected.</span>
            </div>
            <div class="daily-option">
              <label class="checkbox-field"><input type="checkbox" id="f-stop-vm-on-exit" ${rt.stop_vm_on_exit ? "checked" : ""}><span>Stop the VM when MacRunner exits</span></label>
              <span class="hint">Ask macOS to shut down cleanly when the MacRunner server stops with Ctrl+C or a normal stop signal. A forced kill cannot run this cleanup.</span>
            </div>
          </div>
        </section>

        <section class="form-card">
          <div class="form-card-head">
            <h2>Windows sign-in and tray</h2>
            <p>Keep MacRunner ready after sign-in without keeping the browser open.</p>
          </div>
          <div class="daily-options">
            <div class="daily-option">
              <label class="checkbox-field"><input type="checkbox" id="f-start-at-sign-in" ${rt.start_at_sign_in ? "checked" : ""} ${startupSupported ? "" : "disabled"}><span>Start MacRunner at Windows sign-in and keep it in the tray</span></label>
              <span class="hint">${startupSupported
                  ? `Adds MacRunner to your Windows sign-in items. At sign-in, MacRunner starts without a browser window and shows a tray icon. The tray menu opens MacRunner or exits cleanly. In local VM mode, turn on Start the VM when MacRunner opens to boot the VM at sign-in. Open MacRunner from the tray to show the page and connect the display. The tray icon and sign-in item update when you save. If the tray icon does not appear, restart MacRunner.${startup.registered && !startup.matches ? " The saved sign-in entry points to an old location. Save again to repair it." : ""}`
                  : "Windows only. This setting is available when MacRunner runs on Windows."}</span>
            </div>
          </div>
        </section>

        <section class="form-card">
          <div class="form-card-head">
            <h2>Mac login (SSH)</h2>
            <p>Use the macOS account MacRunner should control. In Managed VM mode this is the account inside the VM; in Remote Mac mode it is your account on that Mac.</p>
          </div>
          <div class="field-grid">
            ${runtimeField({ id: "f-ssh-user", label: "SSH user name", value: ssh.user, placeholder: "macrunner", hint: "The short user name shown in macOS Settings → Users & Groups." })}
            ${runtimeField({ id: "f-ssh-key", label: "Private key file", value: ssh.key_path, mono: true, placeholder: "C:\\Users\\you\\.ssh\\macrunner_ed25519", hint: "Leave empty to use your SSH agent or default key. The key stays on this PC." })}
          </div>
          <div id="ssh-key-host" class="ssh-key-host">${sshKeyPanelHtml()}</div>
          <details class="advanced">
            <summary>SSH key command line (manual)</summary>
            <div class="advanced-body">
              <pre class="code-block">ssh-keygen -t ed25519 -f "$env:USERPROFILE\.ssh\macrunner_ed25519"
type "$env:USERPROFILE\.ssh\macrunner_ed25519.pub"</pre>
              <p class="field hint" style="margin-top:8px">Add the public key line to <code>~/.ssh/authorized_keys</code> on the Mac. Full steps are in the <a class="text-link" href="#/guide">setup guide</a>.</p>
            </div>
          </details>
        </section>

        <div id="first-boot-host" class="first-boot-host"${mode !== "qemu" ? " hidden" : ""}>${firstBootPanelHtml()}</div>

        <div class="form-error" id="runtime-form-error" role="alert" hidden></div>
        <div class="form-footer">
          <button class="btn btn-primary" type="submit" id="save-settings-btn" ${isBusy("save-settings") ? "disabled" : ""}>${isBusy("save-settings") ? `<span class="spinner"></span>Saving…` : `${icon("check")}Save changes`}</button>
          <button class="btn btn-ghost" type="button" id="test-runtime-btn" data-action="test-runtime" ${isBusy("test-runtime") ? "disabled" : ""}>${isBusy("test-runtime") ? `<span class="spinner"></span>Testing…` : `${icon("plug")}Test connection`}</button>
          <span class="dirty-note ${state.settingsDirty ? "is-visible" : ""}" id="runtime-dirty-note"><span class="dot"></span>Unsaved changes</span>
        </div>
      </div>
    </form>`;
  }

  function refreshRuntimeLivePanel(force = false) {
    const host = document.getElementById("runtime-live-panel");
    if (host) {
      const sig = runtimeCardSignature();
      if (force || host.dataset.sig !== sig) {
        host.dataset.sig = sig;
        host.innerHTML = runtimeCardInner();
      }
    }
    syncRuntimeHelperUi();
    syncDiagnosticsButtons();
    refreshBackupsDom();
  }

  function doctorFullHtml() {
    if (state.doctorLoading && !state.doctor) {
      return `<div class="doctor-loading"><span class="spinner"></span>Running readiness checks…</div>`;
    }
    if (!state.doctor) {
      return `<div class="doctor-loading"><span>No checks have run yet.</span><button class="btn btn-ghost btn-sm" type="button" data-action="refresh-doctor">Run checks</button></div>`;
    }
    return `<div class="check-list doctor-list-full">${state.doctor.checks.map((check) => renderCheckRow(check)).join("")}</div>`;
  }

  function refreshDoctorDom() {
    const full = document.getElementById("doctor-full");
    if (full) full.innerHTML = doctorFullHtml();
    const summary = document.getElementById("runtime-doctor-summary");
    if (summary) summary.innerHTML = doctorSummaryHtml(state.doctor);
    refreshOverviewChecks();
    syncDoctorButtons();
  }

  function runtimePageHtml() {
    return `
    <section class="page-head compact">
      <div>
        <h1>Runtime</h1>
        <p class="lede">Choose where macOS runs. MacRunner copies apps there, opens them, and brings that Mac's screen back to this PC.</p>
      </div>
      <div class="head-actions">
        <button class="btn btn-ghost btn-lg" type="button" data-action="copy-diagnostics">${icon("file")}Copy diagnostics</button>
        <a class="btn btn-ghost btn-lg" href="/api/support/bundle" download>${icon("download")}Download support bundle</a>
        <a class="btn btn-ghost btn-lg" href="#/guide">${icon("guide")}Setup guide</a>
      </div>
    </section>
    <div class="runtime-layout">
      <div class="runtime-main-col">
        <div id="runtime-setup-host"></div>
        <div id="runtime-preflight-host"></div>
        <div data-queue-host="runtime"></div>
        <div id="runtime-job-history-host"></div>
        <div id="runtime-backups-host"></div>
        <div id="runtime-disk-host"></div>
        <div id="runtime-transfer-host"></div>
        <div id="runtime-storage-host"></div>
        <div id="runtime-bundle-host"></div>
        <div id="runtime-form-host">${runtimeFormHtml()}</div>
      </div>
      <aside class="runtime-side" aria-label="Runtime status">
        <div class="live-card" id="runtime-live-panel"></div>
        <div class="code-card">
          <div class="code-head"><h3>QEMU command preview</h3><span class="code-sub">OSK hidden</span><button class="btn btn-icon btn-sm" type="button" data-action="copy-command" aria-label="Copy QEMU command" title="Copy command">${icon("copy")}</button></div>
          <pre class="code-block" id="command-preview"></pre>
        </div>
        <div class="code-card">
          <div class="code-head"><h3>VM log</h3><span class="code-sub">Last 80 lines</span><button class="btn btn-icon btn-sm" type="button" data-action="refresh-log" aria-label="Refresh VM log" title="Refresh log">${icon("refresh")}</button></div>
          <pre class="code-block is-log" id="qemu-log"></pre>
        </div>
      </aside>
    </div>
    <section class="section doctor-section">
      <div class="section-head">
        <div><h2>System checks</h2><p class="section-sub">Tools, boot files, SSH login, and screen sharing in one place.</p></div>
        <div class="head-actions"><span class="doctor-summary" id="runtime-doctor-summary">${doctorSummaryHtml(state.doctor)}</span><button class="btn btn-ghost btn-sm" type="button" data-action="refresh-doctor" data-doctor-button ${state.doctorLoading ? "disabled" : ""}>${state.doctorLoading ? `<span class="spinner"></span>Checking…` : `${icon("refresh")}Check again`}</button></div>
      </div>
      <div id="doctor-full">${doctorFullHtml()}</div>
    </section>`;
  }

  /* ---------- Runtime actions ---------- */

  function showFormError(message) {
    const node = document.getElementById("runtime-form-error");
    if (!node) {
      toast(message, "error");
      return;
    }
    node.hidden = false;
    node.innerHTML = `${icon("alert")}<span></span>`;
    node.querySelector("span").textContent = message;
  }

  function clearFormError() {
    const node = document.getElementById("runtime-form-error");
    if (node) node.hidden = true;
  }

  function syncRuntimeFormButtons() {
    const saveBtn = document.getElementById("save-settings-btn");
    if (saveBtn) {
      const busy = isBusy("save-settings");
      saveBtn.disabled = busy;
      saveBtn.innerHTML = busy ? `<span class="spinner"></span>Saving…` : `${icon("check")}Save changes`;
    }
    const testBtn = document.getElementById("test-runtime-btn");
    if (testBtn) {
      const busy = isBusy("test-runtime");
      testBtn.disabled = busy;
      testBtn.innerHTML = busy ? `<span class="spinner"></span>Testing…` : `${icon("plug")}Test connection`;
    }
    updateDirtyNote();
  }

  function collectRuntimeForm() {
    const val = (id) => {
      const node = document.getElementById(id);
      return node ? String(node.value ?? "") : "";
    };
    const mode = document.querySelector('input[name="runtime-mode"]:checked')?.value || state.formMode || "qemu";
    return {
      clear_osk: Boolean(document.getElementById("f-clear-osk")?.checked),
      clear_proxy_password: Boolean(document.getElementById("f-clear-proxy-password")?.checked),
      runtime: {
        mode,
        auto_start_vm: Boolean(document.getElementById("f-auto-start-vm")?.checked),
        auto_connect_display: Boolean(document.getElementById("f-auto-connect-display")?.checked),
        stop_vm_on_exit: Boolean(document.getElementById("f-stop-vm-on-exit")?.checked),
        start_at_sign_in: Boolean(document.getElementById("f-start-at-sign-in")?.checked),
        ssh: {
          host: val("f-remote-host").trim(),
          port: val("f-remote-port"),
          user: val("f-ssh-user").trim(),
          key_path: val("f-ssh-key").trim(),
        },
        remote_vnc: {
          host: val("f-vnc-host").trim(),
          port: val("f-vnc-port"),
        },
        qemu: {
          qemu_dir: val("f-qemu-dir").trim(),
          accelerator: val("f-accelerator"),
          disk_image: val("f-disk").trim(),
          disk_format: val("f-disk-format"),
          opencore_image: val("f-opencore").trim(),
          ovmf_code: val("f-ovmf-code").trim(),
          ovmf_vars: val("f-ovmf-vars").trim(),
          installer_image: val("f-installer").trim(),
          osk: val("f-osk").trim(),
          memory_mb: val("f-memory"),
          cpu_cores: val("f-cores"),
          cpu_model: val("f-cpu-model").trim(),
          vnc_port: val("f-qemu-vnc-port"),
          ssh_port: val("f-qemu-ssh-port"),
          qmp_port: val("f-qmp-port"),
          extra_args: val("f-extra-args").trim(),
          backup_keep: val("f-backup-keep"),
          backup_max_gb: val("f-backup-max-gb"),
        },
      },
      network: {
        proxy_url: val("f-proxy-url").trim(),
        proxy_username: val("f-proxy-username").trim(),
        proxy_password: val("f-proxy-password"),
        no_proxy: val("f-no-proxy").trim(),
      },
    };
  }

  async function saveRuntimeSettings({ silent = false, rerender = false } = {}) {
    const form = document.getElementById("runtime-form");
    if (!form) return true;
    clearFormError();
    setBusy("save-settings", true);
    syncRuntimeFormButtons();
    let saved = false;
    const previousAutoConnect = Boolean(state.settings?.runtime?.auto_connect_display);
    try {
      const data = await api("/api/settings", { method: "PUT", json: collectRuntimeForm() });
      state.settings = data;
      state.settingsDirty = false;
      state.formMode = data.runtime.mode;
      if (!previousAutoConnect && data.runtime?.auto_connect_display) state.autoConnectDone = false;
      saved = true;
      await refreshOverview({ refresh: true, silent: true });
      loadVmSetup({ silent: true });
      if (rerender && state.route === "runtime") {
        renderRoute({ preserveFocus: true });
      }
      refreshRuntimeCard();
      refreshRuntimeLivePanel(true);
      refreshDiskDom(true);
      refreshTransferDom(true);
      refreshStorageDom(true);
      syncStage(false);
      if (!silent) toast("Runtime settings saved.", "success");
      loadCommandPreview();
      if (!silent) loadDoctor({ quiet: true });
    } catch (error) {
      showFormError(error.message || "The settings could not be saved.");
      toast(error.message || "The settings could not be saved.", "error");
    } finally {
      setBusy("save-settings", false);
      syncRuntimeFormButtons();
      if (saved && silent && state.route === "runtime") refreshRuntimeLivePanel(true);
    }
    return saved;
  }

  async function handleRuntimeSubmit(event) {
    event.preventDefault();
    await saveRuntimeSettings({ silent: false, rerender: true });
  }

  function handleRuntimeModeChange(event) {
    if (!event.target?.matches?.('input[name="runtime-mode"]')) return;
    state.formMode = event.target.value;
    document.querySelectorAll("[data-mode-panel]").forEach((panel) => {
      panel.hidden = panel.dataset.modePanel !== state.formMode;
    });
    const firstBoot = document.getElementById("first-boot-host");
    if (firstBoot) firstBoot.hidden = state.formMode !== "qemu";
    state.settingsDirty = true;
    updateDirtyNote();
    clearFormError();
  }

  async function testRuntime() {
    if (isBusy("test-runtime")) return;
    setBusy("test-runtime", true);
    refreshRuntimeCard();
    refreshRuntimeLivePanel(true);
    syncStage(false);
    syncRuntimeFormButtons();
    try {
      if (state.route === "runtime" && document.getElementById("runtime-form")) {
        const saved = await saveRuntimeSettings({ silent: true, rerender: true });
        if (!saved) return;
      }
      const data = await api("/api/runtime/test", { method: "POST" });
      if (state.overview) state.overview.runtime = data.runtime;
      if (data.ok) {
        const mac = data.runtime.macos || {};
        toast(`Connected to macOS ${mac.version || ""} (${mac.arch || "Mac"}) on ${mac.hostname || "the Mac"}.`, "success");
      } else {
        toast(data.runtime.reason || "The Mac did not answer.", "warn", 7000);
      }
      await refreshOverview({ silent: true });
      loadDoctor({ refresh: true, quiet: true });
    } catch (error) {
      showError(error, "The connection test failed.");
    } finally {
      setBusy("test-runtime", false);
      refreshRuntimeCard();
      refreshRuntimeLivePanel(true);
      syncStage(false);
      syncRuntimeFormButtons();
      if (state.route === "runtime") loadVmLogs();
    }
  }

  async function startVm() {
    if (isBusy("start-vm")) return;
    setBusy("start-vm", true);
    refreshRuntimeCard();
    refreshRuntimeLivePanel(true);
    syncStage(false);
    try {
      const data = await api("/api/runtime/qemu/start", { method: "POST" });
      if (data.already_running) toast("The macOS VM is already running.", "info");
      else toast("Starting the macOS VM. Wait for macOS to boot, then connect the display.", "success", 6500);
      await refreshOverview({ silent: true });
      if (state.route === "runtime") {
        loadVmLogs();
        loadDoctor({ refresh: true, quiet: true });
      }
      if (state.settings?.runtime?.auto_connect_display && state.overview?.runtime?.vm?.running) {
        state.autoConnectDone = false;
        await maybeAutoConnectDisplay();
      }
    } catch (error) {
      showError(error, "QEMU could not start.");
    } finally {
      setBusy("start-vm", false);
      refreshRuntimeCard();
      refreshRuntimeLivePanel(true);
      syncStage(false);
      syncRuntimeFormButtons();
    }
  }

  async function stopVm() {
    if (isBusy("stop-vm")) return;
    setBusy("stop-vm", true);
    refreshRuntimeCard();
    refreshRuntimeLivePanel(true);
    syncStage(false);
    toast("Requesting a clean macOS shutdown. MacRunner forces the VM to stop if macOS does not exit in time.", "info", 5000);
    try {
      const data = await api("/api/runtime/qemu/stop", { method: "POST" });
      if (!data.was_running) toast("The macOS VM was not running.", "info");
      else if (data.forced) toast("macOS did not shut down in time. MacRunner forced the VM to stop.", "warn", 7000);
      else if (data.shutdown === "exited") toast("The macOS VM exited before the shutdown request was delivered.", "info", 6000);
      else toast("The macOS VM shut down cleanly.", "success");
      if (state.vnc.status !== "idle") await disconnectVNC({ silent: true });
      await refreshOverview({ silent: true });
      if (state.settings?.runtime?.auto_connect_display) state.autoConnectDone = false;
      if (state.route === "runtime") {
        loadVmLogs();
        loadDoctor({ refresh: true, quiet: true });
      }
    } catch (error) {
      showError(error, "QEMU could not stop.");
    } finally {
      setBusy("stop-vm", false);
      refreshRuntimeCard();
      refreshRuntimeLivePanel(true);
      syncStage(false);
      syncRuntimeFormButtons();
    }
  }

  return {
    clearFormError,
    copyFirstBootCommand,
    copySshKey,
    createSshKey,
    handleRuntimeModeChange,
    handleRuntimeSubmit,
    loadSshKey,
    refreshDoctorDom,
    refreshRuntimeLivePanel,
    runtimePageHtml,
    startVm,
    stopVm,
    syncFirstBootPanel,
    testRuntime,
  };
}
