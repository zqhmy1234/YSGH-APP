"""T2 服务间文件/导出/关联契约（include_in_schema=False，仅 agent 消费）。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class AgentFileCard(BaseModel):
    """文件卡片所需元数据（客户端渲染可点开的卡片；Agent 不读字节）。

    #14（2026-12-01）：默认**不含正文**；只有请求显式 include_text=True 时才带
    text/text_chars/truncated/text_status 四个字段，且正文按 4000 字截断。
    """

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
    # 以下四项仅在 include_text=True 时出现（None = 本次没请求正文）
    text: str | None = None
    text_chars: int | None = None
    truncated: bool | None = None
    # ok=拿到正文 / empty=没抽到正文 / blocked_sensitive=敏感内容，正文不外发
    text_status: str | None = None


class AgentFavoritesOut(BaseModel):
    """#50：App 侧收藏（contents.extra.favorite_at）搜索结果，不是 knowledge_collections。"""

    query: str = ""
    total: int = 0
    items: list[dict[str, Any]] = Field(default_factory=list)


class AgentFileResult(BaseModel):
    """三态结果：ok / not_found / rejected / unavailable。"""

    status: str
    items: list[AgentFileCard] = Field(default_factory=list)
    reason: str = ""
    expires_in: int = 900


class MarkdownExportIn(BaseModel):
    """C2：backend 按当前 user 自己查收藏拼 Markdown，agent 不再送字节。

    审计闭合（2026-11-27）：原契约收 agent 拼好的 `markdown` 字节，被污染的 agent
    能把全量敏感记忆拼进去让后端签名下发。新契约只有 `scope` / `collection_ids`，
    `extra="forbid"` —— 任何试图回放旧字段（markdown/title）的请求直接 422。
    """

    model_config = ConfigDict(extra="forbid")

    scope: Literal["all"] = "all"
    # 选择器只作"缩小范围"用，backend 仍按当前 user 做归属校验；空 = 全部收藏。
    collection_ids: list[str] = Field(default_factory=list, max_length=200)


class MarkdownExportOut(BaseModel):
    url: str
    expires_in: int = 900
    object_key: str | None = None
    # 后端权威统计（只数本人收藏），供 agent 如实播报条数；不编造。
    total_collections: int = 0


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
    """收藏删除回执。

    D-018：与记忆删除回同一组可撤销字段。收藏是**硬删**，所以
    `undoable=False`、`restore_days=0` —— 模型照着字段说话，
    不会再出现"这次是永久的"和"还能找回来"两套说法并存。
    """

    collection_id: int
    deleted: bool
    undoable: bool = False
    restore_days: int = 0
    restore_until: str | None = None


class LinkedMemoryOut(BaseModel):
    """C1 关联带出：一条关联记忆的最小摘要（id + 标题，不回正文）。"""

    memory_id: str
    title: str = ""


class LinkedCollectionOut(BaseModel):
    """C1 关联带出：一条关联收藏的最小摘要（id + 标题 + 类型，不回正文）。"""

    collection_id: int
    title: str | None = None
    content_type: str | None = None


class CollectionLinkedOut(BaseModel):
    """按收藏查关联记忆：让"搜一条收藏带出记忆"有真实读取路径。"""

    collection_id: int
    linked_memories: list[LinkedMemoryOut] = Field(default_factory=list)


class MemoryLinkedOut(BaseModel):
    """按记忆查关联收藏：反向遍历同一张关联表，做实双向带出。"""

    memory_id: str
    linked_collections: list[LinkedCollectionOut] = Field(default_factory=list)
