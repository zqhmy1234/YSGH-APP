"""T35 旧 memories → canonical memory_entries 回填的隔离测试。

纯函数用例（映射 / 幂等计划 / 双时间 / evidence / 未迁移字段）不碰数据库；
真库用例用 55432 的连接 + **事务回滚**隔离，绝不使用生产 407 行数据，也不写
旧表结构。默认连接串可被 DATABASE_URL 覆盖；连不上自动 skip。
"""
from __future__ import annotations

import importlib.util
import os
import re
import sys
import uuid
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy import text as sa_text
from sqlalchemy.orm import Session

BACKEND = Path(__file__).resolve().parents[1]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from scripts.backfill_memories import (  # noqa: E402
    UNMIGRATED_FIELDS,
    LegacyMemory,
    apply_plan,
    build_plan,
    entry_id_for_legacy,
    fetch_legacy_rows,
    load_existing_ids,
    map_legacy_row,
)

DEFAULT_DB = "postgresql+psycopg://postgres:local-v3-only@127.0.0.1:55432/yishu"


def _row(legacy_id: int = 42, user_id: str = "11111111-1111-1111-1111-111111111111", **kw) -> LegacyMemory:
    defaults = {
        "id": legacy_id,
        "user_id": user_id,
        "content": "去年在火锅店见面，这是原文",
        "created_at": datetime(2025, 1, 2, 3, 4, 5, tzinfo=UTC),
        "summary": "旧摘要",
        "updated_at": datetime(2025, 2, 3, 4, 5, 6, tzinfo=UTC),
    }
    defaults.update(kw)
    return LegacyMemory(**defaults)


# ---------------------------------------------------------------------------
# 1. 纯映射 / 计划（不依赖 DB）
# ---------------------------------------------------------------------------
def test_entry_id_is_deterministic_and_wire_shape():
    eid = entry_id_for_legacy("u-1", 42)
    assert re.fullmatch(r"m_[0-9a-f]{12}", eid)
    assert eid == entry_id_for_legacy("u-1", 42)
    assert eid != entry_id_for_legacy("u-2", 42)
    assert eid != entry_id_for_legacy("u-1", 43)


def test_mapping_keeps_dual_times_separate():
    row = _row()
    mapped = map_legacy_row(row)
    assert mapped["valid_from"] == row.created_at.date()
    assert mapped["recorded_at"] == row.updated_at
    assert mapped["valid_from"] != mapped["recorded_at"].date()

    # updated_at 缺失时回落 created_at，但不改变 valid_from 的语义
    fallback = map_legacy_row(_row(updated_at=None))
    assert fallback["recorded_at"] == row.created_at
    assert fallback["valid_from"] == row.created_at.date()


def test_mapping_evidence_is_honest_legacy_import_not_fabricated_message_id():
    from app.db.models.memory import MemoryEntry

    mapped = map_legacy_row(_row())
    evidence = mapped["evidence"]
    assert len(evidence) == 1
    assert evidence[0]["type"] == "legacy_import"
    assert evidence[0]["id"] == "memories:42"
    assert "message_id" not in str(evidence).lower()

    # canonical 的 as_agent_snapshot() 必须能给出非空 evidence_id
    row = MemoryEntry(**mapped)
    snapshot = row.as_agent_snapshot()
    assert snapshot["evidence_id"] == "memories:42"
    assert snapshot["evidence_id"]
    assert snapshot["valid_from"] == "2025-01-02"


def test_mapping_summary_truncated_sensitivity_normal_and_unmigrated_fields_declared():
    mapped = map_legacy_row(_row(summary="长" * 200))
    assert len(mapped["summary"]) == 120
    assert mapped["sensitivity"] == "normal"
    assert mapped["layer"] == "narrative" and mapped["kind"] == "episode"
    assert mapped["created_by"] == "legacy_backfill"
    for field in ("tags", "mood", "location", "people", "topics", "category_id",
                  "content_format", "importance", "content_hash", "dedup_bucket"):
        assert field in UNMIGRATED_FIELDS
        assert field not in mapped["evidence"][0]  # 不把未迁移字段塞进 evidence 造假


def test_plan_skips_existing_and_reports_per_user_distribution():
    uid = "11111111-1111-1111-1111-111111111111"
    other = "22222222-2222-2222-2222-222222222222"
    rows = [_row(1, uid), _row(2, uid), _row(3, other)]
    existing = {entry_id_for_legacy(uid, 1)}
    plan = build_plan(rows, existing)
    assert plan.total == 3
    assert len(plan.to_insert) == 2
    assert plan.skipped == [entry_id_for_legacy(uid, 1)]
    assert plan.per_user == {uid: 1, other: 1}
    assert "已存在跳过" in plan.as_report() and "未迁移字段" in plan.as_report()


