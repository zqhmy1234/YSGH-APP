"""ConsentPort L2 contract test + 3 negative probes (design §3.4 rule 4).

Rules exercised:
  - adapter implements ConsentPort (runtime_checkable Protocol)
  - get() three states: ok / not_granted / revoked
  - set() idempotent by (user, scope); revoke keeps the row (no time-travel)
  - negative probes: cross-user isolation, invalid scope, forged user id
"""
from __future__ import annotations

import uuid

import pytest
from app.infra.consent import DbConsentAdapter, get_consent_port
from app.main import app
from app.ports.ports_extra import VALID_CONSENT_SCOPES, ConsentPort
from app.services.audit import list_audit
from fastapi.testclient import TestClient

pytestmark = pytest.mark.integration


def test_adapter_implements_consent_port(db_user):
    db, user = db_user
    port = get_consent_port(db)
    assert isinstance(port, ConsentPort), "infra 适配器必须实现 L2 ConsentPort 契约"
    assert isinstance(port, DbConsentAdapter)


def test_get_three_states(db_user):
    db, user = db_user
    uid = str(user.id)
    port = DbConsentAdapter(db)
    assert port.get(uid, "model_training") == "not_granted"  # 无行 = 未表态
    port.set(uid, "model_training", True)
    assert port.get(uid, "model_training") == "ok"
    assert port.is_granted(uid, "model_training") is True
    port.set(uid, "model_training", False)
    assert port.get(uid, "model_training") == "revoked"
    assert port.is_granted(uid, "model_training") is False


def test_set_is_idempotent_and_audited(db_user):
    db, user = db_user
    uid = str(user.id)
    port = DbConsentAdapter(db)
    first = port.set(uid, "research_analysis", True)
    again = port.set(uid, "research_analysis", True)
    # 契约统一：set() 与 get() 同用三态（ok/revoked），不暴露 DB 原始态
    assert first.state == again.state == "ok"
    assert first.granted is True
    rows = [r for r in list_audit(db, uid, action="consent_grant")
            if (r.get("target") if isinstance(r, dict) else r.target) == "research_analysis"]
    assert len(rows) == 1, "重复授予不得重复记审计"


def test_list_covers_all_scopes(db_user):
    db, user = db_user
    items = DbConsentAdapter(db).list(str(user.id))
    assert {i.scope for i in items} == VALID_CONSENT_SCOPES
    assert all(i.label and i.granted is False for i in items)


# ---- 3 negative probes -------------------------------------------------- #
def test_negative_cross_user_isolation(db_user, make_user):
    """负向探针1：A 的授权不影响 B（跨用户隔离）。"""
    db, user = db_user
    other = make_user(db, "consent-port-other")
    try:
        port = DbConsentAdapter(db)
        port.set(str(user.id), "model_training", True)
        assert port.get(str(other.id), "model_training") == "not_granted"
    finally:
        db.delete(other)
        db.commit()


def test_negative_invalid_scope_rejected(db_user):
    """负向探针2：伪造 scope 被拒（白名单由契约层持有）。"""
    db, user = db_user
    port = DbConsentAdapter(db)
    with pytest.raises(ValueError, match="未知用途"):
        port.get(str(user.id), "train_my_data_please")
    with pytest.raises(ValueError, match="未知用途"):
        port.set(str(user.id), "ai_inferred_scope", True)


def test_negative_forged_user_id_isolated(db_user):
    """负向探针3：伪造 user_id 查不到他人授权（无 id 枚举泄露）。"""
    db, user = db_user
    port = DbConsentAdapter(db)
    port.set(str(user.id), "personalization", True)
    assert port.get(str(uuid.uuid4()), "personalization") == "not_granted"


def test_l3_endpoint_uses_injected_port(db_user, monkeypatch):
    """L3 只认注入的 port，不再直调 service（切片核心断言）。"""
    db, user = db_user
    from app.api import deps

    calls: list[tuple] = []

    class FakePort:
        def get(self, user_id, scope):
            calls.append(("get", user_id, scope))
            return "ok"

        def is_granted(self, user_id, scope):
            calls.append(("is_granted", user_id, scope))
            return True

        def set(self, user_id, scope, granted):
            calls.append(("set", user_id, scope, granted))

        def list(self, user_id):
            calls.append(("list", user_id))
            return ()

    fake = FakePort()
    app.dependency_overrides[get_consent_port] = lambda: fake
    app.dependency_overrides[deps.get_current_user] = lambda: user
    client = TestClient(app)
    try:
        r = client.get("/api/v1/trust/consents")
        assert r.status_code == 200
        assert ("list", str(user.id)) in calls, "L3 必须通过注入的 port 读授权"
    finally:
        app.dependency_overrides.clear()
