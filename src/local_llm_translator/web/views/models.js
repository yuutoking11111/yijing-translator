import {chineseError, post, providerNames, report, RequestError} from "../api.js";
import {icon} from "../icons.js";
import {createInkSwitch, ringMarkup, updateRing} from "../motion.js";
import {bindActions, bindTabs, button, feedback, html, options, selectTab, tabs} from "../ui.js";

const modes = [["ollama", "本地 Ollama"], ["openai_local", "OpenAI 本地"], ["openai_cloud", "云端 API"]];
const urls = {
  ollama: "http://127.0.0.1:11434", openai_local: "http://127.0.0.1:1234/v1", openai_cloud: "https://api.openai.com/v1",
};
const promptModes = {auto: "自动识别", json_batch: "JSON 批量", plain_text: "纯文本直译"};
const latency = ms => `${Math.round(ms)} ms`;

export function localOllama(draft) {
  if (draft?.kind !== "ollama") return false;
  try {
    const url = new URL(draft.base_url);
    return url.protocol === "http:" && ["localhost", "127.0.0.1"].includes(url.hostname)
      && url.pathname === "/" && !url.search && !url.hash;
  } catch { return false; }
}

export function mountModels(root, {store, updateConfig, checkProvider, setProviderStatus}) {
  let kind = store.config.providers[store.config.active_provider].kind;
  const providerIds = new Map([[kind, store.config.active_provider]]);
  const drafts = new Map();
  const discovered = new Map();
  const notes = new Map();
  let selectedId;
  let busy = false;

  root.innerHTML = `<section class="drawer-section stack">
    <div class="connection-banner">
      <div class="connection-status"><span class="status-dot"></span><strong></strong></div>
      <p class="small connection-address"></p>
      ${button("启动本地 Ollama", {action: "start", className: "primary", symbol: "play", attrs: "hidden"})}
    </div>
    ${tabs(modes, kind, "provider-panel", "模型服务类型")}
    <div id="provider-panel" role="tabpanel"></div>
  </section>`;
  const panel = root.querySelector("#provider-panel");
  const moveTabs = bindTabs(root, switchKind);

  function forKind() {
    return Object.entries(store.config.providers).filter(([, config]) => config.kind === kind).map(([id]) => id);
  }

  function providerId() {
    const ids = forKind();
    if (ids.includes(providerIds.get(kind))) return providerIds.get(kind);
    if (ids.includes(kind)) return kind;
    if (ids.length) return ids[0];
    let id = kind;
    let suffix = 1;
    while (Object.hasOwn(store.config.providers, id)) id = `${kind}-${++suffix}`;
    return id;
  }

  function draftFor(id) {
    return drafts.get(id) || store.config.providers[id] || {
      kind, base_url: urls[kind], model: "", api_key: "", headers: {}, use_json_schema: true,
      prompt_mode: "auto", temperature: 0.1, timeout_sec: 30, max_concurrency: 1, keep_alive: "15m", num_gpu: null,
    };
  }

  function showStatus() {
    const active = store.config.active_provider;
    const provider = store.config.providers[active];
    const state = store.providerStatus.get(active);
    const status = !store.online ? "网关未连接" : state === "offline" ? "服务未连接" :
      state === "ready" ? "服务已连接" : "网关已就绪";
    root.querySelector(".connection-status strong").textContent = `${providerNames[provider.kind]} · ${status}`;
    root.querySelector(".connection-status .status-dot").dataset.tone = store.online && state !== "offline" ? "ok" : "warn";
    root.querySelector(".connection-address").textContent = `网关 ${location.host}`;
    const draft = draftFor(selectedId);
    const saved = store.config.providers[selectedId];
    const offline = store.providerStatus.get(selectedId) === "offline" && draft.base_url === saved?.base_url;
    root.querySelector('[data-action="start"]').hidden = !(localOllama(draft) && (offline || notes.get(selectedId)?.canStart));
  }

  function render() {
    selectedId = providerId();
    const draft = draftFor(selectedId);
    const known = forKind();
    panel.setAttribute("aria-labelledby", `tab-${kind}`);
    selectTab(root, kind, moveTabs);
    panel.innerHTML = `<form id="provider-form" class="stack model-form">
      <fieldset class="bare stack">
        ${known.length > 1 ? `<label class="field">服务配置<select id="provider-id">${options(Object.fromEntries(known.map(id => [id, id])), selectedId)}</select></label>` : ""}
        <div class="field"><label for="model-name">模型名称</label><div class="input-action">
          <input id="model-name" name="model" list="model-list" value="${html(draft.model)}" placeholder="输入或选择模型名称" autocomplete="off">
          <datalist id="model-list"></datalist>
          ${button("刷新", {action: "discover", className: "quiet", symbol: "refresh"})}
        </div></div>
        <label class="field">服务地址 (Base URL)<input name="base_url" type="url" value="${html(draft.base_url)}" required></label>
        ${kind !== "ollama" ? `<div class="field"><label for="api-key">API Key</label>
          <div class="input-action"><input id="api-key" name="api_key" type="password" autocomplete="off" spellcheck="false" value="${html(draft.api_key)}">
          ${button("", {action: "key", className: "icon-button", symbol: "eye", attrs: 'aria-label="显示 API Key" title="显示 API Key"'})}</div>
        </div>` : ""}
        <label class="field">翻译模式<select name="prompt_mode">${options(promptModes, draft.prompt_mode)}</select></label>
        <details class="model-advanced"><summary>高级参数</summary><div class="fields">
          <label class="field">温度<input name="temperature" type="number" min="0" max="2" step="any" value="${draft.temperature}" required></label>
          <label class="field">超时秒数<input name="timeout_sec" type="number" min="0.001" step="any" value="${draft.timeout_sec}" required></label>
          <label class="field">并发数<input name="max_concurrency" type="number" min="1" step="1" value="${draft.max_concurrency}" required></label>
          ${kind === "ollama" ? `<label class="field">GPU 卸载层数<input name="num_gpu" type="number" min="0" step="1" value="${draft.num_gpu ?? ""}" placeholder="留空自动"></label>
            <label class="field fill">保活时间 (keep_alive)<input name="keep_alive" value="${html(draft.keep_alive)}"></label>` : ""}
          <div class="switch-group fill"></div>
        </div></details>
      </fieldset>
      <div class="actions model-actions">
        ${button("保存并生效", {type: "submit", className: "primary"})}
        <button type="button" class="quiet" data-action="test">${ringMarkup()}<span>测试连接</span></button>
        <button type="button" class="quiet" data-action="warmup">${ringMarkup()}<span>预热模型</span></button>
      </div>
      <p class="feedback" id="model-feedback" role="status"></p>
    </form>`;
    panel.querySelector(".switch-group").append(createInkSwitch({
      name: "use_json_schema", label: "JSON Schema 约束", checked: draft.use_json_schema,
      onChange: () => readDraft(),
    }));
    panel.querySelector("#provider-id")?.addEventListener("change", event => {
      readDraft();
      providerIds.set(kind, event.target.value);
      render();
      panel.querySelector("#provider-id")?.focus();
      probeSelected();
    });
    showModels();
    showNote(notes.get(selectedId));
  }

  function readDraft() {
    const {elements} = panel.querySelector("form");
    const draft = {
      ...draftFor(selectedId),
      base_url: elements.base_url.value.trim(), model: elements.model.value.trim(),
      prompt_mode: elements.prompt_mode.value,
      use_json_schema: elements.use_json_schema.getAttribute("aria-checked") === "true",
      temperature: elements.temperature.valueAsNumber, timeout_sec: elements.timeout_sec.valueAsNumber,
      max_concurrency: elements.max_concurrency.valueAsNumber,
      ...(kind === "ollama" ? {
        keep_alive: elements.keep_alive.value.trim(), num_gpu: elements.num_gpu.value === "" ? null : elements.num_gpu.valueAsNumber,
      } : {api_key: elements.api_key.value.trim()}),
    };
    drafts.set(selectedId, draft);
    return draft;
  }

  function probeSelected() {
    const provider = store.config.providers[selectedId];
    if (localOllama(provider) && !store.providerStatus.has(selectedId)) checkProvider(selectedId, provider);
  }

  function switchKind(next) {
    if (busy || next === kind) return;
    readDraft();
    kind = next;
    render();
    probeSelected();
  }

  function showNote(note) {
    feedback(panel.querySelector("#model-feedback"), note?.message, note?.tone);
    showStatus();
  }

  function showModels() {
    panel.querySelector("#model-list").innerHTML = (discovered.get(selectedId) || []).map(
      model => `<option value="${html(model.id)}"></option>`).join("");
  }

  function lock(value) {
    busy = value;
    for (const control of root.querySelectorAll("fieldset, button:not(.ink-switch)")) control.disabled = value;
  }

  async function run(progress, task, action) {
    if (busy) return;
    const form = panel.querySelector("form");
    const invalid = form.querySelector(":invalid:not(fieldset)");
    if (invalid) {
      const advanced = invalid.closest("details");
      if (advanced) advanced.open = true;
      invalid.reportValidity();
      return;
    }
    const draft = readDraft();
    const target = action && root.querySelector(`[data-action="${action}"]`);
    lock(true);
    if (target) updateRing(target, "running");
    showNote({message: progress});
    let result;
    try {
      result = await task(draft);
    } catch (error) {
      const raw = error.detail?.error || "";
      const canStart = localOllama(draft) && /Could not reach the provider|Provider request timed out/i.test(raw);
      result = {message: report(error), tone: "error", canStart};
    } finally {
      lock(false);
      if (target) {
        updateRing(target, result?.tone === "ok" ? "done" : "");
        setTimeout(() => { if (target.dataset.ring === "done") updateRing(target); }, 750);
      }
    }
    notes.set(selectedId, result);
    showNote(result);
  }

  function providerRequest(action, draft) {
    if (!Object.hasOwn(store.config.providers, selectedId)) throw new RequestError("请先保存此服务配置。");
    return post(`/admin/providers/${encodeURIComponent(selectedId)}/${action}`, draft);
  }

  function modelAction(action) {
    const names = {models: "正在读取模型列表…", test: "正在测试模型连接…", warmup: "正在预热模型…"};
    return run(names[action], async draft => {
      const result = await providerRequest(action, draft);
      if (result.ok === false) {
        if (action === "test") setProviderStatus(selectedId, draft, "offline");
        const message = chineseError(result.error || result.detail, "模型操作失败，请检查地址、模型名称和权限。");
        return {message: `${message}（${latency(result.latency_ms)}）`, tone: "error",
          canStart: localOllama(draft) && /Could not reach the provider|Provider request timed out/i.test(result.error || "")};
      }
      setProviderStatus(selectedId, draft, "ready");
      if (result.models) {
        discovered.set(selectedId, result.models);
        showModels();
      }
      const message = {
        models: `找到 ${result.models?.length ?? 0} 个模型。`,
        test: `连接成功，${latency(result.latency_ms)}，找到 ${result.models?.length ?? 0} 个模型。`,
        warmup: `预热成功，耗时 ${latency(result.latency_ms)}。`,
      };
      return {message: message[action], tone: "ok"};
    }, action === "models" ? null : action);
  }

  root.addEventListener("submit", event => {
    event.preventDefault();
    run("正在保存模型设置…", async draft => {
      if (!draft.model) throw new RequestError("请填写模型名称。");
      await updateConfig(config => {
        config.providers[selectedId] = draft;
        config.active_provider = selectedId;
      });
      drafts.delete(selectedId);
      return {message: "模型设置已保存并生效。", tone: "ok"};
    });
  });
  root.addEventListener("input", event => {
    if (event.target.name === "base_url") {
      notes.delete(selectedId);
      readDraft();
      showStatus();
    }
  });
  bindActions(root, {
    key: target => {
      const field = root.querySelector("#api-key");
      const visible = field.type === "password";
      field.type = visible ? "text" : "password";
      const label = visible ? "隐藏 API Key" : "显示 API Key";
      target.innerHTML = icon(visible ? "hide" : "eye");
      target.setAttribute("aria-label", label);
      target.title = label;
    },
    discover: () => modelAction("models"), test: () => modelAction("test"), warmup: () => modelAction("warmup"),
    start: () => run("正在启动本地 Ollama…", async draft => {
      const result = await post("/admin/runtime/ollama/start", {base_url: draft.base_url});
      if (result.ok) await checkProvider(selectedId, draft);
      return {message: chineseError(result.detail, result.ok ? "本地 Ollama 已运行。" : "无法启动 Ollama，请检查是否已安装。"),
        tone: result.ok ? "ok" : "error", canStart: !result.ok};
    }),
  });
  store.modelEvents.addEventListener("change", showStatus);
  render();
  return {enter() { showStatus(); probeSelected(); }};
}
