"""L0 infrastructure adapter for LifecyclePort (L2 slice 4).

Real implementation moved from ``services/b6_ports.py`` (DbLifecyclePort).
The domain purge policy (``app/domain/memory/purge.py``) stays in L1 — calling
it from infra is core-policy consumption, not a back-edge.

Contract corrections vs §3.2:
  - request_delete/restore return a structured LifecycleReceipt (status +
    warnings + undo_until), because L3 maps receipt.warnings to 410/409/500.
    The old str/bool return discarded that information.
  - purge_status takes user_id (not request_id), matching the actual account
    model (soft-delete + 30-day window, no async worker queue).
  - audit is emitted once here (the port is an independent entry point);
    the HTTP path no longer records it separately.
"""
from __future__ import annotations

from datetime import UTC, datetime
from typing import Literal

from fastapi import Depends
from sqlalchemy.orm import Session

from app.db.models import User
from app.db.session import get_db
from app.domain.memory.purge import account_undo_until, request_account_purge, restore_account_purge
from app.infra.audit import record_audit
from app.ports.ports_extra import LifecyclePort, LifecycleReceipt


class DbLifecycleAdapter:
    """Persistence-backed LifecyclePort. Session-bound per request via DI."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def _receipt(self, receipt) -> LifecycleReceipt:
        return LifecycleReceipt(
            status=receipt.status,
            warnings=tuple(receipt.warnings or ()),
            undo_until=receipt.undo_until,
            restored=bool(receipt.restored),
        )

    def request_delete(self, user_id: str) -> LifecycleReceipt:
        try:
            receipt = request_account_purge(self._db, user_id, actor_id=user_id)
            # 只在真实成功后留痕：失败 receipt 的用户可能不存在（伪造 id），
            # 无条件写审计会触发 audit_log.user_id 外键约束 → 500。
            if receipt.status == "done":
                record_audit(self._db, user_id, action="account_purge_requested", target="account")
                self._db.commit()
        except Exception:  # noqa: BLE001
            self._db.rollback()
            raise
        return self._receipt(receipt)

    def restore(self, user_id: str) -> LifecycleReceipt:
        try:
            receipt = restore_account_purge(self._db, user_id)
            if receipt.status == "done":
                record_audit(self._db, user_id, action="account_restored", target="account")
                self._db.commit()
        except Exception:  # noqa: BLE001
            self._db.rollback()
            raise
        return self._receipt(receipt)

    def purge_status(self, user_id: str) -> Literal["scheduled", "purging", "done", "failed"]:
        """从 User.deleted_at 实算：软删 + 30 天窗口，无异步 worker。"""
        user = self._db.get(User, user_id)
        if user is None:
            return "failed"
        if user.deleted_at is None:
            return "done"
        until = account_undo_until(user.deleted_at)
        if until.tzinfo is None:
            until = until.replace(tzinfo=UTC)
        return "scheduled" if until > datetime.now(UTC) else "purging"


def get_lifecycle_port(db: Session = Depends(get_db)) -> LifecyclePort:
    """FastAPI dependency provider — binds the request session to the port."""
    return DbLifecycleAdapter(db)


__all__ = ["DbLifecycleAdapter", "get_lifecycle_port"]
