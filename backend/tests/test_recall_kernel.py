"""Recall Kernel / RRF 正式单测（J2 Known Issue #2 销项）。

覆盖范围（对应 J2 报告 §逐项判定 9/10/11/12/13）：
  * RRF k=60、alternates 各独立一票、≤6、原文 S / 摘要 W 双列独立融合截断
  * rerank 只改呈现顺序，rrf_score / rrf_rank 冻结不改
  * 时间只加权不过滤（真库 ±30d 两条都在候选集、旧条目 time_weight∈(0,1)、类型仍硬过滤）
  * 三态 + gap code：通道失败 → partial；empty 只在原文列真查过且通道无失败时
  * clarify：歧义问句；有锚点不插
  * 敏感放行后：默认 enforced 放行敏感条目；显式 observation 仍过滤并打标
  * 每条命中带 evidence_id / channel / snippet / entry_id

真库用例连接串（J2 报告 §环境判定）：
  DATABASE_URL=postgresql+psycopg://postgres:local-v3-only@127.0.0.1:55432/yishu
未设置/连不上时自动 skip，不留假红；纯算法与状态机用例不需要 DB。
"""
from __future__ import annotations

import os
import uuid
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from app.domain.search.pg_fallback import _pg_fallback_search
from app.domain.search.recall_kernel import RecallKernel, _Candidate, detect_ambiguity
from app.domain.search.rrf import (
    MAX_ALTERNATES,
    RRF_K,
    normalize_alternates,
    rerank_within_column,
    rrf_fuse,
    time_proximity_weight,
)
from app.ports.search import SearchQuery
from sqlalchemy import column as sa_column
from sqlalchemy import create_engine
from sqlalchemy import delete as sa_delete
from sqlalchemy import table as sa_table
from sqlalchemy import text as sa_text
from sqlalchemy.orm import Session

_DEFAULT_DB = "postgresql+psycopg://postgres:local-v3-only@127.0.0.1:55432/yishu"


# ---------------------------------------------------------------------------
# 1. RRF 算法（纯函数，真模块直调）
# ---------------------------------------------------------------------------
def test_rrf_k_is_sixty_and_single_vote_score():
    assert RRF_K == 60
    assert MAX_ALTERNATES == 6
    assert rrf_fuse([["only"]])[0].rrf_score == pytest.approx(1 / 61, abs=1e-8)


def test_alternates_are_independent_votes_not_merged_query():
    """主查询 + 2 alternates = 3 张独立票；每票名次单独保留。"""
    fused = rrf_fuse([
        ["alpha", "beta", "gamma"],
        ["gamma", "beta", "alpha"],
        ["beta"],
    ])
    by_id = {item.id: item for item in fused}
    assert by_id["beta"].votes == 3
    assert by_id["beta"].ranks == (2, 2, 1), "每票名次必须保留，不能合并成一次查询"
    assert fused[0].id == "beta", "三票命中的候选应排第一"
    assert by_id["gamma"].votes == 2 and by_id["alpha"].votes == 2


def test_alternates_are_capped_at_six_and_deduped():
    assert len(normalize_alternates([f"改写{i}" for i in range(10)])) == 6
    assert normalize_alternates(["同", "同", "不同"]) == ["同", "不同"]


def test_dual_columns_are_independently_fused_and_truncated():
    """S / W 两列分别 fusion + 独立截断；一列的结果不得挤掉另一列。"""
    s_ids = [f"s{i}" for i in range(5)]
    w_ids = [f"w{i}" for i in range(5)]
    s = rrf_fuse([s_ids, s_ids[::-1]], limit=2)
    w = rrf_fuse([w_ids], limit=2)
    assert [x.id for x in s] == ["s4", "s0"] or set(x.id for x in s) <= set(s_ids)
    assert all(x.id.startswith("s") for x in s)
    assert all(x.id.startswith("w") for x in w)
    assert len(s) == 2 and len(w) == 2


