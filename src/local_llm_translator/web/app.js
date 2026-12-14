import {absolutePath, createDesktop, put, report, request} from "./api.js";
import {createDrawer} from "./components/drawer.js";
import {icon} from "./icons.js";
import {bindTabs, selectTab, tabs} from "./ui.js";
import {mountGames} from "./views/games.js";
import {mountModels, localOllama} from "./views/models.js";
import {mountAssets} from "./views/assets.js";
import {mountLibrary} from "./views/library.js";
import {mountLogs} from "./views/logs.js";

const routes = new Map([["games", ["游戏", mountGames]], ["library", ["词库", mountLibrary]], ["logs", ["实时", mountLogs]]]);
const view = document.querySelector("#view");
const nav = document.querySelector("#navigation");
const overlay = document.querySelector("#drop-overlay");
const modelButton = document.querySelector("#gateway");
const settingsButton = document.querySelector("#settings");
const themeButton = document.querySelector("#theme-toggle");
const desktop = createDesktop();
const drawer = createDrawer();
const pages = new Map();
const panels = new Map();
const store = {config: null, games: new Map(), gameEvents: new EventTarget(), modelEvents: new EventTarget(),
  preparing: 0, online: false, providerStatus: new Map()};
const context = {store, desktop, drawer, updateConfig, checkProvider, setProviderStatus};
const providerChecks = new Map();
let current;
let configUpdates = Promise.resolve();
let refreshRevision = 0;

document.querySelector("#drop-symbol").innerHTML = icon("upload", 28);
settingsButton.innerHTML = icon("settings", 18);
themeButton.innerHTML = `<span class="theme-sun">${icon("sun", 18)}</span><span class="theme-moon">${icon("moon", 18)}</span>`;
nav.innerHTML = tabs([...routes].map(([id, [label]]) => [id, label]), "games", id => `page-${id}`, "工作台");
const moveNav = bindTabs(nav, navigate);

function labelTheme() {
  const dark = document.documentElement.dataset.theme === "dark";
  themeButton.title = dark ? "切换到浅色主题" : "切换到暗色主题";
  themeButton.setAttribute("aria-label", themeButton.title);
}
themeButton.addEventListener("click", () => {
  const theme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = theme;
  try { localStorage.setItem("llgt-theme", theme); } catch {}
  labelTheme();
});
labelTheme();

function updateModel() {
  const provider = store.config?.providers[store.config.active_provider];
  const status = store.providerStatus.get(store.config?.active_provider);
  const model = document.querySelector("#gateway-model");
  model.textContent = provider?.model || (store.online ? "选择模型" : "连接中");
  const ready = store.online && provider?.model && status !== "offline";
  modelButton.querySelector(".status-dot").dataset.tone = ready ? "ok" : "warn";
  const connection = !store.online ? "网关未连接" : status === "offline" ? "模型服务未连接" :
    status === "ready" ? "模型服务已连接" : !provider?.model ? "尚未选择模型" : "模型已配置";
  const label = `${model.textContent} · ${connection} · 打开模型设置`;
  modelButton.setAttribute("aria-label", label);
  modelButton.title = label;
  store.modelEvents.dispatchEvent(new Event("change"));
}

function setProviderStatus(id, draft, status) {
  const saved = store.config.providers[id];
  if (saved?.kind !== draft.kind || saved.base_url !== draft.base_url || saved.api_key !== draft.api_key) return;
  store.providerStatus.set(id, status);
  updateModel();
}

function checkProvider(id, draft) {
  if (!localOllama(draft) || !Object.hasOwn(store.config.providers, id)) return;
  const key = `${id}|${draft.base_url}`;
  if (providerChecks.has(key)) return providerChecks.get(key);
  const probe = request(`/admin/providers/${encodeURIComponent(id)}/models`, {
    method: "POST", body: {...draft, timeout_sec: Math.min(draft.timeout_sec, 2)},
    signal: AbortSignal.timeout(3000),
  }).then(() => setProviderStatus(id, draft, "ready"), () => setProviderStatus(id, draft, "offline"))
    .finally(() => providerChecks.delete(key));
  providerChecks.set(key, probe);
  return probe;
}

function updateConfig(edit) {
  const update = configUpdates.then(async () => {
    refreshRevision += 1;
    const config = await request("/admin/config");
    edit(config);
    const previous = store.config;
    store.config = await put("/admin/config", config);
    if (JSON.stringify(previous?.providers[config.active_provider]) !== JSON.stringify(config.providers[config.active_provider])) {
      store.providerStatus.delete(config.active_provider);
      checkProvider(config.active_provider, config.providers[config.active_provider]);
    }
    refreshRevision += 1;
    updateModel();
    return store.config;
  });
  configUpdates = update.catch(() => {});
  return update;
}

