/* ---------- Display clipboard panel ---------- */

const MAX_CLIPBOARD_CHARS = 64000;

export function createClipboardController({ api, icon, toast, showError, getConnection, hasModal }) {
  const clipboard = { open: false, busy: "", status: "", tone: "", displayText: null };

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

  function toolbarButtonHtml() {
    return `<button class="btn btn-on-dark btn-sm" type="button" data-action="toggle-vnc-clipboard" aria-expanded="false" aria-controls="vnc-clipboard-panel">${icon("copy")}Clipboard</button>`;
  }

  function panelHtml() {
    return `
        <div class="vnc-clipboard" id="vnc-clipboard-panel" hidden>
          <div class="vnc-clipboard-head">
            <div>
              <strong>Mac clipboard</strong>
              <span>Send text to the Mac, or copy the Mac clipboard into this box. SSH keeps long text and special symbols exact.</span>
            </div>
            <button class="btn btn-on-dark btn-icon btn-sm" type="button" data-action="close-vnc-clipboard" aria-label="Close clipboard panel" title="Close clipboard">${icon("x")}</button>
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
        </div>`;
  }

  function updateUi() {
    const panel = document.getElementById("vnc-clipboard-panel");
    if (panel) {
      panel.hidden = !clipboard.open;
      panel.dataset.displayClipboardLength = String(clipboard.displayText?.length ?? 0);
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
    clipboard.busy = "send";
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
    try {
      const data = await api("/api/display/clipboard");
      if (!isActive()) return;
      const text = typeof data?.text === "string" ? data.text : "";
      if (!text) {
        setStatus("The Mac clipboard is empty.", "warn");
        return;
      }
      const problem = incomingProblem(text);
      if (problem) {
        setStatus(problem, "error");
        showError(new Error(problem), problem);
        return;
      }
      const area = document.getElementById("vnc-clipboard-text");
      if (area) {
        area.value = text;
        area.focus();
        area.select();
      }
      setStatus("Copied the Mac clipboard into the box. Press Ctrl+C (or Command+C) to copy it to this PC.", "success");
      toast("Text copied from the Mac into the box.", "success", 4500);
    } catch (error) {
      if (!isActive()) {
        showError(error, "MacRunner could not read the clipboard from the Mac.");
        return;
      }
      const fallbackText = (!error?.status || error.status >= 500) ? clipboard.displayText : null;
      if (typeof fallbackText === "string" && fallbackText.length > 0) {
        const problem = incomingProblem(fallbackText);
        if (problem) {
          setStatus(problem, "error");
          showError(new Error(problem), problem);
          return;
        }
        const area = document.getElementById("vnc-clipboard-text");
        if (area) {
          area.value = fallbackText;
          area.focus();
          area.select();
        }
        setStatus("MacRunner could not read the clipboard through SSH. It used the display clipboard instead. Some special characters may be missing or wrong. Press Ctrl+C (or Command+C) to copy it to this PC. If the text is wrong, check SSH and try again.", "warn");
        toast("Used the display clipboard instead of SSH.", "warn", 6000);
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
    const panel = document.getElementById("vnc-clipboard-panel");
    if (panel) panel.dataset.displayClipboardLength = String(clipboard.displayText.length);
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
    if (action === "copy-from-mac") {
      copyFromMac();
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
    clipboard.busy = "";
    clipboard.status = "";
    clipboard.tone = "";
    clipboard.displayText = null;
  }

  return { toolbarButtonHtml, panelHtml, handleAction, handleInput, handleKeydown, onDisplayClipboard, reset };
}
