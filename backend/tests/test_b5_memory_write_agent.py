"""B5 merge: POST /api/v1/memory/agent writes canonical memory under B6 consent gate."""
from __future__ import annotations

import pytest
from app.db.models.memory import MemoryChangeLog, MemoryEntry
from app.main import app
from fastapi.testclient import TestClient
from sqlalchemy import select

pytestmark = pytest.mark.integration

AGENT_TOKEN = "test-agent-token-b5"  # noqa: S105 - test stub


@pytest.fixture()
def ctx(db_user, monkeypatch):
    db, user = db_user
    uid = str(user.id)
    monkeypatch.setenv("AGENT_SERVICE_TOKEN", AGENT_TOKEN)
    from app.api import deps as deps_mod
    monkeypatch.setattr(deps_mod.settings, "agent_service_token", AGENT_TOKEN, raising=False)
    return db, user, uid


def _client(user, token=AGENT_TOKEN):
    c = TestClient(app)
    c.headers.update({"X-Agent-Token": token, "X-On-Behalf-Of": str(user.id)})
    return c


def _payload(eid="m_abc123abcdef", text="合并记忆"):
    return {
        "entry_id": eid, "person_id": "p1", "text": text,
        "evidence": [{"type": "agent_evidence", "id": "e1"}],
    }


def test_write_is_on_by_default_without_consent(ctx):
    """写自己的记忆是基础功能：无需授权、默认开（用户拍板 2026-11-24）。"""
    db, user, uid = ctx
    c = _client(user)
    r = c.post("/api/v1/memory/agent", json=_payload("m_111111111111"))
    assert r.status_code == 200, r.text[:200]
    assert db.get(MemoryEntry, "m_111111111111") is not None


def test_write_persists_canonical_row(ctx):
    db, user, uid = ctx
    r = _client(user).post("/api/v1/memory/agent", json=_payload("m_222222222222", "授权后写入"))
    assert r.status_code == 200, r.text[:200]
    row = db.get(MemoryEntry, "m_222222222222")
    assert row is not None and row.text == "授权后写入"
    assert str(row.user_id) == uid
    assert row.created_by == "agent_merge"


def test_write_is_idempotent_by_entry_id(ctx):
    db, user, uid = ctx
    c = _client(user)
    first = c.post("/api/v1/memory/agent", json=_payload("m_333333333333"))
    second = c.post("/api/v1/memory/agent", json=_payload("m_333333333333", "不同正文"))
    assert first.status_code == second.status_code == 200
    assert second.json()["data"]["idempotent"] is True
    row = db.get(MemoryEntry, "m_333333333333")
    assert row.text == "合并记忆", "重试不得覆盖已有记忆"


def test_write_rejects_empty_evidence(ctx):
    """证据铁律：空 evidence 是业务拒绝（200 + status=rejected），不是 schema 422。

    T17/拍板 §32.1 后 evidence 改成 ``list[dict]`` 默认空、由端点做语义校验；
    422 只保留给 entry_id 形状错 / text 空 / 未知字段 / 批次>100。
    """
    db, user, uid = ctx
    payload = _payload("m_444444444444")
    payload["evidence"] = []
    r = _client(user).post("/api/v1/memory/agent", json=payload)
    assert r.status_code == 200, r.text[:200]
    data = r.json()["data"]
    assert data["status"] == "rejected"
    assert data["reason"] == "evidence_required"
    assert data["written"] == 0
    assert db.get(MemoryEntry, "m_444444444444") is None


def test_write_rejects_malformed_entry_id(ctx):
    db, user, uid = ctx
    r = _client(user).post("/api/v1/memory/agent", json=_payload("bad-id"))
    assert r.status_code == 422


def test_write_rejects_unknown_kind(ctx):
    db, user, uid = ctx
    payload = _payload("m_555555555555")
    payload["kind"] = "ai_inferred"
    r = _client(user).post("/api/v1/memory/agent", json=payload)
    assert r.status_code == 422


def test_write_audits_each_success(ctx):
    db, user, uid = ctx
    c = _client(user)
    c.post("/api/v1/memory/agent", json=_payload("m_666666666666"))
    from app.infra.audit import list_audit
    rows = list_audit(db, uid, action="memory_written")
    assert any((r.get("target") if isinstance(r, dict) else r.target) == "m_666666666666" for r in rows)


def test_cross_user_entry_id_cannot_overwrite(ctx, make_user):
    db, user, uid = ctx
    other = make_user(db, "b5-write-other")
    try:
        c = _client(user)
        r = c.post("/api/v1/memory/agent", json=_payload("m_777777777777", "属于user1"))
        assert r.status_code == 200
        # B 用户拿同一 entry_id 请求 → 幂等返回，不得改写 A 的行
        other_client = TestClient(app)
        other_client.headers.update({"X-Agent-Token": AGENT_TOKEN, "X-On-Behalf-Of": str(other.id)})
        r2 = other_client.post("/api/v1/memory/agent", json=_payload("m_777777777777", "属于user2"))
        assert r2.status_code == 200
        row = db.get(MemoryEntry, "m_777777777777")
        assert row.text == "属于user1" and str(row.user_id) == uid
    finally:
        db.delete(other)
        db.commit()


def test_purge_deletes_canonical_row(ctx):
    """T13/拍板 §32.2：purge 是**软删除**，关闭 valid_to 并保留审计行。

    旧断言要求物理删除，与「修正优先 + change log 可回滚」冲突；原行必须留下，
    否则下次 hydrate 看不到替代链、审计也断。
    """
    db, user, uid = ctx
    c = _client(user)
    eid = "m_888888888888"
    assert c.post("/api/v1/memory/agent", json=_payload(eid)).status_code == 200
    assert db.get(MemoryEntry, eid) is not None
    r = c.delete(f"/api/v1/memory/agent/{eid}")
    assert r.status_code == 200 and r.json()["data"]["deleted"] is True
    data = r.json()["data"]
    assert data["soft"] is True
    assert data["valid_to"], "软删除必须回 valid_to"
    assert data["superseded_by"] is None
    row = db.get(MemoryEntry, eid)
    assert row is not None, "物理行必须保留供审计/回滚"
    assert row.valid_to is not None


