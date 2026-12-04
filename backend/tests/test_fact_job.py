"""Fact Job (T30/T31) 单测：SQLite 内存 + 假 digest client，零真库/零 Lingqu 依赖。

覆盖五组场景：
  1. pure：3000 字窗口、内容 hash、确定性 batch_hash、JSON 回复解析；
  2. gap：单窗口失败 → 可重试 gap 回执 + 0 草稿（无半批）；
  3. retry：只重跑失败窗口，evidence snippet 是原消息逐字子串；
  4. rollback：提交期异常 → savepoint 回滚、0 草稿 + 可重试 gap，再跑成功；
  5. noop：同输入重跑不再调模型、不新增草稿。

测试用 ORM 类是本文件私有的 SQLite 兼容镜像（不改动 canonical 模型的全局
metadata），通过 monkeypatch 注入 fact_job 模块；生产代码仍只用 canonical 表。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import app.workers.fact_job as fj
import pytest
from app.workers.fact_job import (
    DigestUnavailable,
    FactMessage,
    build_windows,
    compute_batch_hash,
    content_hash,
    parse_proposals,
    run_fact_job,
)
from sqlalchemy import JSON, Column, DateTime, Integer, String, Text, create_engine, event, select
from sqlalchemy.orm import Session, declarative_base

_REPO_ROOT = Path(__file__).resolve().parents[2]

_Base = declarative_base()


class _Batch(_Base):
    __tablename__ = "test_fact_batches"

    batch_hash: Any = Column(String(64), primary_key=True)
    receipt: Any = Column(JSON, nullable=False, default=dict)
    at: Any = Column(DateTime, default=lambda: datetime.now(UTC))


class _Draft(_Base):
    __tablename__ = "test_fact_drafts"

    id: Any = Column(Integer, primary_key=True, autoincrement=True)
    user_id: Any = Column(String(64), nullable=False)
    layer: Any = Column(String(16), default="narrative")
    kind: Any = Column(String(24), default="episode")
    text: Any = Column(Text, nullable=False)
    evidence: Any = Column(JSON, nullable=False, default=list)
    reason: Any = Column(Text, default="")
    at: Any = Column(DateTime, default=lambda: datetime.now(UTC))


class _Log(_Base):
    __tablename__ = "test_fact_change_log"

    id: Any = Column(Integer, primary_key=True, autoincrement=True)
    user_id: Any = Column(String(64), nullable=False)
    batch_hash: Any = Column(String(64), nullable=False)
    entry_id: Any = Column(String(64), nullable=False)
    op: Any = Column(String(16), nullable=False)
    before: Any = Column(Text, default="")
    after: Any = Column(Text, default="")
    reason: Any = Column(Text, default="")
    evidence: Any = Column(JSON, nullable=False, default=list)
    at: Any = Column(DateTime, default=lambda: datetime.now(UTC))


@pytest.fixture()
def fact_db(monkeypatch):
    """Fresh in-memory session with canonical classes swapped to test mirrors."""
    engine = create_engine("sqlite:///:memory:")
    _Base.metadata.create_all(engine)
    monkeypatch.setattr(fj, "MemoryBatch", _Batch)
    monkeypatch.setattr(fj, "MemoryDraft", _Draft)
    monkeypatch.setattr(fj, "MemoryChangeLog", _Log)
    with Session(engine) as session:
        yield session
    engine.dispose()


class _FakeClient:
    """Deterministic digest stub: one proposal per non-empty window line."""

    def __init__(self, fail_windows: set[int] | None = None) -> None:
        self.fail_windows = fail_windows or set()
        self.calls: list[int] = []

    def complete(self, request: Any) -> str:
        window_index = request.window_index
        self.calls.append(window_index)
        if window_index in self.fail_windows:
            raise DigestUnavailable("injected window failure")
        lines = [line for line in request.user.splitlines() if line and not line.startswith("素材")]
        return json.dumps([f"事实：{line}" for line in lines if "只输出" not in line], ensure_ascii=False)


def _messages(count: int, repeats: int = 400) -> list[FactMessage]:
    return [
        FactMessage(
            message_id=f"msg-{i:04d}",
            content=f"|W{i}|" + f"用户陈述 {i} " * repeats,
        )
        for i in range(count)
    ]


def _gap_receipts(db: Session) -> list[_Batch]:
    return [
        row for row in db.execute(select(_Batch)).scalars().all()
        if (row.receipt or {}).get("status") == "gap"
    ]


# ---- 1. pure ----


def test_windows_hashes_and_reply_parsing():
    messages = _messages(20)
    windows = build_windows(messages)
    assert len(windows) > 1
    assert all(0 < len(w.text) <= fj.WINDOW_MAX_CHARS for w in windows)
    assert all(w.message_ids for w in windows)

    batch_hash = compute_batch_hash("user-pure", windows)
    assert len(batch_hash) == 64
    assert batch_hash == compute_batch_hash("user-pure", build_windows(messages))
    assert batch_hash != compute_batch_hash("user-other", windows)
    assert content_hash("a  b") == content_hash("a\n b")

    assert parse_proposals('```json\n["甲","乙"]\n```') == ("甲", "乙")
    assert parse_proposals('{"proposals":[{"text":"丙"}]}') == ("丙",)
    with pytest.raises(DigestUnavailable):
        parse_proposals("not json")


# ---- 2. gap ----


def test_failed_window_leaves_gap_without_any_draft(fact_db: Session):
    messages = _messages(20)
    result = run_fact_job(fact_db, "user-gap", messages, client=_FakeClient(fail_windows={1}))

    assert result.status == "gap"
    assert result.draft_count == 0
    assert fact_db.query(_Draft).count() == 0
    assert fact_db.query(_Log).count() == 0
    windows = build_windows(messages)
    assert fact_db.get(_Batch, compute_batch_hash("user-gap", windows)) is None
    gaps = _gap_receipts(fact_db)
    assert len(gaps) == 1
    assert gaps[0].receipt["failed_windows"] == [1]
    assert gaps[0].receipt["retryable"] is True


# ---- 3. retry (only failed window + verbatim evidence) ----


def test_retry_resumes_only_failed_window_and_anchors_verbatim_evidence(fact_db: Session):
    messages = _messages(20)
    run_fact_job(fact_db, "user-retry", messages, client=_FakeClient(fail_windows={1}))

    ok_client = _FakeClient()
    result = run_fact_job(fact_db, "user-retry", messages, client=ok_client)

    assert result.status == "ok"
    assert sorted(set(ok_client.calls)) == [1], "retry must only call failed windows"
    drafts = fact_db.query(_Draft).all()
    assert result.draft_count == len(drafts) > 0
    assert fact_db.query(_Log).count() == len(drafts), "change log written by application"

    originals = {m.message_id: m.content for m in messages}
    for draft in drafts:
        assert draft.evidence
        for evidence in draft.evidence:
            assert evidence["type"] == fj.EVIDENCE_TYPE_USER_STATEMENT
            assert evidence["message_id"] in originals
            assert evidence["snippet"] in originals[evidence["message_id"]], (
                "evidence snippet must be a verbatim substring of the real message"
            )

    windows = build_windows(messages)
    receipt = fact_db.get(_Batch, compute_batch_hash("user-retry", windows))
    assert receipt is not None and receipt.receipt["status"] == "ok"
    assert not _gap_receipts(fact_db), "resolved gap must be removed"


# ---- 4. rollback on commit failure ----


def test_commit_failure_rolls_back_everything_and_leaves_retryable_gap(fact_db: Session):
    messages = _messages(6, repeats=200)

    state = {"n": 0}

    def fail_second_log(mapper: Any, connection: Any, target: Any) -> None:
        state["n"] += 1
        if state["n"] == 2:
            raise RuntimeError("injected change-log failure")

    event.listen(_Log, "before_insert", fail_second_log)
    try:
        with pytest.raises(DigestUnavailable):
            run_fact_job(fact_db, "user-rollback", messages, client=_FakeClient())
    finally:
        event.remove(_Log, "before_insert", fail_second_log)

    assert fact_db.query(_Draft).filter(_Draft.user_id == "user-rollback").count() == 0
    assert fact_db.query(_Log).filter(_Log.user_id == "user-rollback").count() == 0
    assert len(_gap_receipts(fact_db)) == 1

    retried = run_fact_job(fact_db, "user-rollback", messages, client=_FakeClient())
    assert retried.status == "ok"
    assert fact_db.query(_Draft).filter(_Draft.user_id == "user-rollback").count() == retried.draft_count


# ---- 5. idempotent no-op ----


def test_same_input_rerun_is_noop_without_model_call(fact_db: Session):
    messages = _messages(6, repeats=200)
    first = run_fact_job(fact_db, "user-noop", messages, client=_FakeClient())
    assert first.status == "ok"

    idle_client = _FakeClient()
    second = run_fact_job(fact_db, "user-noop", messages, client=idle_client)

    assert second.status == "noop"
    assert second.draft_count == first.draft_count
    assert not idle_client.calls, "no-op must not call the digest model"
    assert fact_db.query(_Draft).count() == first.draft_count


# ---- 6. bootstrap: worker launched from backend/ with no PYTHONPATH ----


def test_worker_resolves_lingqu_without_pythonpath():
    """从 backend/ 启动且清空 PYTHONPATH 时仍能 import 到 Lingqu 模块。

    子进程只做 import/find_spec，不构造 gateway、不联网、不需要任何 key。
    若运行环境缺少 Lingqu 的第三方依赖（如 litellm），降级为断言 bootstrap
    已把仓库根放进 sys.path 且目标源文件存在，并在输出里保留降级原因。
    """
    script = """
