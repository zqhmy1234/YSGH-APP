"""T2 服务间文件/导出/关联契约（include_in_schema=False，仅 agent 消费）。"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class AgentFileCard(BaseModel):
    """文件卡片所需元数据（客户端渲染可点开的卡片；Agent 不读字节）。"""

    content_id: str
    file_name: str | None = None
    content_type: str | None = None
    file_kind: str | None = None
    mime: str | None = None
    created_at: datetime | str | None = None
    size_bytes: int | None = None
    preview_url: str | None = None
    download_url: str | None = None
    download_only: bool = False


class AgentFileResult(BaseModel):
    """三态结果：ok / not_found / rejected / unavailable。"""

    status: str
    items: list[AgentFileCard] = Field(default_factory=list)
    reason: str = ""
    expires_in: int = 900


class MarkdownExportIn(BaseModel):
    """C2：agent 拼好的 Markdown（只导收藏域，不含敏感全量记忆）。"""

    markdown: str = Field(..., max_length=2 * 1024 * 1024)
    title: str = Field("我的收藏", max_length=100)


class MarkdownExportOut(BaseModel):
    url: str
    expires_in: int = 900
    object_key: str | None = None


class CollectionLinkIn(BaseModel):
    """C1：collection_id 整数；memory_id 现行 m_<12hex> 字符串。"""

    collection_id: int = Field(..., gt=0)
    memory_id: str = Field(..., min_length=14, max_length=64)


class CollectionLinkOut(BaseModel):
    linked: bool
    collection_id: int
    memory_id: str
    extra: dict[str, Any] | None = None


class CollectionWriteIn(BaseModel):
    """B2 收藏写入（agent 自报字段，backend 侧重新校验；user_id 绝不入参）。"""

    content: str = Field(..., max_length=200_000)
    content_type: str = Field("文章", max_length=50)
    content_format: str | None = Field(None, max_length=20)
    title: str | None = Field(None, max_length=500)
    author: str | None = Field(None, max_length=200)
    source: str | None = Field(None, max_length=500)
    topics: list[str] | None = Field(None, max_length=10)
    mood: str | None = Field(None, max_length=20)
    image_url: str | None = Field(None, max_length=500)


class CollectionWriteOut(BaseModel):
    collection_id: int
    saved: bool = True


class CollectionDeleteOut(BaseModel):
    collection_id: int
    deleted: bool
