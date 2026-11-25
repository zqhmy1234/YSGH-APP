"""L3 agent-facing endpoints: profile digest, persons, echo candidates.

Plan §3.3 / 45 §6.1. All endpoints use ``agent_service_user`` (shared service
token + X-On-Behalf-Of) and are excluded from the public OpenAPI schema.
"""

from __future__ import annotations

import logging

from fastapi import Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api import make_router
from app.api.deps import agent_service_user
from app.api.rules.echo import peek_today_echo
from app.db.models import User, UserProfile
from app.db.session import get_db
from app.domain.person import PersonRuleError
from app.infra.consent import get_consent_port
from app.infra.person import get_person_port
from app.ports.person import PersonPort
from app.ports.ports_extra import ConsentPort
from app.schemas.agent_digest import (
    AgentDigestOut,
    AgentDigestSection,
    EchoAgentCandidate,
    EchoAgentRequest,
    EchoAgentResponse,
    MemoryWriteIn,
    MemoryWriteOut,
    PersonAgentCreate,
    PersonAgentOut,
)
from app.schemas.common import ApiResponse

logger = logging.getLogger(__name__)

router = make_router(prefix="/api/v1", tags=["agent-internal"])


def _person_out(row) -> PersonAgentOut:
    # L2 契约 DTO：person_id 是 str（不再是 ORM 的 UUID 列 .id）
    return PersonAgentOut(
        person_id=row.person_id,
        display_name=row.display_name,
        relation=row.relation,
        birth_date=row.birth_date,
        source=row.source,
        confidence=float(row.confidence or 1.0),
    )


@router.get(
    "/profile/agent/digest",
    response_model=ApiResponse[AgentDigestOut],
    include_in_schema=False,
)
def agent_profile_digest(
    person_id: str = Query(..., min_length=1, max_length=64),
    consent: ConsentPort = Depends(get_consent_port),
    db: Session = Depends(get_db),
    user: User = Depends(agent_service_user),
):
    """Return the 8-section projection in three honest states.

    ``insufficient_data`` and ``unavailable`` are 200 responses with an explicit
    status; only a missing service token is an error. This endpoint must never
    answer 4xx just because the user has no profile yet (45 §6.1).
    """
    from app.services.profile_digest import build_agent_digest

    # B6 用途授权：画像投影属 personalization 用途，未授权时不给 Agent 画像内容。
    # 默认不勾 ⇒ 存量用户升级后 Agent 暂时拿不到画像，须在设置里主动开启（产品拍板 2026-11-24）。
    if not consent.is_granted(str(user.id), "personalization"):
        return ApiResponse(data=AgentDigestOut(
            status="unavailable",
            text="用户未授权个性化画像用途",
            chars=0,
            sections=[],
        ))

    profile = db.execute(select(UserProfile).where(UserProfile.user_id == user.id)).scalar_one_or_none()
    digest = build_agent_digest(profile.dimensions if profile else None)
    return ApiResponse(
        data=AgentDigestOut(
            status=digest.status,
            text=digest.text,
            chars=digest.chars,
            sections=[AgentDigestSection(name=s.name, text=s.text) for s in digest.sections],
        )
    )


@router.post(
    "/persons/agent",
    response_model=ApiResponse[PersonAgentOut],
    include_in_schema=False,
)
def create_person_for_agent(
    req: PersonAgentCreate,
    consent: ConsentPort = Depends(get_consent_port),
    person_port: PersonPort = Depends(get_person_port),
    db: Session = Depends(get_db),
    user: User = Depends(agent_service_user),
):
    """Explicitly user-confirmed person creation.

    B5-03 forbids AI-inferred rows: the service accepts only
    ``user_confirmed|imported`` and never parses ``memories.people`` here.
    """
    # B6 用途授权：人物关系属 personalization 用途，未授权不得新建（与 list/digest 同闸）
    if not consent.is_granted(str(user.id), "personalization"):
        raise HTTPException(status_code=403, detail={"code": "CONSENT_REQUIRED",
                                                      "message": "未授权个性化画像用途"})
    try:
        row = person_port.create(
            str(user.id),
            display_name=req.display_name,
            idempotency_key=req.idempotency_key,
            relation=req.relation,
            birth_date=req.birth_date,
            notes=req.notes,
            epistemic="user_confirmed",
        )
    except PersonRuleError as exc:
        raise HTTPException(status_code=422, detail={"code": "PERSON_INVALID", "message": str(exc)}) from exc
    # B5-03 回填是 L3 业务规则（api/rules/person.py）——显式调用，规则可见。
    # savepoint 隔离：回填失败只回滚 savepoint，不撤销刚 flush 的 Person（审判 P0）。
    try:
        from app.api.rules.person import backfill_person_contents

        with db.begin_nested():
            backfill_person_contents(
                db,
                str(user.id),
                person_id=row.person_id,
                display_name=row.display_name,
            )
    except Exception:  # noqa: BLE001 —— 回填失败只回滚 savepoint，Person 保留
        logger.warning("B5-03 person backfill failed for person=%s", row.person_id, exc_info=True)
    db.commit()
    return ApiResponse(data=_person_out(row))


