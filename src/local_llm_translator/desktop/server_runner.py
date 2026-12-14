from __future__ import annotations

import errno
import socket
from pathlib import Path
from threading import Event, Thread
from time import monotonic

import httpx
import uvicorn

from ..api.app import create_app
from ..config import ConfigStore
from ..installer.unity import gateway_url


class ServerRunner:
    """Own the gateway thread and its listening socket for one desktop session."""

    def __init__(
        self, data_dir: str | Path | None = None, *, host: str | None = None, port: int | None = None,
        transport: httpx.AsyncBaseTransport | None = None, graceful_shutdown: int | None = 5,
    ) -> None:
        self.data_dir = data_dir
        self.host = host
        self.port = port
        self.transport = transport
        self.graceful_shutdown = graceful_shutdown
        self.url: str | None = None
        self.loopback_url: str | None = None
        self._server: uvicorn.Server | None = None
        self._thread: Thread | None = None
        self._bound = Event()
        self._stopping = Event()
        self._finished = Event()
        self._error: Exception | None = None

    @property
    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("翻译服务已经启动过。")
        self._thread = Thread(target=self._run, name="llgt-desktop-gateway")
        self._thread.start()

    def wait_ready(self, timeout: float = 10) -> str:
        deadline = monotonic() + timeout
        self._bound.wait(timeout)
        with httpx.Client(trust_env=False, timeout=0.4) as client:
            while monotonic() < deadline and not self._finished.is_set() and self.url:
                try:
                    response = client.get(f"{self.url}/healthz")
                    if response.status_code == 200 and response.json().get("status") == "ok":
                        return self.url
                except (httpx.TransportError, ValueError):
                    pass
                self._finished.wait(0.05)
        if self._error is not None:
            raise RuntimeError(str(self._error)) from self._error
        if self._finished.is_set():
            raise RuntimeError("翻译服务在就绪前已退出。")
        raise TimeoutError("等待翻译服务就绪超时。")

    def stop(self) -> None:
        self._stopping.set()
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join()

    def _run(self) -> None:
        try:
            store = ConfigStore(self.data_dir)
            settings = store.get().server
            host = (settings.host if self.host is None else self.host).strip().strip("[]")
            port = settings.port if self.port is None else self.port
            if not host or not 0 <= port <= 65535:
                raise ValueError("监听地址不能为空，端口必须在 0–65535 之间。")

            family, kind, protocol, _, address = socket.getaddrinfo(
                host, port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP,
            )[0]
            with socket.socket(family, kind, protocol) as listener:
                if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                    listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
                else:
                    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                listener.bind(address)
                actual_port = listener.getsockname()[1]
                bound_host = listener.getsockname()[0]
                if bound_host in {"127.0.0.1", "0.0.0.0", "::1", "::"}:
                    loopback = "::1" if family == socket.AF_INET6 else "127.0.0.1"
                    self.loopback_url = gateway_url(loopback, actual_port)
                client_host = "::1" if host == "::" else host
                self.url = gateway_url(client_host, actual_port)
                app = create_app(
                    config_store=store, transport=self.transport,
                    gateway_host=client_host, gateway_port=actual_port,
                )
                self._server = uvicorn.Server(uvicorn.Config(
                    app, host=host, port=actual_port, loop="asyncio", http="h11", ws="none",
                    lifespan="on", log_config=None, access_log=False, timeout_graceful_shutdown=self.graceful_shutdown,
                ))
                self._server.install_signal_handlers = lambda: None
                self._bound.set()
                if not self._stopping.is_set():
                    self._server.run(sockets=[listener])
        except OSError as exc:
            winerror = getattr(exc, "winerror", None)
            if exc.errno == errno.EADDRINUSE or winerror == 10048:
                self._error = RuntimeError(f"端口 {port} 已被占用。请关闭占用程序，或使用 --port 指定其他端口。")
            elif winerror == 10013:
                self._error = RuntimeError(f"端口 {port} 已被占用或系统禁止绑定。请使用 --port 指定其他端口。")
            else:
                self._error = RuntimeError(f"无法启动翻译服务。{exc}")
        except (Exception, SystemExit) as exc:
            self._error = RuntimeError(f"无法启动翻译服务。{exc}")
        finally:
            self._finished.set()
            self._bound.set()