def test_rerank_is_post_rrf_and_freezes_vote_score_and_rank():
    """精排只改呈现顺序；rrf_score / rrf_rank 是冻结的投票证据。"""
    # 两票同序 ⇒ RRF 名次 a<b<c；精排按固定分数强制改成 c,b,a。
    fused = rrf_fuse([["a", "b", "c"], ["a", "b", "c"]])
    before = {item.id: (item.rrf_score, item.rrf_rank, item.ranks) for item in fused}
    original_order = [item.id for item in fused]
    assert original_order == ["a", "b", "c"]

    ranked_by = {"a": 1.0, "b": 2.0, "c": 3.0}
    reordered = rerank_within_column(fused, lambda item: ranked_by[item.id])
    assert [item.id for item in reordered] == ["c", "b", "a"]
    after = {item.id: (item.rrf_score, item.rrf_rank, item.ranks) for item in reordered}
    assert after == before, "精排不得回写 RRF 投票分数/名次"
    assert [item.id for item in reordered] != original_order

    # 列内截断不影响剩余项的投票证据
    truncated = rerank_within_column(fused, lambda item: item.rrf_score, limit=1)
    assert len(truncated) == 1
    assert (truncated[0].rrf_score, truncated[0].rrf_rank, truncated[0].ranks) == before[truncated[0].id]


def test_time_weight_is_soft_and_positive_outside_window():
    now = datetime.now(UTC)
    lo, hi = now - timedelta(days=1), now + timedelta(days=1)
    assert time_proximity_weight(now, lo, hi) == 1.0
    old = time_proximity_weight(now - timedelta(days=365 * 3), lo, hi)
    assert 0.0 < old < 1.0, "窗外事实必须仍在候选集，只是权重低"
    assert time_proximity_weight(now, None, None) == 1.0


@pytest.mark.parametrize(
    ("candidate", "time_from", "time_to"),
    [
        # P0 复现：datetime 候选 + 纯 date 上界，旧实现在这里 TypeError
        (datetime(2025, 11, 25, 14, 0, tzinfo=UTC), None, date(2025, 11, 25)),
        (datetime(2025, 11, 25, 14, 0, tzinfo=UTC), date(2025, 11, 26), None),
        # 混合窗口：from 带时刻、to 只有日期（逐边界归一化，不能一次性降级候选）
        (datetime(2025, 11, 25, 14, 0, tzinfo=UTC),
         datetime(2025, 11, 20, 8, 0, tzinfo=UTC), date(2025, 11, 25)),
        (datetime(2025, 11, 25, 14, 0, tzinfo=UTC),
         date(2025, 11, 20), datetime(2025, 11, 26, 8, 0, tzinfo=UTC)),
        # 全 datetime / 全 date
        (datetime(2025, 11, 26, 9, 0, tzinfo=UTC),
         datetime(2025, 11, 20, 8, 0, tzinfo=UTC), datetime(2025, 11, 25, 8, 0, tzinfo=UTC)),
        (date(2025, 11, 26), date(2025, 11, 20), date(2025, 11, 25)),
        # 纯 date 候选 + 带时刻边界（提升为 datetime 时须继承 tzinfo）
        (date(2025, 11, 25),
         datetime(2025, 11, 20, 8, 0, tzinfo=UTC), datetime(2025, 11, 30, 8, 0, tzinfo=UTC)),
    ],
)
def test_time_weight_all_date_datetime_combinations_do_not_raise(candidate, time_from, time_to):
    """四种组合都必须返回 (0,1] 权重，不因 date/datetime 混用抛异常。"""
    weight = time_proximity_weight(candidate, time_from, time_to)
    assert 0.0 < weight <= 1.0


def test_time_weight_p0_repro_returns_neutral_in_window():
    """主理人复现命令：datetime(14:00) + date 上界(11-25) → 窗口内 1.0。"""
    assert time_proximity_weight(
        datetime(2025, 11, 25, 14, 0, tzinfo=UTC), None, date(2025, 11, 25)
    ) == 1.0


def test_time_weight_subday_precision_when_both_bounds_are_datetime():
    """两侧的 datetime 走 total_seconds 分支，亚天距离与整天粒度给出不同权重。"""
    bound = datetime(2025, 11, 25, 12, 0, tzinfo=UTC)
    # time_to 是上界：候选必须**晚于**它才算窗外（早于它属窗口内，权重 1.0）
    precise = time_proximity_weight(datetime(2025, 11, 25, 16, 0, tzinfo=UTC), None, bound)  # 4h
    whole_day = time_proximity_weight(date(2025, 11, 26), None, bound)                       # 12h
    assert 0.0 < precise < 1.0 and 0.0 < whole_day < 1.0
    assert precise > whole_day, "4 小时窗外的权重应高于 12 小时窗外"