def test_plan_detects_conflicts_and_invalid_rows():
    row = _row()
    plan = build_plan([row, row], set())
    assert len(plan.conflicts) == 1
    assert len(plan.to_insert) == 1
    bad = _row(user_id="")
    plan2 = build_plan([bad], set())
    assert len(plan2.invalid) == 1 and plan2.to_insert == []


# ---------------------------------------------------------------------------
# 2. 前向迁移 DDL（离线编译，不需要 DB）
# ---------------------------------------------------------------------------
def test_forward_migration_is_idempotent_and_contains_update():
    path = BACKEND / "migrations/versions/t35f1e2d3c4b5_ensure_change_log_op.py"
    spec = importlib.util.spec_from_file_location("t35_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    assert module.revision == "t35f1e2d3c4b5"
    assert module.down_revision == "b6d9e0f1a2b3"

    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    buf = StringIO()
    engine = create_engine("sqlite://")
    with engine.connect() as conn:
        ctx = MigrationContext.configure(conn, opts={"as_sql": True, "output_buffer": buf})
        module.upgrade.__globals__["op"] = Operations(ctx)
        module.upgrade()
    sql = buf.getvalue()
    assert "DROP CONSTRAINT IF EXISTS ck_memory_change_log_op" in sql
    assert "ADD CONSTRAINT ck_memory_change_log_op" in sql
    assert "'update'" in sql


# ---------------------------------------------------------------------------
# 3. 真库隔离用例（事务回滚，不触碰生产 407 行）
# ---------------------------------------------------------------------------
@pytest.fixture()
def isolated_db():
    url = os.environ.get("DATABASE_URL") or DEFAULT_DB
    engine = create_engine(url, connect_args={"connect_timeout": 3})
    try:
        with engine.connect() as conn:
            conn.execute(sa_text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 —— 环境缺失不是代码缺陷
        pytest.skip(f"真库不可用（{type(exc).__name__}），跳过 T35 真库用例")
        return
    with Session(engine) as db:
        yield db
        db.rollback()  # 所有插入（含 legacy 行与 canonical 行）绝不落库
    engine.dispose()


def test_apply_plan_is_idempotent_and_evidence_survives_roundtrip(isolated_db):
    from app.db.models import User
    from app.db.models.memory import MemoryEntry

    db = isolated_db
    uid = str(uuid.uuid4())
    created = datetime(2024, 6, 1, 10, 0, tzinfo=UTC)
    updated = datetime(2024, 7, 2, 11, 0, tzinfo=UTC)
    db.add(User(id=uid, phone=f"bku-{uuid.uuid4().hex[:8]}", status=1))
    for legacy_id in (990001, 990002):
        db.execute(
            sa_text(
                "INSERT INTO memories (id, content, importance, created_at, user_id, summary, updated_at) "
                "VALUES (:id, :content, 1, :created, :uid, :summary, :updated)"
            ),
            {"id": legacy_id, "content": f"回填探针 {legacy_id}", "created": created,
             "uid": uid, "summary": "探针摘要", "updated": updated},
        )
    db.flush()

    # 只处理该临时用户，绝不读/写生产 407 行
    rows = fetch_legacy_rows(db, user_id=uid)
    assert len(rows) == 2
    candidates = [entry_id_for_legacy(r.user_id, r.id) for r in rows]
    plan = build_plan(rows, load_existing_ids(db, candidates))
    assert len(plan.to_insert) == 2
    assert apply_plan(db, plan) == 2

    # 重跑：同 entry_id 全跳过，不产生第二行
    retry = build_plan(rows, load_existing_ids(db, candidates))
    assert retry.to_insert == [] and len(retry.skipped) == 2
    assert apply_plan(db, retry) == 0

    entries = db.execute(
        select(MemoryEntry).where(MemoryEntry.user_id == uid)
    ).scalars().all()
    assert len(entries) == 2
    for entry in entries:
        assert entry.evidence[0]["type"] == "legacy_import"
        assert entry.evidence[0]["id"].startswith("memories:99")
        assert entry.as_agent_snapshot()["evidence_id"].startswith("memories:99")
        assert entry.valid_from == created.date()
        assert entry.recorded_at == updated
        assert entry.sensitivity == "normal"
