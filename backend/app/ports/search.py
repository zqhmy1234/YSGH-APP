"""SearchPort: one normalized query, three channels, one filter set.

契约修正（2026-11-25）：原 §3.2 的 dataclass SearchQuery/Hit/Result 是幻想——
字段与真实 pydantic 模型完全不同（缺 intent/offset/total/has_more/person_id），
rag 实现和 API 都用 schemas/search.py 的 pydantic 模型。把真源移到契约层
（L2），schemas/search.py 改为 re-export：API 向下依赖契约，方向正确。
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field


class SearchQuery(BaseModel):
    q: str = Field(..., min_length=1, max_length=200, description="描述性查询（自然语言）")
    # 检索意图（C 方案 2026-11-01 起生效）：auto=规则路由 / text=强制全量 / image=只回照片
    intent: Literal["auto", "text", "image"] = "auto"
    content_types: list[str] | None = None              # 过滤：photo/text/voice/article
    time_from: datetime | None = None                   # payload filter（非召回路）
    time_to: datetime | None = None
    place: str | None = None
    tag: str | None = None
    person_id: str | None = Field(None, max_length=64)  # 按人过滤（B5-03；空=不按人）
    limit: int = Field(10, ge=1, le=50)
    # 分页：offset 而非游标——结果按向量/重排分数排序，分数不是稳定主键
    offset: int = Field(0, ge=0, le=100, description="跳过排序结果的前 N 条（0=第一页）")


class SearchHit(BaseModel):
    content_id: str
    content_type: str
    text: str | None
    taken_at: datetime | None
    place: str | None
    event_id: str | None
    event_title: str | None
    score: float
    thumbnail_url: str | None = None
    trace: dict = Field(..., description="命中字段/事件/标签解释，RET-016")


class SearchResult(BaseModel):
    query: str                               # 音频检索时为转写文本
    rewritten_query: str | None = None
    intent: str                              # text / image / mixed
    hits: list[SearchHit]
    # total = 本次可翻页候选条数（≤ 召回窗口 50，非全库匹配数）
    total: int = Field(..., description="可翻页候选条数（≤ 召回窗口 50，非全库匹配数）")
    has_more: bool = Field(
        False,
        description="true = 本次取数窗口被占满，后面可能还有；false = 已到候选池末尾",
    )
    latency_ms: int                          # 验收：P95<3s（RET-018）
    degraded: bool = False                   # Qdrant 降级纯 PG 检索标记（API-009）


@runtime_checkable
class SearchPort(Protocol):
    def search(self, query: SearchQuery) -> SearchResult: ...
