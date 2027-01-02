/* ---------- App actions and dialogs ---------- */

export function createAppActionsController({
  state,
  api,
  esc,
  icon,
  appIcon,
  appMetaTags,
  findApp,
  compatibility,
  categoryLabel,
  fmtBytes,
  fmtDate,
  isBusy,
  setBusy,
  modalShell,
  openModal,
  closeModal,
  sleep,
  toast,
  showError,
  syncAppCards,
  refreshRuntimeCard,
  refreshRuntimeLivePanel,
  refreshOverview,
  syncLive,
  loadDoctor,
  renderRoute,
}) {
  function openAppDetail(appId) {
    const app = findApp(appId);
    if (!app) return;
    const compat = compatibility(app, state.overview?.runtime);
    const busy = isBusy(`launch:${app.id}`) || isBusy(`quit:${app.id}`) || isBusy(`remove:${app.id}`);
    const category = categoryLabel(app);
    const version = app.version ? `v${app.version}` : "Version not declared";
    const rows = [
      ["Bundle ID", app.bundle_id || "Not declared"],
      ["Version", app.version ? `${app.version}${app.build && app.build !== app.version ? ` · build ${app.build}` : ""}` : "Not declared"],
      ["Minimum macOS", app.min_macos || "Not declared"],
      ["CPU types", (app.architectures || []).join(", ") || "Unknown"],
      ["Size", `${fmtBytes(app.size_bytes)} · ${app.file_count || 0} files`],
      ["Linked libraries", app.dylib_count ? `${app.dylib_count} dylib reference${app.dylib_count === 1 ? "" : "s"}` : "None detected"],
      ["Code signature", app.signed ? "Signature data present" : "No signature detected"],
      ["Source", app.source_type === "dmg" ? `DMG · ${app.source_name || ""}` : app.source_type === "zip" ? `ZIP · ${app.source_name || ""}` : `App folder · ${app.source_name || ""}`],
      ["Added", fmtDate(app.added_at)],
      ["Last launched", app.last_launched_at ? `${fmtDate(app.last_launched_at)} · ${app.run_count || 0} launch${app.run_count === 1 ? "" : "es"}` : "Not launched yet"],
    ];
    const warnings = (app.warnings || []).map((warning) => `<div class="detail-warning">${esc(warning)}</div>`).join("");
    const actionButtons = app.running
      ? `<button class="btn btn-soft" type="button" data-action="quit" data-app-id="${esc(app.id)}" ${busy ? "disabled" : ""}>${icon("stop")}Stop app</button>`
      : `<button class="btn btn-primary" type="button" data-action="launch" data-app-id="${esc(app.id)}" ${busy || compat.blocked ? "disabled" : ""}>${icon("play")}Launch</button>`;
    openModal(
      modalShell({
        title: esc(app.name),
        subtitle: `${esc(version)}${category ? ` · ${esc(category)}` : ""}`,
        body: `
          <div class="detail-hero">
            ${appIcon(app, "app-icon-lg")}
            <div class="detail-hero-copy">
              <h3>${esc(app.name)}</h3>
              <p>${esc(app.bundle_id || app.bundle_name)}</p>
              <div class="app-tags" style="margin-top:9px">${appMetaTags(app)}</div>
            </div>
          </div>
          ${compat.message ? `<div class="detail-warning ${compat.level === "error" ? "is-error" : ""}">${esc(compat.message)}</div>` : ""}
          ${warnings}
          <dl class="meta-list" style="margin-top:0">
            ${rows.map(([label, value]) => `<div class="meta-row"><dt>${esc(label)}</dt><dd>${esc(value)}</dd></div>`).join("")}
          </dl>`,
        footer: `
          <button class="btn btn-ghost btn-icon" type="button" data-action="remove" data-app-id="${esc(app.id)}" aria-label="Remove ${esc(app.name)}" title="Remove from library" ${busy ? "disabled" : ""}>${icon("trash")}</button>
          <span style="flex:1"></span>
          <button class="btn btn-ghost" type="button" data-action="close-modal">Close</button>
          ${actionButtons}`,
      }),
      { type: "detail", dismissible: true, appId: app.id }
    );
  }

  function openRemoveDialog(appId) {
    const app = findApp(appId);
    if (!app) return;
    openModal(
      modalShell({
        title: "Remove this app?",
        size: "modal-sm",
        body: `
          <p class="confirm-copy">MacRunner will remove this app from your library on this PC and delete its copy from the Mac when the Mac is online. The original DMG or ZIP file you downloaded is not touched.</p>
          <div class="confirm-app">${appIcon(app, "app-icon-sm")}<div><strong>${esc(app.name)}</strong><span>${esc(app.bundle_id || app.bundle_name)}</span></div></div>`,
        footer: `
          <button class="btn btn-ghost" type="button" data-action="close-modal">Keep app</button>
          <button class="btn btn-danger" type="button" data-action="confirm-remove" data-app-id="${esc(app.id)}" id="confirm-remove-btn">${icon("trash")}Remove app</button>`,
      }),
      { type: "confirm", dismissible: true, appId: app.id }
    );
  }

  function refreshAfterLibraryChange() {
    if (state.route === "overview" || state.route === "library") {
      renderRoute({ preserveFocus: true });
    }
  }

  function launchPhaseLabel(phase) {
    const labels = {
      starting: "Starting launch",
      starting_vm: "Starting the macOS VM",
      waiting_ssh: "Waiting for macOS SSH",
      checking: "Checking the app",
      packing: "Packing the app",
      copying: "Copying to the Mac",
      installing: "Installing on the Mac",
      launching: "Opening the app",
      done: "Launched",
      canceled: "Launch canceled",
      error: "Launch failed",
    };
    return labels[phase] || "Launching";
  }

  function launchPhaseHint(phase) {
    const hints = {
      starting: "Preparing the launch request.",
      starting_vm: "The macOS VM can take a minute to start.",
      waiting_ssh: "This can take a few minutes after a cold VM start.",
      checking: "Checking whether the Mac already has this app.",
      packing: "Compressing the app for transfer to the Mac.",
      copying: "Preparing the copy to the Mac.",
      installing: "Installing the app inside macOS.",
      launching: "Opening the app on the Mac desktop.",
    };
    return hints[phase] || "Working on the launch.";
  }

  function launchModalTitle(entry) {
    const name = entry?.appName || "the app";
    if (entry?.error) return `Could not launch ${name}`;
    if (entry?.job?.status === "canceled") return `Canceled launching ${name}`;
    if (entry?.job?.status === "done") return `Launched ${name}`;
    return `Launching ${name}`;
  }

  function launchBodyHtml(entry) {
    if (!entry) return "";
    if (entry.error) {
      return `<div class="job-error launch-error" role="alert">${esc(entry.error)}</div>`;
    }
    const job = entry.job || {};
    const phase = job.phase || "starting";
    const total = Math.max(0, Number(job.bytes_total) || 0);
    const done = Math.max(0, Math.min(total || Number.MAX_SAFE_INTEGER, Number(job.bytes_done) || 0));
    const copying = phase === "copying";
    const unknownPhase = ["starting", "starting_vm", "waiting_ssh", "packing"].includes(phase);
    let indeterminate = false;
    let fraction = Math.max(0, Math.min(1, Number(job.progress) || 0));
    if (copying) {
      if (total > 0) fraction = done / total;
      else indeterminate = true;
    } else if (unknownPhase) {
      indeterminate = true;
    } else if (phase === "done") {
      fraction = 1;
    }
    const percent = Math.round(fraction * 100);
    const message = job.message || launchPhaseLabel(phase);
    const detail = copying && total > 0
      ? `${fmtBytes(done)} of ${fmtBytes(total)} copied to the Mac`
      : launchPhaseHint(phase);
    return `
      <div class="launch-progress" role="status" aria-live="polite">
        <div class="launch-progress-head">
          <div class="launch-progress-copy">
            <span class="launch-progress-phase">${esc(launchPhaseLabel(phase))}</span>
            <strong>${esc(message)}</strong>
          </div>
          ${indeterminate ? "" : `<span class="launch-progress-percent">${percent}%</span>`}
        </div>
        <div class="progress ${indeterminate ? "is-indeterminate" : ""}" role="progressbar" aria-label="Launch progress" aria-valuemin="0" aria-valuemax="100" ${indeterminate ? "" : `aria-valuenow="${percent}"`}><span style="width:${indeterminate ? "" : `${percent}%`}"></span></div>
        <div class="launch-progress-detail">${esc(detail)}</div>
      </div>`;
  }

  function launchFooterHtml(entry) {
    if (!entry || entry.error) {
      return `<button class="btn btn-primary" type="button" data-action="close-modal">Close</button>`;
    }
    if (entry.job?.status === "done") {
      return `<button class="btn btn-primary" type="button" data-action="close-modal">Close</button>`;
    }
    const canceling = Boolean(entry.canceling || entry.job?.cancel_requested);
    const cancelButton = `<button class="btn btn-ghost" type="button" data-action="cancel-launch" ${canceling ? "disabled" : ""}>${canceling ? `<span class="spinner"></span>Canceling…` : `${icon("x")}Cancel launch`}</button>`;
    return `${cancelButton}<button class="btn btn-ghost" type="button" data-action="close-modal">Hide</button>`;
  }

  function launchModalHtml(entry) {
    return modalShell({
      title: esc(launchModalTitle(entry)),
      subtitle: "MacRunner starts the VM if needed, waits for SSH, copies the app, then opens it. You can hide this window while it runs.",
      body: `<div id="launch-progress-host">${launchBodyHtml(entry)}</div>`,
      footer: `<div id="launch-foot-host" class="launch-foot-actions">${launchFooterHtml(entry)}</div>`,
    });
  }

  function openLaunchModal() {
    if (!state.launch) return;
    openModal(launchModalHtml(state.launch), {
      type: "launch",
      dismissible: true,
      appId: state.launch.appId,
    });
  }

  function updateLaunchModal() {
    if (!state.launch || state.modal?.type !== "launch") return;
    const title = document.getElementById("modal-title");
    if (title) title.textContent = launchModalTitle(state.launch);
    const body = document.getElementById("launch-progress-host");
    if (body) body.innerHTML = launchBodyHtml(state.launch);
    const foot = document.getElementById("launch-foot-host");
    if (foot) foot.innerHTML = launchFooterHtml(state.launch);
  }

  async function watchLaunchJob(token, appId, appName, jobId, initialJob) {
    const isActive = () => state.launch?.token === token;
    let job = initialJob;
    let pollFailures = 0;
    while (job && job.status === "running") {
      await sleep(300);
      try {
        const data = await api(`/api/launch/jobs/${encodeURIComponent(jobId)}`);
        job = data.job;
        pollFailures = 0;
      } catch (error) {
        pollFailures += 1;
        if (pollFailures >= 4 || error.status === 404) throw error;
        continue;
      }
      if (isActive()) {
        state.launch.job = job;
        state.launch.canceling = Boolean(job?.cancel_requested);
        updateLaunchModal();
      }
    }
    if (job && job.status === "canceled") {
      if (isActive()) {
        if (state.modal?.type === "launch") closeModal({ force: true });
        state.launch = null;
      }
      toast(`Canceled launching ${appName}.`, "info", 4000);
      return "canceled";
    }
    if (!job || job.status !== "done") {
      const failure = job?.error || {};
      const error = new Error(failure.message || "The app could not be launched.");
      error.code = failure.code || "launch_failed";
      throw error;
    }
    const result = job.result || {};
    if (isActive()) {
      if (state.modal?.type === "launch") closeModal({ force: true });
      state.launch = null;
    }
    let message = `Launched ${appName}.`;
    if (result.started_vm && result.installed_now) {
      message = `Started the macOS VM, copied ${appName} to the Mac, and launched it.`;
    } else if (result.started_vm) {
      message = `Started the macOS VM and launched ${appName}.`;
    } else if (result.installed_now) {
      message = `Copied ${appName} to the Mac and launched it.`;
    }
    toast(message, "success", 5000);
    if (result.compatibility?.level === "warn" && result.compatibility.message) toast(result.compatibility.message, "warn", 6000);
    await refreshOverview({ silent: true });
    syncLive();
    window.setTimeout(async () => {
      await refreshOverview({ silent: true });
      syncLive();
    }, 1800);
    return "done";
  }

  async function launchApp(appId) {
    const app = findApp(appId);
    if (!app || isBusy(`launch:${appId}`) || isBusy(`quit:${appId}`)) return;
    if (state.modal?.type === "detail" && state.modal.appId === appId) closeModal({ force: true });
    const token = `${Date.now()}-${Math.random().toString(16).slice(2)}`;
    state.launch = { token, appId, appName: app.name, job: null, error: "", canceling: false };
    setBusy(`launch:${appId}`, true);
    syncAppCards();
    refreshRuntimeCard();
    openLaunchModal();
    const isActive = () => state.launch?.token === token;
    try {
      const started = await api(`/api/apps/${encodeURIComponent(appId)}/launch`, {
        method: "POST",
        json: { background: true },
      });
      const job = started.job;
      const jobId = job?.id;
      if (!jobId) throw new Error("MacRunner did not start the launch job.");
      if (isActive()) {
        state.launch.job = job;
        updateLaunchModal();
      }
      await watchLaunchJob(token, appId, app.name, jobId, job);
    } catch (error) {
      if (isActive()) {
        state.launch.error = error.message || "The app could not be launched.";
        state.launch.canceling = false;
        if (state.modal?.type === "launch") updateLaunchModal();
        else if (!state.modal) openLaunchModal();
      }
      showError(error, "The app could not be launched.");
    } finally {
      setBusy(`launch:${appId}`, false);
      syncAppCards();
      refreshRuntimeCard();
      refreshRuntimeLivePanel(true);
    }
  }

  async function cancelLaunch() {
    const launch = state.launch;
    const jobId = launch?.job?.id;
    if (!launch || !jobId || launch.canceling || launch.job?.status !== "running") return;
    launch.canceling = true;
    updateLaunchModal();
    try {
      const data = await api(`/api/launch/jobs/${encodeURIComponent(jobId)}/cancel`, { method: "POST", json: {} });
      if (data?.job && state.launch === launch) launch.job = data.job;
      if (data?.canceled === false) {
        if (state.launch === launch) launch.canceling = false;
        if (state.modal?.type === "launch") updateLaunchModal();
        toast(data?.message || "This launch is not running.", "warn", 3500);
        return;
      }
      if (state.modal?.type === "launch") updateLaunchModal();
    } catch (error) {
      if (state.launch === launch) launch.canceling = false;
      if (state.modal?.type === "launch") updateLaunchModal();
      showError(error, "MacRunner could not cancel the launch.");
    }
  }

  async function resumeActiveLaunch() {
    if (state.launch) return;
    try {
      const data = await api("/api/launch/jobs");
      const jobs = Array.isArray(data?.jobs) ? data.jobs : [];
      const running = jobs.find((item) => item && item.status === "running");
      const interrupted = jobs.find(
        (item) => item && item.status === "error" && item.error?.code === "launch_interrupted"
      );
      const job = running || interrupted;
      if (!job || state.launch) return;
      const app = findApp(job.app_id);
      const appName = app?.name || job.app_id || "the app";
      const token = `${Date.now()}-${Math.random().toString(16).slice(2)}`;
      if (!running) {
        state.launch = {
          token,
          appId: job.app_id,
          appName,
          job,
          error: job.error?.message || "MacRunner restarted while this launch was running. Try again.",
          canceling: false,
        };
        openLaunchModal();
        return;
      }
      state.launch = { token, appId: job.app_id, appName, job, error: "", canceling: Boolean(job.cancel_requested) };
      setBusy(`launch:${job.app_id}`, true);
      syncAppCards();
      refreshRuntimeCard();
      openLaunchModal();
      try {
        await watchLaunchJob(token, job.app_id, appName, job.id, job);
      } catch (error) {
        if (state.launch?.token === token) {
          state.launch.error = error.message || "The app could not be launched.";
          state.launch.canceling = false;
          if (state.modal?.type === "launch") updateLaunchModal();
          else if (!state.modal) openLaunchModal();
        }
        showError(error, "The app could not be launched.");
      } finally {
        setBusy(`launch:${job.app_id}`, false);
        syncAppCards();
        refreshRuntimeCard();
        refreshRuntimeLivePanel(true);
      }
    } catch {
      // Keep the page quiet when the launch list is unavailable.
    }
  }

  async function quitApp(appId) {
    const app = findApp(appId);
    if (!app || isBusy(`quit:${appId}`) || isBusy(`launch:${appId}`)) return;
    if (state.modal?.type === "detail" && state.modal.appId === appId) closeModal({ force: true });
    setBusy(`quit:${appId}`, true);
    syncAppCards();
    try {
      await api(`/api/apps/${encodeURIComponent(appId)}/quit`, { method: "POST" });
      toast(`Quit request sent for ${app.name}.`, "success", 3500);
      await refreshOverview({ silent: true });
      syncLive();
    } catch (error) {
      showError(error, "The app could not be stopped.");
    } finally {
      setBusy(`quit:${appId}`, false);
      syncAppCards();
      refreshRuntimeCard();
      refreshRuntimeLivePanel(true);
    }
  }

  async function confirmRemoveApp(appId) {
    const app = findApp(appId);
    if (!app || isBusy(`remove:${appId}`)) return;
    setBusy(`remove:${appId}`, true);
    const button = document.getElementById("confirm-remove-btn");
    if (button) {
      button.disabled = true;
      button.innerHTML = `<span class="spinner"></span>Removing…`;
    }
    syncAppCards();
    try {
      const data = await api(`/api/apps/${encodeURIComponent(appId)}`, { method: "DELETE" });
      setBusy(`remove:${appId}`, false);
      closeModal({ force: true });
      let message = `Removed ${app.name} from this PC.`;
      if (data.remote_removed) message += " The Mac copy was removed too.";
      toast(message, "success");
      if (data.warning) toast(data.warning, "warn", 7000);
      await refreshOverview({ refresh: true, silent: true });
      refreshAfterLibraryChange();
      syncLive();
      loadDoctor({ quiet: true });
    } catch (error) {
      setBusy(`remove:${appId}`, false);
      showError(error, "The app could not be removed.");
      if (button) {
        button.disabled = false;
        button.innerHTML = `${icon("trash")}Remove app`;
      }
      syncAppCards();
    }
  }

  return {
    cancelLaunch,
    confirmRemoveApp,
    launchApp,
    openAppDetail,
    openRemoveDialog,
    quitApp,
    resumeActiveLaunch,
  };
}
