"""B7-01: user-owned relationship choices.

``PUT`` is the only write path; the agent reads one snapshot per turn. There is no
process-global prompt mutation: ``ContextAssembler`` receives the snapshot and
renders the full relationship paragraph fresh.
"""

from __future__ import annotations

from fastapi import Body, Depends, HTTPException

from app.api import make_router
from app.api.deps import agent_service_user, get_current_user
from app.api.rules.persona import relationship_note
from app.db.models import User
from app.domain.persona import (
    RELATIONSHIP_QUESTIONS,
    ROLE_CARD_OPTIONS,
    YIGUANG_DISPLAY_NAME,
    YIGUANG_INTRO,
    YIGUANG_ROLE_ID,
    PersonaSnapshot,
    PersonaUpdate,
)
from app.infra.persona import get_persona_port
from app.ports.persona import PersonaPort
from app.schemas.common import ApiResponse
from app.schemas.persona import (
    PersonaChoiceQuestionOut,
    PersonaOptionsOut,
    PersonaOut,
    PersonaUpdateIn,
    RoleCardOptionOut,
)

router = make_router(prefix="/api/v1/persona", tags=["persona"])


def _ui_role_cards() -> tuple[dict[str, str], ...]:
    """六张既有卡 + 第七张忆光（用户拍板进选择列表）。

    忆光的人格片由 `PERSONA_CARDS` 单独构建（文案单一真源），这里只补 UI 展示用的
    三字段（role_id/display_name/intro）；`intro` 逐字取自原稿 002，不做改写。
    persona_prompt 仍不下发 UI，客户端契约（extra=forbid 三字段）保持不变。
    """
    return (
        *ROLE_CARD_OPTIONS,
        {
            "role_id": YIGUANG_ROLE_ID,
            "display_name": YIGUANG_DISPLAY_NAME,
            "intro": YIGUANG_INTRO,
        },
    )


_ALLOWED_ROLE_IDS = {item["role_id"] for item in _ui_role_cards()}


def _out(snapshot: PersonaSnapshot) -> PersonaOut:
    return PersonaOut(
        user_id=snapshot.user_id,
        choices=snapshot.choices,
        role_id=snapshot.role_id,
        version=snapshot.version,
        updated_at=snapshot.updated_at,
        source=snapshot.source,
        relationship_note=relationship_note(snapshot.choices),
    )


@router.get("/options", response_model=ApiResponse[PersonaOptionsOut])
def get_persona_options():
    """Full sentences, not internal labels: the client renders them verbatim."""
    return ApiResponse(
        data=PersonaOptionsOut(
            questions=tuple(
                PersonaChoiceQuestionOut(question=item["question"], options=item["options"])
                for item in RELATIONSHIP_QUESTIONS
            ),
            # persona_prompt 只进 prompt（经 chat_helpers），不暴露给 UI；
            # RoleCardOptionOut 保持 extra=forbid 的三字段契约不变。
            role_cards=tuple(
                RoleCardOptionOut(
                    role_id=item["role_id"],
                    display_name=item["display_name"],
                    intro=item["intro"],
                )
                for item in _ui_role_cards()
            ),
        )
    )


@router.get("", response_model=ApiResponse[PersonaOut])
def get_persona(
    port: PersonaPort = Depends(get_persona_port),
    user: User = Depends(get_current_user),
):
    """Missing row is a default snapshot with ``source=default``, never 404."""
    return ApiResponse(data=_out(port.snapshot(str(user.id))))


@router.put("", response_model=ApiResponse[PersonaOut])
def put_persona(
    payload: PersonaUpdateIn = Body(...),
    port: PersonaPort = Depends(get_persona_port),
    user: User = Depends(get_current_user),
):
    """Validate three choices and the selected person; one version bump."""
    if payload.role_id not in _ALLOWED_ROLE_IDS:
        raise HTTPException(status_code=400, detail="unknown role_id")
    update = PersonaUpdate(role_id=payload.role_id, **payload.choices.model_dump())
    snapshot = port.update(str(user.id), update)
    return ApiResponse(data=_out(snapshot))


@router.get("/agent", response_model=ApiResponse[PersonaOut], include_in_schema=False)
def get_persona_for_agent(
    port: PersonaPort = Depends(get_persona_port),
    user: User = Depends(agent_service_user),
):
    """L3 read for the agent; the shared service token selects the on-behalf user."""
    return ApiResponse(data=_out(port.snapshot(str(user.id))))


__all__ = ["router"]
