"""SearchPort: one normalized query, three channels, one filter set.

契约修正（2026-11-25）：原 §3.2 的 dataclass SearchQuery/Hit/Result 是幻想——
字段与真实 pydantic 模型完全不同（缺 intent/offset/total/has_more/person_id），
rag 实现和 API 都用 schemas/search.py 的 pydantic 模型。把真源移到契约层
（L2），schemas/search.py 改为 re-export：API 向下依赖契约，方向正确。

Harness 接线（2026-11-25，T19/T20/T24，拍板 §32.3）：

* ``time_from/time_to`` **不再是 payload 硬过滤**：它们只是"时间窗口提示"，
  在 RRF 之后的列内精排阶段作为权重参与，时间窗外的旧事实必须仍在候选集中。
  pg_fallback / Recall Kernel 内不得出现对 taken_at 的 SQL 硬过滤。
* ``alternates`` 每个改写是**独立一票**（上限 6），不合并成单次查询。
* 结果三态 ``grounded/partial/empty``：任一通道失败 ⇒ ``partial`` + ``gap``；
  只有原文列确实查过才允许 ``empty``。
* 原文列 ``S1..``（``hits``）与摘要列 ``W1..``（``summaries``）独立排序、
  独立截断；双层 rerank 在 RRF **之后**做列内精排，不参与投票。
* ``degraded`` / ``unavailable`` 是 L2 端口历史状态，保留兼容；新消费方按
  ``status`` 的三态语义分支。
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Literal, Protocol, runtime_checkable

from pydantic import BaseModel, Field, model_validator

# ``degraded`` 为端口历史状态（见 test_l2_ports），三态为 harness 召回状态；
# 二者共存于同一 Literal 是为了让旧调用方与新契约共用一根 wire，不做双字段。
SearchStatus = Literal["grounded", "partial", "empty", "degraded", "unavailable"]
RecallStatus = Literal["grounded", "partial", "empty"]
SearchChannel = Literal["dense", "sparse", "keyword", "ledger", "time", "event", "unknown"]
MAX_ALTERNATES = 6


class SearchQuery(BaseModel):
    q: str = Field(..., min_length=1, max_length=200, description="描述性查询（自然语言）")
    # 检索意图（C 方案 2026-11-01 起生效）：auto=规则路由 / text=强制全量 / image=只回照片
    intent: Literal["auto", "text", "image"] = "auto"
    content_types: list[str] | None = None              # 过滤：photo/text/voice/article
    # 时间参数只作重排权重，不是候选硬过滤（T19）。窗口外的条目仍进候选集。
    time_from: datetime | None = None
    time_to: datetime | None = None
    place: str | None = None
    tag: str | None = None
    person_id: str | None = Field(None, max_length=64)  # 按人过滤（B5-03；空=不按人）
    limit: int = Field(10, ge=1, le=50)
    # 分页：offset 而非游标——结果按向量/重排分数排序，分数不是稳定主键
    offset: int = Field(0, ge=0, le=100, description="跳过排序结果的前 N 条（0=第一页）")

    # ---- harness Recall Kernel 扩展（全部可选，老调用方逐字不变） ----
    alternates: list[str] = Field(
        default_factory=list,
        description="查询改写；每个 alternate 独立一票，最多 6 个",
    )
    layers: list[str] = Field(
        default_factory=lambda: ["narrative", "fact_claim"],
        description="召回层：narrative=原文列 S / fact_claim=摘要列 W",
    )
    mode: Literal["evidence", "overview", "person", "time"] = "evidence"
    as_of: datetime | None = None
    event_from: date | None = None
    event_to: date | None = None
    # 敏感观察期已届满并于 2026-11-26 放行，敏感条目进入召回路径（T32）；
    # 回退=改回 observation。Literal 两个值都保留，保证一键回退不改消费侧。
    sensitivity_mode: Literal["observation", "enforced"] = "enforced"

    @model_validator(mode="before")
    @classmethod
    def _accept_shared_contract_aliases(cls, values: object) -> object:
        """兼容 shared/contracts.AgentSearchQuery 的字段名（B 链契约）。

        agent 侧历史 DTO 用 ``query/date_from/date_to``；本端口真源是
        ``q/time_from/time_to``。在入口做一次别名归一，避免两个进程各写一份
        映射、字段悄悄漂移。原字段优先，别名仅作补充。
        """
        if not isinstance(values, dict):
            return values
        data = dict(values)
        if not data.get("q") and data.get("query"):
            data["q"] = data["query"]
        if data.get("time_from") is None and data.get("date_from"):
            data["time_from"] = data["date_from"]
        if data.get("time_to") is None and data.get("date_to"):
            data["time_to"] = data["date_to"]
        return data

    @model_validator(mode="after")
    def _cap_alternates(self) -> SearchQuery:
        # 去空/去重/截断：每个 alternate 是一票，上限 6（拍板 §5.2）。
        seen: set[str] = set()
        cleaned: list[str] = []
        for text in self.alternates:
            token = (text or "").strip()
            if token and token not in seen:
                seen.add(token)
                cleaned.append(token)
        self.alternates = cleaned[:MAX_ALTERNATES]
        return self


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

    # ---- Recall Kernel 溯源字段（T20；均有默认值，老调用方不受影响） ----
    evidence_id: str = Field(default="", description="可回指原文的证据 id（message_id / entry_id）")
    channel: str = Field(default="", description="命中通道 dense/sparse/keyword/ledger/time")
    snippet: str = Field(default="", description="原文片段，供 SSE final 回指")
    cite_as: str = Field(default="", description="原文列 S1../摘要列 W1..")
    source_kind: str = Field(default="original", description="original=原文列 / summary=摘要列")
    entry_id: str = Field(default="", description="canonical memory entry id（m_<12hex>）")
    column: str = Field(default="S", description="所属列：S=原文 / W=摘要")
    rrf_score: float = 0.0
    rrf_rank: int = 0
    time_weight: float = 1.0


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

    # ---- harness 召回契约（T20/T22/T24；默认值保证老端点同构） ----
    status: SearchStatus = "grounded"
    # gap code 形如 "channel:dense:ConnectionError"；任一失败即 partial，绝不静默空
    gap: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list, description="gap 的兼容别名（shared 契约名）")
    clarify: str | None = Field(default=None, description="歧义查询的澄清问句（非硬猜/非空结果）")
    reason: str = ""
    summaries: list[SearchHit] = Field(default_factory=list, description="摘要列 W1..（独立排序截断）")
    layers: list[str] = Field(default_factory=list)
    trace: list[dict] = Field(default_factory=list)
    relaxed: bool = False
    event_hit_count: int = 0
    sensitive_filtered: bool = Field(default=False, description="T32 敏感观察期是否过滤了敏感层")


@runtime_checkable
class SearchPort(Protocol):
    def search(self, query: SearchQuery) -> SearchResult: ...


__all__ = [
    "MAX_ALTERNATES",
    "RecallStatus",
    "SearchChannel",
    "SearchHit",
    "SearchPort",
    "SearchQuery",
    "SearchResult",
    "SearchStatus",
]