import importlib.util, json, sys
from pathlib import Path
import app.workers.fact_job as fj
root = fj._ensure_repo_root_on_path()
out = {
    "root": str(root),
    "in_path": str(root) in sys.path,
    "path_count": sum(1 for p in sys.path if p and Path(p).resolve() == root),
}
expected = root / "agent" / "src" / "adapters" / "lingqu" / "contracts.py"
out["file_exists"] = expected.is_file()
try:
    spec = importlib.util.find_spec("agent.src.adapters.lingqu.contracts")
    out["spec_origin"] = spec.origin if spec else None
except ImportError as exc:
    out["degraded_reason"] = f"{type(exc).__name__}: {exc}"
print(json.dumps(out))
"""
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    proc = subprocess.run(  # noqa: S603 - fixed test command and UUID fixture
        [sys.executable, "-c", script],
        cwd=str(_REPO_ROOT / "backend"),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc.returncode == 0, f"worker bootstrap failed: {proc.stdout}\n{proc.stderr}"
    data = json.loads(proc.stdout.strip().splitlines()[-1])

    assert Path(data["root"]) == _REPO_ROOT
    assert data["in_path"] is True, "bootstrap must put repo root on sys.path"
    assert data["path_count"] == 1, "bootstrap must be idempotent"
    assert data["file_exists"] is True
    if "degraded_reason" in data:
        # Environment lacks Lingqu's third-party deps; bootstrap itself is proven.
        assert data["degraded_reason"]
    else:
        assert Path(data["spec_origin"]).resolve() == (
            _REPO_ROOT / "agent" / "src" / "adapters" / "lingqu" / "contracts.py"
        )

    # Idempotent: calling twice must not duplicate the path entry.
    proc2 = subprocess.run(  # noqa: S603 - fixed test command and UUID fixture
        [sys.executable, "-c", script.replace(
            "root = fj._ensure_repo_root_on_path()",
            "fj._ensure_repo_root_on_path(); root = fj._ensure_repo_root_on_path()",
        )],
        cwd=str(_REPO_ROOT / "backend"),
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert proc2.returncode == 0, proc2.stderr
    data2 = json.loads(proc2.stdout.strip().splitlines()[-1])
    assert data2["path_count"] == 1, "double bootstrap must not duplicate the entry"