def test_delete_is_on_by_default_without_consent(ctx):
    """删自己的记忆与写入同属基础功能，默认开。"""
    db, user, uid = ctx
    r = _client(user).delete("/api/v1/memory/agent/m_999999999999")
    assert r.status_code == 200


def test_delete_foreign_entry_is_noop(ctx, make_user):
    db, user, uid = ctx
    other = make_user(db, "b5-del-other")
    try:
        eid = "m_aaaaaaaaaaaa"
        _client(user).post("/api/v1/memory/agent", json=_payload(eid, "属于user1"))
        other_client = TestClient(app)
        other_client.headers.update({"X-Agent-Token": AGENT_TOKEN, "X-On-Behalf-Of": str(other.id)})
        r = other_client.delete(f"/api/v1/memory/agent/{eid}")
        assert r.status_code == 200 and r.json()["data"]["deleted"] is False
        assert db.get(MemoryEntry, eid) is not None, "不能删除他人的记忆"
    finally:
        db.delete(other)
        db.commit()


# ---------------------------------------------------------------------------
# T17b 显式摘要更新：不带 op 的请求仍是幂等 no-op；带 op 才允许改 summary。
# ---------------------------------------------------------------------------
def test_update_summary_explicit_changes_summary_and_logs_op(ctx):
    db, user, uid = ctx
    eid = "m_bbbbbbbbbbbb"
    payload = _payload(eid, "原文不可改")
    payload["summary"] = "旧摘要"
    assert _client(user).post("/api/v1/memory/agent", json=payload).status_code == 200
    row = db.get(MemoryEntry, eid)
    assert row.summary == "旧摘要"
    valid_from_before = row.valid_from

    # 自报 evidence + 试图改正文：两者都必须被忽略，只改 summary。
    r = _client(user).post("/api/v1/memory/agent", json={
        "entry_id": eid,
        "op": "update_summary",
        "summary": "新摘要",
        "text": "试图覆盖正文",
        "evidence": [{"type": "llm_self_report", "id": "fake"}],
        "operation_id": "op-summary-1",
    })
    assert r.status_code == 200, r.text[:300]
    data = r.json()["data"]
    assert data["status"] == "updated", data
    assert data["results"][0]["status"] == "updated"
    assert data["results"][0]["evidence_reused"] is True

    db.expire_all()
    row = db.get(MemoryEntry, eid)
    assert row.summary == "新摘要"
    assert row.text == "原文不可改", "摘要更新不得覆盖正文"
    assert row.valid_from == valid_from_before, "valid_from 不得被更新"
    assert row.recorded_at is not None, "recorded_at 必须保留/更新"

    logs = db.execute(
        select(MemoryChangeLog).where(
            MemoryChangeLog.user_id == uid,
            MemoryChangeLog.entry_id == eid,
        )
    ).scalars().all()
    assert any(x.op == "update" and x.after == "新摘要" and x.before == "旧摘要" for x in logs), \
        "应用必须写 op='update' 的 change log"

    # 同批次重跑收敛为 idempotent，不重复更新。
    r2 = _client(user).post("/api/v1/memory/agent", json={
        "entry_id": eid, "op": "update_summary", "summary": "新摘要",
        "operation_id": "op-summary-1",
    })
    assert r2.json()["data"]["status"] == "idempotent", r2.text[:300]


def test_update_summary_without_op_is_idempotent_noop(ctx):
    db, user, uid = ctx
    eid = "m_cccccccccccc"
    payload = _payload(eid, "正文保持")
    payload["summary"] = "原始摘要"
    assert _client(user).post("/api/v1/memory/agent", json=payload).status_code == 200

    # 不带 op 的同 entry_id 请求：旧语义原样保留——不覆盖任何字段。
    r = _client(user).post("/api/v1/memory/agent", json={
        "entry_id": eid, "summary": "偷偷改摘要", "text": "偷偷改正文",
        "evidence": [{"type": "user_statement", "id": "x"}],
    })
    assert r.status_code == 200, r.text[:300]
    assert r.json()["data"]["status"] == "idempotent"
    db.expire_all()
    row = db.get(MemoryEntry, eid)
    assert row.summary == "原始摘要"
    assert row.text == "正文保持"


def test_update_summary_foreign_entry_rejected(ctx, make_user):
    db, user, uid = ctx
    other = make_user(db, "b5-update-other")
    try:
        eid = "m_dddddddddddd"
        payload = _payload(eid, "属于 user1")
        payload["summary"] = "原摘要"
        assert _client(user).post("/api/v1/memory/agent", json=payload).status_code == 200

        other_client = TestClient(app)
        other_client.headers.update({"X-Agent-Token": AGENT_TOKEN, "X-On-Behalf-Of": str(other.id)})
        r = other_client.post("/api/v1/memory/agent", json={
            "entry_id": eid, "op": "update_summary", "summary": "越权改摘要",
            "operation_id": "op-foreign",
        })
        assert r.status_code == 200, r.text[:300]
        data = r.json()["data"]
        assert data["status"] == "rejected"
        assert data["results"][0]["reason"] == "foreign_entry"

        db.expire_all()
        row = db.get(MemoryEntry, eid)
        assert row.summary == "原摘要" and row.text == "属于 user1"
    finally:
        db.delete(other)
        db.commit()
