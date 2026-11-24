"""L0 infrastructure adapter for ConsentPort (L2 slice 1).

The implementation was moved here from ``services/consent.py`` — this is the
real logic, NOT a forwarding shell. ``DbConsentAdapter`` implements the L2
``ConsentPort`` protocol; the domain/L3 layers only ever see the protocol.

Design: docs/架构重构总计划_v3_20261123.md §2.2 (services → domain/+infra/),
§3.2 (ConsentPort get/set), §3.4 rule 3 (implementations live in infra/).
The port gains ``list`` because L3 /api/v1/trust needs the full consent sheet;
that extension is recorded in the design doc alongside this slice.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import ConsentGrant
from app.db.session import get_db
from app.ports.ports_extra import (
    CONSENT_SCOPES,
    VALID_CONSENT_SCOPES,
    ConsentGrantView,
    ConsentPort,
    ConsentState,
)
from app.services.audit import record_audit


def _require_scope(scope: str) -> None:
    if scope not in VALID_CONSENT_SCOPES:
        raise ValueError(f"未知用途 scope：{scope!r}；合法值：{sorted(VALID_CONSENT_SCOPES)}")


class DbConsentAdapter:
    """Persistence-backed ConsentPort. Session-bound per request via DI."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def get(self, user_id: str, scope: str) -> ConsentState:
        _require_scope(scope)
        row = self._db.execute(
            select(ConsentGrant).where(
                ConsentGrant.user_id == user_id, ConsentGrant.scope == scope
            )
        ).scalar_one_or_none()
        if row is None:
            return "not_granted"
        return "ok" if row.state == "granted" else "revoked"

    def is_granted(self, user_id: str, scope: str) -> bool:
        """Convenience for L3 consumption; only 'ok' passes."""
        return self.get(user_id, scope) == "ok"

    def set(
        self, user_id: str, scope: str, granted: bool, *, actor_id: str | None = None
    ) -> ConsentGrantView:
        """授予/撤回，返回与 get() 同语义的结构化视图（三态，不暴露 DB 原始态）。"""
        _require_scope(scope)
        row = self._db.execute(
            select(ConsentGrant).where(
                ConsentGrant.user_id == user_id, ConsentGrant.scope == scope
            )
        ).scalar_one_or_none()
        now = datetime.now(UTC)
        before = row.state if row is not None else None
        target = "granted" if granted else "revoked"

        def view(state: str, updated_at: Any) -> ConsentGrantView:
            # DB 原始态 granted/revoked → L2 三态 ok/revoked（与 get() 一致）
            return ConsentGrantView(
                scope=scope,
                label=CONSENT_SCOPES[scope],
                state="ok" if state == "granted" else "revoked",  # type: ignore[arg-type]
                granted=state == "granted",
                updated_at=updated_at,
            )

        if before == target:  # 幂等：状态未变不写行、不写审计
            return view(before, row.updated_at if row is not None else None)
        if row is None:
            row = ConsentGrant(user_id=user_id, scope=scope)
            self._db.add(row)
        if granted:
            row.state, row.granted_at, row.revoked_at = "granted", now, None
        else:
            # 撤回不倒流：只改状态，已生成内容不动（保留行以便审计）
            row.state, row.revoked_at = "revoked", now
        try:
            self._db.flush()
            record_audit(
                self._db, user_id,
                action="consent_grant" if granted else "consent_revoke",
                target=scope,
                detail={"label": CONSENT_SCOPES[scope]},
                actor_id=actor_id or user_id,
            )
            self._db.commit()
        except Exception:  # noqa: BLE001 —— 审计失败整体回滚，不留无审计的授权变更
            self._db.rollback()
            raise
        self._db.refresh(row)
        return view(row.state, row.updated_at)

    def list(self, user_id: str) -> tuple[ConsentGrantView, ...]:
        """5 项全列，含未表态（granted=False）——用户视角完整清单。"""
        rows = {
            r.scope: r
            for r in self._db.execute(
                select(ConsentGrant).where(ConsentGrant.user_id == user_id)
            ).scalars().all()
        }
        return tuple(
            ConsentGrantView(
                scope=scope,
                label=label,
                state=(rows[scope].state if scope in rows else "not_granted"),  # type: ignore[arg-type]
                granted=scope in rows and rows[scope].state == "granted",
                updated_at=rows[scope].updated_at if scope in rows else None,
            )
            for scope, label in CONSENT_SCOPES.items()
        )


def get_consent_port(db: Session = Depends(get_db)) -> ConsentPort:
    """FastAPI dependency provider — binds the request session to the port.

    L3 endpoints declare ``port: ConsentPort = Depends(get_consent_port)`` and
    never import the infra module or the DB session directly for consent.
    ``db`` must itself be a Depends, otherwise FastAPI treats Session as a
    query parameter and fails at route registration.
    """
    return DbConsentAdapter(db)


__all__ = ["DbConsentAdapter", "get_consent_port"]
