"""LifecyclePort L2 contract test + 3 negative probes (design §3.4 rule 4).

Rules exercised:
  - DbLifecycleAdapter implements LifecyclePort (runtime_checkable Protocol)
  - request_delete/restore return structured LifecycleReceipt (status +
    warnings + undo_until), not a lossy str/bool
  - purge_status derives from User.deleted_at (no fake async queue)
  - negative probes: forged user id, double delete, audit on both directions
"""
from __future__ import annotations

import uuid

import pytest
from app.infra.audit import AUDIT_ACTIONS
from app.infra.lifecycle import DbLifecycleAdapter, get_lifecycle_port
from app.ports.ports_extra import LifecyclePort, LifecycleReceipt

pytestmark = pytest.mark.integration


def test_adapter_implements_lifecycle_port(db_user):
    db, _ = db_user
    assert isinstance(get_lifecycle_port(db), LifecyclePort)


def test_request_delete_receipt_is_structured(db_user):
    db, user = db_user
    port = DbLifecycleAdapter(db)
    assert port.purge_status(str(user.id)) == "done"
    receipt = port.request_delete(str(user.id))
    assert isinstance(receipt, LifecycleReceipt)
    assert receipt.ok() and receipt.undo_until is not None
    assert port.purge_status(str(user.id)) == "scheduled"
    restored = port.restore(str(user.id))
    assert isinstance(restored, LifecycleReceipt) and restored.ok()
    assert port.purge_status(str(user.id)) == "done"


# ---- 3 negative probes -------------------------------------------------- #
def test_negative_forged_user_id(db_user):
    """负向探针1：伪造 user_id → failed receipt，不抛异常/不误删。"""
    db, _ = db_user
    port = DbLifecycleAdapter(db)
    receipt = port.request_delete(str(uuid.uuid4()))
    assert isinstance(receipt, LifecycleReceipt)
    assert not receipt.ok()
    assert port.purge_status(str(uuid.uuid4())) == "failed"


def test_negative_restore_without_pending_purge(db_user):
    """负向探针2：未注销却 restore → failed + warning，不静默成功。"""
    db, user = db_user
    receipt = DbLifecycleAdapter(db).restore(str(user.id))
    assert not receipt.ok()
    assert "no_pending_account_purge" in receipt.warnings


@pytest.mark.parametrize("direction", ["request_delete", "restore"])
def test_negative_audit_must_be_emitted(db_user, direction):
    """负向探针3：两个方向都必须留审计（白名单动作）。"""
    from app.db.models import AuditLog
    from sqlalchemy import select

    db, user = db_user
    uid = str(user.id)
    port = DbLifecycleAdapter(db)
    action = "account_purge_requested" if direction == "request_delete" else "account_restored"
    assert action in AUDIT_ACTIONS
    if direction == "restore":
        port.request_delete(uid)
    port.restore(uid) if direction == "restore" else port.request_delete(uid)
    rows = db.execute(
        select(AuditLog).where(AuditLog.user_id == uid, AuditLog.action == action)
    ).scalars().all()
    assert len(rows) >= 1, f"{action} 未落审计"
