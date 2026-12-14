<div align="center">
  <img src="src/local_llm_translator/web/logo.png" alt="译境 Logo" width="88" height="88">
  <h1>译境 · Yijing Translator</h1>
  <p>面向 Windows 的本地大模型游戏内实时汉化工作台 — 原生支持 <strong>Unity (Mono / IL2CPP)</strong> 与 <strong>Ren'Py (7 / 8)</strong></p>
  <p>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="License: MIT"></a>
    <img src="https://img.shields.io/badge/Python-3.13%2B-3776AB.svg" alt="Python 3.13+">
    <img src="https://img.shields.io/badge/Platform-Windows-0078D6.svg" alt="Platform: Windows">
    <a href="https://github.com/yuutoking11111/yijing-translator/actions/workflows/ci.yml"><img src="https://github.com/yuutoking11111/yijing-translator/actions/workflows/ci.yml/badge.svg" alt="CI"></a>
  </p>
</div>

**译境**将翻译结果直接呈现于游戏原生界面，无需 OCR 浮窗遮挡画面。软件内置本地翻译网关、SQLite 译文缓存与术语库、以及官方开源运行库自动管理器——只需拖入游戏目录或 `.exe`，即可自动识别引擎、补齐开源插件与中文字体，并支持事务性安装与一键无损还原。

---

## 界面预览

### 游戏画廊（日间浅色 / 曜石深色）

| 日间浅色模式 | 曜石深色模式 |
| :---: | :---: |
| ![译境游戏画廊 - 浅色模式](docs/images/gallery-light.png) | ![译境游戏画廊 - 深色模式](docs/images/gallery-dark.png) |

### 实时双语译文流

![译境实时翻译日志](docs/images/live-stream.png)

---

## 核心特性

- **开箱即用的双引擎支持**
  - **Unity Mono / IL2CPP（32 位 / 64 位）**：自动识别游戏架构与已有 `BepInEx` / `ReiPatcher` / `XUnity.AutoTranslator` 插件；内置开源兼容伴生插件 `LLGT.UnityCompat.dll`，修复 Naninovel 对话框逐字显示截断与无效字体包问题。
  - **Ren'Py 7 / 8**：首帧同步等待 + 后台异步补刷混合策略，自动处理快进（Skip）停顿恢复与分支选项翻译，自动补齐缺失的中文字体（Noto Sans SC/TC），并支持 `game/tl/` 离线批翻。
- **内置官方开源运行库管理**
  - 按需直接从 GitHub 官方 Release 校验并下载 `BepInEx`、`XUnity.AutoTranslator`、`Noto Sans CJK (OFL)` 与 TMP 字体包，彻底告别四处找资源包。
- **灵活的大模型后端**
  - 原生接入 **Ollama**（支持模型列表发现、一键预热、GPU 层数与保活时间配置、本地服务自动拉起），同时兼容 **LM Studio**、**llama.cpp**、**vLLM** 以及任意 **OpenAI 兼容云端 API**（如 DeepSeek 等）。
  - 翻译模式支持 **自动适配**、**通用大模型 JSON 批量** 与 **专用翻译模型纯文本直译**，完整保护引擎控制标签与占位符。
- **事务性安装与一键无损还原**
  - 每次安装自动记录文件清单与 SHA-256 哈希；退出游戏后长按「还原」即可精确恢复原始文件并清理新增插件，存在外部修改冲突时会列出明细提示。
- **零黑窗原生桌面体验**
  - 基于 PySide6 `QWebEngineView` 与 `QWebChannel` 构建，支持自动提取游戏真实高分辨率图标、拖拽添加游戏、双主题切换与零黑窗 Windows 原生启动器 `译境.exe`。

---

## 快速开始

### 方式一：绿色免安装完整版（推荐，无需安装 Python）

