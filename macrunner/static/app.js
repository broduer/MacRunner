import RFB from "./vendor/novnc/core/rfb.js";
import { createClipboardController } from "./clipboard.js";

const ROUTES = ["overview", "library", "runtime", "guide"];
const ICON_PATHS = {
  overview: '<rect x="3.5" y="3.5" width="7" height="7" rx="2"/><rect x="13.5" y="3.5" width="7" height="7" rx="2"/><rect x="3.5" y="13.5" width="7" height="7" rx="2"/><rect x="13.5" y="13.5" width="7" height="7" rx="2"/>',
  library: '<rect x="4" y="3" width="16" height="18" rx="3"/><path d="M8 8h8M8 12h8M8 16h5"/>',
  runtime: '<rect x="3" y="4" width="18" height="12" rx="2.5"/><path d="M8 20h8M12 16v4"/>',
  guide: '<path d="M4 5.5A2.5 2.5 0 0 1 6.5 3H12v17H6.5A2.5 2.5 0 0 0 4 22V5.5Z"/><path d="M20 5.5A2.5 2.5 0 0 0 17.5 3H12v17h5.5A2.5 2.5 0 0 1 20 22V5.5Z"/>',
  install: '<path d="M12 4v11M7.5 10.5 12 15l4.5-4.5"/><path d="M4 16v2.5A1.5 1.5 0 0 0 5.5 20h13a1.5 1.5 0 0 0 1.5-1.5V16"/>',
  upload: '<path d="M12 16V4M7.5 8.5 12 4l4.5 4.5"/><path d="M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3"/>',
  download: '<path d="M12 4v11M7.5 10.5 12 15l4.5-4.5"/><path d="M4 15v3a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-3"/>',
  play: '<path d="M8 5.5v13l10.5-6.5L8 5.5Z" fill="currentColor" stroke="none"/>',
  stop: '<rect x="6.5" y="6.5" width="11" height="11" rx="2" fill="currentColor" stroke="none"/>',
  trash: '<path d="M4 7h16M9 7V4.8A.8.8 0 0 1 9.8 4h4.4a.8.8 0 0 1 .8.8V7M6.5 7l.8 12a1.5 1.5 0 0 0 1.5 1.4h6.4a1.5 1.5 0 0 0 1.5-1.4l.8-12M10 11v5.5M14 11v5.5"/>',
  refresh: '<path d="M20 11a8 8 0 0 0-14.7-3.8L4 9M4 4v5h5M4 13a8 8 0 0 0 14.7 3.8L20 15M20 20v-5h-5"/>',
  check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
  alert: '<path d="M12 4 3 19.5h18L12 4Z"/><path d="M12 10v4.5M12 17.2v.2"/>',
  x: '<path d="M6 6l12 12M18 6 6 18"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5M12 8v.2"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="m16 16 4.5 4.5"/>',
  external: '<path d="M14 4h6v6M20 4l-9 9M18 14v4.5a1.5 1.5 0 0 1-1.5 1.5h-11A1.5 1.5 0 0 1 4 18.5v-11A1.5 1.5 0 0 1 5.5 6H10"/>',
  copy: '<rect x="8" y="8" width="12" height="12" rx="2.5"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/>',
  folder: '<path d="M3.5 7.5A2.5 2.5 0 0 1 6 5h4l2 2.5h6A2.5 2.5 0 0 1 20.5 10v7A2.5 2.5 0 0 1 18 19.5H6A2.5 2.5 0 0 1 3.5 17V7.5Z"/>',
  file: '<path d="M7 3.5h7l4 4V20a1 1 0 0 1-1 1H7a1 1 0 0 1-1-1V4.5a1 1 0 0 1 1-1Z"/><path d="M14 3.5v4h4"/>',
  fullscreen: '<path d="M8.5 4H4v4.5M15.5 4H20v4.5M8.5 20H4v-4.5M15.5 20H20v-4.5"/>',
  power: '<path d="M12 3v8M7 6.5a8 8 0 1 0 10 0"/>',
  lock: '<rect x="5" y="10.5" width="14" height="10" rx="2.5"/><path d="M8 10.5V8a4 4 0 0 1 8 0v2.5"/>',
  plug: '<path d="M9 3v5M15 3v5M6 8h12v3a6 6 0 0 1-12 0V8ZM12 17v4"/>',
  arrow: '<path d="M5 12h14M13 6l6 6-6 6"/>',
  chevron: '<path d="m9 6 6 6-6 6"/>',
  key: '<circle cx="8" cy="15" r="4"/><path d="m11 12 8-8M16 7l3 3M14 9l2.5 2.5"/>',
  desktop: '<rect x="3" y="4" width="18" height="12" rx="2.5"/><path d="M9 20h6M12 16v4"/>',
  server: '<rect x="4" y="4" width="16" height="6" rx="2"/><rect x="4" y="14" width="16" height="6" rx="2"/><path d="M8 7h.01M8 17h.01"/>',
  bolt: '<path d="M13 3 5 13.5h6L10 21l8-10.5h-6L13 3Z"/>',
  globe: '<circle cx="12" cy="12" r="9"/><path d="M3.5 12h17M12 3c2.5 2.5 3.8 5.5 3.8 9s-1.3 6.5-3.8 9c-2.5-2.5-3.8-5.5-3.8-9S9.5 5.5 12 3Z"/>',
};

const TILE_PALETTES = [
  ["#d5e6ff", "#eff5ff", "#164b85"],
  ["#ffe1d4", "#fff4ee", "#984224"],
  ["#d6f3e8", "#f0fbf6", "#0d6850"],
  ["#e9e1ff", "#f7f3ff", "#5538ab"],
  ["#ffe9bd", "#fff8e6", "#855707"],
  ["#d4eff7", "#eefafd", "#125e77"],
  ["#ffdae6", "#fff2f6", "#943252"],
];

const CATEGORY_LABELS = {
  productivity: "Productivity",
  "developer-tools": "Developer tools",
  graphicsdesign: "Design",
  graphicsanddesign: "Design",
  video: "Video",
  music: "Music",
  photography: "Photography",
  "social-networking": "Social",
  utilities: "Utilities",
  games: "Games",
  finance: "Finance",
  business: "Business",
  education: "Education",
  entertainment: "Entertainment",
  news: "News",
  medical: "Medical",
  reference: "Reference",
  shopping: "Shopping",
  sports: "Sports",
  travel: "Travel",
  weather: "Weather",
  lifestyle: "Lifestyle",
  book: "Books",
  arcadegames: "Games",
  boardgames: "Games",
  cardgames: "Games",
  puzzle: "Puzzles",
  actiongames: "Games",
  strategygames: "Games",
};

const state = {
  route: "overview",
  overview: null,
  overviewRecheckBusy: false,
  settings: null,
  doctor: null,
  doctorLoading: false,
  loading: true,
  bootError: null,
  vnc: { status: "idle", rfb: null },
  autoConnectDone: false,
  stageSig: "",
  library: { query: "", sort: "recent" },
  settingsDirty: false,
  formMode: "qemu",
  busy: new Set(),
  qemuCommand: null,
  qemuLog: null,
  install: { jobs: [], running: false, cancelRequested: false, activeXhr: null, currentSessionId: null, cancellable: false },
  installLogs: [],
  preflight: { result: null, history: [], allAppsHistory: [], allAppsSelected: -1, apps: [], appId: "", loading: false, running: false, pendingAllAppsReport: false, error: "" },
  bundlePreview: { data: null, loading: false, error: "", folder: "" },
  installQueue: { items: [], active: false, loading: false, loaded: false, error: "" },
  launch: null,
  modal: null,
  lastFocus: null,
  pollFailures: 0,
  vmSetup: null,
  vmSetupForm: null,
  vmSetupError: "",
  vmSetupImportPath: "",
  setupTimer: null,
  sshKey: null,
  backups: null,
  backupsTotal: 0,
  backupsStorage: null,
  backupsDir: "",
  backupsLoading: false,
  backupsError: "",
  backupsOperation: null,
  backupsTimer: null,
  backupsPollBusy: false,
  backupsNotifiedKey: "",
  disk: null,
  diskLoading: false,
  diskBusy: "",
  diskError: "",
  diskResult: null,
  diskResizeGb: null,
  transfer: { busy: false, mode: "", progress: 0, text: "", error: "", result: "", folder: "MacRunner", remotePath: "" },
  macApps: { loading: false, loaded: false, apps: [], query: "", selected: "", busy: false, listError: "", returnError: "", returnLogId: "", returnToInstall: false, truncated: false, succeeded: false },
  storage: null,
  storageLoading: false,
  storageBusy: false,
  storageError: "",
  storageSelected: null,
};

const clipboard = createClipboardController({
  api,
  icon,
  toast,
  showError,
  getConnection: () => state.vnc,
  hasModal: () => Boolean(state.modal),
});

/* ---------- Small helpers ---------- */

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function icon(name, cls = "") {
  return `<svg class="icon ${cls}" viewBox="0 0 24 24" aria-hidden="true">${ICON_PATHS[name] || ""}</svg>`;
}

