/* ---------- Get app from Mac picker ---------- */

export function createMacPickerController({
  state,
  api,
  esc,
  icon,
  fmtDate,
  toast,
  modalShell,
  openModal,
  closeModal,
  isInstallRunning,
  refreshOverview,
  refreshLibraryAfterReturn,
  refreshRuntimeLivePanel,
  loadDoctor,
}) {
  function resetMacApps() {
    state.macApps = { loading: false, loaded: false, apps: [], query: "", selected: "", busy: false, listError: "", returnError: "", returnLogId: "", truncated: false, succeeded: false };
  }

  function openMacAppPicker() {
    if (isInstallRunning()) {
      toast("Wait for the current install to finish, then get the app from the Mac.", "warn");
      return Promise.resolve({ blocked: true, busy: false, succeeded: false });
    }
    resetMacApps();
    return new Promise((resolve) => {
      const m = state.macApps;
      openModal(macAppPickerHtml(), {
        type: "mac-apps",
        dismissible: () => !state.macApps.busy,
        onClose: () => handleMacAppPickerClose(m, resolve),
      });
      loadMacApps();
    });
  }

  function handleMacAppPickerClose(m, resolve) {
    const outcome = { blocked: false, busy: Boolean(m.busy), succeeded: Boolean(m.succeeded) };
    m.busy = false;
    resolve(outcome);
  }

  function macAppFiltered() {
    const query = String(state.macApps.query || "").trim().toLowerCase();
    const apps = state.macApps.apps || [];
    if (!query) return apps;
    const words = query.split(/\s+/).filter(Boolean);
    return apps.filter((app) => {
      const hay = `${app.name || ""} ${app.folder || ""} ${app.path || ""}`.toLowerCase();
      return words.every((word) => hay.includes(word));
    });
  }

  function macAppRowHtml(app) {
    const m = state.macApps;
    const selected = m.selected === app.path;
    const modified = app.modified_at ? `Modified ${fmtDate(app.modified_at)}` : "Modification date unknown";
    const meta = [app.folder || "", modified].filter(Boolean).join(" · ");
    return `<label class="mac-app-row ${selected ? "is-selected" : ""} ${m.busy ? "is-disabled" : ""}">
      <input type="radio" name="mac-app-choice" value="${esc(app.path)}" ${selected ? "checked" : ""} ${m.busy ? "disabled" : ""}>
      <span class="mac-app-row-icon">${icon("folder")}</span>
      <span class="mac-app-row-main"><strong>${esc(app.name || "App")}</strong><span>${esc(meta)}</span></span>
      <span class="mac-app-row-check">${icon("check", "icon-sm")}</span>
    </label>`;
  }

  function macAppListHtml() {
    const m = state.macApps;
    if (m.loading) {
      return `<div class="mac-app-empty"><span class="spinner"></span><span>Looking in /Applications on the Mac…</span></div>`;
    }
    if (m.listError) {
      return `<div class="mac-app-empty is-error" role="alert">${icon("alert")}<strong>Could not list apps on the Mac</strong><span>${esc(m.listError)}</span><button class="btn btn-soft btn-sm" type="button" data-action="refresh-mac-apps">${icon("refresh")}Try again</button></div>`;
    }
    if (!m.loaded) return "";
    const apps = m.apps || [];
    if (!apps.length) {
      return `<div class="mac-app-empty">${icon("info")}<strong>No apps found</strong><span>MacRunner looked in /Applications and ~/Applications on the Mac. Install the app there first, then refresh.</span></div>`;
    }
    const shown = macAppFiltered();
    if (!shown.length) {
      return `<div class="mac-app-empty">${icon("search")}<strong>No matches</strong><span>No app on the Mac matches “${esc(String(m.query || "").trim())}”. Try another name.</span></div>`;
    }
    return shown.map(macAppRowHtml).join("");
  }

  function macAppPickerBodyHtml() {
    const m = state.macApps;
    const disabled = m.busy || m.loading ? "disabled" : "";
    const selectedApp = (m.apps || []).find((item) => item.path === m.selected);
    const busy = m.busy
      ? `<div class="mac-app-busy" role="status" aria-live="polite">
          <div class="mac-app-busy-head"><span class="spinner"></span><strong>Copying ${esc(selectedApp?.name || "the app")} from the Mac…</strong></div>
          <div class="progress is-indeterminate"><span></span></div>
          <p>MacRunner downloads the app folder over SSH and adds it to your library. This can take a few minutes for a large app. Keep MacRunner open.</p>
        </div>`
      : "";
    const logLink = m.returnLogId
      ? `<a class="btn btn-ghost btn-sm" href="/api/install/logs/${encodeURIComponent(m.returnLogId)}/export" download>${icon("download")}Export install log</a>`
      : "";
    const error = m.returnError
      ? `<div class="form-error mac-app-return-error" role="alert">${icon("alert")}<span>${esc(m.returnError)}</span>${logLink}</div>`
      : "";
    const truncated = m.loaded && m.truncated && !m.listError
      ? `<p class="mac-app-note">${icon("info", "icon-sm")}<span>Showing the 300 newest apps. For an older app, run <code>macrunner return-app "/Applications/Name.app"</code> in a terminal.</span></p>`
      : "";
    return `${busy}${error}
      <div class="mac-app-tools">
        <div class="search-box mac-app-search">${icon("search")}<input class="input" id="mac-app-search" type="search" placeholder="Search apps on the Mac" value="${esc(m.query)}" autocomplete="off" aria-label="Search apps on the Mac" ${disabled}></div>
        <button class="btn btn-ghost btn-sm" type="button" data-action="refresh-mac-apps" ${disabled}>${m.loading ? `<span class="spinner"></span>Refreshing…` : `${icon("refresh")}Refresh`}</button>
      </div>
      <div class="mac-app-list" id="mac-app-list" role="radiogroup" aria-label="Apps on the Mac">${macAppListHtml()}</div>
      ${truncated}
      <p class="mac-app-note">${icon("info", "icon-sm")}<span>MacRunner copies the app from the Mac and leaves the original in place. After it is added, press Launch in your library to run it.</span></p>`;
  }

  function macAppPickerFooterHtml() {
    const m = state.macApps;
    const selectedApp = (m.apps || []).find((item) => item.path === m.selected);
    if (m.busy) {
      return `<span class="install-hint" style="margin-right:auto;text-align:left">Copying ${esc(selectedApp?.name || "the app")} from the Mac. This window closes when the app is in your library.</span><button class="btn btn-primary" type="button" disabled><span class="spinner"></span>Copying…</button>`;
    }
    const canReturn = Boolean(m.selected) && m.loaded && !m.loading && !m.listError;
    return `<button class="btn btn-ghost" type="button" data-action="close-modal">Cancel</button><button class="btn btn-primary" type="button" data-action="return-mac-app" id="return-mac-app-btn" ${canReturn ? "" : "disabled"}>${icon("download")}Bring app to library</button>`;
  }

  function macAppPickerHtml() {
    return modalShell({
      title: "Get an app from the Mac",
      subtitle: "Choose an installed app from /Applications or ~/Applications. MacRunner copies it over SSH and adds it to your library.",
      size: "modal-lg",
      body: macAppPickerBodyHtml(),
      footer: macAppPickerFooterHtml(),
    });
  }

  function renderMacAppPicker({ focusSearch = false } = {}) {
    if (state.modal?.type !== "mac-apps") return;
    const body = document.getElementById("modal-body");
    const foot = document.getElementById("modal-foot");
    if (!body || !foot) return;
    const scrollTop = body.scrollTop;
    body.innerHTML = macAppPickerBodyHtml();
    foot.innerHTML = macAppPickerFooterHtml();
    body.scrollTop = scrollTop;
    const closeBtn = document.querySelector("#modal-root .modal-close");
    if (closeBtn) closeBtn.disabled = state.macApps.busy;
    if (focusSearch && !state.macApps.busy) {
      const input = document.getElementById("mac-app-search");
      if (input) input.focus({ preventScroll: true });
    }
  }

  async function loadMacApps({ force = false } = {}) {
    const m = state.macApps;
    if (state.modal?.type !== "mac-apps" || m.busy || m.loading) return;
    if (m.loaded && !force) return;
    m.loading = true;
    m.listError = "";
    m.returnError = "";
    m.returnLogId = "";
    renderMacAppPicker();
    try {
      const data = await api("/api/transfer/mac-apps");
      if (state.modal?.type !== "mac-apps" || state.macApps !== m) return;
      m.apps = Array.isArray(data.apps) ? data.apps.filter((item) => item && item.path && item.name) : [];
      m.truncated = Boolean(data.truncated);
      m.loaded = true;
      if (m.selected && !m.apps.some((item) => item.path === m.selected)) m.selected = "";
      if (!m.selected && m.apps.length === 1) m.selected = m.apps[0].path;
    } catch (error) {
      if (state.modal?.type !== "mac-apps" || state.macApps !== m) return;
      m.loaded = false;
      m.listError = error.message || "MacRunner could not list apps on the Mac.";
    } finally {
      if (state.modal?.type === "mac-apps" && state.macApps === m) {
        m.loading = false;
        renderMacAppPicker({ focusSearch: !m.busy && !m.listError });
      }
    }
  }

  async function returnMacApp() {
    const m = state.macApps;
    if (state.modal?.type !== "mac-apps" || m.busy || m.loading || !m.loaded) return;
    const app = (m.apps || []).find((item) => item.path === m.selected);
    if (!app) {
      toast("Choose an app from the Mac first.", "warn");
      return;
    }
    m.busy = true;
    m.returnError = "";
    m.returnLogId = "";
    renderMacAppPicker();
    try {
      const data = await api("/api/transfer/mac-app", { method: "POST", json: { path: app.path } });
      if (state.macApps !== m) return;
      const added = data?.app || {};
      const name = added.name || app.name || "The app";
      m.busy = false;
      m.succeeded = true;
      closeModal({ force: true });
      toast(`${name} was added to your library.`, "success", 6000);
      for (const warning of data?.warnings || []) toast(warning, "warn", 8000);
      await refreshOverview({ refresh: true, silent: true });
      refreshLibraryAfterReturn();
      if (state.route === "runtime") refreshRuntimeLivePanel(true);
      loadDoctor({ refresh: true, quiet: true });
    } catch (error) {
      if (state.macApps !== m) return;
      m.busy = false;
      m.returnError = error.message || "MacRunner could not bring the app back from the Mac.";
      m.returnLogId = error.logId || error.data?.log_id || "";
      if (state.modal?.type === "mac-apps") renderMacAppPicker();
      toast(m.returnError, "error", 7000);
    }
  }

  function handleInput(target) {
    if (!target || target.id !== "mac-app-search") return false;
    state.macApps.query = target.value;
    if (state.macApps.selected && !macAppFiltered().some((item) => item.path === state.macApps.selected)) {
      state.macApps.selected = "";
    }
    const list = document.getElementById("mac-app-list");
    if (list) list.innerHTML = macAppListHtml();
    const foot = document.getElementById("modal-foot");
    if (foot) foot.innerHTML = macAppPickerFooterHtml();
    return true;
  }

  function handleChange(target) {
    if (!target || target.name !== "mac-app-choice") return false;
    state.macApps.selected = target.value;
    state.macApps.returnError = "";
    state.macApps.returnLogId = "";
    document.querySelector(".mac-app-return-error")?.remove();
    document.querySelectorAll(".mac-app-row").forEach((row) => {
      const radio = row.querySelector('input[name="mac-app-choice"]');
      row.classList.toggle("is-selected", Boolean(radio?.checked));
    });
    const foot = document.getElementById("modal-foot");
    if (foot) foot.innerHTML = macAppPickerFooterHtml();
    return true;
  }

  return {
    handleChange,
    handleInput,
    loadMacApps,
    openMacAppPicker,
    returnMacApp,
  };
}
