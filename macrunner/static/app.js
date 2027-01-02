import { createAppActionsController } from "./app-actions.js";
import { createClipboardController } from "./clipboard.js";
import { createDisplayController } from "./display.js";
import { createInstallFlowController, freshInstallState } from "./install-flow.js";
import { createJobHistoryController } from "./job-history.js";
import { createMacPickerController } from "./mac-picker.js";
import { createReadinessController } from "./readiness.js";
import { createRuntimeController } from "./runtime.js";
import { createStorageController } from "./storage.js";
import { createVmMaintenanceController } from "./vm-maintenance.js";
import { createVmSetupController } from "./vm-setup.js";
import { createUploadTransport } from "./upload.js";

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
  pause: '<path d="M8 5v14M16 5v14"/>',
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
  access: null,
  scopedView: false,
  scopedWorkspace: { apps: [], installJobs: [], launchJobs: [], loaded: false, loading: false, error: "" },
  overview: null,
  settings: null,
  doctor: null,
  doctorLoading: false,
  loading: true,
  bootError: null,
  vnc: { status: "idle", rfb: null },
  autoConnectDone: false,
  library: { query: "", sort: "recent" },
  settingsDirty: false,
  formMode: "qemu",
  busy: new Set(),
  qemuCommand: null,
  qemuLog: null,
  install: freshInstallState(),
  installLogs: [],
  bundlePreview: { data: null, loading: false, error: "", folder: "" },
  installQueue: { items: [], active: false, paused: false, loading: false, loaded: false, error: "" },
  jobHistory: { install: [], launch: [], loading: false, loaded: false, error: "" },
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
  transfer: { busy: false, phase: "", mode: "", progress: 0, text: "", error: "", result: "", folder: "MacRunner", remotePath: "", sessionId: "", fileName: "" },
  storage: null,
  storageLoading: false,
  storageBusy: false,
  storageUploadBusy: "",
  storageCancelBusy: "",
  storageCleanSkipped: null,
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

const readiness = createReadinessController({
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
});

const storage = createStorageController({
  state,
  api,
  esc,
  icon,
  fmtBytes,
  fmtDateTime,
  toast,
  showError,
  modalShell,
  openModal,
  closeModal,
  cancelUploadJob: (sessionId) => cancelUploadJob(sessionId),
  cancelAllJobs: () => api("/api/install/jobs/cancel-all", { method: "POST", json: {} }),
  resumeUpload: (session) => resumeUploadSession(session),
});

const {
  cancelActiveUpload,
  cancelAllInstallJobs,
  cleanStorage,
  handleChange: handleStorageChange,
  loadStorage,
  openCancelAllDialog,
  openCancelUploadDialog,
  openCleanStorageDialog,
  refreshStorageDom,
  removeActiveUpload,
  resumeActiveUpload,
} = storage;

const {
  clearFormError,
  copyFirstBootCommand,
  copySshKey,
  createSshKey,
  handleRuntimeModeChange,
  handleRuntimeSubmit,
  loadSshKey,
  refreshDoctorDom,
  refreshRuntimeLivePanel,
  runtimePageHtml,
  startVm,
  stopVm,
  syncFirstBootPanel,
  testRuntime,
} = createRuntimeController({
  state,
  api,
  esc,
  icon,
  isBusy,
  setBusy,
  toast,
  showError,
  copyText,
  backupOpBusy,
  disconnectVNC: (...args) => display.disconnectVNC(...args),
  doctorSummaryHtml,
  renderCheckRow,
  runtimeCardInner,
  runtimeCardSignature,
  syncDiagnosticsButtons,
  syncDoctorButtons,
  syncStage: (...args) => display.syncStage(...args),
  updateDirtyNote,
  refreshOverview,
  refreshOverviewChecks,
  refreshRuntimeCard,
  refreshDiskDom: (...args) => refreshDiskDom(...args),
  refreshTransferDom,
  refreshStorageDom,
  refreshBackupsDom: (...args) => refreshBackupsDom(...args),
  renderRoute,
  loadCommandPreview,
  loadDoctor,
  loadVmLogs,
  loadVmSetup: (...args) => loadVmSetup(...args),
  maybeAutoConnectDisplay: (...args) => maybeAutoConnectDisplay(...args),
});

const display = createDisplayController({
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
});

const {
  stageCardHtml,
  syncStage,
  cleanupVNC,
  connectVNC,
  disconnectVNC,
  toggleVncFullscreen,
  submitPasswordForm,
} = display;

const {
  setupIsActive,
  loadVmSetup,
  openVmSetupModal,
  startVmSetupFromForm,
  importVmFiles,
  cancelVmSetup,
  startVmFromSetupModal,
  connectDisplayFromSetup,
  connectDisplayFromGuide,
  maybeAutoConnectDisplay,
  refreshRuntimeSetupCard,
  handleVmSetupInput,
  handleVmSetupChange,
} = createVmSetupController({
  state,
  api,
  esc,
  icon,
  titleCase,
  fmtBytes,
  isBusy,
  setBusy,
  toast,
  showError,
  sleep,
  modalShell,
  openModal,
  closeModal,
  backupOpBusy,
  refreshSettings,
  refreshOverview,
  loadDoctor,
  loadCommandPreview,
  renderRoute,
  syncLive,
  refreshRuntimeCard,
  refreshRuntimeLivePanel,
  syncStage,
  updateSidebar,
  startVm,
  connectVNC,
});

const {
  refreshBackupsDom,
  loadBackups,
  createBackup,
  openRestoreBackupDialog,
  restoreBackup,
  cancelBackupOperation,
  openDeleteBackupDialog,
  deleteBackup,
  refreshDiskDom,
  loadDisk,
  diskCheck,
  openCompactDiskDialog,
  compactDisk,
  resizeDisk,
} = createVmMaintenanceController({
  state,
  api,
  esc,
  icon,
  fmtBytes,
  fmtDateTime,
  isBusy,
  setBusy,
  toast,
  showError,
  modalShell,
  openModal,
  closeModal,
  replaceCardHtml,
  setupIsActive,
  backupOperationActive,
  backupOperationKey,
  refreshOverview,
  loadDoctor,
  loadVmLogs,
  refreshRuntimeSetupCard,
  refreshRuntimeCard,
  refreshRuntimeLivePanel,
  syncFirstBootPanel,
  syncStage,
});