function fmtBytes(size) {
  const value = Number(size);
  if (!Number.isFinite(value) || value < 0) return "Unknown size";
  if (value < 1024) return `${Math.round(value)} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let current = value / 1024;
  let index = 0;
  while (current >= 1024 && index < units.length - 1) {
    current /= 1024;
    index += 1;
  }
  return `${current >= 100 ? current.toFixed(0) : current.toFixed(1)} ${units[index]}`;
}

function fmtDate(iso) {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });
}

function fmtDateTime(iso) {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  return date.toLocaleString(undefined, { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" });
}

function titleCase(text) {
  return String(text || "").replace(/[-_]+/g, " ").replace(/\b\w/g, (char) => char.toUpperCase());
}

function normalizeKey(value) {
  return String(value || "").toLowerCase().replace(/[^a-z0-9]+/g, "");
}

function categoryLabel(app) {
  const raw = String(app.category || "");
  if (!raw) return "";
  const last = raw.split(".").pop() || "";
  return CATEGORY_LABELS[normalizeKey(last)] || titleCase(last);
}

function isBusy(key) {
  return state.busy.has(key);
}

function backupOperationActive(operation = state.backupsOperation) {
  return Boolean(operation && (operation.status === "running" || operation.status === "canceling"));
}

function backupOperationKey(operation) {
  if (!operation) return "";
  if (operation.id) return String(operation.id);
  return [operation.action, operation.started_at, operation.backup_id || operation.label || ""].join(":");
}

function backupOpBusy() {
  return isBusy("create-backup") || isBusy("restore-backup") || backupOperationActive();
}

function setBusy(key, value) {
  if (value) state.busy.add(key);
  else state.busy.delete(key);
}

async function api(path, options = {}) {
  const headers = { Accept: "application/json", ...(options.headers || {}) };
  let body;
  if (options.json !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(options.json);
  }
  let response;
  try {
    response = await fetch(path, { method: options.method || "GET", headers, body, cache: "no-store" });
  } catch {
    const error = new Error("MacRunner could not reach its local server. Is it still running?");
    error.code = "network";
    throw error;
  }
  let data = null;
  try {
    data = await response.json();
  } catch {
    data = null;
  }
  if (!response.ok) {
    const error = new Error(data?.error?.message || `The request failed (HTTP ${response.status}).`);
    error.code = data?.error?.code || "error";
    error.status = response.status;
    error.detail = data?.error?.detail || "";
    error.data = data?.error?.data || null;
    error.logId = error.data?.log_id || "";
    throw error;
  }
  return data;
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function copyText(text) {
  try {
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fall through to the older copy path.
  }
  try {
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    return ok;
  } catch {
    return false;
  }
}

/* ---------- Toasts ---------- */

function toast(message, kind = "info", timeout = null) {
  const root = document.getElementById("toast-root");
  if (!root) return;
  const node = document.createElement("div");
  node.className = `toast is-${kind}`;
  node.setAttribute("role", kind === "error" ? "alert" : "status");
  const iconName = kind === "success" ? "check" : kind === "error" ? "alert" : kind === "warn" ? "alert" : "info";
  node.innerHTML = `<span class="toast-icon">${icon(iconName, "icon-sm")}</span><span class="toast-text"></span><button class="toast-close" type="button" aria-label="Dismiss message">${icon("x")}</button>`;
  node.querySelector(".toast-text").textContent = message;
  let timer = null;
  const dismiss = () => {
    if (!node.isConnected || node.classList.contains("is-leaving")) return;
    if (timer) clearTimeout(timer);
    node.classList.add("is-leaving");
    setTimeout(() => node.remove(), 190);
  };
  node.querySelector(".toast-close").addEventListener("click", dismiss);
  root.appendChild(node);
  timer = setTimeout(dismiss, timeout ?? (kind === "error" ? 8500 : 5000));
  while (root.children.length > 4) root.firstElementChild.remove();
}

function showError(error, fallback = "Something went wrong.") {
  const message = error?.message || fallback;
  toast(message, "error");
}

/* ---------- App icons and metadata ---------- */

function tileStyle(name) {
  let hash = 0;
  for (const char of String(name || "app")) hash = (hash * 31 + char.codePointAt(0)) >>> 0;
  const [a, b, ink] = TILE_PALETTES[hash % TILE_PALETTES.length];
  return `--tile-a:${a};--tile-b:${b};--tile-ink:${ink}`;
}

function iconUrl(app) {
  const version = `${app.icon_file || ""}-${app.updated_at || ""}`;
  return `/api/apps/${encodeURIComponent(app.id)}/icon?v=${encodeURIComponent(version)}`;
}

function appIcon(app, sizeClass = "") {
  const first = Array.from(String(app.name || "?").trim())[0] || "?";
  const fallback = `<span class="app-icon-letter" aria-hidden="true">${esc(first.toUpperCase())}</span>`;
  const img = app.icon_file ? `<img data-app-icon src="${iconUrl(app)}" alt="" loading="lazy">` : "";
  return `<span class="app-icon ${sizeClass}" style="${tileStyle(app.name)}" aria-hidden="true">${fallback}${img}</span>`;
}

function bindAppIcons(root = document) {
  root.querySelectorAll("img[data-app-icon]").forEach((img) => {
    if (img.dataset.bound) return;
    img.dataset.bound = "1";
    const holder = img.closest(".app-icon");
    const loaded = () => holder?.classList.add("is-loaded");
    const failed = () => {
      holder?.classList.remove("is-loaded");
      img.remove();
    };
    img.addEventListener("load", loaded);
    img.addEventListener("error", failed);
    if (img.complete) {
      if (img.naturalWidth > 0) loaded();
      else failed();
    }
  });
}

function archBadges(app) {
  const archs = Array.isArray(app.architectures) ? app.architectures.map(String) : [];
  if (!archs.length) return `<span class="tag">Architecture unknown</span>`;
  const hasArm = archs.some((a) => a === "arm64" || a === "arm64e");
  const hasIntel = archs.includes("x86_64");
  const badges = [];
  if (hasArm && hasIntel) {
    badges.push(`<span class="tag tag-universal">Universal</span>`);
    return badges.join("");
  }
  if (hasArm) {
    const label = archs.includes("arm64e") && !archs.includes("arm64") ? "Apple Silicon · arm64e" : "Apple Silicon";
    badges.push(`<span class="tag tag-arm">${label}</span>`);
  }
  if (hasIntel) badges.push(`<span class="tag tag-intel">Intel · x86_64</span>`);
  for (const arch of archs) {
    if (!["arm64", "arm64e", "x86_64"].includes(arch)) badges.push(`<span class="tag">${esc(arch)}</span>`);
  }
  return badges.join("");
}

function parseMacVersion(value) {
  const match = String(value || "").trim().match(/^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?/);
  if (!match) return null;
  return [Number(match[1]), Number(match[2] || 0), Number(match[3] || 0)];
}

function compareMacVersions(left, right) {
  for (let index = 0; index < 3; index += 1) {
    if (left[index] !== right[index]) return left[index] < right[index] ? -1 : 1;
  }
  return 0;
}

function compatibility(app, runtime) {
  const onlineVersion = runtime?.online ? runtime.macos?.version : "";
  const minVersion = parseMacVersion(app.min_macos);
  const currentVersion = parseMacVersion(onlineVersion);
  if (minVersion && currentVersion && compareMacVersions(currentVersion, minVersion) < 0) {
    return {
      level: "error",
      short: "Needs newer macOS",
      message: `This app needs macOS ${app.min_macos} or newer. The connected Mac has macOS ${onlineVersion}.`,
      blocked: true,
    };
  }
  const archs = Array.isArray(app.architectures) ? app.architectures : [];
  const macArch = runtime?.online ? runtime.macos?.arch : "";
  if (!archs.length || !["arm64", "x86_64"].includes(macArch)) return { level: "unknown", message: "", blocked: false };
  if (macArch === "x86_64") {
    if (archs.some((a) => a === "x86_64" || a === "i386")) return { level: "ok", message: "", blocked: false };
    return {
      level: "error",
      short: "Needs Apple Silicon",
      message: "This app is built for Apple Silicon only. The connected Mac has an Intel CPU.",
      blocked: true,
    };
  }
  if (archs.some((a) => ["arm64", "arm64e", "universal"].includes(a))) return { level: "ok", message: "", blocked: false };
  if (archs.some((a) => a === "x86_64" || a === "i386")) {
    return {
      level: "warn",
      message: "Intel app. It needs Rosetta 2 on an Apple Silicon Mac.",
      blocked: false,
    };
  }
  return { level: "unknown", message: "", blocked: false };
}

function appMetaTags(app) {
  const tags = [archBadges(app)];
  if (app.min_macos) tags.push(`<span class="tag">macOS ${esc(app.min_macos)}+</span>`);
  tags.push(`<span class="tag">${esc(fmtBytes(app.size_bytes))}</span>`);
  return tags.join("");
}

function findApp(id) {
  return (state.overview?.apps || []).find((app) => app.id === id) || null;
}

function runtimeModeLabel(mode) {
  return mode === "qemu" ? "Managed VM (QEMU)" : "Remote Mac";
}

function runtimeStatusClass(runtime) {
  if (!runtime) return "is-off";
  if (runtime.online) return "is-ok";
  if (runtime.mode === "qemu" && runtime.vm?.running) return "is-warn";
  return "is-off";
}

function runtimeShortReason(runtime) {
  if (!runtime) return "Loading runtime…";
  if (runtime.online) return `macOS ${runtime.macos?.version || ""} on ${runtime.macos?.arch || "Mac"}`.trim();
  return runtime.reason || "Not connected.";
}

/* ---------- Sidebar and navigation state ---------- */

function updateSidebar() {
  const mini = document.getElementById("runtime-mini");
  const runtime = state.overview?.runtime;
  if (mini) {
    if (!runtime) {
      mini.innerHTML = `<span class="skeleton-line w-60"></span><span class="skeleton-line w-80"></span>`;
    } else {
      let dot = "off";
      if (runtime.online) dot = "online";
      else if (runtime.mode === "qemu" && runtime.vm?.running) dot = "warn";
      mini.innerHTML = `
        <span class="runtime-mini-top"><span class="dot ${dot}"></span><span>${esc(runtime.summary)}</span></span>
        <span class="runtime-mini-detail">${esc(runtimeShortReason(runtime))}</span>
        <span class="runtime-mini-mode">${esc(runtimeModeLabel(runtime.mode))}</span>`;
    }
  }
  const version = document.getElementById("sidebar-version");
  if (version) version.textContent = state.overview ? `MacRunner v${state.overview.version}` : "MacRunner";
  const count = state.overview?.apps?.length ?? 0;
  const badge = document.getElementById("nav-library-count");
  if (badge) {
    badge.hidden = count === 0;
    badge.textContent = String(count);
  }
}

function updateNav() {
  document.querySelectorAll("[data-route-link]").forEach((link) => {
    if (link.dataset.routeLink === state.route) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
}

/* ---------- Stage and runtime summary ---------- */

const LOGO_MARK = `<svg viewBox="0 0 64 64" aria-hidden="true"><rect width="64" height="64" rx="17" fill="rgba(255,255,255,.14)"/><path d="M17 45V21l15 13 15-13v24" fill="none" stroke="#fff" stroke-width="6.5" stroke-linecap="round" stroke-linejoin="round"/><circle cx="47.5" cy="17.5" r="5" fill="#FFB454"/></svg>`;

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
    if (force || sig !== state.stageSig) {
      state.stageSig = sig;
      renderStageBody();
    }
  } else {
    state.stageSig = sig;
    if (force) renderStageBody();
    syncVncOverlay();
  }
  renderStageHeader();
}

function updateVncOverlay() {
  syncVncOverlay();
  renderStageHeader();
}

function runtimeCardInner() {
  const runtime = state.overview?.runtime;
  if (!runtime) {
    return `<div class="card-head"><div><h2>Your Mac</h2><p class="card-kicker">Runtime status</p></div></div><div class="runtime-headline">Checking the runtime…</div>`;
  }
  const pillClass = runtimeStatusClass(runtime);
  const pillDot = runtime.online ? "online" : runtime.mode === "qemu" && runtime.vm.running ? "warn" : "off";
  let headline = runtime.summary;
  let reason = runtime.reason;
  if (runtime.online) {
    const mac = runtime.macos;
    headline = `macOS ${mac.version || "Mac"} · ${mac.arch || "unknown CPU"}`;
    reason = `Connected to ${mac.hostname || "the Mac"}. Apps open there and appear in the display.`;
  }
  const ssh = runtime.ssh || {};
  const vm = runtime.vm || {};
  const mode = runtime.mode;
  let modeAction = "";
  const startBusy = isBusy("start-vm");
  const stopBusy = isBusy("stop-vm");
  const testBusy = isBusy("test-runtime");
  const backupBusy = backupOpBusy();
  if (mode === "qemu") {
    const setup = vm.setup || {};
    if (vm.running) {
      modeAction = `<button class="btn btn-danger-soft" type="button" data-action="stop-vm" ${stopBusy ? "disabled" : ""}${stopBusy ? "" : ` title="Ask macOS to shut down cleanly. MacRunner forces the VM to stop if macOS does not exit in time."`}>${stopBusy ? `<span class="spinner"></span>Shutting down…` : `${icon("stop")}Stop VM`}</button>`;
    } else if (setup.running) {
      modeAction = `<button class="btn btn-primary" type="button" data-action="open-vm-setup">${icon("bolt")}View setup progress</button>`;
    } else if (!vm.setup_ready) {
      modeAction = `<button class="btn btn-primary" type="button" data-action="open-vm-setup" ${backupBusy ? "disabled" : ""}>${icon("bolt")}Prepare macOS VM</button>`;
    } else {
      modeAction = `<button class="btn btn-primary" type="button" data-action="start-vm" ${startBusy || backupBusy ? "disabled" : ""}>${startBusy ? `<span class="spinner"></span>Starting…` : `${icon("play")}Start VM`}</button>`;
    }
  } else {
    modeAction = `<button class="btn btn-primary" type="button" data-action="test-runtime" ${testBusy ? "disabled" : ""}>${testBusy ? `<span class="spinner"></span>Testing…` : `${icon("plug")}Test connection`}</button>`;
  }
  const connection = ssh.configured ? `${ssh.user}@${ssh.host}:${ssh.port}` : "Not configured";
  const vmStateText = vm.running ? `Running${vm.pid ? ` · PID ${esc(vm.pid)}` : ""}` : vm.setup?.running ? "Setting up…" : vm.setup_ready ? "Stopped" : "Not set up";
  const vmRow = mode === "qemu"
    ? `<div class="meta-row"><dt>Virtual machine</dt><dd>${vmStateText}</dd></div>`
    : `<div class="meta-row"><dt>SSH login</dt><dd>${ssh.key_configured ? `Key · ${esc(ssh.key_name || "configured")}` : "Agent or default key"}</dd></div>`;
  return `
    <div class="card-head">
      <div><h2>Your Mac</h2><p class="card-kicker">${esc(runtimeModeLabel(mode))}</p></div>
      <span class="status-pill ${pillClass}"><span class="dot ${pillDot}"></span>${esc(runtime.summary)}</span>
    </div>
    <div class="runtime-headline">${esc(headline)}</div>
    <p class="runtime-reason">${esc(reason)}</p>
    <dl class="meta-list">
      <div class="meta-row"><dt>Connection</dt><dd>${esc(connection)}</dd></div>
      ${vmRow}
      ${mode === "qemu" ? `<div class="meta-row"><dt>Apple OSK</dt><dd>${vm.osk_configured ? "Configured" : "Not set"}</dd></div>` : ""}
      <div class="meta-row"><dt>Display</dt><dd>${runtime.display.ready ? (state.vnc.status === "connected" ? "Connected" : "Ready") : String(runtime.display?.reason || "").startsWith("Open the display") ? "On demand" : "Not ready"}</dd></div>
    </dl>
    <div class="card-actions">
      ${modeAction}
      <a class="btn btn-ghost" href="#/runtime">Runtime settings</a>
    </div>`;
}

function runtimeCardSignature() {
  const runtime = state.overview?.runtime;
  return JSON.stringify([
    runtime?.mode, runtime?.online, runtime?.summary, runtime?.reason, runtime?.macos, runtime?.ssh,
    runtime?.vm?.running, runtime?.vm?.pid, runtime?.vm?.setup_ready, runtime?.vm?.setup?.running,
    runtime?.vm?.osk_configured, runtime?.display?.ready, state.vnc.status,
    isBusy("start-vm"), isBusy("stop-vm"), isBusy("test-runtime"), backupOpBusy(),
  ]);
}

function refreshRuntimeCard() {
  const card = document.getElementById("runtime-summary-card");
  if (!card) return;
  const sig = runtimeCardSignature();
  if (card.dataset.sig === sig) return;
  card.dataset.sig = sig;
  card.innerHTML = runtimeCardInner();
}

/* ---------- Local macOS VM setup ---------- */

function setupIsActive(setup) {
  return Boolean(setup?.running) || setup?.status === "running" || setup?.status === "canceling";
}

function setupIsComplete(setup) {
  return Boolean(setup?.ready) && setup?.status === "done";
}

const VM_SETUP_MODAL = {
  title: "Prepare macOS VM",
  subtitle: "MacRunner gets QEMU, OpenCore, and Apple's recovery image, builds the boot disk, creates the macOS disk, and sets up the Apple OSK.",
};

function vmSetupModalConfig() {
  return { ...VM_SETUP_MODAL, body: vmSetupModalBody(), footer: vmSetupModalFooter(), size: "modal-lg" };
}

function labelForMacosVersion(id) {
  const versions = state.vmSetup?.macos_versions || [];
  const found = versions.find((item) => item.id === id);
  return found ? `${found.label} (${found.version})` : id ? titleCase(id) : "";
}

function ensureVmSetupForm() {
  const setup = state.vmSetup || {};
  const ids = (setup.macos_versions || []).map((item) => item.id);
  const fallback = setup.current_macos_version || setup.macos_version || setup.default_macos_version || "sonoma";
  const safeVersion = ids.includes(fallback) ? fallback : ids[0] || "sonoma";
  const baselineDisk = Number(setup.disk_gb) || Number(setup.default_disk_gb) || 80;
  if (!state.vmSetupForm) {
    state.vmSetupForm = { macos_version: safeVersion, disk_gb: baselineDisk, force: false };
  } else {
    if (!ids.includes(state.vmSetupForm.macos_version)) state.vmSetupForm.macos_version = safeVersion;
    if (!Number.isFinite(Number(state.vmSetupForm.disk_gb)) || Number(state.vmSetupForm.disk_gb) <= 0) state.vmSetupForm.disk_gb = baselineDisk;
  }
  return state.vmSetupForm;
}

function vmSetupPercent(step) {
  const progress = step?.progress;
  if (!progress || !progress.total) return null;
  return Math.max(0, Math.min(100, Math.round((Number(progress.done) / Number(progress.total)) * 100)));
}

function vmSetupStepsHtml(setup, { compact = false } = {}) {
  const steps = setup?.steps || [];
  if (!steps.length) return "";
  return `<ol class="setup-steps ${compact ? "is-compact" : ""}">${steps.map((step) => {
    let stateIcon = `<span class="setup-step-icon"><span class="setup-step-dot"></span></span>`;
    if (step.status === "done") stateIcon = `<span class="setup-step-icon is-done">${icon("check")}</span>`;
    else if (step.status === "active") stateIcon = `<span class="setup-step-icon is-active"><span class="spinner"></span></span>`;
    else if (step.status === "error") stateIcon = `<span class="setup-step-icon is-error">${icon("x")}</span>`;
    else if (step.status === "canceled") stateIcon = `<span class="setup-step-icon is-canceled">${icon("x")}</span>`;
    const pct = vmSetupPercent(step);
    let bar = "";
    if (step.status === "active") {
      bar = pct !== null ? `<div class="progress"><span style="width:${pct}%"></span></div>` : `<div class="progress is-indeterminate"><span></span></div>`;
    }
    const message = step.status === "pending" ? "" : step.message || "";
    const detail = step.status === "done" && step.detail ? `<span class="setup-step-detail" title="${esc(step.detail)}">${esc(step.detail)}</span>` : "";
    const badge = step.status === "done" ? `<span class="setup-step-badge">Done</span>` : step.status === "error" ? `<span class="setup-step-badge is-error">Failed</span>` : step.status === "canceled" ? `<span class="setup-step-badge">Canceled</span>` : step.status === "active" ? `<span class="setup-step-badge is-active">${pct !== null ? `${pct}%` : "Working"}</span>` : "";
    return `<li class="setup-step is-${esc(step.status)}">${stateIcon}<div class="setup-step-main"><div class="setup-step-top"><strong>${esc(step.label)}</strong>${badge}</div>${message ? `<span class="setup-step-msg">${esc(message)}</span>` : ""}${bar}${detail}</div></li>`;
  }).join("")}</ol>`;
}

function setupPillHtml(setup) {
  if (!setup) return `<span class="status-pill is-off"><span class="dot off"></span>Not checked</span>`;
  if (setupIsActive(setup)) return `<span class="status-pill is-warn"><span class="dot busy"></span>${setup.status === "canceling" ? "Stopping" : "Setting up"}</span>`;
  if (setupIsComplete(setup)) return `<span class="status-pill is-ok"><span class="dot"></span>Ready</span>`;
  if (setup.status === "error") return `<span class="status-pill is-warn"><span class="dot warn"></span>Needs attention</span>`;
  return `<span class="status-pill is-off"><span class="dot off"></span>Not set up</span>`;
}

function activeSetupStepMessage(setup) {
  const active = (setup?.steps || []).find((step) => step.status === "active");
  return active?.message || setup?.message || "Working…";
}

function setupActiveBannerHtml(setup) {
  return `<div class="setup-banner is-active"><span class="spinner"></span><div><strong>${setup.status === "canceling" ? "Stopping the setup…" : "Setting up your macOS VM"}</strong><span>${esc(activeSetupStepMessage(setup))}</span></div></div>`;
}

function setupErrorHtml(setup) {
  return `<div class="form-error" role="alert">${icon("alert")}<span>${esc(setup.message || "The VM setup stopped.")}</span></div>`;
}

function setupCancelButtonHtml(setup) {
  const canceling = setup.status === "canceling" || isBusy("cancel-setup");
  return `<button class="btn btn-danger-soft" type="button" data-action="cancel-vm-setup" ${canceling ? "disabled" : ""}>${canceling ? `<span class="spinner"></span>Stopping…` : `${icon("stop")}Cancel setup`}</button>`;
}

function setupPreflightHtml(preflight, { ready = false } = {}) {
  const checks = (preflight?.checks || []).filter((check) => check.status === "fail" || check.status === "warn");
  if (!checks.length) return "";
  const blockers = checks.filter((check) => check.status === "fail").length;
  const title = blockers ? (ready ? "Setup is ready; check these before the next setup" : "Setup needs attention") : "Setup checks";
  const note = blockers
    ? (ready ? "Your VM files are ready. Fix the failed check before you run setup again." : "Fix the failed check before setup can start.")
    : "Warnings do not stop setup.";
  return `
    <div class="setup-preflight">
      <div class="setup-preflight-head">${icon(blockers ? "alert" : "info", "icon-sm")}<strong>${esc(title)}</strong><span>${esc(note)}</span></div>
      <ul class="setup-preflight-list">
        ${checks.map((check) => `
          <li class="setup-preflight-row is-${esc(check.status)}">
            <span class="setup-preflight-icon" role="img" aria-label="${check.status === "fail" ? "Failed" : "Warning"}">${icon(check.status === "fail" ? "x" : "alert")}</span>
            <div>
              <strong>${esc(check.label)}</strong>
              <span>${esc(check.detail)}</span>
              ${check.fix ? `<span class="setup-preflight-fix">${esc(check.fix)}</span>` : ""}
            </div>
          </li>`).join("")}
      </ul>
    </div>`;
}

function vmSetupFormHtml(setup) {
  const form = ensureVmSetupForm();
  const versions = setup.macos_versions || [];
  const diskValues = [...new Set([64, 80, 128, Number(form.disk_gb)])].filter((value) => Number.isFinite(value) && value > 0).sort((a, b) => a - b);
  const ready = setupIsComplete(setup);
  return `
    <div class="setup-form">
      <fieldset class="setup-version-picker">
        <legend>macOS version</legend>
        <div class="setup-version-grid">
          ${versions.map((version) => `
            <label class="setup-version ${form.macos_version === version.id ? "is-selected" : ""}">
              <input type="radio" name="setup-macos" value="${esc(version.id)}" ${form.macos_version === version.id ? "checked" : ""}>
              <span class="setup-version-card">
                <span class="setup-version-top"><strong>${esc(version.label)}</strong><span class="setup-version-num">${esc(version.version)}</span></span>
                <span class="setup-version-note">${version.recommended ? "Recommended. The best match for most Intel Mac apps." : version.id === "sequoia" ? "Newer release. Pick it when an app asks for macOS 15." : "Newest release. Pick it when an app asks for macOS 26."}</span>
                ${version.recommended ? `<span class="setup-version-badge">Recommended</span>` : ""}
              </span>
            </label>`).join("")}
        </div>
      </fieldset>
      <div class="field-grid setup-disk-row">
        <div class="field">
          <label for="setup-disk-gb">New disk size</label>
          <select class="input" id="setup-disk-gb" ${ready ? "disabled" : ""}>
            ${diskValues.map((gb) => `<option value="${gb}" ${Number(form.disk_gb) === gb ? "selected" : ""}>${gb} GB</option>`).join("")}
          </select>
          <span class="hint">${ready ? "Your existing macOS disk is kept. This size applies only after you move that disk away." : "A QEMU disk starts small and grows with macOS. An existing disk is always kept."}</span>
        </div>
        <div class="field">
          <label>MacRunner prepares</label>
          <ul class="setup-included">
            <li>${icon("check")}QEMU for Windows</li>
            <li>${icon("check")}OpenCore 1.0.8 with Lilu, VirtualSMC, and WhateverGreen</li>
            <li>${icon("check")}Apple recovery image for ${esc(labelForMacosVersion(form.macos_version) || "macOS")}</li>
            <li>${icon("check")}macOS disk and a default Apple OSK</li>
          </ul>
        </div>
      </div>
      <label class="checkbox-field"><input type="checkbox" id="setup-force" ${form.force ? "checked" : ""}> <span>Download QEMU, OpenCore, and the recovery image again. Your existing macOS disk is kept.</span></label>
    </div>
    <div class="setup-import">
      <div class="setup-import-head">
        <strong>Already have VM files?</strong>
        <span>Use an existing MacRunner data folder or VM folder on this PC. MacRunner uses the files in place and does not download anything.</span>
      </div>
      <div class="setup-import-row">
        <label class="sr-only" for="setup-import-path">Existing VM folder</label>
        <input class="input mono" id="setup-import-path" type="text" value="${esc(state.vmSetupImportPath || "")}" placeholder="C:\\Users\\you\\MacRunner" autocomplete="off" ${isBusy("import-vm") ? "disabled" : ""}>
        <button class="btn btn-soft" type="button" data-action="import-vm-files" ${isBusy("import-vm") ? "disabled" : ""}>${isBusy("import-vm") ? `<span class="spinner"></span>Importing…` : `${icon("folder")}Import VM files`}</button>
      </div>
      <span class="hint">Needs macOS.qcow2, OpenCore.img, BaseSystem.img, and QEMU/OVMF files. The macOS version selected above is saved for the imported VM.</span>
    </div>`;
}

function vmSetupFactsHtml(setup, { inline = false, versionLabel = "" } = {}) {
  const checks = setup?.checks || {};
  const installer = versionLabel || setup?.macos_label || labelForMacosVersion(setup?.macos_version);
  const recovery = checks.installer_exists ? `Ready · ${esc(fmtBytes(checks.installer_bytes))}` : inline ? "Not ready" : "Missing";
  const disk = checks.disk_exists ? "Ready" : inline ? "Not created" : "Missing";
  return `
        <dl class="setup-facts${inline ? " setup-facts-inline" : ""}">
          <div><dt>Installer</dt><dd>${esc(installer || (inline ? "Not chosen" : "Ready"))}</dd></div>
          <div><dt>Recovery image</dt><dd>${recovery}</dd></div>
          <div><dt>${inline ? "macOS disk" : "Disk"}</dt><dd>${disk}</dd></div>
          <div><dt>Apple OSK</dt><dd>${checks.osk_configured ? "Configured" : "Not set"}</dd></div>
        </dl>`;
}

function vmSetupSuccessHtml(setup) {
  return `
    <div class="setup-success">
      <span class="setup-success-icon">${icon("check")}</span>
      <div class="setup-success-copy">
        <h3>Your macOS VM is ready.</h3>
        <p>Start the VM and connect the display. On the first boot, pick the macOS installer in the OpenCore boot menu, then use macOS Recovery to erase the disk and install macOS. Later boots start the installed macOS.</p>
        ${vmSetupFactsHtml(setup)}
      </div>
    </div>`;
}

function vmSetupModalBody() {
  const setup = state.vmSetup;
  if (!setup) return `<div class="doctor-loading"><span class="spinner"></span>Loading VM setup status…</div>`;
  const active = setupIsActive(setup);
  const ready = setupIsComplete(setup);
  const hasActivity = active || setup.status === "error" || setup.status === "canceled" || (setup.steps || []).some((step) => step.status !== "pending");
  const parts = [];
  if (state.vmSetupError) parts.push(`<div class="form-error" role="alert">${icon("alert")}<span>${esc(state.vmSetupError)}</span></div>`);
  if (active) {
    parts.push(setupActiveBannerHtml(setup));
  } else if (setup.status === "error") {
    parts.push(setupErrorHtml(setup));
  } else if (setup.status === "canceled") {
    parts.push(`<div class="setup-banner"><span class="setup-banner-icon">${icon("info")}</span><div><strong>Setup was canceled</strong><span>${esc(setup.message || "Finished downloads are kept and reused next time.")}</span></div></div>`);
  }
  if (ready) parts.push(vmSetupSuccessHtml(setup));
  const preflightBlock = setupPreflightHtml(setup.preflight, { ready });
  const stepsBlock = `<div class="setup-steps-block"><h3 class="setup-subhead">Setup progress</h3>${vmSetupStepsHtml(setup)}</div>`;
  const optionsBlock = `<div class="setup-options"><h3 class="setup-subhead">${ready ? "Prepare again or change options" : "Choose setup options"}</h3>${vmSetupFormHtml(setup)}${ready ? `<p class="hint setup-hint">Your existing macOS disk and macOS installation are never erased. Changing the version replaces the recovery installer only; “Download everything again” also refreshes QEMU and OpenCore. Open “Setup details, options, and log” above to pick options, then click “Prepare again”.</p>` : `<p class="hint setup-hint">Expect about 1 GB of downloads. Files are stored in your MacRunner data folder. Setup runs in the background, so you can close this window and keep using MacRunner.</p>`}</div>`;
  const logs = setup.logs || [];
  const logBlock = logs.length ? `<details class="advanced"${setup.status === "error" && !active ? " open" : ""}><summary>Setup log</summary><div class="advanced-body"><pre class="code-block is-log">${esc(logs.slice(-40).join("\n"))}</pre></div></details>` : "";
  if (active) {
    parts.push(stepsBlock);
    parts.push(logBlock);
  } else if (ready) {
    parts.push(`<details class="advanced"><summary>Setup details, options, and log</summary><div class="advanced-body setup-details-body">${preflightBlock}${stepsBlock}${optionsBlock}${logBlock}</div></details>`);
  } else {
    if (preflightBlock) parts.push(preflightBlock);
    parts.push(optionsBlock);
    parts.push(stepsBlock);
    if (hasActivity || logs.length) parts.push(logBlock);
  }
  return parts.filter(Boolean).join("");
}

function vmSetupModalFooter() {
  const setup = state.vmSetup;
  if (setupIsActive(setup)) {
    return `<button class="btn btn-ghost" type="button" data-action="close-modal">Close</button>${setupCancelButtonHtml(setup)}`;
  }
  const ready = setupIsComplete(setup);
  if (ready) {
    const vmRunning = Boolean(state.overview?.runtime?.vm?.running);
    if (vmRunning) {
      return `<button class="btn btn-ghost" type="button" data-action="close-modal">Close</button><button class="btn btn-primary" type="button" data-action="connect-from-setup">${icon("play")}Connect display</button>`;
    }
    const busy = isBusy("start-setup");
    return `<button class="btn btn-ghost" type="button" data-action="close-modal">Close</button><button class="btn btn-ghost" type="button" data-action="start-vm-setup" title="Run setup again with the options under Setup details" ${busy ? "disabled" : ""}>${busy ? `<span class="spinner"></span>Starting…` : `${icon("refresh")}Prepare again`}</button><button class="btn btn-primary" type="button" data-action="start-vm-from-setup" ${isBusy("start-vm") ? "disabled" : ""}>${isBusy("start-vm") ? `<span class="spinner"></span>Starting…` : `${icon("play")}Start VM`}</button>`;
  }
  const retry = setup?.status === "error" || setup?.status === "canceled";
  return `<button class="btn btn-ghost" type="button" data-action="close-modal">Close</button><button class="btn btn-primary" type="button" data-action="start-vm-setup" ${isBusy("start-setup") ? "disabled" : ""}>${isBusy("start-setup") ? `<span class="spinner"></span>Starting…` : `${icon("bolt")}${retry ? "Try setup again" : "Prepare macOS VM"}`}</button>`;
}

function renderVmSetupModal() {
  if (!state.modal || state.modal.type !== "vm-setup") return;
  const root = document.getElementById("modal-root");
  if (!root) return;
  const bodyNode = root.querySelector(".modal-body");
  const openDetails = new Set();
  root.querySelectorAll("details").forEach((node, index) => { if (node.open) openDetails.add(index); });
  const scrollTop = bodyNode ? bodyNode.scrollTop : 0;
  root.innerHTML = modalShell(vmSetupModalConfig());
  root.querySelectorAll("details").forEach((node, index) => { if (openDetails.has(index)) node.open = true; });
  const nextBody = root.querySelector(".modal-body");
  if (nextBody) nextBody.scrollTop = scrollTop;
}

function ensureSetupPolling() {
  const running = setupIsActive(state.vmSetup);
  if (running && !state.setupTimer) {
    state.setupTimer = window.setInterval(() => {
      if (!document.hidden) loadVmSetup({ silent: true });
    }, 1000);
  } else if (!running && state.setupTimer) {
    window.clearInterval(state.setupTimer);
    state.setupTimer = null;
  }
}

function syncVmSetupUi() {
  ensureSetupPolling();
  renderVmSetupModal();
  refreshRuntimeSetupCard();
  refreshRuntimeCard();
  refreshRuntimeLivePanel(false);
  syncStage(false);
  updateSidebar();
}

async function handleVmSetupFinished(setup) {
  if (setup.status === "done") toast("Your macOS VM is ready. Start the VM and connect the display.", "success", 7000);
  else if (setup.status === "error") toast(`VM setup stopped: ${setup.message || "Unknown error"}`, "error", 9000);
  else if (setup.status === "canceled") toast("VM setup was canceled. Finished downloads will be reused.", "info", 4000);
  await refreshSettings();
  await refreshOverview({ refresh: true, silent: true });
  loadDoctor({ quiet: true });
  loadCommandPreview();
  if (state.route === "runtime" && !state.settingsDirty) renderRoute({ preserveFocus: true });
  syncLive();
  refreshRuntimeSetupCard(true);
}

async function loadVmSetup({ silent = true } = {}) {
  let data;
  try {
    data = await api("/api/runtime/vm/setup");
  } catch (error) {
    if (!silent) showError(error, "Could not read the VM setup state.");
    return null;
  }
  const wasRunning = Boolean(state.vmSetup?.running);
  state.vmSetup = data;
  if (wasRunning && !data.running) {
    syncVmSetupUi();
    handleVmSetupFinished(data);
    return data;
  }
  syncVmSetupUi();
  return data;
}

async function openVmSetupModal() {
  state.vmSetupError = "";
  state.vmSetupImportPath = "";
  if (!state.vmSetup) await loadVmSetup({ silent: true });
  if (!state.vmSetup) {
    toast("MacRunner could not read the VM setup state. Try again.", "error");
    return;
  }
  ensureVmSetupForm();
  openModal(modalShell(vmSetupModalConfig()), { type: "vm-setup" });
  ensureSetupPolling();
}

async function startVmSetupFromForm() {
  if (isBusy("start-setup")) return;
  const version = document.querySelector('input[name="setup-macos"]:checked')?.value || ensureVmSetupForm().macos_version;
  const diskGb = Number(document.getElementById("setup-disk-gb")?.value || ensureVmSetupForm().disk_gb);
  const force = Boolean(document.getElementById("setup-force")?.checked);
  state.vmSetupForm = { ...ensureVmSetupForm(), macos_version: version, disk_gb: diskGb, force };
  state.vmSetupError = "";
  setBusy("start-setup", true);
  renderVmSetupModal();
  try {
    const data = await api("/api/runtime/vm/setup", { method: "POST", json: { macos_version: version, disk_gb: diskGb, force } });
    state.vmSetup = data.setup;
    ensureSetupPolling();
    await refreshOverview({ silent: true });
    syncVmSetupUi();
    syncLive();
  } catch (error) {
    state.vmSetupError = error.message || "The VM setup could not start.";
    toast(state.vmSetupError, "error");
  } finally {
    setBusy("start-setup", false);
    renderVmSetupModal();
    refreshRuntimeSetupCard();
  }
}

async function importVmFiles() {
  if (isBusy("import-vm")) return;
  const input = document.getElementById("setup-import-path");
  const folder = String(input?.value || state.vmSetupImportPath || "").trim();
  state.vmSetupImportPath = folder;
  if (!folder) {
    state.vmSetupError = "Enter the folder that holds the existing VM files.";
    renderVmSetupModal();
    const node = document.getElementById("setup-import-path");
    if (node) node.focus();
    return;
  }
  const version = document.querySelector('input[name="setup-macos"]:checked')?.value || ensureVmSetupForm().macos_version;
  state.vmSetupError = "";
  setBusy("import-vm", true);
  renderVmSetupModal();
  try {
    const data = await api("/api/runtime/vm/import", { method: "POST", json: { path: folder, macos_version: version } });
    state.vmSetup = data.setup;
    state.vmSetupImportPath = "";
    await handleVmSetupFinished(data.setup);
    renderVmSetupModal();
  } catch (error) {
    state.vmSetupError = error.message || "MacRunner could not import the VM files.";
    toast(state.vmSetupError, "error");
  } finally {
    setBusy("import-vm", false);
    renderVmSetupModal();
    refreshRuntimeSetupCard();
  }
}

async function cancelVmSetup() {
  if (isBusy("cancel-setup")) return;
  setBusy("cancel-setup", true);
  renderVmSetupModal();
  refreshRuntimeSetupCard();
  try {
    const data = await api("/api/runtime/vm/setup/cancel", { method: "POST", json: {} });
    state.vmSetup = data.setup;
    ensureSetupPolling();
    syncVmSetupUi();
  } catch (error) {
    state.vmSetupError = error.message || "The setup could not be stopped.";
    toast(state.vmSetupError, "error");
  } finally {
    setBusy("cancel-setup", false);
    renderVmSetupModal();
    refreshRuntimeSetupCard();
  }
}

async function startVmFromSetupModal() {
  closeModal({ force: true });
  await startVm();
  refreshRuntimeSetupCard(true);
}

async function connectDisplayFromSetup() {
  closeModal({ force: true });
  await connectDisplayFromGuide();
}

async function connectDisplayFromGuide() {
  if (state.route !== "overview") {
    window.location.hash = "#/overview";
    await sleep(140);
  }
  await refreshOverview({ silent: true });
  syncLive();
  await connectVNC();
}

async function maybeAutoConnectDisplay() {
  if (state.autoConnectDone) return;
  const runtime = state.settings?.runtime;
  if (!runtime?.auto_connect_display || runtime.mode !== "qemu") return;
  if (!state.overview?.runtime?.vm?.running) return;
  if (state.vnc.status !== "idle") {
    state.autoConnectDone = true;
    return;
  }
  if (state.route !== "overview") {
    window.location.hash = "#/overview";
    await sleep(140);
    if (state.route !== "overview") return;
  }
  await refreshOverview({ silent: true });
  syncLive();
  await connectVNC({ silent: true });
  if (state.vnc.status !== "idle") state.autoConnectDone = true;
}

function runtimeSetupCardHtml() {
  const setup = state.vmSetup;
  if (!setup) {
    return `<section class="form-card setup-card"><div class="doctor-loading"><span class="spinner"></span>Loading local VM setup…</div></section>`;
  }
  const running = setupIsActive(setup);
  const ready = setupIsComplete(setup);
  const vmRunning = Boolean(state.overview?.runtime?.vm?.running);
  const opBusy = backupOpBusy();
  const opAttrs = opBusy ? ' disabled title="Wait for the backup or restore to finish."' : "";
  const versionLabel = setup.macos_label || labelForMacosVersion(state.vmSetupForm?.macos_version || setup.macos_version);
  return `
    <section class="form-card setup-card" id="runtime-setup-card">
      <div class="setup-card-head">
        <div>
          <span class="guide-badge">${icon("desktop", "icon-sm")}On this PC · Recommended</span>
          <h2>Local macOS VM</h2>
          <p>MacRunner prepares QEMU, OpenCore, the Apple recovery image, the disk, and the Apple OSK for you. The first boot shows OpenCore's boot menu: choose the macOS installer to open Recovery and install macOS.</p>
        </div>
        <div class="setup-card-side">${setupPillHtml(setup)}</div>
      </div>
      ${running ? setupActiveBannerHtml(setup) : ""}
      ${setup.status === "error" && !running ? setupErrorHtml(setup) : ""}
      ${ready && !running ? `<p class="setup-ready-note">${icon("check")}<span>VM files are ready. ${vmRunning ? "The VM is running." : "Click Start VM to boot macOS."}</span></p>` : ""}
      ${vmSetupStepsHtml(setup, { compact: true })}
      ${vmSetupFactsHtml(setup, { inline: true, versionLabel })}
      ${setupPreflightHtml(setup.preflight, { ready: ready && !running })}
      <div class="card-actions setup-card-actions">
        ${running
          ? `<button class="btn btn-primary" type="button" data-action="open-vm-setup">${icon("bolt")}View setup progress</button>${setupCancelButtonHtml(setup)}`
          : ready
            ? (vmRunning
              ? `<button class="btn btn-soft" type="button" data-action="open-vm-setup">${icon("check")}VM setup details</button><button class="btn btn-ghost" type="button" data-action="open-vm-setup"${opAttrs}>Re-prepare</button>`
              : `<button class="btn btn-primary" type="button" data-action="start-vm" ${isBusy("start-vm") || opBusy ? "disabled" : ""}>${isBusy("start-vm") ? `<span class="spinner"></span>Starting…` : `${icon("play")}Start VM`}</button><button class="btn btn-ghost" type="button" data-action="open-vm-setup"${opAttrs}>${icon("refresh")}Re-prepare</button>`)
            : `<button class="btn btn-primary" type="button" data-action="open-vm-setup"${opAttrs}>${icon("bolt")}${setup.status === "error" || setup.status === "canceled" ? "Try setup again" : "Prepare macOS VM"}</button><a class="btn btn-ghost" href="#/guide">View guide</a>`}
      </div>
    </section>`;
}

function refreshRuntimeSetupCard(force = false) {
  const host = document.getElementById("runtime-setup-host");
  if (!host) return;
  const setup = state.vmSetup;
  const sig = JSON.stringify([
    setup?.status, setup?.ready, setup?.running, setup?.message, setup?.macos_label, setup?.macos_version, setup?.checks, setup?.preflight,
    (setup?.steps || []).map((step) => [step.status, step.message, step.progress, step.detail]),
    state.vmSetupForm?.macos_version, state.overview?.runtime?.vm?.running, isBusy("start-vm"), isBusy("cancel-setup"), backupOpBusy(),
  ]);
  if (!force && host.dataset.sig === sig) return;
  host.dataset.sig = sig;
  host.innerHTML = runtimeSetupCardHtml();
}

/* ---------- VM disk backups ---------- */

function backupProgressHtml(operation) {
  if (!backupOperationActive(operation)) return "";
  const raw = Number(operation.progress);
  const percent = Number.isFinite(raw) ? Math.max(0, Math.min(100, Math.round(raw * 100))) : 0;
  const total = Number(operation.bytes_total) || 0;
  const done = Number(operation.bytes_done) || 0;
  const bytesText = total > 0 ? `${fmtBytes(done)} of ${fmtBytes(total)}` : "";
  const title = operation.action === "restore" ? "Restoring VM disk backup" : "Creating VM disk backup";
  const label = operation.label || operation.backup_id || "";
  const canceling = operation.status === "canceling" || isBusy("cancel-backup");
  const detail = operation.message || (canceling ? "Stopping…" : "Working…");
  return `
    <div class="backup-progress${operation.status === "canceling" ? " is-canceling" : ""}" role="status" aria-live="polite">
      <div class="backup-progress-head">
        <div>
          <strong>${esc(title)}${label ? `: ${esc(label)}` : ""}</strong>
          <span>${esc(detail)}${bytesText ? ` · ${esc(bytesText)}` : ""}</span>
        </div>
        <span class="backup-progress-percent">${percent}%</span>
      </div>
      <div class="progress" role="progressbar" aria-label="${esc(title)}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${percent}"><span style="width:${percent}%"></span></div>
      <div class="backup-progress-foot">
        <span>${operation.status === "canceling" ? "Stopping the copy and removing temporary files." : "The copy runs in the background. You can keep using MacRunner."}</span>
        <button class="btn btn-danger-soft btn-sm" type="button" data-action="cancel-backup" ${canceling ? "disabled" : ""}>${canceling ? `<span class="spinner"></span>Stopping…` : `${icon("stop")}Cancel`}</button>
      </div>
    </div>`;
}

function backupsCardHtml() {
  const items = state.backups || [];
  const vmRunning = Boolean(state.overview?.runtime?.vm?.running);
  const setupBusy = setupIsActive(state.vmSetup);
  const operation = state.backupsOperation;
  const operationActive = backupOperationActive(operation);
  const restoring = isBusy("restore-backup");
  const creating = isBusy("create-backup");
  const deleting = isBusy("delete-backup");
  const cancelling = isBusy("cancel-backup");
  const working = creating || restoring || deleting || cancelling || operationActive;
  const loading = state.backupsLoading;
  const blockReason = setupBusy
    ? "Wait for VM setup to finish before you create or restore a backup."
    : vmRunning
      ? "Stop the VM before you create or restore a backup."
      : "";
  const blocked = Boolean(blockReason);
  const createActive = creating || (operationActive && operation?.action === "backup");
  const busyTitle = "Wait for the current backup or restore to finish.";
  const storage = state.backupsStorage || {};
  const total = Number(storage.used_bytes ?? state.backupsTotal) || items.reduce((sum, item) => sum + (Number(item.bytes) || 0), 0);
  const keepCount = Number(storage.keep_count) || 0;
  const limitBytes = Number(storage.limit_bytes) || 0;
  const freeBytes = storage.free_bytes === null || storage.free_bytes === undefined ? null : Number(storage.free_bytes);
  const overLimit = Boolean(storage.over_limit);
  const policyText = `${keepCount > 0 ? `Keep newest ${keepCount}` : "Keep all"} · ${limitBytes > 0 ? `Limit ${fmtBytes(limitBytes)}` : "No storage limit"}`;
  let body = "";
  if (state.backupsError && !items.length) {
    body = `<div class="form-error" role="alert">${icon("alert")}<span>${esc(state.backupsError)}</span></div>`;
  } else if (state.backups === null) {
    body = `<div class="doctor-loading"><span class="spinner"></span>Loading VM disk backups…</div>`;
  } else if (!items.length) {
    body = `<div class="backup-empty">${icon("folder")}<div><strong>No disk backups yet.</strong><span>Create a backup before you update macOS or make a major change. A backup copies the whole macOS disk, so it can be large. MacRunner checks free space before it starts.</span></div></div>`;
  } else {
    body = `<ul class="backup-list">${items.map((item) => {
      const hasChecksum = Boolean(item.sha256);
      const noChecksumReason = "This older backup has no saved checksum and cannot be verified. Create a new backup.";
      const restoreTitle = !hasChecksum ? noChecksumReason : blockReason || (operationActive ? busyTitle : "Verify and restore this backup");
      return `
      <li class="backup-row">
        <div class="backup-main">
          <strong>${esc(item.label || item.id)}${item.automatic ? `<span class="backup-tag">Auto</span>` : ""}${hasChecksum ? `<span class="backup-tag backup-tag-ok">SHA-256</span>` : `<span class="backup-tag backup-tag-warn">No checksum</span>`}</strong>
          <span>${esc(fmtDateTime(item.created_at))} · ${esc(fmtBytes(item.bytes))} · <code>${esc(item.id)}</code></span>
        </div>
        <div class="backup-actions">
          <button class="btn btn-soft btn-sm" type="button" data-action="restore-backup" data-backup-id="${esc(item.id)}" ${!hasChecksum || blocked || working ? "disabled" : ""} title="${esc(restoreTitle)}">${icon("refresh")}Restore</button>
          <button class="btn btn-ghost btn-icon btn-sm" type="button" data-action="delete-backup" data-backup-id="${esc(item.id)}" aria-label="Delete backup ${esc(item.label || item.id)}" title="Delete backup" ${working ? "disabled" : ""}>${icon("trash")}</button>
        </div>
      </li>`;
    }).join("")}</ul>`;
  }
  return `
    <section class="form-card backup-card" id="backup-card">
      <div class="backup-card-head">
        <div>
          <h2>VM disk backups</h2>
          <p>Save a copy of the stopped macOS disk before you change macOS. MacRunner records a SHA-256 checksum, verifies it before every restore, and checks free space before it copies a disk. Adjust backup retention and the storage limit in Runtime settings.</p>
        </div>
        <div class="backup-card-actions">
          <button class="btn btn-ghost btn-icon btn-sm" type="button" data-action="refresh-backups" aria-label="Refresh VM disk backups" title="Refresh backups" ${loading ? "disabled" : ""}>${loading ? `<span class="spinner"></span>` : icon("refresh")}</button>
          <button class="btn btn-primary btn-sm" type="button" data-action="create-backup" ${blocked || working || loading ? "disabled" : ""} title="${esc(blockReason || (operationActive ? busyTitle : "Copy the stopped macOS disk to a new backup"))}">${createActive ? `<span class="spinner"></span>Saving…` : `${icon("folder")}Create backup`}</button>
        </div>
      </div>
      ${blockReason ? `<p class="backup-note">${icon("info", "icon-sm")}<span>${esc(blockReason)}</span></p>` : ""}
      ${backupProgressHtml(operation)}
      ${restoring && !operationActive ? `<p class="backup-note">${icon("info", "icon-sm")}<span>Starting the restore…</span></p>` : ""}
      ${overLimit ? `<p class="backup-note backup-note-warn">${icon("alert", "icon-sm")}<span>Backups use ${esc(fmtBytes(total))}, above the ${esc(fmtBytes(limitBytes))} storage limit. Delete old backups or raise the limit in Runtime settings.</span></p>` : ""}
      ${state.backupsError && items.length ? `<div class="form-error" role="alert">${icon("alert")}<span>${esc(state.backupsError)}</span></div>` : ""}
      ${body}
      ${state.backups !== null ? `<div class="backup-foot"><span>${items.length} backup${items.length === 1 ? "" : "s"} · ${esc(fmtBytes(total))} used${freeBytes !== null ? ` · ${esc(fmtBytes(freeBytes))} free on drive` : ""}</span><span>${esc(policyText)}</span><span class="mono">${esc(state.backupsDir || "")}</span></div>` : ""}
    </section>`;
}

function ensureBackupsPolling() {
  const active = backupOperationActive();
  if (active && !state.backupsTimer) {
    state.backupsTimer = window.setInterval(() => {
      if (!document.hidden) loadBackups({ silent: true, poll: true });
    }, 450);
  } else if (!active && state.backupsTimer) {
    window.clearInterval(state.backupsTimer);
    state.backupsTimer = null;
  }
}

function refreshBackupsDom(force = false) {
  const host = document.getElementById("runtime-backups-host");
  if (!host) return;
  const items = state.backups || [];
  const operation = state.backupsOperation;
  const sig = JSON.stringify([
    state.backups === null, items.map((item) => [item.id, item.label, item.created_at, item.bytes, item.automatic, item.sha256]),
    state.backupsTotal, state.backupsStorage, state.backupsDir, state.backupsLoading, state.backupsError,
    state.overview?.runtime?.vm?.running, setupIsActive(state.vmSetup),
    isBusy("create-backup"), isBusy("restore-backup"), isBusy("delete-backup"), isBusy("refresh-backups"), isBusy("cancel-backup"),
    operation ? [operation.id, operation.action, operation.status, operation.phase, operation.message, operation.bytes_done, operation.bytes_total, operation.progress, operation.label, operation.backup_id, operation.backup?.id, operation.restored?.id, operation.safety_backup?.id] : null,
  ]);
  if (!force && host.dataset.sig === sig) return;
  host.dataset.sig = sig;
  host.innerHTML = backupsCardHtml();
  ensureBackupsPolling();
}

function applyBackupsPayload(data) {
  state.backups = data.backups || [];
  state.backupsTotal = data.total_bytes || 0;
  state.backupsStorage = data.storage || null;
  state.backupsDir = data.dir || state.backupsDir;
  state.backupsOperation = data.operation || null;
  state.backupsError = "";
}

function handleBackupOperationFinished(operation) {
  if (!operation) return;
  const key = backupOperationKey(operation);
  if (key && key === state.backupsNotifiedKey) return;
  state.backupsNotifiedKey = key;
  if (operation.status === "done") {
    if (operation.action === "restore") {
      toast(operation.message || `The macOS disk was restored from ${operation.restored?.label || operation.backup_id || "the backup"}.`, "success", 6500);
      refreshOverview({ silent: true }).then(() => {
        if (state.route === "runtime") {
          loadVmLogs();
          loadDoctor({ refresh: true, quiet: true });
        }
      });
    } else {
      toast(operation.message || `VM disk backup saved: ${operation.backup?.label || operation.label || "Backup"}.`, "success", 5000);
      refreshOverview({ silent: true });
    }
    if (operation.cleanup?.warning) toast(operation.cleanup.warning, "warn", 8000);
  } else if (operation.status === "canceled") {
    toast(operation.message || "The backup or restore was canceled.", "info", 5500);
  } else if (operation.status === "error") {
    toast(operation.error?.message || operation.message || "The backup or restore failed.", "error", 8500);
  }
  refreshRuntimeCard();
  refreshRuntimeSetupCard();
  refreshRuntimeLivePanel(false);
  syncFirstBootPanel(true);
  syncStage(false);
}

async function loadBackups({ silent = false, poll = false } = {}) {
  if (state.backupsLoading || state.backupsPollBusy) return;
  const wasActive = backupOperationActive();
  if (poll) {
    state.backupsPollBusy = true;
  } else {
    state.backupsLoading = true;
    state.backupsError = "";
    refreshBackupsDom(true);
  }
  try {
    const data = await api("/api/runtime/vm/backups");
    applyBackupsPayload(data);
    const current = state.backupsOperation;
    if (current && !backupOperationActive(current) && wasActive) {
      handleBackupOperationFinished(current);
    }
  } catch (error) {
    if (!poll) {
      state.backupsError = error.message || "MacRunner could not load the backups.";
      if (!silent) showError(error, "MacRunner could not load the VM disk backups.");
    }
  } finally {
    if (poll) {
      state.backupsPollBusy = false;
      ensureBackupsPolling();
      refreshBackupsDom();
    } else {
      state.backupsLoading = false;
      refreshBackupsDom(true);
    }
  }
}

async function createBackup() {
  if (isBusy("create-backup") || isBusy("restore-backup") || isBusy("delete-backup") || backupOperationActive()) return;
  if (state.overview?.runtime?.vm?.running) {
    toast("Stop the VM before you create a backup.", "warn");
    return;
  }
  if (setupIsActive(state.vmSetup)) {
    toast("Wait for VM setup to finish before you create a backup.", "warn");
    return;
  }
  setBusy("create-backup", true);
  refreshBackupsDom(true);
  refreshRuntimeCard();
  refreshRuntimeSetupCard();
  refreshRuntimeLivePanel(true);
  try {
    const data = await api("/api/runtime/vm/backups", { method: "POST", json: { background: true } });
    applyBackupsPayload(data);
    const operation = state.backupsOperation;
    if (operation && !backupOperationActive(operation)) handleBackupOperationFinished(operation);
  } catch (error) {
    showError(error, "MacRunner could not create the VM disk backup.");
    await loadBackups({ silent: true });
  } finally {
    setBusy("create-backup", false);
    refreshBackupsDom(true);
    refreshRuntimeCard();
    refreshRuntimeSetupCard();
    refreshRuntimeLivePanel(true);
    syncStage(false);
  }
}

function openRestoreBackupDialog(backupId) {
  const item = (state.backups || []).find((backup) => backup.id === backupId);
  if (!item) return;
  openModal(
    modalShell({
      title: "Restore this VM disk backup?",
      subtitle: "MacRunner verifies the backup, then replaces the current macOS disk with it.",
      size: "modal-sm",
      body: `
        <p class="confirm-copy">MacRunner checks the backup SHA-256 checksum and free space first. Before it replaces the disk, it saves the current disk as an automatic safety backup. You can cancel while it checks or copies; the current disk is not changed until the copy finishes. After a successful restore, older backups may be removed to stay within your retention and storage limits.</p>
        <div class="confirm-app">${icon("folder")}<div><strong>${esc(item.label || item.id)}</strong><span>${esc(fmtDateTime(item.created_at))} · ${esc(fmtBytes(item.bytes))}</span></div></div>`,
      footer: `
        <button class="btn btn-ghost" type="button" data-action="close-modal">Cancel</button>
        <button class="btn btn-primary" type="button" data-action="confirm-restore-backup" data-backup-id="${esc(item.id)}" ${isBusy("restore-backup") ? "disabled" : ""}>${icon("refresh")}Restore backup</button>`,
    }),
    { type: "confirm", dismissible: true }
  );
}

async function restoreBackup(backupId) {
  if (!backupId || isBusy("restore-backup") || isBusy("create-backup") || isBusy("delete-backup") || backupOperationActive()) return;
  setBusy("restore-backup", true);
  closeModal({ force: true });
  refreshBackupsDom(true);
  refreshRuntimeCard();
  refreshRuntimeSetupCard();
  refreshRuntimeLivePanel(true);
  try {
    const data = await api(`/api/runtime/vm/backups/${encodeURIComponent(backupId)}/restore`, { method: "POST", json: { background: true } });
    applyBackupsPayload(data);
    const operation = state.backupsOperation;
    if (operation && !backupOperationActive(operation)) handleBackupOperationFinished(operation);
  } catch (error) {
    showError(error, "MacRunner could not restore the backup.");
    await loadBackups({ silent: true });
  } finally {
    setBusy("restore-backup", false);
    refreshBackupsDom(true);
    refreshRuntimeCard();
    refreshRuntimeSetupCard();
    refreshRuntimeLivePanel(true);
    syncStage(false);
  }
}

async function cancelBackupOperation() {
  if (isBusy("cancel-backup") || !backupOperationActive()) return;
  setBusy("cancel-backup", true);
  refreshBackupsDom(true);
  try {
    const data = await api("/api/runtime/vm/backups/cancel", { method: "POST", json: {} });
    applyBackupsPayload(data);
    const operation = state.backupsOperation;
    if (operation && !backupOperationActive(operation)) handleBackupOperationFinished(operation);
  } catch (error) {
    showError(error, "MacRunner could not cancel the backup or restore.");
    await loadBackups({ silent: true });
  } finally {
    setBusy("cancel-backup", false);
    refreshBackupsDom(true);
    ensureBackupsPolling();
    syncStage(false);
  }
}

function openDeleteBackupDialog(backupId) {
  const item = (state.backups || []).find((backup) => backup.id === backupId);
  if (!item) return;
  openModal(
    modalShell({
      title: "Delete this VM disk backup?",
      subtitle: "This cannot be undone.",
      size: "modal-sm",
      body: `
        <p class="confirm-copy">MacRunner deletes this saved copy of the macOS disk from this PC. The current macOS disk is not changed.</p>
        <div class="confirm-app">${icon("folder")}<div><strong>${esc(item.label || item.id)}</strong><span>${esc(fmtDateTime(item.created_at))} · ${esc(fmtBytes(item.bytes))}</span></div></div>`,
      footer: `
        <button class="btn btn-ghost" type="button" data-action="close-modal">Keep backup</button>
        <button class="btn btn-danger" type="button" data-action="confirm-delete-backup" data-backup-id="${esc(item.id)}" ${isBusy("delete-backup") ? "disabled" : ""}>${icon("trash")}Delete backup</button>`,
    }),
    { type: "confirm", dismissible: true }
  );
}

async function deleteBackup(backupId) {
  if (!backupId || isBusy("delete-backup") || isBusy("create-backup") || isBusy("restore-backup") || backupOperationActive()) return;
  setBusy("delete-backup", true);
  closeModal({ force: true });
  refreshBackupsDom(true);
  try {
    const data = await api(`/api/runtime/vm/backups/${encodeURIComponent(backupId)}`, { method: "DELETE" });
    applyBackupsPayload(data);
    toast("VM disk backup deleted.", "success");
  } catch (error) {
    showError(error, "MacRunner could not delete the VM disk backup.");
    await loadBackups({ silent: true });
  } finally {
    setBusy("delete-backup", false);
    refreshBackupsDom(true);
  }
}

/* ---------- VM disk maintenance ---------- */

function replaceCardHtml(host, html) {
  const active = document.activeElement;
  let keep = null;
  if (active && host.contains(active) && active.matches?.("input:not([type=checkbox]):not([type=file])") && active.id) {
    let start = null;
    let end = null;
    try {
      if (typeof active.selectionStart === "number") {
        start = active.selectionStart;
        end = active.selectionEnd;
      }
    } catch { /* number inputs do not support selection */ }
    keep = { id: active.id, value: active.value, start, end };
  }
  host.innerHTML = html;
  if (!keep) return;
  const input = document.getElementById(keep.id);
  if (!input) return;
  input.value = keep.value;
  if (input.disabled) return;
  input.focus({ preventScroll: true });
  if (keep.start !== null) {
    try { input.setSelectionRange(keep.start, keep.end ?? keep.start); } catch { /* ignore */ }
  }
}

function diskGigabytes(bytes) {
  return Math.round(((Number(bytes) || 0) / (1024 ** 3)) * 10) / 10;
}

function diskBlockedReason() {
  if (setupIsActive(state.vmSetup)) return "Wait for VM setup to finish before checking or changing the disk.";
  if (state.overview?.runtime?.vm?.running) return "Stop the macOS VM before checking, compacting, or resizing its disk.";
  const disk = state.disk;
  if (!disk) return "";
  if (!disk.disk_exists) return disk.reason || "The macOS disk image is not configured or was not found.";
  if (!disk.qemu_img) return disk.reason || "qemu-img was not found next to QEMU.";
  return "";
}

function diskCardHtml() {
  const disk = state.disk;
  const busy = state.diskBusy;
  const blocked = diskBlockedReason();
  let body = "";
  if (state.diskError && !disk) {
    body = `<div class="form-error" role="alert">${icon("alert")}<span>${esc(state.diskError)}</span></div>`;
  } else if (state.disk === null && state.diskLoading) {
    body = `<div class="doctor-loading"><span class="spinner"></span>Reading the macOS disk…</div>`;
  } else if (!disk) {
    body = `<div class="backup-empty">${icon("folder")}<div><strong>No disk information yet.</strong><span>Run Prepare macOS VM to create the disk, or refresh this card.</span></div></div>`;
  } else {
    const currentGb = Math.max(disk.min_gb || 32, Math.ceil(diskGigabytes(disk.virtual_size_bytes)));
    const resizeGb = state.diskResizeGb ?? Math.min(disk.max_gb || 1024, currentGb + 20);
    const checkBlocked = Boolean(blocked) || !disk.can_check || Boolean(busy);
    const compactBlocked = Boolean(blocked) || !disk.can_compact || Boolean(busy);
    const resizeBlocked = Boolean(blocked) || !disk.can_resize || Boolean(busy);
    const result = state.diskResult;
    body = `
      <div class="disk-grid">
        <div class="disk-stat"><span>Virtual size</span><strong>${esc(fmtBytes(disk.virtual_size_bytes))}</strong></div>
        <div class="disk-stat"><span>Space used on this PC</span><strong>${esc(fmtBytes(disk.actual_size_bytes))}</strong></div>
        <div class="disk-stat"><span>Format</span><strong>${esc(String(disk.disk_format || "unknown").toUpperCase())}</strong></div>
      </div>
      ${disk.reason && !blocked ? `<p class="backup-note">${icon("info", "icon-sm")}<span>${esc(disk.reason)}</span></p>` : ""}
      ${blocked ? `<p class="backup-note">${icon("info", "icon-sm")}<span>${esc(blocked)}</span></p>` : ""}
      <div class="disk-actions">
        <button class="btn btn-soft btn-sm" type="button" data-action="check-disk" ${checkBlocked ? "disabled" : ""} title="${esc(blocked || (disk.can_check ? "Check the stopped disk image for errors" : disk.reason || "Disk check is not available"))}">${busy === "check" ? `<span class="spinner"></span>Checking…` : `${icon("check")}Check disk`}</button>
        <button class="btn btn-soft btn-sm" type="button" data-action="compact-disk" ${compactBlocked ? "disabled" : ""} title="${esc(blocked || (disk.can_compact ? "Reclaim unused space in the qcow2 disk" : disk.reason || "Disk compact is not available"))}">${busy === "compact" ? `<span class="spinner"></span>Compacting…` : `${icon("refresh")}Compact disk`}</button>
      </div>
      <div class="disk-resize-row">
        <div class="field">
          <label for="disk-resize-gb">New virtual size (GB)</label>
          <input class="input" id="disk-resize-gb" type="number" min="${esc(disk.min_gb || 32)}" max="${esc(disk.max_gb || 1024)}" step="1" value="${esc(resizeGb)}" ${resizeBlocked ? "disabled" : ""}>
        </div>
        <button class="btn btn-soft btn-sm" type="button" data-action="resize-disk" ${resizeBlocked ? "disabled" : ""} title="${esc(blocked || (disk.can_resize ? "Grow the virtual disk size; shrinking is not supported" : disk.reason || "Disk resize is not available"))}">${busy === "resize" ? `<span class="spinner"></span>Resizing…` : `${icon("desktop")}Resize disk`}</button>
      </div>
      <p class="hint">Resizing only grows the virtual disk. After you start macOS, expand the APFS partition in Disk Utility if macOS does not use the new space yet. Compact needs free space on this PC for a temporary copy and keeps the original disk until the copy passes its size check.</p>
      ${result ? `<div class="backup-note ${result.ok === false ? "backup-note-warn" : ""}">${icon(result.ok === false ? "alert" : "check", "icon-sm")}<span>${esc(result.message)}</span></div>${result.output ? `<pre class="code-block is-log">${esc(result.output)}</pre>` : ""}` : ""}`;
  }
  return `
    <section class="form-card backup-card" id="disk-card">
      <div class="backup-card-head">
        <div>
          <h2>VM disk maintenance</h2>
          <p>Check the stopped macOS disk for errors, reclaim unused space, or grow its virtual size. Keep the VM stopped while these actions run.</p>
        </div>
        <div class="backup-card-actions">
          <button class="btn btn-ghost btn-icon btn-sm" type="button" data-action="refresh-disk" aria-label="Refresh disk information" title="Refresh disk information" ${state.diskLoading || busy ? "disabled" : ""}>${state.diskLoading ? `<span class="spinner"></span>` : icon("refresh")}</button>
        </div>
      </div>
      ${state.diskError && disk ? `<div class="form-error" role="alert">${icon("alert")}<span>${esc(state.diskError)}</span></div>` : ""}
      ${body}
    </section>`;
}

function refreshDiskDom(force = false) {
  const host = document.getElementById("runtime-disk-host");
  if (!host) return;
  const sig = JSON.stringify([state.disk, state.diskLoading, state.diskError, state.diskBusy, state.diskResult, state.overview?.runtime?.vm?.running, setupIsActive(state.vmSetup)]);
  if (!force && host.dataset.sig === sig) return;
  host.dataset.sig = sig;
  replaceCardHtml(host, diskCardHtml());
}

async function loadDisk({ silent = false } = {}) {
  if (state.diskLoading || state.diskBusy) return;
  state.diskLoading = true;
  state.diskError = "";
  refreshDiskDom(true);
  try {
    const data = await api("/api/runtime/vm/disk");
    state.disk = data.disk || null;
    if (state.disk) {
      const currentGb = Math.ceil(diskGigabytes(state.disk.virtual_size_bytes));
      const minGb = Number(state.disk.min_gb) || 32;
      const maxGb = Number(state.disk.max_gb) || 1024;
      const value = Number(state.diskResizeGb);
      if (!Number.isFinite(value) || value <= currentGb || value > maxGb) state.diskResizeGb = Math.min(maxGb, Math.max(minGb, currentGb + 20));
    }
  } catch (error) {
    state.diskError = error.message || "MacRunner could not read the VM disk information.";
    if (!silent) showError(error, "MacRunner could not read the VM disk information.");
  } finally {
    state.diskLoading = false;
    refreshDiskDom(true);
  }
}

async function diskCheck() {
  if (state.diskBusy || diskBlockedReason()) return;
  state.diskBusy = "check";
  state.diskError = "";
  state.diskResult = null;
  refreshDiskDom(true);
  try {
    const data = await api("/api/runtime/vm/disk/check", { method: "POST", json: {} });
    state.disk = data.disk || state.disk;
    const check = data.check || {};
    state.diskResult = {
      kind: "check",
      ok: Boolean(check.ok),
      message: check.ok ? "Disk check passed. No errors were found." : "The disk check found errors. Read the output below before you start the VM.",
      output: check.output || "",
    };
    toast(check.ok ? "Disk check passed." : "Disk check found errors.", check.ok ? "success" : "warn", 6000);
  } catch (error) {
    state.diskError = error.message || "MacRunner could not check the VM disk.";
    showError(error, "MacRunner could not check the VM disk.");
  } finally {
    state.diskBusy = "";
    refreshDiskDom(true);
  }
}

function openCompactDiskDialog() {
  if (state.diskBusy || diskBlockedReason()) return;
  openModal(
    modalShell({
      title: "Compact the macOS disk?",
      subtitle: "MacRunner copies the stopped qcow2 disk without unused blocks, then replaces the original only after the copy passes a size check.",
      size: "modal-sm",
      body: `<p class="confirm-copy">MacRunner needs free space next to the disk for a temporary copy. The original disk stays in place if converting fails. The VM must stay stopped until this finishes. Create a backup first if the data is important.</p>`,
      footer: `<button class="btn btn-ghost" type="button" data-action="close-modal">Cancel</button><button class="btn btn-primary" type="button" data-action="confirm-compact-disk">${icon("refresh")}Compact disk</button>`,
    }),
    { type: "confirm", dismissible: true }
  );
}

async function compactDisk() {
  if (state.diskBusy || diskBlockedReason()) return;
  closeModal({ force: true });
  state.diskBusy = "compact";
  state.diskError = "";
  state.diskResult = null;
  refreshDiskDom(true);
  try {
    const data = await api("/api/runtime/vm/disk/compact", { method: "POST", json: {} });
    state.disk = data.disk || state.disk;
    const compact = data.compact || {};
    state.diskResult = {
      kind: "compact",
      ok: true,
      message: `Disk compacted. Reclaimed ${fmtBytes(compact.reclaimed_bytes)} (${fmtBytes(compact.before_bytes)} to ${fmtBytes(compact.after_bytes)}).`,
      output: "",
    };
    toast(`Disk compacted. ${fmtBytes(compact.reclaimed_bytes)} reclaimed.`, "success", 6500);
    await refreshOverview({ silent: true });
  } catch (error) {
    state.diskError = error.message || "MacRunner could not compact the VM disk.";
    showError(error, "MacRunner could not compact the VM disk.");
  } finally {
    state.diskBusy = "";
    refreshDiskDom(true);
    refreshRuntimeLivePanel(true);
  }
}

async function resizeDisk() {
  if (state.diskBusy || diskBlockedReason()) return;
  const input = document.getElementById("disk-resize-gb");
  const sizeGb = Number(input?.value ?? state.diskResizeGb);
  const minGb = Number(state.disk?.min_gb) || 32;
  const maxGb = Number(state.disk?.max_gb) || 1024;
  if (!Number.isInteger(sizeGb) || sizeGb < minGb || sizeGb > maxGb) {
    toast(`Enter a whole number from ${minGb} to ${maxGb} GB.`, "warn");
    return;
  }
  state.diskResizeGb = sizeGb;
  state.diskBusy = "resize";
  state.diskError = "";
  state.diskResult = null;
  refreshDiskDom(true);
  try {
    const data = await api("/api/runtime/vm/disk/resize", { method: "POST", json: { size_gb: sizeGb } });
    state.disk = data.disk || state.disk;
    const resize = data.resize || {};
    state.diskResult = {
      kind: "resize",
      ok: true,
      message: `Disk virtual size is now ${fmtBytes(resize.new_virtual_size_bytes)}. ${resize.note || ""}`.trim(),
      output: "",
    };
    state.diskResizeGb = null;
    toast("The disk virtual size was updated. Expand the macOS partition in Disk Utility after boot if needed.", "success", 7000);
    await refreshOverview({ silent: true });
  } catch (error) {
    state.diskError = error.message || "MacRunner could not resize the VM disk.";
    showError(error, "MacRunner could not resize the VM disk.");
  } finally {
    state.diskBusy = "";
    refreshDiskDom(true);
    refreshRuntimeLivePanel(true);
  }
}

/* ---------- SSH file transfer ---------- */

function transferCardHtml() {
  const online = Boolean(state.overview?.runtime?.online);
  const transfer = state.transfer;
  const busy = transfer.busy;
  const percent = Math.round(Math.max(0, Math.min(1, Number(transfer.progress) || 0)) * 100);
  const status = transfer.error
    ? `<div class="form-error" role="alert">${icon("alert")}<span>${esc(transfer.error)}</span></div>`
    : transfer.busy
      ? `<div class="transfer-progress"><div class="progress"><span style="width:${Math.max(4, percent)}%"></span></div><span>${esc(transfer.text || "Working…")}</span></div>`
      : transfer.result
        ? `<div class="backup-note">${icon("check", "icon-sm")}<span>${esc(transfer.result)}</span></div>`
        : "";
  return `
    <section class="form-card backup-card" id="transfer-card">
      <div class="backup-card-head">
        <div>
          <h2>Transfer files</h2>
          <p>Send one file from this PC to the Mac, download one file from the Mac, or bring an installed app into your library. All three use your SSH login and keep working when the screen is closed.</p>
        </div>
      </div>
      ${!online ? `<p class="backup-note">${icon("info", "icon-sm")}<span>Connect to the Mac before you send or download files. In local VM mode, start the VM and wait for SSH.</span></p>` : ""}
      <div class="field-grid">
        <div class="field">
          <label for="transfer-send-folder">Send to a folder in the Mac home</label>
          <input class="input" id="transfer-send-folder" value="${esc(transfer.folder)}" placeholder="MacRunner" autocomplete="off" ${busy ? "disabled" : ""}>
          <span class="hint">Relative to the Mac user's home folder. MacRunner creates the folder when needed.</span>
          <div class="card-actions">
            <button class="btn btn-soft btn-sm" type="button" data-action="pick-transfer-file" ${!online || busy ? "disabled" : ""}>${busy && transfer.mode === "send" ? `<span class="spinner"></span>Sending…` : `${icon("upload")}Send file…`}</button>
          </div>
        </div>
        <div class="field">
          <label for="transfer-receive-path">File path on the Mac</label>
          <input class="input mono" id="transfer-receive-path" value="${esc(transfer.remotePath)}" placeholder="~/Documents/report.pdf" autocomplete="off" ${busy ? "disabled" : ""}>
          <span class="hint">Use a path inside the Mac user's home, or a full path such as /tmp/file.zip.</span>
          <div class="card-actions">
            <button class="btn btn-soft btn-sm" type="button" data-action="receive-file" ${!online || busy ? "disabled" : ""}>${busy && transfer.mode === "receive" ? `<span class="spinner"></span>Preparing…` : `${icon("download")}Download from Mac`}</button>
          </div>
        </div>
      </div>
      <div class="transfer-mac-row">
        <div class="transfer-mac-copy">
          <strong>Installed app on the Mac</strong>
          <span class="hint">Copy an app from /Applications into your library, such as one installed by a .pkg.</span>
        </div>
        <button class="btn btn-soft btn-sm" type="button" data-action="open-mac-app-picker" ${!online ? "disabled" : ""}>${icon("download")}Get app from Mac…</button>
      </div>
      ${status}
    </section>`;
}

function refreshTransferDom(force = false) {
  const host = document.getElementById("runtime-transfer-host");
  if (!host) return;
  const transfer = state.transfer;
  const sig = JSON.stringify([
    state.overview?.runtime?.online, transfer.busy, transfer.mode, transfer.progress,
    transfer.text, transfer.error, transfer.result, transfer.fileName, transfer.folder, transfer.remotePath,
  ]);
  if (!force && host.dataset.sig === sig) return;
  host.dataset.sig = sig;
  replaceCardHtml(host, transferCardHtml());
}

async function handleTransferFileInput(event) {
  const input = event.target;
  const file = input.files?.[0];
  input.value = "";
  if (!file || state.transfer.busy) return;
  const folderInput = document.getElementById("transfer-send-folder");
  const folder = String(folderInput?.value ?? state.transfer.folder ?? "MacRunner").trim() || "MacRunner";
  state.transfer = { ...state.transfer, busy: true, mode: "send", progress: 0, text: "Preparing upload…", error: "", result: "", folder };
  state.install.cancelRequested = false;
  refreshTransferDom(true);
  let sessionId = null;
  try {
    state.transfer.text = `Uploading ${file.name}…`;
    refreshTransferDom(true);
    const begin = await api("/api/install/begin", { method: "POST", json: { kind: "file", filename: file.name } });
    sessionId = begin.session_id;
    await uploadResumable(sessionId, null, file, {
      fileKey: begin.filename,
      total: file.size,
      chunkSize: begin.chunk_size,
      cancellable: false,
      onProgress: (loaded) => {
        state.transfer.progress = file.size ? Math.min(0.96, (loaded / file.size) * 0.96) : 0.5;
        state.transfer.text = `Uploading ${fmtBytes(loaded)} of ${fmtBytes(file.size)}…`;
        refreshTransferDom(true);
      },
    });
    state.transfer.progress = 0.97;
    state.transfer.text = "Sending the file to the Mac through SSH…";
    refreshTransferDom(true);
    const data = await api("/api/transfer/send", { method: "POST", json: { session_id: sessionId, folder } });
    sessionId = null;
    state.transfer.progress = 1;
    state.transfer.result = `Sent ${data.filename} (${fmtBytes(data.size_bytes)}) to ${data.remote_path}.`;
    toast(state.transfer.result, "success", 6500);
  } catch (error) {
    state.transfer.error = error.message || "MacRunner could not send the file to the Mac.";
    if (sessionId) {
      try { await api(`/api/install/upload/${sessionId}`, { method: "DELETE" }); } catch { /* ignore cleanup error */ }
    }
    toast(state.transfer.error, "error", 7000);
  } finally {
    state.transfer.busy = false;
    refreshTransferDom(true);
  }
}

async function receiveFile() {
  if (state.transfer.busy) return;
  const input = document.getElementById("transfer-receive-path");
  const remotePath = String(input?.value ?? state.transfer.remotePath ?? "").trim();
  state.transfer.remotePath = remotePath;
  if (!remotePath) {
    toast("Enter the path of a file on the Mac, such as ~/Documents/report.pdf.", "warn");
    return;
  }
  state.transfer = { ...state.transfer, busy: true, mode: "receive", progress: 0.2, text: "Copying the file from the Mac through SSH…", error: "", result: "" };
  refreshTransferDom(true);
  try {
    const data = await api("/api/transfer/prepare-download", { method: "POST", json: { path: remotePath } });
    state.transfer.progress = 1;
    const link = document.createElement("a");
    link.href = `/api/transfer/download/${encodeURIComponent(data.token)}`;
    link.download = data.filename || "download";
    document.body.appendChild(link);
    link.click();
    link.remove();
    state.transfer.result = `Download started: ${data.filename} (${fmtBytes(data.size_bytes)}).`;
    toast(state.transfer.result, "success", 6000);
  } catch (error) {
    state.transfer.error = error.message || "MacRunner could not download that file from the Mac.";
    toast(state.transfer.error, "error", 7000);
  } finally {
    state.transfer.busy = false;
    refreshTransferDom(true);
  }
}

/* ---------- Data folder cleanup ---------- */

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
    button.disabled = !selected.length || state.storageBusy || state.storageLoading;
    button.innerHTML = state.storageBusy
      ? `<span class="spinner"></span>Removing…`
      : `${icon("trash")}Remove selected${selected.length ? ` (${fmtBytes(bytes)})` : ""}`;
  }
}

function storageCardHtml() {
  const snapshot = state.storage;
  const items = snapshot?.items || [];
  const selected = new Set(storageSelectedIds());
  const loading = state.storageLoading;
  const busy = state.storageBusy;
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
          <button class="btn btn-ghost btn-icon btn-sm" type="button" data-action="refresh-storage" aria-label="Scan the data folder again" title="Scan again" ${loading || busy ? "disabled" : ""}>${loading ? `<span class="spinner"></span>` : icon("refresh")}</button>
          <button class="btn btn-soft btn-sm" type="button" id="storage-clean-btn" data-action="clean-storage" ${!selected.size || busy || loading ? "disabled" : ""}>${busy ? `<span class="spinner"></span>Removing…` : `${icon("trash")}Remove selected${selected.size ? ` (${fmtBytes(Array.from(items).filter((item) => selected.has(item.id)).reduce((sum, item) => sum + (Number(item.bytes) || 0), 0))})` : ""}`}</button>
        </div>
      </div>
      ${snapshot && total > 0 ? `<p class="backup-note">${icon("info", "icon-sm")}<span>Safe to remove: ${esc(fmtBytes(total))}. Items used by a running setup stay disabled.</span></p>` : ""}
      ${state.storageError && snapshot ? `<div class="form-error" role="alert">${icon("alert")}<span>${esc(state.storageError)}</span></div>` : ""}
      ${body}
    </section>`;
}

