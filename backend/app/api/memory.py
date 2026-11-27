"""B5-02 internal memory read model endpoint.

Only the agent service token can call it. The endpoint never writes and never
returns ORM objects; ``unavailable`` is a 200 with an honest note, so the agent
can degrade instead of treating an empty list as "no memories".
"""

from __future__ import annotations

from dataclasses import asdict

from fastapi import Depends
from sqlalchemy.orm import Session

from app.api import make_router
from app.api.deps import agent_service_user
from app.db.models import User
from app.db.session import get_db
from app.domain.memory import compute_stats, narrative_snapshot_rows, unavailable_snapshot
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
    db: Session = Depends(get_db),
    consent: ConsentPort = Depends(get_consent_port),
    memory: MemoryPort = Depends(get_memory_port),
    user: User = Depends(agent_service_user),
):
    """One snapshot per turn, three honest states; no user id in the query."""
    # B6 用途授权：叙事记忆属 personalization 用途。默认不勾 ⇒ 未授权时只回
    # unavailable 快照，不泄露画像/叙事原文（与 profile/agent/digest 同口径）。
    if not consent.is_granted(str(user.id), "personalization"):
        return ApiResponse(data=_payload(unavailable_snapshot(
            user.id, note="consent_not_granted:personalization"
        )))
    try:
        snapshot = memory.read(str(user.id))
        stats = compute_stats(db, str(user.id))
        entries = narrative_snapshot_rows(db, str(user.id))
    except Exception as exc:  # noqa: BLE001 —— storage failure must be visible, not an empty list
        snapshot = unavailable_snapshot(user.id, note=f"store_error:{type(exc).__name__}")
        stats = None
        entries = []
    return ApiResponse(data=_payload(snapshot, stats=stats, entries=entries))


__all__ = ["router"]