1. 前往 [GitHub Releases](https://github.com/yuutoking11111/yijing-translator/releases) 下载 **`yijing-v0.2.0-windows-x64.zip`**（约 260 MB，内置官方嵌入式 Python 3.13 与 PySide6）。
2. 解压到任意文件夹，直接双击目录中的 **`译境.exe`** 即可无黑窗启动（配置、缓存与运行库全部保存在同目录的 `data/` 下，方便随身携带）。
3. 排查异常时可双击同目录的 `译境-调试启动.bat` 查看终端输出。

---

### 方式二：从源码运行（适合开发者）

#### 环境要求

- Windows 10 / 11（64 位）
- Python **3.13+**（安装时请勾选 *Add python.exe to PATH*）
- 任一本地模型服务（如 [Ollama](https://ollama.com) / LM Studio / llama.cpp）或 OpenAI 兼容 API Key

#### 1. 克隆项目并安装依赖

```powershell
git clone https://github.com/yuutoking11111/yijing-translator.git
cd yijing-translator

python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -e ".[gui]"
```

#### 2. 获取或编译零黑窗启动器 `译境.exe`

可直接从 [GitHub Releases](https://github.com/yuutoking11111/yijing-translator/releases) 单独下载约 120 KB 的 **`yijing-v0.2.0-launcher.exe`**（放到项目根目录即可双击，也可重命名为 `译境.exe`），或使用 Windows 内置编译器一键本地编译：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File launcher/build.ps1 -SkipIcons
```

之后双击项目根目录的 **`译境.exe`** 即可启动桌面工作台（也可通过 `译境-调试启动.bat` 查看终端日志）。

---

### 三步汉化游戏

1. **连接模型**：点击顶栏右侧的模型状态胶囊，选择预设（如 Ollama / LM Studio / 云端 API），刷新选择模型并保存。
2. **添加游戏**：将解压后的游戏文件夹或主 `.exe` 直接拖入窗口（或点击「添加游戏」卡片选择）。
3. **安装并启动**：点击卡片主按钮「安装并启动」——如缺少运行库或中文字体，译境会自动下载所需官方开源包并完成部署，随后启动游戏即可在游戏内直接看到中文译文。游玩期间请保持译境打开。

---

## 支持的模型后端

| 后端类型 | Base URL 示例 | 说明 |
| --- | --- | --- |
| **本地 Ollama** | `http://127.0.0.1:11434` | 原生 `/api/chat` 接口；支持保活时间（默认 `15m`）、`num_gpu` 卸载层数与本地未启动时一键拉起 |
| **LM Studio** | `http://127.0.0.1:1234/v1` | OpenAI 兼容本地接口 |
| **llama.cpp / vLLM** | `http://127.0.0.1:8080/v1` | OpenAI 兼容本地推理服务 |
| **云端 OpenAI 兼容 API** | `https://api.deepseek.com/v1` | 支持任意兼容 Chat Completions 的服务商，填入 Base URL 与 API Key 即可 |

- **翻译模式**：默认「自动适配」，可根据模型特性自动或手动切换为 `JSON 批量`（适合 Qwen / DeepSeek / Gemma 等通用对话模型）或 `纯文本直译`（适合 SakuraLLM 等专用翻译微调模型）。
- **术语表与缓存**：切换顶栏「词库」可维护全局或单游戏专属人名/专有名词表，直接修订已缓存的译文或导出 `JSONL`。

---

## 命令行与开发

译境同时提供完整的 CLI 子命令，默认将配置、缓存与运行库存放在项目根目录的 `data/` 下（可通过 `--data-dir` 或环境变量 `LLGT_DATA_DIR` 自定义）：

```powershell
# 启动新版桌面工作台（可指定端口或使用 --classic 切回经典 Qt 界面）
.\.venv\Scripts\python.exe -m local_llm_translator gui --host 127.0.0.1 --port 8765

# 仅运行无头 HTTP 翻译网关
.\.venv\Scripts\python.exe -m local_llm_translator serve

# 检测游戏引擎 / 自动准备运行库并安装 / 一键还原
.\.venv\Scripts\python.exe -m local_llm_translator detect "D:\Games\MyGame"
.\.venv\Scripts\python.exe -m local_llm_translator prepare "D:\Games\MyGame" --auto-download
.\.venv\Scripts\python.exe -m local_llm_translator rollback "D:\Games\MyGame"

# 查看或预下载官方运行库包
.\.venv\Scripts\python.exe -m local_llm_translator assets status
.\.venv\Scripts\python.exe -m local_llm_translator assets download --game "D:\Games\MyGame"
```

### 运行测试与本地构建

```powershell
# 安装开发与测试依赖
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"

# 运行全量自动化测试（无头离屏模式）
$env:QT_QPA_PLATFORM = "offscreen"
$env:QTWEBENGINE_CHROMIUM_FLAGS = "--disable-gpu"
.\.venv\Scripts\python.exe -m pytest -v

# 自行重新构建启动器与图标资源
powershell -NoProfile -ExecutionPolicy Bypass -File launcher/build.ps1

# 自行构建绿色免安装完整整合包（输出至 dist/portable/）
powershell -NoProfile -ExecutionPolicy Bypass -File launcher/build_portable.ps1 -Version v0.2.0 -SkipIcons

# 自行重新构建并验证 Unity Naninovel 兼容伴生插件 (LLGT.UnityCompat.dll)
powershell -NoProfile -ExecutionPolicy Bypass -File unity_compat/build.ps1
powershell -NoProfile -ExecutionPolicy Bypass -File unity_compat/verify.ps1
```

### 自动发布 GitHub Release

项目已内置 [.github/workflows/release.yml](.github/workflows/release.yml)。推送版本标签（例如 `v0.2.0`）后，GitHub Actions 将自动在 Windows 环境构建并发布 **绿色免安装完整版 `yijing-<tag>-windows-x64.zip`**、**轻量启动器 `译境.exe`** 与 **`SHA256SUMS.txt`**：

```powershell
git tag v0.2.0
git push origin v0.2.0
```

---

## 开源致谢

译境的运行库自动下载与桌面体验基于或致敬以下优秀开源项目（均按各自开源协议使用，运行时按需从官方仓库获取，不随源码树重新打包分发第三方二进制）：

- [BepInEx](https://github.com/BepInEx/BepInEx) — Unity 插件注入与加载框架（LGPL-2.1 / MIT）
- [XUnity.AutoTranslator](https://github.com/bbepis/XUnity.AutoTranslator) — Unity 游戏内自动翻译框架与 TMP 字体包（MIT）
- [Noto CJK Fonts](https://github.com/notofonts/noto-cjk) — Google 开源思源黑体中文字形（SIL OFL 1.1）
- [FastAPI](https://github.com/fastapi/fastapi) / [PySide6](https://doc.qt.io/qtforpython-6/) — 本地翻译网关与跨进程桌面壳层
- [ui-moments](https://github.com/guanmo-ai/ui-moments) — 2.0 界面微交互与动效设计灵感参考（MIT）

---

## 开源许可

本项目以 [MIT License](LICENSE) 开源。