function refreshStorageDom(force = false) {
  const host = document.getElementById("runtime-storage-host");
  if (!host) return;
  const snapshot = state.storage;
  const selected = storageSelectedIds();
  const sig = JSON.stringify([snapshot, state.storageLoading, state.storageError, state.storageBusy, selected]);
  if (!force && host.dataset.sig === sig) return;
  host.dataset.sig = sig;
  host.innerHTML = storageCardHtml();
}

async function loadStorage({ silent = false } = {}) {
  if (state.storageLoading || state.storageBusy) return;
  state.storageLoading = true;
  state.storageError = "";
  refreshStorageDom(true);
  try {
    const data = await api("/api/runtime/storage");
    state.storage = data;
    const safe = new Set(storageSafeIds(data));
    if (state.storageSelected === null) state.storageSelected = safe;
    else state.storageSelected = new Set(Array.from(state.storageSelected).filter((id) => safe.has(id)));
  } catch (error) {
    state.storageError = error.message || "MacRunner could not scan the data folder.";
    if (!silent) showError(error, "MacRunner could not scan the data folder.");
  } finally {
    state.storageLoading = false;
    refreshStorageDom(true);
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
    { type: "confirm", dismissible: true }
  );
}

async function cleanStorage() {
  const ids = storageSelectedIds();
  if (!ids.length || state.storageBusy) return;
  closeModal({ force: true });
  state.storageBusy = true;
  state.storageError = "";
  refreshStorageDom(true);
  try {
    const data = await api("/api/runtime/storage/clean", { method: "POST", json: { ids } });
    state.storage = data.snapshot || state.storage;
    state.storageSelected = new Set(storageSafeIds(state.storage));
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

/* ---------- Preflight, support bundle preview, and install queue ---------- */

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
  const result = state.preflight?.result;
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
      ${preflightFailureListHtml(appSummary, Boolean(state.preflight?.running || state.preflight?.loading))}
    </div>`;
}

function preflightSelectedApp() {
  const preflight = state.preflight;
  if (!preflight?.appId) return null;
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
  const history = Array.isArray(state.preflight?.allAppsHistory) ? state.preflight.allAppsHistory.slice(0, 3) : [];
  if (!history.length) return "";
  const selectedIndex = Number.isInteger(state.preflight?.allAppsSelected) ? state.preflight.allAppsSelected : -1;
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
  const history = Array.isArray(state.preflight?.history) ? state.preflight.history : [];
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
  const preflight = state.preflight;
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
      <p class="hint">Use <strong>Copy report</strong>, or <strong>Copy</strong> on a recent report, to copy plain Markdown text for <code>docs/VERIFICATION.md</code>. MacRunner keeps the last three All apps runs in <code>all_apps_history.json</code> and the last five reports in <code>preflight_history.json</code>. The latest report, <code>preflight_history.json</code>, <code>all_apps_history.json</code> (with run labels), and <code>clipboard_status.json</code> are saved in the support bundle.</p>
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
  const result = state.preflight?.result;
  if (!result) {
    toast("Run a readiness check first.", "warn");
    return;
  }
  await copyReadinessReport(result);
}

async function copyPreflightHistory(index) {
  const item = Array.isArray(state.preflight?.history) ? state.preflight.history[index] : null;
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
  state.preflight.result = item;
  state.preflight.error = "";
  state.preflight.allAppsSelected = item.all_apps && Number.isInteger(allAppsIndex) ? allAppsIndex : -1;
  if (item.all_apps) state.preflight.appId = "";
  else if (item.app?.id && (state.preflight.apps || []).some((app) => app.id === item.app.id)) {
    state.preflight.appId = item.app.id;
  }
  refreshPreflightDom(true);
  toast(`Opened readiness report from ${fmtDateTime(item.generated_at)}.`, "info", 3500);
}

function openPreflightAllAppsHistory(index) {
  const item = Array.isArray(state.preflight?.allAppsHistory) ? state.preflight.allAppsHistory[index] : null;
  openPreflightHistoryResult(item, index);
}

function applyPreflightMeta(data) {
  const preflight = state.preflight;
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
  const preflight = state.preflight;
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
  if (state.preflight.loading) return;
  state.preflight.loading = true;
  const openLatestAllApps = Boolean(state.preflight.pendingAllAppsReport);
  state.preflight.pendingAllAppsReport = false;
  try {
    const data = await api("/api/runtime/preflight");
    applyPreflightMeta(data);
    if (!state.preflight.running) {
      const latestAllApps = (state.preflight.allAppsHistory || [])[0] || null;
      state.preflight.result = openLatestAllApps && latestAllApps ? latestAllApps : (data.result || null);
      const result = state.preflight.result;
      if (result?.all_apps) {
        const index = (state.preflight.allAppsHistory || []).findIndex(
          (item) => preflightResultKey(item) === preflightResultKey(result),
        );
        state.preflight.allAppsSelected = index >= 0 ? index : 0;
      } else {
        state.preflight.allAppsSelected = -1;
      }
      if (openLatestAllApps && latestAllApps) state.preflight.appId = "";
    }
    state.preflight.error = "";
  } catch (error) {
    if (!silent) state.preflight.error = error.message || "Could not load the last Mac connection check.";
    if (!silent) showError(error, "Could not load the last Mac connection check.");
  } finally {
    state.preflight.loading = false;
    refreshPreflightDom();
  }
}

async function submitPreflight(payload, { label = "", recheck = false } = {}) {
  if (state.preflight.running) return;
  state.preflight.running = true;
  state.preflight.error = "";
  refreshPreflightDom(true);
  const failureMessage = recheck
    ? "MacRunner could not recheck the failed apps."
    : "MacRunner could not check the Mac connection.";
  try {
    const data = await api("/api/runtime/preflight", { method: "POST", json: payload });
    state.preflight.result = data.result || null;
    applyPreflightMeta(data);
    state.preflight.allAppsSelected = state.preflight.result?.all_apps ? 0 : -1;
    const ok = Boolean(state.preflight.result?.ok);
    if (recheck) {
      toast(ok ? "Rechecked failed apps. All passed." : "Rechecked failed apps. Some still fail.", ok ? "success" : "warn", 4500);
    } else {
      toast(ok ? `Readiness check passed${label}.` : `Readiness check found a problem${label}.`, ok ? "success" : "warn", 4500);
    }
    await refreshOverview({ silent: true });
    loadBundlePreview({ silent: true });
  } catch (error) {
    state.preflight.error = error.message || failureMessage;
    showError(error, failureMessage);
  } finally {
    state.preflight.running = false;
    refreshPreflightDom(true);
  }
}

async function runPreflight() {
  if (state.preflight.running) return;
  const app = preflightSelectedApp();
  const payload = app ? { app_id: app.id } : { all_apps: true };
  await submitPreflight(payload, { label: app ? ` for ${app.name}` : " for all apps" });
}

async function recheckFailedApps() {
  if (state.preflight.running || state.preflight.loading) return;
  const failures = state.preflight?.result?.app_summary?.failures;
  const ids = (Array.isArray(failures) ? failures : [])
    .map((item) => String(item?.id || "").trim())
    .filter(Boolean);
  if (!ids.length) {
    toast("There are no failed apps to recheck.", "warn");
    return;
  }
  await submitPreflight({ all_apps: true, app_ids: ids }, { recheck: true });
}

function bundlePreviewCardHtml() {
  const preview = state.bundlePreview;
  if (preview.loading && !preview.data) {
    return `<section class="form-card backup-card" id="bundle-preview-card"><div class="doctor-loading"><span class="spinner"></span>Reading the support bundle contents…</div></section>`;
  }
  if (preview.error && !preview.data) {
    return `
      <section class="form-card backup-card" id="bundle-preview-card">
        <div class="backup-card-head">
          <div><h2>Support bundle preview</h2><p>Secrets are hidden before the ZIP is built.</p></div>
          <div class="backup-card-actions"><button class="btn btn-primary btn-sm" type="button" data-action="refresh-bundle-preview">${icon("refresh")}Try again</button></div>
        </div>
        <div class="form-error" role="alert">${icon("alert")}<span>${esc(preview.error)}</span></div>
      </section>`;
  }
  const data = preview.data;
  if (!data) return `<div id="bundle-preview-card"></div>`;
  const files = Array.isArray(data.files) ? data.files : [];
  const note = data.note || "Secrets are hidden.";
  return `
    <section class="form-card backup-card" id="bundle-preview-card">
      <div class="backup-card-head">
        <div>
          <h2>Support bundle preview</h2>
          <p>${esc(note)}</p>
        </div>
        <div class="backup-card-actions">
          <button class="btn btn-ghost btn-icon btn-sm" type="button" data-action="refresh-bundle-preview" aria-label="Refresh support bundle preview" title="Refresh file list" ${preview.loading ? "disabled" : ""}>${preview.loading ? `<span class="spinner"></span>` : icon("refresh")}</button>
          <button class="btn btn-ghost btn-sm" type="button" data-action="open-support-folder">${icon("folder")}Open support folder</button>
          <a class="btn btn-primary btn-sm" href="${esc(data.download_url || "/api/support/bundle")}" download>${icon("download")}Download support bundle</a>
        </div>
      </div>
      <ul class="bundle-file-list">${files.map((file) => `<li class="bundle-file-row" data-bundle-file="${esc(file.path)}"><span class="bundle-file-path mono">${esc(file.path)}</span><span class="bundle-file-size">${esc(fmtBytes(file.size_bytes))}</span></li>`).join("")}</ul>
      <p class="hint">${files.length} file${files.length === 1 ? "" : "s"}. Secrets are hidden before download. The manifest lists every file.</p>
      ${preview.folder ? `<p class="hint bundle-folder-path">Support folder: <code>${esc(preview.folder)}</code></p>` : ""}
    </section>`;
}

function refreshBundlePreviewDom(force = false) {
  const host = document.getElementById("runtime-bundle-host");
  if (!host) return;
  const preview = state.bundlePreview;
  const sig = JSON.stringify([preview.data, preview.loading, preview.error, preview.folder]);
  if (!force && host.dataset.sig === sig) return;
  host.dataset.sig = sig;
  host.innerHTML = bundlePreviewCardHtml();
}

async function openSupportFolder() {
  const button = document.querySelector('#bundle-preview-card button[data-action="open-support-folder"]');
  if (button) button.disabled = true;
  try {
    const data = await api("/api/support/bundle/open-folder", { method: "POST", json: {} });
    state.bundlePreview.folder = data.path || "";
    refreshBundlePreviewDom(true);
    toast(`Support folder opened: ${data.path || "support"}`, "success", 6000);
  } catch (error) {
    showError(error, "Could not open the support folder.");
  } finally {
    const current = document.querySelector('#bundle-preview-card button[data-action="open-support-folder"]');
    if (current) current.disabled = false;
  }
}

async function loadBundlePreview({ silent = false } = {}) {
  if (state.bundlePreview.loading) return;
  state.bundlePreview.loading = true;
  refreshBundlePreviewDom(true);
  try {
    const data = await api("/api/support/bundle/preview");
    state.bundlePreview.data = data;
    state.bundlePreview.error = "";
  } catch (error) {
    state.bundlePreview.error = error.message || "Could not preview the support bundle.";
    if (!silent) showError(error, "Could not preview the support bundle.");
  } finally {
    state.bundlePreview.loading = false;
    refreshBundlePreviewDom(true);
  }
}

function queueStatusLabel(status) {
  return { waiting: "Waiting", running: "Running", done: "Done", failed: "Failed" }[status] || titleCase(status);
}

function installQueueHtml() {
  const queue = state.installQueue || { items: [], error: "" };
  const items = Array.isArray(queue.items) ? queue.items : [];
  const body = !items.length
    ? `<div class="backup-empty">${icon("install")}<div><strong>No apps in the Mac install queue.</strong><span>Open Library and click Install on Mac to add an app. One app installs at a time.</span></div></div>`
    : `<ol class="backup-list queue-list">${items.map((item, index) => {
        const status = item.status || "waiting";
        const removable = status !== "running";
        const busy = isBusy(`queue-remove:${item.id}`);
        return `
          <li class="backup-row queue-row is-${esc(status)}" data-queue-id="${esc(item.id)}" data-queue-status="${esc(status)}">
            <span class="queue-order" aria-hidden="true">${index + 1}</span>
            <div class="backup-main queue-main">
              <strong>${esc(item.app_name || "App")}<span class="queue-status is-${esc(status)}">${esc(queueStatusLabel(status))}</span></strong>
              <span class="queue-reason">${esc(item.reason || "")}</span>
            </div>
            <div class="backup-actions">
              ${removable ? `<button class="btn btn-ghost btn-icon btn-sm" type="button" data-action="remove-queue-item" data-item-id="${esc(item.id)}" aria-label="Remove ${esc(item.app_name || "app")} from the queue" title="Remove from queue" ${busy ? "disabled" : ""}>${busy ? `<span class="spinner"></span>` : icon("x")}</button>` : ""}
            </div>
          </li>`;
      }).join("")}</ol>`;
  return `
    <section class="form-card backup-card" id="install-queue-card">
      <div class="backup-card-head">
        <div>
          <h2>Mac install queue</h2>
          <p>Apps install on the Mac one at a time. Each item shows waiting, running, done, or failed with its reason. The queue stays after MacRunner restarts.</p>
        </div>
        <div class="backup-card-actions">
          <button class="btn btn-ghost btn-icon btn-sm" type="button" data-action="refresh-queue" aria-label="Refresh the Mac install queue" title="Refresh queue">${icon("refresh")}</button>
        </div>
      </div>
      ${queue.error ? `<div class="form-error" role="alert">${icon("alert")}<span>${esc(queue.error)}</span></div>` : ""}
      ${body}
      <p class="hint">MacRunner runs the Mac connection preflight before each app starts.</p>
    </section>`;
}

function refreshInstallQueueDom(force = false) {
  const hosts = document.querySelectorAll("[data-queue-host]");
  if (!hosts.length) return;
  const queue = state.installQueue;
  const sig = JSON.stringify([queue.items, queue.error, queue.loading && !queue.loaded]);
  hosts.forEach((host) => {
    if (!force && host.dataset.sig === sig) return;
    host.dataset.sig = sig;
    host.innerHTML = installQueueHtml();
  });
}

async function loadInstallQueue({ silent = false } = {}) {
  if (state.installQueue.loading) return;
  state.installQueue.loading = true;
  refreshInstallQueueDom();
  try {
    const data = await api("/api/install/queue");
    state.installQueue.items = Array.isArray(data.items) ? data.items : [];
    state.installQueue.active = Boolean(data.active);
    state.installQueue.loaded = true;
    state.installQueue.error = "";
  } catch (error) {
    state.installQueue.error = error.message || "Could not load the Mac install queue.";
    if (!silent) showError(error, "Could not load the Mac install queue.");
  } finally {
    state.installQueue.loading = false;
    refreshInstallQueueDom();
    syncAppCards(document);
  }
}

async function queueInstallApp(appId) {
  if (!appId || isBusy(`queue:${appId}`)) return;
  const app = findApp(appId);
  setBusy(`queue:${appId}`, true);
  syncAppCards(document);
  try {
    const data = await api("/api/install/queue", { method: "POST", json: { app_id: appId } });
    if (Array.isArray(data.items)) {
      state.installQueue.items = data.items;
      state.installQueue.active = Boolean(data.active);
      state.installQueue.loaded = true;
      state.installQueue.error = "";
      refreshInstallQueueDom(true);
    } else {
      await loadInstallQueue({ silent: true });
    }
    toast(`${app?.name || "The app"} is in the Mac install queue.`, "success", 4000);
  } catch (error) {
    showError(error, "MacRunner could not add the app to the Mac install queue.");
    if (error.code === "already_queued") await loadInstallQueue({ silent: true });
  } finally {
    setBusy(`queue:${appId}`, false);
    refreshInstallQueueDom();
    syncAppCards(document);
  }
}

async function removeQueueItem(itemId) {
  if (!itemId || isBusy(`queue-remove:${itemId}`)) return;
  setBusy(`queue-remove:${itemId}`, true);
  refreshInstallQueueDom(true);
  try {
    const data = await api(`/api/install/queue/${encodeURIComponent(itemId)}`, { method: "DELETE" });
    if (Array.isArray(data.items)) {
      state.installQueue.items = data.items;
      state.installQueue.active = Boolean(data.active);
      refreshInstallQueueDom(true);
      syncAppCards(document);
    } else {
      await loadInstallQueue({ silent: true });
    }
    toast("Removed the app from the Mac install queue.", "info", 3000);
  } catch (error) {
    showError(error, "MacRunner could not remove the queue item.");
  } finally {
    setBusy(`queue-remove:${itemId}`, false);
    refreshInstallQueueDom(true);
  }
}

/* ---------- App cards ---------- */

function renderAppActions(app) {
  const compat = compatibility(app, state.overview?.runtime);
  const launching = isBusy(`launch:${app.id}`);
  const quitting = isBusy(`quit:${app.id}`);
  const removing = isBusy(`remove:${app.id}`);
  const queueBusy = isBusy(`queue:${app.id}`);
  const queueItems = state.installQueue?.items || [];
  const queued = queueItems.find((item) => item.app_id === app.id && (item.status === "waiting" || item.status === "running"));
  const queueDisabled = queueBusy || Boolean(queued) || compat.blocked;
  const queueLabel = queueBusy
    ? `<span class="spinner"></span>Adding…`
    : queued
      ? `${icon(queued.status === "running" ? "refresh" : "check")}${queued.status === "running" ? "Installing…" : "Queued"}`
      : `${icon("install")}Install on Mac`;
  const queueTitle = compat.blocked ? compat.message : queued ? "This app is already in the Mac install queue" : "Add this app to the Mac install queue";
  const queueButton = `<button class="btn btn-ghost btn-sm" type="button" data-action="queue-install" data-app-id="${esc(app.id)}" ${queueDisabled ? "disabled" : ""} title="${esc(queueTitle)}">${queueLabel}</button>`;
  const details = `<button class="btn btn-ghost btn-sm" type="button" data-action="detail" data-app-id="${esc(app.id)}">Details</button>`;
  const trash = `<button class="btn btn-ghost btn-icon btn-sm" type="button" data-action="remove" data-app-id="${esc(app.id)}" aria-label="Remove ${esc(app.name)}" title="Remove from library" ${removing ? "disabled" : ""}>${removing ? `<span class="spinner"></span>` : icon("trash")}</button>`;
  if (app.running) {
    return `<button class="btn btn-soft btn-sm" type="button" data-action="quit" data-app-id="${esc(app.id)}" ${quitting ? "disabled" : ""}>${quitting ? `<span class="spinner"></span>Stopping…` : `${icon("stop")}Stop`}</button>${details}${trash}`;
  }
  const disabled = launching || compat.blocked;
  const label = launching ? `<span class="spinner"></span>Opening…` : compat.blocked ? esc(compat.short || "Not compatible") : `${icon("play")}Launch`;
  const title = compat.blocked ? compat.message : app.running ? "Quit the app on the Mac" : "Copy to the Mac if needed, then open";
  return `<button class="btn btn-primary btn-sm" type="button" data-action="launch" data-app-id="${esc(app.id)}" ${disabled ? "disabled" : ""} title="${esc(title)}">${label}</button>${queueButton}${details}${trash}`;
}

function appCardSignature(app) {
  const runtime = state.overview?.runtime;
  const queued = (state.installQueue?.items || []).find((item) => item.app_id === app.id && (item.status === "waiting" || item.status === "running"));
  return JSON.stringify([
    app.running, app.version, app.category, app.architectures, app.size_bytes, app.min_macos, app.updated_at, app.icon_file,
    runtime?.online, runtime?.macos?.arch, runtime?.macos?.version, isBusy(`launch:${app.id}`), isBusy(`quit:${app.id}`), isBusy(`remove:${app.id}`),
    isBusy(`queue:${app.id}`), queued?.id, queued?.status,
  ]);
}

function appCardHtml(app) {
  const compat = compatibility(app, state.overview?.runtime);
  const category = categoryLabel(app);
  const version = app.version ? `v${app.version}` : "Version not declared";
  const sig = appCardSignature(app);
  return `
    <article class="app-card ${app.running ? "is-running" : ""}" data-app-card data-app-id="${esc(app.id)}" data-sig="${esc(sig)}">
      <div class="app-card-top">
        <button class="app-open" type="button" data-action="detail" data-app-id="${esc(app.id)}" aria-label="Open details for ${esc(app.name)}">${appIcon(app)}</button>
        <div class="app-card-title">
          <button class="app-name-btn" type="button" data-action="detail" data-app-id="${esc(app.id)}">${esc(app.name)}</button>
          <div class="app-sub">${esc(version)}${category ? ` · ${esc(category)}` : ""}</div>
          ${app.running ? `<span class="app-running-label"><span class="dot"></span>Running on the Mac</span>` : ""}
        </div>
      </div>
      <div class="app-tags">${appMetaTags(app)}</div>
      ${compat.message ? `<div class="app-compat ${compat.level === "error" ? "is-error" : ""}">${icon(compat.level === "error" ? "alert" : "info")}<span>${esc(compat.message)}</span></div>` : ""}
      <div class="app-actions" data-app-actions>${renderAppActions(app)}</div>
    </article>`;
}

function syncAppCards(root = document) {
  root.querySelectorAll("[data-app-card]").forEach((card) => {
    const app = findApp(card.dataset.appId);
    if (!app) return;
    const sig = appCardSignature(app);
    if (card.dataset.sig === sig) return;
    const template = document.createElement("template");
    template.innerHTML = appCardHtml(app).trim();
    const fresh = template.content.firstElementChild;
    if (fresh) card.replaceWith(fresh);
  });
  bindAppIcons(root);
}

function emptyLibraryPanel({ search = false } = {}) {
  if (search) {
    return `
      <div class="empty-panel">
        <span class="empty-icon">${icon("search")}</span>
        <h3>No apps match that search.</h3>
        <p>Try a shorter name, clear the search, or install another DMG or .app bundle.</p>
        <div class="empty-actions"><button class="btn btn-ghost" type="button" data-action="clear-search">Clear search</button></div>
      </div>`;
  }
  return `
    <div class="empty-panel">
      <span class="empty-icon">${icon("library")}</span>
      <h3>No apps installed yet.</h3>
      <p>Choose a DMG, a ZIP archive, or an .app folder. MacRunner reads the bundle, keeps it in your library, and copies it to the Mac when you press Launch.</p>
      <div class="empty-actions">
        <button class="btn btn-primary" type="button" data-action="browse-files">${icon("file")}Choose DMG or ZIP</button>
        <button class="btn btn-ghost" type="button" data-action="browse-folder">${icon("folder")}Choose .app folder</button>
        <a class="btn btn-ghost" href="#/guide">How it works</a>
      </div>
    </div>`;
}

/* ---------- Readiness checks ---------- */

function checkIconName(status) {
  return status === "ok" ? "check" : status === "fail" ? "x" : status === "warn" ? "alert" : "info";
}

function renderCheckRow(check, { compact = false } = {}) {
  const showFix = check.fix && (check.status === "fail" || (!compact && check.status === "warn"));
  return `
    <div class="check-row check-${esc(check.status)}">
      <span class="check-icon">${icon(checkIconName(check.status))}</span>
      <div class="check-main">
        <div class="check-label">${esc(check.label)}</div>
        <div class="check-detail">${esc(check.detail)}</div>
        ${showFix ? `<div class="check-fix"><strong>Fix:</strong> ${esc(check.fix)}</div>` : ""}
      </div>
    </div>`;
}

function doctorSummaryHtml(doctor) {
  const s = doctor?.summary;
  if (!s) return "";
  const parts = [`<span class="tag tag-universal">${s.ok} ready</span>`];
  if (s.warns) parts.push(`<span class="tag tag-warn">${s.warns} warning${s.warns === 1 ? "" : "s"}</span>`);
  if (s.fails) parts.push(`<span class="tag tag-error">${s.fails} failure${s.fails === 1 ? "" : "s"}</span>`);
  return parts.join("");
}

function overviewChecksHtml() {
  if (state.doctorLoading && !state.doctor) {
    return `<div class="doctor-loading"><span class="spinner"></span>Checking DMG tools, SSH, QEMU, and the Mac connection…</div>`;
  }
  if (!state.doctor) {
    return `<div class="doctor-loading"><span>Checks have not run yet.</span><button class="btn btn-ghost btn-sm" type="button" data-action="refresh-doctor">Run checks</button></div>`;
  }
  const rank = { fail: 0, warn: 1, info: 2, ok: 3 };
  const sorted = [...state.doctor.checks].sort((a, b) => (rank[a.status] ?? 4) - (rank[b.status] ?? 4));
  const shown = sorted.slice(0, 5);
  const more = sorted.length - shown.length;
  return `
    <div class="check-list">${shown.map((check) => renderCheckRow(check, { compact: true })).join("")}</div>
    ${more > 0 ? `<p class="check-note">${more} more check${more === 1 ? "" : "s"} in <a class="text-link" href="#/runtime">Runtime</a>.</p>` : ""}`;
}

function refreshOverviewChecks() {
  const host = document.getElementById("overview-checks");
  if (host) host.innerHTML = overviewChecksHtml();
  const summary = document.getElementById("overview-doctor-summary");
  if (summary) summary.innerHTML = doctorSummaryHtml(state.doctor);
}

function syncDoctorButtons() {
  document.querySelectorAll("[data-doctor-button]").forEach((button) => {
    button.disabled = state.doctorLoading;
    button.innerHTML = state.doctorLoading ? `<span class="spinner"></span>Checking…` : `${icon("refresh")}Check again`;
  });
}

/* ---------- Overview page ---------- */

function overviewApps() {
  const apps = [...(state.overview?.apps || [])];
  apps.sort((a, b) => Number(Boolean(b.running)) - Number(Boolean(a.running)) || String(b.added_at || "").localeCompare(String(a.added_at || "")));
  return apps;
}

function overviewPreflightSummaryHtml() {
  const latest = state.overview?.preflight?.latest_all_apps;
  const busy = Boolean(state.overviewRecheckBusy);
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
    </div>`;
}

function refreshOverviewPreflightSummary() {
  const host = document.getElementById("overview-preflight-summary");
  if (host) host.innerHTML = overviewPreflightSummaryHtml();
}

async function recheckFailedFromOverview() {
  if (state.overviewRecheckBusy) return;
  const latest = state.overview?.preflight?.latest_all_apps;
  const failures = latest?.app_summary?.failures;
  const ids = (Array.isArray(failures) ? failures : [])
    .map((item) => String(item?.id || "").trim())
    .filter(Boolean);
  if (!ids.length) {
    toast("There are no failed apps to recheck.", "warn");
    return;
  }
  state.overviewRecheckBusy = true;
  refreshOverviewPreflightSummary();
  try {
    const data = await api("/api/runtime/preflight", { method: "POST", json: { all_apps: true, app_ids: ids } });
    state.preflight.result = data.result || null;
    applyPreflightMeta(data);
    state.preflight.allAppsSelected = state.preflight.result?.all_apps ? 0 : -1;
    state.preflight.error = "";
    state.preflight.pendingAllAppsReport = false;
    const ok = Boolean(state.preflight.result?.ok);
    toast(ok ? "Rechecked failed apps. All passed." : "Rechecked failed apps. Some still fail.", ok ? "success" : "warn", 4500);
    await refreshOverview({ silent: true });
    state.overviewRecheckBusy = false;
    refreshOverviewPreflightSummary();
    window.location.hash = "#/runtime";
  } catch (error) {
    state.overviewRecheckBusy = false;
    refreshOverviewPreflightSummary();
    showError(error, "MacRunner could not recheck the failed apps.");
  }
}

function openOverviewPreflightReport() {
  state.preflight.pendingAllAppsReport = true;
  if (window.location.hash === "#/runtime") {
    loadPreflight({ silent: true });
  } else {
    window.location.hash = "#/runtime";
  }
}

function overviewHtml() {
  const apps = overviewApps();
  const runtime = state.overview?.runtime;
  const shownApps = apps.slice(0, 6);
  const appsHtml = shownApps.length ? shownApps.map(appCardHtml).join("") : emptyLibraryPanel();
  return `
    <section class="page-head">
      <div>
        <h1>Run Mac apps without leaving this PC.</h1>
        <p class="lede">Install a DMG or .app once. MacRunner runs it in a local macOS VM on this PC and shows the screen here. A remote Mac stays available as an optional second mode.</p>
      </div>
      <div class="head-actions">
        <button class="btn btn-primary btn-lg" type="button" data-action="install">${icon("install")}Install app</button>
      </div>
    </section>

    <section class="overview-grid" aria-label="Mac display and runtime">
      <article class="stage-card" id="stage-card">
        <div class="stage-top">
          <div class="stage-title"><span class="stage-dots" aria-hidden="true"><i></i><i></i><i></i></span><span>Mac display</span></div>
          <span class="stage-chip" id="stage-chip"></span>
        </div>
        <div class="stage-body" id="stage-body"></div>
        <div class="stage-foot" id="stage-foot"></div>
      </article>

      <div class="overview-side">
        <article class="card runtime-card" id="runtime-summary-card"></article>
        <article class="card install-card">
          <div class="install-card-head"><h2>Install an app</h2><span>DMG · ZIP · APP</span></div>
          <button class="dropzone" type="button" data-action="install">
            <span class="dropzone-icon">${icon("upload")}</span>
            <span class="dropzone-text"><strong>Drop a DMG or .app here</strong><span>or click to choose what to install</span></span>
            <span class="drop-arrow">${icon("arrow")}</span>
          </button>
          <p class="install-note"><strong>Original DMGs work best.</strong> MacRunner keeps the DMG and mounts it inside macOS, so icons, signatures, and links stay intact.</p>
        </article>
      </div>
    </section>

    <section class="section">
      <div class="section-head">
        <div><h2>Installed apps</h2><p class="section-sub">${apps.length ? `${apps.length} app${apps.length === 1 ? "" : "s"} in your library${runtime ? ` · ${runtimeModeLabel(runtime.mode)}` : ""}` : "Your library is ready for its first app."}</p></div>
        <div class="head-actions">
          ${apps.length > 6 ? `<a class="text-link" href="#/library">View all ${apps.length} ${icon("arrow")}</a>` : apps.length ? `<a class="text-link" href="#/library">Open library ${icon("arrow")}</a>` : ""}
        </div>
      </div>
      <div class="app-grid" id="overview-apps">${appsHtml}</div>
    </section>

    <section class="section">
      <div class="section-head">
        <div><h2>Readiness</h2><p class="section-sub">What works now, and what still needs attention.</p></div>
        <div class="head-actions"><span class="doctor-summary" id="overview-doctor-summary">${doctorSummaryHtml(state.doctor)}</span><button class="btn btn-ghost btn-sm" type="button" data-action="refresh-doctor" data-doctor-button ${state.doctorLoading ? "disabled" : ""}>${state.doctorLoading ? `<span class="spinner"></span>Checking…` : `${icon("refresh")}Check again`}</button></div>
      </div>
      <div id="overview-preflight-summary">${overviewPreflightSummaryHtml()}</div>
      <div id="overview-checks">${overviewChecksHtml()}</div>
    </section>`;
}

/* ---------- Library page ---------- */

function filteredLibraryApps() {
  const query = state.library.query.trim().toLowerCase();
  let apps = [...(state.overview?.apps || [])];
  if (query) {
    apps = apps.filter((app) =>
      [app.name, app.bundle_id, app.bundle_name, app.version, app.category, ...(app.architectures || [])]
        .filter(Boolean).some((value) => String(value).toLowerCase().includes(query))
    );
  }
  const sort = state.library.sort;
  apps.sort((a, b) => {
    if (sort === "name") return String(a.name || "").localeCompare(String(b.name || ""), undefined, { sensitivity: "base" });
    if (sort === "size") return Number(b.size_bytes || 0) - Number(a.size_bytes || 0);
    if (sort === "running") return Number(Boolean(b.running)) - Number(Boolean(a.running)) || String(a.name || "").localeCompare(String(b.name || ""));
    return String(b.added_at || "").localeCompare(String(a.added_at || ""));
  });
  return apps;
}

function libraryGridHtml() {
  const apps = filteredLibraryApps();
  const total = state.overview?.apps?.length || 0;
  if (!total) return `<div class="app-grid">${emptyLibraryPanel()}</div>`;
  if (!apps.length) return `<div class="app-grid">${emptyLibraryPanel({ search: true })}</div>`;
  return `<div class="app-grid">${apps.map(appCardHtml).join("")}</div>`;
}

function libraryPageHtml() {
  const total = state.overview?.apps?.length || 0;
  const apps = filteredLibraryApps();
  return `
    <section class="page-head compact">
      <div>
        <h1>Library</h1>
        <p class="lede">Every app MacRunner knows how to install. Original DMGs stay in the library; ZIP and .app copies are stored as app bundles.</p>
      </div>
      <div class="head-actions">
        <button class="btn btn-ghost btn-lg" type="button" data-action="browse-folder">${icon("folder")}Add .app folder</button>
        <button class="btn btn-primary btn-lg" type="button" data-action="install">${icon("install")}Install app</button>
      </div>
    </section>
    <div class="toolbar" role="search">
      <div class="search-box">
        ${icon("search")}
        <input class="input" id="library-search" type="search" placeholder="Search by name, bundle ID, or CPU type" aria-label="Search installed apps" value="${esc(state.library.query)}" autocomplete="off">
        <button class="search-clear" type="button" data-action="clear-search" aria-label="Clear search" ${state.library.query ? "" : "hidden"}>${icon("x")}</button>
      </div>
      <select class="input toolbar-select" id="library-sort" aria-label="Sort installed apps">
        <option value="recent" ${state.library.sort === "recent" ? "selected" : ""}>Recently added</option>
        <option value="name" ${state.library.sort === "name" ? "selected" : ""}>Name A–Z</option>
        <option value="running" ${state.library.sort === "running" ? "selected" : ""}>Running first</option>
        <option value="size" ${state.library.sort === "size" ? "selected" : ""}>Largest first</option>
      </select>
      <span class="toolbar-count" id="library-count">${total ? `${apps.length} of ${total} app${total === 1 ? "" : "s"}` : "No apps yet"}</span>
    </div>
    <div class="library-queue" data-queue-host="library"></div>
    <div id="library-grid-wrap">${libraryGridHtml()}</div>`;
}

/* ---------- Runtime page ---------- */

function runtimeField({ id, label, value = "", type = "text", hint = "", optional = false, placeholder = "", mono = false, span2 = false, min, max, step, autocomplete = "off" }) {
  const attrs = [
    `id="${esc(id)}"`, `type="${esc(type)}"`, `value="${esc(value ?? "")}"`,
    `placeholder="${esc(placeholder)}"`, `autocomplete="${esc(autocomplete)}"`,
    min !== undefined ? `min="${esc(min)}"` : "",
    max !== undefined ? `max="${esc(max)}"` : "",
    step !== undefined ? `step="${esc(step)}"` : "",
  ].filter(Boolean).join(" ");
  return `
    <div class="field ${span2 ? "span-2" : ""}">
      <label for="${esc(id)}">${esc(label)}${optional ? `<span class="optional">optional</span>` : ""}</label>
      <input class="input ${mono ? "mono" : ""}" ${attrs}>
      ${hint ? `<span class="hint">${esc(hint)}</span>` : ""}
    </div>`;
}

function runtimeSelect({ id, label, value, options, hint = "", span2 = false }) {
  return `
    <div class="field ${span2 ? "span-2" : ""}">
      <label for="${esc(id)}">${esc(label)}</label>
      <select class="input" id="${esc(id)}">
        ${options.map(([optionValue, text]) => `<option value="${esc(optionValue)}" ${String(value) === String(optionValue) ? "selected" : ""}>${esc(text)}</option>`).join("")}
      </select>
      ${hint ? `<span class="hint">${esc(hint)}</span>` : ""}
    </div>`;
}

function sshKeyPanelHtml() {
  const info = state.sshKey;
  if (!info) {
    return `<div class="ssh-key-panel"><div class="doctor-loading"><span class="spinner"></span>Checking the MacRunner SSH key…</div></div>`;
  }
  const exists = Boolean(info.exists);
  const saved = Boolean(info.saved);
  const busy = isBusy("create-ssh-key");
  const keyPath = info.key_path || state.settings?.runtime?.ssh?.key_path || "";
  return `
    <div class="ssh-key-panel">
      <div class="ssh-key-head">
        <div class="ssh-key-title">
          <span class="ssh-key-icon">${icon("key")}</span>
          <div>
            <strong>${exists ? "MacRunner SSH key" : "Create a MacRunner SSH key"}</strong>
            <span>${exists ? (saved ? "This key is saved in Runtime settings. Add the public key line to ~/.ssh/authorized_keys in macOS." : "A key is on this PC. Press Use this key to save it in Runtime settings.") : "Make a new ed25519 key in the MacRunner data folder. MacRunner never overwrites an existing key."}</span>
          </div>
        </div>
        <button class="btn btn-soft btn-sm" type="button" data-action="create-ssh-key" ${busy ? "disabled" : ""}>${busy ? `<span class="spinner"></span>Working…` : `${icon("key")}${exists ? "Use this key" : "Create SSH key"}`}</button>
      </div>
      ${exists && info.public_key ? `
        <div class="ssh-key-public">
          <label for="ssh-public-key">Public key line · add it to ~/.ssh/authorized_keys in macOS</label>
          <div class="ssh-key-copy-row">
            <textarea class="input mono" id="ssh-public-key" rows="2" readonly>${esc(info.public_key)}</textarea>
            <button class="btn btn-ghost" type="button" data-action="copy-ssh-key">${icon("copy")}Copy</button>
          </div>
          <span class="hint">Private key file: <code>${esc(keyPath)}</code>. Keep it on this PC.</span>
        </div>` : ""}
    </div>`;
}

function sshKeySignature() {
  const info = state.sshKey;
  return JSON.stringify([info?.exists, info?.public_key, info?.key_path, info?.saved, info?.configured_key_path, state.settings?.runtime?.ssh?.key_path, isBusy("create-ssh-key")]);
}

function syncSshKeyPanel(force = false) {
  const host = document.getElementById("ssh-key-host");
  if (!host) return;
  const sig = sshKeySignature();
  if (!force && host.dataset.sig === sig) return;
  host.dataset.sig = sig;
  host.innerHTML = sshKeyPanelHtml();
}

function firstBootGuide() {
  return state.overview?.first_boot || null;
}

function firstBootCommand(commandId) {
  const steps = firstBootGuide()?.steps || [];
  for (const step of steps) {
    const command = (step.commands || []).find((item) => item.id === commandId);
    if (command) return command;
  }
  return null;
}

const FIRST_BOOT_ACTION_ICONS = {
  "open-vm-setup": "bolt",
  "start-vm": "play",
  "create-ssh-key": "key",
  "test-runtime": "plug",
  "connect-display": "desktop",
};

function firstBootActionBusy(action) {
  return Boolean({ "start-vm": isBusy("start-vm"), "create-ssh-key": isBusy("create-ssh-key"), "test-runtime": isBusy("test-runtime") }[action]);
}

function firstBootActionsHtml(step) {
  const actions = step.actions || [];
  if (!actions.length) return "";
  return `<div class="first-boot-actions">${actions.map((item, index) => {
    const busy = firstBootActionBusy(item.action);
    const disabled = busy || ((item.action === "open-vm-setup" || item.action === "start-vm") && backupOpBusy());
    let label = `${icon(FIRST_BOOT_ACTION_ICONS[item.action] || "bolt")}${esc(item.label || "")}`;
    if (busy) {
      if (item.action === "start-vm") label = `<span class="spinner"></span>Starting…`;
      else if (item.action === "create-ssh-key") label = `<span class="spinner"></span>Working…`;
      else if (item.action === "test-runtime") label = `<span class="spinner"></span>Testing…`;
    }
    return `<button class="btn ${index === 0 ? "btn-primary" : "btn-soft"} btn-sm" type="button" data-action="${esc(item.action)}"${disabled ? " disabled" : ""}>${label}</button>`;
  }).join("")}</div>`;
}

function firstBootCommandsHtml(step) {
  const commands = step.commands || [];
  if (!commands.length) return "";
  return `<div class="first-boot-commands">${commands.map((command) => `
    <div class="first-boot-command">
      <div class="first-boot-command-head"><span>${esc(command.label || "Copy command")}</span><button class="btn btn-ghost btn-sm" type="button" data-action="copy-first-boot" data-command-id="${esc(command.id || "")}">${icon("copy")}Copy</button></div>
      <pre class="first-boot-command-text"><code>${esc(command.text || "")}</code></pre>
    </div>`).join("")}</div>`;
}

function firstBootPanelHtml() {
  const guide = firstBootGuide();
  if (!guide) {
    return `<div class="first-boot-panel"><div class="doctor-loading"><span class="spinner"></span>Loading first-boot guide…</div></div>`;
  }
  const steps = guide.steps || [];
  const completed = Number(guide.completed) || 0;
  const total = Number(guide.total) || steps.length;
  const complete = Boolean(guide.complete);
  const subtitle = complete ? "First boot is complete. MacRunner can install and launch apps." : "Follow the current step. MacRunner checks each step automatically.";
  const connect = guide.can_connect_display
    ? `<button class="btn btn-soft btn-sm" type="button" data-action="connect-display">${icon("desktop")}Connect display</button>`
    : "";
  return `
    <div class="first-boot-panel${complete ? " is-complete" : ""}">
      <div class="first-boot-head">
        <div class="first-boot-title"><span class="first-boot-icon">${icon("check")}</span><div><strong>First-boot guide</strong><span>${esc(subtitle)}</span></div></div>
        <div class="first-boot-head-side">${connect}<span class="first-boot-count">${completed} of ${total} done</span></div>
      </div>
      <ol class="first-boot-steps">
        ${steps.map((step, index) => {
          const status = step.status || (step.done ? "done" : "pending");
          const isCurrent = status === "current";
          const working = Boolean(step.working);
          let mark = String(index + 1);
          let markLabel = `Step ${index + 1} not done`;
          if (step.done) {
            mark = icon("check");
            markLabel = "Done";
          } else if (isCurrent && working) {
            mark = `<span class="spinner"></span>`;
            markLabel = "In progress";
          } else if (isCurrent) {
            markLabel = `Current step, step ${index + 1}`;
          }
          const instructions = isCurrent && (step.instructions || []).length
            ? `<ol class="first-boot-instructions">${step.instructions.map((item) => `<li>${esc(item)}</li>`).join("")}</ol>`
            : "";
          const commands = isCurrent ? firstBootCommandsHtml(step) : "";
          const actions = isCurrent ? firstBootActionsHtml(step) : "";
          return `
            <li class="first-boot-step is-${esc(status)}${working ? " is-working" : ""}"${isCurrent ? ' aria-current="step"' : ""}>
              <span class="first-boot-mark" role="img" aria-label="${esc(markLabel)}">${mark}</span>
              <div class="first-boot-main">
                <div class="first-boot-step-head"><strong>${esc(step.title || "")}</strong>${isCurrent ? `<span class="first-boot-badge">${working ? "Working" : "Current step"}</span>` : ""}</div>
                <span class="first-boot-detail">${esc(step.detail || "")}</span>
                ${instructions}${commands}${actions}
              </div>
            </li>`;
        }).join("")}
      </ol>
    </div>`;
}

function firstBootSignature() {
  return JSON.stringify([
    firstBootGuide(),
    isBusy("create-ssh-key"), isBusy("start-vm"), isBusy("test-runtime"), isBusy("start-setup"), backupOpBusy(),
  ]);
}

function syncFirstBootPanel(force = false) {
  const host = document.getElementById("first-boot-host");
  if (!host) return;
  const sig = firstBootSignature();
  if (!force && host.dataset.sig === sig) return;
  host.dataset.sig = sig;
  host.innerHTML = firstBootPanelHtml();
}

function syncRuntimeHelperUi(force = false) {
  syncSshKeyPanel(force);
  syncFirstBootPanel(force);
}

async function loadSshKey({ force = true } = {}) {
  try {
    state.sshKey = await api("/api/runtime/ssh-key");
  } catch {
    if (!state.sshKey) state.sshKey = { exists: false, key_path: "", public_key: "", saved: false };
  }
  syncSshKeyPanel(force);
  syncFirstBootPanel(force);
}

async function createSshKey() {
  if (isBusy("create-ssh-key")) return;
  setBusy("create-ssh-key", true);
  syncSshKeyPanel(true);
  syncFirstBootPanel(true);
  try {
    const data = await api("/api/runtime/ssh-key", { method: "POST", json: {} });
    state.sshKey = { ...(state.sshKey || {}), ...data, exists: true, saved: true };
    if (state.settings?.runtime?.ssh) state.settings.runtime.ssh.key_path = data.key_path || "";
    const field = document.getElementById("f-ssh-key");
    if (field) field.value = data.key_path || "";
    await refreshOverview({ silent: true });
    syncSshKeyPanel(true);
    syncFirstBootPanel(true);
    refreshRuntimeLivePanel(true);
    toast(data.created ? "SSH key created and saved in Runtime settings." : "Existing MacRunner SSH key saved in Runtime settings.", "success", 5000);
    loadDoctor({ refresh: true, quiet: true });
  } catch (error) {
    showError(error, "MacRunner could not create the SSH key.");
  } finally {
    setBusy("create-ssh-key", false);
    syncSshKeyPanel(true);
    syncFirstBootPanel(true);
  }
}

async function copySshKey() {
  const text = state.sshKey?.public_key || "";
  if (!text) {
    toast("Create an SSH key first.", "warn");
    return;
  }
  const ok = await copyText(text);
  toast(ok ? "Public key copied. Add it to ~/.ssh/authorized_keys on the Mac." : "Copy failed. Select the public key and copy it manually.", ok ? "success" : "warn", 5000);
}

async function copyFirstBootCommand(commandId) {
  const command = firstBootCommand(commandId);
  if (!command?.text) {
    toast("There is no command to copy yet.", "warn");
    return;
  }
  const ok = await copyText(command.text);
  const copied = commandId === "authorize-ssh-key"
    ? "SSH key command copied. Paste it into Terminal inside macOS."
    : "Command copied.";
  toast(ok ? copied : "Copy failed. Select the command text and copy it manually.", ok ? "success" : "warn", 5000);
}

function runtimeFormHtml() {
  const rt = state.settings?.runtime;
  if (!rt) return `<div class="card form-card"><div class="doctor-loading"><span class="spinner"></span>Loading runtime settings…</div></div>`;
  const mode = state.formMode || rt.mode;
  const ssh = rt.ssh;
  const remote = rt.remote_vnc;
  const q = rt.qemu;
  const net = state.settings?.network || {};
  const startup = state.settings?.startup || {};
  const startupSupported = Boolean(startup.supported);
  const remoteHidden = mode !== "remote";
  const qemuHidden = mode !== "qemu";
  return `
    <form id="runtime-form" novalidate autocomplete="off">
      <fieldset class="mode-picker">
        <legend>Where macOS runs</legend>
        <label class="mode-option">
          <input type="radio" name="runtime-mode" value="qemu" ${mode === "qemu" ? "checked" : ""}>
          <span class="mode-card">
            <span class="mode-icon">${icon("desktop")}</span>
            <span class="mode-copy"><strong>On this PC · macOS VM <em class="mode-tag">Recommended</em></strong><span>QEMU runs macOS locally. Prepare macOS VM sets up the boot files, recovery image, disk, and OSK.</span></span>
            <span class="mode-radio" aria-hidden="true"></span>
          </span>
        </label>
        <label class="mode-option">
          <input type="radio" name="runtime-mode" value="remote" ${mode === "remote" ? "checked" : ""}>
          <span class="mode-card">
            <span class="mode-icon">${icon("globe")}</span>
            <span class="mode-copy"><strong>Remote Mac <em class="mode-tag">Optional</em></strong><span>Use a real Mac or an existing macOS VM over SSH and VNC as a second option.</span></span>
            <span class="mode-radio" aria-hidden="true"></span>
          </span>
        </label>
      </fieldset>

      <div class="form-stack">
        <section class="form-card" data-mode-panel="remote" ${remoteHidden ? "hidden" : ""}>
          <div class="form-card-head">
            <h2>Remote Mac connection</h2>
            <p>MacRunner uses SSH to copy and launch apps. The screen uses VNC (Screen Sharing on macOS).</p>
          </div>
          <div class="field-grid">
            ${runtimeField({ id: "f-remote-host", label: "Mac host name or IP", value: ssh.host, placeholder: "192.168.1.40 or mac-studio.local", hint: "Use a hostname or IPv4 address reachable from this PC on your LAN or VPN." })}
            ${runtimeField({ id: "f-remote-port", label: "SSH port", value: ssh.port, type: "number", min: 1, max: 65535, placeholder: "22" })}
            ${runtimeField({ id: "f-vnc-host", label: "VNC host", value: remote.host, optional: true, placeholder: "Same as Mac host", hint: "Leave empty to use the Mac host above." })}
            ${runtimeField({ id: "f-vnc-port", label: "VNC port", value: remote.port, type: "number", min: 1, max: 65535, placeholder: "5900", hint: "macOS Screen Sharing listens on port 5900 by default." })}
          </div>
        </section>

        <section class="form-card" data-mode-panel="qemu" ${qemuHidden ? "hidden" : ""}>
          <div class="form-card-head">
            <h2>Managed macOS VM</h2>
            <p><strong>Prepare macOS VM</strong> fills in every boot file automatically. Change memory, CPU cores, ports, and the Apple OSK here. Manual boot file paths are available under Boot files and paths.</p>
          </div>
          <div class="field-grid">
            ${runtimeSelect({ id: "f-accelerator", label: "Accelerator", value: q.accelerator, options: [["whpx", "WHPX · Windows Hypervisor Platform"], ["kvm", "KVM · Linux"], ["hvf", "HVF · macOS host"], ["tcg", "TCG · software emulation (slow)"]], hint: "Use WHPX on Windows. Turn on Windows Hypervisor Platform in Windows Features first." })}
            ${runtimeField({ id: "f-memory", label: "Memory (MB)", value: q.memory_mb, type: "number", min: 2048, max: 262144, step: 512, hint: "8192 MB is a good start for macOS." })}
            ${runtimeField({ id: "f-cores", label: "CPU cores", value: q.cpu_cores, type: "number", min: 1, max: 64, step: 1, hint: "Leave at least two cores for Windows." })}
            ${runtimeField({ id: "f-qemu-ssh-port", label: "VM SSH port", value: q.ssh_port, type: "number", min: 1, max: 65535, hint: "Forwarded from 127.0.0.1 on this PC to port 22 in macOS." })}
            ${runtimeField({ id: "f-qemu-vnc-port", label: "VM VNC port", value: q.vnc_port, type: "number", min: 5900, max: 5999, hint: "Must be between 5900 and 5999. The built-in display connects here." })}
            ${runtimeField({ id: "f-qmp-port", label: "QMP control port", value: q.qmp_port, type: "number", min: 1, max: 65535, hint: "Local control socket so MacRunner can stop QEMU cleanly." })}
            ${runtimeField({ id: "f-backup-keep", label: "Backups to keep", value: q.backup_keep, type: "number", min: 0, max: 100, step: 1, hint: "Keep at most this many newest backups. After a backup or restore, MacRunner removes the oldest other backups. The new or restored backup and its safety backup are always kept. Use 0 to keep all backups." })}
            ${runtimeField({ id: "f-backup-max-gb", label: "Backup storage limit (GB)", value: q.backup_max_gb, type: "number", min: 0, max: 4096, step: "0.5", hint: "Maximum total size of all VM disk backups. Use 0 for no limit. MacRunner removes old backups after a backup or restore, and refuses a backup that cannot fit." })}
            <div class="field span-2">
              <label for="f-osk">Apple OSK <span class="optional">${q.osk_configured ? "saved" : "set by Prepare macOS VM"}</span></label>
              <input class="input mono" id="f-osk" type="password" value="" placeholder="${q.osk_configured ? "Saved — leave blank to keep it" : "Prepare macOS VM sets a default Apple OSK"}" autocomplete="off">
              <span class="hint">Prepare macOS VM configures a default Apple OSK automatically. You can replace it with the OSK from an Apple Mac that you own. It is stored only in your local MacRunner config and always hidden in command previews and logs.</span>
              ${q.osk_configured ? `<label class="checkbox-field"><input type="checkbox" id="f-clear-osk"> Remove the saved OSK</label>` : ""}
            </div>
          </div>
          <details class="advanced">
            <summary>Boot files and paths</summary>
            <div class="advanced-body field-grid">
              ${runtimeField({ id: "f-qemu-dir", label: "QEMU folder", value: q.qemu_dir, optional: true, mono: true, placeholder: "C:\\Program Files\\qemu", hint: "Leave empty to search PATH and the default QEMU folder. You can also enter the full path to qemu-system-x86_64.exe.", span2: true })}
              ${runtimeSelect({ id: "f-disk-format", label: "Disk format", value: q.disk_format, options: [["qcow2", "qcow2 · QEMU disk image"], ["raw", "raw · raw disk image"]], hint: "Use qcow2 for a disk created with qemu-img, or raw for a raw image." })}
              ${runtimeField({ id: "f-disk", label: "macOS disk image", value: q.disk_image, mono: true, placeholder: "D:\\VMs\\macOS\\macos.qcow2", span2: true, hint: "The disk that holds your macOS installation." })}
              ${runtimeField({ id: "f-opencore", label: "OpenCore image", value: q.opencore_image, optional: true, mono: true, placeholder: "D:\\VMs\\macOS\\OpenCore.img", span2: true, hint: "The OpenCore boot disk built by Prepare macOS VM." })}
              ${runtimeField({ id: "f-ovmf-code", label: "OVMF code file", value: q.ovmf_code, optional: true, mono: true, placeholder: "D:\\VMs\\macOS\\OVMF_CODE.fd" })}
              ${runtimeField({ id: "f-ovmf-vars", label: "OVMF vars file", value: q.ovmf_vars, optional: true, mono: true, placeholder: "D:\\VMs\\macOS\\OVMF_VARS.fd" })}
              ${runtimeField({ id: "f-installer", label: "macOS recovery image", value: q.installer_image || "", optional: true, mono: true, placeholder: "C:\\Users\\you\\AppData\\Local\\MacRunner\\vm\\BaseSystem.img", span2: true, hint: "The BaseSystem.img installer attached to the VM. Prepare macOS VM downloads and converts it from Apple's recovery server." })}
            </div>
          </details>
          <details class="advanced">
            <summary>CPU model and extra QEMU arguments</summary>
            <div class="advanced-body field-grid">
              ${runtimeField({ id: "f-cpu-model", label: "CPU model", value: q.cpu_model, mono: true, span2: true, hint: "QEMU -cpu value. The default Skylake-Client profile supports AVX2 for macOS Sonoma and newer on WHPX." })}
              <div class="field span-2">
                <label for="f-extra-args">Extra QEMU arguments</label>
                <textarea class="input mono" id="f-extra-args" rows="3" placeholder="-device virtio-serial-pci">${esc(q.extra_args || "")}</textarea>
                <span class="hint">Appended to the end of the QEMU command. On Windows, wrap paths with spaces in double quotes.</span>
              </div>
            </div>
          </details>
        </section>

        <section class="form-card" data-mode-panel="qemu" ${qemuHidden ? "hidden" : ""}>
          <div class="form-card-head">
            <h2>Downloads and proxy</h2>
            <p>Use an HTTP proxy for Prepare macOS VM downloads on a restricted network. Offline import does not use the network.</p>
          </div>
          <div class="field-grid">
            ${runtimeField({ id: "f-proxy-url", label: "HTTP proxy URL", value: net.proxy_url || "", optional: true, mono: true, placeholder: "http://proxy.example.com:8080", hint: "Only http:// proxy URLs are supported. HTTPS downloads use CONNECT through this proxy. Leave empty to use the system network settings." })}
            ${runtimeField({ id: "f-no-proxy", label: "Proxy bypass list", value: net.no_proxy || "", optional: true, mono: true, placeholder: "localhost, 127.0.0.1, .corp.example", hint: "Host names, IP addresses, or suffixes that connect directly. Separate them with commas." })}
            ${runtimeField({ id: "f-proxy-username", label: "Proxy user name", value: net.proxy_username || "", optional: true, hint: "Set both the user name and password, or leave both empty." })}
            ${runtimeField({ id: "f-proxy-password", label: "Proxy password", value: "", type: "password", optional: true, placeholder: net.proxy_password_configured ? "Saved — leave blank to keep it" : "Optional proxy password", hint: "Stored only in your local MacRunner config and hidden from settings, diagnostics, and logs." })}
            <div class="field span-2">
              ${net.proxy_password_configured ? `<label class="checkbox-field"><input type="checkbox" id="f-clear-proxy-password"><span>Remove the saved proxy password and user name.</span></label>` : ""}
              <span class="hint">When this PC cannot reach Apple or the QEMU download server directly, set an HTTP proxy here. On a fully offline PC, use Import VM files in the Prepare macOS VM window.</span>
            </div>
          </div>
        </section>

        <section class="form-card" data-mode-panel="qemu" ${qemuHidden ? "hidden" : ""}>
          <div class="form-card-head">
            <h2>Daily use</h2>
            <p>Choose what MacRunner does when it starts or exits. These options apply to the local macOS VM.</p>
          </div>
          <div class="daily-options">
            <div class="daily-option">
              <label class="checkbox-field"><input type="checkbox" id="f-auto-start-vm" ${rt.auto_start_vm ? "checked" : ""}><span>Start the VM when MacRunner opens</span></label>
              <span class="hint">MacRunner starts the local macOS VM when the server starts, if the VM files are ready. If starting fails, MacRunner stays open and shows a warning.</span>
            </div>
            <div class="daily-option">
              <label class="checkbox-field"><input type="checkbox" id="f-auto-connect-display" ${rt.auto_connect_display ? "checked" : ""}><span>Connect the display automatically</span></label>
              <span class="hint">When the local VM is running, MacRunner opens the display and switches to Overview. A manual disconnect stays disconnected.</span>
            </div>
            <div class="daily-option">
              <label class="checkbox-field"><input type="checkbox" id="f-stop-vm-on-exit" ${rt.stop_vm_on_exit ? "checked" : ""}><span>Stop the VM when MacRunner exits</span></label>
              <span class="hint">Ask macOS to shut down cleanly when the MacRunner server stops with Ctrl+C or a normal stop signal. A forced kill cannot run this cleanup.</span>
            </div>
          </div>
        </section>

        <section class="form-card">
          <div class="form-card-head">
            <h2>Windows sign-in and tray</h2>
            <p>Keep MacRunner ready after sign-in without keeping the browser open.</p>
          </div>
          <div class="daily-options">
            <div class="daily-option">
              <label class="checkbox-field"><input type="checkbox" id="f-start-at-sign-in" ${rt.start_at_sign_in ? "checked" : ""} ${startupSupported ? "" : "disabled"}><span>Start MacRunner at Windows sign-in and keep it in the tray</span></label>
              <span class="hint">${startupSupported
                ? `Adds MacRunner to your Windows sign-in items. At sign-in, MacRunner starts without a browser window and shows a tray icon. The tray menu opens MacRunner or exits cleanly. In local VM mode, turn on Start the VM when MacRunner opens to boot the VM at sign-in. Open MacRunner from the tray to show the page and connect the display. The tray icon and sign-in item update when you save. If the tray icon does not appear, restart MacRunner.${startup.registered && !startup.matches ? " The saved sign-in entry points to an old location. Save again to repair it." : ""}`
                : "Windows only. This setting is available when MacRunner runs on Windows."}</span>
            </div>
          </div>
        </section>

        <section class="form-card">
          <div class="form-card-head">
            <h2>Mac login (SSH)</h2>
            <p>Use the macOS account MacRunner should control. In Managed VM mode this is the account inside the VM; in Remote Mac mode it is your account on that Mac.</p>
          </div>
          <div class="field-grid">
            ${runtimeField({ id: "f-ssh-user", label: "SSH user name", value: ssh.user, placeholder: "macrunner", hint: "The short user name shown in macOS Settings → Users & Groups." })}
            ${runtimeField({ id: "f-ssh-key", label: "Private key file", value: ssh.key_path, mono: true, placeholder: "C:\\Users\\you\\.ssh\\macrunner_ed25519", hint: "Leave empty to use your SSH agent or default key. The key stays on this PC." })}
          </div>
          <div id="ssh-key-host" class="ssh-key-host">${sshKeyPanelHtml()}</div>
          <details class="advanced">
            <summary>SSH key command line (manual)</summary>
            <div class="advanced-body">
              <pre class="code-block">ssh-keygen -t ed25519 -f "$env:USERPROFILE\.ssh\macrunner_ed25519"
type "$env:USERPROFILE\.ssh\macrunner_ed25519.pub"</pre>
              <p class="field hint" style="margin-top:8px">Add the public key line to <code>~/.ssh/authorized_keys</code> on the Mac. Full steps are in the <a class="text-link" href="#/guide">setup guide</a>.</p>
            </div>
          </details>
        </section>

        <div id="first-boot-host" class="first-boot-host"${mode !== "qemu" ? " hidden" : ""}>${firstBootPanelHtml()}</div>

        <div class="form-error" id="runtime-form-error" role="alert" hidden></div>
        <div class="form-footer">
          <button class="btn btn-primary" type="submit" id="save-settings-btn" ${isBusy("save-settings") ? "disabled" : ""}>${isBusy("save-settings") ? `<span class="spinner"></span>Saving…` : `${icon("check")}Save changes`}</button>
          <button class="btn btn-ghost" type="button" id="test-runtime-btn" data-action="test-runtime" ${isBusy("test-runtime") ? "disabled" : ""}>${isBusy("test-runtime") ? `<span class="spinner"></span>Testing…` : `${icon("plug")}Test connection`}</button>
          <span class="dirty-note ${state.settingsDirty ? "is-visible" : ""}" id="runtime-dirty-note"><span class="dot"></span>Unsaved changes</span>
        </div>
      </div>
    </form>`;
}

function refreshRuntimeLivePanel(force = false) {
  const host = document.getElementById("runtime-live-panel");
  if (host) {
    const sig = runtimeCardSignature();
    if (force || host.dataset.sig !== sig) {
      host.dataset.sig = sig;
      host.innerHTML = runtimeCardInner();
    }
  }
  syncRuntimeHelperUi();
  syncDiagnosticsButtons();
  refreshBackupsDom();
}

function doctorFullHtml() {
  if (state.doctorLoading && !state.doctor) {
    return `<div class="doctor-loading"><span class="spinner"></span>Running readiness checks…</div>`;
  }
  if (!state.doctor) {
    return `<div class="doctor-loading"><span>No checks have run yet.</span><button class="btn btn-ghost btn-sm" type="button" data-action="refresh-doctor">Run checks</button></div>`;
  }
  return `<div class="check-list doctor-list-full">${state.doctor.checks.map((check) => renderCheckRow(check)).join("")}</div>`;
}

function refreshDoctorDom() {
  const full = document.getElementById("doctor-full");
  if (full) full.innerHTML = doctorFullHtml();
  const summary = document.getElementById("runtime-doctor-summary");
  if (summary) summary.innerHTML = doctorSummaryHtml(state.doctor);
  refreshOverviewChecks();
  syncDoctorButtons();
}

function runtimePageHtml() {
  return `
    <section class="page-head compact">
      <div>
        <h1>Runtime</h1>
        <p class="lede">Choose where macOS runs. MacRunner copies apps there, opens them, and brings that Mac's screen back to this PC.</p>
      </div>
      <div class="head-actions">
        <button class="btn btn-ghost btn-lg" type="button" data-action="copy-diagnostics">${icon("file")}Copy diagnostics</button>
        <a class="btn btn-ghost btn-lg" href="/api/support/bundle" download>${icon("download")}Download support bundle</a>
        <a class="btn btn-ghost btn-lg" href="#/guide">${icon("guide")}Setup guide</a>
      </div>
    </section>
    <div class="runtime-layout">
      <div class="runtime-main-col">
        <div id="runtime-setup-host"></div>
        <div id="runtime-preflight-host"></div>
        <div data-queue-host="runtime"></div>
        <div id="runtime-backups-host"></div>
        <div id="runtime-disk-host"></div>
        <div id="runtime-transfer-host"></div>
        <div id="runtime-storage-host"></div>
        <div id="runtime-bundle-host"></div>
        <div id="runtime-form-host">${runtimeFormHtml()}</div>
      </div>
      <aside class="runtime-side" aria-label="Runtime status">
        <div class="live-card" id="runtime-live-panel"></div>
        <div class="code-card">
          <div class="code-head"><h3>QEMU command preview</h3><span class="code-sub">OSK hidden</span><button class="btn btn-icon btn-sm" type="button" data-action="copy-command" aria-label="Copy QEMU command" title="Copy command">${icon("copy")}</button></div>
          <pre class="code-block" id="command-preview"></pre>
        </div>
        <div class="code-card">
          <div class="code-head"><h3>VM log</h3><span class="code-sub">Last 80 lines</span><button class="btn btn-icon btn-sm" type="button" data-action="refresh-log" aria-label="Refresh VM log" title="Refresh log">${icon("refresh")}</button></div>
          <pre class="code-block is-log" id="qemu-log"></pre>
        </div>
      </aside>
    </div>
    <section class="section doctor-section">
      <div class="section-head">
        <div><h2>System checks</h2><p class="section-sub">Tools, boot files, SSH login, and screen sharing in one place.</p></div>
        <div class="head-actions"><span class="doctor-summary" id="runtime-doctor-summary">${doctorSummaryHtml(state.doctor)}</span><button class="btn btn-ghost btn-sm" type="button" data-action="refresh-doctor" data-doctor-button ${state.doctorLoading ? "disabled" : ""}>${state.doctorLoading ? `<span class="spinner"></span>Checking…` : `${icon("refresh")}Check again`}</button></div>
      </div>
      <div id="doctor-full">${doctorFullHtml()}</div>
    </section>`;
}

/* ---------- Setup guide ---------- */

function guidePageHtml() {
  return `
    <section class="page-head compact">
      <div>
        <h1>Setup guide</h1>
        <p class="lede">MacRunner is the bridge. macOS runs in a local QEMU virtual machine on this PC. A real Mac on your network stays available as an optional second mode.</p>
      </div>
      <div class="head-actions">
        <button class="btn btn-primary btn-lg" type="button" data-action="open-vm-setup">${icon("bolt")}Prepare macOS VM</button>
        <a class="btn btn-ghost btn-lg" href="#/runtime">${icon("runtime")}Open Runtime</a>
      </div>
    </section>

    <section class="guide-steps" aria-label="How MacRunner works">
      <article class="guide-step">
        <span class="step-num">1</span>
        <h3>Install the app</h3>
        <p>Drop in a DMG, a ZIP, or an .app folder. MacRunner reads Info.plist, CPU type, minimum macOS, and the icon, then stores the app in your library.</p>
      </article>
      <article class="guide-step">
        <span class="step-num">2</span>
        <h3>Prepare the local VM</h3>
        <p>Open Runtime and click Prepare macOS VM. MacRunner downloads QEMU, OpenCore, and the Apple recovery image, creates the disk, and sets up a working Apple OSK. No manual boot files are needed.</p>
      </article>
      <article class="guide-step">
        <span class="step-num">3</span>
        <h3>Install macOS once, then launch apps</h3>
        <p>Start the VM and connect the display. Pick the macOS installer in the OpenCore boot menu, install macOS from the Recovery screen, turn on Remote Login, and let MacRunner copy each app into macOS and open it there.</p>
      </article>
    </section>

    <section class="guide-grid" aria-label="Runtime setup options">
      <article class="guide-card is-featured">
        <span class="guide-badge">${icon("desktop", "icon-sm")}On this PC · Recommended</span>
        <h2>Local macOS VM (automatic)</h2>
        <p class="guide-lead">Best if you do not own a second Mac. Click Prepare macOS VM once. MacRunner gets every file, builds the boot disk, creates the macOS disk, and sets the Apple OSK. Then pick the macOS installer in the OpenCore boot menu and install macOS from the Recovery screen inside the display panel.</p>
        <ol class="guide-list">
          <li><strong>Turn on Windows Hypervisor Platform.</strong> Open Windows Features (<code>optionalfeatures.exe</code>), check <strong>Windows Hypervisor Platform</strong>, then restart Windows. Also turn on virtualization (VT-x or AMD-V) in the PC's BIOS or UEFI settings. If 7-Zip is missing, MacRunner downloads a checked copy automatically during VM setup. You can also install 7-Zip from <a class="text-link" href="https://www.7-zip.org/" target="_blank" rel="noreferrer">7-zip.org</a>.</li>
          <li><strong>Click Prepare macOS VM.</strong> In <a class="text-link" href="#/runtime">Runtime</a>, choose macOS Sonoma (recommended), Sequoia, or Tahoe, and the disk size. MacRunner downloads QEMU for Windows, OpenCore 1.0.8 with Lilu, VirtualSMC, and WhateverGreen, and Apple's recovery image (about 1 GB in total), builds the OpenCore boot disk, converts the recovery image, creates a qcow2 disk, and configures a working Apple OSK. You can close the window while it runs. Or run <code>macrunner vm setup</code> in a terminal.</li>
          <li><strong>Start the VM and connect the display.</strong> Click Start VM, then Connect display. The OpenCore boot menu appears in the display; choose the macOS installer entry. When macOS Recovery opens, use <strong>Disk Utility</strong> to erase the empty QEMU HARDDISK (the largest internal disk, about 80 GB) as APFS with GUID Partition Map, close Disk Utility, and choose <strong>Reinstall macOS</strong>. Pick the disk and wait for the installation, then create your macOS user in the assistant.</li>
          <li><strong>Turn on Remote Login inside macOS.</strong> Open System Settings → General → Sharing and enable Remote Login. The <strong>First-boot guide</strong> on Runtime tracks five live steps and opens the current step: VM files ready, VM running, Display ready, SSH key ready, and SSH online. Click Create SSH key, then copy the command in the SSH online step and run it in Terminal inside macOS to add the public key to <code>~/.ssh/authorized_keys</code>.</li>
          <li><strong>Connect MacRunner to macOS.</strong> In Runtime → Mac login, enter the same macOS user name (default <code>macrunner</code>) and your private key path. Save changes and click Test connection. Then install an app and press Launch.</li>
        </ol>
        <pre>Server:     ${esc(window.location.origin || "http://127.0.0.1:3847")}
Files:      %LOCALAPPDATA%\MacRunner\vm  (OpenCore, recovery image, disk)
SSH:        127.0.0.1:2222  →  port 22 in macOS
Display:    127.0.0.1:5905  (QEMU VNC, opened inside MacRunner)</pre>
        <div class="guide-note">macOS may only run on Apple-branded hardware that you own, under Apple's license. The default OSK is a public key used by QEMU macOS setups; you can replace it with the OSK from an Apple Mac you own under Runtime → Managed macOS VM. The VM uses WHPX without GPU acceleration, so graphics-heavy apps and games may be slow or may not open. Apple Silicon apps need a real arm64 Mac (Remote Mac mode).</div>
      </article>

      <article class="guide-card">
        <span class="guide-badge">${icon("globe", "icon-sm")}Optional secondary mode</span>
        <h2>Remote Mac</h2>
        <p class="guide-lead">Keep this if you already have a Mac, a Mac mini, an Apple Silicon Mac, or a Mac cloud instance. MacRunner sends apps to it over SSH and shows its screen over VNC. It also runs Apple Silicon apps that an Intel VM cannot run.</p>
        <ol class="guide-list">
          <li><strong>Turn on sharing on the Mac.</strong> Open System Settings → General → Sharing and enable <strong>Remote Login</strong> and <strong>Screen Sharing</strong>. Note the Mac's hostname or IP address and your user name.</li>
          <li><strong>Create an SSH key.</strong> In Runtime → Mac login, click Create SSH key and copy the public key line. To make a key by hand instead, run this in PowerShell:
            <pre>ssh-keygen -t ed25519 -f "$env:USERPROFILE\.ssh\macrunner_ed25519"
type "$env:USERPROFILE\.ssh\macrunner_ed25519.pub"</pre></li>
          <li><strong>Authorize the key on the Mac.</strong> In Terminal on the Mac, add the line to <code>~/.ssh/authorized_keys</code>:
            <pre>mkdir -p ~/.ssh && chmod 700 ~/.ssh
echo 'ssh-ed25519 AAAA… you@pc' &gt;&gt; ~/.ssh/authorized_keys
chmod 600 ~/.ssh/authorized_keys</pre></li>
          <li><strong>Set Runtime → Remote Mac.</strong> Enter the host, SSH port (22), user name, private key path, and VNC port (5900). Save changes, then press Test connection.</li>
          <li><strong>Install an app and launch it.</strong> The first Launch copies the app to <code>~/Applications/MacRunner</code> on the Mac. Press Connect display and enter the Mac's Screen Sharing password if macOS asks.</li>
        </ol>
        <div class="guide-note">Keep SSH and VNC on your local network or VPN. Do not expose these ports to the public internet. For remote access, use a VPN or SSH tunnel.</div>
      </article>
    </section>

    <section class="guide-section guide-two">
      <article class="prose-card">
        <h2>What runs where</h2>
        <p>A Windows PC cannot run macOS apps directly: Mac apps are Mach-O binaries that link against macOS frameworks. MacRunner does not pretend to translate them. Instead it automates a real macOS system for you.</p>
        <h3>On this PC</h3>
        <p>MacRunner reads DMG and app metadata, stores icons and originals, prepares the QEMU VM (QEMU, OpenCore, Apple recovery image, disk, and Apple OSK), generates QEMU arguments, forwards the VNC screen, and keeps the library. Everything is stored under your MacRunner data folder.</p>
        <h3>On the Mac</h3>
        <p>A small POSIX shell script mounts the original DMG with <code>hdiutil</code>, copies the app with <code>ditto</code>, removes the quarantine flag, and opens the app. ZIP and .app installs are uploaded as tar archives. The Mac's user account owns the app and its data.</p>
        <h3>Privacy and safety</h3>
        <p>MacRunner listens on <code>127.0.0.1</code> by default, accepts only local host names, and needs a random access key for each run. Non-local binding requires <code>--allow-remote</code>. SSH keys stay on this PC and are used only with <code>ssh</code> and <code>scp</code>. The VNC WebSocket bridge connects only to the Mac target configured in Runtime settings. Nothing is uploaded anywhere else.</p>
      </article>

      <article class="prose-card">
        <h2>Can my app run?</h2>
        <p><strong>Apple Silicon (arm64) apps</strong> need an arm64 Mac or an arm64 macOS environment. An Intel QEMU VM cannot run them. MacRunner shows a warning and stops Launch when it knows the CPU types do not match.</p>
        <p><strong>Intel (x86_64) apps</strong> run natively on an Intel Mac or Intel macOS VM. On an Apple Silicon Mac they need Rosetta 2. Install it once in Terminal on the Mac:</p>
        <pre class="code-block">softwareupdate --install-rosetta --agree-to-license</pre>
        <p style="margin-top:12px"><strong>Universal apps</strong> include both slices and run anywhere. MacRunner reads the CPU types from the Mach-O header, including fat binaries.</p>
        <h3>Formats</h3>
        <ul>
          <li><strong>DMG with an .app bundle</strong> is best. The original DMG is kept and installed on the Mac, preserving signatures, icons, and symbolic links.</li>
          <li><strong>ZIP with an .app bundle</strong> works for simple apps. Symbolic links may not survive extraction on Windows; the original DMG is safer for complex apps.</li>
          <li><strong>.app folders</strong> can be uploaded from this PC. Executable bits are restored from Mach-O headers during upload, but browser folder uploads cannot carry every macOS metadata detail.</li>
          <li><strong>DMGs that contain only a .pkg installer</strong> show a guided path. Use a ZIP or .app build, or copy the DMG to the Mac, run the .pkg inside macOS, then add the installed .app folder here.</li>
        </ul>
      </article>
    </section>

    <section class="guide-section guide-two">
      <article class="prose-card">
        <h2>Command line</h2>
        <p>The same installer, runtime, and library are available from a terminal. Run these from the MacRunner folder or after the Windows installer adds <code>macrunner</code> to your PATH.</p>
        <div class="cmd-row"><code>macrunner serve</code><span>Start the web app and open it in your browser.</span></div>
        <div class="cmd-row"><code>macrunner install MyApp.dmg</code><span>Install a DMG, ZIP, or .app into the library.</span></div>
        <div class="cmd-row"><code>macrunner list</code><span>List installed apps with IDs, CPU types, and sizes.</span></div>
        <div class="cmd-row"><code>macrunner launch "App Name"</code><span>Copy the app to the Mac and open it.</span></div>
        <div class="cmd-row"><code>macrunner quit "App Name"</code><span>Ask the app on the Mac to quit.</span></div>
        <div class="cmd-row"><code>macrunner remove "App Name"</code><span>Remove the app from this PC and the Mac.</span></div>
        <div class="cmd-row"><code>macrunner doctor</code><span>Check 7-Zip, OpenSSH, QEMU, VM setup, SSH, and VNC.</span></div>
        <div class="cmd-row"><code>macrunner vm setup</code><span>Download QEMU, OpenCore, and the recovery image, create the disk, and set up the OSK. Options: --macos sonoma|sequoia|tahoe, --disk-gb 80, --force.</span></div>
        <div class="cmd-row"><code>macrunner vm setup-status</code><span>Show each VM setup step and whether the VM is ready to start.</span></div>
        <div class="cmd-row"><code>macrunner vm start</code><span>Start the prepared QEMU VM (also: stop, status, logs, command). Stop asks macOS to shut down cleanly first.</span></div>
        <div class="cmd-row"><code>macrunner runtime test</code><span>Test the connection to the configured Mac or VM.</span></div>
      </article>

      <article class="prose-card faq">
        <h2>Troubleshooting</h2>
        <details>
          <summary>SSH login is rejected or times out</summary>
          <p>Check that the Mac is awake and on the same network. Enable Remote Login in System Settings → General → Sharing. Make sure the user name matches the macOS account and your public key line is in <code>~/.ssh/authorized_keys</code> with permissions <code>600</code>. For a VM, start it first and check that the SSH port matches.</p>
        </details>
        <details>
          <summary>The Mac says the SSH host key changed</summary>
          <p>This can happen after reinstalling a VM. On this PC, run <code>ssh-keygen -R 127.0.0.1</code> (or the Mac's host name), then test the connection again from MacRunner.</p>
        </details>
        <details>
          <summary>Connect display says VNC is not ready</summary>
          <p>On a Remote Mac, turn on Screen Sharing and confirm port 5900 is reachable. In Managed VM mode, make sure the VM is running and wait for QEMU to open its VNC port. If macOS asks for a Screen Sharing password, enter your Mac account password.</p>
        </details>
        <details>
          <summary>The app does not open on the Mac</summary>
          <p>MacRunner removes the quarantine flag, but Gatekeeper can still block unsigned or damaged builds. Open System Settings → Privacy & Security on the Mac and choose Open Anyway, or use a signed build. An Intel-only app on an Apple Silicon Mac also needs Rosetta 2.</p>
        </details>
        <details>
          <summary>Prepare macOS VM failed or stopped</summary>
          <p>Open Runtime and click Prepare macOS VM again. Finished downloads are reused. If 7-Zip is missing, setup downloads a checked copy automatically. If that download fails, check your Internet connection and try again. If Apple's recovery server does not answer, wait a few minutes and try again. Keep at least 6 GB free on the drive that holds your MacRunner data folder.</p>
        </details>
        <details>
          <summary>The VM starts and then closes</summary>
          <p>Open the VM log under Runtime. QEMU prints the reason. Common causes: Windows Hypervisor Platform is off (enable it in Windows Features and restart), virtualization is disabled in BIOS, a port (5905, 2222, or 4444) is in use, or a VM file is missing — run Prepare macOS VM again to restore missing files. An old CPU without AVX2 cannot run macOS Sonoma or newer well; choose a Remote Mac instead.</p>
        </details>
        <details>
          <summary>7-Zip was not found</summary>
          <p>VM setup downloads a checked copy of 7-Zip (SHA-256 checked) into the MacRunner tools folder if 7-Zip is missing. You can also install 7-Zip yourself. MacRunner looks in PATH, the default Program Files folder, and its tools folder. For a custom location, set the <code>MACRUNNER_7Z</code> environment variable to the full path of <code>7z.exe</code>, then reopen MacRunner.</p>
        </details>
      </article>
    </section>`;
}

/* ---------- Page rendering and live sync ---------- */

function parseRoute() {
  const raw = (window.location.hash || "").replace(/^#\/?/, "").split("?")[0].trim().toLowerCase();
  return ROUTES.includes(raw) ? raw : "overview";
}

function loadingHtml() {
  return `
    <div class="page-loading" aria-label="Loading MacRunner">
      <div class="skeleton-card skeleton-hero"></div>
      <div class="skeleton-grid"><div class="skeleton-card skeleton-tile"></div><div class="skeleton-card skeleton-tile"></div><div class="skeleton-card skeleton-tile"></div></div>
    </div>`;
}

function bootErrorHtml() {
  return `
    <section class="page-head compact"><div><h1>MacRunner could not load.</h1><p class="lede">${esc(state.bootError || "The local MacRunner server did not answer.")}</p></div></section>
    <div class="card empty-panel"><span class="empty-icon">${icon("alert")}</span><h3>The local service is not answering.</h3><p>Check the MacRunner console window for errors, then reload this page.</p><div class="empty-actions"><button class="btn btn-primary" type="button" data-action="reload-page">${icon("refresh")}Reload</button></div></div>`;
}

function renderRoute({ preserveFocus = false } = {}) {
  updateNav();
  updateSidebar();
  const page = document.getElementById("page");
  if (!page) return;
  if (state.bootError && !state.overview) {
    page.innerHTML = bootErrorHtml();
    return;
  }
  if (state.loading && !state.overview) {
    page.innerHTML = loadingHtml();
    return;
  }
  page.classList.remove("page");
  void page.offsetWidth;
  page.classList.add("page");
  if (state.route === "overview") {
    page.innerHTML = overviewHtml();
    state.stageSig = "";
    refreshRuntimeCard();
    syncStage(true);
    refreshOverviewChecks();
  } else if (state.route === "library") {
    page.innerHTML = libraryPageHtml();
    refreshInstallQueueDom(true);
    loadInstallQueue({ silent: true });
  } else if (state.route === "runtime") {
    page.innerHTML = runtimePageHtml();
    refreshRuntimeSetupCard(true);
    refreshPreflightDom(true);
    refreshInstallQueueDom(true);
    refreshBackupsDom(true);
    refreshDiskDom(true);
    refreshTransferDom(true);
    refreshStorageDom(true);
    refreshBundlePreviewDom(true);
    refreshRuntimeLivePanel(true);
    loadPreflight({ silent: true });
    loadInstallQueue({ silent: true });
    loadSshKey();
    loadBackups({ silent: true });
    loadDisk({ silent: true });
    loadStorage({ silent: true });
    loadBundlePreview({ silent: true });
    loadCommandPreview();
    loadVmLogs();
  } else if (state.route === "guide") {
    page.innerHTML = guidePageHtml();
  }
  bindAppIcons(page);
  if (!preserveFocus) {
    const main = document.getElementById("main");
    if (main) main.scrollTop = 0;
  }
}

function syncLive() {
  updateSidebar();
  const runtime = state.overview?.runtime;
  if (state.route === "overview") {
    refreshRuntimeCard();
    syncStage(false);
    refreshOverviewPreflightSummary();
    refreshOverviewChecks();
    syncAppCards(document.getElementById("overview-apps") || document);
  } else if (state.route === "library") {
    refreshInstallQueueDom();
    syncAppCards(document.getElementById("library-grid-wrap") || document);
    const count = document.getElementById("library-count");
    if (count) {
      const total = state.overview?.apps?.length || 0;
      const shown = filteredLibraryApps().length;
      count.textContent = total ? `${shown} of ${total} app${total === 1 ? "" : "s"}` : "No apps yet";
    }
  } else if (state.route === "runtime") {
    refreshRuntimeSetupCard(false);
    refreshPreflightDom();
    refreshInstallQueueDom();
    refreshRuntimeLivePanel(false);
    refreshBackupsDom();
    refreshDiskDom();
    refreshTransferDom();
    refreshStorageDom();
    refreshBundlePreviewDom();
    refreshDoctorDom();
    if (runtime?.mode === "qemu" && runtime.vm?.running) loadVmLogs();
  }
}

function renderLibraryGrid() {
  const wrap = document.getElementById("library-grid-wrap");
  if (wrap) {
    wrap.innerHTML = libraryGridHtml();
    bindAppIcons(wrap);
  }
  const count = document.getElementById("library-count");
  if (count) {
    const total = state.overview?.apps?.length || 0;
    const shown = filteredLibraryApps().length;
    count.textContent = total ? `${shown} of ${total} app${total === 1 ? "" : "s"}` : "No apps yet";
  }
  const clear = document.querySelector(".search-clear");
  if (clear) clear.hidden = !state.library.query;
}

function updateDirtyNote() {
  const note = document.getElementById("runtime-dirty-note");
  if (note) note.classList.toggle("is-visible", state.settingsDirty);
}

/* ---------- Data loading ---------- */

async function refreshOverview({ refresh = false, silent = false } = {}) {
  try {
    const data = await api(`/api/overview${refresh ? "?refresh=1" : ""}`);
    state.overview = data;
    state.bootError = null;
    state.pollFailures = 0;
    refreshOverviewPreflightSummary();
    if (state.route === "runtime") refreshRuntimeLivePanel(false);
    return data;
  } catch (error) {
    state.pollFailures += 1;
    if (!state.overview) {
      state.bootError = error.message || "Could not load MacRunner data.";
    } else if (!silent && state.pollFailures === 1) {
      showError(error, "Could not refresh MacRunner status.");
    }
    return null;
  }
}

async function refreshSettings() {
  try {
    state.settings = await api("/api/settings");
    state.formMode = state.settings.runtime.mode;
  } catch (error) {
    showError(error, "Could not load runtime settings.");
  }
}

async function loadDoctor({ refresh = false, quiet = false } = {}) {
  if (state.doctorLoading) return;
  state.doctorLoading = true;
  refreshDoctorDom();
  try {
    state.doctor = await api(`/api/doctor${refresh ? "?refresh=1" : ""}`);
  } catch (error) {
    if (!quiet) showError(error, "Could not run readiness checks.");
  } finally {
    state.doctorLoading = false;
    refreshDoctorDom();
  }
}

async function loadCommandPreview() {
  try {
    const data = await api("/api/runtime/qemu/command");
    state.qemuCommand = data.command || "";
  } catch (error) {
    state.qemuCommand = `Could not build the command: ${error.message}`;
  }
  const pre = document.getElementById("command-preview");
  if (pre) pre.textContent = state.qemuCommand || "(empty)";
}

async function loadVmLogs() {
  const pre = document.getElementById("qemu-log");
  try {
    const data = await api("/api/runtime/qemu/logs?lines=80");
    state.qemuLog = data.logs || "";
  } catch (error) {
    state.qemuLog = `Could not read the VM log: ${error.message}`;
  }
  const current = document.getElementById("qemu-log");
  if (current) current.textContent = state.qemuLog || "No VM log output yet. Start the VM and its output appears here.";
}

/* ---------- VNC display ---------- */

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

/* ---------- Runtime actions ---------- */

function showFormError(message) {
  const node = document.getElementById("runtime-form-error");
  if (!node) {
    toast(message, "error");
    return;
  }
  node.hidden = false;
  node.innerHTML = `${icon("alert")}<span></span>`;
  node.querySelector("span").textContent = message;
}

function clearFormError() {
  const node = document.getElementById("runtime-form-error");
  if (node) node.hidden = true;
}

function syncRuntimeFormButtons() {
  const saveBtn = document.getElementById("save-settings-btn");
  if (saveBtn) {
    const busy = isBusy("save-settings");
    saveBtn.disabled = busy;
    saveBtn.innerHTML = busy ? `<span class="spinner"></span>Saving…` : `${icon("check")}Save changes`;
  }
  const testBtn = document.getElementById("test-runtime-btn");
  if (testBtn) {
    const busy = isBusy("test-runtime");
    testBtn.disabled = busy;
    testBtn.innerHTML = busy ? `<span class="spinner"></span>Testing…` : `${icon("plug")}Test connection`;
  }
  updateDirtyNote();
}

function collectRuntimeForm() {
  const val = (id) => {
    const node = document.getElementById(id);
    return node ? String(node.value ?? "") : "";
  };
  const mode = document.querySelector('input[name="runtime-mode"]:checked')?.value || state.formMode || "qemu";
  return {
    clear_osk: Boolean(document.getElementById("f-clear-osk")?.checked),
    clear_proxy_password: Boolean(document.getElementById("f-clear-proxy-password")?.checked),
    runtime: {
      mode,
      auto_start_vm: Boolean(document.getElementById("f-auto-start-vm")?.checked),
      auto_connect_display: Boolean(document.getElementById("f-auto-connect-display")?.checked),
      stop_vm_on_exit: Boolean(document.getElementById("f-stop-vm-on-exit")?.checked),
      start_at_sign_in: Boolean(document.getElementById("f-start-at-sign-in")?.checked),
      ssh: {
        host: val("f-remote-host").trim(),
        port: val("f-remote-port"),
        user: val("f-ssh-user").trim(),
        key_path: val("f-ssh-key").trim(),
      },
      remote_vnc: {
        host: val("f-vnc-host").trim(),
        port: val("f-vnc-port"),
      },
      qemu: {
        qemu_dir: val("f-qemu-dir").trim(),
        accelerator: val("f-accelerator"),
        disk_image: val("f-disk").trim(),
        disk_format: val("f-disk-format"),
        opencore_image: val("f-opencore").trim(),
        ovmf_code: val("f-ovmf-code").trim(),
        ovmf_vars: val("f-ovmf-vars").trim(),
        installer_image: val("f-installer").trim(),
        osk: val("f-osk").trim(),
        memory_mb: val("f-memory"),
        cpu_cores: val("f-cores"),
        cpu_model: val("f-cpu-model").trim(),
        vnc_port: val("f-qemu-vnc-port"),
        ssh_port: val("f-qemu-ssh-port"),
        qmp_port: val("f-qmp-port"),
        extra_args: val("f-extra-args").trim(),
        backup_keep: val("f-backup-keep"),
        backup_max_gb: val("f-backup-max-gb"),
      },
    },
    network: {
      proxy_url: val("f-proxy-url").trim(),
      proxy_username: val("f-proxy-username").trim(),
      proxy_password: val("f-proxy-password"),
      no_proxy: val("f-no-proxy").trim(),
    },
  };
}

async function saveRuntimeSettings({ silent = false, rerender = false } = {}) {
  const form = document.getElementById("runtime-form");
  if (!form) return true;
  clearFormError();
  setBusy("save-settings", true);
  syncRuntimeFormButtons();
  let saved = false;
  const previousAutoConnect = Boolean(state.settings?.runtime?.auto_connect_display);
  try {
    const data = await api("/api/settings", { method: "PUT", json: collectRuntimeForm() });
    state.settings = data;
    state.settingsDirty = false;
    state.formMode = data.runtime.mode;
    if (!previousAutoConnect && data.runtime?.auto_connect_display) state.autoConnectDone = false;
    saved = true;
    await refreshOverview({ refresh: true, silent: true });
    loadVmSetup({ silent: true });
    if (rerender && state.route === "runtime") {
      renderRoute({ preserveFocus: true });
    }
    refreshRuntimeCard();
    refreshRuntimeLivePanel(true);
    refreshDiskDom(true);
    refreshTransferDom(true);
    refreshStorageDom(true);
    syncStage(false);
    if (!silent) toast("Runtime settings saved.", "success");
    loadCommandPreview();
    if (!silent) loadDoctor({ quiet: true });
  } catch (error) {
    showFormError(error.message || "The settings could not be saved.");
    toast(error.message || "The settings could not be saved.", "error");
  } finally {
    setBusy("save-settings", false);
    syncRuntimeFormButtons();
    if (saved && silent && state.route === "runtime") refreshRuntimeLivePanel(true);
  }
  return saved;
}

async function handleRuntimeSubmit(event) {
  event.preventDefault();
  await saveRuntimeSettings({ silent: false, rerender: true });
}

function handleRuntimeModeChange(event) {
  if (!event.target?.matches?.('input[name="runtime-mode"]')) return;
  state.formMode = event.target.value;
  document.querySelectorAll("[data-mode-panel]").forEach((panel) => {
    panel.hidden = panel.dataset.modePanel !== state.formMode;
  });
  const firstBoot = document.getElementById("first-boot-host");
  if (firstBoot) firstBoot.hidden = state.formMode !== "qemu";
  state.settingsDirty = true;
  updateDirtyNote();
  clearFormError();
}

async function testRuntime() {
  if (isBusy("test-runtime")) return;
  setBusy("test-runtime", true);
  refreshRuntimeCard();
  refreshRuntimeLivePanel(true);
  syncStage(false);
  syncRuntimeFormButtons();
  try {
    if (state.route === "runtime" && document.getElementById("runtime-form")) {
      const saved = await saveRuntimeSettings({ silent: true, rerender: true });
      if (!saved) return;
    }
    const data = await api("/api/runtime/test", { method: "POST" });
    if (state.overview) state.overview.runtime = data.runtime;
    if (data.ok) {
      const mac = data.runtime.macos || {};
      toast(`Connected to macOS ${mac.version || ""} (${mac.arch || "Mac"}) on ${mac.hostname || "the Mac"}.`, "success");
    } else {
      toast(data.runtime.reason || "The Mac did not answer.", "warn", 7000);
    }
    await refreshOverview({ silent: true });
    loadDoctor({ refresh: true, quiet: true });
  } catch (error) {
    showError(error, "The connection test failed.");
  } finally {
    setBusy("test-runtime", false);
    refreshRuntimeCard();
    refreshRuntimeLivePanel(true);
    syncStage(false);
    syncRuntimeFormButtons();
    if (state.route === "runtime") loadVmLogs();
  }
}

async function startVm() {
  if (isBusy("start-vm")) return;
  setBusy("start-vm", true);
  refreshRuntimeCard();
  refreshRuntimeLivePanel(true);
  syncStage(false);
  try {
    const data = await api("/api/runtime/qemu/start", { method: "POST" });
    if (data.already_running) toast("The macOS VM is already running.", "info");
    else toast("Starting the macOS VM. Wait for macOS to boot, then connect the display.", "success", 6500);
    await refreshOverview({ silent: true });
    if (state.route === "runtime") {
      loadVmLogs();
      loadDoctor({ refresh: true, quiet: true });
    }
    if (state.settings?.runtime?.auto_connect_display && state.overview?.runtime?.vm?.running) {
      state.autoConnectDone = false;
      await maybeAutoConnectDisplay();
    }
  } catch (error) {
    showError(error, "QEMU could not start.");
  } finally {
    setBusy("start-vm", false);
    refreshRuntimeCard();
    refreshRuntimeLivePanel(true);
    syncStage(false);
    syncRuntimeFormButtons();
  }
}

async function stopVm() {
  if (isBusy("stop-vm")) return;
  setBusy("stop-vm", true);
  refreshRuntimeCard();
  refreshRuntimeLivePanel(true);
  syncStage(false);
  toast("Requesting a clean macOS shutdown. MacRunner forces the VM to stop if macOS does not exit in time.", "info", 5000);
  try {
    const data = await api("/api/runtime/qemu/stop", { method: "POST" });
    if (!data.was_running) toast("The macOS VM was not running.", "info");
    else if (data.forced) toast("macOS did not shut down in time. MacRunner forced the VM to stop.", "warn", 7000);
    else if (data.shutdown === "exited") toast("The macOS VM exited before the shutdown request was delivered.", "info", 6000);
    else toast("The macOS VM shut down cleanly.", "success");
    if (state.vnc.status !== "idle") await disconnectVNC({ silent: true });
    await refreshOverview({ silent: true });
    if (state.settings?.runtime?.auto_connect_display) state.autoConnectDone = false;
    if (state.route === "runtime") {
      loadVmLogs();
      loadDoctor({ refresh: true, quiet: true });
    }
  } catch (error) {
    showError(error, "QEMU could not stop.");
  } finally {
    setBusy("stop-vm", false);
    refreshRuntimeCard();
    refreshRuntimeLivePanel(true);
    syncStage(false);
    syncRuntimeFormButtons();
  }
}

/* ---------- Modal framework ---------- */

function canCloseModal() {
  if (!state.modal) return true;
  const dismissible = state.modal.dismissible;
  return typeof dismissible === "function" ? Boolean(dismissible()) : dismissible !== false;
}

function modalShell({ title, subtitle = "", body = "", footer = "", size = "", closable = true }) {
  return `
    <div class="modal-backdrop" data-modal-backdrop>
      <section class="modal ${size}" role="dialog" aria-modal="true" aria-labelledby="modal-title" tabindex="-1">
        <div class="modal-head">
          <div class="modal-head-text">
            <h2 id="modal-title">${title}</h2>
            ${subtitle ? `<p>${subtitle}</p>` : ""}
          </div>
          ${closable ? `<button class="btn btn-icon modal-close" type="button" data-action="close-modal" aria-label="Close dialog">${icon("x")}</button>` : ""}
        </div>
        <div class="modal-body" id="modal-body">${body}</div>
        ${footer ? `<div class="modal-foot" id="modal-foot">${footer}</div>` : ""}
      </section>
    </div>`;
}

function focusModal() {
  const root = document.getElementById("modal-root");
  const modal = root?.querySelector(".modal");
  if (!modal) return;
  const target = modal.querySelector("[autofocus], input:not([type='hidden']):not([disabled]), select:not([disabled]), textarea:not([disabled]), button:not([disabled]), a[href]");
  if (target) target.focus({ preventScroll: true });
  else modal.focus({ preventScroll: true });
}

function openModal(html, { type = "generic", dismissible = true, onClose = null, appId = null } = {}) {
  const root = document.getElementById("modal-root");
  if (!root) return;
  if (state.modal) {
    const old = state.modal;
    state.modal = null;
    if (old.onClose) {
      try { old.onClose(); } catch { /* ignore */ }
    }
  }
  state.lastFocus = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  root.innerHTML = html;
  document.body.classList.add("modal-open");
  state.modal = { type, dismissible, onClose, appId };
  requestAnimationFrame(() => requestAnimationFrame(focusModal));
}

function closeModal({ force = false } = {}) {
  if (!state.modal) return;
  if (!force && !canCloseModal()) return;
  const current = state.modal;
  state.modal = null;
  const root = document.getElementById("modal-root");
  if (root) root.innerHTML = "";
  document.body.classList.remove("modal-open");
  if (current.onClose) {
    try { current.onClose(); } catch { /* ignore */ }
  }
  if (state.lastFocus && document.contains(state.lastFocus)) {
    state.lastFocus.focus({ preventScroll: true });
  }
  state.lastFocus = null;
}

function trapModalFocus(event) {
  if (event.key !== "Tab" || !state.modal) return;
  const modal = document.querySelector("#modal-root .modal");
  if (!modal) return;
  const focusable = Array.from(modal.querySelectorAll("a[href], button:not([disabled]), input:not([disabled]):not([type='hidden']), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex='-1'])"))
    .filter((node) => node.offsetParent !== null || node === document.activeElement);
  if (!focusable.length) {
    event.preventDefault();
    modal.focus();
    return;
  }
  const first = focusable[0];
  const last = focusable[focusable.length - 1];
  if (event.shiftKey && (document.activeElement === first || !modal.contains(document.activeElement))) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && (document.activeElement === last || !modal.contains(document.activeElement))) {
    event.preventDefault();
    first.focus();
  }
}

/* ---------- Password dialog for VNC ---------- */

function askPassword() {
  return new Promise((resolve) => {
    state.passwordResolve = resolve;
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
          const pending = state.passwordResolve;
          state.passwordResolve = null;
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
  const pending = state.passwordResolve;
  state.passwordResolve = null;
  closeModal({ force: true });
  if (pending) pending(value);
}

/* ---------- App actions and dialogs ---------- */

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
  return `<button class="btn btn-ghost" type="button" data-action="close-modal">Hide</button>`;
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

async function launchApp(appId) {
  const app = findApp(appId);
  if (!app || isBusy(`launch:${appId}`) || isBusy(`quit:${appId}`)) return;
  if (state.modal?.type === "detail" && state.modal.appId === appId) closeModal({ force: true });
  const token = `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  state.launch = { token, appId, appName: app.name, job: null, error: "" };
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
    let job = started.job;
    const jobId = job?.id;
    if (!jobId) throw new Error("MacRunner did not start the launch job.");
    if (isActive()) {
      state.launch.job = job;
      updateLaunchModal();
    }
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
        updateLaunchModal();
      }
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
    let message = `Launched ${app.name}.`;
    if (result.started_vm && result.installed_now) {
      message = `Started the macOS VM, copied ${app.name} to the Mac, and launched it.`;
    } else if (result.started_vm) {
      message = `Started the macOS VM and launched ${app.name}.`;
    } else if (result.installed_now) {
      message = `Copied ${app.name} to the Mac and launched it.`;
    }
    toast(message, "success", 5000);
    if (result.compatibility?.level === "warn" && result.compatibility.message) toast(result.compatibility.message, "warn", 6000);
    await refreshOverview({ silent: true });
    syncLive();
    window.setTimeout(async () => {
      await refreshOverview({ silent: true });
      syncLive();
    }, 1800);
  } catch (error) {
    if (isActive()) {
      state.launch.error = error.message || "The app could not be launched.";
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

/* ---------- Install queue and upload ---------- */

let installRenderTimer = null;
let dragDepth = 0;

function newId() {
  if (globalThis.crypto?.randomUUID) return globalThis.crypto.randomUUID();
  return `job-${Date.now()}-${Math.random().toString(16).slice(2)}`;
}

function makeFileJob(file) {
  const job = {
    id: newId(), kind: "file", name: file.name, file, size: file.size, uploaded: 0, progress: 0,
    status: "pending", statusText: "Waiting…", error: "", app: null, warnings: [],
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
    id: newId(), kind: "folder", name: root, rootName: root, entries: normalized, size: totalBytes, totalBytes,
    uploaded: 0, progress: 0, status: "pending", statusText: "Waiting…", error: "", app: null, warnings: [],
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
      <p class="install-hint">DMG files with an .app bundle install with the best fidelity. ZIP archives and .app folders also work. You can drop several files at once; they install one after another.</p>
      ${installLogsHtml()}`;
  }
  return `<div class="job-list">${jobs.map(jobRowHtml).join("")}</div>${installLogsHtml()}`;
}

function installModalFooter() {
  const jobs = state.install.jobs;
  if (state.install.running) {
    const canCancel = state.install.cancellable && !state.install.cancelRequested;
    const cancelButton = canCancel
      ? `<button class="btn btn-ghost" type="button" data-action="cancel-install">${icon("x")}Cancel upload</button>`
      : state.install.cancelRequested ? `<button class="btn btn-ghost" type="button" disabled><span class="spinner"></span>Canceling…</button>` : "";
    return `<span class="install-hint" style="margin-right:auto;text-align:left">${state.install.cancellable ? "You can cancel the upload. Finished chunks are kept on this PC until the upload ends." : "MacRunner is reading and storing the app on this PC. This usually takes a few seconds."}</span>${cancelButton}<button class="btn btn-primary" type="button" disabled><span class="spinner"></span>Installing…</button>`;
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
      <li><strong>Use a ZIP or .app build</strong if the app maker offers one. Drop it in this window instead.</li>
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
  const sizeText = job.kind === "folder" ? `${fmtBytes(job.size)} · ${job.entries.length} files` : fmtBytes(job.size);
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
    return `
      <div class="job-row is-error">
        <div class="job-top"><span class="job-status-icon">${icon("x")}</span><span class="job-name">${esc(job.name)}</span><span class="job-size">${esc(sizeText)}</span></div>
        <div class="job-error">${esc(job.error || "The app could not be installed.")}</div>
        ${pkgGuideHtml(job)}
        ${job.logId ? `<div class="job-log-link"><a class="btn btn-ghost btn-sm" href="/api/install/logs/${encodeURIComponent(job.logId)}/export" download>${icon("download")}Export install log</a></div>` : ""}
      </div>`;
  }
  if (job.status === "canceled") {
    return `
      <div class="job-row is-canceled">
        <div class="job-top"><span class="job-status-icon">${icon("x")}</span><span class="job-name">${esc(job.name)}</span><span class="job-size">${esc(sizeText)}</span></div>
        <div class="job-status">${esc(job.statusText || "Upload canceled")}</div>
      </div>`;
  }
  const analyzing = job.status === "analyzing";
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

function openInstallModal() {
  if (state.install.running) return;
  state.install = { jobs: [], running: false, cancelRequested: false, activeXhr: null, currentSessionId: null, cancellable: false };
  openModal(installModalHtml(), { type: "install", dismissible: () => !state.install.running });
  loadInstallLogs();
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
  renderInstallModal();
  try {
    const result = await api("/api/install/pkg-guide", { method: "POST", json: { session_id: sessionId } });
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
    renderInstallModal();
  }
}

/* ---------- Bring an installed app back from the Mac ---------- */

function resetMacApps(returnToInstall = false) {
  state.macApps = { loading: false, loaded: false, apps: [], query: "", selected: "", busy: false, listError: "", returnError: "", returnLogId: "", returnToInstall, truncated: false, succeeded: false };
}

function openMacAppPicker({ returnToInstall = false } = {}) {
  if (state.install.running) {
    toast("Wait for the current install to finish, then get the app from the Mac.", "warn");
    return;
  }
  resetMacApps(returnToInstall);
  openModal(macAppPickerHtml(), {
    type: "mac-apps",
    dismissible: () => !state.macApps.busy,
    onClose: handleMacAppPickerClose,
  });
  loadMacApps();
}

function handleMacAppPickerClose() {
  const m = state.macApps;
  const backToInstall = Boolean(m.returnToInstall) && !m.busy && !m.succeeded;
  m.returnToInstall = false;
  m.busy = false;
  if (!backToInstall) return;
  window.setTimeout(() => {
    if (state.modal || state.install.running) return;
    openModal(installModalHtml(), { type: "install", dismissible: () => !state.install.running });
    loadInstallLogs();
  }, 0);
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
    m.returnToInstall = false;
    closeModal({ force: true });
    toast(`${name} was added to your library.`, "success", 6000);
    for (const warning of data?.warnings || []) toast(warning, "warn", 8000);
    await refreshOverview({ refresh: true, silent: true });
    refreshAppsAfterInstall();
    if (state.route === "runtime") refreshRuntimeLivePanel(true);
    loadDoctor({ refresh: true, quiet: true });
    loadInstallLogs();
  } catch (error) {
    if (state.macApps !== m) return;
    m.busy = false;
    m.returnError = error.message || "MacRunner could not bring the app back from the Mac.";
    m.returnLogId = error.logId || error.data?.log_id || "";
    if (state.modal?.type === "mac-apps") renderMacAppPicker();
    toast(m.returnError, "error", 7000);
  }
}

function uploadError(message, code = "upload_failed", status = 0, uploaded = null) {
  const error = new Error(message);
  error.code = code;
  error.status = status;
  if (uploaded !== null) error.uploaded = uploaded;
  return error;
}

function sendUploadChunk(sessionId, relativePath, file, offset, end, total, onLoaded, cancellable) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    const params = new URLSearchParams();
    if (relativePath) params.set("path", relativePath);
    params.set("offset", String(offset));
    params.set("total", String(total));
    xhr.open("PUT", `/api/install/upload/${sessionId}?${params.toString()}`, true);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    if (total > 0) xhr.setRequestHeader("Content-Range", `bytes ${offset}-${end - 1}/${total}`);
    if (cancellable) state.install.activeXhr = xhr;
    const clearActive = () => {
      if (state.install.activeXhr === xhr) state.install.activeXhr = null;
    };
    xhr.upload.onprogress = (event) => {
      if (event.lengthComputable) onLoaded(event.loaded);
    };
    xhr.onload = () => {
      clearActive();
      let data = null;
      try { data = JSON.parse(xhr.responseText); } catch { data = null; }
      if (xhr.status >= 200 && xhr.status < 300) {
        onLoaded(Math.max(0, end - offset));
        resolve(data || {});
      } else {
        reject(uploadError(
          data?.error?.message || `Upload failed (HTTP ${xhr.status}).`,
          data?.error?.code || "upload_failed",
          xhr.status,
          typeof data?.uploaded === "number" ? data.uploaded : data?.error?.uploaded,
        ));
      }
    };
    xhr.onerror = () => {
      clearActive();
      reject(uploadError("The upload connection dropped. Trying to resume…", "network"));
    };
    xhr.onabort = () => {
      clearActive();
      reject(uploadError("The upload was canceled.", "upload_canceled"));
    };
    xhr.send(total === 0 ? new Blob([]) : file.slice(offset, end));
  });
}

