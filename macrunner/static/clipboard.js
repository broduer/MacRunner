/* ---------- Display clipboard panel ---------- */

const MAX_CLIPBOARD_CHARS = 64000;
const CLIPBOARD_REFRESH_MS = 3000;
const CLIPBOARD_STALE_MS = 9000;
const HISTORY_LIMIT = 10;
const HISTORY_STORAGE_KEY = "macrunner.clipboardHistoryEnabled";
const OPEN_SHORTCUT_KEY = "x";

function loadHistoryPreference() {
  try {
    return window.localStorage.getItem(HISTORY_STORAGE_KEY) === "1";
  } catch {
    return false;
  }
}

function saveHistoryPreference(enabled) {
  try {
    window.localStorage.setItem(HISTORY_STORAGE_KEY, enabled ? "1" : "0");
  } catch {
    // The choice still applies to this page when storage is not available.
  }
}

export function createClipboardController({ api, icon, toast, showError, getConnection, hasModal }) {
  const clipboard = {
    open: false,
    busy: "",
    status: "",
    tone: "",
    displayText: null,
    refreshedText: null,
    refresh: { lastSuccessAt: 0, lastError: "" },
    paused: false,
    historyEnabled: loadHistoryPreference(),
    history: [],
    historySelected: -1,
  };
  let refreshTimer = 0;
  let refreshStatusTimer = 0;
  let refreshGeneration = 0;
  let readSequence = 0;
  let panelGeneration = 0;
  let lastStatusKey = "";
  let statusPost = Promise.resolve();

  function hasUnpairedSurrogate(text) {
    for (let index = 0; index < text.length; index += 1) {
      const code = text.charCodeAt(index);
      if (code >= 0xd800 && code <= 0xdbff) {
        const next = text.charCodeAt(index + 1);
        if (!(next >= 0xdc00 && next <= 0xdfff)) return true;
        index += 1;
      } else if (code >= 0xdc00 && code <= 0xdfff) {
        return true;
      }
    }
    return false;
  }

  function incomingProblem(text) {
    if (typeof text !== "string") return "The clipboard text is not valid.";
    if (text.includes("\u0000")) return "The clipboard text has a null character. Remove it and try again.";
    if ([...text].length > MAX_CLIPBOARD_CHARS) return "The clipboard text is too long. Use 64,000 characters or fewer.";
    if (hasUnpairedSurrogate(text)) return "The clipboard text has invalid characters. Remove them and try again.";
    return "";
  }

  function cachedClipboard() {
    if (typeof clipboard.refreshedText === "string") return { text: clipboard.refreshedText, source: "ssh" };
    if (typeof clipboard.displayText === "string") return { text: clipboard.displayText, source: "display" };
    return { text: "", source: "" };
  }

  function syncClipboardCacheDataset() {
    const panel = document.getElementById("vnc-clipboard-panel");
    if (panel) panel.dataset.displayClipboardLength = String(cachedClipboard().text.length);
  }

  function formatRefreshAge(ms) {
    if (!Number.isFinite(ms) || ms < 1000) return "just now";
    const seconds = Math.floor(ms / 1000);
    if (seconds < 60) return `${seconds}s ago`;
    const minutes = Math.floor(seconds / 60);
    if (minutes < 60) return `${minutes}m ${seconds % 60}s ago`;
    const hours = Math.floor(minutes / 60);
    return `${hours}h ${minutes % 60}m ago`;
  }

  function refreshStatus(now = Date.now()) {
    const refresh = clipboard.refresh;
    if (clipboard.paused) {
      if (refresh.lastError) {
        const reason = refresh.lastError.trim().replace(/[.]+$/, "");
        const lastGood = refresh.lastSuccessAt
          ? ` Last good refresh ${formatRefreshAge(now - refresh.lastSuccessAt)}.`
          : "";
        return { state: "paused_failed", text: `Refresh paused. Refresh failed: ${reason}.${lastGood}` };
      }
      if (!refresh.lastSuccessAt) {
        return { state: "paused", text: "Refresh paused. Mac clipboard has not refreshed yet." };
      }
      const ageMs = Math.max(0, now - refresh.lastSuccessAt);
      return { state: "paused", text: `Refresh paused. Last refreshed ${formatRefreshAge(ageMs)}.` };
    }
    if (refresh.lastError) {
      const reason = refresh.lastError.trim().replace(/[.]+$/, "");
      const lastGood = refresh.lastSuccessAt
        ? ` Last good refresh ${formatRefreshAge(now - refresh.lastSuccessAt)}.`
        : "";
      return { state: "failed", text: `Refresh failed: ${reason}.${lastGood}` };
    }
    if (!refresh.lastSuccessAt) {
      return { state: "idle", text: "Mac clipboard has not refreshed yet." };
    }
    const ageMs = Math.max(0, now - refresh.lastSuccessAt);
    if (ageMs >= CLIPBOARD_STALE_MS) {
      return { state: "stale", text: `Mac clipboard refresh is stale. Last refreshed ${formatRefreshAge(ageMs)}.` };
    }
    return { state: "fresh", text: `Mac clipboard refreshed ${formatRefreshAge(ageMs)}.` };
  }

  function saveRefreshStatus(status) {
    const refresh = clipboard.refresh;
    const payload = {
      state: status.state,
      line: status.text,
      paused: Boolean(clipboard.paused),
      last_refresh_at: refresh.lastSuccessAt ? new Date(refresh.lastSuccessAt).toISOString() : "",
      last_error: String(refresh.lastError || "").trim(),
    };
    const key = JSON.stringify([payload.state, payload.paused, payload.last_refresh_at, payload.last_error]);
    if (key === lastStatusKey) return;
    lastStatusKey = key;
    statusPost = statusPost
      .catch(() => {})
      .then(() => api("/api/display/clipboard/status", { method: "POST", json: payload }))
      .catch(() => {
        if (lastStatusKey === key) lastStatusKey = "";
      });
  }

  function updateRefreshStatus() {
    const line = document.getElementById("vnc-clipboard-refresh");
    if (!line) return;
    const status = refreshStatus(Date.now());
    line.textContent = status.text;
    line.dataset.refreshState = status.state;
    line.className = `vnc-clipboard-refresh is-${status.state}`;
    saveRefreshStatus(status);
  }

  function markRefreshSuccess() {
    clipboard.refresh.lastSuccessAt = Date.now();
    clipboard.refresh.lastError = "";
    updateRefreshStatus();
  }

  function markRefreshFailure(message) {
    clipboard.refresh.lastError = String(message || "MacRunner could not refresh the Mac clipboard.").trim() || "MacRunner could not refresh the Mac clipboard.";
    updateRefreshStatus();
  }

  function startRefreshStatusTimer() {
    if (refreshStatusTimer) return;
    refreshStatusTimer = setInterval(updateRefreshStatus, 1000);
  }

  function stopRefreshStatusTimer() {
    if (!refreshStatusTimer) return;
    clearInterval(refreshStatusTimer);
    refreshStatusTimer = 0;
  }

  function previewText(text) {
    const chars = [...text.replace(/\s+/g, " ").trim()];
    return chars.length > 90 ? `${chars.slice(0, 90).join("")}…` : chars.join("");
  }

  function renderHistory() {
    const enabled = document.getElementById("vnc-clipboard-history-enabled");
    if (enabled) enabled.checked = Boolean(clipboard.historyEnabled);
    const box = document.getElementById("vnc-clipboard-history-box");
    if (box) box.hidden = !clipboard.historyEnabled;
    const list = document.getElementById("vnc-clipboard-history-list");
    if (!list) return;
    list.replaceChildren();
    if (clipboard.historySelected >= clipboard.history.length) {
      clipboard.historySelected = clipboard.history.length ? clipboard.history.length - 1 : -1;
    }
    if (!clipboard.history.length) {
      const empty = document.createElement("li");
      empty.className = "vnc-clipboard-history-empty";
      empty.textContent = "No recent entries yet.";
      list.appendChild(empty);
      return;
    }
    const activeIndex = clipboard.historySelected >= 0 ? clipboard.historySelected : 0;
    clipboard.history.forEach((text, index) => {
      const item = document.createElement("li");
      item.className = "vnc-clipboard-history-row";
      const button = document.createElement("button");
      button.type = "button";
      button.className = `vnc-clipboard-history-item${index === clipboard.historySelected ? " is-selected" : ""}`;
      button.dataset.action = "use-clipboard-history";
      button.dataset.index = String(index);
      button.tabIndex = index === activeIndex ? 0 : -1;
      button.title = "Put this text in the box";
      button.setAttribute("aria-label", `Use recent entry ${index + 1}: ${previewText(text)}`);
      button.textContent = previewText(text);
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "vnc-clipboard-history-delete";
      remove.dataset.action = "delete-clipboard-history";
      remove.dataset.index = String(index);
      remove.tabIndex = index === activeIndex ? 0 : -1;
      remove.title = "Delete this entry";
      remove.setAttribute("aria-label", `Delete recent entry ${index + 1}`);
      remove.innerHTML = icon("x");
      item.appendChild(button);
      item.appendChild(remove);
      list.appendChild(item);
    });
  }

  function focusHistoryItem(index) {
    const button = document.querySelector(`.vnc-clipboard-history-item[data-index="${index}"]`);
    if (!button) return;
    button.focus();
    button.scrollIntoView?.({ block: "nearest" });
  }

  function selectHistoryIndex(index) {
    if (!clipboard.history.length) {
      clipboard.historySelected = -1;
      return;
    }
    const next = Math.max(0, Math.min(clipboard.history.length - 1, index));
    clipboard.historySelected = next;
    renderHistory();
    focusHistoryItem(next);
  }

  function useHistoryEntry(index) {
    const text = Number.isInteger(index) ? clipboard.history[index] : undefined;
    if (typeof text !== "string") return false;
    const area = document.getElementById("vnc-clipboard-text");
    if (area) {
      area.value = text;
      area.focus();
      area.setSelectionRange(text.length, text.length);
    }
    setStatus("Put a recent entry in the box.", "info");
    return true;
  }

  function deleteHistoryEntry(index, { focusNext = true } = {}) {
    if (!Number.isInteger(index) || index < 0 || index >= clipboard.history.length) return false;
    clipboard.history.splice(index, 1);
    clipboard.historySelected = clipboard.history.length ? Math.min(index, clipboard.history.length - 1) : -1;
    renderHistory();
    setStatus("Deleted a recent entry.", "info");
    if (focusNext) {
      if (clipboard.history.length) focusHistoryItem(clipboard.historySelected);
      else document.getElementById("vnc-clipboard-text")?.focus();
    }
    return true;
  }

  function remember(text) {
    if (!clipboard.historyEnabled || typeof text !== "string" || !text.trim()) return;
    clipboard.history = [text, ...clipboard.history.filter((item) => item !== text)].slice(0, HISTORY_LIMIT);
    clipboard.historySelected = -1;
    renderHistory();
  }

  function toolbarButtonHtml() {
    return `<button class="btn btn-on-dark btn-sm" type="button" data-action="toggle-vnc-clipboard" aria-expanded="false" aria-controls="vnc-clipboard-panel" aria-keyshortcuts="Control+Shift+X Meta+Shift+X" title="Open clipboard panel (Ctrl+Shift+X, or Command+Shift+X on a Mac)">${icon("copy")}Clipboard</button>`;
  }

  function panelHtml() {
    return `
        <div class="vnc-clipboard" id="vnc-clipboard-panel" hidden>
          <div class="vnc-clipboard-head">
            <div>
              <strong>Mac clipboard</strong>
              <span>Send text to the Mac, or copy the Mac clipboard into this box. SSH keeps long text and special symbols exact. Press Ctrl+Shift+X (Command+Shift+X on a Mac) to open this panel.</span>
            </div>
            <button class="btn btn-on-dark btn-icon btn-sm" type="button" data-action="close-vnc-clipboard" aria-label="Close clipboard panel" title="Close clipboard">${icon("x")}</button>
          </div>
          <div class="vnc-clipboard-refresh-row">
            <p class="vnc-clipboard-refresh" id="vnc-clipboard-refresh" role="status" aria-live="polite" data-refresh-state="idle">Mac clipboard has not refreshed yet.</p>
            <div class="vnc-clipboard-refresh-actions">
              <button class="btn btn-on-dark btn-sm" type="button" data-action="toggle-clipboard-refresh-pause" aria-pressed="false">${icon("stop")}Pause refresh</button>
              <button class="btn btn-on-dark btn-sm" type="button" data-action="refresh-clipboard-now">${icon("refresh")}Refresh now</button>
            </div>
          </div>
          <textarea class="vnc-clipboard-text" id="vnc-clipboard-text" rows="3" spellcheck="false" autocomplete="off" autocapitalize="off" placeholder="Paste or type text here." aria-label="Clipboard text"></textarea>
          <div class="vnc-clipboard-actions">
            <span class="vnc-clipboard-status" id="vnc-clipboard-status" role="status" aria-live="polite"></span>
            <span class="vnc-clipboard-buttons">
              <button class="btn btn-on-dark btn-sm" type="button" data-action="paste-from-pc">${icon("copy")}Paste from PC</button>
              <button class="btn btn-on-dark btn-sm" type="button" data-action="copy-from-mac">${icon("download")}Copy from Mac</button>
              <button class="btn btn-primary btn-sm" type="button" data-action="send-to-mac">${icon("arrow")}Send to Mac</button>
            </span>
          </div>
          <div class="vnc-clipboard-history">
            <label class="vnc-clipboard-optin">
              <input type="checkbox" id="vnc-clipboard-history-enabled"${clipboard.historyEnabled ? " checked" : ""}>
              <span>Keep recent clipboard history</span>
            </label>
            <div class="vnc-clipboard-history-box" id="vnc-clipboard-history-box" hidden>
              <div class="vnc-clipboard-history-head">
                <span>Recent entries on this connection</span>
                <button class="btn btn-on-dark btn-sm" type="button" data-action="clear-clipboard-history">Clear history</button>
              </div>
              <span class="vnc-clipboard-history-hint">Focus a history entry, then use Up and Down to select, Enter to load, and Delete to remove.</span>
              <ul class="vnc-clipboard-history-list" id="vnc-clipboard-history-list" aria-label="Recent clipboard entries"></ul>
            </div>
          </div>
        </div>`;
  }

  function updateUi() {
    const panel = document.getElementById("vnc-clipboard-panel");
    if (panel) {
      panel.hidden = !clipboard.open;
      syncClipboardCacheDataset();
    }
    const toggleButton = document.querySelector('[data-action="toggle-vnc-clipboard"]');
    if (toggleButton) toggleButton.setAttribute("aria-expanded", String(Boolean(clipboard.open)));
    const status = document.getElementById("vnc-clipboard-status");
    if (status) {
      status.textContent = clipboard.status || "";
      status.className = `vnc-clipboard-status${clipboard.tone ? ` is-${clipboard.tone}` : ""}`;
    }
    const busy = Boolean(clipboard.busy);
    const paste = document.querySelector('[data-action="paste-from-pc"]');
    if (paste) paste.disabled = busy;
    const read = document.querySelector('[data-action="copy-from-mac"]');
    if (read) {
      read.disabled = busy;
      read.innerHTML = clipboard.busy === "read" ? `<span class="spinner"></span>Reading…` : `${icon("download")}Copy from Mac`;
    }
    const send = document.querySelector('[data-action="send-to-mac"]');
    if (send) {
      send.disabled = busy;
      send.innerHTML = clipboard.busy === "send" ? `<span class="spinner"></span>Sending…` : `${icon("arrow")}Send to Mac`;
    }
    const pause = document.querySelector('[data-action="toggle-clipboard-refresh-pause"]');
    if (pause) {
      pause.setAttribute("aria-pressed", String(Boolean(clipboard.paused)));
      pause.innerHTML = clipboard.paused ? `${icon("play")}Resume refresh` : `${icon("stop")}Pause refresh`;
    }
    const refreshNow = document.querySelector('[data-action="refresh-clipboard-now"]');
    if (refreshNow) {
      refreshNow.disabled = busy;
      refreshNow.innerHTML = clipboard.busy === "refresh" ? `<span class="spinner"></span>Refreshing…` : `${icon("refresh")}Refresh now`;
    }
    renderHistory();
    updateRefreshStatus();
  }

  function stopRefresh() {
    refreshGeneration += 1;
    if (refreshTimer) {
      clearTimeout(refreshTimer);
      refreshTimer = 0;
    }
  }

  function scheduleRefresh(generation) {
    if (clipboard.paused || generation !== refreshGeneration) return;
    if (refreshTimer) clearTimeout(refreshTimer);
    refreshTimer = setTimeout(() => {
      refreshTimer = 0;
      refreshOnce(generation);
    }, CLIPBOARD_REFRESH_MS);
  }

  async function refreshOnce(generation) {
    if (clipboard.paused || generation !== refreshGeneration) return;
    if (clipboard.busy) {
      scheduleRefresh(generation);
      return;
    }
    const connection = getConnection().rfb;
    if (!connection || getConnection().status !== "connected") return;
    const token = ++readSequence;
    const isCurrent = () => generation === refreshGeneration && getConnection().rfb === connection;
    try {
      const data = await api("/api/display/clipboard");
      if (!isCurrent()) return;
      const text = typeof data?.text === "string" ? data.text : "";
      const problem = incomingProblem(text);
      if (!problem) {
        if (token === readSequence) {
          clipboard.refreshedText = text;
          syncClipboardCacheDataset();
          markRefreshSuccess();
        }
      } else if (token === readSequence) {
        markRefreshFailure(problem);
      }
    } catch (error) {
      if (isCurrent() && token === readSequence) {
        markRefreshFailure(error?.message || "MacRunner could not refresh the Mac clipboard.");
      }
      // Keep the last good clipboard text. The next refresh tries again.
    } finally {
      if (!clipboard.paused && isCurrent()) scheduleRefresh(generation);
    }
  }

  function setPaused(paused) {
    const next = Boolean(paused);
    if (clipboard.paused === next) return;
    clipboard.paused = next;
    if (next) {
      stopRefresh();
      updateUi();
      return;
    }
    updateUi();
    refreshOnce(refreshGeneration);
  }

  async function refreshClipboardNow() {
    if (clipboard.busy) return;
    const connection = getConnection().rfb;
    if (!connection || getConnection().status !== "connected") return;
    clipboard.busy = "refresh";
    updateUi();
    const token = ++readSequence;
    const isCurrent = () => getConnection().rfb === connection;
    try {
      const data = await api("/api/display/clipboard");
      if (!isCurrent() || token !== readSequence) return;
      const text = typeof data?.text === "string" ? data.text : "";
      const problem = incomingProblem(text);
      if (problem) {
        markRefreshFailure(problem);
        setStatus(problem, "error");
        return;
      }
      clipboard.refreshedText = text;
      syncClipboardCacheDataset();
      markRefreshSuccess();
      setStatus("Mac clipboard refreshed.", "success");
    } catch (error) {
      if (!isCurrent() || token !== readSequence) return;
      const message = error?.message || "MacRunner could not refresh the Mac clipboard.";
      markRefreshFailure(message);
      setStatus(message, "error");
    } finally {
      if (isCurrent()) {
        clipboard.busy = "";
        updateUi();
        if (!clipboard.paused) scheduleRefresh(refreshGeneration);
      }
    }
  }

  function startRefresh() {
    stopRefresh();
    clipboard.paused = false;
    clipboard.refresh.lastSuccessAt = 0;
    clipboard.refresh.lastError = "";
    updateRefreshStatus();
    scheduleRefresh(refreshGeneration);
  }

  function toggle(open = null) {
    clipboard.open = open === null ? !clipboard.open : Boolean(open);
    if (!clipboard.open) {
      panelGeneration += 1;
      stopRefreshStatusTimer();
      const area = document.getElementById("vnc-clipboard-text");
      if (area) area.value = "";
      clipboard.status = "";
      clipboard.tone = "";
    } else {
      startRefreshStatusTimer();
    }
    updateUi();
    if (clipboard.open) document.getElementById("vnc-clipboard-text")?.focus();
    else document.querySelector('[data-action="toggle-vnc-clipboard"]')?.focus();
  }

  function setStatus(text, tone = "") {
    clipboard.status = text || "";
    clipboard.tone = tone || "";
    updateUi();
  }

  async function pasteFromPc() {
    const area = document.getElementById("vnc-clipboard-text");
    if (!area) return;
    area.focus();
    try {
      if (!navigator.clipboard?.readText) throw new Error("Clipboard read is not available.");
      const text = await navigator.clipboard.readText();
      if (!text) {
        setStatus("The clipboard on this PC is empty.", "warn");
        return;
      }
      area.value = text;
      setStatus(`${[...text].length} characters ready to send.`, "info");
      remember(text);
    } catch {
      setStatus("Press Ctrl+V (or Command+V) in the text box to paste.", "info");
    }
  }

  async function sendToMac() {
    const area = document.getElementById("vnc-clipboard-text");
    const text = area ? area.value : "";
    if (!text.trim()) {
      setStatus("Paste or type text to send to the Mac.", "error");
      area?.focus();
      return;
    }
    if (clipboard.busy) return;
    clipboard.busy = "send";
    setStatus("Sending to the Mac…", "info");
    const connection = getConnection().rfb;
    const panelSession = panelGeneration;
    const isActive = () => getConnection().rfb === connection;
    const isPanelLive = () => isActive() && panelGeneration === panelSession;
    try {
      await api("/api/display/clipboard", { method: "POST", json: { text } });
      if (isActive()) {
        if (isPanelLive()) {
          if (area && area.value === text) area.value = "";
          setStatus("Copied to the Mac clipboard. Press Command+V in macOS.", "success");
        }
        remember(text);
      }
      toast("Text copied to the Mac clipboard. Press Command+V in macOS.", "success", 4500);
    } catch (error) {
      let sentOverDisplay = false;
      const connectionInfo = getConnection();
      const rfb = isActive() ? connectionInfo.rfb : null;
      if (rfb && connectionInfo.status === "connected" && (!error?.status || error.status >= 500)) {
        try {
          rfb.clipboardPasteFrom(text);
          sentOverDisplay = true;
        } catch {
          sentOverDisplay = false;
        }
      }
      if (sentOverDisplay) {
        if (isPanelLive()) {
          const special = /[^\u0000-\u00ff]/.test(text) ? " Some special characters may arrive as '?'." : "";
          setStatus(`MacRunner could not copy through SSH. It sent the text through the display instead.${special} Try Command+V in macOS. If it does not paste, check SSH and try again.`, "warn");
        }
        toast("Sent the text through the display instead of SSH.", "warn", 6000);
        remember(text);
      } else {
        const message = error?.message || "MacRunner could not copy the text to the Mac clipboard.";
        if (isPanelLive()) setStatus(message, "error");
        showError(error, "MacRunner could not copy the text to the Mac clipboard.");
      }
    } finally {
      if (isActive()) {
        clipboard.busy = "";
        updateUi();
      }
    }
  }

  async function copyFromMac() {
    if (clipboard.busy) return;
    clipboard.busy = "read";
    setStatus("Reading the Mac clipboard…", "info");
    const connection = getConnection().rfb;
    const isActive = () => getConnection().rfb === connection;
    const token = ++readSequence;
    try {
      const data = await api("/api/display/clipboard");
      if (!isActive()) return;
      const text = typeof data?.text === "string" ? data.text : "";
      if (!text) {
        if (token === readSequence) {
          clipboard.refreshedText = "";
          markRefreshSuccess();
        }
        setStatus("The Mac clipboard is empty.", "warn");
        return;
      }
      const problem = incomingProblem(text);
      if (problem) {
        markRefreshFailure(problem);
        setStatus(problem, "error");
        showError(new Error(problem), problem);
        return;
      }
      if (token === readSequence) {
        clipboard.refreshedText = text;
        markRefreshSuccess();
      }
      const area = document.getElementById("vnc-clipboard-text");
      if (area) {
        area.value = text;
        area.focus();
        area.select();
      }
      setStatus("Copied the Mac clipboard into the box. Press Ctrl+C (or Command+C) to copy it to this PC.", "success");
      toast("Text copied from the Mac into the box.", "success", 4500);
      remember(text);
    } catch (error) {
      if (!isActive()) {
        showError(error, "MacRunner could not read the clipboard from the Mac.");
        return;
      }
      markRefreshFailure(error?.message || "MacRunner could not read the clipboard from the Mac.");
      const fallback = (!error?.status || error.status >= 500) ? cachedClipboard() : { text: "", source: "" };
      if (fallback.text.length > 0) {
        const problem = incomingProblem(fallback.text);
        if (problem) {
          setStatus(problem, "error");
          showError(new Error(problem), problem);
          return;
        }
        const area = document.getElementById("vnc-clipboard-text");
        if (area) {
          area.value = fallback.text;
          area.focus();
          area.select();
        }
        if (fallback.source === "ssh") {
          setStatus("MacRunner could not read the clipboard through SSH. It used the last clipboard text read from the Mac over SSH. Press Ctrl+C (or Command+C) to copy it to this PC. If the text is wrong, check SSH and try again.", "warn");
          toast("Used the last clipboard text read from the Mac over SSH.", "warn", 6000);
        } else {
          setStatus("MacRunner could not read the clipboard through SSH. It used the display clipboard instead. Some special characters may be missing or wrong. Press Ctrl+C (or Command+C) to copy it to this PC. If the text is wrong, check SSH and try again.", "warn");
          toast("Used the display clipboard instead of SSH.", "warn", 6000);
        }
        remember(fallback.text);
        return;
      }
      const message = error?.message || "MacRunner could not read the clipboard from the Mac.";
      setStatus(message, "error");
      showError(error, "MacRunner could not read the clipboard from the Mac.");
    } finally {
      if (isActive()) {
        clipboard.busy = "";
        updateUi();
      }
    }
  }

  function onDisplayClipboard(event) {
    const text = event?.detail?.text;
    clipboard.displayText = typeof text === "string" ? text : "";
    syncClipboardCacheDataset();
  }

  function handleAction(action, actionEl = null) {
    if (action === "toggle-vnc-clipboard") {
      toggle();
      return true;
    }
    if (action === "close-vnc-clipboard") {
      toggle(false);
      return true;
    }
    if (action === "paste-from-pc") {
      pasteFromPc();
      return true;
    }
    if (action === "copy-from-mac") {
      copyFromMac();
      return true;
    }
    if (action === "toggle-clipboard-refresh-pause") {
      setPaused(!clipboard.paused);
      return true;
    }
    if (action === "refresh-clipboard-now") {
      refreshClipboardNow();
      return true;
    }
    if (action === "send-to-mac") {
      sendToMac();
      return true;
    }
    if (action === "clear-clipboard-history") {
      clipboard.history = [];
      clipboard.historySelected = -1;
      renderHistory();
      setStatus("Cleared the clipboard history.", "info");
      return true;
    }
    if (action === "delete-clipboard-history") {
      deleteHistoryEntry(Number(actionEl?.dataset.index));
      return true;
    }
    if (action === "use-clipboard-history") {
      useHistoryEntry(Number(actionEl?.dataset.index));
      return true;
    }
    return false;
  }

  function handleChange(target) {
    if (target?.id !== "vnc-clipboard-history-enabled") return false;
    clipboard.historyEnabled = Boolean(target.checked);
    saveHistoryPreference(clipboard.historyEnabled);
    if (!clipboard.historyEnabled) {
      clipboard.history = [];
      clipboard.historySelected = -1;
    }
    renderHistory();
    return true;
  }

  function handleInput(target) {
    if (target.id !== "vnc-clipboard-text") return false;
    if (clipboard.tone === "error" && target.value.trim()) setStatus("", "");
    return true;
  }

  function handleKeydown(event) {
    const target = event.target;
    if (target?.id === "vnc-clipboard-text" && (event.ctrlKey || event.metaKey) && event.key === "Enter") {
      event.preventDefault();
      sendToMac();
      return true;
    }
    if (clipboard.open && clipboard.historyEnabled && clipboard.history.length && target?.closest?.("#vnc-clipboard-history-list")) {
      const row = target.closest(".vnc-clipboard-history-row");
      const itemButton = row?.querySelector(".vnc-clipboard-history-item");
      const index = Number(itemButton?.dataset.index);
      const hasIndex = Number.isInteger(index) && index >= 0;
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        const step = event.key === "ArrowDown" ? 1 : -1;
        const base = hasIndex ? index : clipboard.historySelected >= 0 ? clipboard.historySelected : step > 0 ? -1 : clipboard.history.length;
        selectHistoryIndex(base + step);
        return true;
      }
      if (event.key === "Enter" && target.classList?.contains("vnc-clipboard-history-item")) {
        event.preventDefault();
        if (hasIndex) useHistoryEntry(index);
        return true;
      }
      if (event.key === "Delete" && hasIndex) {
        event.preventDefault();
        deleteHistoryEntry(index);
        return true;
      }
    }
    if (
      !hasModal() &&
      (event.ctrlKey || event.metaKey) &&
      event.shiftKey &&
      !event.altKey &&
      event.key.toLowerCase() === OPEN_SHORTCUT_KEY
    ) {
      if (getConnection().status === "connected" && document.getElementById("vnc-clipboard-panel")) {
        event.preventDefault();
        toggle(true);
        return true;
      }
      return false;
    }
    if (event.key === "Escape" && !hasModal() && clipboard.open) {
      event.preventDefault();
      toggle(false);
      return true;
    }
    return false;
  }

  function reset() {
    stopRefresh();
    stopRefreshStatusTimer();
    panelGeneration += 1;
    lastStatusKey = "";
    clipboard.open = false;
    clipboard.busy = "";
    clipboard.status = "";
    clipboard.tone = "";
    clipboard.displayText = null;
    clipboard.refreshedText = null;
    clipboard.paused = false;
    clipboard.refresh.lastSuccessAt = 0;
    clipboard.refresh.lastError = "";
    clipboard.history = [];
    clipboard.historySelected = -1;
  }

  return {
    toolbarButtonHtml,
    panelHtml,
    handleAction,
    handleChange,
    handleInput,
    handleKeydown,
    onDisplayClipboard,
    startRefresh,
    reset,
  };
}
