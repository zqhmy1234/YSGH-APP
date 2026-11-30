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


# ---------------------------------------------------------------------------
# #46 GET /memory/agent 的 entries 条数可配（1-100），不再恒为 5 条。
# ---------------------------------------------------------------------------
def _seed_narrative(db, uid: str, n: int) -> None:
    """构造 n 条 active narrative 行（recorded_at 递增，保证排序稳定）。"""
    from datetime import UTC, date, datetime, timedelta

    for i in range(n):
        db.add(MemoryEntry(
            entry_id=f"m_{i:012x}",
            user_id=uid,
            layer="narrative",
            kind="episode",
            text=f"第{i}条叙事",
            summary=f"第{i}条",
            valid_from=date(2026, 1, 1) + timedelta(days=i),
            recorded_at=datetime(2026, 1, 1, tzinfo=UTC) + timedelta(days=i),
            evidence=[{"type": "agent_evidence", "id": f"e{i}"}],
        ))
    db.commit()


def test_read_agent_limit_param_returns_more_than_five(ctx):
    """#46：limit=100 时必须能拿到 >5 条——旧实现被 read model 恒定截成 5 条。

    同时验证参数真的生效（limit=2 只回 2 条），避免"只是把上限调大、参数被忽略"。
    """
    from app.infra.consent import DbConsentAdapter

    db, user, uid = ctx
    DbConsentAdapter(db).set(uid, "personalization", True)
    _seed_narrative(db, uid, 8)
    c = _client(user)

    wide = c.get("/api/v1/memory/agent", params={"limit": 100})
    assert wide.status_code == 200, wide.text[:200]
    data = wide.json()["data"]
    assert len(data["entries"]) == 8, "limit=100 时不得再被恒定 5 条截断"
    # narrative 快照仍是旧的固定条数（5），不进 prompt 的 entries 才放宽。
    assert len(data["narrative"]) <= 5

    narrow = c.get("/api/v1/memory/agent", params={"limit": 2})
    assert narrow.status_code == 200
    assert len(narrow.json()["data"]["entries"]) == 2

    # 越界由 FastAPI 拦下（422），不允许一次拉无限条。
    assert c.get("/api/v1/memory/agent", params={"limit": 101}).status_code == 422
    assert c.get("/api/v1/memory/agent", params={"limit": 0}).status_code == 422


def test_read_agent_default_limit_keeps_legacy_five(ctx):
    """不传 limit 时仍是历史口径 5 条：判重预检/统计的回看窗口不能被悄悄放大。"""
    from app.infra.consent import DbConsentAdapter

    db, user, uid = ctx
    DbConsentAdapter(db).set(uid, "personalization", True)
    _seed_narrative(db, uid, 8)
    data = _client(user).get("/api/v1/memory/agent").json()["data"]
    assert len(data["entries"]) == 5, "默认必须保持 5 条（#46 只放开显式传参的上限）"


# ---------------------------------------------------------------------------
# #55 纠正旧记忆：save 带 supersedes，写新行 + 关旧行必须同一事务。
# ---------------------------------------------------------------------------
def _supersede_payload(old_id: str, new_id: str = "m_e10000000001", text: str = "纠正后的事实"):
    payload = _payload(new_id, text)
    payload["supersedes"] = old_id
    return payload


def test_supersedes_writes_new_and_closes_old_in_one_call(ctx):
    """一次调用完成纠正：新行存在、旧行 valid_to + superseded_by 都写上了。"""
    db, user, uid = ctx
    c = _client(user)
    old_id = "m_e00000000001"
    assert c.post("/api/v1/memory/agent", json=_payload(old_id, "我养了一只猫")).status_code == 200

    r = c.post("/api/v1/memory/agent", json=_supersede_payload(old_id))
    assert r.status_code == 200, r.text[:300]
    data = r.json()["data"]
    assert data["status"] == "ok"
    assert data["results"][0]["superseded"] is True

    db.expire_all()
    old = db.get(MemoryEntry, old_id)
    new = db.get(MemoryEntry, "m_e10000000001")
    assert new is not None and new.text == "纠正后的事实"
    assert old.valid_to is not None, "旧条目必须被关闭，否则两条并存"
    assert old.superseded_by == "m_e10000000001", "必须留替代链"
    assert old.text == "我养了一只猫", "旧行正文不可被改写（可追溯）"

    logs = db.execute(
        select(MemoryChangeLog).where(
            MemoryChangeLog.user_id == uid, MemoryChangeLog.entry_id == old_id,
        )
    ).scalars().all()
    assert any(x.op == "supersede" and x.after == "m_e10000000001" for x in logs), \
        "必须写 op='supersede' 的应用侧 change log"


