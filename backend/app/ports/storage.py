"""L2 契约：对象存储能力（A1 · 2026-11-28）。

仅暴露端点签票/写入所需的最小面；具体实现在 `app.infra.storage`，内部复用
`app.services.external.storage.StorageBackend`，不重写任何存储逻辑。
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class StoragePort(Protocol):
    """对象存储端口（写对象 / 签票据 / 尽力删除）。"""

    def put_object(self, key: str, data: bytes) -> None:
        """写入对象；覆盖语义，失败抛异常由调用方映射错误码。"""

    def get_download_url(
        self,
        key: str,
        user_id: str = "",
        ttl: int = 900,
        content_disposition: str | None = None,
    ) -> str | None:
        """短时效下发票据；None 表示该后端不支持签名下发。"""

    def best_effort_delete(self, key: str) -> None:
        """尽力删除对象（失败只记日志，不阻断主流程）。"""


__all__ = ["StoragePort"]
