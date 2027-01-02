/* ---------- Saved install and launch job history ---------- */

const STATUS_LABELS = {
  install: { done: "Installed", error: "Failed", canceled: "Canceled", running: "Running" },
  launch: { done: "Launched", error: "Failed", canceled: "Canceled", running: "Running" },
};

const STATUS_TONES = {
  done: "is-ok",
  error: "is-warn",
  canceled: "is-off",
  running: "is-live",
};

export function createJobHistoryController({
  state,
  api,
  esc,
  icon,
  findApp,
  fmtDateTime,
  isBusy,
  setBusy,
  toast,
  showError,
  modalShell,
  openModal,
  closeModal,
  replaceCardHtml,
  clearInstallJobs,
  refreshRuntimeLivePanel,
}) {
  let lastSignature = "";
  let requestGeneration = 0;

  function jobTitle(kind, job) {
    if (kind === "install") {
      if (job.app && job.app.name) return String(job.app.name);
      return String(job.name || "Install job");
    }
    const resultApp = job.result && job.result.app;
    const saved = job.app_id ? findApp(job.app_id) : null;
    return String((resultApp && resultApp.name) || (saved && saved.name) || job.app_id || "Launch job");
  }

  function jobDetail(kind, job) {
    const pieces = [];
    if (kind === "install" && job.name && job.name !== jobTitle(kind, job)) pieces.push(String(job.name));
    const when = fmtDateTime(job.finished_at || job.started_at);
    if (when) pieces.push(String(when));
    const error = job.error;
    const message = typeof error === "string" ? error : error && error.message;
    if (message) pieces.push(String(message));
    else if (job.message) pieces.push(String(job.message));
    return pieces.join(" · ");
  }

  function jobRowHtml(kind, job) {
    const status = String(job.status || "");
    const label = (STATUS_LABELS[kind] && STATUS_LABELS[kind][status]) || status || "Unknown";
    const tone = STATUS_TONES[status] || "is-off";
    return `
      <li class="backup-row job-history-row" data-job-id="${esc(String(job.id || ""))}" data-job-kind="${kind}" data-job-status="${esc(status)}">
        <div class="backup-main job-history-main">
          <strong>${esc(jobTitle(kind, job))}</strong>
          <span>${esc(jobDetail(kind, job))}</span>
        </div>
        <span class="status-pill job-history-status ${tone}"><span class="dot"></span>${esc(label)}</span>
      </li>`;
  }

  function sectionHtml(kind, busy) {
    const jobs = state.jobHistory[kind] || [];
    const finished = jobs.filter((job) => job.status !== "running").length;
    const label = kind === "install" ? "install" : "launch";
    const action = kind === "install" ? "clear-install-history" : "clear-launch-history";
    const ariaLabel = kind === "install" ? "Clear install job history" : "Clear launch job history";
    const rows = jobs.length
      ? `<ul class="backup-list job-history-list">${jobs.map((job) => jobRowHtml(kind, job)).join("")}</ul>`
      : `<p class="job-history-empty">No saved ${label} jobs yet.</p>`;
    const title = kind === "install" ? "Install jobs" : "Launch jobs";
    const disabled = busy || finished === 0 ? "disabled" : "";
    const titleText = finished === 0 ? "There are no finished jobs to clear." : `Clear ${finished} finished ${label} job${finished === 1 ? "" : "s"}`;
    return `
      <div class="job-history-section" data-job-history-section="${kind}">
        <div class="job-history-section-head">
          <h3>${title} (${jobs.length})</h3>
          <button class="btn btn-ghost btn-sm" type="button" data-action="${action}" aria-label="${esc(ariaLabel)}" title="${esc(titleText)}" ${disabled}>${icon("trash")}Clear history</button>
        </div>
        ${rows}
      </div>`;
  }

  function jobHistoryCardHtml() {
    const history = state.jobHistory;
    const busy = isBusy("clear-job-history");
    const refreshBusy = Boolean(history.loading);
    const error = history.error
      ? `<p class="job-history-error" role="alert">${icon("alert")}<span>${esc(history.error)}</span></p>`
      : "";
    let body = "";
    if (history.loading && !history.loaded) {
      body = `<p class="job-history-empty"><span class="spinner"></span>Loading saved jobs…</p>`;
    } else if (!history.loaded && error) {
      body = `${error}<div class="job-history-empty"><span>Saved job history could not load.</span><button class="btn btn-soft btn-sm" type="button" data-action="refresh-job-history" ${refreshBusy ? "disabled" : ""}>${icon("refresh")}Try again</button></div>`;
    } else {
      body = `${error}${sectionHtml("install", busy)}${sectionHtml("launch", busy)}`;
    }
    return `
      <section class="card runtime-card" aria-labelledby="job-history-title">
        <div class="backup-card-head">
          <div>
            <h2 id="job-history-title">Saved job history</h2>
            <p>Review recent installs and launches. Clear history removes finished jobs only. Running jobs stay in the list.</p>
          </div>
          <div class="backup-card-actions">
            <button class="btn btn-ghost btn-sm" type="button" data-action="refresh-job-history" ${refreshBusy ? "disabled" : ""}>${refreshBusy ? `<span class="spinner"></span>Refreshing…` : `${icon("refresh")}Refresh`}</button>
          </div>
        </div>
        ${body}
      </section>`;
  }

  function signature() {
    return JSON.stringify({
      install: state.jobHistory.install,
      launch: state.jobHistory.launch,
      loading: state.jobHistory.loading,
      loaded: state.jobHistory.loaded,
      error: state.jobHistory.error,
      busy: isBusy("clear-job-history"),
    });
  }

  function refreshJobHistoryDom(force = false) {
    const host = document.getElementById("runtime-job-history-host");
    if (!host) return;
    const next = signature();
    if (!force && next === lastSignature) return;
    const active = document.activeElement;
    const focusAction = active && host.contains(active) && active.dataset ? String(active.dataset.action || "") : "";
    lastSignature = next;
    replaceCardHtml(host, jobHistoryCardHtml());
    if (!focusAction) return;
    let target = null;
    if (focusAction === "clear-install-history" || focusAction === "clear-launch-history") {
      target = host.querySelector(`[data-action="${focusAction}"]`);
      if (target && target.disabled) target = host.querySelector('[data-action="refresh-job-history"]:not([disabled])');
    } else if (focusAction === "refresh-job-history") {
      target = host.querySelector('[data-action="refresh-job-history"]:not([disabled])');
    }
    if (target) target.focus({ preventScroll: true });
  }

  async function loadJobHistory({ silent = false } = {}) {
    if (state.jobHistory.loading) return;
    const generation = requestGeneration;
    if (!silent) {
      state.jobHistory.loading = true;
      refreshJobHistoryDom(true);
    }
    try {
      const results = await Promise.allSettled([api("/api/install/jobs"), api("/api/launch/jobs")]);
      if (generation !== requestGeneration) return;
      let succeeded = 0;
      let failures = 0;
      if (results[0].status === "fulfilled") {
        state.jobHistory.install = (results[0].value && results[0].value.jobs) || [];
        succeeded += 1;
      } else {
        failures += 1;
      }
      if (results[1].status === "fulfilled") {
        state.jobHistory.launch = (results[1].value && results[1].value.jobs) || [];
        succeeded += 1;
      } else {
        failures += 1;
      }
      if (succeeded > 0) state.jobHistory.loaded = true;
      if (failures === 0) state.jobHistory.error = "";
      else if (failures === 1) state.jobHistory.error = "MacRunner could not load all saved jobs.";
      else state.jobHistory.error = "MacRunner could not load saved job history.";
    } finally {
      if (!silent) state.jobHistory.loading = false;
      refreshJobHistoryDom();
    }
  }

  function openClearJobHistoryDialog(kind) {
    if (kind !== "install" && kind !== "launch") return;
    const jobs = state.jobHistory[kind] || [];
    const finished = jobs.filter((job) => job.status !== "running").length;
    const label = kind === "install" ? "install" : "launch";
    if (!finished) {
      toast(`There are no finished ${label} jobs to clear.`, "info");
      return;
    }
    const running = jobs.length - finished;
    const runningNote = running
      ? ` ${running} running job${running === 1 ? " stays" : " stay"} in the list.`
      : "";
    openModal(
      modalShell({
        title: `Clear saved ${label} jobs?`,
        subtitle: "MacRunner removes finished jobs from this list and from the saved history file.",
        size: "modal-sm",
        body: `
          <p class="confirm-copy">This removes ${finished} finished ${label} job${finished === 1 ? "" : "s"}.${runningNote} Upload sessions and installed apps are not changed.</p>`,
        footer: `
          <button class="btn btn-ghost" type="button" data-action="close-modal">Cancel</button>
          <button class="btn btn-primary" type="button" data-action="confirm-clear-job-history" data-job-kind="${kind}">${icon("trash")}Clear ${label} history</button>`,
      }),
      { type: "job-history-clear", dismissible: true }
    );
  }

  async function confirmClearJobHistory(kind) {
    if ((kind !== "install" && kind !== "launch") || isBusy("clear-job-history")) return;
    const endpoint = kind === "install" ? "/api/install/jobs/clear" : "/api/launch/jobs/clear";
    setBusy("clear-job-history", true);
    closeModal({ force: true });
    refreshJobHistoryDom(true);
    try {
      const data = await api(endpoint, { method: "POST" });
      requestGeneration += 1;
      state.jobHistory[kind] = (data && data.jobs) || [];
      state.jobHistory.loaded = true;
      state.jobHistory.error = "";
      if (kind === "install") clearInstallJobs();
      refreshJobHistoryDom(true);
      const cleared = Number(data && data.cleared) || 0;
      const label = kind === "install" ? "install" : "launch";
      if (cleared) {
        toast(`Cleared ${cleared} finished ${label} job${cleared === 1 ? "" : "s"}.`, "success");
      } else {
        toast((data && data.message) || `There are no finished ${label} jobs to clear.`, "info");
      }
      refreshRuntimeLivePanel?.(true);
    } catch (error) {
      showError(error, "MacRunner could not clear the job history.");
    } finally {
      setBusy("clear-job-history", false);
      refreshJobHistoryDom(true);
    }
  }

  return {
    confirmClearJobHistory,
    loadJobHistory,
    openClearJobHistoryDialog,
    refreshJobHistoryDom,
  };
}
