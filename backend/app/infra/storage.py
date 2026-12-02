"""L0 infrastructure adapter for StoragePort (A1 收编 · 2026-11-28).

端点（L3）需要"写对象 / 签票据 / 兜底删对象"，但 L3 不得直调 L0 实现：本适配器
把 `app.services.external.storage` 的既有能力包成 L2 契约
（`app.ports.storage.StoragePort`），**不重写任何存储逻辑**——分块写入、票据签发、
尽力删除全部逐字委托原实现，也不新增任何依赖。

写法与 `app.infra.memory` / `app.infra.person` / `app.infra.timeline` 一致：
模块级 `get_storage_port()` 作为 FastAPI 依赖提供者，端点在签名里用 `Depends` 注入，
测试用 `app.dependency_overrides[get_storage_port]` 打桩（不必再 patch 端点模块属性）。
"""
from __future__ import annotations

from typing import Any

from app.ports.storage import StoragePort
from app.services.external.storage import best_effort_delete as _best_effort_delete
from app.services.external.storage import get_storage_backend

# 分块喂入的块大小（与收件端点 `_READ_CHUNK` 同口径：1MiB）
_READ_CHUNK = 1 * 1024 * 1024


def put_object_streaming(backend: Any, key: str, data: bytes) -> None:
    """对象存储写入：后端提供 `put_object_stream` 时分块喂入；否则一次性 put。

    自 `app.api.contents.file_upload._put_object_streaming` 原样搬迁（A1），
    **语义零改动**：`StorageBackend` 抽象当前只声明 `put_object(bytes)`，故生产
    内存峰值由收件端的类上限决定，这里不额外复制大对象；有流式 API 时不退化成
    一次性大对象写入。
    """
    streamer = getattr(backend, "put_object_stream", None)
    if callable(streamer):
        view = memoryview(data)
        streamer(key, (view[i:i + _READ_CHUNK] for i in range(0, len(view), _READ_CHUNK)))
        return
    backend.put_object(key, data)


class StorageBackendAdapter:
    """`StoragePort` 实现：把调用委托给既有 `StorageBackend`（单例或显式实例）。

    `backend` 缺省时**按需解析**（`get_storage_backend()`），保持搬迁前"每次取用都
    经工厂（含 fake 容量守卫）"的语义；显式传入只用于测试注入。
    """

    def __init__(self, backend: Any | None = None) -> None:
        self._explicit_backend = backend

    @property
    def backend(self) -> Any:
        """当前后端实例（缺省走工厂，不缓存，避免测试间单例漂移）。"""
        if self._explicit_backend is not None:
            return self._explicit_backend
        return get_storage_backend()

    def put_object(self, key: str, data: bytes) -> None:
        """写入对象；失败抛原后端的异常（调用方映射错误码，如 FILE_001/503）。"""
        put_object_streaming(self.backend, key, data)

    def get_download_url(
        self,
        key: str,
        user_id: str = "",
        ttl: int = 900,
        content_disposition: str | None = None,
    ) -> str | None:
        """短时效票据；None 表示该后端不支持签名下发（调用方降级，不编 URL）。"""
        return self.backend.get_download_url(
            key, user_id=user_id, ttl=ttl, content_disposition=content_disposition
        )

    def best_effort_delete(self, key: str) -> None:
        """尽力删除（失败只记日志）：原实现自带 try/except 与 cleanup 兜底提示。"""
        _best_effort_delete(key, self.backend)


def get_storage_port() -> StoragePort:
    """FastAPI dependency provider —— 无状态，绑定当前进程的存储后端。"""
    return StorageBackendAdapter()


__all__ = ["StorageBackendAdapter", "get_storage_port", "put_object_streaming"]
