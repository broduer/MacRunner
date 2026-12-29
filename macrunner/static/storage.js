/* ---------- Data folder cleanup and active uploads ---------- */

function fmtUploadAge(seconds) {
  const total = Math.max(0, Math.floor(Number(seconds) || 0));
  if (total < 60) return "just now";
  const minutes = Math.floor(total / 60);
  if (minutes < 60) return `${minutes}m`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours}h ${minutes % 60}m`;
  const days = Math.floor(hours / 24);
  return `${days}d ${hours % 24}h`;
}

export function createStorageController({
  state,
  api,
  esc,
  icon,
  fmtBytes,
  fmtDateTime,
  toast,
  showError,
  modalShell,
  openModal,
  closeModal,
  cancelUploadJob = async () => ({ canceled: false }),
  cancelAllJobs = async () => ({ canceled: 0, job_ids: [], session_ids: [] }),
  resumeUpload = async () => ({ handled: false }),
}) {
  let snapshotAt = 0;
  const ACTIVE_TIME_INTERVAL_MS = 1000;

  function activeUploadOwners() {
    const owners = new Map();
    const transfer = state.transfer || {};
    if (transfer.busy && transfer.sessionId) owners.set(transfer.sessionId, transfer.fileName || "File transfer");
    const install = state.install || {};
    const jobs = Array.isArray(install.jobs) ? install.jobs : [];
    for (const job of jobs) {
      if (!job) continue;
      const name = job.name || job.rootName || "Install job";
      if (job.guideBusy) {
        const sessionId = job.sessionId || job.guide?.session_id || "";
        if (sessionId) owners.set(sessionId, name);
      } else if (install.running && job.sessionId && !["done", "error", "canceled"].includes(job.status)) {
        owners.set(job.sessionId, name);
      }
    }
    return owners;
  }

  function ownerFor(session, owners = activeUploadOwners()) {
    const local = owners.get(session?.session_id);
    if (local) return local;
    if (session?.in_use) return String(session.job_name || "Upload job");
    return "";
  }

  function ownerKindFor(session, owners = activeUploadOwners()) {
    const sessionId = session?.session_id || "";
    const transfer = state.transfer || {};
    if (transfer.busy && transfer.sessionId === sessionId) return "transfer";
    const install = state.install || {};
    for (const job of Array.isArray(install.jobs) ? install.jobs : []) {
      if (!job) continue;
      const jobSession = job.sessionId || job.guide?.session_id || "";
      if (jobSession !== sessionId) continue;
      const active = job.guideBusy || (install.running && job.sessionId && !["done", "error", "canceled"].includes(job.status));
      if (active) return "install";
    }
    if (owners.get(sessionId)) return "job";
    if (session?.in_use) {
      const kind = String(session.job_kind || "").trim();
      if (kind) return kind;
      return "job";
    }
    return "";
  }

  function localInstallProgress(sessionId) {
    const install = state.install || {};
    for (const job of Array.isArray(install.jobs) ? install.jobs : []) {
      if (!job) continue;
      const jobSession = job.sessionId || job.guide?.session_id || "";
      if (jobSession !== sessionId) continue;
      if (job.guideBusy) return { percent: null, text: "Copying to the Mac…" };
      let raw = Number(job.progress);
      if ((job.status === "analyzing" || job.status === "running") && job.serverProgress !== undefined && job.serverProgress !== null) {
        const serverRaw = Number(job.serverProgress);
        if (Number.isFinite(serverRaw)) raw = Math.max(0, Math.min(1, serverRaw));
      }
      const percent = Number.isFinite(raw) ? Math.round(Math.max(0, Math.min(1, raw)) * 100) : null;
      return { percent, text: job.statusText || (job.status === "analyzing" ? "Reading the app…" : "Installing…") };
    }
    return null;
  }

  function uploadJobProgress(sessionId) {
    const local = localInstallProgress(sessionId);
    if (local) return local;
    const transfer = state.transfer || {};
    if (transfer.busy && transfer.sessionId === sessionId) {
      const raw = Number(transfer.progress);
      const percent = Number.isFinite(raw) && raw > 0 ? Math.round(Math.max(0, Math.min(1, raw)) * 100) : null;
      return { percent, text: transfer.text || "Working…" };
    }
    return { percent: null, text: "Running job" };
  }

  function activeInstallEntries(activeUploads = [], owners = activeUploadOwners()) {
    const entries = [];
    for (const session of activeUploads) {
      const owner = ownerFor(session, owners);
      if (!owner || ownerKindFor(session, owners) !== "install") continue;
      const progress = localInstallProgress(session.session_id) || { percent: null, text: "Installing…" };
      entries.push({ sessionId: session.session_id, name: owner, session, progress });
    }
    return entries;
  }

  function batchProgress(entries) {
    const percents = entries.map((entry) => entry.progress?.percent);
    const known = percents.length > 0 && percents.every((value) => value !== null && value !== undefined && Number.isFinite(Number(value)));
    const percent = known ? Math.round(percents.reduce((sum, value) => sum + Number(value), 0) / percents.length) : null;
    const count = entries.length;
    return {
      percent,
      text: percent === null ? `Installing ${count} jobs · Working…` : `Installing ${count} jobs · ${percent}%`,
    };
  }

  function activeUploadBatchHtml(entries) {
    if (entries.length < 2) return "";
    const progress = batchProgress(entries);
    const busy = state.storageCancelBusy === "__all__";
    const label = busy ? "Canceling…" : "Cancel all";
    const html = busy ? `<span class="spinner"></span>Canceling…` : `${icon("x")}Cancel all`;
    return `<div class="active-upload-batch" data-upload-batch data-upload-batch-count="${entries.length}">
      <div class="active-upload-batch-main">
        <strong>Install jobs (${entries.length})</strong>
        <div class="active-upload-progress" data-upload-batch-progress>${jobProgressHtml(progress, true)}</div>
      </div>
      <button class="btn btn-ghost btn-sm active-upload-cancel active-upload-cancel-all" type="button" data-action="cancel-all-install-jobs" data-upload-cancel-all-label="${esc(label)}" ${busy ? "disabled" : ""}>${html}</button>
    </div>`;
  }

  function jobProgressHtml(progress, owner) {
    if (!owner) return "";
    const indeterminate = progress.percent === null;
    const width = indeterminate ? "" : ` style="width:${Math.max(4, progress.percent)}%"`;
    return `<div class="progress ${indeterminate ? "is-indeterminate" : ""}" data-upload-progress-bar><span${width}></span></div><span data-upload-progress-text>${esc(progress.text || "Working…")}</span>`;
  }

  function uploadActionState(session, owner) {
    const removing = state.storageUploadBusy === session.session_id;
    const inUse = Boolean(owner);
    const disabled = Boolean(state.storageBusy || state.storageUploadBusy || state.storageCancelBusy || inUse);
    const label = removing ? "Removing…" : inUse ? "In use" : "Remove now";
    const html = removing
      ? `<span class="spinner"></span>Removing…`
      : inUse
        ? `${icon("lock")}In use`
        : `${icon("trash")}Remove now`;
    return { removing, inUse, disabled, label, html };
  }

  function storageSafeIds(snapshot = state.storage) {
    return (snapshot?.items || []).filter((item) => item.safe_to_remove).map((item) => item.id);
  }

  function storageSelectedIds() {
    const safe = storageSafeIds();
    if (state.storageSelected === null) return safe;
    return safe.filter((id) => state.storageSelected.has(id));
  }

  function syncStorageSelectionUi() {
    const selected = storageSelectedIds();
    const items = state.storage?.items || [];
    const bytes = items.filter((item) => selected.includes(item.id)).reduce((sum, item) => sum + (Number(item.bytes) || 0), 0);
    const button = document.getElementById("storage-clean-btn");
    if (button) {
      button.disabled = !selected.length || state.storageBusy || state.storageLoading || Boolean(state.storageUploadBusy);
      button.innerHTML = state.storageBusy
        ? `<span class="spinner"></span>Removing…`
        : `${icon("trash")}Remove selected${selected.length ? ` (${fmtBytes(bytes)})` : ""}`;
    }
  }

  function activeUploadRowHtml(session, owners, batchIds = new Set()) {
    const owner = ownerFor(session, owners);
    const action = uploadActionState(session, owner);
    const inBatch = Boolean(owner) && batchIds.has(session.session_id);
    const progress = uploadJobProgress(session.session_id);
    const cancelBusy = state.storageCancelBusy === session.session_id;
    const cancelDisabled = Boolean(state.storageCancelBusy) || cancelBusy;
    const cancelLabel = cancelBusy ? "Canceling…" : "Cancel";
    const cancelHtml = cancelBusy ? `<span class="spinner"></span>Canceling…` : `${icon("x")}Cancel`;
    const installRunning = Boolean(state.install?.running);
    const resumeDisabled = Boolean(state.storageBusy || state.storageLoading || state.storageUploadBusy || state.storageCancelBusy || owner || installRunning);
    const resumeTitle = installRunning ? ' title="Wait for the current install to finish."' : "";
    const filename = session.filename || session.session_id;
    const size = fmtBytes(session.bytes);
    const title = owner ? ` title="In use by ${esc(owner)}. Wait for that job to finish."` : "";
    const inUseTag = owner
      ? ` <span class="tag active-upload-in-use" data-upload-in-use="${esc(owner)}">In use by ${esc(owner)}</span>`
      : "";
    return `
            <li class="backup-row storage-row active-upload-row" data-upload-session="${esc(session.session_id)}" data-upload-size="${esc(session.bytes)}">
              <div class="backup-main">
                <strong>${esc(filename)} <span class="tag" data-upload-bytes>${esc(size)}</span> <span class="tag">${session.kind === "folder" ? "Folder" : "File"}</span>${inUseTag}</strong>
                <span class="storage-reason active-upload-meta"><span data-upload-size-text>Size ${esc(size)}</span><span>·</span><span data-upload-age>Age ${esc(fmtUploadAge(session.age_seconds))}</span><span>·</span><span>Expires <time datetime="${esc(session.expires_at)}" data-upload-expires="${esc(session.expires_at)}">${esc(fmtDateTime(session.expires_at))}</time></span></span>
                <div class="active-upload-job" data-upload-job ${owner && !inBatch ? "" : "hidden"}>
                  <div class="active-upload-progress" data-upload-progress>${owner && !inBatch ? jobProgressHtml(progress, owner) : ""}</div>
                </div>
              </div>
              <div class="active-upload-actions">
                <button class="btn btn-ghost btn-sm active-upload-resume" type="button" data-action="resume-active-upload" data-session-id="${esc(session.session_id)}" ${owner ? "hidden" : ""} ${resumeDisabled ? "disabled" : ""}${resumeTitle}>${icon("upload")}Resume</button>
                <button class="btn btn-ghost btn-sm active-upload-cancel" type="button" data-action="cancel-active-upload" data-session-id="${esc(session.session_id)}" data-upload-cancel-label="${esc(cancelLabel)}" ${owner && !inBatch ? "" : "hidden"} ${cancelDisabled ? "disabled" : ""}>${cancelHtml}</button>
                <button class="btn btn-ghost btn-sm active-upload-remove" type="button" data-action="remove-active-upload" data-session-id="${esc(session.session_id)}" data-upload-action-label="${esc(action.label)}"${title} ${action.disabled ? "disabled" : ""}>${action.html}</button>
              </div>
            </li>`;
  }

  function activeUploadsHtml(activeUploads, owners) {
    if (!activeUploads.length) {
      return `<div class="active-uploads" id="active-uploads">
        <div class="active-uploads-head"><h3>Active uploads</h3><span class="tag">0</span></div>
        <p class="hint">No active upload sessions.</p>
        <p class="sr-only" id="active-uploads-live" role="status" aria-live="polite" aria-atomic="true"></p>
      </div>`;
    }
    const batchEntries = activeInstallEntries(activeUploads, owners);
    const batchIds = new Set(batchEntries.length >= 2 ? batchEntries.map((entry) => entry.sessionId) : []);
    return `<div class="active-uploads" id="active-uploads">
        <div class="active-uploads-head"><h3>Active uploads</h3><span class="tag">${activeUploads.length}</span></div>
        <p class="hint">Upload sessions still in use or waiting to finish. Resume an incomplete upload, or remove one now to delete its files. MacRunner removes old sessions automatically when they expire.</p>
        <div class="active-upload-batch-host" id="active-upload-batch-host"${batchEntries.length >= 2 ? ` data-batch-sig="${esc(batchEntries.map((entry) => entry.sessionId).join(","))}"` : ""}>${activeUploadBatchHtml(batchEntries)}</div>
        <ul class="backup-list active-upload-list">${activeUploads.map((session) => activeUploadRowHtml(session, owners, batchIds)).join("")}</ul>
        <p class="sr-only" id="active-uploads-live" role="status" aria-live="polite" aria-atomic="true"></p>
      </div>`;
  }

  function cleanSkippedHtml() {
    const skipped = state.storageCleanSkipped;
    const count = Math.max(0, Number(skipped?.count) || 0);
    if (!count) return "";
    const names = Array.from(new Set((skipped?.names || []).map((name) => String(name || "").trim()).filter(Boolean)));
    const detail = names.length ? `: ${names.map((name) => esc(name)).join(", ")}` : "";
    return `<p class="backup-note storage-clean-skipped" role="status" data-clean-skipped="${count}">${icon("info", "icon-sm")}<span>Skipped ${count} in-use upload session${count === 1 ? "" : "s"}${detail}.</span></p>`;
  }

  function storageCardHtml() {
    const snapshot = state.storage;
    const items = snapshot?.items || [];
    const selected = new Set(storageSelectedIds());
    const loading = state.storageLoading;
    const busy = state.storageBusy;
    const uploadBusy = state.storageUploadBusy;
    const activeUploads = Array.isArray(snapshot?.active_uploads) ? snapshot.active_uploads : [];
    const owners = activeUploadOwners();
    let body = "";
    if (state.storageError && !snapshot) {
      body = `<div class="form-error" role="alert">${icon("alert")}<span>${esc(state.storageError)}</span></div>`;
    } else if (snapshot === null && loading) {
      body = `<div class="doctor-loading"><span class="spinner"></span>Scanning the data folder…</div>`;
    } else if (!items.length) {
      body = `<div class="backup-empty">${icon("check")}<div><strong>Nothing to clean up.</strong><span>MacRunner did not find old download archives, abandoned uploads, or stale temporary folders.</span></div></div>`;
    } else {
      body = `<ul class="backup-list">${items.map((item) => {
        const disabled = !item.safe_to_remove || busy;
        const checked = selected.has(item.id) ? "checked" : "";
        return `
        <li class="backup-row storage-row">
          <label class="storage-check"><input type="checkbox" data-storage-id="${esc(item.id)}" ${checked} ${disabled ? "disabled" : ""}><span class="sr-only">Select ${esc(item.label || item.id)}</span></label>
          <div class="backup-main">
            <strong>${esc(item.label || item.id)} <span class="tag">${esc(fmtBytes(item.bytes))}</span></strong>
            <span>${esc(item.description || "")}</span>
            <span class="storage-reason">${esc(item.reason || "")}</span>
          </div>
        </li>`;
      }).join("")}</ul>`;
    }
    const total = Number(snapshot?.total_reclaimable_bytes) || 0;
    return `
    <section class="form-card backup-card" id="storage-card">
      <div class="backup-card-head">
        <div>
          <h2>Data folder cleanup</h2>
          <p>Remove old setup downloads, abandoned app uploads, and stale temporary folders. This never touches installed apps, the macOS disk, backups, settings, or SSH keys.</p>
        </div>
        <div class="backup-card-actions">
          <button class="btn btn-ghost btn-icon btn-sm" type="button" data-action="refresh-storage" aria-label="Scan the data folder again" title="Scan again" ${loading || busy || uploadBusy ? "disabled" : ""}>${loading ? `<span class="spinner"></span>` : icon("refresh")}</button>
          <button class="btn btn-soft btn-sm" type="button" id="storage-clean-btn" data-action="clean-storage" ${!selected.size || busy || loading || uploadBusy ? "disabled" : ""}>${busy ? `<span class="spinner"></span>Removing…` : `${icon("trash")}Remove selected${selected.size ? ` (${fmtBytes(Array.from(items).filter((item) => selected.has(item.id)).reduce((sum, item) => sum + (Number(item.bytes) || 0), 0))})` : ""}`}</button>
        </div>
      </div>
      ${snapshot && total > 0 ? `<p class="backup-note">${icon("info", "icon-sm")}<span>Safe to remove: ${esc(fmtBytes(total))}. Items used by a running setup stay disabled.</span></p>` : ""}
      ${state.storageError && snapshot ? `<div class="form-error" role="alert">${icon("alert")}<span>${esc(state.storageError)}</span></div>` : ""}
      ${cleanSkippedHtml()}
      ${body}
      ${snapshot ? activeUploadsHtml(activeUploads, owners) : ""}
    </section>`;
  }

  function storageStructureSig() {
    const snapshot = state.storage;
    const items = snapshot?.items || [];
    const activeUploads = Array.isArray(snapshot?.active_uploads) ? snapshot.active_uploads : [];
    return JSON.stringify([
      snapshot ? 1 : 0,
      items,
      activeUploads.map((session) => [session.session_id, session.kind, session.filename]),
      activeUploads.length ? 1 : 0,
      state.storageLoading,
      state.storageError,
      state.storageBusy,
      state.storageUploadBusy,
      state.storageCleanSkipped,
      storageSelectedIds(),
    ]);
  }

  function activeUploadRows() {
    const host = document.getElementById("runtime-storage-host");
    if (!host) return new Map();
    return new Map(
      Array.from(host.querySelectorAll(".active-upload-row[data-upload-session]")).map((row) => [row.dataset.uploadSession, row]),
    );
  }

  function refreshActiveUploadTimes(now = Date.now()) {
    if (!state.storage) return;
    const sessions = Array.isArray(state.storage.active_uploads) ? state.storage.active_uploads : [];
    const elapsed = snapshotAt ? Math.max(0, (Number(now) - snapshotAt) / 1000) : 0;
    const rows = activeUploadRows();
    const updates = [];
    for (const session of sessions) {
      const row = rows.get(session.session_id);
      if (!row) continue;
      const changed = [];
      const ageEl = row.querySelector("[data-upload-age]");
      if (ageEl) {
        const ageText = `Age ${fmtUploadAge(Number(session.age_seconds || 0) + elapsed)}`;
        if (ageEl.textContent !== ageText) {
          ageEl.textContent = ageText;
          changed.push(ageText);
        }
      }
      const timeEl = row.querySelector("time[data-upload-expires]");
      if (timeEl) {
        const iso = String(session.expires_at || "");
        const isoChanged = timeEl.getAttribute("datetime") !== iso;
        if (isoChanged) timeEl.setAttribute("datetime", iso);
        if (timeEl.dataset.uploadExpires !== iso) timeEl.dataset.uploadExpires = iso;
        const expiryText = fmtDateTime(iso);
        if (isoChanged) changed.push(`Expires ${expiryText}`);
        if (timeEl.textContent !== expiryText) timeEl.textContent = expiryText;
      }
      if (changed.length) updates.push(`${session.filename || session.session_id}: ${changed.join(", ")}`);
    }
    const live = document.getElementById("active-uploads-live");
    if (live && updates.length) {
      const announcement = `Active uploads updated. ${updates.join("; ")}`;
      if (live.textContent !== announcement) live.textContent = announcement;
    }
  }

  function patchActiveUploadBatch(batchHost, batchEntries) {
    if (!batchHost) return;
    if (batchEntries.length < 2) {
      if (batchHost.innerHTML !== "") batchHost.innerHTML = "";
      delete batchHost.dataset.batchSig;
      return;
    }
    const sig = batchEntries.map((entry) => entry.sessionId).join(",");
    if (batchHost.dataset.batchSig !== sig || !batchHost.querySelector("[data-upload-batch]")) {
      batchHost.dataset.batchSig = sig;
      batchHost.innerHTML = activeUploadBatchHtml(batchEntries);
      return;
    }
    const progress = batchProgress(batchEntries);
    const progressHost = batchHost.querySelector("[data-upload-batch-progress]");
    if (progressHost) {
      const indeterminate = progress.percent === null;
      const bar = progressHost.querySelector("[data-upload-progress-bar]");
      if (!bar) {
        progressHost.innerHTML = jobProgressHtml(progress, true);
      } else {
        bar.classList.toggle("is-indeterminate", indeterminate);
        const fill = bar.querySelector("span");
        if (fill) {
          const width = indeterminate ? "" : `${Math.max(4, progress.percent)}%`;
          if (fill.style.width !== width) fill.style.width = width;
        }
        const textEl = progressHost.querySelector("[data-upload-progress-text]");
        if (textEl && textEl.textContent !== progress.text) textEl.textContent = progress.text;
      }
    }
    const button = batchHost.querySelector('button[data-action="cancel-all-install-jobs"]');
    if (button) {
      const busy = state.storageCancelBusy === "__all__";
      button.disabled = Boolean(state.storageCancelBusy);
      const label = busy ? "Canceling…" : "Cancel all";
      if (button.dataset.uploadCancelAllLabel !== label) {
        button.dataset.uploadCancelAllLabel = label;
        button.innerHTML = busy ? `<span class="spinner"></span>Canceling…` : `${icon("x")}Cancel all`;
      }
    }
  }

  function patchActiveUploadsInPlace() {
    if (!state.storage) return;
    const sessions = Array.isArray(state.storage.active_uploads) ? state.storage.active_uploads : [];
    const owners = activeUploadOwners();
    const batchEntries = activeInstallEntries(sessions, owners);
    const batchIds = new Set(batchEntries.length >= 2 ? batchEntries.map((entry) => entry.sessionId) : []);
    patchActiveUploadBatch(document.getElementById("active-upload-batch-host"), batchEntries);
    const rows = activeUploadRows();
    for (const session of sessions) {
      const row = rows.get(session.session_id);
      if (!row) continue;
      const size = fmtBytes(session.bytes);
      row.dataset.uploadSize = String(session.bytes);
      const bytesTag = row.querySelector("[data-upload-bytes]");
      if (bytesTag && bytesTag.textContent !== size) bytesTag.textContent = size;
      const sizeEl = row.querySelector("[data-upload-size-text]");
      const sizeText = `Size ${size}`;
      if (sizeEl && sizeEl.textContent !== sizeText) sizeEl.textContent = sizeText;
      const owner = ownerFor(session, owners);
      const strong = row.querySelector(".backup-main strong");
      let badge = row.querySelector(".active-upload-in-use");
      if (owner) {
        if (!badge && strong) {
          badge = document.createElement("span");
          badge.className = "tag active-upload-in-use";
          strong.appendChild(badge);
        }
        if (badge) {
          if (badge.dataset.uploadInUse !== owner) badge.dataset.uploadInUse = owner;
          const badgeText = `In use by ${owner}`;
          if (badge.textContent !== badgeText) badge.textContent = badgeText;
        }
      } else if (badge) {
        badge.remove();
      }
      const inBatch = Boolean(owner) && batchIds.has(session.session_id);
      const jobEl = row.querySelector("[data-upload-job]");
      if (jobEl) {
        jobEl.hidden = !owner || inBatch;
        if (owner && !inBatch) {
          const progress = uploadJobProgress(session.session_id);
          const progressHost = jobEl.querySelector("[data-upload-progress]");
          if (progressHost) {
            const indeterminate = progress.percent === null;
            const bar = progressHost.querySelector("[data-upload-progress-bar]");
            if (!bar) {
              progressHost.innerHTML = jobProgressHtml(progress, owner);
            } else {
              bar.classList.toggle("is-indeterminate", indeterminate);
              const fill = bar.querySelector("span");
              if (fill) {
                const width = indeterminate ? "" : `${Math.max(4, progress.percent)}%`;
                if (fill.style.width !== width) fill.style.width = width;
              }
              const textEl = progressHost.querySelector("[data-upload-progress-text]");
              const progressText = progress.text || "Working…";
              if (textEl && textEl.textContent !== progressText) textEl.textContent = progressText;
            }
          }
        }
      }
      const cancelButton = row.querySelector('button[data-action="cancel-active-upload"]');
      if (cancelButton) {
        const cancelBusy = state.storageCancelBusy === session.session_id;
        cancelButton.hidden = !owner || inBatch;
        cancelButton.disabled = Boolean(state.storageCancelBusy) || cancelBusy;
        const cancelLabel = cancelBusy ? "Canceling…" : "Cancel";
        if (cancelButton.dataset.uploadCancelLabel !== cancelLabel) {
          cancelButton.dataset.uploadCancelLabel = cancelLabel;
          cancelButton.innerHTML = cancelBusy ? `<span class="spinner"></span>Canceling…` : `${icon("x")}Cancel`;
        }
      }
      const resumeButton = row.querySelector('button[data-action="resume-active-upload"]');
      if (resumeButton) {
        const installRunning = Boolean(state.install?.running);
        resumeButton.hidden = Boolean(owner);
        resumeButton.disabled = Boolean(state.storageBusy || state.storageLoading || state.storageUploadBusy || state.storageCancelBusy || owner || installRunning);
        if (installRunning) resumeButton.title = "Wait for the current install to finish.";
        else if (resumeButton.hasAttribute("title")) resumeButton.removeAttribute("title");
      }
      const action = uploadActionState(session, owner);
      const button = row.querySelector('button[data-action="remove-active-upload"]');
      if (button) {
        button.disabled = action.disabled;
        if (action.inUse) {
          const title = `In use by ${owner}. Wait for that job to finish.`;
          if (button.title !== title) button.title = title;
        } else if (button.hasAttribute("title")) {
          button.removeAttribute("title");
        }
        if (button.dataset.uploadActionLabel !== action.label) {
          button.dataset.uploadActionLabel = action.label;
          button.innerHTML = action.html;
        }
      }
    }
  }

  function refreshStorageDom(force = false) {
    const host = document.getElementById("runtime-storage-host");
    if (!host) return;
    const sig = storageStructureSig();
    if (force || host.dataset.storageSig !== sig || !host.querySelector("#storage-card")) {
      host.dataset.storageSig = sig;
      host.innerHTML = storageCardHtml();
    } else {
      patchActiveUploadsInPlace();
    }
    refreshActiveUploadTimes();
    syncStorageSelectionUi();
  }

  async function loadStorage({ silent = false, inPlace = false } = {}) {
    if (state.storageLoading || state.storageBusy || state.storageUploadBusy) return;
    if (inPlace && !state.storage) return;
    let changed = false;
    if (!inPlace) {
      state.storageLoading = true;
      state.storageError = "";
      state.storageCleanSkipped = null;
      refreshStorageDom(true);
    }
    try {
      const data = await api("/api/runtime/storage");
      state.storage = data;
      snapshotAt = Date.now();
      const safe = new Set(storageSafeIds(data));
      if (state.storageSelected === null) state.storageSelected = safe;
      else state.storageSelected = new Set(Array.from(state.storageSelected).filter((id) => safe.has(id)));
      state.storageError = "";
      changed = true;
    } catch (error) {
      if (!inPlace) {
        state.storageError = error.message || "MacRunner could not scan the data folder.";
        if (!silent) showError(error, "MacRunner could not scan the data folder.");
      }
    } finally {
      if (!inPlace) {
        state.storageLoading = false;
        refreshStorageDom(true);
        syncStorageSelectionUi();
      } else if (changed) {
        refreshStorageDom(false);
        syncStorageSelectionUi();
      }
    }
  }

  function openCleanStorageDialog() {
    const ids = storageSelectedIds();
    if (!ids.length || state.storageBusy) return;
    const items = (state.storage?.items || []).filter((item) => ids.includes(item.id));
    const bytes = items.reduce((sum, item) => sum + (Number(item.bytes) || 0), 0);
    openModal(
      modalShell({
        title: "Remove old MacRunner files?",
        subtitle: "Installed apps, the macOS disk, backups, settings, and SSH keys are not touched.",
        size: "modal-sm",
        body: `<p class="confirm-copy">MacRunner will remove ${items.length} item group${items.length === 1 ? "" : "s"} and free about ${esc(fmtBytes(bytes))}. Old downloads will be fetched again if setup needs them.</p><ul class="confirm-list">${items.map((item) => `<li><strong>${esc(item.label || item.id)}</strong> · ${esc(fmtBytes(item.bytes))}</li>`).join("")}</ul>`,
        footer: `<button class="btn btn-ghost" type="button" data-action="close-modal">Cancel</button><button class="btn btn-primary" type="button" data-action="confirm-clean-storage">${icon("trash")}Remove files</button>`,
      }),
      { type: "confirm", dismissible: true },
    );
  }

  async function cleanStorage() {
    const ids = storageSelectedIds();
    if (!ids.length || state.storageBusy) return;
    closeModal({ force: true });
    state.storageBusy = true;
    state.storageError = "";
    state.storageCleanSkipped = null;
    refreshStorageDom(true);
    try {
      const data = await api("/api/runtime/storage/clean", { method: "POST", json: { ids } });
      state.storage = data.snapshot || state.storage;
      snapshotAt = Date.now();
      state.storageSelected = new Set(storageSafeIds(state.storage));
      const skipped = Math.max(0, Number(data.skipped_in_use) || 0);
      state.storageCleanSkipped = skipped
        ? { count: skipped, names: Array.isArray(data.skipped_in_use_names) ? data.skipped_in_use_names : [] }
        : null;
      toast(`Freed ${fmtBytes(data.removed_bytes)} in ${data.removed_files || 0} files.`, "success", 6000);
    } catch (error) {
      state.storageError = error.message || "MacRunner could not remove the selected files.";
      showError(error, "MacRunner could not remove the selected files.");
    } finally {
      state.storageBusy = false;
      refreshStorageDom(true);
      syncStorageSelectionUi();
    }
  }

  function restoreStorageFocus(sessionId, index) {
    const host = document.getElementById("runtime-storage-host");
    if (!host) return;
    let target = host.querySelector(
      `.active-upload-row[data-upload-session="${sessionId}"] button[data-action="remove-active-upload"]:not([disabled])`,
    );
    if (!target) {
      const buttons = Array.from(
        host.querySelectorAll('.active-upload-row button[data-action="remove-active-upload"]:not([disabled])'),
      );
      if (buttons.length) target = buttons[Math.min(Math.max(0, Number(index) || 0), buttons.length - 1)];
    }
    if (!target) target = host.querySelector('[data-action="refresh-storage"]:not([disabled])');
    if (target) target.focus({ preventScroll: true });
  }

  async function removeActiveUpload(sessionId) {
    if (!sessionId || state.storageBusy || state.storageLoading || state.storageUploadBusy || state.storageCancelBusy) return;
    const session = (state.storage?.active_uploads || []).find((item) => item.session_id === sessionId);
    if (ownerFor(session, activeUploadOwners())) return;
    const beforeRows = Array.from(
      document.querySelectorAll("#runtime-storage-host .active-upload-row[data-upload-session]"),
    );
    const rowIndex = Math.max(0, beforeRows.findIndex((row) => row.dataset.uploadSession === sessionId));
    state.storageUploadBusy = sessionId;
    state.storageError = "";
    refreshStorageDom(true);
    try {
      const data = await api(`/api/runtime/storage/uploads/${encodeURIComponent(sessionId)}`, { method: "DELETE" });
      state.storage = data.snapshot || state.storage;
      snapshotAt = Date.now();
      state.storageSelected = new Set(storageSafeIds(state.storage));
      toast(`Removed ${data.filename || "upload session"} (${fmtBytes(data.removed_bytes)}).`, "success", 5000);
    } catch (error) {
      state.storageError = error.message || "MacRunner could not remove the upload session.";
      showError(error, "MacRunner could not remove the upload session.");
    } finally {
      state.storageUploadBusy = "";
      refreshStorageDom(true);
      syncStorageSelectionUi();
      restoreStorageFocus(sessionId, rowIndex);
    }
  }

  function openCancelUploadDialog(sessionId) {
    const session = (state.storage?.active_uploads || []).find((item) => item.session_id === sessionId);
    if (!session || state.storageCancelBusy) return;
    const owner = ownerFor(session, activeUploadOwners());
    if (!owner) return;
    openModal(
      modalShell({
        title: "Cancel this job?",
        subtitle: "This stops the job and frees its upload session.",
        size: "modal-sm",
        body: `<p class="confirm-copy">Stop <strong>${esc(owner)}</strong>? MacRunner will cancel the job and free its upload session. Temporary files for this job are removed.</p>`,
        footer: `<button class="btn btn-ghost" type="button" data-action="close-modal">Keep job</button><button class="btn btn-primary" type="button" data-action="confirm-cancel-upload" data-session-id="${esc(sessionId)}">${icon("x")}Cancel job</button>`,
      }),
      { type: "confirm", dismissible: true },
    );
  }

  function openCancelAllDialog() {
    const activeUploads = Array.isArray(state.storage?.active_uploads) ? state.storage.active_uploads : [];
    const entries = activeInstallEntries(activeUploads, activeUploadOwners());
    if (entries.length < 2 || state.storageCancelBusy) return;
    openModal(
      modalShell({
        title: "Cancel all install jobs?",
        subtitle: "This stops these jobs and frees their upload sessions.",
        size: "modal-sm",
        body: `<p class="confirm-copy">Stop ${entries.length} install jobs? MacRunner will cancel each job and free its upload session. Temporary files for these jobs are removed.</p><ul class="confirm-list">${entries.map((entry) => `<li>${esc(entry.name)}</li>`).join("")}</ul>`,
        footer: `<button class="btn btn-ghost" type="button" data-action="close-modal">Keep jobs</button><button class="btn btn-primary" type="button" data-action="confirm-cancel-all-uploads">${icon("x")}Cancel all jobs</button>`,
      }),
      { type: "confirm", dismissible: true },
    );
  }

  async function requestCancelJob(sessionId) {
    let result = await cancelUploadJob(sessionId);
    if (!result || !result.handled) {
      const data = await api(`/api/runtime/storage/uploads/${encodeURIComponent(sessionId)}/cancel`, {
        method: "POST",
        json: {},
      });
      result = data?.canceled === false
        ? { canceled: false, message: data.message || "MacRunner has no running job to cancel for this upload session." }
        : { canceled: true };
    }
    return result;
  }

  async function waitForUploadSessionFree(sessionId) {
    for (let attempt = 0; attempt < 40; attempt += 1) {
      try {
        const data = await api("/api/runtime/storage");
        const row = (Array.isArray(data?.active_uploads) ? data.active_uploads : []).find(
          (item) => item.session_id === sessionId,
        );
        if (!row || !row.in_use) return true;
      } catch {
        return false;
      }
      await new Promise((resolve) => window.setTimeout(resolve, 100));
    }
    return false;
  }

  async function cancelActiveUpload(sessionId) {
    if (!sessionId || state.storageCancelBusy) return;
    closeModal({ force: true });
    state.storageCancelBusy = sessionId;
    state.storageError = "";
    refreshStorageDom();
    try {
      const result = await requestCancelJob(sessionId);
      if (result.canceled === false) {
        toast(result.message || "MacRunner could not cancel this job.", "warn", 5000);
      } else {
        const freed = await waitForUploadSessionFree(sessionId);
        if (freed) toast("Canceled the job. The upload session is free.", "info", 4000);
        else toast("Cancel requested. The job is still stopping.", "warn", 5000);
      }
    } catch (error) {
      state.storageError = error.message || "MacRunner could not cancel this job.";
      showError(error, "MacRunner could not cancel this job.");
    } finally {
      state.storageCancelBusy = "";
      await loadStorage({ silent: true, inPlace: true });
      refreshStorageDom();
    }
  }

  async function waitForUploadSessionsFree(sessionIds) {
    for (let attempt = 0; attempt < 40; attempt += 1) {
      try {
        const data = await api("/api/runtime/storage");
        const rows = new Map(
          (Array.isArray(data?.active_uploads) ? data.active_uploads : []).map((item) => [item.session_id, item]),
        );
        const free = sessionIds.every((sessionId) => {
          const row = rows.get(sessionId);
          return !row || !row.in_use;
        });
        if (free) return true;
      } catch {
        return false;
      }
      await new Promise((resolve) => window.setTimeout(resolve, 100));
    }
    return false;
  }

  async function resumeActiveUpload(sessionId) {
    if (!sessionId || state.storageBusy || state.storageLoading || state.storageUploadBusy || state.storageCancelBusy) return;
    const session = (state.storage?.active_uploads || []).find((item) => item.session_id === sessionId);
    if (!session || ownerFor(session, activeUploadOwners())) return;
    if (state.install?.running) {
      toast("Wait for the current install to finish before you resume another upload.", "warn", 4000);
      return;
    }
    try {
      await resumeUpload(session);
    } catch (error) {
      showError(error, "MacRunner could not resume the upload.");
    }
  }

  async function cancelAllInstallJobs() {
    if (state.storageCancelBusy) return;
    const activeUploads = Array.isArray(state.storage?.active_uploads) ? state.storage.active_uploads : [];
    const entries = activeInstallEntries(activeUploads, activeUploadOwners());
    closeModal({ force: true });
    if (entries.length < 2) {
      await loadStorage({ silent: true, inPlace: true });
      refreshStorageDom();
      return;
    }
    const fallbackIds = entries.map((entry) => entry.sessionId);
    state.storageCancelBusy = "__all__";
    state.storageError = "";
    refreshStorageDom();
    let firstError = null;
    try {
      let result = null;
      try {
        result = await cancelAllJobs();
      } catch (error) {
        firstError = error;
      }
      const canceled = Math.max(0, Number(result?.canceled) || 0);
      if (canceled === 0) {
        if (firstError) {
          state.storageError = firstError.message || "MacRunner could not cancel the install jobs.";
          showError(firstError, "MacRunner could not cancel the install jobs.");
        } else {
          toast(result?.message || "MacRunner could not cancel the install jobs.", "warn", 5000);
        }
      } else {
        const sessionIds = Array.isArray(result?.session_ids) && result.session_ids.length ? result.session_ids : fallbackIds;
        const freed = await waitForUploadSessionsFree(sessionIds);
        if (freed) {
          toast(`Canceled ${canceled} job${canceled === 1 ? "" : "s"}. The upload sessions are free.`, "info", 4000);
        } else {
          toast(`Cancel requested for ${canceled} job${canceled === 1 ? "" : "s"}. Some jobs are still stopping.`, "warn", 5000);
        }
      }
    } finally {
      state.storageCancelBusy = "";
      await loadStorage({ silent: true, inPlace: true });
      refreshStorageDom();
    }
  }

  function handleChange(target) {
    if (!target?.matches?.("input[data-storage-id]")) return false;
    if (state.storageSelected === null) state.storageSelected = new Set(storageSafeIds());
    const id = target.dataset.storageId;
    if (target.checked) state.storageSelected.add(id);
    else state.storageSelected.delete(id);
    syncStorageSelectionUi();
    return true;
  }

  window.setInterval(() => refreshActiveUploadTimes(), ACTIVE_TIME_INTERVAL_MS);

  return {
    cancelActiveUpload,
    cancelAllInstallJobs,
    cleanStorage,
    openCancelAllDialog,
    handleChange,
    loadStorage,
    openCancelUploadDialog,
    openCleanStorageDialog,
    refreshActiveUploadTimes,
    refreshStorageDom,
    removeActiveUpload,
    resumeActiveUpload,
  };
}