async function uploadResumable(sessionId, relativePath, file, { fileKey, total = file.size, chunkSize = 2 * 1024 * 1024, cancellable = false, onProgress = () => {} } = {}) {
  const size = Math.max(0, Number(total) || 0);
  const chunkBytes = Math.max(64 * 1024, Number(chunkSize) || 2 * 1024 * 1024);
  let offset = 0;
  let attempts = 0;
  if (size === 0) {
    await sendUploadChunk(sessionId, relativePath, file, 0, 0, 0, () => {}, cancellable);
    onProgress(0);
    return { ok: true, uploaded: 0, complete: true };
  }
  while (offset < size) {
    if (cancellable && state.install.cancelRequested) throw uploadError("The upload was canceled.", "upload_canceled");
    const end = Math.min(size, offset + chunkBytes);
    try {
      const result = await sendUploadChunk(sessionId, relativePath, file, offset, end, size, (loaded) => onProgress(offset + loaded), cancellable);
      const next = Number(result?.uploaded);
      offset = Number.isFinite(next) ? Math.max(offset, Math.min(size, next)) : end;
      attempts = 0;
      onProgress(offset);
      if (result?.complete) offset = size;
    } catch (error) {
      if (error.code === "upload_canceled") throw error;
      const resumable = ["network", "upload_offset_mismatch", "upload_incomplete"].includes(error.code);
      if (!resumable) throw error;
      attempts += 1;
      if (attempts > 5) {
        throw uploadError("The upload could not be resumed. Check that MacRunner is still running, then try again.", "upload_resume_failed");
      }
      await sleep(Math.min(4000, 400 * attempts));
      if (cancellable && state.install.cancelRequested) throw uploadError("The upload was canceled.", "upload_canceled");
      try {
        const query = relativePath ? `?path=${encodeURIComponent(relativePath)}` : "";
        const data = await api(`/api/install/upload/${sessionId}${query}`);
        const info = data.files?.[fileKey];
        if (info?.complete) {
          offset = size;
          onProgress(size);
          break;
        }
        const serverOffset = Number(info?.uploaded);
        if (Number.isFinite(serverOffset) && serverOffset >= 0 && serverOffset <= size) offset = serverOffset;
        onProgress(offset);
      } catch (statusError) {
        if (statusError.code === "upload_not_found") throw statusError;
      }
    }
  }
  return { ok: true, uploaded: offset, complete: true };
}

