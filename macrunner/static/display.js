/* ---------- Overview stage and VNC display ---------- */

import RFB from "./vendor/novnc/core/rfb.js";

const LOGO_MARK = `<svg viewBox="0 0 64 64" aria-hidden="true"><rect width="64" height="64" rx="17" fill="rgba(255,255,255,.14)"/><path d="M17 45V21l15 13 15-13v24" fill="none" stroke="#fff" stroke-width="6.5" stroke-linecap="round" stroke-linejoin="round"/><circle cx="47.5" cy="17.5" r="5" fill="#FFB454"/></svg>`;

export function createDisplayController({
  state,
  api,
  esc,
  icon,
  clipboard,
  modalShell,
  openModal,
  closeModal,
  toast,
  showError,
  refreshOverview,
  refreshRuntimeCard,
  refreshRuntimeLivePanel,
  syncLive,
  isBusy,
  backupOpBusy,
  runtimeModeLabel,
}) {
  let passwordResolve = null;
  let stageSig = "";

  function stageArtHtml() {
    return `
    <div class="stage-art" aria-hidden="true">
      <span class="orbit orbit-1"></span>
      <span class="orbit orbit-2"></span>
      <svg class="bridge-path" viewBox="0 0 370 186" preserveAspectRatio="none">
        <path d="M38 150 C92 86, 132 118, 185 96 S280 40, 332 64"/>
      </svg>
      <div class="mac-window">
        <div class="mac-window-bar"><i></i><i></i><i></i></div>
        <div class="mac-window-body">
          <span class="mac-window-logo">${LOGO_MARK}</span>
          <span class="mac-window-lines"><span></span><span></span></span>
        </div>
        <span class="mac-window-dock"><i></i><i></i><i></i></span>
      </div>
      <span class="pc-chip"><i></i>this PC</span>
      <span class="mac-chip"><i></i>macOS</span>
    </div>`;
  }

  function stageChipHtml(runtime) {
    if (state.vnc.status === "connecting") return `<span class="dot busy"></span>Opening display…`;
    if (state.vnc.status === "connected") return `<span class="dot online"></span>Live screen`;
    if (!runtime) return `<span class="dot off"></span>Loading…`;
    if (runtime.online && runtime.display.ready) return `<span class="dot online"></span>Display ready`;
    if (runtime.online && String(runtime.display?.reason || "").startsWith("Open the display")) return `<span class="dot online"></span>Display on demand`;
    if (runtime.online) return `<span class="dot warn"></span>Display not ready`;
    if (runtime.mode === "qemu" && runtime.vm?.running) return `<span class="dot busy"></span>Starting macOS…`;
    const setup = runtime.mode === "qemu" ? runtime.vm?.setup : null;
    if (setup?.running) return `<span class="dot busy"></span>${setup.status === "canceling" ? "Stopping setup…" : "Setting up VM…"}`;
    if (runtime.mode === "qemu" && runtime.vm?.setup_ready) return `<span class="dot off"></span>VM stopped`;
    if (runtime.mode === "qemu") return `<span class="dot off"></span>Setup needed`;
    return `<span class="dot off"></span>Mac offline`;
  }

  function stagePlaceholderInner() {
    const runtime = state.overview?.runtime;
    if (!runtime) {
      return `<div class="stage-placeholder"><h3>Loading your Mac…</h3><p>Checking the runtime and library.</p></div>`;
    }
    if (runtime.online && runtime.display.ready) {
      return `${stageArtHtml()}
      <h3>Your Mac is ready.</h3>
      <p>Open the live screen to use macOS apps with this PC's mouse and keyboard.</p>
      <div class="stage-cta">
        <button class="btn btn-primary btn-lg" type="button" data-action="connect-vnc">${icon("play")}Connect display</button>
        <a class="btn btn-on-dark btn-lg" href="#/runtime">Runtime settings</a>
      </div>`;
    }
    if (runtime.online) {
      const canRetry = runtime.display.ready === false;
      const onDemand = String(runtime.display?.reason || "").startsWith("Open the display");
      return `${stageArtHtml()}
      <h3>${onDemand ? "Your Mac is ready." : "The Mac is online, but its screen is not."}</h3>
      <p>${esc(runtime.display.reason || "The VNC display is not ready yet.")}</p>
      <div class="stage-cta">
        ${canRetry ? `<button class="btn btn-primary btn-lg" type="button" data-action="connect-vnc">${icon(onDemand ? "play" : "refresh")}${onDemand ? "Connect display" : "Try display again"}</button>` : ""}
        <a class="btn btn-on-dark btn-lg" href="#/runtime">Runtime settings</a>
      </div>`;
    }
    if (runtime.mode === "qemu") {
      const vm = runtime.vm || {};
      if (vm.running) {
        return `${stageArtHtml()}
        <h3>The VM is starting up.</h3>
        <p>QEMU is running. Wait for macOS to finish booting; this panel will notice when the Mac answers. The first boot can take a few minutes and shows the OpenCore boot menu in the display.</p>
        <div class="stage-cta">
          <a class="btn btn-on-dark btn-lg" href="#/runtime">${icon("runtime")}Watch VM logs</a>
        </div>`;
      }
      const setup = vm.setup || {};
      const setupReady = Boolean(vm.setup_ready);
      if (setup.running) {
        return `${stageArtHtml()}
        <h3>Setting up your macOS VM…</h3>
        <p>${esc(setup.message || "MacRunner is getting QEMU, OpenCore, and the macOS recovery image ready.")}</p>
        <div class="stage-cta">
          <button class="btn btn-primary btn-lg" type="button" data-action="open-vm-setup">${icon("bolt")}View setup progress</button>
          <a class="btn btn-on-dark btn-lg" href="#/runtime">Runtime settings</a>
        </div>`;
      }
      if (!setupReady) {
        const failure = setup.status === "error" || setup.status === "canceled";
        return `${stageArtHtml()}
        <h3>${failure ? "Finish setting up your macOS VM." : "Your Mac runs in a local VM."}</h3>
        <p>${failure ? esc(setup.message || "The last setup did not finish. Finished downloads are reused.") : "MacRunner downloads QEMU, OpenCore, and Apple's recovery image, builds the boot disk, creates the macOS disk, and sets up the Apple OSK. You only need Windows Hypervisor Platform and an Internet connection."}</p>
        <div class="stage-cta">
          <button class="btn btn-primary btn-lg" type="button" data-action="open-vm-setup" ${backupOpBusy() ? "disabled" : ""}>${icon("bolt")}${failure ? "Try setup again" : "Prepare macOS VM"}</button>
          <a class="btn btn-on-dark btn-lg" href="#/guide">Setup guide</a>
        </div>`;
      }
      return `${stageArtHtml()}
      <h3>Your macOS VM is ready.</h3>
      <p>Click Start VM to boot macOS. On the first boot, connect the display, pick the macOS installer in the OpenCore boot menu, and install macOS from the Recovery screen. Later boots start the installed macOS.</p>
      <div class="stage-cta">
        <button class="btn btn-primary btn-lg" type="button" data-action="start-vm" ${isBusy("start-vm") || backupOpBusy() ? "disabled" : ""}>${isBusy("start-vm") ? `<span class="spinner"></span>Starting…` : `${icon("play")}Start VM`}</button>
        <a class="btn btn-on-dark btn-lg" href="#/runtime">Runtime settings</a>
      </div>`;
    }
    return `${stageArtHtml()}
    <h3>Waiting for your Mac.</h3>
    <p>${esc(runtime.reason || "MacRunner could not reach the Mac.")}</p>
    <div class="stage-cta">
      <button class="btn btn-primary btn-lg" type="button" data-action="test-runtime" ${isBusy("test-runtime") ? "disabled" : ""}>${isBusy("test-runtime") ? `<span class="spinner"></span>Testing…` : `${icon("plug")}Test connection`}</button>
      <a class="btn btn-on-dark btn-lg" href="#/runtime">Runtime settings</a>
    </div>`;
  }

  function stageBodyHtml() {
    if (state.vnc.status !== "idle") {
      const connected = state.vnc.status === "connected";
      return `
      <div class="vnc-shell" id="vnc-shell">
        <div class="vnc-screen" id="vnc-screen">
          <div class="vnc-target" id="vnc-target" aria-label="Mac screen. Click inside to send keys."></div>
          <div class="vnc-connecting" id="vnc-connecting" ${connected ? "hidden" : ""}>
            <span class="spinner spinner-lg"></span>
            <span>Opening the Mac display…</span>
          </div>
        </div>
        <div class="vnc-toolbar">
          <span class="vnc-hint">Click the screen, then type. Keyboard and mouse input go to the Mac.</span>
          <span class="vnc-tools">
            ${clipboard.toolbarButtonHtml()}
            <button class="btn btn-on-dark btn-sm" type="button" data-action="fullscreen-vnc">${icon("fullscreen")}Fullscreen</button>
            <button class="btn btn-on-dark btn-sm" type="button" data-action="disconnect-vnc">${icon("power")}Disconnect</button>
          </span>
        </div>
        ${clipboard.panelHtml()}
      </div>`;
    }
    return `<div class="stage-placeholder">${stagePlaceholderInner()}</div>`;
  }

  function stageCardHtml() {
    return `<article class="stage-card" id="stage-card">
        <div class="stage-top">
          <div class="stage-title"><span class="stage-dots" aria-hidden="true"><i></i><i></i><i></i></span><span>Mac display</span></div>
          <span class="stage-chip" id="stage-chip"></span>
        </div>
        <div class="stage-body" id="stage-body"></div>
        <div class="stage-foot" id="stage-foot"></div>
      </article>`;
  }

  function stageSignature() {
    const runtime = state.overview?.runtime;
    return JSON.stringify([
      state.vnc.status,
      runtime?.mode,
      runtime?.online,
      runtime?.reason,
      runtime?.display?.ready,
      runtime?.display?.reason,
      runtime?.vm?.running,
      runtime?.vm?.setup_ready,
      runtime?.vm?.setup?.status,
      runtime?.vm?.setup?.running,
      runtime?.vm?.setup?.message,
      isBusy("test-runtime"),
      isBusy("start-vm"),
      backupOpBusy(),
    ]);
  }

  function renderStageHeader() {
    const runtime = state.overview?.runtime;
    const chip = document.getElementById("stage-chip");
    if (chip) {
      const live = state.vnc.status === "connected";
      chip.className = `stage-chip ${live ? "is-live" : ""}`;
      chip.innerHTML = stageChipHtml(runtime);
    }
    const foot = document.getElementById("stage-foot");
    if (foot) {
      const mode = runtime ? runtimeModeLabel(runtime.mode) : "Runtime";
      const displayLabel = state.vnc.status === "connected" ? "Streaming now" : runtime?.display?.ready ? "Ready to connect" : "Waiting";
      foot.innerHTML = `<span class="stage-foot-group">${icon("lock", "icon-sm")}<span>Apps run inside macOS. Only the screen and input come here.</span></span><span class="stage-foot-group"><span>${esc(mode)}</span><span>·</span><strong>${esc(displayLabel)}</strong></span>`;
    }
  }

  function renderStageBody() {
    const body = document.getElementById("stage-body");
    if (!body) return;
    body.innerHTML = stageBodyHtml();
  }

  function syncVncOverlay() {
    const overlay = document.getElementById("vnc-connecting");
    if (overlay) overlay.hidden = state.vnc.status === "connected";
  }

  function syncStage(force = false) {
    if (!document.getElementById("stage-card")) return;
    const sig = stageSignature();
    if (state.vnc.status === "idle") {
      if (force || sig !== stageSig) {
        stageSig = sig;
        renderStageBody();
      }
    } else {
      stageSig = sig;
      if (force) renderStageBody();
      syncVncOverlay();
    }
    renderStageHeader();
  }

  function updateVncOverlay() {
    syncVncOverlay();
    renderStageHeader();
  }

  function cleanupVNC() {
    const rfb = state.vnc.rfb;
    state.vnc.rfb = null;
    state.vnc.status = "idle";
    clipboard.reset();
    if (rfb) {
      try { rfb.disconnect(); } catch { /* already gone */ }
    }
  }

  async function disconnectVNC({ silent = false } = {}) {
    const wasActive = state.vnc.status !== "idle" || Boolean(state.vnc.rfb);
    cleanupVNC();
    syncStage(true);
    refreshRuntimeCard();
    refreshRuntimeLivePanel(true);
    if (wasActive && !silent) toast("Display disconnected.", "info", 2500);
  }

  async function connectVNC({ silent = false } = {}) {
    if (state.vnc.status !== "idle") return;
    let display;
    try {
      display = await api("/api/display");
    } catch (error) {
      if (!silent) showError(error, "Could not check the display.");
      return;
    }
    if (!display.ready) {
      if (!silent) toast(display.reason || "The Mac display is not ready yet.", "warn");
      await refreshOverview({ silent: true });
      syncLive();
      return;
    }
    if (state.route !== "overview" || !document.getElementById("stage-body")) return;
    state.vnc.status = "connecting";
    state.vnc.rfb = null;
    syncStage(true);
    const target = document.getElementById("vnc-target");
    if (!target) {
      cleanupVNC();
      syncStage(true);
      return;
    }
    const wsScheme = window.location.protocol === "https:" ? "wss" : "ws";
    const wsUrl = `${wsScheme}://${window.location.host}${display.ws_path || "/ws/vnc"}`;
    let rfb;
    try {
      rfb = new RFB(target, wsUrl, { shared: true, wsProtocols: ["binary"] });
    } catch (error) {
      cleanupVNC();
      syncStage(true);
      showError(error, "The display could not start.");
      return;
    }
    state.vnc.rfb = rfb;
    rfb.scaleViewport = true;
    rfb.resizeSession = false;
    rfb.clipViewport = false;
    rfb.focusOnClick = true;
    rfb.background = "#071321";
    let connectedOnce = false;
    rfb.addEventListener("connect", () => {
      if (state.vnc.rfb !== rfb) return;
      connectedOnce = true;
      state.vnc.status = "connected";
      clipboard.startRefresh();
      updateVncOverlay();
      refreshRuntimeCard();
      refreshRuntimeLivePanel(true);
      const canvasTarget = document.getElementById("vnc-target");
      if (canvasTarget) canvasTarget.focus?.({ preventScroll: true });
    });
    rfb.addEventListener("clipboard", (event) => {
      if (state.vnc.rfb !== rfb) return;
      clipboard.onDisplayClipboard(event);
    });
    rfb.addEventListener("disconnect", (event) => {
      if (state.vnc.rfb !== rfb) return;
      const clean = Boolean(event.detail?.clean);
      cleanupVNC();
      syncStage(true);
      refreshRuntimeCard();
      refreshRuntimeLivePanel(true);
      if (!clean && connectedOnce) {
        toast("The Mac display disconnected. Check that the Mac is still on and screen sharing is enabled.", "warn");
      } else if (!clean && !connectedOnce) {
        toast("Could not open the Mac display. Check the connection in Runtime and try again.", "error");
      }
      refreshOverview({ silent: true });
    });
    rfb.addEventListener("credentialsrequired", async () => {
      if (state.vnc.rfb !== rfb) return;
      const password = await askPassword();
      if (state.vnc.rfb !== rfb) return;
      if (password === null) {
        try { rfb.disconnect(); } catch { /* ignore */ }
      } else {
        rfb.sendCredentials({ password });
      }
    });
    rfb.addEventListener("securityfailure", (event) => {
      const reason = event.detail?.reason ? `: ${event.detail.reason}` : ".";
      toast(`VNC security check failed${reason}`, "error");
    });
  }

  async function toggleVncFullscreen() {
    const card = document.getElementById("stage-card");
    try {
      if (!document.fullscreenElement) {
        await (card || document.documentElement).requestFullscreen?.();
      } else {
        await document.exitFullscreen?.();
      }
    } catch {
      toast("Fullscreen is not available in this browser.", "warn");
    }
  }

  function askPassword() {
    return new Promise((resolve) => {
      passwordResolve = resolve;
      openModal(
        modalShell({
          title: "This Mac needs a password",
          subtitle: "Screen Sharing on the Mac asked for a password. It is sent only to that Mac through VNC.",
          size: "modal-xs",
          body: `
          <form id="password-form" class="password-field">
            <label for="vnc-password">Screen sharing password</label>
            <input class="input" id="vnc-password" name="password" type="password" autocomplete="off" autofocus>
          </form>`,
          footer: `
          <button class="btn btn-ghost" type="button" data-action="close-modal">Cancel</button>
          <button class="btn btn-primary" type="submit" form="password-form">${icon("plug")}Connect</button>`,
        }),
        {
          type: "password",
          dismissible: true,
          onClose: () => {
            const pending = passwordResolve;
            passwordResolve = null;
            if (pending) pending(null);
          },
        }
      );
    });
  }

  function submitPasswordForm(event) {
    event.preventDefault();
    const input = document.getElementById("vnc-password");
    if (!input) return;
    const value = input.value;
    const pending = passwordResolve;
    passwordResolve = null;
    closeModal({ force: true });
    if (pending) pending(value);
  }

  return {
    stageCardHtml,
    syncStage,
    cleanupVNC,
    connectVNC,
    disconnectVNC,
    toggleVncFullscreen,
    submitPasswordForm,
  };
}