const { uploadError, uploadResumable } = createUploadTransport({ api, sleep });

const {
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
} = createInstallFlowController({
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
  refreshAppsAfterInstall: refreshAppsAfterLibraryChange,
  loadDoctor,
  uploadError,
  uploadResumable,
  onUploadOwnerChange: () => {
    refreshStorageDom();
    loadStorage({ silent: true, inPlace: true });
  },
  onUploadProgress: () => refreshStorageDom(),
});

const {
  confirmClearJobHistory,
  loadJobHistory,
  openClearJobHistoryDialog,
  refreshJobHistoryDom,
} = createJobHistoryController({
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
});

const {
  handleChange: handleMacAppChange,
  handleInput: handleMacAppInput,
  loadMacApps,
  openMacAppPicker,
  returnMacApp,
} = createMacPickerController({
  state,
  api,
  esc,
  icon,
  fmtDate,
  toast,
  modalShell,
  openModal,
  closeModal,
  isInstallRunning: () => Boolean(state.install?.running),
  refreshOverview,
  refreshLibraryAfterReturn: refreshAppsAfterLibraryChange,
  refreshRuntimeLivePanel,
  loadDoctor,
});

const {
  cancelLaunch,
  confirmRemoveApp,
  launchApp,
  openAppDetail,
  openRemoveDialog,
  quitApp,
  resumeActiveLaunch,
} = createAppActionsController({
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
  readiness.updateSidebarBadge();
}

function updateNav() {
  document.querySelectorAll("[data-route-link]").forEach((link) => {
    if (state.scopedView) link.hidden = link.dataset.routeLink !== "workspace";
    else link.hidden = link.dataset.routeLink === "workspace";
    if (link.dataset.routeLink === state.route) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
}

function updateScopedChrome() {
  document.body.classList.toggle("scoped-access", state.scopedView);
  const mini = document.getElementById("runtime-mini");
  if (mini) mini.hidden = Boolean(state.scopedView);
  const brand = document.querySelector(".brand");
  if (brand) brand.setAttribute("href", state.scopedView ? "#/workspace" : "#/overview");
  const version = document.getElementById("sidebar-version");
  if (version && state.scopedView) {
    version.textContent = `Scope: ${state.access?.scope || ""} · ${state.access?.role || "scoped"}`;
  }
}

/* ---------- Runtime summary ---------- */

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

let transferAbortController = null;

async function cancelUploadJob(sessionId) {
  if (!sessionId) return { handled: false };
  if (
    state.transfer.busy &&
    state.transfer.sessionId === sessionId &&
    state.transfer.phase !== "send" &&
    transferAbortController
  ) {
    transferAbortController.abort();
    return { handled: true };
  }
  if (cancelInstallJob(sessionId)) {
    return { handled: true };
  }
  return { handled: false };
}

async function handleTransferFileInput(event) {
  const input = event.target;
  const file = input.files?.[0];
  input.value = "";
  if (!file || state.transfer.busy) return;
  const folderInput = document.getElementById("transfer-send-folder");
  const folder = String(folderInput?.value ?? state.transfer.folder ?? "MacRunner").trim() || "MacRunner";
  const controller = new AbortController();
  transferAbortController = controller;
  state.transfer = { ...state.transfer, busy: true, phase: "upload", mode: "send", progress: 0, text: "Preparing upload…", error: "", result: "", folder, sessionId: "", fileName: file.name };
  refreshTransferDom(true);
  refreshStorageDom();
  let sessionId = null;
  try {
    state.transfer.text = `Uploading ${file.name}…`;
    refreshTransferDom(true);
    const begin = await api("/api/install/begin", { method: "POST", json: { kind: "file", filename: file.name } });
    sessionId = begin.session_id;
    state.transfer.sessionId = sessionId;
    refreshStorageDom();
    loadStorage({ silent: true, inPlace: true });
    await uploadResumable(sessionId, null, file, {
      fileKey: begin.filename,
      total: file.size,
      chunkSize: begin.chunk_size,
      signal: controller.signal,
      lease: true,
      onProgress: (loaded) => {
        state.transfer.progress = file.size ? Math.min(0.96, (loaded / file.size) * 0.96) : 0.5;
        state.transfer.text = `Uploading ${fmtBytes(loaded)} of ${fmtBytes(file.size)}…`;
        refreshTransferDom(true);
        refreshStorageDom();
      },
    });
    state.transfer.phase = "send";
    state.transfer.progress = 0.97;
    state.transfer.text = "Sending the file to the Mac through SSH…";
    refreshTransferDom(true);
    refreshStorageDom();
    const data = await api("/api/transfer/send", { method: "POST", json: { session_id: sessionId, folder } });
    sessionId = null;
    state.transfer.sessionId = "";
    if (data?.canceled) {
      state.transfer.progress = 0;
      state.transfer.result = `Canceled sending ${file.name}.`;
      toast("The file transfer was canceled.", "info", 4000);
    } else {
      state.transfer.progress = 1;
      state.transfer.result = `Sent ${data.filename} (${fmtBytes(data.size_bytes)}) to ${data.remote_path}.`;
      toast(state.transfer.result, "success", 6500);
    }
  } catch (error) {
    const canceled = error.code === "upload_canceled" || error.code === "transfer_canceled" || controller.signal.aborted;
    if (sessionId) {
      try { await api(`/api/install/upload/${sessionId}`, { method: "DELETE" }); } catch { /* ignore cleanup error */ }
    }
    if (canceled) {
      state.transfer.error = "";
      state.transfer.result = `Canceled sending ${file.name}.`;
      toast("The file transfer was canceled.", "info", 4000);
    } else {
      state.transfer.error = error.message || "MacRunner could not send the file to the Mac.";
      toast(state.transfer.error, "error", 7000);
    }
  } finally {
    if (transferAbortController === controller) transferAbortController = null;
    state.transfer.busy = false;
    state.transfer.phase = "";
    state.transfer.sessionId = "";
    state.transfer.fileName = "";
    refreshTransferDom(true);
    refreshStorageDom();
    await loadStorage({ silent: true, inPlace: true });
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

/* ---------- Support bundle preview and install queue ---------- */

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
  return { waiting: "Waiting", running: "Running", done: "Done", failed: "Failed", canceled: "Canceled" }[status] || titleCase(status);
}

function installQueueHtml() {
  const queue = state.installQueue || { items: [], error: "" };
  const items = Array.isArray(queue.items) ? queue.items : [];
  const paused = Boolean(queue.paused);
  const pauseBusy = isBusy("queue-pause");
  const waitingItems = items.filter((item) => (item.status || "waiting") === "waiting");
  const body = !items.length
    ? `<div class="backup-empty">${icon("install")}<div><strong>No apps in the Mac install queue.</strong><span>Open Library and click Install on Mac to add an app. One app installs at a time.</span></div></div>`
    : `<ol class="backup-list queue-list">${items.map((item, index) => {
        const status = item.status || "waiting";
        const name = item.app_name || "App";
        const removable = status !== "running";
        const busy = isBusy(`queue-remove:${item.id}`);
        const cancelBusy = isBusy(`queue-cancel:${item.id}`);
        const retryBusy = isBusy(`queue-retry:${item.id}`);
        const moveUpBusy = isBusy(`queue-move-up:${item.id}`);
        const moveDownBusy = isBusy(`queue-move-down:${item.id}`);
        const waitingIndex = status === "waiting" ? waitingItems.findIndex((entry) => entry.id === item.id) : -1;
        const cancelButton = status === "running"
          ? `<button class="btn btn-ghost btn-sm" type="button" data-action="cancel-queue-item" data-item-id="${esc(item.id)}" ${cancelBusy ? "disabled" : ""}>${cancelBusy ? `<span class="spinner"></span>Canceling…` : `${icon("x")}Cancel`}</button>`
          : "";
        const retryButton = status === "failed" || status === "canceled"
          ? `<button class="btn btn-ghost btn-sm" type="button" data-action="retry-queue-item" data-item-id="${esc(item.id)}" ${retryBusy ? "disabled" : ""}>${retryBusy ? `<span class="spinner"></span>Retrying…` : `${icon("refresh")}Retry`}</button>`
          : "";
        const moveButtons = status === "waiting"
          ? `<button class="btn btn-ghost btn-icon btn-sm" type="button" data-action="move-queue-item" data-item-id="${esc(item.id)}" data-direction="up" aria-label="Move ${esc(name)} up" title="Move up" ${waitingIndex <= 0 || moveUpBusy ? "disabled" : ""}>${moveUpBusy ? `<span class="spinner"></span>` : icon("chevron", "queue-move-up")}</button>
             <button class="btn btn-ghost btn-icon btn-sm" type="button" data-action="move-queue-item" data-item-id="${esc(item.id)}" data-direction="down" aria-label="Move ${esc(name)} down" title="Move down" ${waitingIndex < 0 || waitingIndex >= waitingItems.length - 1 || moveDownBusy ? "disabled" : ""}>${moveDownBusy ? `<span class="spinner"></span>` : icon("chevron", "queue-move-down")}</button>`
          : "";
        return `
          <li class="backup-row queue-row is-${esc(status)}" data-queue-id="${esc(item.id)}" data-queue-status="${esc(status)}">
            <span class="queue-order" aria-hidden="true">${index + 1}</span>
            <div class="backup-main queue-main">
              <strong>${esc(name)}<span class="queue-status is-${esc(status)}">${esc(queueStatusLabel(status))}</span></strong>
              <span class="queue-reason">${esc(item.reason || "")}</span>
            </div>
            <div class="backup-actions">
              ${moveButtons}
              ${cancelButton}
              ${retryButton}
              ${removable ? `<button class="btn btn-ghost btn-icon btn-sm" type="button" data-action="remove-queue-item" data-item-id="${esc(item.id)}" aria-label="Remove ${esc(item.app_name || "app")} from the queue" title="Remove from queue" ${busy ? "disabled" : ""}>${busy ? `<span class="spinner"></span>` : icon("x")}</button>` : ""}
            </div>
          </li>`;
      }).join("")}</ol>`;
  return `
    <section class="form-card backup-card" id="install-queue-card" data-queue-paused="${paused ? "true" : "false"}">
      <div class="backup-card-head">
        <div>
          <h2>Mac install queue</h2>
          <p>Apps install on the Mac one at a time. Each item shows waiting, running, canceled, done, or failed with its reason. Cancel a running install at a safe point. Retry a failed or canceled app. Move waiting apps up or down. Pause the queue to stop new installs from starting. The queue stays after MacRunner restarts.</p>
        </div>
        <div class="backup-card-actions">
          <button class="btn btn-ghost btn-sm" type="button" data-action="toggle-queue-pause" ${pauseBusy ? "disabled" : ""}>${pauseBusy ? `<span class="spinner"></span>${paused ? "Resuming…" : "Pausing…"}` : paused ? `${icon("play")}Resume queue` : `${icon("pause")}Pause queue`}</button>
          <button class="btn btn-ghost btn-icon btn-sm" type="button" data-action="refresh-queue" aria-label="Refresh the Mac install queue" title="Refresh queue">${icon("refresh")}</button>
        </div>
      </div>
      ${queue.error ? `<div class="form-error" role="alert">${icon("alert")}<span>${esc(queue.error)}</span></div>` : ""}
      ${paused ? `<div class="queue-paused-note" role="status">${icon("pause")}<span>The queue is paused. Running installs finish, but no new app starts until you resume.</span></div>` : ""}
      ${body}
      <p class="hint">MacRunner runs the Mac connection preflight before each app starts.</p>
    </section>`;
}

function refreshInstallQueueDom(force = false) {
  const hosts = document.querySelectorAll("[data-queue-host]");
  if (!hosts.length) return;
  const queue = state.installQueue;
  const sig = JSON.stringify([queue.items, queue.paused, queue.error, queue.loading && !queue.loaded]);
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
    if (!applyQueueSnapshot(data)) {
      state.installQueue.items = [];
      state.installQueue.active = false;
      state.installQueue.paused = false;
      state.installQueue.loaded = true;
      state.installQueue.error = "";
    }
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
    if (!applyQueueSnapshot(data)) {
      await loadInstallQueue({ silent: true });
    } else {
      refreshInstallQueueDom(true);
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
    if (!applyQueueSnapshot(data)) {
      await loadInstallQueue({ silent: true });
    } else {
      refreshInstallQueueDom(true);
      syncAppCards(document);
    }
    toast("Removed the app from the Mac install queue.", "info", 3000);
  } catch (error) {
    showError(error, "MacRunner could not remove the queue item.");
  } finally {
    setBusy(`queue-remove:${itemId}`, false);
    refreshInstallQueueDom(true);
  }
}

async function cancelQueueItem(itemId) {
  if (!itemId || isBusy(`queue-cancel:${itemId}`)) return;
  setBusy(`queue-cancel:${itemId}`, true);
  refreshInstallQueueDom(true);
  try {
    const data = await api(`/api/install/queue/${encodeURIComponent(itemId)}/cancel`, { method: "POST", json: {} });
    if (!applyQueueSnapshot(data)) {
      await loadInstallQueue({ silent: true });
    } else {
      refreshInstallQueueDom(true);
      syncAppCards(document);
    }
    if (data.canceled === false) {
      toast(data.message || "This Mac install queue item is not running.", "warn", 4000);
    } else {
      toast("Cancel requested. The Mac install stops at the next safe point.", "info", 4000);
    }
  } catch (error) {
    showError(error, "MacRunner could not cancel the Mac install queue item.");
  } finally {
    setBusy(`queue-cancel:${itemId}`, false);
    refreshInstallQueueDom(true);
  }
}

function applyQueueSnapshot(data) {
  if (!Array.isArray(data?.items)) return false;
  state.installQueue.items = data.items;
  state.installQueue.active = Boolean(data.active);
  state.installQueue.paused = Boolean(data.paused);
  state.installQueue.loaded = true;
  state.installQueue.error = "";
  return true;
}

async function setQueuePaused(paused) {
  if (isBusy("queue-pause")) return;
  setBusy("queue-pause", true);
  refreshInstallQueueDom(true);
  try {
    const data = await api("/api/install/queue/pause", { method: "POST", json: { paused: Boolean(paused) } });
    if (!applyQueueSnapshot(data)) await loadInstallQueue({ silent: true });
    refreshInstallQueueDom(true);
    syncAppCards(document);
    toast(
      paused ? "Mac install queue paused. Running installs will finish." : "Mac install queue resumed.",
      "info",
      3500,
    );
  } catch (error) {
    showError(error, "MacRunner could not change the Mac install queue pause state.");
    await loadInstallQueue({ silent: true });
  } finally {
    setBusy("queue-pause", false);
    refreshInstallQueueDom(true);
  }
}

async function retryQueueItem(itemId) {
  if (!itemId || isBusy(`queue-retry:${itemId}`)) return;
  const item = (state.installQueue.items || []).find((entry) => entry.id === itemId);
  setBusy(`queue-retry:${itemId}`, true);
  refreshInstallQueueDom(true);
  try {
    const data = await api(`/api/install/queue/${encodeURIComponent(itemId)}/retry`, { method: "POST", json: {} });
    if (!applyQueueSnapshot(data)) await loadInstallQueue({ silent: true });
    refreshInstallQueueDom(true);
    syncAppCards(document);
    toast(`${item?.app_name || "The app"} is back in the Mac install queue.`, "success", 4000);
  } catch (error) {
    showError(error, "MacRunner could not retry the Mac install queue item.");
    await loadInstallQueue({ silent: true });
  } finally {
    setBusy(`queue-retry:${itemId}`, false);
    refreshInstallQueueDom(true);
  }
}

async function moveQueueItem(itemId, direction) {
  const busyKey = `queue-move-${direction}:${itemId}`;
  if (!itemId || isBusy(busyKey)) return;
  const item = (state.installQueue.items || []).find((entry) => entry.id === itemId);
  setBusy(busyKey, true);
  refreshInstallQueueDom(true);
  try {
    const data = await api(`/api/install/queue/${encodeURIComponent(itemId)}/move`, {
      method: "POST",
      json: { direction },
    });
    if (!applyQueueSnapshot(data)) await loadInstallQueue({ silent: true });
    refreshInstallQueueDom(true);
    syncAppCards(document);
    if (data.moved) {
      toast(`Moved ${item?.app_name || "the app"} ${direction}.`, "info", 3000);
    }
  } catch (error) {
    showError(error, "MacRunner could not move the Mac install queue item.");
    await loadInstallQueue({ silent: true });
  } finally {
    setBusy(busyKey, false);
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
      ${stageCardHtml()}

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
      <div id="overview-preflight-summary">${readiness.overviewSummaryHtml()}</div>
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
  if (state.scopedView) return "workspace";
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
  if (state.scopedView) {
    const scopedPage = document.getElementById("page");
    if (!scopedPage) return;
    updateScopedChrome();
    scopedPage.innerHTML = scopedWorkspaceHtml();
    bindAppIcons(scopedPage);
    if (!preserveFocus) {
      const main = document.getElementById("main");
      if (main) main.scrollTop = 0;
    }
    return;
  }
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
    readiness.refreshPreflightDom(true);
    refreshInstallQueueDom(true);
    refreshBackupsDom(true);
    refreshDiskDom(true);
    refreshTransferDom(true);
    refreshStorageDom(true);
    refreshBundlePreviewDom(true);
    refreshJobHistoryDom(true);
    refreshRuntimeLivePanel(true);
    readiness.loadPreflight({ silent: true });
    loadInstallQueue({ silent: true });
    loadSshKey();
    loadBackups({ silent: true });
    loadDisk({ silent: true });
    loadStorage({ silent: true });
    loadBundlePreview({ silent: true });
    loadJobHistory();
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
    readiness.refreshOverviewSummary();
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
    readiness.refreshPreflightDom();
    refreshInstallQueueDom();
    refreshRuntimeLivePanel(false);
    refreshBackupsDom();
    refreshDiskDom();
    refreshTransferDom();
    refreshStorageDom();
    refreshBundlePreviewDom();
    refreshJobHistoryDom();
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
    readiness.refreshOverviewSummary();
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
  if (current.type === "install") clearInstallJobs();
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

/* ---------- Shared app view refresh ---------- */

function refreshAppsAfterLibraryChange() {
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
  if (state.scopedView) {
    await handleScopedAction(action, actionEl);
    return;
  }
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
      readiness.runPreflight();
      break;
    case "recheck-preflight-failed":
      readiness.recheckFailedApps();
      break;
    case "recheck-overview-failed":
      readiness.recheckFailedFromOverview();
      break;
    case "open-overview-preflight-report":
      event.preventDefault();
      readiness.openOverviewPreflightReport();
      break;
    case "copy-preflight-report":
      readiness.copyPreflightReport();
      break;
    case "copy-preflight-history":
      readiness.copyPreflightHistory(Number(actionEl.dataset.index));
      break;
    case "open-preflight-allapps":
      readiness.openPreflightAllAppsHistory(Number(actionEl.dataset.index));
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
    case "cancel-queue-item":
      cancelQueueItem(actionEl.dataset.itemId);
      break;
    case "toggle-queue-pause":
      setQueuePaused(!state.installQueue.paused);
      break;
    case "retry-queue-item":
      retryQueueItem(actionEl.dataset.itemId);
      break;
    case "move-queue-item":
      moveQueueItem(actionEl.dataset.itemId, actionEl.dataset.direction);
      break;
    case "refresh-job-history":
      loadJobHistory();
      break;
    case "clear-install-history":
      openClearJobHistoryDialog("install");
      break;
    case "clear-launch-history":
      openClearJobHistoryDialog("launch");
      break;
    case "confirm-clear-job-history":
      await confirmClearJobHistory(actionEl.dataset.jobKind);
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
    case "retry-install":
      retryInstallJob(actionEl.dataset.jobId);
      break;
    case "pkg-send-to-mac":
      sendPkgToMac(actionEl.dataset.jobId);
      break;
    case "pkg-open-display":
      closeModal({ force: true });
      connectVNC();
      toast("Run the .pkg in the display, then use Get app from Mac to add the app to your library.", "info", 7000);
      break;
    case "open-mac-app-picker": {
      const returnToInstall = actionEl.dataset.returnInstall === "true";
      const outcome = await openMacAppPicker();
      if (returnToInstall && !outcome.blocked && !outcome.busy && !outcome.succeeded) {
        window.setTimeout(() => {
          if (state.modal || state.install.running) return;
          restoreInstallModal();
        }, 0);
      }
      break;
    }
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
    case "remove-active-upload":
      removeActiveUpload(actionEl.dataset.sessionId);
      break;
    case "resume-active-upload":
      resumeActiveUpload(actionEl.dataset.sessionId);
      break;
    case "cancel-active-upload":
      openCancelUploadDialog(actionEl.dataset.sessionId);
      break;
    case "confirm-cancel-upload":
      cancelActiveUpload(actionEl.dataset.sessionId);
      break;
    case "cancel-all-install-jobs":
      openCancelAllDialog();
      break;
    case "confirm-cancel-all-uploads":
      cancelAllInstallJobs();
      break;
    case "refresh-log":
      loadVmLogs();
      break;
    case "launch":
      launchApp(appId);
      break;
    case "cancel-launch":
      cancelLaunch();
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
  if (handleVmSetupInput(target)) return;
  if (handleMacAppInput(target)) return;
  if (target.id === "library-search") {
    state.library.query = target.value;
    renderLibraryGrid();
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
  if (handleMacAppChange(target)) return;
  if (target.id === "preflight-app") {
    readiness.selectApp(target.value || "");
    document.getElementById("preflight-app")?.focus();
    return;
  }
  if (target.id === "library-sort") {
    state.library.sort = target.value;
    renderLibraryGrid();
    return;
  }
  if (target.matches?.('input[name="runtime-mode"]')) {
    handleRuntimeModeChange(event);
    return;
  }
  if (handleVmSetupChange(target)) return;
  if (handleStorageChange(target)) return;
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

function bindGlobalEvents() {
  document.addEventListener("click", handleDocumentClick);
  document.addEventListener("input", handleDocumentInput);
  document.addEventListener("change", handleDocumentChange);
  document.addEventListener("submit", handleDocumentSubmit);
  document.addEventListener("keydown", handleDocumentKeydown);
  window.addEventListener("dragenter", (event) => { if (!state.scopedView) handleDragEnter(event); });
  window.addEventListener("dragover", (event) => { if (!state.scopedView) handleDragOver(event); });
  window.addEventListener("dragleave", (event) => { if (!state.scopedView) handleDragLeave(event); });
  window.addEventListener("drop", (event) => { if (!state.scopedView) handleDrop(event); });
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
  if (state.scopedView) {
    if (state.modal) closeModal();
    state.route = "workspace";
    if (window.location.hash !== "#/workspace") {
      window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}#/workspace`);
    }
    renderRoute();
    window.scrollTo({ top: 0, behavior: "auto" });
    void loadScopedWorkspace({ silent: true });
    return;
  }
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

/* ---------- Scoped workspace ---------- */

function scopedCanWrite() {
  return state.access?.role === "operator";
}

function scopedJobTitle(kind, job) {
  if (kind === "install") return String(job.app?.name || job.name || "Install job");
  return String(job.result?.app?.name || job.app_id || "Launch job");
}

function scopedJobError(job) {
  const error = job.error;
  const message = typeof error === "string" ? error : error?.message || "";
  return String(message || job.message || "");
}

function scopedStatusLabel(kind, status) {
  if (status === "done") return kind === "install" ? "Installed" : "Launched";
  return { running: "Running", error: "Failed", canceled: "Canceled" }[status] || titleCase(status);
}

function scopedJobListHtml(kind, jobs) {
  const canWrite = scopedCanWrite();
  if (!jobs.length) return `<p class="job-history-empty">No ${kind} jobs in this scope.</p>`;
  return `<ul class="backup-list job-history-list">${jobs.map((job) => {
    const id = String(job.id || "");
    const status = String(job.status || "");
    const title = scopedJobTitle(kind, job);
    const detail = [fmtDateTime(job.finished_at || job.started_at), scopedJobError(job)].filter(Boolean).join(" · ");
    const cancelBusy = isBusy(`scoped-job:${kind}:${id}:cancel`);
    const retryBusy = isBusy(`scoped-job:${kind}:${id}:retry`);
    let actions = "";
    if (canWrite && status === "running") {
      actions += `<button class="btn btn-ghost btn-sm" type="button" data-action="scoped-${kind}-cancel" data-job-id="${esc(id)}" ${cancelBusy ? "disabled" : ""}>${cancelBusy ? `<span class="spinner"></span>Canceling…` : `${icon("x")}Cancel`}</button>`;
    }
    if (canWrite && (status === "error" || (kind === "launch" && status === "canceled"))) {
      actions += `<button class="btn btn-ghost btn-sm" type="button" data-action="scoped-${kind}-retry" data-job-id="${esc(id)}" ${retryBusy ? "disabled" : ""}>${retryBusy ? `<span class="spinner"></span>Retrying…` : `${icon("refresh")}Retry`}</button>`;
    }
    return `
      <li class="backup-row job-history-row" data-job-id="${esc(id)}" data-job-kind="${kind}" data-job-status="${esc(status)}">
        <div class="backup-main job-history-main">
          <strong>${esc(title)}</strong>
          <span>${esc(detail)}</span>
        </div>
        <span class="status-pill job-history-status ${status === "done" ? "is-ok" : status === "running" ? "is-live" : status === "error" ? "is-warn" : "is-off"}">${esc(scopedStatusLabel(kind, status))}</span>
        ${actions ? `<div class="backup-actions">${actions}</div>` : ""}
      </li>`;
  }).join("")}</ul>`;
}

function scopedWorkspaceHtml() {
  const access = state.access || {};
  const workspace = state.scopedWorkspace;
  const queue = state.installQueue || { items: [] };
  const canWrite = scopedCanWrite();
  const apps = workspace.apps || [];
  const items = queue.items || [];
  const waitingItems = items.filter((item) => (item.status || "waiting") === "waiting");
  const errorNote = workspace.error ? `<div class="form-error" role="alert">${icon("alert")}<span>${esc(workspace.error)}</span></div>` : "";
  const loadingNote = workspace.loading && !workspace.loaded ? `<p class="job-history-empty"><span class="spinner"></span>Loading your scope…</p>` : "";
  const roleLabel = access.role === "read-only" ? "Read-only workspace" : "Operator workspace";
  const note = access.readOnly
    ? `<p class="hint">Read-only key: launch, install, cancel, retry, move, and remove actions are hidden.</p>`
    : "";
  const appsHtml = apps.length
    ? `<div class="app-grid" data-scoped-apps>${apps.map((app) => {
        const launchBusy = isBusy(`scoped-launch:${app.id}`);
        const queueBusy = isBusy(`scoped-queue:${app.id}`);
        const actions = canWrite
          ? `<button class="btn btn-primary btn-sm" type="button" data-action="scoped-launch" data-app-id="${esc(app.id)}" ${launchBusy ? "disabled" : ""}>${launchBusy ? `<span class="spinner"></span>Launching…` : `${icon("play")}Launch`}</button>
             <button class="btn btn-ghost btn-sm" type="button" data-action="scoped-queue" data-app-id="${esc(app.id)}" ${queueBusy ? "disabled" : ""}>${queueBusy ? `<span class="spinner"></span>Adding…` : `${icon("install")}Queue install`}</button>`
          : "";
        return `
          <article class="app-card" data-scoped-app-id="${esc(app.id)}">
            <div class="app-card-top">
              <span class="app-open">${appIcon(app)}</span>
              <div class="app-card-title"><strong>${esc(app.name || "App")}</strong><div class="app-sub">${app.version ? `v${esc(app.version)}` : "Version not declared"}</div></div>
            </div>
            <div class="app-tags">${appMetaTags(app)}</div>
            ${actions ? `<div class="app-actions">${actions}</div>` : ""}
          </article>`;
      }).join("")}</div>`
    : `<p class="job-history-empty">No apps are in this scope.</p>`;
  const queueHtml = items.length
    ? `<ol class="backup-list queue-list">${items.map((item, index) => {
        const id = String(item.id || "");
        const status = String(item.status || "waiting");
        const name = item.app_name || "App";
        const waitingIndex = status === "waiting" ? waitingItems.findIndex((entry) => entry.id === id) : -1;
        const busyKey = (verb) => `scoped-queue:${verb}:${id}`;
        const moveButtons = canWrite && status === "waiting"
          ? `<button class="btn btn-ghost btn-icon btn-sm" type="button" data-action="scoped-queue-move" data-item-id="${esc(id)}" data-direction="up" aria-label="Move ${esc(name)} up" ${waitingIndex <= 0 || isBusy(busyKey("up")) ? "disabled" : ""}>${icon("chevron", "queue-move-up")}</button>
             <button class="btn btn-ghost btn-icon btn-sm" type="button" data-action="scoped-queue-move" data-item-id="${esc(id)}" data-direction="down" aria-label="Move ${esc(name)} down" ${waitingIndex < 0 || waitingIndex >= waitingItems.length - 1 || isBusy(busyKey("down")) ? "disabled" : ""}>${icon("chevron", "queue-move-down")}</button>`
          : "";
        const cancelButton = canWrite && status === "running"
          ? `<button class="btn btn-ghost btn-sm" type="button" data-action="scoped-queue-cancel" data-item-id="${esc(id)}" ${isBusy(busyKey("cancel")) ? "disabled" : ""}>${icon("x")}Cancel</button>` : "";
        const retryButton = canWrite && (status === "failed" || status === "canceled")
          ? `<button class="btn btn-ghost btn-sm" type="button" data-action="scoped-queue-retry" data-item-id="${esc(id)}" ${isBusy(busyKey("retry")) ? "disabled" : ""}>${icon("refresh")}Retry</button>` : "";
        const removeButton = canWrite && status !== "running"
          ? `<button class="btn btn-ghost btn-icon btn-sm" type="button" data-action="scoped-queue-remove" data-item-id="${esc(id)}" aria-label="Remove ${esc(name)} from the queue" ${isBusy(busyKey("remove")) ? "disabled" : ""}>${icon("x")}</button>` : "";
        return `
          <li class="backup-row queue-row is-${esc(status)}" data-queue-id="${esc(id)}" data-queue-status="${esc(status)}">
            <span class="queue-order" aria-hidden="true">${index + 1}</span>
            <div class="backup-main queue-main"><strong>${esc(name)}<span class="queue-status is-${esc(status)}">${esc(queueStatusLabel(status))}</span></strong><span class="queue-reason">${esc(item.reason || "")}</span></div>
            <div class="backup-actions">${moveButtons}${cancelButton}${retryButton}${removeButton}</div>
          </li>`;
      }).join("")}</ol>`
    : `<div class="backup-empty">${icon("install")}<div><strong>No queue items in this scope.</strong><span>Operators can queue an app from the list above.</span></div></div>`;
  const pauseNote = queue.paused ? `<div class="queue-paused-note" role="status">${icon("pause")}<span>The queue is paused. Running installs finish, but no new app starts until a full-access owner resumes it.</span></div>` : "";
  return `
    <section class="scoped-workspace" data-scoped-workspace data-scoped-role="${esc(access.role || "")}" data-scoped-scope="${esc(access.scope || "")}">
      <section class="page-head compact">
        <div>
          <p class="eyebrow">Scoped access · ${esc(access.scope || "")}</p>
          <h1>${esc(roleLabel)}</h1>
          <p class="lede">${canWrite ? "Launch apps and manage installs and jobs for your scope." : "View apps, queue items, and jobs for your scope."}</p>
        </div>
        <div class="page-head-actions">
          <span class="status-pill ${access.readOnly ? "is-warn" : "is-ok"}">${esc(access.role || "scoped")}</span>
          <button class="btn btn-ghost btn-sm" type="button" data-action="scoped-refresh" ${workspace.loading ? "disabled" : ""}>${icon("refresh")}Refresh</button>
        </div>
      </section>
      ${note}
      ${errorNote}
      ${loadingNote}
      <section class="form-card backup-card"><div class="backup-card-head"><div><h2>Apps in your scope</h2><p>Apps shared with this scope. Admin settings and machine panels are hidden for scoped keys.</p></div></div>${appsHtml}</section>
      <section class="form-card backup-card"><div class="backup-card-head"><div><h2>Mac install queue</h2><p>Queue items in your scope.${canWrite ? " Move waiting items, cancel a running install, retry a failed item, or remove a waiting item." : " Actions are hidden for read-only keys."}</p></div></div>${pauseNote}${queueHtml}</section>
      <section class="form-card backup-card"><div class="backup-card-head"><div><h2>Install jobs</h2><p>Install jobs in your scope.${canWrite ? " Cancel a running job or retry a failed job." : " Actions are hidden for read-only keys."}</p></div></div>${scopedJobListHtml("install", workspace.installJobs || [])}</section>
      <section class="form-card backup-card"><div class="backup-card-head"><div><h2>Launch jobs</h2><p>Launch jobs in your scope.${canWrite ? " Cancel a running launch or retry a failed launch." : " Actions are hidden for read-only keys."}</p></div></div>${scopedJobListHtml("launch", workspace.launchJobs || [])}</section>
    </section>`;
}

function renderScopedWorkspace() {
  if (!state.scopedView) return;
  const page = document.getElementById("page");
  if (!page) return;
  page.innerHTML = scopedWorkspaceHtml();
  bindAppIcons(page);
}

let scopedLoadSeq = 0;

async function loadScopedWorkspace({ silent = false } = {}) {
  const seq = ++scopedLoadSeq;
  state.scopedWorkspace.loading = true;
  if (!state.scopedWorkspace.loaded) renderScopedWorkspace();
  try {
    const [appsData, installData, launchData, queueData] = await Promise.all([
      api("/api/apps"),
      api("/api/install/jobs"),
      api("/api/launch/jobs"),
      api("/api/install/queue"),
    ]);
    if (seq !== scopedLoadSeq) return;
    state.scopedWorkspace.apps = Array.isArray(appsData?.apps) ? appsData.apps : [];
    state.scopedWorkspace.installJobs = Array.isArray(installData?.jobs) ? installData.jobs : [];
    state.scopedWorkspace.launchJobs = Array.isArray(launchData?.jobs) ? launchData.jobs : [];
    if (!applyQueueSnapshot(queueData)) {
      state.installQueue.items = [];
      state.installQueue.active = false;
      state.installQueue.paused = false;
    }
    state.scopedWorkspace.loaded = true;
    state.scopedWorkspace.error = "";
  } catch (error) {
    if (seq !== scopedLoadSeq) return;
    state.scopedWorkspace.error = error.message || "Could not load the scoped workspace.";
    if (!silent) showError(error, "Could not load the scoped workspace.");
  } finally {
    if (seq === scopedLoadSeq) {
      state.scopedWorkspace.loading = false;
      renderScopedWorkspace();
    }
  }
}

async function runScopedAction(busyKey, task, okMessage, fallback) {
  if (!scopedCanWrite() || isBusy(busyKey)) return;
  setBusy(busyKey, true);
  renderScopedWorkspace();
  try {
    const result = await task();
    if (result && result.canceled === false && result.message) toast(result.message, "warn", 4000);
    else if (okMessage) toast(okMessage, "success", 3000);
  } catch (error) {
    showError(error, fallback);
  } finally {
    setBusy(busyKey, false);
    await loadScopedWorkspace({ silent: true });
  }
}

async function handleScopedAction(action, target) {
  if (!action.startsWith("scoped-")) return;
  if (action === "scoped-refresh") {
    await loadScopedWorkspace();
    return;
  }
  if (!scopedCanWrite()) return;
  const appId = target.dataset.appId || "";
  const itemId = target.dataset.itemId || "";
  const jobId = target.dataset.jobId || "";
  if (action === "scoped-launch" && appId) {
    await runScopedAction(`scoped-launch:${appId}`, () => api(`/api/apps/${encodeURIComponent(appId)}/launch`, { method: "POST", json: { background: true } }), "Launch started.", "The app could not be launched.");
  } else if (action === "scoped-queue" && appId) {
    await runScopedAction(`scoped-queue:${appId}`, () => api("/api/install/queue", { method: "POST", json: { app_id: appId } }), "Added the app to the install queue.", "The app could not be added to the install queue.");
  } else if (action === "scoped-queue-cancel" && itemId) {
    await runScopedAction(`scoped-queue:cancel:${itemId}`, () => api(`/api/install/queue/${encodeURIComponent(itemId)}/cancel`, { method: "POST", json: {} }), "Cancel requested.", "The queue item could not be canceled.");
  } else if (action === "scoped-queue-retry" && itemId) {
    await runScopedAction(`scoped-queue:retry:${itemId}`, () => api(`/api/install/queue/${encodeURIComponent(itemId)}/retry`, { method: "POST", json: {} }), "The queue item was retried.", "The queue item could not be retried.");
  } else if (action === "scoped-queue-move" && itemId) {
    const direction = target.dataset.direction || "up";
    await runScopedAction(`scoped-queue:${direction}:${itemId}`, () => api(`/api/install/queue/${encodeURIComponent(itemId)}/move`, { method: "POST", json: { direction } }), `Moved the queue item ${direction}.`, "The queue item could not be moved.");
  } else if (action === "scoped-queue-remove" && itemId) {
    await runScopedAction(`scoped-queue:remove:${itemId}`, () => api(`/api/install/queue/${encodeURIComponent(itemId)}`, { method: "DELETE" }), "Removed the queue item.", "The queue item could not be removed.");
  } else if ((action === "scoped-install-cancel" || action === "scoped-install-retry" || action === "scoped-launch-cancel" || action === "scoped-launch-retry") && jobId) {
    const kind = action.includes("install") ? "install" : "launch";
    const verb = action.endsWith("cancel") ? "cancel" : "retry";
    const base = kind === "install" ? "/api/install/jobs" : "/api/launch/jobs";
    await runScopedAction(`scoped-job:${kind}:${jobId}:${verb}`, () => api(`${base}/${encodeURIComponent(jobId)}/${verb}`, { method: "POST", json: {} }), verb === "cancel" ? "Cancel requested." : "The job was retried.", verb === "cancel" ? "The job could not be canceled." : "The job could not be retried.");
  }
}

async function bootScoped() {
  state.scopedView = true;
  state.route = "workspace";
  state.loading = false;
  if (window.location.hash !== "#/workspace") {
    window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}#/workspace`);
  }
  updateNav();
  updateScopedChrome();
  renderRoute();
  await loadScopedWorkspace();
  window.setInterval(() => {
    if (!document.hidden) void loadScopedWorkspace({ silent: true });
  }, 3000);
}

/* ---------- Polling and boot ---------- */

async function pollQueue() {
  if (state.scopedView) return;
  if (document.hidden) return;
  await syncServerInstallJobs();
  if (state.route === "runtime" || state.route === "library" || state.installQueue.active) {
    await loadInstallQueue({ silent: true });
  }
  if (state.route === "runtime" && state.installQueue.active) {
    await readiness.loadPreflight({ silent: true });
  }
}

let pollInFlight = false;

async function poll() {
  if (state.scopedView) {
    void loadScopedWorkspace({ silent: true });
    return;
  }
  if (document.hidden || pollInFlight) return;
  pollInFlight = true;
  try {
    if (setupIsActive(state.vmSetup)) loadVmSetup({ silent: true });
    const data = await refreshOverview({ silent: true });
    if (data) {
      if (state.route === "runtime") {
        await loadSshKey({ force: false });
        await loadStorage({ silent: true, inPlace: true });
        await loadJobHistory({ silent: true });
      }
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
  let health = null;
  try {
    health = await api("/api/health");
  } catch (error) {
    state.bootError = error.message || "The local MacRunner server did not answer.";
    state.loading = false;
    renderRoute();
    return;
  }
  const healthScope = typeof health?.scope === "string" ? health.scope : "*";
  const healthRole = typeof health?.role === "string" && health.role
    ? health.role
    : (healthScope === "*" ? "owner" : "operator");
  const owner = healthRole === "owner" && healthScope === "*";
  state.access = {
    scope: healthScope,
    role: healthRole,
    readOnly: Boolean(health?.read_only) || healthRole === "read-only",
    owner,
  };
  if (!owner) {
    await bootScoped();
    return;
  }
  state.scopedView = false;
  if (window.location.hash === "#/workspace") {
    window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}#/overview`);
  }
  await Promise.all([refreshSettings(), refreshOverview({ refresh: true })]);
  await loadVmSetup({ silent: true });
  state.loading = false;
  renderRoute();
  await loadInstallQueue({ silent: true });
  await resumeActiveLaunch();
  await syncServerInstallJobs({ includeFinished: true, autoOpen: true });
  if (state.route === "runtime") await loadJobHistory({ silent: true });
  await maybeAutoConnectDisplay();
  window.setInterval(poll, 6000);
  window.setInterval(pollQueue, 1200);
  window.setTimeout(() => loadDoctor({ quiet: true }), 200);
}

boot();