async function runInstallJob(job) {
  if (job.error) return;
  job.status = "uploading";
  job.statusText = "Preparing upload…";
  job.progress = 0;
  job.error = "";
  job.errorCode = "";
  job.logId = job.logId || "";
  state.install.cancelRequested = false;
  state.install.cancellable = true;
  renderInstallModal();
  try {
    if (job.kind === "file") {
      const begin = await api("/api/install/begin", { method: "POST", json: { kind: "file", filename: job.name } });
      job.sessionId = begin.session_id;
      state.install.currentSessionId = begin.session_id;
      await uploadResumable(begin.session_id, null, job.file, {
        fileKey: begin.filename,
        total: job.size,
        chunkSize: begin.chunk_size,
        cancellable: true,
        onProgress: (loaded) => {
          job.uploaded = loaded;
          job.progress = job.size ? (loaded / job.size) * 0.96 : 0.5;
          const pct = job.size ? Math.round((loaded / job.size) * 100) : 100;
          job.statusText = `Uploading ${fmtBytes(loaded)} of ${fmtBytes(job.size)} · ${pct}%`;
          scheduleInstallModalUpdate();
        },
      });
    } else {
      const begin = await api("/api/install/begin", { method: "POST", json: { kind: "folder", filename: job.rootName } });
      job.sessionId = begin.session_id;
      state.install.currentSessionId = begin.session_id;
      job.uploaded = 0;
      for (let index = 0; index < job.entries.length; index += 1) {
        if (state.install.cancelRequested) throw uploadError("The upload was canceled.", "upload_canceled");
        const entry = job.entries[index];
        job.statusText = `Uploading file ${index + 1} of ${job.entries.length} · ${fmtBytes(job.uploaded)} of ${fmtBytes(job.totalBytes)}`;
        scheduleInstallModalUpdate();
        const base = job.uploaded;
        await uploadResumable(begin.session_id, entry.path, entry.file, {
          fileKey: entry.path,
          total: entry.file.size,
          chunkSize: begin.chunk_size,
          cancellable: true,
          onProgress: (loaded) => {
            const overall = base + loaded;
            job.uploaded = overall;
            job.progress = job.totalBytes ? Math.min(0.96, (overall / job.totalBytes) * 0.96) : 0.5;
            job.statusText = `Uploading file ${index + 1} of ${job.entries.length} · ${fmtBytes(overall)} of ${fmtBytes(job.totalBytes)}`;
            scheduleInstallModalUpdate();
          },
        });
        job.uploaded = base + entry.file.size;
      }
    }
    state.install.cancellable = false;
    state.install.currentSessionId = null;
    job.status = "analyzing";
    job.progress = 0.97;
    job.statusText = "Reading the app and adding it to the library…";
    renderInstallModal();
    const started = await api("/api/install/commit", { method: "POST", json: { session_id: job.sessionId, background: true } });
    let info = started.job;
    const jobId = info?.id;
    if (!jobId) throw uploadError("MacRunner did not start the install job.", "install_failed");
    let pollFailures = 0;
    while (info && info.status === "running") {
      await sleep(250);
      try {
        const data = await api(`/api/install/jobs/${encodeURIComponent(jobId)}`);
        info = data.job;
        pollFailures = 0;
      } catch (error) {
        pollFailures += 1;
        if (pollFailures >= 4 || error.status === 404) throw error;
        continue;
      }
      job.progress = 0.97 + Math.max(0, Math.min(0.029, (Number(info.progress) || 0) * 0.029));
      job.statusText = info.message || (info.phase === "installing" ? "Installing the app…" : "Reading the app…");
      scheduleInstallModalUpdate();
    }
    if (!info || info.status !== "done") {
      const failure = info?.error;
      const error = uploadError(failure?.message || "The app could not be installed.", failure?.code || "install_failed");
      error.data = failure?.data || null;
      error.logId = info?.log_id || failure?.log_id || "";
      throw error;
    }
    job.status = "done";
    job.progress = 1;
    job.statusText = "Installed";
    job.app = info.app;
    job.warnings = info.warnings || [];
    job.logId = info.log_id || info.logId || "";
    job.sessionId = null;
    await refreshOverview({ silent: true });
    loadDoctor({ quiet: true });
  } catch (error) {
    if (state.install.cancelRequested || error.code === "upload_canceled") {
      job.canceled = true;
      job.status = "canceled";
      job.statusText = "Upload canceled";
      job.error = "";
      job.progress = 0;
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
      if (job.errorCode === "pkg_only_dmg") {
        job.guide = { ...(error.data || {}) };
        if (!job.guide.session_id && job.sessionId) job.guide.session_id = job.sessionId;
        job.sessionId = job.guide.session_id || job.sessionId || null;
      } else if (job.sessionId) {
        try { await api(`/api/install/upload/${job.sessionId}`, { method: "DELETE" }); } catch { /* ignore cleanup error */ }
        job.sessionId = null;
      }
    }
  } finally {
    state.install.cancellable = false;
    state.install.activeXhr = null;
    state.install.currentSessionId = null;
  }
}

