/* ---------- Readiness checks and Overview readiness summary ---------- */

export function createReadinessController({
  state,
  api,
  icon,
  esc,
  fmtDateTime,
  toast,
  showError,
  copyText,
  refreshOverview,
  loadBundlePreview,
}) {
  const preflight = {
    result: null,
    history: [],
    allAppsHistory: [],
    allAppsSelected: -1,
    apps: [],
    appId: "",
    loading: false,
    running: false,
    pendingAllAppsReport: false,
    error: "",
  };
  let overviewRecheckBusy = false;

  function preflightFailureListHtml(appSummary, busy = false) {
    const failures = Array.isArray(appSummary?.failures) ? appSummary.failures : [];
    if (!failures.length) return "";
    const rows = failures.map((item) => {
      const name = item?.name || item?.id || "App";
      const reason = item?.reason || (Array.isArray(item?.reasons) ? item.reasons.join(" ") : "");
      return `<li class="preflight-failure-row"><strong>${esc(name)}</strong>${reason ? `: ${esc(reason)}` : ""}</li>`;
    }).join("");
    return `
      <div class="preflight-failures" aria-label="Apps that failed">
        <div class="preflight-failures-head">
          <strong>Failed apps</strong>
          <button class="btn btn-ghost btn-sm" type="button" data-action="recheck-preflight-failed" ${busy ? "disabled" : ""}>${icon("refresh")}Recheck failed apps</button>
        </div>
        <ul>${rows}</ul>
      </div>`;
  }

  function preflightResultHtml() {
    const result = preflight.result;
    if (!result) {
      return `<p class="backup-note">${icon("info", "icon-sm")}<span>Run a check before an install starts. MacRunner tests the host, SSH login, macOS, disk space, CPU type, and the Applications folder.</span></p>`;
    }
    const checks = Array.isArray(result.checks) ? result.checks : [];
    let items = "";
    if (checks.length) {
      items = checks.map((check, index) => {
        const ok = check.status ? check.status === "pass" : Boolean(check.ok);
        const label = check.label || check.id || `Check ${index + 1}`;
        const message = check.message || "";
        return `<li class="preflight-line ${ok ? "is-pass" : "is-fail"}" data-status="${ok ? "pass" : "fail"}"><span class="preflight-badge">${ok ? "PASS" : "FAIL"}</span> <span>${esc(label)}${message ? `: ${esc(message)}` : ""}</span></li>`;
      }).join("");
    } else {
      const lines = Array.isArray(result.lines) ? result.lines : [];
      items = lines.map((line) => {
        const text = String(line || "");
        const ok = text.startsWith("PASS");
        const rest = text.replace(/^(PASS|FAIL)\s*:?\s*/, "");
        return `<li class="preflight-line ${ok ? "is-pass" : "is-fail"}" data-status="${ok ? "pass" : "fail"}"><span class="preflight-badge">${ok ? "PASS" : "FAIL"}</span> <span>${esc(rest)}</span></li>`;
      }).join("");
    }
    const appSummary = result.app_summary && typeof result.app_summary === "object" ? result.app_summary : null;
    const appTotals = appSummary
      ? `All apps: ${Number(appSummary.total || 0)} checked · ${Number(appSummary.passed || 0)} passed · ${Number(appSummary.failed || 0)} failed`
      : "";
    return `
      <div class="preflight-result ${result.ok ? "is-ok" : "is-error"}">
        <div class="preflight-summary">
          <div class="preflight-summary-main">
            <strong>${result.ok ? "Ready: all checks passed." : "Not ready: one or more checks failed."}</strong>
            ${appSummary ? `<span class="preflight-app-total" data-app-total="${Number(appSummary.total || 0)}" data-app-passed="${Number(appSummary.passed || 0)}" data-app-failed="${Number(appSummary.failed || 0)}">${esc(appTotals)}</span>` : ""}
          </div>
          <span>${esc(fmtDateTime(result.generated_at))}</span>
        </div>
        <ul class="preflight-lines">${items}</ul>
        ${preflightFailureListHtml(appSummary, Boolean(preflight.running || preflight.loading))}
      </div>`;
  }

  function preflightSelectedApp() {
    if (!preflight.appId) return null;
    return (preflight.apps || []).find((app) => app.id === preflight.appId) || null;
  }

  function preflightTargetText(result) {
    const target = result?.target && typeof result.target === "object" ? result.target : {};
    const parts = [];
    const mode = String(target.mode || "").trim();
    if (mode) parts.push(mode);
    const user = String(target.user || "").trim();
    const host = String(target.host || "").trim();
    let endpoint = user && host ? `${user}@${host}` : host;
    if (endpoint && target.port) endpoint += `:${target.port}`;
    if (endpoint) parts.push(endpoint);
    return parts.join(" ") || "Not set";
  }

  function preflightAppText(result) {
    if (result?.all_apps) return "All apps";
    const record = result?.app && typeof result.app === "object" ? result.app : null;
    return record ? String(record.name || record.id || "All apps") : "All apps";
  }

  function preflightResultKey(result) {
    if (!result || typeof result !== "object") return "";
    return [
      result.generated_at || "",
      result.all_apps ? "all" : preflightAppText(result),
      Number(result.summary?.passed || 0),
      Number(result.summary?.failed || 0),
      Number(result.app_summary?.total || 0),
      Number(result.app_summary?.passed || 0),
      Number(result.app_summary?.failed || 0),
    ].join("|");
  }

  function preflightAllAppsHistoryHtml() {
    const history = Array.isArray(preflight.allAppsHistory) ? preflight.allAppsHistory.slice(0, 3) : [];
    if (!history.length) return "";
    const selectedIndex = Number.isInteger(preflight.allAppsSelected) ? preflight.allAppsSelected : -1;
    const rows = history.map((result, index) => {
      const summary = result?.app_summary && typeof result.app_summary === "object" ? result.app_summary : {};
      const checked = Number(summary.total || 0);
      const passed = Number(summary.passed || 0);
      const failed = Number(summary.failed || 0);
      const when = fmtDateTime(result?.generated_at);
      const active = index === selectedIndex;
      const recheck = Boolean(result?.recheck_failed);
      const kind = recheck ? "Recheck" : "All apps report";
      return `
        <li class="preflight-allapps-row">
          <button class="preflight-allapps-item${active ? " is-selected" : ""}" type="button" data-action="open-preflight-allapps" data-index="${index}" ${active ? 'aria-current="true"' : ""} aria-label="Open ${kind} from ${esc(when)}: ${checked} checked, ${passed} passed, ${failed} failed">
            <time class="preflight-allapps-time" datetime="${esc(result?.generated_at || "")}">${esc(when)}</time>${recheck ? '<span class="preflight-allapps-tag">Recheck</span>' : ""}
            <span class="preflight-allapps-counts"><span class="preflight-allapps-checked" data-checked="${checked}">${checked} checked</span><span aria-hidden="true"> · </span><span class="preflight-allapps-passed" data-passed="${passed}">${passed} passed</span><span aria-hidden="true"> · </span><span class="preflight-allapps-failed${failed ? " is-error" : ""}" data-failed="${failed}">${failed} failed</span></span>
          </button>
        </li>`;
    }).join("");
    return `
      <div class="preflight-allapps-history" aria-label="Recent All apps runs">
        <div class="preflight-allapps-head">
          <strong>All apps history</strong>
          <span>Last 3 · newest first</span>
        </div>
        <ul class="preflight-allapps-list">${rows}</ul>
      </div>`;
  }

  function preflightHistoryHtml() {
    const history = Array.isArray(preflight.history) ? preflight.history : [];
    if (!history.length) return "";
    const rows = history.map((result, index) => {
      const summary = result?.summary && typeof result.summary === "object" ? result.summary : {};
      const passed = Number(summary.passed || 0);
      const failed = Number(summary.failed || 0);
      const target = preflightAppText(result);
      const meta = preflightTargetText(result);
      const when = fmtDateTime(result?.generated_at);
      const count = failed ? `${passed} passed, ${failed} failed` : `${passed} passed`;
      return `
        <li class="preflight-history-row" data-history-index="${index}">
          <div class="preflight-history-main">
            <strong class="preflight-history-target">${esc(target)}</strong>
            <span><time class="preflight-history-date" datetime="${esc(result?.generated_at || "")}">${esc(when)}</time> · ${esc(meta)}</span>
          </div>
          <span class="preflight-history-count ${failed ? "is-error" : "is-ok"}" data-passed="${passed}" data-failed="${failed}">${esc(count)}</span>
          <button class="btn btn-ghost btn-sm" type="button" data-action="copy-preflight-history" data-index="${index}" aria-label="Copy readiness report for ${esc(target)} from ${esc(when)}">${icon("copy")}Copy</button>
        </li>`;
    }).join("");
    return `
      <div class="preflight-history" aria-label="Recent readiness reports">
        <div class="preflight-history-head">
          <strong>Recent reports</strong>
          <span>${history.length} of 5 · newest first</span>
        </div>
        <ul class="preflight-history-list">${rows}</ul>
      </div>`;
  }

  function preflightCardHtml() {
    const busy = preflight.running || preflight.loading;
    const apps = Array.isArray(preflight.apps) ? preflight.apps : [];
    const selected = preflightSelectedApp();
    const options = apps.map((app) => `<option value="${esc(app.id)}" ${app.id === preflight.appId ? "selected" : ""}>${esc(app.name || app.id)}</option>`).join("");
    return `
      <section class="form-card backup-card" id="preflight-card" aria-labelledby="readiness-title">
        <div class="backup-card-head">
          <div>
            <h2 id="readiness-title">Readiness</h2>
            <p>Run the Mac connection checks as <code>macrunner preflight</code>. Pick one app to check its limits, or check all apps with one Mac target. Each app gets one PASS or FAIL line, and failures are listed with the reason.</p>
          </div>
          <div class="backup-card-actions">
            <button class="btn btn-ghost btn-sm" type="button" data-action="copy-preflight-report" ${!preflight.result ? "disabled" : ""}>${icon("copy")}Copy report</button>
            <button class="btn btn-primary btn-sm" type="button" data-action="run-preflight" ${busy ? "disabled" : ""}>${preflight.running ? `<span class="spinner"></span>Checking…` : `${icon("plug")}${selected ? "Check app" : "Check all apps"}`}</button>
          </div>
        </div>
        <div class="preflight-target-row">
          <label for="preflight-app">Check for</label>
          <select class="input preflight-app-select" id="preflight-app" aria-label="App to check" ${busy ? "disabled" : ""}>
            <option value="" ${preflight.appId ? "" : "selected"}>All apps</option>
            ${options}
          </select>
        </div>
        ${preflight.error ? `<div class="form-error" role="alert">${icon("alert")}<span>${esc(preflight.error)}</span></div>` : ""}
        ${preflightResultHtml()}
        ${preflightAllAppsHistoryHtml()}
        ${preflightHistoryHtml()}
        <p class="hint">Use <strong>Copy report</strong>, or <strong>Copy</strong> on a recent report, to copy plain Markdown text for <code>docs/VERIFICATION.md</code>. MacRunner keeps the last three All apps runs in <code>all_apps_history.json</code> and the last five reports in <code>preflight_history.json</code>. The latest report, <code>preflight_history.json</code>, <code>all_apps_history.json</code> (with run labels), <code>all_apps_comparison.json</code>, and <code>clipboard_status.json</code> are saved in the support bundle.</p>
      </section>`;
  }

  async function copyReadinessReport(result) {
    const report = typeof result?.report === "string" ? result.report : "";
    if (!report.trim()) {
      toast("Run a readiness check again to create the report.", "warn");
      return;
    }
    const ok = await copyText(report.endsWith("\n") ? report : `${report}\n`);
    toast(ok ? "Readiness report copied. Paste it into docs/VERIFICATION.md." : "Copy failed. Run the check again and use Copy report, or open preflight.json.", ok ? "success" : "warn", 5000);
  }

  async function copyPreflightReport() {
    const result = preflight.result;
    if (!result) {
      toast("Run a readiness check first.", "warn");
      return;
    }
    await copyReadinessReport(result);
  }

  async function copyPreflightHistory(index) {
    const item = Array.isArray(preflight.history) ? preflight.history[index] : null;
    if (!item) {
      toast("That readiness report is no longer in the list.", "warn");
      return;
    }
    await copyReadinessReport(item);
  }

  function openPreflightHistoryResult(item, allAppsIndex = -1) {
    if (!item) {
      toast("That readiness report is no longer in the list.", "warn");
      return;
    }
    preflight.result = item;
    preflight.error = "";
    preflight.allAppsSelected = item.all_apps && Number.isInteger(allAppsIndex) ? allAppsIndex : -1;
    if (item.all_apps) preflight.appId = "";
    else if (item.app?.id && (preflight.apps || []).some((app) => app.id === item.app.id)) {
      preflight.appId = item.app.id;
    }
    refreshPreflightDom(true);
    toast(`Opened readiness report from ${fmtDateTime(item.generated_at)}.`, "info", 3500);
  }

  function openPreflightAllAppsHistory(index) {
    const item = Array.isArray(preflight.allAppsHistory) ? preflight.allAppsHistory[index] : null;
    openPreflightHistoryResult(item, index);
  }

  function applyPreflightMeta(data) {
    if (Array.isArray(data?.history)) preflight.history = data.history;
    else if (data?.result) preflight.history = [data.result];
    if (Array.isArray(data?.all_apps_history)) preflight.allAppsHistory = data.all_apps_history.slice(0, 3);
    else if (Array.isArray(data?.history)) preflight.allAppsHistory = data.history.filter((item) => item?.all_apps).slice(0, 3);
    else if (data?.result?.all_apps) preflight.allAppsHistory = [data.result];
    if (Array.isArray(data?.apps)) preflight.apps = data.apps;
    if (preflight.appId && !(preflight.apps || []).some((app) => app.id === preflight.appId)) {
      preflight.appId = "";
    }
  }

  function refreshPreflightDom(force = false) {
    const host = document.getElementById("runtime-preflight-host");
    if (!host) return;
    const sig = JSON.stringify([
      preflight.result, preflight.history, preflight.allAppsHistory, preflight.allAppsSelected, preflight.apps, preflight.appId,
      preflight.running, preflight.error,
      !preflight.result ? preflight.loading : false,
    ]);
    if (!force && host.dataset.sig === sig) return;
    host.dataset.sig = sig;
    host.innerHTML = preflightCardHtml();
  }

  async function loadPreflight({ silent = false } = {}) {
    if (preflight.loading) return;
    preflight.loading = true;
    const openLatestAllApps = Boolean(preflight.pendingAllAppsReport);
    preflight.pendingAllAppsReport = false;
    try {
      const data = await api("/api/runtime/preflight");
      applyPreflightMeta(data);
      if (!preflight.running) {
        const latestAllApps = (preflight.allAppsHistory || [])[0] || null;
        preflight.result = openLatestAllApps && latestAllApps ? latestAllApps : (data.result || null);
        const result = preflight.result;
        if (result?.all_apps) {
          const index = (preflight.allAppsHistory || []).findIndex(
            (item) => preflightResultKey(item) === preflightResultKey(result),
          );
          preflight.allAppsSelected = index >= 0 ? index : 0;
        } else {
          preflight.allAppsSelected = -1;
        }
        if (openLatestAllApps && latestAllApps) preflight.appId = "";
      }
      preflight.error = "";
    } catch (error) {
      if (!silent) preflight.error = error.message || "Could not load the last Mac connection check.";
      if (!silent) showError(error, "Could not load the last Mac connection check.");
    } finally {
      preflight.loading = false;
      refreshPreflightDom();
    }
  }

  async function submitPreflight(payload, { label = "", recheck = false } = {}) {
    if (preflight.running) return false;
    preflight.running = true;
    preflight.error = "";
    refreshPreflightDom(true);
    const failureMessage = recheck
      ? "MacRunner could not recheck the failed apps."
      : "MacRunner could not check the Mac connection.";
    try {
      const data = await api("/api/runtime/preflight", { method: "POST", json: payload });
      preflight.result = data.result || null;
      applyPreflightMeta(data);
      preflight.allAppsSelected = preflight.result?.all_apps ? 0 : -1;
      if (preflight.result?.all_apps) preflight.appId = "";
      const ok = Boolean(preflight.result?.ok);
      if (recheck) {
        toast(ok ? "Rechecked failed apps. All passed." : "Rechecked failed apps. Some still fail.", ok ? "success" : "warn", 4500);
      } else {
        toast(ok ? `Readiness check passed${label}.` : `Readiness check found a problem${label}.`, ok ? "success" : "warn", 4500);
      }
      await refreshOverview({ silent: true });
      loadBundlePreview({ silent: true });
      return true;
    } catch (error) {
      preflight.error = error.message || failureMessage;
      showError(error, failureMessage);
      return false;
    } finally {
      preflight.running = false;
      refreshPreflightDom(true);
    }
  }

  function preflightFailedIds(result) {
    const failures = result?.app_summary?.failures;
    return (Array.isArray(failures) ? failures : [])
      .map((item) => String(item?.id || "").trim())
      .filter(Boolean);
  }

  async function recheckFailedFromResult(result) {
    const ids = preflightFailedIds(result);
    if (!ids.length) {
      toast("There are no failed apps to recheck.", "warn");
      return false;
    }
    return submitPreflight({ all_apps: true, app_ids: ids }, { recheck: true });
  }

  async function runPreflight() {
    if (preflight.running) return;
    const app = preflightSelectedApp();
    const payload = app ? { app_id: app.id } : { all_apps: true };
    await submitPreflight(payload, { label: app ? ` for ${app.name}` : " for all apps" });
  }

  async function recheckFailedApps() {
    if (preflight.running || preflight.loading) return;
    await recheckFailedFromResult(preflight.result);
  }

  function selectApp(value) {
    preflight.appId = value || "";
    refreshPreflightDom(true);
  }

  function overviewComparisonHtml(comparison) {
    if (!comparison || typeof comparison !== "object") return "";
    if (!comparison.has_previous) {
      return `
        <div class="overview-allapps-compare" data-compare="first-run">
          <p class="overview-allapps-compare-note">First All apps run. Run it again to compare changes.</p>
        </div>`;
    }
    const newFailures = Array.isArray(comparison.new_failures) ? comparison.new_failures : [];
    const fixed = Array.isArray(comparison.fixed) ? comparison.fixed : [];
    if (!newFailures.length && !fixed.length) {
      return `
        <div class="overview-allapps-compare" data-compare="none">
          <p class="overview-allapps-compare-note">No changes since the previous All apps run.</p>
        </div>`;
    }
    const rows = [];
    for (const item of newFailures) {
      const name = String(item?.name || item?.id || "App");
      const reason = String(item?.reason || "").trim();
      rows.push(`<li class="overview-allapps-change is-new-failure" data-change="new-failure">${icon("alert")}<span>New failure: ${esc(name)}${reason ? `: ${esc(reason)}` : ""}</span></li>`);
    }
    for (const item of fixed) {
      rows.push(`<li class="overview-allapps-change is-fixed" data-change="fixed">${icon("check")}<span>Fixed: ${esc(String(item?.name || item?.id || "App"))}</span></li>`);
    }
    return `
      <div class="overview-allapps-compare" data-compare="changes">
        <ul class="overview-allapps-changes" aria-label="Changes since the previous All apps run">${rows.join("")}</ul>
      </div>`;
  }

  function overviewPreflightSummaryHtml() {
    const latest = state.overview?.preflight?.latest_all_apps;
    const busy = Boolean(overviewRecheckBusy || preflight.running || preflight.loading);
    if (!latest || typeof latest !== "object") {
      return `
        <div class="overview-allapps-card is-empty" id="overview-preflight-summary-card">
          <div class="overview-allapps-main">
            <strong>All apps readiness</strong>
            <span class="overview-allapps-empty">No All apps run yet. Check the Mac to see which apps fit.</span>
          </div>
          <div class="overview-allapps-actions">
            <a class="text-link" href="#/runtime">Run a readiness check ${icon("arrow")}</a>
          </div>
        </div>`;
    }
    const appSummary = latest.app_summary && typeof latest.app_summary === "object" ? latest.app_summary : {};
    const checked = Number(appSummary.total || 0);
    const passed = Number(appSummary.passed || 0);
    const failed = Number(appSummary.failed || 0);
    const when = fmtDateTime(latest.generated_at);
    const recheck = Boolean(latest.recheck_failed);
    const comparison = state.overview?.preflight?.comparison;
    return `
      <div class="overview-allapps-card ${failed ? "is-error" : "is-ok"}" id="overview-preflight-summary-card" data-checked="${checked}" data-passed="${passed}" data-failed="${failed}">
        <div class="overview-allapps-main">
          <strong>Latest All apps readiness${recheck ? ' <span class="preflight-allapps-tag">Recheck</span>' : ""}</strong>
          <span class="overview-allapps-meta"><time class="overview-allapps-time" datetime="${esc(latest.generated_at || "")}">${esc(when)}</time><span aria-hidden="true"> · </span><span class="overview-allapps-checked" data-checked="${checked}">${checked} checked</span><span aria-hidden="true"> · </span><span class="overview-allapps-passed" data-passed="${passed}">${passed} passed</span><span aria-hidden="true"> · </span><span class="overview-allapps-failed${failed ? " is-error" : ""}" data-failed="${failed}">${failed} failed</span></span>
        </div>
        <div class="overview-allapps-actions">
          ${failed > 0 ? `<button class="btn btn-ghost btn-sm" type="button" data-action="recheck-overview-failed" ${busy ? "disabled" : ""}>${busy ? `<span class="spinner"></span>Rechecking…` : `${icon("refresh")}Recheck failed apps`}</button>` : ""}
          <a class="text-link overview-allapps-link" href="#/runtime" data-action="open-overview-preflight-report">Open full report ${icon("arrow")}</a>
        </div>
        ${overviewComparisonHtml(comparison)}
      </div>`;
  }

  function refreshOverviewPreflightSummary(force = false) {
    updateSidebarBadge();
    const host = document.getElementById("overview-preflight-summary");
    if (!host) return;
    const html = overviewPreflightSummaryHtml();
    if (!force && host.dataset.sig === html) return;
    host.dataset.sig = html;
    host.innerHTML = html;
  }

  async function recheckFailedFromOverview() {
    if (overviewRecheckBusy || preflight.running || preflight.loading) return;
    const latest = state.overview?.preflight?.latest_all_apps;
    const ids = preflightFailedIds(latest);
    if (!ids.length) {
      toast("There are no failed apps to recheck.", "warn");
      return;
    }
    overviewRecheckBusy = true;
    const startedOnOverview = state.route === "overview";
    refreshOverviewPreflightSummary();
    try {
      const done = await recheckFailedFromResult(latest);
      if (done && startedOnOverview && state.route === "overview") {
        window.location.hash = "#/runtime";
      }
    } finally {
      overviewRecheckBusy = false;
      refreshOverviewPreflightSummary();
    }
  }

  function openOverviewPreflightReport() {
    preflight.pendingAllAppsReport = true;
    if (window.location.hash === "#/runtime") {
      loadPreflight({ silent: true });
    } else {
      window.location.hash = "#/runtime";
    }
  }

  function latestFailedCount() {
    const summary = state.overview?.preflight?.latest_all_apps?.app_summary;
    if (!summary || typeof summary !== "object") return 0;
    const failed = Number(summary.failed || 0);
    return Number.isFinite(failed) && failed > 0 ? Math.floor(failed) : 0;
  }

  function updateSidebarBadge() {
    const badge = document.getElementById("nav-readiness-badge");
    if (!badge) return;
    const failed = latestFailedCount();
    badge.hidden = failed === 0;
    badge.textContent = failed ? String(failed) : "";
    const label = failed > 0
      ? (failed === 1 ? "1 failed app in the latest All apps run" : `${failed} failed apps in the latest All apps run`)
      : "";
    badge.title = label;
    if (label) badge.setAttribute("aria-label", label);
    else badge.removeAttribute("aria-label");
  }

  return {
    cardHtml: preflightCardHtml,
    refreshPreflightDom,
    loadPreflight,
    submitPreflight,
    runPreflight,
    recheckFailedApps,
    recheckFailedFromOverview,
    openOverviewPreflightReport,
    copyPreflightReport,
    copyPreflightHistory,
    openPreflightAllAppsHistory,
    applyPreflightMeta,
    selectApp,
    overviewSummaryHtml: overviewPreflightSummaryHtml,
    refreshOverviewSummary: refreshOverviewPreflightSummary,
    updateSidebarBadge,
  };
}
