/* ---------- VM disk backups and disk maintenance ---------- */

export function createVmMaintenanceController({
  state,
  api,
  esc,
  icon,
  fmtBytes,
  fmtDateTime,
  isBusy,
  setBusy,
  toast,
  showError,
  modalShell,
  openModal,
  closeModal,
  replaceCardHtml,
  setupIsActive,
  backupOperationActive,
  backupOperationKey,
  refreshOverview,
  loadDoctor,
  loadVmLogs,
  refreshRuntimeSetupCard,
  refreshRuntimeCard,
  refreshRuntimeLivePanel,
  syncFirstBootPanel,
  syncStage,
}) {
  function backupProgressHtml(operation) {
    if (!backupOperationActive(operation)) return "";
    const raw = Number(operation.progress);
    const percent = Number.isFinite(raw) ? Math.max(0, Math.min(100, Math.round(raw * 100))) : 0;
    const total = Number(operation.bytes_total) || 0;
    const done = Number(operation.bytes_done) || 0;
    const bytesText = total > 0 ? `${fmtBytes(done)} of ${fmtBytes(total)}` : "";
    const title = operation.action === "restore" ? "Restoring VM disk backup" : "Creating VM disk backup";
    const label = operation.label || operation.backup_id || "";
    const canceling = operation.status === "canceling" || isBusy("cancel-backup");
    const detail = operation.message || (canceling ? "Stopping…" : "Working…");
    return `
      <div class="backup-progress${operation.status === "canceling" ? " is-canceling" : ""}" role="status" aria-live="polite">
        <div class="backup-progress-head">
          <div>
            <strong>${esc(title)}${label ? `: ${esc(label)}` : ""}</strong>
            <span>${esc(detail)}${bytesText ? ` · ${esc(bytesText)}` : ""}</span>
          </div>
          <span class="backup-progress-percent">${percent}%</span>
        </div>
        <div class="progress" role="progressbar" aria-label="${esc(title)}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${percent}"><span style="width:${percent}%"></span></div>
        <div class="backup-progress-foot">
          <span>${operation.status === "canceling" ? "Stopping the copy and removing temporary files." : "The copy runs in the background. You can keep using MacRunner."}</span>
          <button class="btn btn-danger-soft btn-sm" type="button" data-action="cancel-backup" ${canceling ? "disabled" : ""}>${canceling ? `<span class="spinner"></span>Stopping…` : `${icon("stop")}Cancel`}</button>
        </div>
      </div>`;
  }

  function backupsCardHtml() {
    const items = state.backups || [];
    const vmRunning = Boolean(state.overview?.runtime?.vm?.running);
    const setupBusy = setupIsActive(state.vmSetup);
    const operation = state.backupsOperation;
    const operationActive = backupOperationActive(operation);
    const restoring = isBusy("restore-backup");
    const creating = isBusy("create-backup");
    const deleting = isBusy("delete-backup");
    const cancelling = isBusy("cancel-backup");
    const working = creating || restoring || deleting || cancelling || operationActive;
    const loading = state.backupsLoading;
    const blockReason = setupBusy
      ? "Wait for VM setup to finish before you create or restore a backup."
      : vmRunning
        ? "Stop the VM before you create or restore a backup."
        : "";
    const blocked = Boolean(blockReason);
    const createActive = creating || (operationActive && operation?.action === "backup");
    const busyTitle = "Wait for the current backup or restore to finish.";
    const storage = state.backupsStorage || {};
    const total = Number(storage.used_bytes ?? state.backupsTotal) || items.reduce((sum, item) => sum + (Number(item.bytes) || 0), 0);
    const keepCount = Number(storage.keep_count) || 0;
    const limitBytes = Number(storage.limit_bytes) || 0;
    const freeBytes = storage.free_bytes === null || storage.free_bytes === undefined ? null : Number(storage.free_bytes);
    const overLimit = Boolean(storage.over_limit);
    const policyText = `${keepCount > 0 ? `Keep newest ${keepCount}` : "Keep all"} · ${limitBytes > 0 ? `Limit ${fmtBytes(limitBytes)}` : "No storage limit"}`;
    let body = "";
    if (state.backupsError && !items.length) {
      body = `<div class="form-error" role="alert">${icon("alert")}<span>${esc(state.backupsError)}</span></div>`;
    } else if (state.backups === null) {
      body = `<div class="doctor-loading"><span class="spinner"></span>Loading VM disk backups…</div>`;
    } else if (!items.length) {
      body = `<div class="backup-empty">${icon("folder")}<div><strong>No disk backups yet.</strong><span>Create a backup before you update macOS or make a major change. A backup copies the whole macOS disk, so it can be large. MacRunner checks free space before it starts.</span></div></div>`;
    } else {
      body = `<ul class="backup-list">${items.map((item) => {
        const hasChecksum = Boolean(item.sha256);
        const noChecksumReason = "This older backup has no saved checksum and cannot be verified. Create a new backup.";
        const restoreTitle = !hasChecksum ? noChecksumReason : blockReason || (operationActive ? busyTitle : "Verify and restore this backup");
        return `
        <li class="backup-row">
          <div class="backup-main">
            <strong>${esc(item.label || item.id)}${item.automatic ? `<span class="backup-tag">Auto</span>` : ""}${hasChecksum ? `<span class="backup-tag backup-tag-ok">SHA-256</span>` : `<span class="backup-tag backup-tag-warn">No checksum</span>`}</strong>
            <span>${esc(fmtDateTime(item.created_at))} · ${esc(fmtBytes(item.bytes))} · <code>${esc(item.id)}</code></span>
          </div>
          <div class="backup-actions">
            <button class="btn btn-soft btn-sm" type="button" data-action="restore-backup" data-backup-id="${esc(item.id)}" ${!hasChecksum || blocked || working ? "disabled" : ""} title="${esc(restoreTitle)}">${icon("refresh")}Restore</button>
            <button class="btn btn-ghost btn-icon btn-sm" type="button" data-action="delete-backup" data-backup-id="${esc(item.id)}" aria-label="Delete backup ${esc(item.label || item.id)}" title="Delete backup" ${working ? "disabled" : ""}>${icon("trash")}</button>
          </div>
        </li>`;
      }).join("")}</ul>`;
    }
    return `
      <section class="form-card backup-card" id="backup-card">
        <div class="backup-card-head">
          <div>
            <h2>VM disk backups</h2>
            <p>Save a copy of the stopped macOS disk before you change macOS. MacRunner records a SHA-256 checksum, verifies it before every restore, and checks free space before it copies a disk. Adjust backup retention and the storage limit in Runtime settings.</p>
          </div>
          <div class="backup-card-actions">
            <button class="btn btn-ghost btn-icon btn-sm" type="button" data-action="refresh-backups" aria-label="Refresh VM disk backups" title="Refresh backups" ${loading ? "disabled" : ""}>${loading ? `<span class="spinner"></span>` : icon("refresh")}</button>
            <button class="btn btn-primary btn-sm" type="button" data-action="create-backup" ${blocked || working || loading ? "disabled" : ""} title="${esc(blockReason || (operationActive ? busyTitle : "Copy the stopped macOS disk to a new backup"))}">${createActive ? `<span class="spinner"></span>Saving…` : `${icon("folder")}Create backup`}</button>
          </div>
        </div>
        ${blockReason ? `<p class="backup-note">${icon("info", "icon-sm")}<span>${esc(blockReason)}</span></p>` : ""}
        ${backupProgressHtml(operation)}
        ${restoring && !operationActive ? `<p class="backup-note">${icon("info", "icon-sm")}<span>Starting the restore…</span></p>` : ""}
        ${overLimit ? `<p class="backup-note backup-note-warn">${icon("alert", "icon-sm")}<span>Backups use ${esc(fmtBytes(total))}, above the ${esc(fmtBytes(limitBytes))} storage limit. Delete old backups or raise the limit in Runtime settings.</span></p>` : ""}
        ${state.backupsError && items.length ? `<div class="form-error" role="alert">${icon("alert")}<span>${esc(state.backupsError)}</span></div>` : ""}
        ${body}
        ${state.backups !== null ? `<div class="backup-foot"><span>${items.length} backup${items.length === 1 ? "" : "s"} · ${esc(fmtBytes(total))} used${freeBytes !== null ? ` · ${esc(fmtBytes(freeBytes))} free on drive` : ""}</span><span>${esc(policyText)}</span><span class="mono">${esc(state.backupsDir || "")}</span></div>` : ""}
      </section>`;
  }

  function ensureBackupsPolling() {
    const active = backupOperationActive();
    if (active && !state.backupsTimer) {
      state.backupsTimer = window.setInterval(() => {
        if (!document.hidden) loadBackups({ silent: true, poll: true });
      }, 450);
    } else if (!active && state.backupsTimer) {
      window.clearInterval(state.backupsTimer);
      state.backupsTimer = null;
    }
  }

  function refreshBackupsDom(force = false) {
    const host = document.getElementById("runtime-backups-host");
    if (!host) return;
    const items = state.backups || [];
    const operation = state.backupsOperation;
    const sig = JSON.stringify([
      state.backups === null, items.map((item) => [item.id, item.label, item.created_at, item.bytes, item.automatic, item.sha256]),
      state.backupsTotal, state.backupsStorage, state.backupsDir, state.backupsLoading, state.backupsError,
      state.overview?.runtime?.vm?.running, setupIsActive(state.vmSetup),
      isBusy("create-backup"), isBusy("restore-backup"), isBusy("delete-backup"), isBusy("refresh-backups"), isBusy("cancel-backup"),
      operation ? [operation.id, operation.action, operation.status, operation.phase, operation.message, operation.bytes_done, operation.bytes_total, operation.progress, operation.label, operation.backup_id, operation.backup?.id, operation.restored?.id, operation.safety_backup?.id] : null,
    ]);
    if (!force && host.dataset.sig === sig) return;
    host.dataset.sig = sig;
    host.innerHTML = backupsCardHtml();
    ensureBackupsPolling();
  }

  function applyBackupsPayload(data) {
    state.backups = data.backups || [];
    state.backupsTotal = data.total_bytes || 0;
    state.backupsStorage = data.storage || null;
    state.backupsDir = data.dir || state.backupsDir;
    state.backupsOperation = data.operation || null;
    state.backupsError = "";
  }

  function handleBackupOperationFinished(operation) {
    if (!operation) return;
    const key = backupOperationKey(operation);
    if (key && key === state.backupsNotifiedKey) return;
    state.backupsNotifiedKey = key;
    if (operation.status === "done") {
      if (operation.action === "restore") {
        toast(operation.message || `The macOS disk was restored from ${operation.restored?.label || operation.backup_id || "the backup"}.`, "success", 6500);
        refreshOverview({ silent: true }).then(() => {
          if (state.route === "runtime") {
            loadVmLogs();
            loadDoctor({ refresh: true, quiet: true });
          }
        });
      } else {
        toast(operation.message || `VM disk backup saved: ${operation.backup?.label || operation.label || "Backup"}.`, "success", 5000);
        refreshOverview({ silent: true });
      }
      if (operation.cleanup?.warning) toast(operation.cleanup.warning, "warn", 8000);
    } else if (operation.status === "canceled") {
      toast(operation.message || "The backup or restore was canceled.", "info", 5500);
    } else if (operation.status === "error") {
      toast(operation.error?.message || operation.message || "The backup or restore failed.", "error", 8500);
    }
    refreshRuntimeCard();
    refreshRuntimeSetupCard();
    refreshRuntimeLivePanel(false);
    syncFirstBootPanel(true);
    syncStage(false);
  }

  async function loadBackups({ silent = false, poll = false } = {}) {
    if (state.backupsLoading || state.backupsPollBusy) return;
    const wasActive = backupOperationActive();
    if (poll) {
      state.backupsPollBusy = true;
    } else {
      state.backupsLoading = true;
      state.backupsError = "";
      refreshBackupsDom(true);
    }
    try {
      const data = await api("/api/runtime/vm/backups");
      applyBackupsPayload(data);
      const current = state.backupsOperation;
      if (current && !backupOperationActive(current) && wasActive) {
        handleBackupOperationFinished(current);
      }
    } catch (error) {
      if (!poll) {
        state.backupsError = error.message || "MacRunner could not load the backups.";
        if (!silent) showError(error, "MacRunner could not load the VM disk backups.");
      }
    } finally {
      if (poll) {
        state.backupsPollBusy = false;
        ensureBackupsPolling();
        refreshBackupsDom();
      } else {
        state.backupsLoading = false;
        refreshBackupsDom(true);
      }
    }
  }

  async function createBackup() {
    if (isBusy("create-backup") || isBusy("restore-backup") || isBusy("delete-backup") || backupOperationActive()) return;
    if (state.overview?.runtime?.vm?.running) {
      toast("Stop the VM before you create a backup.", "warn");
      return;
    }
    if (setupIsActive(state.vmSetup)) {
      toast("Wait for VM setup to finish before you create a backup.", "warn");
      return;
    }
    setBusy("create-backup", true);
    refreshBackupsDom(true);
    refreshRuntimeCard();
    refreshRuntimeSetupCard();
    refreshRuntimeLivePanel(true);
    try {
      const data = await api("/api/runtime/vm/backups", { method: "POST", json: { background: true } });
      applyBackupsPayload(data);
      const operation = state.backupsOperation;
      if (operation && !backupOperationActive(operation)) handleBackupOperationFinished(operation);
    } catch (error) {
      showError(error, "MacRunner could not create the VM disk backup.");
      await loadBackups({ silent: true });
    } finally {
      setBusy("create-backup", false);
      refreshBackupsDom(true);
      refreshRuntimeCard();
      refreshRuntimeSetupCard();
      refreshRuntimeLivePanel(true);
      syncStage(false);
    }
  }

  function openRestoreBackupDialog(backupId) {
    const item = (state.backups || []).find((backup) => backup.id === backupId);
    if (!item) return;
    openModal(
      modalShell({
        title: "Restore this VM disk backup?",
        subtitle: "MacRunner verifies the backup, then replaces the current macOS disk with it.",
        size: "modal-sm",
        body: `
          <p class="confirm-copy">MacRunner checks the backup SHA-256 checksum and free space first. Before it replaces the disk, it saves the current disk as an automatic safety backup. You can cancel while it checks or copies; the current disk is not changed until the copy finishes. After a successful restore, older backups may be removed to stay within your retention and storage limits.</p>
          <div class="confirm-app">${icon("folder")}<div><strong>${esc(item.label || item.id)}</strong><span>${esc(fmtDateTime(item.created_at))} · ${esc(fmtBytes(item.bytes))}</span></div></div>`,
        footer: `
          <button class="btn btn-ghost" type="button" data-action="close-modal">Cancel</button>
          <button class="btn btn-primary" type="button" data-action="confirm-restore-backup" data-backup-id="${esc(item.id)}" ${isBusy("restore-backup") ? "disabled" : ""}>${icon("refresh")}Restore backup</button>`,
      }),
      { type: "confirm", dismissible: true }
    );
  }

  async function restoreBackup(backupId) {
    if (!backupId || isBusy("restore-backup") || isBusy("create-backup") || isBusy("delete-backup") || backupOperationActive()) return;
    setBusy("restore-backup", true);
    closeModal({ force: true });
    refreshBackupsDom(true);
    refreshRuntimeCard();
    refreshRuntimeSetupCard();
    refreshRuntimeLivePanel(true);
    try {
      const data = await api(`/api/runtime/vm/backups/${encodeURIComponent(backupId)}/restore`, { method: "POST", json: { background: true } });
      applyBackupsPayload(data);
      const operation = state.backupsOperation;
      if (operation && !backupOperationActive(operation)) handleBackupOperationFinished(operation);
    } catch (error) {
      showError(error, "MacRunner could not restore the backup.");
      await loadBackups({ silent: true });
    } finally {
      setBusy("restore-backup", false);
      refreshBackupsDom(true);
      refreshRuntimeCard();
      refreshRuntimeSetupCard();
      refreshRuntimeLivePanel(true);
      syncStage(false);
    }
  }

  async function cancelBackupOperation() {
    if (isBusy("cancel-backup") || !backupOperationActive()) return;
    setBusy("cancel-backup", true);
    refreshBackupsDom(true);
    try {
      const data = await api("/api/runtime/vm/backups/cancel", { method: "POST", json: {} });
      applyBackupsPayload(data);
      const operation = state.backupsOperation;
      if (operation && !backupOperationActive(operation)) handleBackupOperationFinished(operation);
    } catch (error) {
      showError(error, "MacRunner could not cancel the backup or restore.");
      await loadBackups({ silent: true });
    } finally {
      setBusy("cancel-backup", false);
      refreshBackupsDom(true);
      ensureBackupsPolling();
      syncStage(false);
    }
  }

  function openDeleteBackupDialog(backupId) {
    const item = (state.backups || []).find((backup) => backup.id === backupId);
    if (!item) return;
    openModal(
      modalShell({
        title: "Delete this VM disk backup?",
        subtitle: "This cannot be undone.",
        size: "modal-sm",
        body: `
          <p class="confirm-copy">MacRunner deletes this saved copy of the macOS disk from this PC. The current macOS disk is not changed.</p>
          <div class="confirm-app">${icon("folder")}<div><strong>${esc(item.label || item.id)}</strong><span>${esc(fmtDateTime(item.created_at))} · ${esc(fmtBytes(item.bytes))}</span></div></div>`,
        footer: `
          <button class="btn btn-ghost" type="button" data-action="close-modal">Keep backup</button>
          <button class="btn btn-danger" type="button" data-action="confirm-delete-backup" data-backup-id="${esc(item.id)}" ${isBusy("delete-backup") ? "disabled" : ""}>${icon("trash")}Delete backup</button>`,
      }),
      { type: "confirm", dismissible: true }
    );
  }

  async function deleteBackup(backupId) {
    if (!backupId || isBusy("delete-backup") || isBusy("create-backup") || isBusy("restore-backup") || backupOperationActive()) return;
    setBusy("delete-backup", true);
    closeModal({ force: true });
    refreshBackupsDom(true);
    try {
      const data = await api(`/api/runtime/vm/backups/${encodeURIComponent(backupId)}`, { method: "DELETE" });
      applyBackupsPayload(data);
      toast("VM disk backup deleted.", "success");
    } catch (error) {
      showError(error, "MacRunner could not delete the VM disk backup.");
      await loadBackups({ silent: true });
    } finally {
      setBusy("delete-backup", false);
      refreshBackupsDom(true);
    }
  }

  function diskGigabytes(bytes) {
    return Math.round(((Number(bytes) || 0) / (1024 ** 3)) * 10) / 10;
  }

  function diskBlockedReason() {
    if (setupIsActive(state.vmSetup)) return "Wait for VM setup to finish before checking or changing the disk.";
    if (state.overview?.runtime?.vm?.running) return "Stop the macOS VM before checking, compacting, or resizing its disk.";
    const disk = state.disk;
    if (!disk) return "";
    if (!disk.disk_exists) return disk.reason || "The macOS disk image is not configured or was not found.";
    if (!disk.qemu_img) return disk.reason || "qemu-img was not found next to QEMU.";
    return "";
  }

  function diskCardHtml() {
    const disk = state.disk;
    const busy = state.diskBusy;
    const blocked = diskBlockedReason();
    let body = "";
    if (state.diskError && !disk) {
      body = `<div class="form-error" role="alert">${icon("alert")}<span>${esc(state.diskError)}</span></div>`;
    } else if (state.disk === null && state.diskLoading) {
      body = `<div class="doctor-loading"><span class="spinner"></span>Reading the macOS disk…</div>`;
    } else if (!disk) {
      body = `<div class="backup-empty">${icon("folder")}<div><strong>No disk information yet.</strong><span>Run Prepare macOS VM to create the disk, or refresh this card.</span></div></div>`;
    } else {
      const currentGb = Math.max(disk.min_gb || 32, Math.ceil(diskGigabytes(disk.virtual_size_bytes)));
      const resizeGb = state.diskResizeGb ?? Math.min(disk.max_gb || 1024, currentGb + 20);
      const checkBlocked = Boolean(blocked) || !disk.can_check || Boolean(busy);
      const compactBlocked = Boolean(blocked) || !disk.can_compact || Boolean(busy);
      const resizeBlocked = Boolean(blocked) || !disk.can_resize || Boolean(busy);
      const result = state.diskResult;
      body = `
        <div class="disk-grid">
          <div class="disk-stat"><span>Virtual size</span><strong>${esc(fmtBytes(disk.virtual_size_bytes))}</strong></div>
          <div class="disk-stat"><span>Space used on this PC</span><strong>${esc(fmtBytes(disk.actual_size_bytes))}</strong></div>
          <div class="disk-stat"><span>Format</span><strong>${esc(String(disk.disk_format || "unknown").toUpperCase())}</strong></div>
        </div>
        ${disk.reason && !blocked ? `<p class="backup-note">${icon("info", "icon-sm")}<span>${esc(disk.reason)}</span></p>` : ""}
        ${blocked ? `<p class="backup-note">${icon("info", "icon-sm")}<span>${esc(blocked)}</span></p>` : ""}
        <div class="disk-actions">
          <button class="btn btn-soft btn-sm" type="button" data-action="check-disk" ${checkBlocked ? "disabled" : ""} title="${esc(blocked || (disk.can_check ? "Check the stopped disk image for errors" : disk.reason || "Disk check is not available"))}">${busy === "check" ? `<span class="spinner"></span>Checking…` : `${icon("check")}Check disk`}</button>
          <button class="btn btn-soft btn-sm" type="button" data-action="compact-disk" ${compactBlocked ? "disabled" : ""} title="${esc(blocked || (disk.can_compact ? "Reclaim unused space in the qcow2 disk" : disk.reason || "Disk compact is not available"))}">${busy === "compact" ? `<span class="spinner"></span>Compacting…` : `${icon("refresh")}Compact disk`}</button>
        </div>
        <div class="disk-resize-row">
          <div class="field">
            <label for="disk-resize-gb">New virtual size (GB)</label>
            <input class="input" id="disk-resize-gb" type="number" min="${esc(disk.min_gb || 32)}" max="${esc(disk.max_gb || 1024)}" step="1" value="${esc(resizeGb)}" ${resizeBlocked ? "disabled" : ""}>
          </div>
          <button class="btn btn-soft btn-sm" type="button" data-action="resize-disk" ${resizeBlocked ? "disabled" : ""} title="${esc(blocked || (disk.can_resize ? "Grow the virtual disk size; shrinking is not supported" : disk.reason || "Disk resize is not available"))}">${busy === "resize" ? `<span class="spinner"></span>Resizing…` : `${icon("desktop")}Resize disk`}</button>
        </div>
        <p class="hint">Resizing only grows the virtual disk. After you start macOS, expand the APFS partition in Disk Utility if macOS does not use the new space yet. Compact needs free space on this PC for a temporary copy and keeps the original disk until the copy passes its size check.</p>
        ${result ? `<div class="backup-note ${result.ok === false ? "backup-note-warn" : ""}">${icon(result.ok === false ? "alert" : "check", "icon-sm")}<span>${esc(result.message)}</span></div>${result.output ? `<pre class="code-block is-log">${esc(result.output)}</pre>` : ""}` : ""}`;
    }
    return `
      <section class="form-card backup-card" id="disk-card">
        <div class="backup-card-head">
          <div>
            <h2>VM disk maintenance</h2>
            <p>Check the stopped macOS disk for errors, reclaim unused space, or grow its virtual size. Keep the VM stopped while these actions run.</p>
          </div>
          <div class="backup-card-actions">
            <button class="btn btn-ghost btn-icon btn-sm" type="button" data-action="refresh-disk" aria-label="Refresh disk information" title="Refresh disk information" ${state.diskLoading || busy ? "disabled" : ""}>${state.diskLoading ? `<span class="spinner"></span>` : icon("refresh")}</button>
          </div>
        </div>
        ${state.diskError && disk ? `<div class="form-error" role="alert">${icon("alert")}<span>${esc(state.diskError)}</span></div>` : ""}
        ${body}
      </section>`;
  }

  function refreshDiskDom(force = false) {
    const host = document.getElementById("runtime-disk-host");
    if (!host) return;
    const sig = JSON.stringify([state.disk, state.diskLoading, state.diskError, state.diskBusy, state.diskResult, state.overview?.runtime?.vm?.running, setupIsActive(state.vmSetup)]);
    if (!force && host.dataset.sig === sig) return;
    host.dataset.sig = sig;
    replaceCardHtml(host, diskCardHtml());
  }

  async function loadDisk({ silent = false } = {}) {
    if (state.diskLoading || state.diskBusy) return;
    state.diskLoading = true;
    state.diskError = "";
    refreshDiskDom(true);
    try {
      const data = await api("/api/runtime/vm/disk");
      state.disk = data.disk || null;
      if (state.disk) {
        const currentGb = Math.ceil(diskGigabytes(state.disk.virtual_size_bytes));
        const minGb = Number(state.disk.min_gb) || 32;
        const maxGb = Number(state.disk.max_gb) || 1024;
        const value = Number(state.diskResizeGb);
        if (!Number.isFinite(value) || value <= currentGb || value > maxGb) state.diskResizeGb = Math.min(maxGb, Math.max(minGb, currentGb + 20));
      }
    } catch (error) {
      state.diskError = error.message || "MacRunner could not read the VM disk information.";
      if (!silent) showError(error, "MacRunner could not read the VM disk information.");
    } finally {
      state.diskLoading = false;
      refreshDiskDom(true);
    }
  }

  async function diskCheck() {
    if (state.diskBusy || diskBlockedReason()) return;
    state.diskBusy = "check";
    state.diskError = "";
    state.diskResult = null;
    refreshDiskDom(true);
    try {
      const data = await api("/api/runtime/vm/disk/check", { method: "POST", json: {} });
      state.disk = data.disk || state.disk;
      const check = data.check || {};
      state.diskResult = {
        kind: "check",
        ok: Boolean(check.ok),
        message: check.ok ? "Disk check passed. No errors were found." : "The disk check found errors. Read the output below before you start the VM.",
        output: check.output || "",
      };
      toast(check.ok ? "Disk check passed." : "Disk check found errors.", check.ok ? "success" : "warn", 6000);
    } catch (error) {
      state.diskError = error.message || "MacRunner could not check the VM disk.";
      showError(error, "MacRunner could not check the VM disk.");
    } finally {
      state.diskBusy = "";
      refreshDiskDom(true);
    }
  }

  function openCompactDiskDialog() {
    if (state.diskBusy || diskBlockedReason()) return;
    openModal(
      modalShell({
        title: "Compact the macOS disk?",
        subtitle: "MacRunner copies the stopped qcow2 disk without unused blocks, then replaces the original only after the copy passes a size check.",
        size: "modal-sm",
        body: `<p class="confirm-copy">MacRunner needs free space next to the disk for a temporary copy. The original disk stays in place if converting fails. The VM must stay stopped until this finishes. Create a backup first if the data is important.</p>`,
        footer: `<button class="btn btn-ghost" type="button" data-action="close-modal">Cancel</button><button class="btn btn-primary" type="button" data-action="confirm-compact-disk">${icon("refresh")}Compact disk</button>`,
      }),
      { type: "confirm", dismissible: true }
    );
  }

  async function compactDisk() {
    if (state.diskBusy || diskBlockedReason()) return;
    closeModal({ force: true });
    state.diskBusy = "compact";
    state.diskError = "";
    state.diskResult = null;
    refreshDiskDom(true);
    try {
      const data = await api("/api/runtime/vm/disk/compact", { method: "POST", json: {} });
      state.disk = data.disk || state.disk;
      const compact = data.compact || {};
      state.diskResult = {
        kind: "compact",
        ok: true,
        message: `Disk compacted. Reclaimed ${fmtBytes(compact.reclaimed_bytes)} (${fmtBytes(compact.before_bytes)} to ${fmtBytes(compact.after_bytes)}).`,
        output: "",
      };
      toast(`Disk compacted. ${fmtBytes(compact.reclaimed_bytes)} reclaimed.`, "success", 6500);
      await refreshOverview({ silent: true });
    } catch (error) {
      state.diskError = error.message || "MacRunner could not compact the VM disk.";
      showError(error, "MacRunner could not compact the VM disk.");
    } finally {
      state.diskBusy = "";
      refreshDiskDom(true);
      refreshRuntimeLivePanel(true);
    }
  }

  async function resizeDisk() {
    if (state.diskBusy || diskBlockedReason()) return;
    const input = document.getElementById("disk-resize-gb");
    const sizeGb = Number(input?.value ?? state.diskResizeGb);
    const minGb = Number(state.disk?.min_gb) || 32;
    const maxGb = Number(state.disk?.max_gb) || 1024;
    if (!Number.isInteger(sizeGb) || sizeGb < minGb || sizeGb > maxGb) {
      toast(`Enter a whole number from ${minGb} to ${maxGb} GB.`, "warn");
      return;
    }
    state.diskResizeGb = sizeGb;
    state.diskBusy = "resize";
    state.diskError = "";
    state.diskResult = null;
    refreshDiskDom(true);
    try {
      const data = await api("/api/runtime/vm/disk/resize", { method: "POST", json: { size_gb: sizeGb } });
      state.disk = data.disk || state.disk;
      const resize = data.resize || {};
      state.diskResult = {
        kind: "resize",
        ok: true,
        message: `Disk virtual size is now ${fmtBytes(resize.new_virtual_size_bytes)}. ${resize.note || ""}`.trim(),
        output: "",
      };
      state.diskResizeGb = null;
      toast("The disk virtual size was updated. Expand the macOS partition in Disk Utility after boot if needed.", "success", 7000);
      await refreshOverview({ silent: true });
    } catch (error) {
      state.diskError = error.message || "MacRunner could not resize the VM disk.";
      showError(error, "MacRunner could not resize the VM disk.");
    } finally {
      state.diskBusy = "";
      refreshDiskDom(true);
      refreshRuntimeLivePanel(true);
    }
  }

  return {
    refreshBackupsDom,
    loadBackups,
    createBackup,
    openRestoreBackupDialog,
    restoreBackup,
    cancelBackupOperation,
    openDeleteBackupDialog,
    deleteBackup,
    refreshDiskDom,
    loadDisk,
    diskCheck,
    openCompactDiskDialog,
    compactDisk,
    resizeDisk,
  };
}
