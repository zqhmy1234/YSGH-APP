"""A4 `search_memories` 合规必测（承诺稿 v2:77 点名要求）：

  「④ 未授权用户 → 拿不到敏感记忆（合规必测）」

为什么单独成文件：承诺稿把这条列为 A4 的必测项，但既有 agent 测试里零命中
（我 2026-11-28 逐项核对确认）。agent 侧 `search_memories` 走 HTTP 到后端
`POST /api/v1/search/agent`，归属由 `agent_service_user` + `RecallKernel(user_id=...)`
保证；真正能证明隔离的是后端检索内核的跨用户真库测试——本文件补这一条。

真库连接串与 test_recall_kernel.py 一致：
  DATABASE_URL=postgresql+psycopg://postgres:local-v3-only@127.0.0.1:55432/yishu
连不上时 skip，不留假红。
"""
from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime

import pytest
from app.db.models import MemoryEntry, User
from app.ports.search import SearchQuery
from sqlalchemy import create_engine
from sqlalchemy import text as sa_text
from sqlalchemy.orm import Session

_DEFAULT_DB = "postgresql+psycopg://postgres:local-v3-only@127.0.0.1:55432/yishu"


@pytest.fixture()
def two_users_db():
    """真 PG 建两个用户 + 各自的敏感记忆；不可用时 skip。"""
    url = os.environ.get("DATABASE_URL") or _DEFAULT_DB
    engine = create_engine(url, connect_args={"connect_timeout": 3})
    try:
        with engine.connect() as conn:
            conn.execute(sa_text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"真库不可用（{type(exc).__name__}），跳过 A4 合规真库用例")

    ids = [str(uuid.uuid4()), str(uuid.uuid4())]
    tokens = [f"a4{uuid.uuid4().hex[:8]}", f"b4{uuid.uuid4().hex[:8]}"]
    today = datetime.now(UTC).date()
    db = Session(engine)
    created_link_table = False
    # 真库可能尚未应用 d1f2a3b4c5d7（collection_memory_links）——RecallKernel 的
    # ledger 通道会 join 这张表。测试自建等价 DDL、用完即删，不改 alembic 版本、
    # 不动另一会话在用的库结构。生产上该迁移未应用是真缺口，另在报告中列出。
    try:
        with engine.connect() as conn:
            exists = conn.execute(
                sa_text("SELECT to_regclass('collection_memory_links') IS NOT NULL")
            ).scalar()
            if not exists:
                created_link_table = True
                conn.execute(sa_text("""
                    CREATE TABLE collection_memory_links (
                        collection_id INTEGER NOT NULL REFERENCES knowledge_collections(id) ON DELETE CASCADE,
                        memory_id VARCHAR(64) NOT NULL REFERENCES memory_entries(entry_id) ON DELETE CASCADE,
                        CONSTRAINT pk_collection_memory_links PRIMARY KEY (collection_id, memory_id)
                    )
                """))
                conn.execute(sa_text(
                    "CREATE INDEX ix_collection_memory_links_memory_id "
                    "ON collection_memory_links(memory_id)"
                ))
                conn.commit()
    except Exception as exc:  # noqa: BLE001
        db.close()
        engine.dispose()
        pytest.skip(f"无法准备临时关联表（{type(exc).__name__}），跳过 A4 真库用例")
    try:
        for uid in ids:
            db.add(User(id=uid, created_at=datetime.now(UTC)))
        db.commit()
        entries = [
            MemoryEntry(
                entry_id="m_" + uuid.uuid4().hex[:12], user_id=ids[0], kind="episode",
                text=f"{tokens[0]} A 的敏感记忆", valid_from=today, sensitivity="sensitive",
                evidence=[{"type": "user_statement", "id": "ev-a"}],
            ),
            MemoryEntry(
                entry_id="m_" + uuid.uuid4().hex[:12], user_id=ids[1], kind="episode",
                text=f"{tokens[1]} B 的敏感记忆", valid_from=today, sensitivity="sensitive",
                evidence=[{"type": "user_statement", "id": "ev-b"}],
            ),
        ]
        db.add_all(entries)
        db.commit()
        yield db, ids, tokens, [e.entry_id for e in entries]
    finally:
        db.execute(sa_text("DELETE FROM memory_entries WHERE user_id IN (:a, :b)"), {"a": ids[0], "b": ids[1]})
        db.execute(sa_text("DELETE FROM users WHERE id IN (:a, :b)"), {"a": ids[0], "b": ids[1]})
        db.commit()
        db.close()
        if created_link_table:
            with engine.connect() as conn:
                conn.execute(sa_text("DROP TABLE IF EXISTS collection_memory_links"))
                conn.commit()
        engine.dispose()


def test_other_users_sensitive_memory_is_never_returned(two_users_db, monkeypatch):
    """A4 合规必测：用户 A 搜不到用户 B 的敏感记忆（哪怕查询词精确命中）。"""
    from app.domain.search.recall_kernel import RecallKernel

    db, (uid_a, uid_b), (tok_a, tok_b), (eid_a, eid_b) = two_users_db

    # stub 向量/PG 精确/精排通道，只保留真 ledger —— 证明隔离来自 user_id 过滤
    # 而非召回运气（照搬 test_recall_kernel.stub_vector_only 的已验证范式）。
    from types import SimpleNamespace

    monkeypatch.setattr("app.infra.embedding.encode_query", lambda text: ([], {}))
    monkeypatch.setattr(
        "app.infra.vector_store.get_store",
        lambda: SimpleNamespace(_to_filter=lambda filters: None, client=None),
    )
    monkeypatch.setattr(
        RecallKernel,
        "_vector_votes",
        lambda self, store, dense, sparse, filters, *, text, meta: ([], [], []),
    )
    monkeypatch.setattr(
        "app.domain.search.recall_kernel._pg_exact_search",
        lambda q, db, user_id, limit=50: [],
    )
    monkeypatch.setattr(
        RecallKernel, "_column_rerank_scores",
        lambda self, query, items, meta: {},
    )

    # A 搜自己的敏感词：能拿到自己的条目
    result_a = RecallKernel(db, user_id=uid_a).search(SearchQuery(q=tok_a))
    assert any(h.entry_id == eid_a for h in result_a.hits), "A 应能搜到自己的敏感记忆"

    # A 搜 B 的敏感词：绝不能拿到 B 的条目
    result_cross = RecallKernel(db, user_id=uid_a).search(SearchQuery(q=tok_b))
    assert not any(h.entry_id == eid_b for h in result_cross.hits), (
        "A4 合规破防：用户 A 搜到了用户 B 的敏感记忆"
    )

    # B 搜 A 的敏感词同样拿不到（反向）
    result_cross_rev = RecallKernel(db, user_id=uid_b).search(SearchQuery(q=tok_a))
    assert not any(h.entry_id == eid_a for h in result_cross_rev.hits)
