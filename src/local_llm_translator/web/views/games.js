import {absolutePath, chineseError, packNames, post, report, request, RequestError} from "../api.js";
import {icon} from "../icons.js";
import {bindHoldButton, bindMagnetGrid, bindSpotlight, createInkSwitch, ringMarkup, sampleAmbientTint, updateRing} from "../motion.js";
import {bindActions, button, feedback, html, options} from "../ui.js";

const engines = {
  unity_mono_x64: "Unity Mono 64位", unity_mono_x86: "Unity Mono 32位", unity_mono_unknown: "Unity Mono",
  unity_il2cpp_x64: "Unity IL2CPP 64位", unity_il2cpp_x86: "Unity IL2CPP 32位", unity_il2cpp_unknown: "Unity IL2CPP",
  renpy_8: "Ren'Py 8", renpy_7: "Ren'Py 7", renpy_unknown: "Ren'Py", unknown: "引擎未识别",
};
const updateReasons = {
  hook_outdated: "翻译钩子脚本有新版本或需要同步设置",
  compat_plugin_outdated: "Unity 兼容插件有新版本",
  config_outdated: "汉化配置可自动同步或修复",
  font_missing: "中文字体待补充",
  runtime_files_missing: "运行库文件缺失，需要补全",
};
const sourceLanguages = {auto: "自动识别", ja: "日语", en: "英语", ko: "韩语"};
const targetLanguages = {"zh-CN": "简体中文", "zh-TW": "繁体中文"};
const nameOf = path => path.split(/[\\/]/).filter(Boolean).at(-1) || path;
const pathKey = path => /^[a-z]:|^\\\\/i.test(path) ? path.replaceAll("/", "\\").toLowerCase() : path;
const withCurrent = (values, current) => Object.hasOwn(values, current) ? values : {...values, [current]: current};

function gameStatus(record) {
  const game = record.game;
  if (record.error) return ["识别失败", "error"];
  if (!game) return ["识别中", ""];
  if (game.installation_status === "invalid") return ["安装记录异常", "error"];
  if (game.needs_update) return ["有新版本", "warn"];
  if (game.installation_status === "external") return ["检测到已有插件", "warn"];
  if (!game.needs_install) return ["已就绪", "ok"];
  return ["未安装", ""];
}

function primaryAction(game) {
  if (!game) return ["正在识别", "refresh"];
  if (!game.needs_install && !game.needs_update && game.executable) return ["启动游戏", "play"];
  if (game.needs_install) return [game.executable ? "安装并启动" : "安装汉化", "plus"];
  return [game.executable ? "更新并启动" : "更新汉化", "refresh"];
}

function gameIcon(slot, record, stage = null) {
  const image = document.createElement("img");
  image.alt = "";
  image.decoding = "async";
  image.hidden = true;
  const emblem = document.createElement("span");
  emblem.className = "engine-emblem";
  emblem.innerHTML = icon({renpy: "renpy", unity: "unity"}[record.game?.engine] || "games", stage ? 29 : 19);
  if (!record.game) {
    slot.replaceChildren(emblem);
    return;
  }
  slot.replaceChildren(emblem, image);
  image.addEventListener("load", () => {
    if (!image.naturalWidth) return;
    image.hidden = false;
    emblem.hidden = true;
    if (stage) {
      const tint = sampleAmbientTint(image);
      if (tint) stage.style.setProperty("--icon-tint", tint);
    }
  }, {once: true});
  image.addEventListener("error", () => image.remove(), {once: true});
  image.src = `/admin/games/icon?${new URLSearchParams({path: record.game?.executable || record.path})}`;
}