async function cancelInstallUpload() {
  if (!state.install.running || !state.install.cancellable) return;
  state.install.cancelRequested = true;
  const xhr = state.install.activeXhr;
  if (xhr) {
    try { xhr.abort(); } catch { /* ignore */ }
  }
  const sessionId = state.install.currentSessionId;
  if (sessionId) {
    try { await api(`/api/install/upload/${sessionId}`, { method: "DELETE" }); } catch { /* ignore cleanup error */ }
  }
  renderInstallModal();
  toast("Canceling the upload…", "info", 3000);
}

function refreshAppsAfterInstall() {
  updateSidebar();
  if (state.route === "library") {
    renderLibraryGrid();
    return;
  }
  if (state.route === "overview") {
    if (state.vnc.status === "idle") {
      renderRoute({ preserveFocus: true });
    } else {
      const container = document.getElementById("overview-apps");
      if (container) {
        const apps = overviewApps().slice(0, 6);
        container.innerHTML = apps.length ? apps.map(appCardHtml).join("") : emptyLibraryPanel();
        bindAppIcons(container);
      }
      refreshRuntimeCard();
    }
  }
}

async function startInstallJobs(jobs) {
  const list = (jobs || []).filter(Boolean);
  if (!list.length) return;
  if (state.install.running) {
    toast("Another install is still running. Wait for it to finish, then try again.", "warn");
    return;
  }
  if (state.modal?.type !== "install") {
    state.install = { jobs: [], running: false, cancelRequested: false, activeXhr: null, currentSessionId: null, cancellable: false };
    openModal(installModalHtml(), { type: "install", dismissible: () => !state.install.running });
  }
  state.install.jobs = list;
  state.install.running = true;
  renderInstallModal();
  for (const job of state.install.jobs) {
    state.install.cancelRequested = false;
    await runInstallJob(job);
    if (state.install.cancelRequested) {
      for (const rest of state.install.jobs) {
        if (rest.status === "pending") {
          rest.status = "canceled";
          rest.statusText = "Canceled";
        }
      }
      renderInstallModal();
      break;
    }
    renderInstallModal();
  }
  state.install.running = false;
  renderInstallModal();
  loadInstallLogs();
  await refreshOverview({ silent: true });
  refreshAppsAfterInstall();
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

/* ---------- Global events ---------- */

async function copyCommandPreview() {
  if (!state.qemuCommand) await loadCommandPreview();
  const text = state.qemuCommand || "";
  if (!text) {
    toast("There is no command to copy yet.", "warn");
    return;
  }
  const ok = await copyText(text);
  toast(ok ? "QEMU command copied. The OSK stays hidden." : "Copy failed. Select the command text and copy it manually.", ok ? "success" : "warn", 3000);
}

function syncDiagnosticsButtons() {
  document.querySelectorAll('[data-action="copy-diagnostics"]').forEach((button) => {
    const busy = isBusy("diagnostics");
    button.disabled = busy;
    button.innerHTML = busy ? `<span class="spinner"></span>Copying…` : `${icon("file")}Copy diagnostics`;
  });
}

async function copyDiagnostics() {
  if (isBusy("diagnostics")) return;
  setBusy("diagnostics", true);
  syncDiagnosticsButtons();
  try {
    const data = await api("/api/diagnostics");
    const text = JSON.stringify(data, null, 2);
    const ok = await copyText(text);
    toast(ok ? "Diagnostics copied. The Apple OSK and private keys are hidden." : "Copy failed. Open /api/diagnostics in a browser tab and copy the text.", ok ? "success" : "warn", 6000);
  } catch (error) {
    showError(error, "MacRunner could not build the diagnostics report.");
  } finally {
    setBusy("diagnostics", false);
    syncDiagnosticsButtons();
  }
}

async function handleDocumentClick(event) {
  const actionEl = event.target.closest?.("[data-action]");
  if (!actionEl) {
    if (event.target.matches?.("[data-modal-backdrop]")) closeModal();
    return;
  }
  const action = actionEl.dataset.action;
  const appId = actionEl.dataset.appId;
  const backupId = actionEl.dataset.backupId;
  if (clipboard.handleAction(action, actionEl)) return;
  switch (action) {
    case "install":
      openInstallModal();
      break;
    case "browse-files":
      document.getElementById("file-input")?.click();
      break;
    case "browse-folder":
      document.getElementById("folder-input")?.click();
      break;
    case "close-modal":
      closeModal();
      break;
    case "connect-vnc":
      connectVNC();
      break;
    case "disconnect-vnc":
      disconnectVNC();
      break;
    case "fullscreen-vnc":
      toggleVncFullscreen();
      break;
    case "start-vm":
      startVm();
      break;
    case "stop-vm":
      stopVm();
      break;
    case "open-vm-setup":
      openVmSetupModal();
      break;
    case "start-vm-setup":
      startVmSetupFromForm();
      break;
    case "import-vm-files":
      importVmFiles();
      break;
    case "cancel-vm-setup":
      cancelVmSetup();
      break;
    case "start-vm-from-setup":
      startVmFromSetupModal();
      break;
    case "connect-from-setup":
      connectDisplayFromSetup();
      break;
    case "connect-display":
      connectDisplayFromGuide();
      break;
    case "copy-first-boot":
      copyFirstBootCommand(actionEl.dataset.commandId);
      break;
    case "test-runtime":
      testRuntime();
      break;
    case "refresh-doctor":
      loadDoctor({ refresh: true });
      break;
    case "copy-command":
      copyCommandPreview();
      break;
    case "copy-diagnostics":
      copyDiagnostics();
      break;
    case "run-preflight":
      runPreflight();
      break;
    case "recheck-preflight-failed":
      recheckFailedApps();
      break;
    case "recheck-overview-failed":
      recheckFailedFromOverview();
      break;
    case "open-overview-preflight-report":
      event.preventDefault();
      openOverviewPreflightReport();
      break;
    case "copy-preflight-report":
      copyPreflightReport();
      break;
    case "copy-preflight-history":
      copyPreflightHistory(Number(actionEl.dataset.index));
      break;
    case "open-preflight-allapps":
      openPreflightAllAppsHistory(Number(actionEl.dataset.index));
      break;
    case "refresh-bundle-preview":
      loadBundlePreview();
      break;
    case "open-support-folder":
      openSupportFolder();
      break;
    case "queue-install":
      queueInstallApp(appId);
      break;
    case "refresh-queue":
      loadInstallQueue();
      break;
    case "remove-queue-item":
      removeQueueItem(actionEl.dataset.itemId);
      break;
    case "create-ssh-key":
      createSshKey();
      break;
    case "copy-ssh-key":
      copySshKey();
      break;
    case "create-backup":
      createBackup();
      break;
    case "refresh-backups":
      loadBackups();
      break;
    case "restore-backup":
      openRestoreBackupDialog(backupId);
      break;
    case "confirm-restore-backup":
      restoreBackup(backupId);
      break;
    case "delete-backup":
      openDeleteBackupDialog(backupId);
      break;
    case "confirm-delete-backup":
      deleteBackup(backupId);
      break;
    case "cancel-backup":
      cancelBackupOperation();
      break;
    case "cancel-install":
      cancelInstallUpload();
      break;
    case "pkg-send-to-mac":
      sendPkgToMac(actionEl.dataset.jobId);
      break;
    case "pkg-open-display":
      closeModal({ force: true });
      connectVNC();
      toast("Run the .pkg in the display, then use Get app from Mac to add the app to your library.", "info", 7000);
      break;
    case "open-mac-app-picker":
      openMacAppPicker({ returnToInstall: actionEl.dataset.returnInstall === "true" });
      break;
    case "refresh-mac-apps":
      loadMacApps({ force: true });
      break;
    case "return-mac-app":
      returnMacApp();
      break;
    case "refresh-disk":
      loadDisk();
      break;
    case "check-disk":
      diskCheck();
      break;
    case "compact-disk":
      openCompactDiskDialog();
      break;
    case "confirm-compact-disk":
      compactDisk();
      break;
    case "resize-disk":
      resizeDisk();
      break;
    case "pick-transfer-file":
      document.getElementById("transfer-file-input")?.click();
      break;
    case "receive-file":
      receiveFile();
      break;
    case "refresh-storage":
      loadStorage();
      break;
    case "clean-storage":
      openCleanStorageDialog();
      break;
    case "confirm-clean-storage":
      cleanStorage();
      break;
    case "refresh-log":
      loadVmLogs();
      break;
    case "launch":
      launchApp(appId);
      break;
    case "quit":
      quitApp(appId);
      break;
    case "detail":
      openAppDetail(appId);
      break;
    case "remove":
      openRemoveDialog(appId);
      break;
    case "confirm-remove":
      confirmRemoveApp(appId);
      break;
    case "launch-from-job":
      if (!state.install.running) {
        closeModal({ force: true });
        launchApp(appId);
      }
      break;
    case "clear-search": {
      state.library.query = "";
      const input = document.getElementById("library-search");
      if (input) {
        input.value = "";
        input.focus();
      }
      renderLibraryGrid();
      break;
    }
    case "reload-page":
      window.location.reload();
      break;
    default:
      break;
  }
}

function handleDocumentInput(event) {
  const target = event.target;
  if (!target || !target.id) return;
  if (clipboard.handleInput(target)) return;
  if (target.id === "library-search") {
    state.library.query = target.value;
    renderLibraryGrid();
  } else if (target.id === "mac-app-search") {
    state.macApps.query = target.value;
    if (state.macApps.selected && !macAppFiltered().some((item) => item.path === state.macApps.selected)) {
      state.macApps.selected = "";
    }
    const list = document.getElementById("mac-app-list");
    if (list) list.innerHTML = macAppListHtml();
    const foot = document.getElementById("modal-foot");
    if (foot) foot.innerHTML = macAppPickerFooterHtml();
  } else if (target.id === "setup-import-path") {
    state.vmSetupImportPath = target.value;
  } else if (target.closest?.("#runtime-form")) {
    state.settingsDirty = true;
    updateDirtyNote();
    clearFormError();
  }
}

function handleDocumentChange(event) {
  const target = event.target;
  if (!target) return;
  if (clipboard.handleChange(target)) return;
  if (target.id === "preflight-app") {
    state.preflight.appId = target.value || "";
    refreshPreflightDom(true);
    document.getElementById("preflight-app")?.focus();
    return;
  }
  if (target.id === "library-sort") {
    state.library.sort = target.value;
    renderLibraryGrid();
    return;
  }
  if (target.name === "mac-app-choice") {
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
    return;
  }
  if (target.matches?.('input[name="runtime-mode"]')) {
    handleRuntimeModeChange(event);
    return;
  }
  if (target.name === "setup-macos") {
    ensureVmSetupForm().macos_version = target.value;
    state.vmSetupError = "";
    document.querySelectorAll(".setup-version").forEach((label) => {
      const radio = label.querySelector('input[name="setup-macos"]');
      label.classList.toggle("is-selected", Boolean(radio?.checked));
    });
    const included = document.querySelector(".setup-included li:nth-child(3)");
    if (included) included.innerHTML = `${icon("check")}Apple recovery image for ${esc(labelForMacosVersion(target.value) || "macOS")}`;
    return;
  }
  if (target.id === "setup-disk-gb") {
    ensureVmSetupForm().disk_gb = Number(target.value) || 80;
    return;
  }
  if (target.id === "setup-force") {
    ensureVmSetupForm().force = Boolean(target.checked);
    return;
  }
  if (target.id === "file-input") {
    handleFileInputChange(event);
    return;
  }
  if (target.id === "folder-input") {
    handleFolderInputChange(event);
    return;
  }
  if (target.id === "transfer-file-input") {
    handleTransferFileInput(event);
    return;
  }
  if (target.matches?.("input[data-storage-id]")) {
    if (state.storageSelected === null) state.storageSelected = new Set(storageSafeIds());
    const id = target.dataset.storageId;
    if (target.checked) state.storageSelected.add(id);
    else state.storageSelected.delete(id);
    syncStorageSelectionUi();
    return;
  }
  if (target.closest?.("#runtime-form")) {
    state.settingsDirty = true;
    updateDirtyNote();
    clearFormError();
  }
}

function handleDocumentSubmit(event) {
  if (event.target?.id === "runtime-form") {
    handleRuntimeSubmit(event);
  } else if (event.target?.id === "password-form") {
    submitPasswordForm(event);
  }
}

function handleDocumentKeydown(event) {
  if (clipboard.handleKeydown(event)) return;
  if (event.key === "Escape") {
    if (state.modal) {
      event.preventDefault();
      closeModal();
    }
    return;
  }
  if (event.key === "Tab") trapModalFocus(event);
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

function bindGlobalEvents() {
  document.addEventListener("click", handleDocumentClick);
  document.addEventListener("input", handleDocumentInput);
  document.addEventListener("change", handleDocumentChange);
  document.addEventListener("submit", handleDocumentSubmit);
  document.addEventListener("keydown", handleDocumentKeydown);
  window.addEventListener("dragenter", handleDragEnter);
  window.addEventListener("dragover", handleDragOver);
  window.addEventListener("dragleave", handleDragLeave);
  window.addEventListener("drop", handleDrop);
  window.addEventListener("hashchange", handleHashChange);
  window.addEventListener("beforeunload", (event) => {
    if (state.install.running) {
      event.preventDefault();
      event.returnValue = "";
    }
  });
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) poll();
  });
  window.addEventListener("pagehide", () => {
    if (state.vnc.rfb) cleanupVNC();
  });
}

