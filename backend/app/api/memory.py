"""B5-02 internal memory read model endpoint.

Only the agent service token can call it. The endpoint never writes and never
returns ORM objects; ``unavailable`` is a 200 with an honest note, so the agent
can degrade instead of treating an empty list as "no memories".
"""

from __future__ import annotations

from dataclasses import asdict

from fastapi import Depends, Query
from sqlalchemy.orm import Session

from app.api import make_router
from app.api.deps import agent_service_user
from app.db.models import User
from app.db.session import get_db
from app.domain.memory import compute_stats, narrative_snapshot_rows, unavailable_snapshot
from app.domain.trust.consent_gate import evaluate
from app.infra.consent import get_consent_port
from app.infra.memory import get_memory_port
from app.ports.memory import MemoryPort
from app.ports.ports_extra import ConsentPort
from app.schemas.common import ApiResponse

router = make_router(prefix="/api/v1/memory", tags=["agent-internal"])


def _payload(snapshot, *, stats=None, entries: list[dict] | None = None) -> dict:
    """Snapshot → JSON-safe wire dict（T16 补 stats + 完整 narrative rows）。

    ``narrative`` 是历史精简视图，保持不变；``entries`` 是给 B 链
    `get_recent_memories` 的完整字段版（含双时间、evidence_id、sensitivity）。
    ``stats`` 给 `get_memory_stats`，与列表同源，避免两处口径分裂。
    """
    data = asdict(snapshot)
    # JSON-safe tuples for FastAPI; dataclasses.asdict keeps nested tuples.
    data["narrative"] = [
        {
            "entry_id": item["entry_id"],
            "text": item["text"],
            "evidence": list(item["evidence"]),
            "valid_from": item["valid_from"],
            "story_arc": item["story_arc"],
        }
        for item in data["narrative"]
    ]
    data["corrections"] = [dict(item) for item in data["corrections"]]
    data["asset_index"] = [dict(item) for item in data["asset_index"]]
    data["entries"] = list(entries or [])
    if stats is not None:
        data["stats"] = stats.as_dict()
    else:
        # 未授权 / 存储异常路径：显式 unavailable，不返回伪全 0 的"空账本"。
        data["stats"] = {
            "status": "unavailable" if snapshot.status == "unavailable" else snapshot.status,
            "total_entries": 0,
            "active_entries": 0,
            "narrative_count": 0,
            "fact_claim_count": 0,
            "corrections": 0,
            "assets": 0,
            "earliest_valid_from": "",
            "latest_recorded_at": "",
        }
    return data


@router.get("/agent", response_model=ApiResponse[dict], include_in_schema=False)
def get_memory_for_agent(
    # #46：entries 与 narrative 快照的条数此前被写死（read model 恒定 5 条），
    # 而 agent 工具 `get_recent_memories` 的 limit 上限是 100 —— 两层口径对不上，
    # 调用方要 100 条实际只拿到 5 条。这里把上限显式开放到与工具层一致；
    # `read_snapshot()`（每轮注入的 narrative 快照）仍固定 NARRATIVE_LIMIT=5，
    # 避免单轮 prompt 无条件变长。
    #
    # 默认值保持 5（历史口径）：不传 limit 的调用方是 save_memory 的判重预检
    # 与 get_memory_stats，把默认值抬到 20 会扩大前缀判重的命中面，属于另一类
    # 行为变化。要更多条数的调用方必须显式传 1-100。
    limit: int = Query(5, ge=1, le=100, description="entries 返回条数上限（1-100，默认 5）"),
    db: Session = Depends(get_db),
    consent: ConsentPort = Depends(get_consent_port),
    memory: MemoryPort = Depends(get_memory_port),
    user: User = Depends(agent_service_user),
):
    """One snapshot per turn, three honest states; no user id in the query."""
    # B6 用途授权：叙事记忆属 personalization 用途。默认不勾 ⇒ 未授权时只回
    # unavailable 快照，不泄露画像/叙事原文（与 profile/agent/digest 同口径）。
    # 走统一 gate evaluate：SCOPE_STATUS.enforced 参与判定，不再只读 is_granted。
    decision = evaluate(consent, str(user.id), "personalization")
    if decision.enforced and not decision.granted:
        return ApiResponse(data=_payload(unavailable_snapshot(
            user.id, note="consent_not_granted:personalization"
        )))
    try:
        snapshot = memory.read(str(user.id))
        stats = compute_stats(db, str(user.id))
        entries = narrative_snapshot_rows(db, str(user.id), limit=limit)
    except Exception as exc:  # noqa: BLE001 —— storage failure must be visible, not an empty list
        snapshot = unavailable_snapshot(user.id, note=f"store_error:{type(exc).__name__}")
        stats = None
        entries = []
    return ApiResponse(data=_payload(snapshot, stats=stats, entries=entries))


__all__ = ["router"]