def test_supersedes_unknown_old_id_rejects_whole_batch(ctx):
    """旧 id 不存在 ⇒ 整笔 rejected，新行一行都不能落库（不能静默成功）。"""
    db, user, uid = ctx
    r = _client(user).post(
        "/api/v1/memory/agent", json=_supersede_payload("m_ffffffffffff")
    )
    assert r.status_code == 200, r.text[:300]
    data = r.json()["data"]
    assert data["status"] == "rejected" and data["reason"] == "supersedes_rejected"
    assert data["results"][0]["reason"] == "supersedes_not_found"
    assert data["written"] == 0
    db.expire_all()
    assert db.get(MemoryEntry, "m_e10000000001") is None, "被拒绝时不得留下新行"


def test_supersedes_foreign_old_id_rejected(ctx, make_user):
    """旧 id 属于别人 ⇒ rejected（不能借纠正之名改他人记忆）。"""
    db, user, uid = ctx
    other = make_user(db, "b5-supersede-other")
    try:
        other_client = TestClient(app)
        other_client.headers.update({"X-Agent-Token": AGENT_TOKEN, "X-On-Behalf-Of": str(other.id)})
        old_id = "m_e20000000001"
        assert other_client.post("/api/v1/memory/agent", json=_payload(old_id, "别人的记忆")).status_code == 200

        r = _client(user).post("/api/v1/memory/agent", json=_supersede_payload(old_id))
        assert r.status_code == 200, r.text[:300]
        data = r.json()["data"]
        assert data["status"] == "rejected"
        assert data["results"][0]["reason"] == "supersedes_foreign_entry"
        db.expire_all()
        row = db.get(MemoryEntry, old_id)
        assert row.valid_to is None and row.superseded_by is None, "他人记忆不得被关闭"
        assert db.get(MemoryEntry, "m_e10000000001") is None
    finally:
        db.delete(other)
        db.commit()


def test_supersedes_already_closed_is_rejected(ctx):
    """旧条目已被关闭过 ⇒ 显式 rejected，避免二次关闭把 valid_to 越写越乱。"""
    db, user, uid = ctx
    c = _client(user)
    old_id = "m_e30000000001"
    assert c.post("/api/v1/memory/agent", json=_payload(old_id, "会被关掉的事实")).status_code == 200
    assert c.delete(f"/api/v1/memory/agent/{old_id}").status_code == 200

    r = c.post("/api/v1/memory/agent", json=_supersede_payload(old_id))
    assert r.status_code == 200
    assert r.json()["data"]["results"][0]["reason"] == "supersedes_already_closed"
    db.expire_all()
    assert db.get(MemoryEntry, "m_e10000000001") is None


def test_supersede_failure_rolls_back_whole_write(ctx, monkeypatch):
    """关旧行失败 ⇒ 新行也不能留下（同事务），旧行 valid_to 保持为空。"""
    import app.api.agent_profile as agent_profile_api

    db, user, uid = ctx
    c = _client(user)
    old_id = "m_e40000000001"
    assert c.post("/api/v1/memory/agent", json=_payload(old_id, "旧事实")).status_code == 200

    def _boom(*_args, **_kwargs):
        raise RuntimeError("close_superseded boom")

    monkeypatch.setattr(agent_profile_api, "close_superseded", _boom)
    with pytest.raises(RuntimeError):
        c.post("/api/v1/memory/agent", json=_supersede_payload(old_id))

    db.expire_all()
    assert db.get(MemoryEntry, "m_e10000000001") is None, "关旧行失败时新行必须一起回滚"
    assert db.get(MemoryEntry, old_id).valid_to is None, "旧行不能被留在已关闭状态"
