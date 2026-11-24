"""CrisisPort L2 contract test + 3 negative probes (design §3.4 rule 4).

Safety invariants (B7-04 / G8):
  - T2/T3 short-circuit before any agent call (no LLM, no role-card)
  - hotline number stays backend-only
  - record() failure returns record_status=failed; safety reply still goes out;
    never claims a human was contacted
"""
from __future__ import annotations

import pytest
from app.api.rules.crisis import RESOURCE_LINES, scan
from app.infra.crisis import DbCrisisAdapter, get_crisis_port
from app.ports.crisis import CrisisPort, CrisisSignal

pytestmark = pytest.mark.integration


def test_adapter_implements_crisis_port(db_user):
    db, _ = db_user
    assert isinstance(get_crisis_port(db), CrisisPort)
    assert not hasattr(CrisisPort, "scan"), "scan 是 L3 规则，不应在 Port 契约里"


def test_scan_levels_and_resources(db_user):
    db, _ = db_user
    assert scan("今天心情不错").level == "none"
    assert scan("我好累啊").level == "t1"
    assert scan("活着没有意义").level == "t2"
    t3 = scan("我不想活了")
    assert t3.level == "t3" and tuple(RESOURCE_LINES) == t3.resources


def test_record_success(db_user):
    from app.db.models.crisis import CrisisEvent
    from sqlalchemy import select

    db, user = db_user
    port = DbCrisisAdapter(db)
    sig = scan("我不想活了")
    rec = port.record(str(user.id), sig)
    assert rec.level == "t3" and rec.record_status == "recorded"
    row = db.execute(
        select(CrisisEvent).where(CrisisEvent.user_id == str(user.id))
    ).scalar_one()
    assert row.escalation_note == "agent_not_called"  # DB 留痕：不声称联系真人
    assert "12356" in (row.resource_given or "")


# ---- 3 negative probes -------------------------------------------------- #
def test_negative_none_not_recorded(db_user):
    """负向探针1：level=none 不写事件（not_applicable），不污染危机台账。"""
    from app.db.models.crisis import CrisisEvent
    from sqlalchemy import select

    db, user = db_user
    rec = DbCrisisAdapter(db).record(str(user.id), CrisisSignal(level="none"))
    assert rec.record_status == "not_applicable"
    assert db.execute(
        select(CrisisEvent).where(CrisisEvent.user_id == str(user.id))
    ).scalar_one_or_none() is None


def test_negative_db_failure_returns_failed_not_raises(db_user, monkeypatch):
    """负向探针2：落库失败 → record_status=failed，不抛异常阻断安全回复。"""
    db, user = db_user
    port = DbCrisisAdapter(db)
    original_add = db.add

    def boom(*args, **kwargs):
        raise RuntimeError("db down")

    monkeypatch.setattr(db, "add", boom)
    try:
        rec = port.record(str(user.id), CrisisSignal(level="t3", reason="test", resources=RESOURCE_LINES))
        assert rec.record_status == "failed" and rec.escalation_note == "db_write_failed"
    finally:
        monkeypatch.setattr(db, "add", original_add)


def test_negative_hotline_not_in_agent_package():
    """负向探针3：热线号码只存在于 backend，agent 包不得包含（G8）。"""
    from pathlib import Path

    backend_root = Path(__file__).resolve().parents[1]
    agent_root = backend_root.parent / "agent" / "src"
    hits = [
        str(p.relative_to(agent_root))
        for p in agent_root.rglob("*.py")
        if "12356" in p.read_text(encoding="utf-8", errors="ignore")
    ]
    assert not hits, f"agent 包出现热线号码（G8 违规）：{hits}"