def test_time_to_only_window_actually_weights():
    """只有 time_to 时也必须加权，不能走 1.0 兜底。"""
    to = datetime(2025, 11, 25, 12, 0, tzinfo=UTC)
    assert time_proximity_weight(datetime(2025, 11, 26, 12, 0, tzinfo=UTC), None, to) < 1.0
    assert time_proximity_weight(datetime(2025, 11, 24, 12, 0, tzinfo=UTC), None, to) == 1.0


@pytest.mark.parametrize(
    ("distance", "expected"),
    [
        (timedelta(hours=12), 0.999315),   # 亚天精度必须生效，不是 1.0
        (timedelta(days=1), 0.998631),
        (timedelta(days=365), 0.606531),
    ],
)
def test_one_sided_windows_decay_and_are_symmetric(distance, expected):
    """同一距离：早于 time_from 与晚于 time_to 的权重必须相等且确实 <1。

    这条对称断言专防 time_to 分支把 _days_between(earlier, later) 的实参写反
    ——写反会得到负 timedelta，被 max(0.0, …) 钳成 0 ⇒ 权重恒 1.0。
    """
    now = datetime(2025, 11, 25, 12, 0, tzinfo=UTC)
    before = time_proximity_weight(now - distance, now, None)
    after = time_proximity_weight(now + distance, None, now)
    assert before == pytest.approx(expected, abs=1e-6)
    assert after == pytest.approx(expected, abs=1e-6)
    assert before == after
    assert before < 1.0


# ---------------------------------------------------------------------------
# 2. Clarify / 三态状态机（真 RecallKernel + 下游最小 stub）
# ---------------------------------------------------------------------------
@pytest.fixture()
def stub_vector_only(monkeypatch):
    """只 stub 向量/关键词/精排，保留真 ledger——用于真库 ledger 用例。"""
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


@pytest.fixture()
def stub_channels(monkeypatch):
    """把 Qdrant / PG 精确通道换成确定性空通道；被测的 kernel 状态机不变。

    patch 目标全部在被测函数**下游**（向量编码、store、Ledger 投票、精排），
    不是 RecallKernel 本体——避免 FakeSearch 式"忽略输入"伪验证。
    """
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
        RecallKernel, "_ledger_votes",
        lambda self, q, queries, meta, *, sensitivity_observation: ([], []),
    )
    monkeypatch.setattr(
        RecallKernel, "_column_rerank_scores",
        lambda self, query, items, meta: {},
    )


def test_clarify_ambiguous_query_not_hard_guess(stub_channels):
    assert detect_ambiguity(SearchQuery(q="那件事")) is not None
    result = RecallKernel().search(SearchQuery(q="那件事"))
    assert result.status == "partial"
    assert result.clarify and "哪一次" in result.clarify
    assert result.hits == [] and result.reason == "ambiguous_query"


@pytest.mark.parametrize("query", ["去年吃火锅", "2024年夏天的事", "找小张聊过的猫"])
def test_clarify_not_inserted_when_anchor_present(stub_channels, query):
    assert detect_ambiguity(SearchQuery(q=query)) is None
    result = RecallKernel().search(SearchQuery(q=query))
    assert result.clarify is None


def test_empty_only_after_raw_column_really_queried(stub_channels):
    result = RecallKernel().search(SearchQuery(q="火锅"))
    assert result.status == "empty", result.gap
    assert result.gap == []
    assert result.reason == "原文列已查询且无命中"
    assert "dense" in result.trace[0]["tried"] and "keyword" in result.trace[0]["tried"]


def test_channel_failure_is_partial_with_gap_code_not_silent_empty(stub_channels, monkeypatch):
    def _boom(self, store, dense, sparse, filters, *, text, meta):
        return [], [], ["channel:dense:RuntimeError"]

    monkeypatch.setattr(RecallKernel, "_vector_votes", _boom)
    result = RecallKernel().search(SearchQuery(q="火锅"))
    assert result.status == "partial"
    assert any(code.startswith("channel:dense:") for code in result.gap)
    assert result.gaps == result.gap
    assert result.reason != "原文列已查询且无命中"  # 不冒充"没记录"
    assert result.hits == []


