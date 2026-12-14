import {chineseError, post, report, request} from "../api.js";
import {ringMarkup, updateRing} from "../motion.js";
import {bindActions, button, feedback, html} from "../ui.js";

const commonPacks = new Set([
  "font_noto_sc", "unity_bepinex_mono_x64", "unity_bepinex_mono_x86", "unity_xunity_mono",
  "unity_bepinex_il2cpp_x64", "unity_bepinex_il2cpp_x86", "unity_xunity_il2cpp",
]);

function packProgress(pack) {
  return pack.total_bytes ? Math.min(1, pack.downloaded_bytes / pack.total_bytes) : null;
}

function packStatus(pack, verifying) {
  if (pack.state === "downloading") {
    const progress = packProgress(pack);
    return [progress === null ? "下载中" : `下载中 ${Math.floor(progress * 100)}%`, "warn"];
  }
  if (pack.state === "extracting") return ["解压中", "warn"];
  if (verifying) return [pack.installed ? "校验中" : "准备下载", "warn"];
  return {ready: ["已就绪", "ok"], missing: ["未下载", ""], error: ["失败", "error"]}[pack.state] || ["未下载", ""];
}

export function mountAssets(root, {store, desktop, updateConfig}) {
  root.innerHTML = `<section class="drawer-section stack">
    <h3>开源运行库与字体</h3>
    <div class="asset-location">
      <p class="small path" id="managed-dir">正在读取内置目录…</p>
      ${button("打开目录", {action: "open", className: "quiet", symbol: "folder", attrs: "disabled"})}
    </div>
    <div id="legacy-assets" class="stack" hidden>
      <p class="small path" id="legacy-dir"></p>
      <div>${button("切回内置运行库", {action: "builtin", className: "quiet"})}</div>
    </div>
    <div class="actions spread asset-summary">
      <p id="asset-count" class="secondary" aria-live="polite">正在读取组件…</p>
      <button type="button" class="primary" data-action="common" hidden>${ringMarkup()}<span>一键补齐</span></button>
    </div>
    <p class="feedback" id="assets-feedback" role="status"></p>
    <ul class="asset-list" aria-label="运行库组件"></ul>
  </section>
  <section class="drawer-section stack">
    <h3>网关设置</h3>
    <form id="gateway-form" class="input-action">
      <label class="field">监听端口<input name="port" type="number" min="1" max="65535" step="1" required></label>
      ${button("保存端口", {type: "submit", className: "quiet"})}
    </form>
    <p class="small">修改端口后需重启工具。</p>
    <p class="feedback" id="port-feedback" role="status"></p>
  </section>
  <details class="drawer-section">
    <summary>高级：自定义外部资源目录</summary>
    <form id="asset-form" class="stack">
      <label class="field">外部资源目录<input name="directory" placeholder="粘贴已有运行库的目录路径"></label>
      <div class="actions">
        ${button("选择目录", {action: "pick", className: "quiet", symbol: "folder"})}
        ${button("保存目录", {type: "submit", className: "quiet"})}
      </div>
    </form>
  </details>`;

  const notice = root.querySelector("#assets-feedback");
  const portNotice = root.querySelector("#port-feedback");
  const list = root.querySelector(".asset-list");
  const rows = new Map();
  const assetForm = root.querySelector("#asset-form");
  const directory = assetForm.elements.directory;
  const gatewayForm = root.querySelector("#gateway-form");
  const commonButton = root.querySelector('[data-action="common"]');
  let status;
  let visible = false;
  let busy = false;
  let refreshPending;
  let timer;
  let requested = new Set();
  let finished = new Set();
  let bulk = false;

  function activeDownload() {
    return status?.packs.some(pack => ["downloading", "extracting"].includes(pack.state));
  }

  function commonMissing() {
    return status?.packs.filter(pack => commonPacks.has(pack.id) && !pack.installed).map(pack => pack.id) || [];
  }

  function render() {
    if (!status) return;
    root.querySelector("#managed-dir").textContent = status.managed_dir;
    root.querySelector("#legacy-assets").hidden = !status.legacy_source_dir;
    root.querySelector("#legacy-dir").textContent = `外部目录 · ${status.legacy_source_dir || ""}`;
    const missing = commonMissing();
    const ready = status.packs.filter(pack => pack.installed).length;
    root.querySelector("#asset-count").textContent = missing.length
      ? `还缺 ${missing.length} 个常用组件` : `${ready} / ${status.packs.length} 组件已就绪`;
    const locked = busy || Boolean(activeDownload());
    commonButton.hidden = !missing.length && !bulk;
    commonButton.disabled = locked;
    updateRing(commonButton, bulk ? "running" : "");
    root.querySelector('[data-action="builtin"]').disabled = locked;
    root.querySelector('[data-action="open"]').disabled = false;
    assetForm.querySelector('[type="submit"]').disabled = locked;
    gatewayForm.querySelector('[type="submit"]').disabled = busy;
    for (const pack of status.packs) {
      if (!rows.has(pack.id)) {
        const row = document.createElement("li");
        row.className = "asset-row";
        row.innerHTML = `<div class="asset-text"><strong>${html(pack.name)}</strong>
          <div class="asset-meta small"><span>${html(pack.version)} · ${pack.approx_size_mb} MB</span>
          <span class="asset-status"><span class="status-dot"></span><span></span></span></div></div>
          <button type="button" class="quiet asset-pack" data-action="pack" data-pack="${html(pack.id)}">
            ${ringMarkup()}<span></span></button>`;
        rows.set(pack.id, row);
        list.append(row);
      }
      const row = rows.get(pack.id);
      const active = requested.has(pack.id);
      const [label, tone] = packStatus(pack, active);
      const state = row.querySelector(".asset-status");
      state.dataset.tone = tone;
      state.lastElementChild.textContent = label;
      state.title = pack.error ? chineseError(pack.error, "无法准备组件，请重试下载。") : "";
      const action = row.querySelector("button");
      action.lastElementChild.textContent = pack.installed ? "校验" : "下载";
      action.setAttribute("aria-label", `${action.lastElementChild.textContent} ${pack.name}`);
      action.disabled = locked;
      const progress = pack.state === "extracting" ? 1 : packProgress(pack);
      const moving = active || ["downloading", "extracting"].includes(pack.state);
      updateRing(action, moving ? "running" : finished.has(pack.id) ? "done" : "", progress);
    }
  }

  function schedule() {
    clearTimeout(timer);
    if (visible) timer = setTimeout(refresh, busy || activeDownload() || store.preparing ? 500 : 2200);
  }

  function refresh() {
    if (refreshPending) return refreshPending;
    refreshPending = request("/admin/assets/status", {signal: AbortSignal.timeout(4000)}).then(result => {
      status = result;
      render();
    }).catch(error => {
      if (!busy) feedback(notice, report(error), "error");
    }).finally(() => {
      refreshPending = null;
      schedule();
    });
    return refreshPending;
  }

  async function run(progress, task, success, config = {}) {
    if (busy) return;
    const target = config.notice || notice;
    requested = new Set(config.packs);
    bulk = config.bulk || false;
    busy = true;
    feedback(target, progress);
    render();
    schedule();
    try {
      await task();
      if (requested.size) {
        finished = new Set(requested);
        setTimeout(() => { finished.clear(); render(); }, 700);
      }
      feedback(target, success, "ok");
    } catch (error) {
      feedback(target, report(error), "error");
    } finally {
      if (refreshPending) await refreshPending;
      requested.clear();
      busy = bulk = false;
      await refresh();
      render();
      if (config.reassess) store.gameEvents.dispatchEvent(new Event("assetschange"));
    }
  }

  function download(packs, verify = false, batch = false) {
    if (!packs.length) return;
    return run(verify ? "正在校验组件…" : "正在下载组件…", async () => {
      status = await post("/admin/assets/download", {packs});
    }, verify ? "组件校验完成。" : "组件下载完成。", {packs, bulk: batch, reassess: true});
  }

  bindActions(root, {
    common: () => download(commonMissing(), false, true),
    pack: target => download([target.dataset.pack], status.packs.find(item => item.id === target.dataset.pack).installed),
    builtin: () => run("正在切换运行库目录…", async () => {
      status = await post("/admin/assets/use-builtin");
      store.config.unity_assets.unity_asset_source_dir = null;
      directory.value = "";
    }, "已切回内置运行库。", {reassess: true}),
    open: async () => {
      try { await desktop.openFolder(status.managed_dir); }
      catch (error) { feedback(notice, report(error), "error"); }
    },
    pick: async () => {
      if (!await desktop.ready) return directory.focus();
      try {
        const path = await desktop.pickFolder();
        if (path) directory.value = path;
      } catch (error) {
        directory.focus();
        feedback(notice, report(error), "error");
      }
    },
  });
  assetForm.addEventListener("submit", event => {
    event.preventDefault();
    run("正在保存目录设置…", () => updateConfig(config => {
      config.unity_assets.unity_asset_source_dir = directory.value.trim() || null;
    }), "运行库目录已保存。", {reassess: true});
  });
  gatewayForm.addEventListener("submit", event => {
    event.preventDefault();
    const port = gatewayForm.elements.port.valueAsNumber;
    run("正在保存端口…", () => updateConfig(config => {
      config.server.port = port;
    }), "端口已保存，重启工具后生效。", {notice: portNotice});
  });
  return {
    enter() {
      visible = true;
      if (!busy) {
        gatewayForm.elements.port.value = store.config.server.port;
        directory.value = store.config.unity_assets.unity_asset_source_dir || "";
      }
      refresh();
    },
    leave() { visible = false; clearTimeout(timer); },
  };
}
