import {chineseError, report, request} from "../api.js";
import {icon} from "../icons.js";
import {bindActions, bindTabs, button, feedback, html, selectTab, tabs} from "../ui.js";

const status = {translated: ["模型直译", "ok"], cached: ["缓存命中", "ok"], fallback: ["失败回退", "error"]};
const engines = {unity: "Unity", renpy: "Ren'Py"};
const filters = [["any", "全部"], ["translated", "模型"], ["cached", "缓存"], ["fallback", "失败"]];
const time = new Intl.DateTimeFormat("zh-CN", {
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
});

export function mountLogs(root) {
  root.innerHTML = `<header class="view-header"><h1>实时翻译</h1></header>
    <div class="stream-toolbar actions">
      <div class="search search-control">${icon("search")}<input type="search" aria-label="搜索实时译文" placeholder="搜索文本或游戏配置"></div>
      ${tabs(filters, "any", "stream-panel", "翻译状态")}
      <span id="stream-count" class="small"></span>
      <div class="actions stream-actions">
        ${button("暂停", {action: "pause", className: "quiet", symbol: "pause", attrs: 'aria-pressed="false"'})}
        ${button("刷新", {action: "refresh", className: "quiet", symbol: "refresh"})}
      </div>
    </div>
    <p class="feedback" id="log-feedback" role="status"></p>
    <div id="stream-panel" role="tabpanel" aria-labelledby="tab-any">
      <div class="stream-empty" hidden><div class="breath-orb" aria-hidden="true"></div>
        <p>翻译服务就绪，启动游戏后实时译文会流式呈现在这里</p></div>
      <div class="stream-items" role="list" aria-label="实时译文"></div>
    </div>`;
  const input = root.querySelector("input");
  const panel = root.querySelector("#stream-panel");
  const items = root.querySelector(".stream-items");
  const empty = root.querySelector(".stream-empty");
  const count = root.querySelector("#stream-count");
  const notice = root.querySelector("#log-feedback");
  let filter = "any";
  let logs = [];
  let previous = new Set();
  let newKeys = new Set();
  let visible = false;
  let paused = false;
  let pending = false;
  let loaded = false;
  let timer;

  const moveTabs = bindTabs(root, selected => {
    filter = selected;
    selectTab(root, selected, moveTabs);
    panel.setAttribute("aria-labelledby", `tab-${selected}`);
    render();
  });

  function render() {
    const term = input.value.trim().toLowerCase();
    const results = logs.filter(({log}) => {
      if (filter !== "any" && log.status !== filter) return false;
      return !term || [log.profile, log.engine, log.source_text, log.translated_text, log.model, status[log.status]?.[0]]
        .some(value => value?.toLowerCase().includes(term));
    });
    count.textContent = `${results.length} 条`;
    empty.hidden = !loaded || results.length > 0;
    if (!empty.hidden) {
      const filtering = Boolean(term || filter !== "any");
      empty.querySelector(".breath-orb").hidden = filtering;
      empty.querySelector("p").textContent = filtering ? "没有符合条件的译文。" :
        "翻译服务就绪，启动游戏后实时译文会流式呈现在这里";
    }

    const existing = new Map([...items.children].map(item => [item.dataset.key, item]));
    let next = items.firstElementChild;
    for (const {log, key} of results) {
      let item = existing.get(key);
      if (!item) {
        const [label, tone] = status[log.status] || ["未知状态", ""];
        const date = new Date(log.timestamp);
        const timestamp = Number.isNaN(date.getTime()) ? "" : time.format(date);
        const error = log.error || log.error_code ? chineseError(log, "模型返回失败，已回退至原文。") : "";
        item = document.createElement("article");
        item.className = newKeys.has(key) ? "stream-item entering" : "stream-item";
        item.dataset.key = key;
        item.setAttribute("role", "listitem");
        item.innerHTML = `<div class="stream-meta small">
          <time datetime="${html(log.timestamp)}">${html(timestamp)}</time><span>${html(engines[log.engine] || log.engine)}</span>
          <span>${html(log.profile)}</span><span>${Math.round(log.latency_ms)} ms</span>
          <span class="stream-state" data-tone="${tone}" title="${html(error)}"><span class="status-dot"></span>${label}</span>
          </div><p class="log-text log-original">${html(log.source_text)}</p>
          <p class="log-text log-translation">${html(log.translated_text)}</p>`;
      }
      existing.delete(key);
      if (item !== next) items.insertBefore(item, next);
      next = item.nextElementSibling;
    }
    for (const item of existing.values()) item.remove();
  }

  async function refresh(manual = false) {
    if (pending) return;
    pending = true;
    try {
      const result = await request("/admin/logs?limit=200", {signal: AbortSignal.timeout(4000)});
      if (paused && !manual) return;
      const identities = new Map();
      logs = result.logs.map(log => {
        const fingerprint = JSON.stringify([log.timestamp, log.engine, log.profile, log.source_text, log.translated_text, log.status]);
        const index = identities.get(fingerprint) || 0;
        identities.set(fingerprint, index + 1);
        return {log, key: `${fingerprint}${index}`};
      });
      newKeys = new Set(loaded ? logs.map(({key}) => key).filter(key => !previous.has(key)) : []);
      previous = new Set(logs.map(({key}) => key));
      loaded = true;
      render();
      newKeys.clear();
      feedback(notice, manual ? "已刷新。" : "", manual ? "ok" : "");
    } catch (error) {
      feedback(notice, report(error), "error");
    } finally {
      pending = false;
      schedule();
    }
  }

  function schedule() {
    clearTimeout(timer);
    if (visible && !paused) timer = setTimeout(refresh, 1500);
  }

  input.addEventListener("input", render);
  bindActions(root, {
    refresh: () => refresh(true),
    pause: target => {
      paused = !paused;
      target.setAttribute("aria-pressed", String(paused));
      target.innerHTML = `${icon(paused ? "play" : "pause")}<span>${paused ? "继续" : "暂停"}</span>`;
      if (paused) schedule();
      else refresh();
    },
  });
  return {
    enter() { visible = true; if (!paused) refresh(); },
    leave() { visible = false; schedule(); },
  };
}
