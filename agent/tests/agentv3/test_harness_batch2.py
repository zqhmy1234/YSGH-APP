"""H-02 收尾预留 / H-08 大结果落库 / H-09 指标 / H-10 灰度。"""
from __future__ import annotations

import json
import time

import pytest

from agents import metrics, rollout
from agents import artifacts as art
from agents import run_budget as rb


# ── H-02 收尾预留 ────────────────────────────────────────────────
def test_reserve_stops_new_work_before_hard_limit():
    """进入收尾区（后 20%）就不再开新动作，但还没到硬上限。"""
    b = rb.RunBudget(deadline_s=99, max_tool_calls=10, reserve_ratio=0.2, enforce=True)
    for i in range(8):                       # 8 >= 10*0.8
        assert b.check(f"t{i}", i) == ""
        b.record(f"t{i}")
    reason = b.check("t8", 8)
    assert reason and "收尾" in reason


def test_reserve_can_be_disabled():
    b = rb.RunBudget(deadline_s=99, max_tool_calls=10, reserve_ratio=0, enforce=True)
    for i in range(9):
        b.check(f"t{i}", i)
        b.record(f"t{i}")
    assert b.check("t9", 9) == ""


# ── H-10 灰度 ────────────────────────────────────────────────────
def test_bucket_is_deterministic():
    assert rollout.bucket_of("u-1") == rollout.bucket_of("u-1")
    assert 0 <= rollout.bucket_of("") <= 99


def test_variant_follows_pct(monkeypatch):
    monkeypatch.setenv("AGENT_ROLLOUT_PCT", "0")
    assert rollout.variant_for("u-1") == "A"
    monkeypatch.setenv("AGENT_ROLLOUT_PCT", "100")
    assert rollout.variant_for("u-1") == "B"


def test_shadow_mode_records_but_does_not_block():
    """A 组只记录、不拦截：stop_reason 有值，但 check 返回空串。"""
    b = rb.RunBudget(deadline_s=99, max_tool_calls=2, reserve_ratio=0, enforce=False)
    for i in range(3):
        assert b.check(f"t{i}", i) == ""
        b.record(f"t{i}")
    assert b.stop_reason                      # 记下来
    assert b.enforce is False


# ── H-08 大结果落库 ─────────────────────────────────────────────
def test_small_result_untouched():
    text = "x" * 100
    out, aid = art.maybe_offload("search_memories", text)
    assert out == text and aid == ""


def test_large_result_stored_but_not_truncated(tmp_path, monkeypatch):
    """留档，但**当前轮不截断**（截断会诱发"再调一次"的死循环）。"""
    monkeypatch.setenv("AGENT_ARTIFACT_DIR", str(tmp_path))
    text = "条目" * 600                        # 1200 字 > 800
    out, aid = art.maybe_offload("search_memories", text)
    assert aid
    assert out == text                         # 正文原样
    saved = json.loads((tmp_path / f"{aid}.json").read_text(encoding="utf-8"))
    assert saved["chars"] == len(text) and saved["body"] == text


def test_write_tool_never_offloaded(tmp_path, monkeypatch):
    """写类工具不压：重跑有副作用。"""
    monkeypatch.setenv("AGENT_ARTIFACT_DIR", str(tmp_path))
    text = "y" * 2000
    out, aid = art.maybe_offload("save_memory", text)
    assert out == text and aid == ""


# ── H-09 指标 ───────────────────────────────────────────────────
def test_metrics_accumulate_and_snapshot():
    metrics.reset()
    metrics.observe_turn(prompt_chars=14500, history_msgs=12, tool_calls=2,
                         status="passed", stop_reason="", variant="B")
    metrics.observe_turn(prompt_chars=15000, history_msgs=40, tool_calls=4,
                         status="passed", stop_reason="时间过去大半了", variant="A")
    metrics.observe_failure("arg")
    metrics.observe_artifact()
    snap = metrics.snapshot()
    assert snap["turns"] == 2
    assert snap["stopped_turns"] == 1
    assert snap["artifacts_offloaded"] == 1
    assert snap["prompt_chars_max"] == 15000
    assert snap["distributions"]["variant"] == {"B": 1, "A": 1}
    assert snap["distributions"]["failure_kind"] == {"arg": 1}
    metrics.reset()
