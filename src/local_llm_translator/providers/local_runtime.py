from __future__ import annotations

import asyncio
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

import httpx

DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"


def find_ollama() -> Path | None:
    candidates = [os.environ.get("OLLAMA_EXE"), shutil.which("ollama")]
    if os.name == "nt":
        for variable, directory in (("LOCALAPPDATA", "Programs/Ollama"), ("ProgramFiles", "Ollama")):
            if root := os.environ.get(variable):
                candidates.append(Path(root) / directory / "ollama.exe")
    for candidate in candidates:
        if candidate:
            try:
                path = Path(candidate).expanduser()
                if path.is_file() and os.access(path, os.X_OK):
                    return path.resolve()
            except OSError:
                continue
    return None


def local_ollama_address(base_url: str) -> str | None:
    try:
        url = urlsplit(base_url)
        if (url.scheme == "http" and url.hostname in {"127.0.0.1", "localhost"}
                and url.username is None and url.path in {"", "/"} and not (url.query or url.fragment)
                and url.port != 0):
            return f"127.0.0.1:{url.port or 80}"
    except ValueError:
        pass
    return None


@dataclass(frozen=True, slots=True)
class RuntimeStartResult:
    ok: bool
    started: bool
    detail: str


def _launch(executable: Path, address: str) -> subprocess.Popen:
    process_options = (
        {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
        if os.name == "nt" else {"start_new_session": True}
    )
    process = subprocess.Popen(
        [str(executable), "serve"], **process_options,
        env={**os.environ, "OLLAMA_HOST": address},
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    Thread(target=process.wait, daemon=True).start()
    return process


class OllamaRuntime:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client
        self._lock = asyncio.Lock()
        self._starting: dict[str, subprocess.Popen] = {}

    async def _ready(self, address: str) -> bool | None:
        try:
            # Windows TCP loopback takes ~2s (3 SYN retries) to return WSAECONNREFUSED
            # for a closed port; allow >2.5s so closed ports raise ConnectError instead
            # of being misclassified as a hung service timeout.
            async with asyncio.timeout(3.5):
                response = await self._client.get(f"http://{address}/api/tags", timeout=3.5)
        except httpx.ConnectError:
            return None
        except (TimeoutError, httpx.TransportError):
            return False
        try:
            return response.is_success and isinstance(response.json().get("models"), list)
        except (ValueError, AttributeError):
            return False

    async def start(self, address: str) -> RuntimeStartResult:
        async with self._lock:
            ready = await self._ready(address)
            if ready:
                self._starting.pop(address, None)
                return RuntimeStartResult(True, False, "本地 Ollama 已在运行。")
            if ready is False:
                return RuntimeStartResult(False, False, "目标端口已有响应或连接超时，请检查本地 Ollama 地址和端口。")
            process = self._starting.get(address)
            started = process is None or process.poll() is not None
            if started:
                executable = find_ollama()
                if executable is None:
                    return RuntimeStartResult(False, False, "未找到本地 Ollama。请检查 PATH 或 OLLAMA_EXE。")
                try:
                    process = self._starting[address] = _launch(executable, address)
                except OSError as exc:
                    return RuntimeStartResult(False, False, f"无法启动本地 Ollama。{exc.strerror or exc}")
            loop = asyncio.get_running_loop()
            deadline = loop.time() + 15
            while loop.time() < deadline:
                if await self._ready(address):
                    self._starting.pop(address, None)
                    return RuntimeStartResult(True, started, "本地 Ollama 已启动并就绪。")
                if (exit_code := process.poll()) is not None:
                    self._starting.pop(address, None)
                    return RuntimeStartResult(False, started, f"Ollama 启动后退出，退出代码 {exit_code}。")
                await asyncio.sleep(0.25)
            return RuntimeStartResult(False, started, "等待本地 Ollama 就绪超时，请检查 Ollama 状态。")
