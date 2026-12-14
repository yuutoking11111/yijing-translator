from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import httpx
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal, Slot


class ApiError(RuntimeError):
    def __init__(self, status: int, detail: Any) -> None:
        super().__init__(f"翻译服务返回错误（HTTP {status}）")
        self.status = status
        self.detail = detail


class ApiClient:
    def __init__(self, url: str) -> None:
        self.url = url

    def request(
        self, method: str, path: str, *, body: Any = None, params: dict | None = None,
        read_timeout: float | None = 30, raw: bool = False,
    ) -> Any:
        timeout = httpx.Timeout(10, read=read_timeout)
        with httpx.Client(base_url=self.url, trust_env=False, timeout=timeout) as client:
            response = client.request(method, path, json=body, params=params)
        if not response.is_success:
            try:
                detail = response.json().get("detail")
            except ValueError:
                detail = None
            raise ApiError(response.status_code, detail)
        if raw:
            return response.content
        return response.json() if response.content else None

    def update_config(self, update: Callable[[dict], None]) -> dict:
        config = self.request("GET", "/admin/config")
        update(config)
        return self.request("PUT", "/admin/config", body=config)

    def warmup_provider(self, provider_id: str, draft: dict) -> dict:
        return self.request(
            "POST", f"/admin/providers/{quote(provider_id, safe='')}/warmup", body=draft,
            read_timeout=max(120, draft["timeout_sec"]) + 5 if draft["kind"] == "ollama"
            else 2 * draft["timeout_sec"] + 5,
        )

    def start_ollama(self, base_url: str) -> dict:
        return self.request("POST", "/admin/runtime/ollama/start", body={"base_url": base_url})


class _JobSignals(QObject):
    finished = Signal(str, object, object)


class _Job(QRunnable):
    def __init__(self, key: str, operation: Callable[[], Any], signals: _JobSignals) -> None:
        super().__init__()
        self.key = key
        self.operation = operation
        self.signals = signals

    @Slot()
    def run(self) -> None:
        try:
            result = self.operation()
        except Exception as exc:
            self.signals.finished.emit(self.key, None, exc)
        else:
            self.signals.finished.emit(self.key, result, None)


class JobQueue(QObject):
    """Deliver worker results to the GUI thread and coalesce jobs with the same key."""

    changed = Signal()

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self._pool = QThreadPool(self)
        self._pool.setMaxThreadCount(4)
        self._signals = _JobSignals(self)
        self._signals.finished.connect(self._finished, Qt.ConnectionType.QueuedConnection)
        self._callbacks: dict[str, tuple[Callable, Callable, bool]] = {}

    def busy(self, key: str) -> bool:
        return key in self._callbacks

    @property
    def active(self) -> bool:
        return bool(self._callbacks)

    @property
    def has_writes(self) -> bool:
        return any(write for _, _, write in self._callbacks.values())

    def submit(
        self, key: str, operation: Callable[[], Any], success: Callable, failure: Callable, *,
        write: bool = False,
    ) -> None:
        if not self.busy(key):
            self._callbacks[key] = success, failure, write
            self.changed.emit()
            self._pool.start(_Job(key, operation, self._signals))

    def wait(self) -> None:
        self._pool.waitForDone()

    @Slot(str, object, object)
    def _finished(self, key: str, result: Any, error: Exception | None) -> None:
        success, failure, _ = self._callbacks.pop(key)
        try:
            if error is None:
                success(result)
            else:
                failure(error)
        finally:
            self.changed.emit()