export function mountGames(root, {store, desktop, drawer, updateConfig}) {
  root.innerHTML = `<header class="view-header gallery-header">
    <div><h1>游戏</h1><p class="muted gallery-summary"></p></div>
    ${button("粘贴路径", {action: "path", className: "text-button", symbol: "path", attrs: 'aria-controls="game-path-form" aria-expanded="false"'})}
    </header>
    <form id="game-path-form" class="game-path-form input-action" hidden>
      <input aria-label="游戏绝对路径" placeholder="粘贴游戏文件夹或 EXE 的绝对路径" required>
      ${button("识别并添加", {type: "submit", className: "primary"})}
    </form>
    <p class="feedback" id="game-notice" role="status"></p>
    <div class="game-gallery" aria-label="游戏库">
      <div class="add-card">
        <div class="add-stage"><svg class="magnet-grid" viewBox="0 0 162 93" aria-hidden="true"></svg>
          <span class="magnet-plus">${icon("plus", 20)}</span></div>
        <div class="game-body"><h2>添加游戏</h2><p class="small">拖入游戏文件夹，或点击浏览</p></div>
        <div class="add-actions">
          ${button("选择文件夹", {action: "folder", className: "quiet", symbol: "folder"})}
          ${button("选择 EXE", {action: "exe", className: "quiet", symbol: "file"})}
        </div>
      </div>
    </div>`;

  const gallery = root.querySelector(".game-gallery");
  const addCard = root.querySelector(".add-card");
  const summary = root.querySelector(".gallery-summary");
  const notice = root.querySelector("#game-notice");
  const pathForm = root.querySelector("#game-path-form");
  const pathInput = pathForm.querySelector("input");
  const records = store.games;
  let adding = false;
  let activeDrawer;
  bindMagnetGrid(root.querySelector(".magnet-grid"));

  function makeRecord(path) {
    const defaults = store.config.install_defaults;
    return {
      path, game: null, error: "", message: "", tone: "", busy: false, revision: 0,
      draft: {source_lang: defaults.default_source_lang, target_lang: defaults.default_target_lang,
        override_font: true, unity_mode: "auto", renpy_hybrid_wait_ms: defaults.renpy_hybrid_wait_ms,
        include_optional_assets: false},
      batch: "chinese", ring: "", conflicts: null,
    };
  }

  function cardFor(record) {
    const card = document.createElement("article");
    card.className = "game-card";
    card.innerHTML = `<div class="game-stage">
      <div class="game-icon" aria-hidden="true"></div>
      ${button("", {action: "game-settings", className: "icon-button card-settings", symbol: "more",
        attrs: 'aria-label="游戏设置" title="游戏设置" aria-haspopup="dialog"'})}
      </div>
      <div class="game-body"><h2 class="ellipsis"></h2><p class="game-meta small">
        <span class="card-engine"></span><span class="card-status"></span></p></div>
      <button type="button" class="primary game-primary" data-action="primary">
        <span class="game-action-icon"></span>${ringMarkup()}<span class="game-action-label"></span>
      </button><p class="feedback card-feedback" role="status"></p>`;
    bindSpotlight(card);
    bindActions(card, {
      "game-settings": target => openSettings(record, target),
      primary: () => {
        if (locked(record) || !supported(record.game)) return;
        const game = record.game;
        if (!game.needs_update && !game.needs_install && game.executable) {
          run(record, "正在启动游戏…", () => launch(record));
        } else prepare(record, Boolean(game.executable));
      },
    });
    return card;
  }

  function renderCard(record) {
    const card = record.card ??= cardFor(record);
    const game = record.game;
    const title = card.querySelector("h2");
    const name = nameOf(game?.game_root || record.path);
    title.textContent = title.title = name;
    const stage = card.querySelector(".game-stage");
    const iconKey = `${game?.engine}|${game?.executable || record.path}`;
    if (record.iconKey !== iconKey) {
      record.iconKey = iconKey;
      stage.style.removeProperty("--icon-tint");
      gameIcon(stage.querySelector(".game-icon"), record, stage);
    }
    const [status, tone] = gameStatus(record);
    card.querySelector(".card-engine").textContent = game ? `${engines[game.engine_type] || engines.unknown} · ` : "";
    const statusText = card.querySelector(".card-status");
    statusText.textContent = status;
    statusText.dataset.tone = tone;
    const primary = card.querySelector(".game-primary");
    const [label, symbol] = primaryAction(game);
    primary.disabled = !supported(game);
    primary.setAttribute("aria-disabled", String(Boolean(primary.disabled || locked(record))));
    if (primary.dataset.symbol !== symbol) {
      primary.dataset.symbol = symbol;
      primary.querySelector(".game-action-icon").innerHTML = icon(symbol);
    }
    const running = {running: game?.needs_install ? "正在安装" : "正在同步", done: "汉化已就绪"}[record.ring];
    primary.querySelector(".game-action-label").textContent = running ?
      `${running}${Number.isFinite(record.fraction) && record.ring === "running" ? ` ${Math.floor(record.fraction * 100)}%` : ""}` : label;
    updateRing(primary, record.ring, record.fraction);
    card.classList.toggle("game-launched", record.launched === true);
    const line = card.querySelector(".card-feedback");
    const message = record.error || record.message;
    if (line.textContent !== message) feedback(line, message, record.error ? "error" : record.tone);
    return card;
  }

  function renderGallery() {
    summary.textContent = `${records.size} 款游戏 · 拖入文件夹或 EXE 即刻添加`;
    let next = gallery.firstElementChild;
    for (const record of records.values()) {
      const card = renderCard(record);
      if (card !== next) gallery.insertBefore(card, next);
      next = card.nextElementSibling;
    }
    while (next !== addCard) {
      const stale = next;
      next = stale.nextElementSibling;
      stale.remove();
    }
  }

  const gameBody = record => ({path: record.path, ...record.draft});
  const gamesChanged = () => store.gameEvents.dispatchEvent(new Event("change"));
  const supported = game => game && game.engine !== "unknown" && game.installation_status !== "invalid";
  const locked = record => record.busy || record.removing || record.checking || record.invalid || Boolean(record.error);

  function renderRecord(record) {
    renderCard(record);
    if (activeDrawer?.record === record) activeDrawer.update();
  }

  async function assess(record) {
    const revision = ++record.revision;
    record.checking = true;
    record.error = "";
    renderRecord(record);
    try {
      const game = await post("/admin/games/detect", gameBody(record));
      if (revision === record.revision) record.game = game;
    } catch (error) {
      if (revision === record.revision) record.error = report(error);
    } finally {
      if (revision === record.revision) {
        record.checking = false;
        renderRecord(record);
        gamesChanged();
      }
    }
  }

  function saveSelection(record, previous = []) {
    const keys = new Set([record.path, record.game.game_root, ...previous].map(pathKey));
    return updateConfig(config => {
      const other = config.install_defaults.recent_games.filter(path => !keys.has(pathKey(path)));
      config.install_defaults.recent_games = [record.path, ...other].slice(0, 20);
    });
  }

  function showPath() {
    pathForm.hidden = false;
    root.querySelector('[data-action="path"]').setAttribute("aria-expanded", "true");
    pathInput.focus();
  }

  async function add(rawPath) {
    const path = rawPath.trim().replace(/^"(.*)"$/, "$1");
    if (!path || adding) return;
    if (!absolutePath(path)) {
      feedback(notice, "请输入游戏文件夹或 EXE 的绝对路径。", "error");
      return;
    }
    adding = true;
    feedback(notice, "正在识别游戏…");
    try {
      const record = makeRecord(path);
      const existing = records.get(pathKey(path));
      if (existing) record.draft = {...existing.draft};
      record.game = await post("/admin/games/detect", gameBody(record));
      if (record.game.engine === "unknown") throw new RequestError("未识别到支持的游戏引擎，请选择 Unity 或 Ren'Py 游戏的根目录。");
      record.path = /\.exe$/i.test(path) && record.game.executable ? record.game.executable : record.game.game_root;
      const aliases = [...records].filter(([, item]) => pathKey(item.game?.game_root || item.path) === pathKey(record.game.game_root));
      if (aliases.some(([, item]) => item.busy || item.removing)) throw new RequestError("此游戏正在执行操作，请等待操作结束。");
      await saveSelection(record, aliases.map(([, item]) => item.path));
      for (const [key] of aliases) records.delete(key);
      const others = [...records];
      records.clear();
      records.set(pathKey(record.path), record);
      for (const [key, item] of others.slice(0, 19)) records.set(key, item);
      pathInput.value = "";
      pathForm.hidden = true;
      root.querySelector('[data-action="path"]').setAttribute("aria-expanded", "false");
      feedback(notice, `已添加 ${nameOf(record.game.game_root)}。`, "ok");
      renderGallery();
      record.card.querySelector(".card-settings").focus({preventScroll: true});
      gamesChanged();
    } catch (error) {
      feedback(notice, report(error), "error");
    } finally {
      adding = false;
    }
  }

  async function pick(kind) {
    if (!await desktop.ready) return showPath();
    try {
      const path = await desktop[kind]();
      if (path) await add(path);
    } catch (error) {
      feedback(notice, report(error), "error");
    }
  }

  async function remove(record) {
    if (record.busy || record.removing) return;
    record.removing = true;
    renderRecord(record);
    const key = pathKey(record.path);
    try {
      await updateConfig(config => {
        config.install_defaults.recent_games = config.install_defaults.recent_games.filter(path => pathKey(path) !== key);
      });
      records.delete(key);
      if (activeDrawer?.record === record) drawer.close();
      feedback(notice, `已从游戏库移除 ${nameOf(record.game?.game_root || record.path)}。`, "ok");
      renderGallery();
      gamesChanged();
    } catch (error) {
      record.message = report(error);
      record.tone = "error";
    } finally {
      record.removing = false;
      if (records.has(key)) renderRecord(record);
    }
  }

  async function run(record, message, task) {
    if (locked(record)) return;
    record.busy = true;
    record.message = message;
    record.tone = "";
    renderRecord(record);
    try {
      const result = await task();
      record.message = typeof result === "string" ? result : result.message;
      record.tone = typeof result === "string" ? "ok" : result.tone;
    } catch (error) {
      record.message = report(error);
      record.tone = "error";
    } finally {
      record.busy = false;
      record.ring = "";
      record.fraction = null;
      renderRecord(record);
    }
  }

  async function launch(record) {
    if (!await desktop.ready) return {message: "请手动启动游戏，或从桌面工具启动。", tone: "warn"};
    await desktop.launchGame(record.game.executable);
    record.launched = true;
    setTimeout(() => { record.launched = false; renderCard(record); }, 520);
    return "已启动游戏。";
  }

  function prepare(record, andLaunch) {
    return run(record, record.game.needs_install ? "正在安装翻译组件…" : "正在同步翻译组件…", async () => {
      store.preparing += 1;
      record.conflicts = null;
      record.ring = "running";
      renderRecord(record);
      const missing = new Set([...record.game.missing_assets,
        ...(record.draft.include_optional_assets ? record.game.missing_optional_assets : [])]);
      let downloading = true;
      let timer;
      async function checkProgress() {
        try {
          const status = await request("/admin/assets/status", {signal: AbortSignal.timeout(1800)});
          if (!downloading) return;
          const packs = status.packs.filter(pack => missing.has(pack.id));
          const total = packs.reduce((bytes, pack) => bytes + (pack.total_bytes || 0), 0);
          const received = packs.reduce((bytes, pack) => bytes + (pack.state === "ready" ? pack.total_bytes || 0 : pack.downloaded_bytes || 0), 0);
          record.fraction = total > 0 ? Math.min(0.99, received / total) : null;
          renderRecord(record);
        } catch {
          // Preparation still reports its own result if progress cannot be read.
        } finally {
          if (downloading) timer = setTimeout(checkProgress, 550);
        }
      }
      if (missing.size) timer = setTimeout(checkProgress, 250);
      let result;
      try {
        result = await post("/admin/games/prepare", {...gameBody(record), auto_install: true, auto_download_assets: true});
      } finally {
        downloading = false;
        clearTimeout(timer);
        store.preparing -= 1;
      }
      record.game = result.game;
      const message = {installed: "汉化安装完成。", updated: "汉化更新完成。", up_to_date: "汉化文件已就绪。"}[result.action];
      if (!message) throw new RequestError("汉化组件尚未就绪，请检查运行库后重试。");
      if (result.summary && pathKey(record.path) !== pathKey(record.game.game_root)) {
        try { await saveSelection(record); } catch { feedback(notice, "汉化已准备好，最近列表同步失败。", "warn"); }
      }
      record.ring = "done";
      renderRecord(record);
      await new Promise(resolve => setTimeout(resolve, matchMedia("(prefers-reduced-motion: reduce)").matches ? 0 : 380));
      if (!andLaunch) return message;
      if (!record.game.executable) return {message: message + "未找到启动程序，请选择游戏的 EXE。", tone: "warn"};
      try {
        const outcome = await launch(record);
        return typeof outcome === "string" ? message + outcome : {...outcome, message: message + outcome.message};
      } catch (error) {
        return {message: message + report(error), tone: "error"};
      }
    });
  }

  function rollback(record) {
    return run(record, "正在还原游戏文件…", async () => {
      try {
        await post("/admin/games/rollback", {path: record.path, force: record.conflicts !== null});
      } catch (error) {
        if (error.status !== 409) throw error;
        record.conflicts = error.detail?.files || [];
        return {message: "检测到文件冲突。强制还原会覆盖这些修改。", tone: "error"};
      }
      record.conflicts = null;
      await assess(record);
      return "游戏文件已还原。";
    });
  }

  function openSettings(record, trigger) {
    const panel = document.createElement("div");
    panel.className = "game-panel";
    panel.innerHTML = `<section class="drawer-section game-identity">
      <div class="game-mini-icon" aria-hidden="true"></div>
      <div class="game-identity-main"><h3></h3><p class="small game-detail-engine"></p></div>
      <p class="path small game-detail-path"></p>${button("打开目录", {action: "open", className: "quiet", symbol: "folder"})}
    </section>
    <section class="drawer-section stack">
      <div class="update-note" hidden><strong>有新版本</strong><ul></ul><div class="actions">
        ${button("仅更新（不启动）", {action: "prepare", className: "quiet"})}
        ${button("直接启动（暂不更新）", {action: "launch", className: "quiet"})}
      </div></div>
      <div class="actions game-secondary">
        ${button("重新安装 / 同步", {action: "prepare", className: "quiet", symbol: "refresh"})}
        ${button("从游戏库移除", {action: "remove", className: "quiet"})}
        ${button("重新识别", {action: "redetect", className: "quiet", attrs: "hidden"})}
      </div>
      <p class="feedback" role="status"></p>
    </section>
    <div class="game-controls"></div>
    <details class="drawer-section technical" hidden><summary>技术详情</summary><div></div></details>
    <section class="drawer-section danger-section stack" hidden>
      <p id="hold-advice" class="small">请先关闭游戏。还原将撤回译境部署的文件。</p>
      <ul class="conflict-files" hidden></ul>
      <button type="button" class="hold-button" aria-describedby="hold-advice"><span>按住 0.8 秒还原游戏</span></button>
    </section>`;
    const controls = panel.querySelector(".game-controls");
    const hold = panel.querySelector(".hold-button");
    const cancelHold = bindHoldButton(hold, {durationMs: 800, onConfirm: () => rollback(record)});
    let currentEngine;
    let currentIcon;

    function assessOptions(form) {
      record.invalid = !form.reportValidity();
      if (record.invalid) return renderRecord(record);
      for (const field of form.querySelectorAll("select, input")) {
        record.draft[field.name] = field.type === "number" ? field.valueAsNumber : field.value;
      }
      record.message = "";
      record.tone = "";
      assess(record);
    }

    function buildOptions(game) {
      const draft = record.draft;
      const unity = game?.engine === "unity";
      const renpy = game?.engine === "renpy";
      controls.innerHTML = unity || renpy ? `<section class="drawer-section stack">
        <h3>翻译选项</h3><form id="game-options"><fieldset class="bare fields">
          <div class="switch-group fill"></div>
          <label class="field">源语言<select name="source_lang">${options(withCurrent(sourceLanguages, draft.source_lang), draft.source_lang)}</select></label>
          <label class="field">目标语言<select name="target_lang">${options(withCurrent(targetLanguages, draft.target_lang), draft.target_lang)}</select></label>
          ${unity ? `<label class="field fill">翻译协议<select name="unity_mode">${options({auto: "自动选择", v2: "V2 批量", get: "GET 单条"}, draft.unity_mode)}</select></label>` : ""}
          ${renpy ? `<label class="field fill">首帧同步等待 (ms)<input type="number" name="renpy_hybrid_wait_ms" min="0" max="5000" step="1" required value="${draft.renpy_hybrid_wait_ms}"></label>` : ""}
        </fieldset></form></section>
        ${renpy ? `<details class="drawer-section batch"><summary>离线批翻 <code>game/tl/</code></summary>
          <form id="game-batch" class="input-action">
            <label class="field">语言目录<input name="tl_lang" value="${html(record.batch)}" pattern="[A-Za-z0-9][A-Za-z0-9_\\-]{0,63}" required></label>
            ${button("开始离线批翻", {type: "submit", className: "quiet"})}
          </form></details>` : ""}` : "";
      const switches = controls.querySelector(".switch-group");
      if (!switches) return;
      const toggles = [["override_font", "自动部署中文字体"]];
      if (unity) toggles.push(["include_optional_assets", "缺少时自动下载 TMP 中文字体包"]);
      for (const [name, label] of toggles) {
        switches.append(createInkSwitch({checked: draft[name], label, name, onChange: checked => {
          draft[name] = checked;
          assessOptions(controls.querySelector("#game-options"));
        }}));
      }
    }

    function update() {
      const game = record.game;
      const identity = panel.querySelector(".game-identity");
      identity.querySelector("h3").textContent = nameOf(game?.game_root || record.path);
      identity.querySelector(".game-detail-engine").textContent = game ?
        [engines[game.engine_type] || engines.unknown, game.unity_version].filter(Boolean).join(" · ") : "正在识别游戏…";
      identity.querySelector(".game-detail-path").textContent = game?.game_root || record.path;
      identity.querySelector('[data-action="open"]').disabled = !game;
      const iconKey = `${game?.engine}|${game?.executable || record.path}`;
      if (currentIcon !== iconKey) {
        currentIcon = iconKey;
        gameIcon(identity.querySelector(".game-mini-icon"), record);
      }
      if (currentEngine !== game?.engine) {
        currentEngine = game?.engine;
        buildOptions(game);
      }
      const note = panel.querySelector(".update-note");
      note.hidden = !game?.needs_update;
      note.querySelector("ul").innerHTML = (game?.update_reasons ?? []).map(reason =>
        `<li>${html(updateReasons[reason] || "汉化文件需要同步")}</li>`).join("");
      note.querySelector('[data-action="launch"]').hidden = !game?.executable;
      panel.querySelector('[data-action="redetect"]').hidden = !record.error;
      panel.querySelector('[data-action="redetect"]').disabled = record.checking || record.busy;
      panel.querySelector('[data-action="remove"]').disabled = record.busy || record.removing;
      for (const control of panel.querySelectorAll('[data-action="prepare"], [data-action="launch"], #game-batch button')) {
        control.disabled = !supported(game) || Boolean(locked(record));
      }
      const fieldset = controls.querySelector("fieldset");
      if (fieldset) fieldset.disabled = record.busy || record.removing;
      let detail = record.error || record.message;
      if (!detail && game) {
        const missing = [...game.missing_assets, ...(record.draft.include_optional_assets ? game.missing_optional_assets : [])];
        if (missing.length && (game.needs_update || game.needs_install)) {
          detail = `将自动下载：${missing.map(id => packNames[id] || id).join("、")}。`;
        }
      }
      feedback(panel.querySelector(".feedback"), detail, record.error ? "error" : record.tone);
      const technical = panel.querySelector(".technical");
      technical.hidden = !game;
      if (game) technical.querySelector("div").innerHTML = `<dl>
        <dt>配置 ID</dt><dd>${html(game.profile_id)}</dd>
        <dt>已安装文件</dt><dd>${game.installed_files}</dd>
        <dt>运行库来源</dt><dd>${html(game.effective_asset_source || game.managed_asset_dir || "未配置")}</dd>
        </dl>${game.warnings.length ? `<ul>${game.warnings.map(warning =>
          `<li>${html(chineseError(warning, "检测到安装记录或游戏文件异常，请检查游戏文件。"))}</li>`).join("")}</ul>` : ""}`;
      const danger = panel.querySelector(".danger-section");
      danger.hidden = !game?.can_rollback;
      hold.disabled = Boolean(locked(record));
      hold.querySelector("span").textContent = record.conflicts ? "按住强制还原" : "按住 0.8 秒还原游戏";
      const files = danger.querySelector("ul");
      files.hidden = !record.conflicts?.length;
      files.innerHTML = (record.conflicts || []).map(file => `<li>${html(file)}</li>`).join("");
    }

    bindActions(panel, {
      open: async () => {
        try { await desktop.openFolder(record.game.game_root); }
        catch (error) {
          record.message = report(error);
          record.tone = "error";
          renderRecord(record);
        }
      },
      remove: () => remove(record), redetect: () => assess(record),
      prepare: () => prepare(record, false),
      launch: () => run(record, "正在启动游戏…", () => launch(record)),
    });
    controls.addEventListener("change", event => {
      const form = event.target.closest("#game-options");
      if (form && !record.busy) assessOptions(form);
    });
    controls.addEventListener("submit", event => {
      event.preventDefault();
      if (event.target.id !== "game-batch") return;
      record.batch = event.target.elements.tl_lang.value.trim();
      run(record, "正在离线翻译，请保持翻译服务运行…", async () => {
        const {path, source_lang, target_lang} = gameBody(record);
        const result = await post("/admin/games/renpy-batch", {
          path, source_lang, target_lang, profile: record.game.profile_id, tl_lang: record.batch,
        });
        await assess(record);
        const details = result.errors.length ? chineseError(result.errors[0], "部分译文未能生成，请查看实时翻译。") : "";
        return {message: `离线批翻完成，成功 ${result.translated} 条，失败 ${result.failed} 条。${details}`, tone: result.failed ? "warn" : "ok"};
      });
    });
    drawer.open({label: "游戏设置", content: panel,
      trigger: () => trigger.isConnected ? trigger : addCard.querySelector("button"),
      onClose: () => {
        cancelHold();
        activeDrawer = null;
        if (record.invalid) {
          record.invalid = false;
          if (!record.removing) assess(record);
        }
      }});
    activeDrawer = {record, update};
    update();
  }

  bindActions(root, {
    folder: () => pick("pickFolder"), exe: () => pick("pickExe"),
    path: target => {
      if (pathForm.hidden) showPath();
      else {
        pathForm.hidden = true;
        target.setAttribute("aria-expanded", "false");
      }
    },
  });
  pathForm.addEventListener("submit", event => {
    event.preventDefault();
    add(pathInput.value);
  });

  for (const path of store.config.install_defaults.recent_games) records.set(pathKey(path), makeRecord(path));
  renderGallery();
  for (const record of records.values()) assess(record);
  store.gameEvents.addEventListener("assetschange", () => {
    for (const record of records.values()) {
      if (!record.busy && !record.removing && !record.invalid) assess(record);
    }
  });

  return {
    add,
    pasteForDrop() {
      showPath();
      feedback(notice, "请粘贴文件的绝对路径，或在桌面工具中拖入。", "warn");
    },
  };
}
