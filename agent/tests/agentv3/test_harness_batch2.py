"""H-02 收尾预留 / H-08 大结果落库 / H-09 指标 / H-10 灰度。"""

from __future__ import annotations

import json
import os
import time

import pytest

from agents import artifacts as art, metrics, rollout, run_budget as rb


# ── H-02 收尾预留 ────────────────────────────────────────────────
def test_reserve_stops_new_work_before_hard_limit():
    """进入收尾区（后 20%）就不再开新动作，但还没到硬上限。"""
    b = rb.RunBudget(deadline_s=99, max_tool_calls=10, reserve_ratio=0.2, enforce=True)
    for i in range(8):  # 8 >= 10*0.8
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
    assert b.stop_reason  # 记下来
    assert b.enforce is False


# ── H-08 大结果落库 ─────────────────────────────────────────────
def test_small_result_untouched():
    text = "x" * 100
    out, aid = art.maybe_offload("search_memories", text)
    assert out == text and aid == ""


def test_large_result_stored_but_not_truncated(tmp_path, monkeypatch):
    """留档，但**当前轮不截断**（截断会诱发"再调一次"的死循环）。"""
    monkeypatch.setenv("AGENT_ARTIFACT_DIR", str(tmp_path))
    text = "条目" * 600  # 1200 字 > 800
    out, aid = art.maybe_offload("search_memories", text)
    assert aid
    assert out == text  # 正文原样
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
    metrics.observe_turn(
        prompt_chars=14500, history_msgs=12, tool_calls=2, status="passed", stop_reason="", variant="B"
    )
    metrics.observe_turn(
        prompt_chars=15000, history_msgs=40, tool_calls=4, status="passed", stop_reason="时间过去大半了", variant="A"
    )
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


# ══ 回归：三个真 bug（2026-12-01 自查）══════════════════════════════


def test_shadow_mode_never_blocks_even_after_stop_reason_set():
    """影子模式连调 7 次都不许拦——第一版第 4 次就被顶部的 stop_reason 拦了。"""
    b = rb.RunBudget(deadline_s=99, max_tool_calls=2, reserve_ratio=0, enforce=False)
    blocked = 0
    for i in range(7):
        if b.check("t", i):
            blocked += 1
        b.record("t")
    assert blocked == 0
    assert b.stop_reason  # 仍然记录，供对比


def test_feedback_message_does_not_reset_turn_boundary():
    """服务端标记的校验反馈消息不能把"本轮工具"切成空段。"""
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    from utils.output_validator import OutputValidator
    from yishu.turn_markers import validation_feedback_metadata

    msgs = [
        HumanMessage(content="把那条删了"),
        AIMessage(content="", tool_calls=[{"name": "delete_memory", "args": {}, "id": "d1"}]),
        ToolMessage(content=json.dumps({"undoable": True}), tool_call_id="d1", name="delete_memory"),
        AIMessage(content="删掉了，30 天内可找回。"),
        HumanMessage(
            content="把那条删了\n\n[校验反馈] 上一次回复存在以下问题：语气太硬",
            response_metadata=validation_feedback_metadata(),
        ),
    ]
    assert OutputValidator()._check_delete_claims("删掉了，30 天内可找回。", msgs) == ""


def test_user_literal_feedback_text_does_not_pull_previous_delete_into_current_turn():
    """用户正文里包含字面 `[校验反馈]` 时，不能把前一轮的删除工具误计入本轮。"""
    from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

    from utils.output_validator import OutputValidator

    msgs = [
        HumanMessage(content="把那条删了"),
        AIMessage(content="", tool_calls=[{"name": "delete_memory", "args": {}, "id": "d1"}]),
        ToolMessage(content=json.dumps({"undoable": True}), tool_call_id="d1", name="delete_memory"),
        AIMessage(content="删掉了，30 天内可找回。"),
        HumanMessage(content="用户发来的日志里带了 [校验反馈] 四个字，这一轮没让你删东西"),
    ]
    issue = OutputValidator()._check_delete_claims("删掉了，30 天内可找回。", msgs)
    assert issue and "没有调用删除工具" in issue


@pytest.mark.skipif(os.name == "nt", reason="requires POSIX file permissions")
def test_artifact_file_is_owner_only(tmp_path, monkeypatch):
    """落库文件里是用户原文，权限必须是 0600。"""
    monkeypatch.setenv("AGENT_ARTIFACT_DIR", str(tmp_path))
    _out, aid = art.maybe_offload("search_memories", "x" * 900)
    mode = os.stat(tmp_path / f"{aid}.json").st_mode & 0o777
    assert mode == 0o600


def test_artifact_retention_caps_disk(tmp_path, monkeypatch):
    """写多了要清理，只留最新 MAX_KEEP 个。"""
    monkeypatch.setenv("AGENT_ARTIFACT_DIR", str(tmp_path))
    monkeypatch.setattr(art, "MAX_KEEP", 5)
    monkeypatch.setattr(art, "_WRITE_COUNT", 0)
    for i in range(30):
        art.maybe_offload("search_memories", f"{i}" * 900)
    assert len(list(tmp_path.glob("*.json"))) <= 5


def test_shadow_never_blocks_on_any_branch():
    """影子模式下**任何一条**规则都不许拦（时间/收尾/同工具/总次数/同签名）。"""
    b = rb.RunBudget(deadline_s=0.001, max_tool_calls=1, reserve_ratio=0.5, max_repeat=0, max_per_tool=1, enforce=False)
    time.sleep(0.005)
    blocked = [b.check("same", {"x": 1}) for _ in range(6)]
    assert all(r == "" for r in blocked)
    assert b.stop_reason  # 但仍然记录，供灰度对比
