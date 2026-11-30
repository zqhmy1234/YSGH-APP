"""#20 服务间事件检索契约（include_in_schema=False，仅 agent 消费）。

agent 侧原本没有任何事件概念（chat.py / external/agent.py 都不带 event_id），
用户问"上次那趟旅行"时只能靠记忆条目硬猜。这里给出**最小的定位契约**：
只回 event_id / 标题 / 开始时间 / 成员条数，足够模型把口语线索对到一个事件，
再按 event_id 去看条目；不回事件正文、不回成员原图。
"""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class AgentEventSummary(BaseModel):
    """一条事件的最小摘要（定位用，不是详情）。"""

    event_id: str
    title: str | None = None
    start_time: datetime | None = None
    item_count: int = 0
    # draft/confirmed 等：draft 是尚未确认的聚合结果，模型转述时要留余地。
    status: str | None = None


class AgentEventListOut(BaseModel):
    days: int
    total: int = 0
    items: list[AgentEventSummary] = Field(default_factory=list)