function handleHashChange() {
  const next = parseRoute();
  if (state.modal) closeModal();
  if (state.route === "overview" && next !== "overview" && state.vnc.status !== "idle") {
    cleanupVNC();
  }
  if (next === "runtime") {
    state.formMode = state.settings?.runtime?.mode || "qemu";
    state.settingsDirty = false;
  }
  state.route = next;
  renderRoute();
  window.scrollTo({ top: 0, behavior: "auto" });
  if (state.route === "overview") {
    syncStage(true);
    void refreshOverview({ silent: true });
  }
  if (state.route === "runtime") loadVmLogs();
}

/* ---------- Polling and boot ---------- */

async function pollQueue() {
  if (document.hidden) return;
  if (state.route === "runtime" || state.route === "library" || state.installQueue.active) {
    await loadInstallQueue({ silent: true });
  }
  if (state.route === "runtime" && state.installQueue.active) {
    await loadPreflight({ silent: true });
  }
}

let pollInFlight = false;

async function poll() {
  if (document.hidden || pollInFlight) return;
  pollInFlight = true;
  try {
    if (setupIsActive(state.vmSetup)) loadVmSetup({ silent: true });
    const data = await refreshOverview({ silent: true });
    if (data) {
      if (state.route === "runtime") await loadSshKey({ force: false });
      syncLive();
      await maybeAutoConnectDisplay();
    }
  } finally {
    pollInFlight = false;
  }
}

async function boot() {
  state.route = parseRoute();
  if (!window.location.hash) {
    window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}#/overview`);
  }
  updateNav();
  renderRoute();
  bindGlobalEvents();
  await Promise.all([refreshSettings(), refreshOverview({ refresh: true })]);
  await loadVmSetup({ silent: true });
  state.loading = false;
  renderRoute();
  await loadInstallQueue({ silent: true });
  await maybeAutoConnectDisplay();
  window.setInterval(poll, 6000);
  window.setInterval(pollQueue, 1200);
  window.setTimeout(() => loadDoctor({ quiet: true }), 200);
}

boot();

