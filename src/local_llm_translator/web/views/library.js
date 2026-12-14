import {put, report, request} from "../api.js";
import {icon} from "../icons.js";
import {bindActions, bindTabs, button, confirmAction, emptyRow, feedback, html, selectTab, tabs} from "../ui.js";

const views = [["cache", "译文缓存"], ["glossary", "专有名词表"]];
const nameOf = path => path.split(/[\\/]/).filter(Boolean).at(-1) || path;
const pageSize = 50;

export function mountLibrary(root, {store, desktop}) {
  let active = "cache";
  let scope = "";
  let glossary;
  let cache;
  let keyword = "";
  let offset = 0;
  let cacheRequest;
  let searchTimer;
  let busy = false;

  let editing;
  root.innerHTML = `<header class="view-header"><h1>词库</h1></header>
    ${tabs(views, active, "library-panel", "词库类型")}
    <div class="sheet library-sheet" id="library-panel" role="tabpanel"></div>`;
  const panel = root.querySelector("#library-panel");
  const moveTabs = bindTabs(root, id => {
    if (active === id || busy) return;
    clearTimeout(searchTimer);
    editing = null;
    active = id;
    render();
    loadPane();
  });

  function render() {
    selectTab(root, active, moveTabs);
    panel.setAttribute("aria-labelledby", `tab-${active}`);
    panel.innerHTML = active === "glossary" ? glossaryPane() : cachePane();
    if (active === "glossary" && glossary) renderGlossary();
    if (active === "cache" && cache) renderCache();
  }

  function glossaryPane() {
    return `<section class="section stack">
      <div class="actions">
        <select id="glossary-scope" class="compact-field" aria-label="词库范围"></select>
        ${button("添加游戏配置", {action: "scope", className: "quiet", symbol: "plus"})}
      </div>
      <form class="input-action scope-form" id="scope-form" hidden>
        <input name="profile" aria-label="新增游戏配置 ID" placeholder="输入游戏配置 ID" maxlength="64" required>
        ${button("添加", {type: "submit"})}
      </form>
      <form id="glossary-add" class="glossary-add">
        <input name="source" aria-label="新词条原文" placeholder="原文术语" required>
        <input name="target" aria-label="新词条译文" placeholder="目标译文" required>
        ${button("添加词条", {type: "submit", className: "quiet", symbol: "plus"})}
      </form>
    </section>
    <div class="table-scroll section-divider">
      <table class="glossary-table"><thead><tr><th scope="col">原文术语</th><th scope="col">目标译文</th><th scope="col">操作</th></tr></thead>
      <tbody>${emptyRow(3, "正在读取词库…")}</tbody></table>
    </div>
    <div class="section section-divider">
      <div class="actions">
        ${button("保存词库", {action: "save-glossary", className: "primary", symbol: "save"})}
      </div>
      <p class="feedback" id="library-feedback" role="status"></p>
    </div>`;
  }

  function cachePane() {
    return `<div class="section">
      <form class="actions spread" id="cache-search">
        <div class="search search-control">${icon("search")}<input type="search" name="keyword"
          value="${html(keyword)}" aria-label="搜索译文缓存" placeholder="搜索原文或译文"></div>
        ${button("导出 JSONL", {action: "export", symbol: "download"})}
      </form>
      <p class="feedback" id="library-feedback" role="status"></p>
    </div>
    <div class="table-scroll section-divider" tabindex="0" aria-label="译文缓存列表">
      <table class="cache-table"><thead><tr><th scope="col">原文</th><th scope="col">译文</th><th scope="col">游戏配置</th>
        <th scope="col">命中</th><th scope="col">操作</th></tr></thead>
        <tbody>${emptyRow(5, "正在读取译文缓存…")}</tbody></table>
    </div>
    <div class="section section-divider actions spread">
      <span class="small" id="cache-count"></span>
      <div class="actions">
        ${button("上一页", {action: "previous", className: "quiet", symbol: "left", attrs: "disabled"})}
        ${button("下一页", {action: "next", className: "quiet", symbol: "right", attrs: "disabled"})}
      </div>
    </div>`;
  }

  function tell(message = "", tone = "") {
    feedback(root.querySelector("#library-feedback"), message, tone);
  }

  function entries() {
    if (!scope) return glossary.global;
    if (!Object.hasOwn(glossary.profiles, scope)) {
      Object.defineProperty(glossary.profiles, scope, {value: [], enumerable: true, writable: true, configurable: true});
    }
    return glossary.profiles[scope];
  }

  function renderScopes() {
    const scopes = new Map([["", "全局词库"]]);
    for (const profile of Object.keys(glossary.profiles)) scopes.set(profile, profile);
    for (const record of store.games.values()) {
      if (record.game?.profile_id) scopes.set(record.game.profile_id, `${nameOf(record.game.game_root)} · ${record.game.profile_id}`);
    }
    const selector = root.querySelector("#glossary-scope");
    selector.innerHTML = [...scopes].map(([id, label]) =>
      `<option value="${html(id)}"${id === scope ? " selected" : ""}>${html(label)}</option>`).join("");
  }

  function renderGlossary() {
    renderScopes();
    root.querySelector("tbody").innerHTML = entries().map((entry, index) =>
      `<tr data-row="${index}"><td><input name="source" aria-label="原文术语" value="${html(entry.source)}" required></td>
      <td><input name="target" aria-label="目标译文" value="${html(entry.target)}" required></td><td>
      ${button("删除", {action: "remove-term", className: "quiet", attrs: `data-id="${index}"`})}</td></tr>`).join("")
      || emptyRow(3, "当前词库为空。");
  }

  async function loadGlossary() {
    if (glossary) {
      renderGlossary();
      return;
    }
    try {
      glossary = await request("/admin/glossary");
      if (active === "glossary") renderGlossary();
    } catch (error) {
      if (active === "glossary") {
        tell(report(error), "error");
        root.querySelector("tbody").innerHTML = emptyRow(3, "无法读取词库。");
      }
    }
  }

  async function queryCache(next = 0) {
    cacheRequest?.abort();
    const pending = new AbortController();
    cacheRequest = pending;
    const params = new URLSearchParams({keyword, limit: pageSize, offset: next});
    try {
      const result = await request(`/admin/cache?${params}`, {signal: pending.signal});
      if (cacheRequest !== pending) return;
      if (!result.items.length && result.total > 0 && next > 0) return queryCache(Math.floor((result.total - 1) / pageSize) * pageSize);
      cache = result;
      offset = result.offset;
      if (active === "cache") renderCache();
    } catch (error) {
      if (cacheRequest === pending && error.name !== "AbortError" && active === "cache") {
        tell(report(error), "error");
        if (!cache) root.querySelector("tbody").innerHTML = emptyRow(5, "无法读取译文缓存。");
      }
    }
  }

  function renderCache() {
    const {items, total} = cache;
    const editor = root.querySelector("#cache-translation");
    const keepFocus = editor && document.activeElement === editor;
    root.querySelector("tbody").innerHTML = items.map(entry => {
      const editable = editing === entry.id;
      const draft = editor?.dataset.id === String(entry.id) ? editor.value : entry.translated_text;
      const actions = editable
        ? `${button("保存", {action: "save-cache", className: "primary", attrs: `data-id="${entry.id}"`})}
          ${button("取消", {action: "cancel-cache", className: "quiet", attrs: `data-id="${entry.id}"`})}`
        : `${button("编辑", {action: "edit-cache", className: "quiet", attrs: `data-id="${entry.id}"`})}
          ${button("删除", {action: "delete-cache", className: "quiet", attrs: `data-id="${entry.id}"`})}`;
      return `<tr><td class="log-text">${html(entry.source_text)}</td>
        <td class="log-text">${editable ? `<textarea id="cache-translation" data-id="${entry.id}" aria-label="编辑译文" rows="3">${html(draft)}</textarea>` : html(entry.translated_text)}</td>
        <td>${html(entry.profile)}</td><td>${entry.hit_count}</td><td><div class="actions">${actions}</div></td></tr>`;
    }).join("") || emptyRow(5, keyword ? "没有匹配的译文。" : "暂无译文缓存。");
    root.querySelector("#cache-count").textContent = items.length ? `第 ${offset + 1} 至 ${offset + items.length} 条，共 ${total} 条` : "共 0 条";
    root.querySelector('[data-action="previous"]').disabled = offset === 0;
    root.querySelector('[data-action="next"]').disabled = offset + pageSize >= total;
    if (keepFocus) {
      const nextEditor = root.querySelector("#cache-translation");
      if (nextEditor?.dataset.id === editor.dataset.id) {
        nextEditor.focus({preventScroll: true});
        nextEditor.setSelectionRange(editor.selectionStart, editor.selectionEnd);
      }
    }
  }

  function loadPane() {
    return active === "glossary" ? loadGlossary() : queryCache(offset);
  }

  async function run(message, task, success) {
    if (busy) return false;
    const panel = root.querySelector("#library-panel");
    busy = true;
    panel.inert = true;
    tell(message);
    try {
      const result = await task();
      tell(result?.cancelled ? "" : success, result?.cancelled ? "" : "ok");
      return true;
    } catch (error) {
      tell(report(error), "error");
      return false;
    } finally {
      busy = false;
      panel.inert = false;
    }
  }

  function addTerm(form) {
    if (!glossary) return;
    const source = form.elements.source.value.trim();
    const target = form.elements.target.value.trim();
    if (!source || !target) return tell("请输入原文术语和目标译文。", "warn");
    entries().push({source, target, note: "", locked: false});
    form.reset();
    tell();
    renderGlossary();
    form.elements.source.focus();
  }

  function saveGlossary() {
    if (!glossary) return;
    for (const input of root.querySelectorAll("tbody input")) {
      if (!input.reportValidity()) return;
    }
    run("正在保存词库…", async () => {
      glossary = await put("/admin/glossary", glossary);
      renderGlossary();
    }, "词库已保存。");
  }

  function entryFor(target) {
    return cache?.items.find(item => String(item.id) === target.dataset.id);
  }

  function editEntry(entry) {
    editing = entry?.id ?? null;
    renderCache();
    if (editing !== null) root.querySelector("#cache-translation").focus();
  }

  async function saveEntry(entry) {
    if (!entry) return;
    const value = root.querySelector("#cache-translation").value;
    const saved = await run("正在保存译文…", async () => {
      await put(`/admin/cache/${entry.id}`, {translated_text: value});
      editing = null;
      await queryCache(offset);
    }, "译文已保存。");
    if (saved) root.querySelector(`[data-action="edit-cache"][data-id="${entry.id}"]`)?.focus();
  }

  async function deleteEntry(entry) {
    if (!entry || !await confirmAction("删除缓存条目", "该条译文将从缓存中移除。", "删除")) return;
    run("正在删除缓存…", async () => {
      await request(`/admin/cache/${entry.id}`, {method: "DELETE"});
      await queryCache(offset);
    }, "缓存条目已删除。");
  }

  function search(form) {
    clearTimeout(searchTimer);
    keyword = form.elements.keyword.value.trim();
    editing = null;
    tell();
    return queryCache();
  }

  bindActions(root, {
    scope: () => {
      if (!glossary) return;
      const form = root.querySelector("#scope-form");
      form.hidden = !form.hidden;
      if (!form.hidden) form.elements.profile.focus();
    },
    "remove-term": target => {
      entries().splice(Number(target.dataset.id), 1);
      renderGlossary();
    },
    "save-glossary": saveGlossary,
    export: () => run("正在准备导出文件…", async () => {
      const content = await request("/admin/cache/export", {method: "POST", text: true});
      return desktop.saveExport("translations.jsonl", content);
    }, "已导出译文缓存。"),
    "edit-cache": target => editEntry(entryFor(target)),
    "save-cache": target => saveEntry(entryFor(target)),
    "cancel-cache": target => {
      editEntry(null);
      root.querySelector(`[data-action="edit-cache"][data-id="${target.dataset.id}"]`)?.focus();
    },
    "delete-cache": target => deleteEntry(entryFor(target)),
    previous: () => { editing = null; queryCache(Math.max(0, offset - pageSize)); },
    next: () => { editing = null; queryCache(offset + pageSize); },
  });
  root.addEventListener("submit", event => {
    event.preventDefault();
    const form = event.target;
    if (form.id === "cache-search") search(form);
    if (form.id === "glossary-add") addTerm(form);
    if (form.id === "scope-form" && glossary) {
      scope = form.elements.profile.value.trim();
      if (!scope) return;
      entries();
      form.reset();
      form.hidden = true;
      renderGlossary();
    }
  });
  root.addEventListener("input", event => {
    const control = event.target;
    const row = control.closest("[data-row]");
    if (row) entries()[Number(row.dataset.row)][control.name] = control.value;
    if (control.name === "keyword") {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => { if (active === "cache") search(control.form); }, 240);
    }
  });
  root.addEventListener("change", event => {
    if (event.target.id !== "glossary-scope" || !glossary) return;
    scope = event.target.value;
    tell();
    renderGlossary();
  });
  store.gameEvents.addEventListener("change", () => {
    if (glossary && active === "glossary") renderScopes();
  });

  render();
  return {enter: loadPane};
}