function navigate(id, setHash = true) {
  if (!routes.has(id)) id = "games";
  if (setHash && location.hash !== `#${id}`) history.replaceState(null, "", `#${id}`);
  if (current === id || !store.config) return;
  pages.get(current)?.leave?.();
  for (const [pageId, page] of pages) page.root.hidden = pageId !== id;
  current = id;
  selectTab(nav, id, moveNav);
  if (!pages.has(id)) {
    const root = document.createElement("div");
    root.id = `page-${id}`;
    root.setAttribute("role", "tabpanel");
    root.setAttribute("aria-labelledby", `tab-${id}`);
    view.append(root);
    pages.set(id, {root, ...routes.get(id)[1](root, context)});
  }
  window.scrollTo(0, 0);
  pages.get(id).enter?.();
}

function openPanel(id, label, mount, trigger) {
  if (!store.config) return;
  if (!panels.has(id)) {
    const content = document.createElement("div");
    panels.set(id, {content, ...mount(content, context)});
  }
  const panel = panels.get(id);
  drawer.open({label, content: panel.content, trigger, onClose: () => panel.leave?.()});
  panel.enter?.();
}

modelButton.addEventListener("click", () => openPanel("model", "模型设置", mountModels, modelButton));
settingsButton.addEventListener("click", () => openPanel("settings", "设置与运行库", mountAssets, settingsButton));
window.addEventListener("hashchange", () => navigate(location.hash.slice(1), false));

let queuedDrop;
function handleDrop(path) {
  if (!store.config) {
    queuedDrop = path;
    return;
  }
  drawer.close({immediate: true, restore: false});
  navigate("games");
  if (path) pages.get("games").add(path);
  else pages.get("games").pasteForDrop();
}

function showDrop(active) {
  overlay.hidden = !active;
  if (active && !overlay.matches(":popover-open")) overlay.showPopover();
  else if (!active && overlay.matches(":popover-open")) overlay.hidePopover();
}
function draggedFile(event) { return event.dataTransfer?.types.includes("Files"); }
let dragDepth = 0;
window.addEventListener("dragenter", event => {
  if (!draggedFile(event)) return;
  event.preventDefault();
  dragDepth += 1;
  showDrop(true);
});
window.addEventListener("dragover", event => {
  if (!draggedFile(event)) return;
  event.preventDefault();
  event.dataTransfer.dropEffect = "copy";
  showDrop(true);
});
window.addEventListener("dragleave", () => {
  dragDepth = Math.max(0, dragDepth - 1);
  if (!dragDepth) showDrop(false);
});
window.addEventListener("drop", event => {
  if (!draggedFile(event)) return;
  event.preventDefault();
  dragDepth = 0;
  showDrop(false);
  const file = event.dataTransfer.files[0];
  const path = file?.path || file?.mozFullPath || "";
  handleDrop(absolutePath(path) ? path : "");
});
window.addEventListener("blur", () => {
  dragDepth = 0;
  showDrop(false);
});

desktop.ready.then(bridge => {
  if (!bridge) return;
  bridge.gameDropped.connect(handleDrop);
  bridge.dragActiveChanged.connect(showDrop);
  bridge.beginDrops(path => { if (path) handleDrop(path); });
});

async function refreshStatus() {
  const revision = refreshRevision;
  try {
    const health = await request("/healthz", {signal: AbortSignal.timeout(2500)});
    const config = await request("/admin/config", {signal: AbortSignal.timeout(2500)});
    if (revision === refreshRevision) store.config = config;
    store.online = health.status === "ok";
    updateModel();
    const id = store.config.active_provider;
    await checkProvider(id, store.config.providers[id]);
  } catch {
    store.online = false;
    updateModel();
  } finally {
    setTimeout(refreshStatus, 5000);
  }
}

async function connect() {
  try {
    store.config = await request("/admin/config");
  } catch (error) {
    view.querySelector("p").textContent = report(error);
    setTimeout(connect, 2000);
    return;
  }
  view.replaceChildren();
  store.online = true;
  updateModel();
  navigate(location.hash.slice(1), false);
  if (queuedDrop !== undefined) {
    handleDrop(queuedDrop);
    queuedDrop = undefined;
  }
  refreshStatus();
}

connect();