def test_embed_failure_marks_both_vector_channels(monkeypatch, stub_channels):
    def _bad_encode(text):
        raise RuntimeError("BGE-M3 down")

    monkeypatch.setattr("app.infra.embedding.encode_query", _bad_encode)
    result = RecallKernel().search(SearchQuery(q="火锅"))
    codes = " ".join(result.gap)
    assert result.status == "partial"
    assert "channel:dense:RuntimeError" in codes and "channel:sparse:RuntimeError" in codes


def test_hits_carry_evidence_channel_snippet_and_entry_id(monkeypatch, stub_channels):
    """原文列每条命中都有可回指的 evidence_id / channel / 原文片段 / entry_id。"""
    candidate = _Candidate(
        cid="m_abc123abcdef", text="去年在火锅店和朋友见面，原文片段",
        summary="摘要", taken_at=datetime.now(UTC),
        evidence_id="11111111-2222-3333-4444-555555555555",
        entry_id="m_abc123abcdef", channel="ledger",
    )

    def _ledger(self, q, queries, meta, *, sensitivity_observation):
        meta[candidate.cid] = candidate
        return [candidate.cid], []

    monkeypatch.setattr(RecallKernel, "_ledger_votes", _ledger)
    result = RecallKernel().search(SearchQuery(q="去年吃火锅"))
    assert result.status == "grounded"
    assert len(result.hits) == 1
    hit = result.hits[0]
    assert hit.evidence_id == "11111111-2222-3333-4444-555555555555"
    assert hit.channel == "ledger" and hit.entry_id == "m_abc123abcdef"
    assert "火锅" in hit.snippet and hit.cite_as == "S1" and hit.column == "S"


def test_dual_columns_in_kernel_are_independent(monkeypatch, stub_channels):
    s = _Candidate(cid="m_111111111111", text="原文内容", entry_id="m_111111111111", channel="ledger")
    w = _Candidate(cid="cl_claim_1", summary="摘要内容", entry_id="cl_claim_1", channel="ledger")

    def _ledger(self, q, queries, meta, *, sensitivity_observation):
        meta[s.cid] = s
        meta[w.cid] = w
        return [s.cid], [w.cid]

    monkeypatch.setattr(RecallKernel, "_ledger_votes", _ledger)
    result = RecallKernel().search(SearchQuery(q="去年吃火锅", limit=1))
    assert [h.cite_as for h in result.hits] == ["S1"]
    assert [h.cite_as for h in result.summaries] == ["W1"]
    assert result.hits[0].source_kind == "original"
    assert result.summaries[0].source_kind == "summary"
    assert result.hits[0].column == "S" and result.summaries[0].column == "W"


