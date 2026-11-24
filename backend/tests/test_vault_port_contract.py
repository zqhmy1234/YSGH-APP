"""VaultPort L2 contract test + 3 negative probes (design §3.4 rule 4).

Rules exercised:
  - DbVaultAdapter implements VaultPort (runtime_checkable Protocol)
  - content-level lock/unlock with server token, idempotent lock
  - locked_ids used as access-entry filter, not original-text encryption
  - negative probes: cross-user, forged token, forged content id
  - fail-closed: read_snapshot with a failing vault port returns zero assets
"""
from __future__ import annotations

import uuid

import pytest
from app.domain.memory.read_model import read_snapshot
from app.infra.vault import DbVaultAdapter, get_vault_port
from app.ports.ports_extra import VaultPort

pytestmark = pytest.mark.integration


def _content(db, user_id: str, text: str = "一段私密记忆"):
    from datetime import UTC, datetime

    from app.db.models import Content

    c = Content(
        id=str(uuid.uuid4()),
        user_id=user_id,
        content_type="text",
        text=text,
        taken_at=datetime.now(UTC),
        sensitive_status="正常",
        status="done",
    )
    db.add(c)
    db.commit()
    return c


def test_adapter_implements_vault_port(db_user):
    db, user = db_user
    assert isinstance(get_vault_port(db), VaultPort)


def test_lock_unlock_roundtrip_and_idempotency(db_user, profile_crypto_keys):
    db, user = db_user
    uid = str(user.id)
    c = _content(db, uid)
    port = DbVaultAdapter(db)
    first = port.lock(uid, c.id, note="私密")
    again = port.lock(uid, c.id)
    assert first["content_id"] == again["content_id"] == c.id  # 幂等
    assert c.id in port.locked_ids(uid)
    token = port.token(uid, c.id)
    assert port.unlock(uid, c.id, token) == "ok"
    assert c.id not in port.locked_ids(uid)
    assert port.unlock(uid, c.id, token) == "not_locked"  # 二次解锁无副作用


def test_list_returns_views_not_db_rows(db_user):
    db, user = db_user
    uid = str(user.id)
    _content(db, uid)
    c = _content(db, uid)
    DbVaultAdapter(db).lock(uid, c.id, note="备注")
    items = DbVaultAdapter(db).list(uid)
    assert len(items) == 1
    assert items[0].content_id == c.id and items[0].note == "备注"
    assert items[0].created_at  # schema 必填字段不能丢


# ---- 3 negative probes -------------------------------------------------- #
def test_negative_cross_user_cannot_unlock(db_user, make_user, profile_crypto_keys):
    """负向探针1：A 的令牌开不了 B 的锁，且 A 的令牌不给 B 的锁留痕。"""
    db, user = db_user
    other = make_user(db, "vault-contract-other")
    try:
        uid, oid = str(user.id), str(other.id)
        mine, foreign = _content(db, uid), _content(db, oid)
        port = DbVaultAdapter(db)
        port.lock(uid, mine.id)
        port.lock(oid, foreign.id)
        token_a = port.token(uid, mine.id)
        assert port.unlock(uid, foreign.id, token_a) != "ok"
        assert foreign.id in port.locked_ids(oid), "他人的锁不能被跨用户解锁"
    finally:
        db.delete(other)
        db.commit()


def test_negative_forged_token(db_user):
    """负向探针2：伪造/非 ASCII 令牌 → wrong_key，不抛 500。"""
    db, user = db_user
    uid = str(user.id)
    c = _content(db, uid)
    port = DbVaultAdapter(db)
    port.lock(uid, c.id)
    for bad in ("0" * 64, "🔑", "v1.bad.bad.bad"):
        assert port.unlock(uid, c.id, bad) == "wrong_key"
    assert c.id in port.locked_ids(uid)


def test_negative_forged_content_id(db_user):
    """负向探针3：畸形 content_id → 404，不把 UUID 转换异常升级成 500。"""
    from app.core.errors import ApiError

    db, user = db_user
    port = DbVaultAdapter(db)
    with pytest.raises(ApiError) as exc:
        port.lock(str(user.id), "not-a-uuid")
    assert exc.value.http == 404


def test_read_snapshot_fail_closed_on_vault_error(db_user):
    """保险箱读失败 ⇒ 记忆快照零 asset（fail-closed，不泄露锁定原文）。"""
    db, user = db_user
    uid = str(user.id)
    _content(db, uid)

    class BrokenPort:
        def locked_ids(self, user_id):
            raise RuntimeError("vault down")

    snap = read_snapshot(db, uid, vault_port=BrokenPort())  # type: ignore[arg-type]
    assert snap.asset_index == ()