@router.post(
    "/echo/agent",
    response_model=ApiResponse[EchoAgentResponse],
    include_in_schema=False,
)
def echo_for_agent(
    req: EchoAgentRequest,
    db: Session = Depends(get_db),
    user: User = Depends(agent_service_user),
):
    """Read-only echo candidates for the agent's ECHO intent.

    2026-11-25：去掉未使用的 EchoPort 死注入——本端点走 L3 规则层
    (api/rules/echo.py::peek_today_echo) 直接编排 L0 数据原语，EchoPort
    只覆盖 dismiss/preferences 等数据操作，不覆盖候选判定（见契约说明）。


    Reuses the same selection rules as ``get_today_echo`` but via
    ``peek_today_echo``: no EchoHistory row and no message is written here.
    """
    result = peek_today_echo(db, str(user.id))
    items: list[EchoAgentCandidate] = []
    if result:
        items.append(
            EchoAgentCandidate(
                echo_id=str(result.get("fingerprint") or result.get("content_id") or "echo"),
                person_id=req.person_id,
                # peek_today_echo 返回 {content_id, text, taken_at, place, echo_date, fingerprint}，
                # 无 title/subtitle 字段（2026-11-24 审判修正：原 get("title"/"subtitle") 恒走 fallback）
                title=str(result.get("text") or "去年今天"),
                reason="anniversary",
                sensitivity="personal",
                score=0.8,
                why_now=str(result.get("echo_date") or "去年今天"),
            )
        )
    items = items[: req.limit]
    return ApiResponse(data=EchoAgentResponse(items=items, suppressed="" if items else "no_candidate"))


@router.post(
    "/memory/agent",
    response_model=ApiResponse[MemoryWriteOut],
    include_in_schema=False,
)
def write_memory_for_agent(
    req: MemoryWriteIn,
    db: Session = Depends(get_db),
    user: User = Depends(agent_service_user),
):
    """B5 合并：Agent 对话记忆写入 canonical 账本（替代旧的 V3 大 JSON 自写）。

    entry_id 由 agent 侧 ledger 生成（m_<12hex>），服务端原样采用——这样 agent
    的幂等键与 canonical 主键一致，重试不会写两条。

    **写入默认开、无 personalization 闸**：记用户自己的事是基础功能（consent.py
    模块契约明示「基础功能不是授权项」）。授权闸只管额外用途——agent 拿记忆做
    个性化回复（GET /memory/agent）仍受 personalization 约束。
    """
    from datetime import UTC, datetime

    from app.db.models.memory import MemoryEntry
    from app.infra.audit import record_audit

    existing = db.get(MemoryEntry, req.entry_id)
    if existing is not None:
        return ApiResponse(data=MemoryWriteOut(entry_id=req.entry_id, idempotent=True))

    valid = [e for e in req.evidence if isinstance(e, dict)
             and str(e.get("type") or "").strip() and str(e.get("id") or "").strip()]
    if not valid:
        return ApiResponse(data=MemoryWriteOut(
            entry_id=req.entry_id, status="rejected", reason="missing_evidence"))

    row = MemoryEntry(
        entry_id=req.entry_id,
        user_id=user.id,
        layer=req.layer,
        kind=req.kind,
        text=req.text,
        summary=req.summary,
        story_arc=req.story_arc,
        valid_from=req.valid_from or datetime.now(UTC).date(),
        evidence=valid,
        confidence=req.confidence,
        sensitivity=req.sensitivity,
        created_by="agent_merge",
    )
    try:
        db.add(row)
        record_audit(db, str(user.id), action="memory_written", target=req.entry_id)
        db.commit()
    except Exception:  # noqa: BLE001 —— 写入失败必须整体回滚，不留无审计的记忆
        db.rollback()
        raise
    return ApiResponse(data=MemoryWriteOut(entry_id=req.entry_id))


@router.delete(
    "/memory/agent/{entry_id}",
    response_model=ApiResponse[dict],
    include_in_schema=False,
)
def delete_memory_for_agent(
    entry_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(agent_service_user),
):
    """B5 合并：Agent purge 回写 canonical 账本，避免下次 hydrate 复活。

    删除用户自己的记忆与写入同属基础功能，默认开、无授权闸。
    """
    from app.db.models.memory import MemoryEntry

    row = db.get(MemoryEntry, entry_id)
    if row is None or str(row.user_id) != str(user.id):
        return ApiResponse(data={"entry_id": entry_id, "deleted": False})
    db.delete(row)
    db.commit()
    return ApiResponse(data={"entry_id": entry_id, "deleted": True})


@router.get(
    "/persons/agent",
    response_model=ApiResponse[list[PersonAgentOut]],
    include_in_schema=False,
)
def list_persons_for_agent(
    person_id: str = Query("", max_length=64),
    limit: int = Query(50, ge=1, le=100),
    consent: ConsentPort = Depends(get_consent_port),
    person_port: PersonPort = Depends(get_person_port),
    db: Session = Depends(get_db),
    user: User = Depends(agent_service_user),
):
    """List only live, user-confirmed persons for the on-behalf account."""
    # B6 用途授权：人物关系属 personalization 用途；未授权不返回任何 person。
    if not consent.is_granted(str(user.id), "personalization"):
        return ApiResponse(data=[])
    rows = person_port.list(str(user.id), limit=limit)
    # person_id 查询参数此前声明却未使用（审判 nail）：传入时只回该人。
    if person_id:
        rows = [r for r in rows if r.person_id == person_id or r.display_name == person_id]
    return ApiResponse(data=[_person_out(row) for row in rows])


@router.delete(
    "/persons/agent/{person_id}",
    response_model=ApiResponse[dict],
    include_in_schema=False,
)
def delete_person_for_agent(
    person_id: str,
    person_port: PersonPort = Depends(get_person_port),
    db: Session = Depends(get_db),
    user: User = Depends(agent_service_user),
):
    """Soft-delete and close content links; unknown/already deleted is 404."""
    if not person_port.soft_delete(str(user.id), person_id):
        raise HTTPException(status_code=404, detail={"code": "PERSON_NOT_FOUND", "message": "person not found"})
    db.commit()
    return ApiResponse(data={"person_id": person_id, "deleted": True})