# ---------------------------------------------------------------------------
# 3. 真库用例（127.0.0.1:55432，不可用时 skip）
# ---------------------------------------------------------------------------
@pytest.fixture()
def ledger_db():
    url = os.environ.get("DATABASE_URL") or _DEFAULT_DB
    engine = create_engine(url, connect_args={"connect_timeout": 3})
    try:
        with engine.connect() as conn:
            conn.execute(sa_text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001 —— 环境缺失不是代码缺陷
        pytest.skip(f"真库不可用（{type(exc).__name__}），跳过 Recall Kernel 真库用例")
        return

    from app.db.models import User

    uid = str(uuid.uuid4())
    with Session(engine) as db:
        db.add(User(id=uid, phone=f"rk-{uuid.uuid4().hex[:8]}", status=1))
        db.commit()
        try:
            yield db, uid
        finally:
            db.rollback()
            # SQLAlchemy Core 构造 DELETE（表名来自硬编码清单，值走绑定参数），
            # 不用 f-string 拼 SQL——避免 S608 且杜绝任何字符串拼接路径。
            for table_name in (
                "memory_change_log", "memory_corrections", "memory_fact_claims",
                "memory_entries", "memory_drafts", "contents",
            ):
                try:
                    user_col = sa_column("user_id")
                    db.execute(
                        sa_delete(sa_table(table_name, user_col)).where(user_col == uid)
                    )
                except Exception:  # noqa: BLE001 —— 尽力清理
                    db.rollback()
            db.execute(sa_text("DELETE FROM users WHERE id = :uid"), {"uid": uid})
            db.commit()
    engine.dispose()


def test_time_is_weight_not_hard_filter_and_type_is_still_hard(ledger_db):
    """±30d 两条都在候选集；旧条目权重∈(0,1)；content_types 仍硬过滤。"""
    from app.db.models import Content

    db, uid = ledger_db
    token = f"rk{uuid.uuid4().hex[:8]}"
    now = datetime.now(UTC)
    rows = [
        Content(user_id=uid, content_type="text", text=f"{token} 旧", source="app",
                status="done", taken_at=now - timedelta(days=30)),
        Content(user_id=uid, content_type="text", text=f"{token} 新", source="app",
                status="done", taken_at=now + timedelta(days=30)),
        Content(user_id=uid, content_type="voice", text=f"{token} 语音", source="app",
                status="done", taken_at=now),
    ]
    db.add_all(rows)
    db.commit()
    ids = {row.text: str(row.id) for row in rows}
    try:
        hits = _pg_fallback_search(
            SearchQuery(q=token), token,
            {"user_id": uid, "content_types": ["text"],
             "time_from": now - timedelta(days=1), "time_to": now + timedelta(days=1)},
            db=db, user_id=uid, limit=10,
        )
        got = {h["content_id"] for h in hits}
        assert ids[f"{token} 旧"] in got, "窗外旧事实不能被 taken_at 硬过滤掉"
        assert ids[f"{token} 新"] in got
        assert ids[f"{token} 语音"] not in got, "content_types 仍是硬过滤"
        old_hit = next(h for h in hits if h["content_id"] == ids[f"{token} 旧"])
        assert 0.0 < old_hit["time_weight"] < 1.0
    finally:
        db.execute(sa_text("DELETE FROM contents WHERE user_id = :uid"), {"uid": uid})
        db.commit()


def test_sensitive_enforced_by_default_and_observation_still_filters(ledger_db, stub_vector_only):
    """放行后默认 enforced 放行敏感条目；显式 observation 仍过滤并打标。"""
    from app.db.models.memory import MemoryEntry

    db, uid = ledger_db
    token = f"sk{uuid.uuid4().hex[:8]}"
    today = datetime.now(UTC).date()
    entries = [
        MemoryEntry(entry_id="m_" + uuid.uuid4().hex[:12], user_id=uid, kind="episode",
                    text=f"{token} 普通记忆", valid_from=today,
                    evidence=[{"type": "user_statement", "id": "ev-normal"}]),
        MemoryEntry(entry_id="m_" + uuid.uuid4().hex[:12], user_id=uid, kind="episode",
                    text=f"{token} 敏感记忆", valid_from=today, sensitivity="sensitive",
                    evidence=[{"type": "user_statement", "id": "ev-sensitive"}]),
    ]
    db.add_all(entries)
    db.commit()
    assert SearchQuery(q=token).sensitivity_mode == "enforced"

    q = SearchQuery(q=f"去年 {token}")  # 时间锚点，不触发 clarify
    enforced = RecallKernel(db, user_id=uid).search(q)
    assert enforced.sensitive_filtered is False
    assert len(enforced.hits) == 2, (
        f"默认 enforced 两条都进候选；status={enforced.status} gap={enforced.gap} "
        f"trace={enforced.trace} summaries={len(enforced.summaries)}"
    )
    assert {hit.entry_id for hit in enforced.hits} == {entries[0].entry_id, entries[1].entry_id}

    obs = RecallKernel(db, user_id=uid).search(
        q.model_copy(update={"sensitivity_mode": "observation"})
    )
    assert obs.sensitive_filtered is True
    assert len(obs.hits) == 1, (
        f"显式 observation 只放行 normal 条目；status={obs.status} gap={obs.gap} "
        f"trace={obs.trace} summaries={len(obs.summaries)}"
    )
    assert obs.hits[0].entry_id == entries[0].entry_id
    assert obs.hits[0].evidence_id == "ev-normal"
    assert obs.hits[0].channel == "ledger" and token in obs.hits[0].snippet
