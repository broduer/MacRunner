/* ---------- Install dialog, install jobs, and drag-and-drop ---------- */

const ACTIVE_JOB_STATUSES = new Set(["pending", "uploading", "analyzing", "running"]);
const MAX_CONCURRENT_INSTALLS = 2;

export function freshInstallState() {
  return { jobs: [], running: false, cancelRequested: false, abortController: null, currentSessionId: null, cancellable: false };
}

export function createInstallFlowController({
  state,
  api,
  esc,
  icon,
  appIcon,
  fmtBytes,
  fmtDateTime,
  sleep,
  toast,
  showError,
  modalShell,
  openModal,
  bindAppIcons,
  refreshOverview,
  refreshAppsAfterInstall,
  loadDoctor,
  uploadError,
  uploadResumable,
  onUploadOwnerChange = () => {},
  onUploadProgress = () => {},
}) {
  let installRenderTimer = null;
  let dragDepth = 0;
  let serverSyncInFlight = false;

  function newId() {
    if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
    return `job-${Date.now()}-${Math.random().toString(16).slice(2)}`;
  }

  function isActiveJob(job) {
    return Boolean(job) && ACTIVE_JOB_STATUSES.has(job.status);
  }

  function recomputeInstallState() {
    const jobs = Array.isArray(state.install.jobs) ? state.install.jobs : [];
    const active = jobs.filter(isActiveJob);
    const uploading = active.filter((job) => job.status === "uploading");
    state.install.running = active.length > 0;
    state.install.cancellable = uploading.some((job) => job.cancellable && !job.cancelRequested);
    state.install.cancelRequested = uploading.some((job) => job.cancelRequested);
    state.install.abortController = uploading.find((job) => job.controller)?.controller || null;
    state.install.currentSessionId = uploading.find((job) => job.sessionId)?.sessionId || null;
  }

  function releaseJobPayload(job) {
    if (!job) return;
    if (job.kind === "folder") {
      job.fileCount = Array.isArray(job.entries) && job.entries.length ? job.entries.length : (Number(job.fileCount) || 0);
      job.entries = [];
    }
    job.file = null;
    job.payloadReleased = true;
  }

  function makeFileJob(file) {
    const job = {
      id: newId(), kind: "file", name: file.name, file, size: file.size, uploaded: 0, progress: 0,
      status: "pending", statusText: "Waiting…", error: "", errorCode: "", app: null, warnings: [],
      sessionId: null, serverId: "", controller: null, cancelRequested: false, cancellable: false,
      retryable: false, background: false, serverProgress: null, logId: "", guide: null,
      guideBusy: false, guideSent: false, guideError: "",
    };
    if (!/\.(dmg|zip)$/i.test(file.name)) {
      job.status = "error";
      job.statusText = "Not installed";
      job.error = "Unsupported file type. Choose a .dmg or .zip file, or an .app folder.";
    }
    return job;
  }

  function makeFolderJob(entries, explicitRoot = "") {
    const first = entries[0]?.path || "";
    const root = explicitRoot || first.split("/")[0] || "App.app";
    const normalized = [];
    for (const entry of entries) {
      let path = String(entry.path || "").replaceAll("\\", "/").replace(/^\/+/, "");
      if (!path) continue;
      if (!path.startsWith(`${root}/`)) path = `${root}/${path}`;
      normalized.push({ file: entry.file, path });
    }
    const totalBytes = normalized.reduce((sum, item) => sum + (item.file.size || 0), 0);
    return {
      id: newId(), kind: "folder", name: root, rootName: root, entries: normalized, fileCount: normalized.length, size: totalBytes, totalBytes,
      uploaded: 0, progress: 0, status: "pending", statusText: "Waiting…", error: "", errorCode: "", app: null, warnings: [],
      sessionId: null, serverId: "", controller: null, cancelRequested: false, cancellable: false,
      retryable: false, background: false, serverProgress: null, logId: "", guide: null,
      guideBusy: false, guideSent: false, guideError: "",
    };
  }

  function jobsFromFileList(files) {
    return Array.from(files || []).map(makeFileJob);
  }

  function jobFromFolderList(files) {
    const entries = Array.from(files || []).map((file) => ({
      file,
      path: String(file.webkitRelativePath || file.relativePath || file.name).replaceAll("\\", "/").replace(/^\/+/, ""),
    })).filter((entry) => entry.path);
    if (!entries.length) return null;
    const root = entries[0].path.split("/")[0];
    return makeFolderJob(entries, root);
  }

  function readEntryFile(entry) {
    return new Promise((resolve, reject) => entry.file(resolve, reject));
  }

  async function readAllDirectoryEntries(reader) {
    const all = [];
    while (true) {
      const batch = await new Promise((resolve, reject) => reader.readEntries(resolve, reject));
      if (!batch.length) break;
      all.push(...batch);
    }
    return all;
  }

  async function collectDirectoryFiles(dirEntry, parentPath = "") {
    const currentPath = parentPath ? `${parentPath}/${dirEntry.name}` : dirEntry.name;
    let children = [];
    try {
      children = await readAllDirectoryEntries(dirEntry.createReader());
    } catch {
      return [];
    }
    const result = [];
    for (const child of children) {
      if (child.isFile) {
        try {
          const file = await readEntryFile(child);
          result.push({ file, path: `${currentPath}/${child.name}` });
        } catch { /* skip unreadable file */ }
      } else if (child.isDirectory) {
        result.push(...await collectDirectoryFiles(child, currentPath));
      }
    }
    return result;
  }

  async function collectDropJobs(dataTransfer) {
    const items = Array.from(dataTransfer.items || []);
    const jobs = [];
    const entries = items.map((item) => (typeof item.webkitGetAsEntry === "function" ? item.webkitGetAsEntry() : null)).filter(Boolean);
    if (entries.length) {
      for (const entry of entries) {
        if (entry.isFile) {
          try {
            const file = await readEntryFile(entry);
            jobs.push(makeFileJob(file));
          } catch { /* skip */ }
        } else if (entry.isDirectory) {
          const files = await collectDirectoryFiles(entry);
          if (files.length) jobs.push(makeFolderJob(files, entry.name));
        }
      }
      return jobs;
    }
    return jobsFromFileList(dataTransfer.files);
  }

  function installLogsHtml() {
    const logs = Array.isArray(state.installLogs) ? state.installLogs.slice(0, 6) : [];
    if (!logs.length) return "";
    const rows = logs.map((log) => {
      const status = log.status === "done" ? "Installed" : log.status === "error" ? "Failed" : "Running";
      const when = log.started_at ? fmtDateTime(log.started_at) : "";
      const detail = [status, when, log.app_name || log.error_message].filter(Boolean).join(" · ");
      const id = String(log.id || "");
      return `<div class="install-log-row">
        <div class="install-log-copy"><strong>${esc(log.source_name || "Install")}</strong><span>${esc(detail)}</span></div>
        <a class="btn btn-ghost btn-sm" href="/api/install/logs/${encodeURIComponent(id)}/export" download>${icon("download")}Export</a>
      </div>`;
    }).join("");
    return `<div class="install-logs" data-install-logs>
      <div class="install-logs-head"><strong>Saved install logs</strong><span>Export a log to keep or share it</span></div>
      ${rows}
    </div>`;
  }

  function installModalBody() {
    const jobs = state.install.jobs;
    if (!jobs.length) {
      return `
        <div class="install-drop">
          <span class="install-drop-icon">${icon("upload", "icon-lg")}</span>
          <strong>Drop a DMG or .app here</strong>
          <p>Or choose files from this PC. MacRunner reads the bundle, stores it in your library, and copies it to the Mac when you press Launch.</p>
          <div class="install-methods">
            <button class="btn btn-primary" type="button" data-action="browse-files">${icon("file")}Choose DMG or ZIP</button>
            <button class="btn btn-ghost" type="button" data-action="browse-folder">${icon("folder")}Choose .app folder</button>
          </div>
          <p class="install-mac-note">Installed the app in macOS, such as with a <code>.pkg</code> installer?</p>
          <button class="btn btn-soft" type="button" data-action="open-mac-app-picker" data-return-install="true">${icon("download")}Get app from Mac</button>
        </div>
        <p class="install-hint">DMG files with an .app bundle install with the best fidelity. ZIP archives and .app folders also work. You can drop several files at once; MacRunner installs up to two at a time.</p>
        ${installLogsHtml()}`;
    }
    return `<div class="job-list">${jobs.map(jobRowHtml).join("")}</div>${installLogsHtml()}`;
  }

  function installModalFooter() {
    const jobs = state.install.jobs;
    if (state.install.running) {
      const uploading = jobs.filter((job) => job.status === "uploading" && job.cancellable && !job.cancelRequested);
      const canceling = jobs.some((job) => job.status === "uploading" && job.cancelRequested);
      const canCancel = uploading.length > 0;
      const cancelButton = canCancel
        ? `<button class="btn btn-ghost" type="button" data-action="cancel-install">${icon("x")}${uploading.length > 1 ? "Cancel uploads" : "Cancel upload"}</button>`
        : canceling ? `<button class="btn btn-ghost" type="button" disabled><span class="spinner"></span>Canceling…</button>` : "";
      const backgroundOnly = jobs.length > 0 && jobs.every((job) => job.background);
      const hideButton = backgroundOnly
        ? `<button class="btn btn-ghost" type="button" data-action="close-modal">Hide</button>`
        : "";
      const hint = canCancel
        ? "You can cancel the upload. Finished chunks are kept on this PC until the upload ends."
        : backgroundOnly
          ? "The install runs in the background. You can keep using MacRunner."
          : "MacRunner is reading and storing the app on this PC. This usually takes a few seconds.";
      return `<span class="install-hint" style="margin-right:auto;text-align:left">${hint}</span>${cancelButton}${hideButton}<button class="btn btn-primary" type="button" disabled><span class="spinner"></span>Installing…</button>`;
    }
    if (!jobs.length) {
      return `<button class="btn btn-ghost" type="button" data-action="close-modal">Cancel</button>`;
    }
    const doneCount = jobs.filter((job) => job.status === "done").length;
    return `
      <span class="install-hint" style="margin-right:auto;text-align:left">${doneCount} of ${jobs.length} installed</span>
      <button class="btn btn-ghost" type="button" data-action="browse-files">${icon("install")}Add another</button>
      <button class="btn btn-primary" type="button" data-action="close-modal">Done</button>`;
  }

  function pkgGuideHtml(job) {
    if (!job || job.errorCode !== "pkg_only_dmg") return "";
    const guide = job.guide || {};
    const packages = Array.isArray(guide.packages) ? guide.packages.filter(Boolean) : [];
    const packageText = packages.length
      ? `This DMG contains a .pkg installer: ${packages.join(", ")}.`
      : "This DMG contains a .pkg installer, not an .app bundle.";
    const sessionId = job.sessionId || guide.session_id || "";
    const busy = Boolean(job.guideBusy);
    const sent = Boolean(job.guideSent);
    const status = sent
      ? `<div class="pkg-guide-status is-ok">${icon("check", "icon-sm")}<span>The DMG is on the Mac in ~/MacRunner and was opened. Run the .pkg in the Mac display, then use Get app from Mac to bring the installed app back.</span></div>`
      : job.guideError
        ? `<div class="pkg-guide-status is-error" role="alert">${icon("alert", "icon-sm")}<span>${esc(job.guideError)}</span></div>`
        : "";
    const sendButton = sessionId && !sent
      ? `<button class="btn btn-primary btn-sm" type="button" data-action="pkg-send-to-mac" data-job-id="${esc(job.id)}" ${busy ? "disabled" : ""}>${busy ? `<span class="spinner"></span>Copying to the Mac…` : `${icon("upload")}Copy DMG to Mac and open`}</button>`
      : "";
    const hint = !sessionId && !sent
      ? `<p class="pkg-guide-hint">Choose the DMG again to use the copy step. The saved install log still has the details.</p>`
      : "";
    return `<div class="pkg-guide" data-pkg-guide>
      <div class="pkg-guide-head">${icon("info", "icon-sm")}<div><strong>Install this app inside macOS</strong><span>${esc(packageText)} MacRunner cannot add a .pkg installer to the library on this PC.</span></div></div>
      <ol class="pkg-guide-steps">
        <li><strong>Use a ZIP or .app build</strong> if the app maker offers one. Drop it in this window instead.</li>
        <li><strong>Copy this DMG to the Mac and open it.</strong> Use the button below, then run the .pkg installer in the Mac display.</li>
        <li><strong>Bring the installed app back.</strong> Click <strong>Get app from Mac</strong>, choose the app from <code>/Applications</code>, and MacRunner adds it to your library. You can also drop the <code>.app</code> folder here.</li>
      </ol>
      ${hint}
      <div class="pkg-guide-actions">
        ${sendButton}
        <button class="btn btn-soft btn-sm" type="button" data-action="open-mac-app-picker" data-return-install="true" data-job-id="${esc(job.id)}">${icon("download")}Get app from Mac</button>
        <button class="btn btn-ghost btn-sm" type="button" data-action="pkg-open-display">${icon("desktop")}Open display</button>
      </div>
      ${status}
    </div>`;
  }

  function jobRowHtml(job) {
    const folderSize = job.kind === "folder" && !job.fileCount && !job.entries?.length
      ? fmtBytes(job.size)
      : job.kind === "folder" ? `${fmtBytes(job.size)} · ${job.fileCount ?? job.entries?.length ?? 0} files` : fmtBytes(job.size);
    const sizeText = folderSize;
    if (job.status === "done" && job.app) {
      const meta = [job.app.version ? `v${job.app.version}` : "", job.app.min_macos ? `macOS ${job.app.min_macos}+` : "", (job.app.architectures || []).join(", ")].filter(Boolean).join(" · ");
      const warning = job.warnings?.length ? `<div class="detail-warning">${esc(job.warnings[0])}${job.warnings.length > 1 ? ` (+${job.warnings.length - 1} more in Details)` : ""}</div>` : "";
      return `
        <div class="job-row is-done">
          <div class="job-top"><span class="job-status-icon">${icon("check")}</span><span class="job-name">${esc(job.name)}</span><span class="job-size">${esc(sizeText)}</span></div>
          <div class="job-result">
            ${appIcon(job.app, "app-icon-sm")}
            <div class="job-result-copy"><strong>${esc(job.app.name)}</strong><span>${esc(meta || job.app.bundle_name)}</span></div>
            <button class="btn btn-primary btn-sm" type="button" data-action="launch-from-job" data-app-id="${esc(job.app.id)}" ${state.install.running ? "disabled" : ""}>${icon("play")}Launch</button>
          </div>
          ${warning}
          ${job.logId ? `<div class="job-log-link"><a class="btn btn-ghost btn-sm" href="/api/install/logs/${encodeURIComponent(job.logId)}/export" download>${icon("download")}Export install log</a></div>` : ""}
        </div>`;
    }
    if (job.status === "error") {
      const retryButton = job.retryable && job.serverId
        ? `<button class="btn btn-soft btn-sm" type="button" data-action="retry-install" data-job-id="${esc(job.id)}">${icon("refresh")}Retry install</button>`
        : "";
      const logLink = job.logId ? `<a class="btn btn-ghost btn-sm" href="/api/install/logs/${encodeURIComponent(job.logId)}/export" download>${icon("download")}Export install log</a>` : "";
      const links = retryButton || logLink ? `<div class="job-log-link">${retryButton}${logLink}</div>` : "";
      return `
        <div class="job-row is-error">
          <div class="job-top"><span class="job-status-icon">${icon("x")}</span><span class="job-name">${esc(job.name)}</span><span class="job-size">${esc(sizeText)}</span></div>
          <div class="job-error">${esc(job.error || "The app could not be installed.")}</div>
          ${job.retryable && job.serverId ? `<div class="job-status">The uploaded file is saved. Retry starts the install again without another upload.</div>` : ""}
          ${pkgGuideHtml(job)}
          ${links}
        </div>`;
    }
    if (job.status === "canceled") {
      return `
        <div class="job-row is-canceled">
          <div class="job-top"><span class="job-status-icon">${icon("x")}</span><span class="job-name">${esc(job.name)}</span><span class="job-size">${esc(sizeText)}</span></div>
          <div class="job-status">${esc(job.statusText || "Upload canceled")}</div>
        </div>`;
    }
    const analyzing = job.status === "analyzing" || job.status === "running";
    const percent = Math.round(Math.max(0, Math.min(1, job.progress || 0)) * 100);
    const bar = analyzing
      ? `<div class="progress is-indeterminate"><span></span></div>`
      : `<div class="progress"><span style="width:${Math.max(job.status === "pending" ? 0 : 3, percent)}%"></span></div>`;
    const statusIcon = job.status === "pending" ? icon("file") : `<span class="spinner"></span>`;
    return `
      <div class="job-row is-${esc(job.status)}">
        <div class="job-top"><span class="job-status-icon">${statusIcon}</span><span class="job-name">${esc(job.name)}</span><span class="job-size">${esc(sizeText)}</span></div>
        ${bar}
        <div class="job-status">${esc(job.status === "pending" ? "Waiting…" : job.statusText || "Working…")}</div>
      </div>`;
  }

  function installModalHtml() {
    return modalShell({
      title: "Install an app",
      subtitle: "Add a DMG or ZIP file, or an .app folder. MacRunner reads the bundle and stores it in your library.",
      body: installModalBody(),
      footer: installModalFooter(),
    });
  }

  function renderInstallModal() {
    if (state.modal?.type !== "install") return;
    const body = document.getElementById("modal-body");
    const foot = document.getElementById("modal-foot");
    if (!body || !foot) return;
    const scroll = body.scrollTop;
    body.innerHTML = installModalBody();
    foot.innerHTML = installModalFooter();
    body.scrollTop = scroll;
    const closeBtn = document.querySelector("#modal-root .modal-close");
    if (closeBtn) closeBtn.disabled = state.install.running;
    bindAppIcons(document.getElementById("modal-root"));
  }

  function scheduleInstallModalUpdate() {
    if (installRenderTimer) return;
    installRenderTimer = window.setTimeout(() => {
      installRenderTimer = null;
      renderInstallModal();
    }, 90);
  }

  async function loadInstallLogs() {
    try {
      const data = await api("/api/install/logs?limit=8");
      state.installLogs = Array.isArray(data.logs) ? data.logs : [];
    } catch {
      // Keep the previous log list if the server is busy.
    }
    if (state.modal?.type === "install") renderInstallModal();
  }

  function canHideInstallModal() {
    if (!state.install.running) return true;
    const jobs = state.install.jobs || [];
    return jobs.length > 0 && jobs.every((job) => job.background);
  }

  function openInstallModal({ reset = true } = {}) {
    if (reset && !state.install.running) state.install = freshInstallState();
    openModal(installModalHtml(), { type: "install", dismissible: canHideInstallModal });
    loadInstallLogs();
    if (!state.install.running) void syncServerInstallJobs({ includeFinished: true });
  }

  function restoreInstallModal() {
    openInstallModal({ reset: false });
  }

  function jobFromServer(info) {
    return {
      id: newId(), kind: info.source_kind === "folder" ? "folder" : "file", name: info.name || "Install job",
      size: Number(info.size_bytes) || 0, fileCount: 0, entries: [], file: null, uploaded: 0, progress: 0,
      status: "analyzing", statusText: info.message || "Installing…", error: "", errorCode: "", app: null, warnings: [],
      logId: info.log_id || "", sessionId: info.session_id || null, serverId: info.id, retryable: Boolean(info.retryable),
      cancelRequested: Boolean(info.cancel_requested), cancellable: false, controller: null, background: true,
      serverProgress: Number(info.progress) || 0.04, payloadReleased: true, guide: null, guideBusy: false,
      guideSent: false, guideError: "",
    };
  }

  function applyInstallInfo(job, info) {
    if (!job) return;
    if (!info) {
      job.status = "error";
      job.statusText = "Not installed";
      job.error = "MacRunner lost contact with the install job. Reload the page to check it.";
      job.errorCode = "job_poll_failed";
      job.progress = 0;
      releaseJobPayload(job);
      recomputeInstallState();
      onUploadOwnerChange();
      renderInstallModal();
      onUploadProgress();
      return;
    }
    job.serverId = info.id || job.serverId;
    job.name = info.name || job.name;
    job.cancelRequested = Boolean(info.cancel_requested);
    job.sessionId = info.session_id || job.sessionId || null;
    if (info.status === "done") {
      job.status = "done";
      job.statusText = "Installed";
      job.progress = 1;
      job.serverProgress = 1;
      job.app = info.app;
      job.warnings = info.warnings || [];
      job.logId = info.log_id || info.logId || job.logId || "";
      job.sessionId = null;
      job.retryable = false;
      job.error = "";
      job.errorCode = "";
      job.guide = null;
      job.guideBusy = false;
      job.guideSent = false;
      job.guideError = "";
      if (job.background) {
        Promise.resolve(refreshOverview({ silent: true })).catch(() => {});
        refreshAppsAfterInstall();
        loadDoctor({ quiet: true });
      }
    } else if (info.status === "canceled") {
      job.canceled = true;
      job.status = "canceled";
      job.statusText = "Install canceled";
      job.error = "";
      job.errorCode = "";
      job.progress = 0;
      job.sessionId = null;
      job.retryable = false;
      job.guide = null;
      job.guideBusy = false;
    } else {
      const failure = info.error || {};
      const data = failure.data || {};
      job.status = "error";
      job.statusText = "Not installed";
      job.error = failure.message || "The app could not be installed.";
      job.errorCode = failure.code || "install_failed";
      job.logId = info.log_id || failure.log_id || job.logId || "";
      job.progress = 0;
      job.serverProgress = null;
      job.sessionId = info.session_id || data.session_id || job.sessionId || null;
      job.retryable = Boolean(info.retryable);
      if (job.errorCode === "pkg_only_dmg") {
        job.guide = { ...data };
        if (!job.guide.session_id && job.sessionId) job.guide.session_id = job.sessionId;
        if (!job.sessionId && job.guide.session_id) job.sessionId = job.guide.session_id;
        job.retryable = false;
      }
      if (job.background && job.retryable) {
        toast(`${job.name} did not install. Retry does not upload the file again.`, "warn", 5000);
      }
    }
    releaseJobPayload(job);
    recomputeInstallState();
    onUploadOwnerChange();
    renderInstallModal();
    onUploadProgress();
  }

  async function monitorInstallJob(job, jobId, initial) {
    let info = initial;
    let pollFailures = 0;
    while (info && info.status === "running") {
      await sleep(250);
      try {
        const data = await api(`/api/install/jobs/${encodeURIComponent(jobId)}`);
        info = data.job;
        pollFailures = 0;
      } catch (error) {
        pollFailures += 1;
        if (pollFailures >= 4 || error.status === 404) {
          info = {
            id: jobId,
            status: "error",
            session_id: job.sessionId || "",
            error: {
              code: "job_poll_failed",
              message: error.status === 404
                ? "This install job is no longer on the server. Reload the page to check it."
                : "MacRunner lost contact with the install job. Reload the page to check it.",
            },
          };
          break;
        }
        continue;
      }
      if (info && info.status === "running") {
        job.status = "analyzing";
        job.name = info.name || job.name;
        job.sessionId = info.session_id || job.sessionId;
        job.cancelRequested = Boolean(info.cancel_requested);
        job.serverProgress = Number(info.progress) || 0;
        job.progress = 0.97 + Math.max(0, Math.min(0.029, job.serverProgress * 0.029));
        job.statusText = info.message || (info.phase === "installing" ? "Installing the app…" : "Reading the app…");
        recomputeInstallState();
        scheduleInstallModalUpdate();
        onUploadProgress();
      }
    }
    applyInstallInfo(job, info);
    return info;
  }

  async function sendPkgToMac(jobId) {
    const job = (state.install.jobs || []).find((item) => item.id === jobId);
    if (!job || job.guideBusy || job.guideSent) return;
    const sessionId = job.sessionId || job.guide?.session_id || "";
    if (!sessionId) {
      toast("Choose the DMG again, then use this step.", "warn");
      return;
    }
    job.guideBusy = true;
    job.guideError = "";
    onUploadOwnerChange();
    renderInstallModal();
    try {
      const result = await api("/api/install/pkg-guide", { method: "POST", json: { session_id: sessionId } });
      if (result?.canceled) {
        job.sessionId = null;
        job.guide = { ...(job.guide || {}), session_id: "" };
        job.guideError = "The copy to the Mac was canceled.";
        job.guideStatus = "";
        toast("The copy to the Mac was canceled.", "info", 4000);
        return;
      }
      job.sessionId = null;
      job.guide = { ...(job.guide || {}), session_id: "" };
      job.guideSent = true;
      job.guideError = "";
      job.guideStatus = result.opened ? "opened" : "sent";
      toast("The DMG is on the Mac. Run the .pkg in the Mac display.", "success", 6000);
    } catch (error) {
      job.guideError = error.message || "MacRunner could not copy the DMG to the Mac.";
      showError(error, "The DMG could not be copied to the Mac.");
    } finally {
      job.guideBusy = false;
      onUploadOwnerChange();
      renderInstallModal();
    }
  }

  async function runInstallJob(job, options = {}) {
    if (job.error) {
      releaseJobPayload(job);
      recomputeInstallState();
      return;
    }
    job.status = "uploading";
    job.statusText = "Preparing upload…";
    job.progress = 0;
    job.uploaded = 0;
    job.error = "";
    job.errorCode = "";
    job.logId = job.logId || "";
    job.serverId = "";
    job.retryable = false;
    job.background = false;
    job.cancelRequested = false;
    job.guide = null;
    job.guideBusy = false;
    job.guideSent = false;
    job.guideError = "";
    job.sessionId = options.sessionId || null;
    const controller = new AbortController();
    job.controller = controller;
    job.cancellable = true;
    recomputeInstallState();
    onUploadOwnerChange();
    try {
      renderInstallModal();
      const signal = controller.signal;
      let chunkSize = Number(options.chunkSize) || 2 * 1024 * 1024;
      let filename = options.filename || "";
      if (!job.sessionId) {
        const begin = job.kind === "file"
          ? await api("/api/install/begin", { method: "POST", json: { kind: "file", filename: job.name } })
          : await api("/api/install/begin", { method: "POST", json: { kind: "folder", filename: job.rootName } });
        job.sessionId = begin.session_id;
        chunkSize = begin.chunk_size || chunkSize;
        filename = begin.filename || job.name;
        recomputeInstallState();
        onUploadOwnerChange();
      }
      if (job.kind === "file") {
        await uploadResumable(job.sessionId, null, job.file, {
          fileKey: filename || job.name,
          total: job.size,
          chunkSize,
          signal,
          lease: true,
          resume: Boolean(options.resume),
          onProgress: (loaded) => {
            job.uploaded = loaded;
            job.progress = job.size ? (loaded / job.size) * 0.96 : 0.5;
            const pct = job.size ? Math.round((loaded / job.size) * 100) : 100;
            job.statusText = `Uploading ${fmtBytes(loaded)} of ${fmtBytes(job.size)} · ${pct}%`;
            scheduleInstallModalUpdate();
            onUploadProgress();
          },
        });
      } else {
        let folderDone = 0;
        for (let index = 0; index < job.entries.length; index += 1) {
          if (job.cancelRequested) throw uploadError("The upload was canceled.", "upload_canceled");
          const entry = job.entries[index];
          const base = folderDone;
          job.statusText = `Uploading file ${index + 1} of ${job.entries.length} · ${fmtBytes(base)} of ${fmtBytes(job.totalBytes)}`;
          scheduleInstallModalUpdate();
          await uploadResumable(job.sessionId, entry.path, entry.file, {
            fileKey: entry.path,
            total: entry.file.size,
            chunkSize,
            signal,
            lease: true,
            resume: Boolean(options.resume),
            onProgress: (loaded) => {
              const overall = base + loaded;
              job.uploaded = overall;
              job.progress = job.totalBytes ? Math.min(0.96, (overall / job.totalBytes) * 0.96) : 0.5;
              job.statusText = `Uploading file ${index + 1} of ${job.entries.length} · ${fmtBytes(overall)} of ${fmtBytes(job.totalBytes)}`;
              scheduleInstallModalUpdate();
              onUploadProgress();
            },
          });
          folderDone = base + entry.file.size;
          job.uploaded = folderDone;
        }
      }
      job.cancellable = false;
      job.controller = null;
      job.status = "analyzing";
      job.progress = 0.97;
      job.statusText = "Reading the app and adding it to the library…";
      recomputeInstallState();
      renderInstallModal();
      onUploadProgress();
      const started = await api("/api/install/commit", { method: "POST", json: { session_id: job.sessionId, background: true } });
      const info = started.job;
      const jobId = info?.id;
      if (!jobId) throw uploadError("MacRunner did not start the install job.", "install_failed");
      job.serverId = jobId;
      job.sessionId = info.session_id || job.sessionId;
      recomputeInstallState();
      onUploadOwnerChange();
      renderInstallModal();
      onUploadProgress();
      await monitorInstallJob(job, jobId, info);
    } catch (error) {
      const canceled = Boolean(job.cancelRequested) || error.code === "upload_canceled" || error.code === "install_canceled" || controller.signal.aborted;
      if (canceled) {
        job.canceled = true;
        job.status = "canceled";
        job.statusText = error.code === "install_canceled" ? "Install canceled" : "Upload canceled";
        job.error = "";
        job.errorCode = "";
        job.progress = 0;
        job.serverId = "";
        job.retryable = false;
        if (job.sessionId) {
          try { await api(`/api/install/upload/${job.sessionId}`, { method: "DELETE" }); } catch { /* ignore cleanup error */ }
          job.sessionId = null;
        }
      } else {
        job.status = "error";
        job.statusText = "Not installed";
        job.error = error.message || "The app could not be installed.";
        job.progress = 0;
        job.errorCode = error.code || "install_failed";
        job.logId = error.logId || job.logId || "";
        const data = error.data || {};
        if (job.errorCode === "pkg_only_dmg") {
          job.guide = { ...data };
          if (!job.guide.session_id && job.sessionId) job.guide.session_id = job.sessionId;
          job.sessionId = job.guide.session_id || job.sessionId || null;
          job.retryable = false;
        } else if (job.serverId) {
          job.sessionId = data.session_id || job.sessionId || null;
          job.retryable = Boolean(job.sessionId);
        } else if (job.sessionId) {
          try { await api(`/api/install/upload/${job.sessionId}`, { method: "DELETE" }); } catch { /* ignore cleanup error */ }
          job.sessionId = null;
          job.retryable = false;
        }
      }
    } finally {
      if (job.controller === controller) job.controller = null;
      job.cancellable = false;
      if (!controller.signal.aborted) {
        try { controller.abort(); } catch { /* ignore */ }
      }
      releaseJobPayload(job);
      recomputeInstallState();
      onUploadOwnerChange();
      renderInstallModal();
    }
  }

  function clearInstallJobs() {
    if (state.install.running) return;
    for (const job of state.install.jobs || []) releaseJobPayload(job);
    state.install.jobs = [];
    recomputeInstallState();
    onUploadOwnerChange();
  }

  function cancelJobUpload(job) {
    if (!job) return false;
    if (job.status === "pending") {
      job.status = "canceled";
      job.statusText = "Canceled";
      job.error = "";
      job.progress = 0;
      job.cancelRequested = true;
      releaseJobPayload(job);
      return true;
    }
    if (job.status !== "uploading" || !job.cancellable) return false;
    job.cancelRequested = true;
    job.statusText = "Canceling…";
    const controller = job.controller;
    if (controller) {
      try { controller.abort(); } catch { /* ignore */ }
    }
    return true;
  }

  function cancelInstallJob(sessionId) {
    if (!sessionId) return false;
    const job = (state.install.jobs || []).find((item) => item && item.sessionId === sessionId && (item.status === "uploading" || item.status === "pending"));
    if (!job) return false;
    const canceled = cancelJobUpload(job);
    if (!canceled) return false;
    recomputeInstallState();
    renderInstallModal();
    return true;
  }

  async function cancelInstallUpload() {
    if (!state.install.running) return;
    let any = false;
    for (const job of state.install.jobs || []) {
      if (cancelJobUpload(job)) any = true;
    }
    if (!any) return;
    recomputeInstallState();
    renderInstallModal();
    toast("Canceling the upload…", "info", 3000);
  }

  async function startInstallJobs(jobs) {
    const list = (jobs || []).filter(Boolean);
    if (!list.length) return;
    if (state.install.running) {
      toast("Another install is still running. Wait for it to finish, then try again.", "warn");
      return;
    }
    if (state.modal?.type !== "install") {
      state.install = freshInstallState();
      openModal(installModalHtml(), { type: "install", dismissible: canHideInstallModal });
    }
    for (const previous of state.install.jobs || []) releaseJobPayload(previous);
    state.install.jobs = list;
    recomputeInstallState();
    renderInstallModal();
    const workerCount = Math.min(MAX_CONCURRENT_INSTALLS, list.length);
    const workers = Array.from({ length: workerCount }, async () => {
      while (true) {
        const job = state.install.jobs.find((item) => item.status === "pending");
        if (!job) return;
        await runInstallJob(job);
        renderInstallModal();
      }
    });
    await Promise.all(workers);
    recomputeInstallState();
    onUploadOwnerChange();
    renderInstallModal();
    loadInstallLogs();
    await refreshOverview({ silent: true });
    refreshAppsAfterInstall();
    loadDoctor({ quiet: true });
  }

  async function retryInstallJob(localJobId) {
    const job = (state.install.jobs || []).find((item) => item.id === localJobId);
    if (!job || !job.serverId || job.status !== "error") return;
    const active = (state.install.jobs || []).filter(isActiveJob).length;
    if (active >= MAX_CONCURRENT_INSTALLS) {
      toast("Two installs are already running. Wait for one to finish, then retry.", "warn", 4000);
      return;
    }
    try {
      const data = await api(`/api/install/jobs/${encodeURIComponent(job.serverId)}/retry`, { method: "POST", json: {} });
      const info = data.job;
      if (!info?.id) throw new Error("MacRunner did not start the retry.");
      job.serverId = info.id;
      job.sessionId = info.session_id || job.sessionId || null;
      job.status = "analyzing";
      job.background = true;
      job.error = "";
      job.errorCode = "";
      job.statusText = info.message || "Retrying the install…";
      job.progress = 0.97;
      job.retryable = false;
      job.canceled = false;
      job.guide = null;
      job.logId = "";
      job.serverProgress = Number(info.progress) || 0.04;
      job.cancelRequested = false;
      recomputeInstallState();
      onUploadOwnerChange();
      renderInstallModal();
      await monitorInstallJob(job, info.id, info);
      loadInstallLogs();
    } catch (error) {
      showError(error, "MacRunner could not retry the install.");
      if (["upload_not_found", "upload_missing", "job_not_retryable", "install_job_not_found"].includes(error.code)) {
        job.retryable = false;
        renderInstallModal();
      }
    }
  }

  function pickResumeFiles(session) {
    return new Promise((resolve) => {
      const input = document.createElement("input");
      input.type = "file";
      input.hidden = true;
      input.dataset.resumeInput = "true";
      if (session.kind === "folder") {
        input.webkitdirectory = true;
        input.setAttribute("webkitdirectory", "");
      } else {
        input.multiple = false;
      }
      const finish = (files) => {
        input.remove();
        resolve(files || []);
      };
      input.addEventListener("change", () => finish(Array.from(input.files || [])));
      input.addEventListener("cancel", () => finish([]));
      document.body.appendChild(input);
      input.click();
    });
  }

  async function resumeUploadSession(session) {
    if (!session || state.install.running) {
      if (state.install.running) toast("Wait for the current install to finish before you resume another upload.", "warn", 4000);
      return { handled: false };
    }
    const files = await pickResumeFiles(session);
    if (!files.length) return { handled: false };
    const sessionId = session.session_id;
    let info;
    try {
      info = await api(`/api/install/upload/${encodeURIComponent(sessionId)}`);
    } catch (error) {
      if (error.code === "upload_not_found") onUploadOwnerChange();
      showError(error, "MacRunner could not read the saved upload.");
      return { handled: false };
    }
    const mismatch = (message) => {
      toast(message, "warn", 6000);
      return { handled: false };
    };
    let job;
    let options;
    if (session.kind === "folder") {
      job = jobFromFolderList(files);
      if (!job) return mismatch("That folder is empty. Choose the same folder again.");
      if (job.rootName !== session.filename) {
        return mismatch(`Choose the folder named ${session.filename} to resume this upload.`);
      }
      const chosen = new Map(job.entries.map((entry) => [entry.path, entry.file]));
      for (const [path, entryInfo] of Object.entries(info.files || {})) {
        const file = chosen.get(path);
        if (!file) return mismatch(`This folder is different from the saved upload. Choose the same folder: ${session.filename}.`);
        const knownTotal = entryInfo?.total;
        if (knownTotal !== null && knownTotal !== undefined && Number.isFinite(Number(knownTotal)) && Number(knownTotal) !== file.size) {
          return mismatch("This folder is different from the saved upload. Choose the same folder, then try again.");
        }
      }
      options = { sessionId, resume: true, chunkSize: info.chunk_size };
    } else {
      if (files.length !== 1) return mismatch("Choose one file to resume this upload.");
      const file = files[0];
      if (file.name !== session.filename) return mismatch(`Choose the same file to resume this upload: ${session.filename}.`);
      const entryInfo = info.files?.[info.filename || session.filename];
      const knownTotal = entryInfo?.total;
      if (knownTotal !== null && knownTotal !== undefined && Number.isFinite(Number(knownTotal)) && Number(knownTotal) !== file.size) {
        return mismatch("This file is different from the saved upload. Choose the same file, then try again.");
      }
      if (entryInfo && Number(entryInfo.uploaded) > file.size) {
        return mismatch("This file is different from the saved upload. Choose the same file, then try again.");
      }
      job = makeFileJob(file);
      job.sessionId = sessionId;
      options = { sessionId, resume: true, filename: info.filename || session.filename, chunkSize: info.chunk_size };
    }
    state.install = freshInstallState();
    state.install.jobs = [job];
    recomputeInstallState();
    if (state.modal?.type !== "install") {
      openModal(installModalHtml(), { type: "install", dismissible: canHideInstallModal });
    } else {
      renderInstallModal();
    }
    await runInstallJob(job, options);
    recomputeInstallState();
    onUploadOwnerChange();
    renderInstallModal();
    loadInstallLogs();
    await refreshOverview({ silent: true });
    refreshAppsAfterInstall();
    loadDoctor({ quiet: true });
    return { handled: true };
  }

  async function syncServerInstallJobs({ includeFinished = false, autoOpen = false } = {}) {
    if (serverSyncInFlight) return;
    serverSyncInFlight = true;
    try {
      const data = await api(includeFinished ? "/api/install/jobs" : "/api/install/jobs?active=true");
      const infos = Array.isArray(data?.jobs) ? data.jobs : [];
      const known = new Set((state.install.jobs || []).map((job) => job.serverId).filter(Boolean));
      let changed = false;
      for (const info of infos) {
        if (!info || !info.id || known.has(info.id)) continue;
        const running = info.status === "running";
        if (!running && !includeFinished) continue;
        const job = jobFromServer(info);
        state.install.jobs.push(job);
        known.add(info.id);
        changed = true;
        if (running) {
          void monitorInstallJob(job, info.id, info);
        } else {
          applyInstallInfo(job, info);
        }
      }
      if (changed) {
        recomputeInstallState();
        onUploadOwnerChange();
        renderInstallModal();
        const showOnBoot = state.install.running
          || (state.install.jobs || []).some((job) => job.retryable || job.errorCode === "install_interrupted");
        if (autoOpen && state.modal?.type !== "install" && showOnBoot) {
          openModal(installModalHtml(), { type: "install", dismissible: canHideInstallModal });
          loadInstallLogs();
        }
      }
    } catch {
      // Keep the current job list when the server is busy.
    } finally {
      serverSyncInFlight = false;
    }
  }

  function handleFileInputChange(event) {
    const input = event.target;
    const jobs = jobsFromFileList(input.files);
    input.value = "";
    if (!jobs.length) return;
    startInstallJobs(jobs);
  }

  function handleFolderInputChange(event) {
    const input = event.target;
    const job = jobFromFolderList(input.files);
    input.value = "";
    if (!job) {
      toast("That folder is empty. Choose an .app folder or a folder that contains one.", "warn");
      return;
    }
    startInstallJobs([job]);
  }

  async function handleDrop(event) {
    event.preventDefault();
    dragDepth = 0;
    const overlay = document.getElementById("drop-overlay");
    if (overlay) overlay.hidden = true;
    if (!event.dataTransfer) return;
    let jobs = [];
    try {
      jobs = await collectDropJobs(event.dataTransfer);
    } catch {
      jobs = jobsFromFileList(event.dataTransfer.files);
    }
    if (!jobs.length) {
      toast("No installable files were found in that drop. Use a DMG, ZIP, or .app folder.", "warn");
      return;
    }
    startInstallJobs(jobs);
  }

  function isFileDrag(event) {
    return Array.from(event.dataTransfer?.types || []).includes("Files");
  }

  function handleDragEnter(event) {
    if (!isFileDrag(event)) return;
    event.preventDefault();
    dragDepth += 1;
    const overlay = document.getElementById("drop-overlay");
    if (overlay) overlay.hidden = false;
  }

  function handleDragOver(event) {
    if (!isFileDrag(event)) return;
    event.preventDefault();
    if (event.dataTransfer) event.dataTransfer.dropEffect = "copy";
  }

  function handleDragLeave(event) {
    if (!isFileDrag(event)) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) {
      const overlay = document.getElementById("drop-overlay");
      if (overlay) overlay.hidden = true;
    }
  }

  return {
    cancelInstallJob,
    cancelInstallUpload,
    clearInstallJobs,
    handleDragEnter,
    handleDragLeave,
    handleDragOver,
    handleDrop,
    handleFileInputChange,
    handleFolderInputChange,
    openInstallModal,
    restoreInstallModal,
    resumeUploadSession,
    retryInstallJob,
    sendPkgToMac,
    syncServerInstallJobs,
  };
}
