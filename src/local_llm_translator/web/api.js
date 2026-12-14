export const providerNames = {ollama: "Ollama", openai_local: "本地 OpenAI 兼容", openai_cloud: "云端 API"};
export const absolutePath = path => /^(?:[a-z]:[\\/]|\\\\|\/)/i.test(path);
export const packNames = {
  font_noto_sc: "Noto Sans 简体中文", font_noto_tc: "Noto Sans 繁体中文",
  unity_bepinex_mono_x64: "BepInEx Mono 64位", unity_bepinex_mono_x86: "BepInEx Mono 32位",
  unity_bepinex_il2cpp_x64: "BepInEx IL2CPP 64位", unity_bepinex_il2cpp_x86: "BepInEx IL2CPP 32位",
  unity_xunity_mono: "XUnity.AutoTranslator Mono", unity_xunity_il2cpp: "XUnity.AutoTranslator IL2CPP",
};

const fieldNames = {
  base_url: "服务地址", api_key: "API Key", port: "监听端口", temperature: "温度",
  timeout_sec: "超时秒数", max_concurrency: "并发数", num_gpu: "GPU 卸载层数",
  tl_lang: "语言目录", source_lang: "源语言", target_lang: "目标语言",
  renpy_hybrid_wait_ms: "首帧同步等待", path: "游戏路径", source: "原文术语", target: "目标译文",
};
const errorCodes = {
  provider_unavailable: "模型服务暂不可用，请检查服务是否已启动及服务地址。",
  provider_timeout: "模型服务请求超时，请检查网络或延长超时秒数。",
  invalid_provider_response: "模型服务返回了不兼容的内容，请检查服务地址与模型类型。",
  invalid_model_output: "模型返回的译文格式不正确，请检查翻译模式。",
};
const messages = [
  [/Could not reach the provider/i, "无法连接模型服务，请检查服务是否已启动及服务地址。"],
  [/HTTP (401|403)|invalid API key/i, "模型服务拒绝访问，请核对 API Key 和接口权限。"],
  [/Provider returned HTTP 404/i, "模型接口或模型不存在，请检查服务地址和模型名称。"],
  [/HTTP 429/i, "模型服务达到请求上限，请稍后重试。"],
  [/HTTP (408|504)|timed out|timeout/i, "请求超时，请检查网络或延长超时秒数。"],
  [/No translation model is configured/i, "请先填写模型名称。"],
  [/base_url must|invalid port/i, "请输入有效的服务地址，地址须以 HTTP 或 HTTPS 开头。"],
  [/Unknown provider/i, "找不到此服务配置，请重新打开大模型设置。"],
  [/Unknown cache entry/i, "该缓存条目已不存在，请刷新列表。"],
  [/Glossary sources must be unique/i, "同一词库中的原文术语不能重复。"],
  [/No supported game engine/i, "未识别到支持的游戏引擎，请选择 Unity 或 Ren'Py 游戏的根目录。"],
  [/symbolic link|reparse point|outside the supported game files/i, "请选择游戏目录或游戏本身的 EXE，链接和工具程序不受支持。"],
  [/must be a directory or an .exe/i, "请选择游戏文件夹或 EXE 程序。"],
  [/no such file|WinError [23]\b|not found/i, "找不到所需的文件或目录，请检查路径和组件。"],
  [/Permission denied|Access is denied|WinError 5\b|WinError 32\b/i, "无法访问文件，请关闭游戏并检查目录权限。"],
  [/Multiple Unity data directories/i, "检测到多个 Unity 数据目录。如需指定游戏，请选择对应的 EXE。"],
  [/Unity bitness could not be determined/i, "无法确定 Unity 位数，请选择游戏的 32 位或 64 位 EXE。"],
  [/Ren'Py runtime version could not be determined/i, "无法确定 Ren'Py 运行时版本。"],
  [/Both Python 2 and Python 3/i, "同时检测到 Python 2 和 Python 3 运行时。"],
  [/An existing Ren'Py translation script/i, "已检测到现有 Ren'Py 翻译脚本。"],
  [/Restorable offline translations/i, "检测到可还原的离线译文。"],
  [/translation directory|translation folder|language directory/i, "找不到离线翻译目录，请核对 game/tl/ 下的语言目录。"],
  [/download.*failed|HTTP error|redirect|connection reset/i, "下载组件失败，请检查能否访问官方开源下载源，再试一次。"],
  [/invalid .*manifest|manifest .*invalid/i, "安装记录无效，请检查游戏安装记录或运行库文件。"],
];

export function chineseError(detail, fallback = "操作失败，请检查设置后重试。") {
  if (Array.isArray(detail)) {
    const issue = detail[0];
    const field = fieldNames[issue?.loc?.at(-1)];
    return field ? `请检查「${field}」的格式和取值。` : chineseError(issue?.msg, "提交的数据有误，请检查填写内容。");
  }
  const code = detail?.error_code;
  const message = typeof detail === "string" ? detail : detail?.error || "";
  const translated = messages.find(([pattern]) => pattern.test(message));
  if (translated) return translated[1];
  if (/^[\u3400-\u9fff]/u.test(message)) return message;
  return errorCodes[code] || fallback;
}

export class RequestError extends Error {
  constructor(message, status = 0, detail = null) {
    super(message);
    this.status = status;
    this.detail = detail;
  }
}

export async function request(path, {method = "GET", body, text = false, signal} = {}) {
  let response;
  try {
    response = await fetch(path, {
      method, cache: "no-store", signal,
      ...(body === undefined ? {} : {headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)}),
    });
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new RequestError("无法连接翻译服务，请检查服务是否正在运行。");
  }
  if (!response.ok) {
    const detail = (await response.json().catch(() => null))?.detail;
    const fallback = {
      400: "操作无法完成，请检查设置和文件后重试。",
      404: "找不到所需的文件或记录，请检查路径或刷新列表。",
      409: "文件已被其他程序修改，请先确认如何处理冲突。",
      422: "提交的数据有误，请检查填写内容。",
    }[response.status];
    throw new RequestError(chineseError(detail, fallback), response.status, detail);
  }
  if (response.status === 204) return null;
  try {
    return await (text ? response.text() : response.json());
  } catch {
    throw new RequestError("翻译服务返回了无法读取的内容，请刷新后重试。");
  }
}

export const post = (path, body) => request(path, {method: "POST", body});
export const put = (path, body) => request(path, {method: "PUT", body});
export const report = error => error instanceof RequestError ? error.message : "操作失败，请重试。";

export function createDesktop() {
  const transport = globalThis.qt?.webChannelTransport;
  let native = null;
  const ready = transport && globalThis.QWebChannel ? new Promise(resolve => {
    const timeout = setTimeout(() => resolve(null), 3000);
    new globalThis.QWebChannel(transport, channel => {
      clearTimeout(timeout);
      native = channel.objects.llgtDesktop;
      resolve(native);
    });
  }) : Promise.resolve(null);

  async function call(method, ...args) {
    const bridge = await ready;
    if (!bridge) throw new RequestError("请在桌面工具中使用此操作。");
    return new Promise(resolve => bridge[method](...args, resolve));
  }

  async function operation(method, ...args) {
    const result = JSON.parse(await call(method, ...args));
    if (!result.ok) throw new RequestError(chineseError(result.error));
    return result;
  }

  return {
    ready,
    get native() { return Boolean(native); },
    pickFolder: () => call("pickFolder"),
    pickExe: () => call("pickExe"),
    launchGame: path => operation("launchGame", path),
    openFolder: path => operation("openFolder", path),
    async saveExport(defaultName, content) {
      if (await ready) return operation("saveExportFile", defaultName, content);
      const url = URL.createObjectURL(new Blob([content], {type: "application/x-ndjson;charset=utf-8"}));
      const link = document.createElement("a");
      link.href = url;
      link.download = defaultName;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      return {ok: true};
    },
  };
}
