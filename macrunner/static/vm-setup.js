/* ---------- Local macOS VM setup ---------- */

export function createVmSetupController({
  state,
  api,
  esc,
  icon,
  titleCase,
  fmtBytes,
  isBusy,
  setBusy,
  toast,
  showError,
  sleep,
  modalShell,
  openModal,
  closeModal,
  backupOpBusy,
  refreshSettings,
  refreshOverview,
  loadDoctor,
  loadCommandPreview,
  renderRoute,
  syncLive,
  refreshRuntimeCard,
  refreshRuntimeLivePanel,
  syncStage,
  updateSidebar,
  startVm,
  connectVNC,
}) {
  function setupIsActive(setup) {
    return Boolean(setup?.running) || setup?.status === "running" || setup?.status === "canceling";
  }

  function setupIsComplete(setup) {
    return Boolean(setup?.ready) && setup?.status === "done";
  }

  const VM_SETUP_MODAL = {
    title: "Prepare macOS VM",
    subtitle: "MacRunner gets QEMU, OpenCore, and Apple's recovery image, builds the boot disk, creates the macOS disk, and sets up the Apple OSK.",
  };

  function vmSetupModalConfig() {
    return { ...VM_SETUP_MODAL, body: vmSetupModalBody(), footer: vmSetupModalFooter(), size: "modal-lg" };
  }

  function labelForMacosVersion(id) {
    const versions = state.vmSetup?.macos_versions || [];
    const found = versions.find((item) => item.id === id);
    return found ? `${found.label} (${found.version})` : id ? titleCase(id) : "";
  }

  function ensureVmSetupForm() {
    const setup = state.vmSetup || {};
    const ids = (setup.macos_versions || []).map((item) => item.id);
    const fallback = setup.current_macos_version || setup.macos_version || setup.default_macos_version || "sonoma";
    const safeVersion = ids.includes(fallback) ? fallback : ids[0] || "sonoma";
    const baselineDisk = Number(setup.disk_gb) || Number(setup.default_disk_gb) || 80;
    if (!state.vmSetupForm) {
      state.vmSetupForm = { macos_version: safeVersion, disk_gb: baselineDisk, force: false };
    } else {
      if (!ids.includes(state.vmSetupForm.macos_version)) state.vmSetupForm.macos_version = safeVersion;
      if (!Number.isFinite(Number(state.vmSetupForm.disk_gb)) || Number(state.vmSetupForm.disk_gb) <= 0) state.vmSetupForm.disk_gb = baselineDisk;
    }
    return state.vmSetupForm;
  }

  function vmSetupPercent(step) {
    const progress = step?.progress;
    if (!progress || !progress.total) return null;
    return Math.max(0, Math.min(100, Math.round((Number(progress.done) / Number(progress.total)) * 100)));
  }

  function vmSetupStepsHtml(setup, { compact = false } = {}) {
    const steps = setup?.steps || [];
    if (!steps.length) return "";
    return `<ol class="setup-steps ${compact ? "is-compact" : ""}">${steps.map((step) => {
      let stateIcon = `<span class="setup-step-icon"><span class="setup-step-dot"></span></span>`;
      if (step.status === "done") stateIcon = `<span class="setup-step-icon is-done">${icon("check")}</span>`;
      else if (step.status === "active") stateIcon = `<span class="setup-step-icon is-active"><span class="spinner"></span></span>`;
      else if (step.status === "error") stateIcon = `<span class="setup-step-icon is-error">${icon("x")}</span>`;
      else if (step.status === "canceled") stateIcon = `<span class="setup-step-icon is-canceled">${icon("x")}</span>`;
      const pct = vmSetupPercent(step);
      let bar = "";
      if (step.status === "active") {
        bar = pct !== null ? `<div class="progress"><span style="width:${pct}%"></span></div>` : `<div class="progress is-indeterminate"><span></span></div>`;
      }
      const message = step.status === "pending" ? "" : step.message || "";
      const detail = step.status === "done" && step.detail ? `<span class="setup-step-detail" title="${esc(step.detail)}">${esc(step.detail)}</span>` : "";
      const badge = step.status === "done" ? `<span class="setup-step-badge">Done</span>` : step.status === "error" ? `<span class="setup-step-badge is-error">Failed</span>` : step.status === "canceled" ? `<span class="setup-step-badge">Canceled</span>` : step.status === "active" ? `<span class="setup-step-badge is-active">${pct !== null ? `${pct}%` : "Working"}</span>` : "";
      return `<li class="setup-step is-${esc(step.status)}">${stateIcon}<div class="setup-step-main"><div class="setup-step-top"><strong>${esc(step.label)}</strong>${badge}</div>${message ? `<span class="setup-step-msg">${esc(message)}</span>` : ""}${bar}${detail}</div></li>`;
    }).join("")}</ol>`;
  }

  function setupPillHtml(setup) {
    if (!setup) return `<span class="status-pill is-off"><span class="dot off"></span>Not checked</span>`;
    if (setupIsActive(setup)) return `<span class="status-pill is-warn"><span class="dot busy"></span>${setup.status === "canceling" ? "Stopping" : "Setting up"}</span>`;
    if (setupIsComplete(setup)) return `<span class="status-pill is-ok"><span class="dot"></span>Ready</span>`;
    if (setup.status === "error") return `<span class="status-pill is-warn"><span class="dot warn"></span>Needs attention</span>`;
    return `<span class="status-pill is-off"><span class="dot off"></span>Not set up</span>`;
  }

  function activeSetupStepMessage(setup) {
    const active = (setup?.steps || []).find((step) => step.status === "active");
    return active?.message || setup?.message || "Working…";
  }

  function setupActiveBannerHtml(setup) {
    return `<div class="setup-banner is-active"><span class="spinner"></span><div><strong>${setup.status === "canceling" ? "Stopping the setup…" : "Setting up your macOS VM"}</strong><span>${esc(activeSetupStepMessage(setup))}</span></div></div>`;
  }

  function setupErrorHtml(setup) {
    return `<div class="form-error" role="alert">${icon("alert")}<span>${esc(setup.message || "The VM setup stopped.")}</span></div>`;
  }

  function setupCancelButtonHtml(setup) {
    const canceling = setup.status === "canceling" || isBusy("cancel-setup");
    return `<button class="btn btn-danger-soft" type="button" data-action="cancel-vm-setup" ${canceling ? "disabled" : ""}>${canceling ? `<span class="spinner"></span>Stopping…` : `${icon("stop")}Cancel setup`}</button>`;
  }

  function setupPreflightHtml(preflight, { ready = false } = {}) {
    const checks = (preflight?.checks || []).filter((check) => check.status === "fail" || check.status === "warn");
    if (!checks.length) return "";
    const blockers = checks.filter((check) => check.status === "fail").length;
    const title = blockers ? (ready ? "Setup is ready; check these before the next setup" : "Setup needs attention") : "Setup checks";
    const note = blockers
      ? (ready ? "Your VM files are ready. Fix the failed check before you run setup again." : "Fix the failed check before setup can start.")
      : "Warnings do not stop setup.";
    return `
      <div class="setup-preflight">
        <div class="setup-preflight-head">${icon(blockers ? "alert" : "info", "icon-sm")}<strong>${esc(title)}</strong><span>${esc(note)}</span></div>
        <ul class="setup-preflight-list">
          ${checks.map((check) => `
            <li class="setup-preflight-row is-${esc(check.status)}">
              <span class="setup-preflight-icon" role="img" aria-label="${check.status === "fail" ? "Failed" : "Warning"}">${icon(check.status === "fail" ? "x" : "alert")}</span>
              <div>
                <strong>${esc(check.label)}</strong>
                <span>${esc(check.detail)}</span>
                ${check.fix ? `<span class="setup-preflight-fix">${esc(check.fix)}</span>` : ""}
              </div>
            </li>`).join("")}
        </ul>
      </div>`;
  }

  function vmSetupFormHtml(setup) {
    const form = ensureVmSetupForm();
    const versions = setup.macos_versions || [];
    const diskValues = [...new Set([64, 80, 128, Number(form.disk_gb)])].filter((value) => Number.isFinite(value) && value > 0).sort((a, b) => a - b);
    const ready = setupIsComplete(setup);
    return `
      <div class="setup-form">
        <fieldset class="setup-version-picker">
          <legend>macOS version</legend>
          <div class="setup-version-grid">
            ${versions.map((version) => `
              <label class="setup-version ${form.macos_version === version.id ? "is-selected" : ""}">
                <input type="radio" name="setup-macos" value="${esc(version.id)}" ${form.macos_version === version.id ? "checked" : ""}>
                <span class="setup-version-card">
                  <span class="setup-version-top"><strong>${esc(version.label)}</strong><span class="setup-version-num">${esc(version.version)}</span></span>
                  <span class="setup-version-note">${version.recommended ? "Recommended. The best match for most Intel Mac apps." : version.id === "sequoia" ? "Newer release. Pick it when an app asks for macOS 15." : "Newest release. Pick it when an app asks for macOS 26."}</span>
                  ${version.recommended ? `<span class="setup-version-badge">Recommended</span>` : ""}
                </span>
              </label>`).join("")}
          </div>
        </fieldset>
        <div class="field-grid setup-disk-row">
          <div class="field">
            <label for="setup-disk-gb">New disk size</label>
            <select class="input" id="setup-disk-gb" ${ready ? "disabled" : ""}>
              ${diskValues.map((gb) => `<option value="${gb}" ${Number(form.disk_gb) === gb ? "selected" : ""}>${gb} GB</option>`).join("")}
            </select>
            <span class="hint">${ready ? "Your existing macOS disk is kept. This size applies only after you move that disk away." : "A QEMU disk starts small and grows with macOS. An existing disk is always kept."}</span>
          </div>
          <div class="field">
            <label>MacRunner prepares</label>
            <ul class="setup-included">
              <li>${icon("check")}QEMU for Windows</li>
              <li>${icon("check")}OpenCore 1.0.8 with Lilu, VirtualSMC, and WhateverGreen</li>
              <li>${icon("check")}Apple recovery image for ${esc(labelForMacosVersion(form.macos_version) || "macOS")}</li>
              <li>${icon("check")}macOS disk and a default Apple OSK</li>
            </ul>
          </div>
        </div>
        <label class="checkbox-field"><input type="checkbox" id="setup-force" ${form.force ? "checked" : ""}> <span>Download QEMU, OpenCore, and the recovery image again. Your existing macOS disk is kept.</span></label>
      </div>
      <div class="setup-import">
        <div class="setup-import-head">
          <strong>Already have VM files?</strong>
          <span>Use an existing MacRunner data folder or VM folder on this PC. MacRunner uses the files in place and does not download anything.</span>
        </div>
        <div class="setup-import-row">
          <label class="sr-only" for="setup-import-path">Existing VM folder</label>
          <input class="input mono" id="setup-import-path" type="text" value="${esc(state.vmSetupImportPath || "")}" placeholder="C:\\Users\\you\\MacRunner" autocomplete="off" ${isBusy("import-vm") ? "disabled" : ""}>
          <button class="btn btn-soft" type="button" data-action="import-vm-files" ${isBusy("import-vm") ? "disabled" : ""}>${isBusy("import-vm") ? `<span class="spinner"></span>Importing…` : `${icon("folder")}Import VM files`}</button>
        </div>
        <span class="hint">Needs macOS.qcow2, OpenCore.img, BaseSystem.img, and QEMU/OVMF files. The macOS version selected above is saved for the imported VM.</span>
      </div>`;
  }

  function vmSetupFactsHtml(setup, { inline = false, versionLabel = "" } = {}) {
    const checks = setup?.checks || {};
    const installer = versionLabel || setup?.macos_label || labelForMacosVersion(setup?.macos_version);
    const recovery = checks.installer_exists ? `Ready · ${esc(fmtBytes(checks.installer_bytes))}` : inline ? "Not ready" : "Missing";
    const disk = checks.disk_exists ? "Ready" : inline ? "Not created" : "Missing";
    return `
          <dl class="setup-facts${inline ? " setup-facts-inline" : ""}">
            <div><dt>Installer</dt><dd>${esc(installer || (inline ? "Not chosen" : "Ready"))}</dd></div>
            <div><dt>Recovery image</dt><dd>${recovery}</dd></div>
            <div><dt>${inline ? "macOS disk" : "Disk"}</dt><dd>${disk}</dd></div>
            <div><dt>Apple OSK</dt><dd>${checks.osk_configured ? "Configured" : "Not set"}</dd></div>
          </dl>`;
  }

  function vmSetupSuccessHtml(setup) {
    return `
      <div class="setup-success">
        <span class="setup-success-icon">${icon("check")}</span>
        <div class="setup-success-copy">
          <h3>Your macOS VM is ready.</h3>
          <p>Start the VM and connect the display. On the first boot, pick the macOS installer in the OpenCore boot menu, then use macOS Recovery to erase the disk and install macOS. Later boots start the installed macOS.</p>
          ${vmSetupFactsHtml(setup)}
        </div>
      </div>`;
  }

  function vmSetupModalBody() {
    const setup = state.vmSetup;
    if (!setup) return `<div class="doctor-loading"><span class="spinner"></span>Loading VM setup status…</div>`;
    const active = setupIsActive(setup);
    const ready = setupIsComplete(setup);
    const hasActivity = active || setup.status === "error" || setup.status === "canceled" || (setup.steps || []).some((step) => step.status !== "pending");
    const parts = [];
    if (state.vmSetupError) parts.push(`<div class="form-error" role="alert">${icon("alert")}<span>${esc(state.vmSetupError)}</span></div>`);
    if (active) {
      parts.push(setupActiveBannerHtml(setup));
    } else if (setup.status === "error") {
      parts.push(setupErrorHtml(setup));
    } else if (setup.status === "canceled") {
      parts.push(`<div class="setup-banner"><span class="setup-banner-icon">${icon("info")}</span><div><strong>Setup was canceled</strong><span>${esc(setup.message || "Finished downloads are kept and reused next time.")}</span></div></div>`);
    }
    if (ready) parts.push(vmSetupSuccessHtml(setup));
    const preflightBlock = setupPreflightHtml(setup.preflight, { ready });
    const stepsBlock = `<div class="setup-steps-block"><h3 class="setup-subhead">Setup progress</h3>${vmSetupStepsHtml(setup)}</div>`;
    const optionsBlock = `<div class="setup-options"><h3 class="setup-subhead">${ready ? "Prepare again or change options" : "Choose setup options"}</h3>${vmSetupFormHtml(setup)}${ready ? `<p class="hint setup-hint">Your existing macOS disk and macOS installation are never erased. Changing the version replaces the recovery installer only; “Download everything again” also refreshes QEMU and OpenCore. Open “Setup details, options, and log” above to pick options, then click “Prepare again”.</p>` : `<p class="hint setup-hint">Expect about 1 GB of downloads. Files are stored in your MacRunner data folder. Setup runs in the background, so you can close this window and keep using MacRunner.</p>`}</div>`;
    const logs = setup.logs || [];
    const logBlock = logs.length ? `<details class="advanced"${setup.status === "error" && !active ? " open" : ""}><summary>Setup log</summary><div class="advanced-body"><pre class="code-block is-log">${esc(logs.slice(-40).join("\n"))}</pre></div></details>` : "";
    if (active) {
      parts.push(stepsBlock);
      parts.push(logBlock);
    } else if (ready) {
      parts.push(`<details class="advanced"><summary>Setup details, options, and log</summary><div class="advanced-body setup-details-body">${preflightBlock}${stepsBlock}${optionsBlock}${logBlock}</div></details>`);
    } else {
      if (preflightBlock) parts.push(preflightBlock);
      parts.push(optionsBlock);
      parts.push(stepsBlock);
      if (hasActivity || logs.length) parts.push(logBlock);
    }
    return parts.filter(Boolean).join("");
  }

  function vmSetupModalFooter() {
    const setup = state.vmSetup;
    if (setupIsActive(setup)) {
      return `<button class="btn btn-ghost" type="button" data-action="close-modal">Close</button>${setupCancelButtonHtml(setup)}`;
    }
    const ready = setupIsComplete(setup);
    if (ready) {
      const vmRunning = Boolean(state.overview?.runtime?.vm?.running);
      if (vmRunning) {
        return `<button class="btn btn-ghost" type="button" data-action="close-modal">Close</button><button class="btn btn-primary" type="button" data-action="connect-from-setup">${icon("play")}Connect display</button>`;
      }
      const busy = isBusy("start-setup");
      return `<button class="btn btn-ghost" type="button" data-action="close-modal">Close</button><button class="btn btn-ghost" type="button" data-action="start-vm-setup" title="Run setup again with the options under Setup details" ${busy ? "disabled" : ""}>${busy ? `<span class="spinner"></span>Starting…` : `${icon("refresh")}Prepare again`}</button><button class="btn btn-primary" type="button" data-action="start-vm-from-setup" ${isBusy("start-vm") ? "disabled" : ""}>${isBusy("start-vm") ? `<span class="spinner"></span>Starting…` : `${icon("play")}Start VM`}</button>`;
    }
    const retry = setup?.status === "error" || setup?.status === "canceled";
    return `<button class="btn btn-ghost" type="button" data-action="close-modal">Close</button><button class="btn btn-primary" type="button" data-action="start-vm-setup" ${isBusy("start-setup") ? "disabled" : ""}>${isBusy("start-setup") ? `<span class="spinner"></span>Starting…` : `${icon("bolt")}${retry ? "Try setup again" : "Prepare macOS VM"}`}</button>`;
  }

  function renderVmSetupModal() {
    if (!state.modal || state.modal.type !== "vm-setup") return;
    const root = document.getElementById("modal-root");
    if (!root) return;
    const bodyNode = root.querySelector(".modal-body");
    const openDetails = new Set();
    root.querySelectorAll("details").forEach((node, index) => { if (node.open) openDetails.add(index); });
    const scrollTop = bodyNode ? bodyNode.scrollTop : 0;
    root.innerHTML = modalShell(vmSetupModalConfig());
    root.querySelectorAll("details").forEach((node, index) => { if (openDetails.has(index)) node.open = true; });
    const nextBody = root.querySelector(".modal-body");
    if (nextBody) nextBody.scrollTop = scrollTop;
  }

  function ensureSetupPolling() {
    const running = setupIsActive(state.vmSetup);
    if (running && !state.setupTimer) {
      state.setupTimer = window.setInterval(() => {
        if (!document.hidden) loadVmSetup({ silent: true });
      }, 1000);
    } else if (!running && state.setupTimer) {
      window.clearInterval(state.setupTimer);
      state.setupTimer = null;
    }
  }

  function syncVmSetupUi() {
    ensureSetupPolling();
    renderVmSetupModal();
    refreshRuntimeSetupCard();
    refreshRuntimeCard();
    refreshRuntimeLivePanel(false);
    syncStage(false);
    updateSidebar();
  }

  async function handleVmSetupFinished(setup) {
    if (setup.status === "done") toast("Your macOS VM is ready. Start the VM and connect the display.", "success", 7000);
    else if (setup.status === "error") toast(`VM setup stopped: ${setup.message || "Unknown error"}`, "error", 9000);
    else if (setup.status === "canceled") toast("VM setup was canceled. Finished downloads will be reused.", "info", 4000);
    await refreshSettings();
    await refreshOverview({ refresh: true, silent: true });
    loadDoctor({ quiet: true });
    loadCommandPreview();
    if (state.route === "runtime" && !state.settingsDirty) renderRoute({ preserveFocus: true });
    syncLive();
    refreshRuntimeSetupCard(true);
  }

  async function loadVmSetup({ silent = true } = {}) {
    let data;
    try {
      data = await api("/api/runtime/vm/setup");
    } catch (error) {
      if (!silent) showError(error, "Could not read the VM setup state.");
      return null;
    }
    const wasRunning = Boolean(state.vmSetup?.running);
    state.vmSetup = data;
    if (wasRunning && !data.running) {
      syncVmSetupUi();
      handleVmSetupFinished(data);
      return data;
    }
    syncVmSetupUi();
    return data;
  }

  async function openVmSetupModal() {
    state.vmSetupError = "";
    state.vmSetupImportPath = "";
    if (!state.vmSetup) await loadVmSetup({ silent: true });
    if (!state.vmSetup) {
      toast("MacRunner could not read the VM setup state. Try again.", "error");
      return;
    }
    ensureVmSetupForm();
    openModal(modalShell(vmSetupModalConfig()), { type: "vm-setup" });
    ensureSetupPolling();
  }

  async function startVmSetupFromForm() {
    if (isBusy("start-setup")) return;
    const version = document.querySelector('input[name="setup-macos"]:checked')?.value || ensureVmSetupForm().macos_version;
    const diskGb = Number(document.getElementById("setup-disk-gb")?.value || ensureVmSetupForm().disk_gb);
    const force = Boolean(document.getElementById("setup-force")?.checked);
    state.vmSetupForm = { ...ensureVmSetupForm(), macos_version: version, disk_gb: diskGb, force };
    state.vmSetupError = "";
    setBusy("start-setup", true);
    renderVmSetupModal();
    try {
      const data = await api("/api/runtime/vm/setup", { method: "POST", json: { macos_version: version, disk_gb: diskGb, force } });
      state.vmSetup = data.setup;
      ensureSetupPolling();
      await refreshOverview({ silent: true });
      syncVmSetupUi();
      syncLive();
    } catch (error) {
      state.vmSetupError = error.message || "The VM setup could not start.";
      toast(state.vmSetupError, "error");
    } finally {
      setBusy("start-setup", false);
      renderVmSetupModal();
      refreshRuntimeSetupCard();
    }
  }

  async function importVmFiles() {
    if (isBusy("import-vm")) return;
    const input = document.getElementById("setup-import-path");
    const folder = String(input?.value || state.vmSetupImportPath || "").trim();
    state.vmSetupImportPath = folder;
    if (!folder) {
      state.vmSetupError = "Enter the folder that holds the existing VM files.";
      renderVmSetupModal();
      const node = document.getElementById("setup-import-path");
      if (node) node.focus();
      return;
    }
    const version = document.querySelector('input[name="setup-macos"]:checked')?.value || ensureVmSetupForm().macos_version;
    state.vmSetupError = "";
    setBusy("import-vm", true);
    renderVmSetupModal();
    try {
      const data = await api("/api/runtime/vm/import", { method: "POST", json: { path: folder, macos_version: version } });
      state.vmSetup = data.setup;
      state.vmSetupImportPath = "";
      await handleVmSetupFinished(data.setup);
      renderVmSetupModal();
    } catch (error) {
      state.vmSetupError = error.message || "MacRunner could not import the VM files.";
      toast(state.vmSetupError, "error");
    } finally {
      setBusy("import-vm", false);
      renderVmSetupModal();
      refreshRuntimeSetupCard();
    }
  }

  async function cancelVmSetup() {
    if (isBusy("cancel-setup")) return;
    setBusy("cancel-setup", true);
    renderVmSetupModal();
    refreshRuntimeSetupCard();
    try {
      const data = await api("/api/runtime/vm/setup/cancel", { method: "POST", json: {} });
      state.vmSetup = data.setup;
      ensureSetupPolling();
      syncVmSetupUi();
    } catch (error) {
      state.vmSetupError = error.message || "The setup could not be stopped.";
      toast(state.vmSetupError, "error");
    } finally {
      setBusy("cancel-setup", false);
      renderVmSetupModal();
      refreshRuntimeSetupCard();
    }
  }

  async function startVmFromSetupModal() {
    closeModal({ force: true });
    await startVm();
    refreshRuntimeSetupCard(true);
  }

  async function connectDisplayFromSetup() {
    closeModal({ force: true });
    await connectDisplayFromGuide();
  }

  async function connectDisplayFromGuide() {
    if (state.route !== "overview") {
      window.location.hash = "#/overview";
      await sleep(140);
    }
    await refreshOverview({ silent: true });
    syncLive();
    await connectVNC();
  }

  async function maybeAutoConnectDisplay() {
    if (state.autoConnectDone) return;
    const runtime = state.settings?.runtime;
    if (!runtime?.auto_connect_display || runtime.mode !== "qemu") return;
    if (!state.overview?.runtime?.vm?.running) return;
    if (state.vnc.status !== "idle") {
      state.autoConnectDone = true;
      return;
    }
    if (state.route !== "overview") {
      window.location.hash = "#/overview";
      await sleep(140);
      if (state.route !== "overview") return;
    }
    await refreshOverview({ silent: true });
    syncLive();
    await connectVNC({ silent: true });
    if (state.vnc.status !== "idle") state.autoConnectDone = true;
  }

  function runtimeSetupCardHtml() {
    const setup = state.vmSetup;
    if (!setup) {
      return `<section class="form-card setup-card"><div class="doctor-loading"><span class="spinner"></span>Loading local VM setup…</div></section>`;
    }
    const running = setupIsActive(setup);
    const ready = setupIsComplete(setup);
    const vmRunning = Boolean(state.overview?.runtime?.vm?.running);
    const opBusy = backupOpBusy();
    const opAttrs = opBusy ? ' disabled title="Wait for the backup or restore to finish."' : "";
    const versionLabel = setup.macos_label || labelForMacosVersion(state.vmSetupForm?.macos_version || setup.macos_version);
    return `
      <section class="form-card setup-card" id="runtime-setup-card">
        <div class="setup-card-head">
          <div>
            <span class="guide-badge">${icon("desktop", "icon-sm")}On this PC · Recommended</span>
            <h2>Local macOS VM</h2>
            <p>MacRunner prepares QEMU, OpenCore, the Apple recovery image, the disk, and the Apple OSK for you. The first boot shows OpenCore's boot menu: choose the macOS installer to open Recovery and install macOS.</p>
          </div>
          <div class="setup-card-side">${setupPillHtml(setup)}</div>
        </div>
        ${running ? setupActiveBannerHtml(setup) : ""}
        ${setup.status === "error" && !running ? setupErrorHtml(setup) : ""}
        ${ready && !running ? `<p class="setup-ready-note">${icon("check")}<span>VM files are ready. ${vmRunning ? "The VM is running." : "Click Start VM to boot macOS."}</span></p>` : ""}
        ${vmSetupStepsHtml(setup, { compact: true })}
        ${vmSetupFactsHtml(setup, { inline: true, versionLabel })}
        ${setupPreflightHtml(setup.preflight, { ready: ready && !running })}
        <div class="card-actions setup-card-actions">
          ${running
            ? `<button class="btn btn-primary" type="button" data-action="open-vm-setup">${icon("bolt")}View setup progress</button>${setupCancelButtonHtml(setup)}`
            : ready
              ? (vmRunning
                ? `<button class="btn btn-soft" type="button" data-action="open-vm-setup">${icon("check")}VM setup details</button><button class="btn btn-ghost" type="button" data-action="open-vm-setup"${opAttrs}>Re-prepare</button>`
                : `<button class="btn btn-primary" type="button" data-action="start-vm" ${isBusy("start-vm") || opBusy ? "disabled" : ""}>${isBusy("start-vm") ? `<span class="spinner"></span>Starting…` : `${icon("play")}Start VM`}</button><button class="btn btn-ghost" type="button" data-action="open-vm-setup"${opAttrs}>${icon("refresh")}Re-prepare</button>`)
              : `<button class="btn btn-primary" type="button" data-action="open-vm-setup"${opAttrs}>${icon("bolt")}${setup.status === "error" || setup.status === "canceled" ? "Try setup again" : "Prepare macOS VM"}</button><a class="btn btn-ghost" href="#/guide">View guide</a>`}
        </div>
      </section>`;
  }

  function refreshRuntimeSetupCard(force = false) {
    const host = document.getElementById("runtime-setup-host");
    if (!host) return;
    const setup = state.vmSetup;
    const sig = JSON.stringify([
      setup?.status, setup?.ready, setup?.running, setup?.message, setup?.macos_label, setup?.macos_version, setup?.checks, setup?.preflight,
      (setup?.steps || []).map((step) => [step.status, step.message, step.progress, step.detail]),
      state.vmSetupForm?.macos_version, state.overview?.runtime?.vm?.running, isBusy("start-vm"), isBusy("cancel-setup"), backupOpBusy(),
    ]);
    if (!force && host.dataset.sig === sig) return;
    host.dataset.sig = sig;
    host.innerHTML = runtimeSetupCardHtml();
  }

  function handleVmSetupInput(target) {
    if (target.id !== "setup-import-path") return false;
    state.vmSetupImportPath = target.value;
    return true;
  }

  function handleVmSetupChange(target) {
    if (target.name === "setup-macos") {
      ensureVmSetupForm().macos_version = target.value;
      state.vmSetupError = "";
      document.querySelectorAll(".setup-version").forEach((label) => {
        const radio = label.querySelector('input[name="setup-macos"]');
        label.classList.toggle("is-selected", Boolean(radio?.checked));
      });
      const included = document.querySelector(".setup-included li:nth-child(3)");
      if (included) included.innerHTML = `${icon("check")}Apple recovery image for ${esc(labelForMacosVersion(target.value) || "macOS")}`;
      return true;
    }
    if (target.id === "setup-disk-gb") {
      ensureVmSetupForm().disk_gb = Number(target.value) || 80;
      return true;
    }
    if (target.id === "setup-force") {
      ensureVmSetupForm().force = Boolean(target.checked);
      return true;
    }
    return false;
  }

  return {
    setupIsActive,
    loadVmSetup,
    openVmSetupModal,
    startVmSetupFromForm,
    importVmFiles,
    cancelVmSetup,
    startVmFromSetupModal,
    connectDisplayFromSetup,
    connectDisplayFromGuide,
    maybeAutoConnectDisplay,
    refreshRuntimeSetupCard,
    handleVmSetupInput,
    handleVmSetupChange,
  };
}
