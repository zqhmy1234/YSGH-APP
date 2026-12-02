"""H-06：删除声明必须对得上工具回执（A11/A17 那一类"嘴上说删了"）。"""

from __future__ import annotations

import json

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from utils.output_validator import OutputValidator


def _v() -> OutputValidator:
    return OutputValidator()


def _call(name: str, call_id: str = "c1", **args):
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": call_id}])


def _tool(name: str, payload: dict, call_id: str = "c1"):
    return ToolMessage(content=json.dumps(payload, ensure_ascii=False), tool_call_id=call_id, name=name)


def test_claim_without_delete_call_is_flagged():
    """说"删掉了"但这一轮没调删除工具 → 必须拦。"""
    msgs = [HumanMessage(content="删了吧"), _call("search_memories"), _tool("search_memories", {"items": []})]
    issue = _v()._check_delete_claims("删掉了，别的都留着。", msgs)
    assert issue and "没有调用删除工具" in issue


def test_attributive_reference_is_not_a_claim():
    """「刚才删掉的那一条」是在指代旧事，不算本轮声明。"""
    msgs = [
        HumanMessage(content="我的收藏都什么类型"),
        _call("get_knowledge_summary"),
        _tool("get_knowledge_summary", {"total": 0}),
    ]
    assert _v()._check_delete_claims("《睡眠与情绪》就是刚才删掉的那一条。", msgs) == ""


def test_permanent_claim_against_soft_delete_is_flagged():
    """说"永久删除"，但工具回 undoable=true → 必须拦，并提示可找回天数。"""
    msgs = [
        HumanMessage(content="删了吧"),
        _call("delete_memory", entry_id="m_1"),
        _tool("delete_memory", {"undoable": True, "restore_days": 30, "status": "ok"}),
    ]
    issue = _v()._check_delete_claims("删掉了，这次是永久的，找不回来。", msgs)
    assert issue and "可找回" in issue and "30" in issue


def test_soft_claim_against_hard_delete_is_flagged():
    """说"还能找回"，但工具回 undoable=false（收藏硬删）→ 必须拦。"""
    msgs = [
        HumanMessage(content="这篇不要了"),
        _call("delete_knowledge_collection", collection_id=21),
        _tool("delete_knowledge_collection", {"undoable": False, "restore_days": 0, "status": "ok"}),
    ]
    issue = _v()._check_delete_claims("删掉了，30 天内想找回跟我说。", msgs)
    assert issue and "硬删" in issue


def test_matching_claim_passes():
    """说对了就放行：可找回的说可找回、硬删的说找不回来。"""
    soft = [HumanMessage(content="删了吧"), _call("delete_memory"), _tool("delete_memory", {"undoable": True})]
    assert _v()._check_delete_claims("删掉了，30 天内还能找回。", soft) == ""

    hard = [
        HumanMessage(content="这篇不要了"),
        _call("delete_knowledge_collection"),
        _tool("delete_knowledge_collection", {"undoable": False}),
    ]
    assert _v()._check_delete_claims("删掉了，这篇找不回来。", hard) == ""


def test_without_messages_skips():
    """拿不到消息就跳过（不能因为缺证据拦住回复）。"""
    assert _v()._check_delete_claims("删掉了。", None) == ""
    assert _v()._check_delete_claims("删掉了。", []) == ""


def test_payload_without_undoable_is_ignored():
    """老工具返回里没有 undoable 时不判——不能凭空假设。"""
    msgs = [HumanMessage(content="删了吧"), _call("delete_memory"), _tool("delete_memory", {"status": "ok"})]
    assert _v()._check_delete_claims("删掉了，这次是永久的。", msgs) == ""


# ══ 第 9 项：工具失败却报完成 ══════════════════════════════════════


def _fail_turn(name="save_memory", claim="存好了。"):
    return [
        HumanMessage(content="记一下"),
        _call(name, call_id="f1"),
        ToolMessage(content="操作遇到问题（ValueError）。请检查入参是否合法后重试。", tool_call_id="f1", name=name),
    ], claim


def test_failure_but_claims_success_is_flagged():
    msgs, claim = _fail_turn()
    issue = _v()._check_failure_claim(claim, msgs)
    assert issue and "没成功" in issue


def test_failure_with_honest_reply_passes():
    msgs, _ = _fail_turn()
    assert _v()._check_failure_claim("这次没记上，你说的话我还在。", msgs) == ""


def test_success_with_claim_passes():
    msgs = [
        HumanMessage(content="记一下"),
        _call("save_memory", call_id="s1"),
        ToolMessage(content='{"status":"ok"}', tool_call_id="s1", name="save_memory"),
    ]
    assert _v()._check_failure_claim("存好了。", msgs) == ""
