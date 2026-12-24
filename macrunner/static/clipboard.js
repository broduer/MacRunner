/* ---------- Display clipboard panel ---------- */

export function createClipboardController({ api, icon, toast, showError, getConnection, hasModal }) {
  const clipboard = { open: false, busy: false, status: "", tone: "" };

  function toolbarButtonHtml() {
    return `<button class="btn btn-on-dark btn-sm" type="button" data-action="toggle-vnc-clipboard" aria-expanded="false" aria-controls="vnc-clipboard-panel">${icon("copy")}Clipboard</button>`;
  }

  function panelHtml() {
    return `
        <div class="vnc-clipboard" id="vnc-clipboard-panel" hidden>
          <div class="vnc-clipboard-head">
            <div>
              <strong>Send text to the Mac clipboard</strong>
              <span>Paste a long command, password, or license key. MacRunner copies it through SSH, then press Command+V in macOS.</span>
            </div>
            <button class="btn btn-on-dark btn-icon btn-sm" type="button" data-action="close-vnc-clipboard" aria-label="Close clipboard panel" title="Close clipboard">${icon("x")}</button>
          </div>
          <textarea class="vnc-clipboard-text" id="vnc-clipboard-text" rows="3" spellcheck="false" autocomplete="off" autocapitalize="off" placeholder="Paste or type text here." aria-label="Clipboard text for the Mac"></textarea>
          <div class="vnc-clipboard-actions">
            <span class="vnc-clipboard-status" id="vnc-clipboard-status" role="status" aria-live="polite"></span>
            <span class="vnc-clipboard-buttons">
              <button class="btn btn-on-dark btn-sm" type="button" data-action="paste-from-pc">${icon("copy")}Paste from PC</button>
              <button class="btn btn-primary btn-sm" type="button" data-action="send-to-mac">${icon("arrow")}Send to Mac</button>
            </span>
          </div>
        </div>`;
  }

  function updateUi() {
    const panel = document.getElementById("vnc-clipboard-panel");
    if (panel) panel.hidden = !clipboard.open;
    const toggleButton = document.querySelector('[data-action="toggle-vnc-clipboard"]');
    if (toggleButton) toggleButton.setAttribute("aria-expanded", String(Boolean(clipboard.open)));
    const status = document.getElementById("vnc-clipboard-status");
    if (status) {
      status.textContent = clipboard.status || "";
      status.className = `vnc-clipboard-status${clipboard.tone ? ` is-${clipboard.tone}` : ""}`;
    }
    const paste = document.querySelector('[data-action="paste-from-pc"]');
    if (paste) paste.disabled = clipboard.busy;
    const send = document.querySelector('[data-action="send-to-mac"]');
    if (send) {
      send.disabled = clipboard.busy;
      send.innerHTML = clipboard.busy ? `<span class="spinner"></span>Sending…` : `${icon("arrow")}Send to Mac`;
    }
  }

  function toggle(open = null) {
    clipboard.open = open === null ? !clipboard.open : Boolean(open);
    if (!clipboard.open) {
      const area = document.getElementById("vnc-clipboard-text");
      if (area) area.value = "";
      clipboard.status = "";
      clipboard.tone = "";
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
    clipboard.busy = true;
    setStatus("Sending to the Mac…", "info");
    const connection = getConnection().rfb;
    const isActive = () => getConnection().rfb === connection;
    try {
      await api("/api/display/clipboard", { method: "POST", json: { text } });
      if (isActive()) {
        if (area && area.value === text) area.value = "";
        setStatus("Copied to the Mac clipboard. Press Command+V in macOS.", "success");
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
        const special = /[^\u0000-\u00ff]/.test(text) ? " Some special characters may arrive as '?'." : "";
        setStatus(`MacRunner could not copy through SSH. It sent the text through the display instead.${special} Try Command+V in macOS. If it does not paste, check SSH and try again.`, "warn");
        toast("Sent the text through the display instead of SSH.", "warn", 6000);
      } else {
        const message = error?.message || "MacRunner could not copy the text to the Mac clipboard.";
        if (isActive()) setStatus(message, "error");
        showError(error, "MacRunner could not copy the text to the Mac clipboard.");
      }
    } finally {
      if (isActive()) {
        clipboard.busy = false;
        updateUi();
      }
    }
  }

  function handleAction(action) {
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
    if (action === "send-to-mac") {
      sendToMac();
      return true;
    }
    return false;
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
    if (event.key === "Escape" && !hasModal() && clipboard.open) {
      event.preventDefault();
      toggle(false);
      return true;
    }
    return false;
  }

  function reset() {
    clipboard.open = false;
    clipboard.busy = false;
    clipboard.status = "";
    clipboard.tone = "";
  }

  return { toolbarButtonHtml, panelHtml, handleAction, handleInput, handleKeydown, reset };
}
