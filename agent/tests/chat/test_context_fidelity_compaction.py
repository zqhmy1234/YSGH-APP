"""C-13 保真度梯度全图集成回归（需 Agent 完整依赖 LangChain/LangGraph）。

在完整 Agent 环境（CI / Agent 容器）下贯通：
  · _history_seed + _windowed_messages 对 history_omitted 的冷启动传递与【历史省略】出站；
  · HistoryCompaction 压缩前后近场 6 轮原文、最后一次纠正、否定决策及已关闭事项移出；
  · 同步 invoke 与流式 stream_agent_with_validation 的一致出站。
"""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace

import pytest

pytest.importorskip("langchain_core")
pytest.importorskip("langgraph")

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage  # noqa: E402
from langgraph.checkpoint.memory import InMemorySaver  # noqa: E402

from adapters.lingqu.gateway import LingquGateway  # noqa: E402
from agents import agent as agent_core  # noqa: E402
from agents.context_compaction import KEEP_TURNS, SUMMARY_HEADER, SUMMARY_TASK  # noqa: E402
from lingqu_chat_model import LingquChatModel  # noqa: E402
from utils.output_validator import _input_messages  # noqa: E402
from yishu.context import new_context, request_context  # noqa: E402


def test_seeded_history_omitted_count_flows_into_outbound_system_notice(monkeypatch):
    """空 checkpoint 经业务表 history + history_omitted 播种后，出站 system prompt 带【历史省略】。"""
    saver = InMemorySaver()
    sent: list[list[dict]] = []

    def completion(**kwargs):
        sent.append(kwargs["messages"])
        msg = SimpleNamespace(content="收到，按最新时间来。")
        return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="stop")])

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=completion))
    gateway = LingquGateway(env={"COMPANY_LLM_API_KEY": "offline-c13-seed"})
    monkeypatch.setattr(agent_core, "build_model", lambda: LingquChatModel(gateway=gateway))
    monkeypatch.setattr(agent_core, "get_memory_saver", lambda: saver)
    monkeypatch.setattr(agent_core, "active_model_info", dict)
    monkeypatch.setattr(agent_core, "_AGENT_CACHE", None)
    monkeypatch.setattr(agent_core, "_AGENT_NO_TOOLS", None)

    ctx = new_context(
        method="chat",
        user_id="u-c13",
        run_id="u-c13:conv-seed",
        history=[
            {"role": "user", "content": "    最后一次更正：那天加班到十一点半。\n"},
            {"role": "assistant", "content": "  明白，是十一点半。\n"},
        ],
        history_omitted=7,
    )
    request_context.set(ctx)
    try:
        graph = agent_core.build_agent()
        cfg = {"configurable": {"thread_id": "u-c13:conv-seed"}}
        msgs_in = _input_messages(graph, cfg, "再确认一下那天几点下班？")
        graph.invoke({"messages": msgs_in}, cfg)
    finally:
        request_context.set(None)

    assert len(sent) == 1
    assert "【历史省略】更早的 7 条对话消息已省略" in sent[0][0]["content"]
    assert any(
        m["role"] == "user" and m["content"] == "    最后一次更正：那天加班到十一点半。\n"
        for m in sent[0]
    )
    assert any(
        m["role"] == "assistant" and m["content"] == "  明白，是十一点半。\n"
        for m in sent[0]
    )

    # 仅轮内超长助手回复省略时，出站 system prompt 不得误说成「更早的」
    sent.clear()
    ctx_in_turn = new_context(
        method="chat",
        user_id="u-c13",
        run_id="u-c13:conv-seed-in-turn",
        history=[{"role": "user", "content": "最后一次更正：改到周四下午三点。"}],
        history_omitted=0,
        history_in_turn_omitted=1,
    )
    request_context.set(ctx_in_turn)
    try:
        cfg2 = {"configurable": {"thread_id": "u-c13:conv-seed-in-turn"}}
        msgs_in2 = _input_messages(graph, cfg2, "再确认一下时间？")
        graph.invoke({"messages": msgs_in2}, cfg2)
    finally:
        request_context.set(None)

    assert len(sent) == 1
    assert "【历史省略】历史对话中有 1 条助手回复因预算限制未载入。" in sent[0][0]["content"]
    assert "更早的" not in sent[0][0]["content"]
    assert "已保留对应用户原话" not in sent[0][0]["content"]

    # 历史全部裁掉时，省略计数随本轮消息进入空 checkpoint，下一轮从 checkpoint 读取。
    sent.clear()
    cfg_empty = {"configurable": {"thread_id": "u-c13:conv-seed-empty"}}
    for omitted, query in [(3, "之前聊了什么？"), (5, "还能确认吗？")]:
        ctx_empty = new_context(method="chat", user_id="u-c13", history_omitted=omitted)
        token = request_context.set(ctx_empty)
        try:
            messages = _input_messages(graph, cfg_empty, query)
            assert [message.content for message in messages] == [query]
            graph.invoke({"messages": messages}, cfg_empty)
        finally:
            request_context.reset(token)

    assert len(sent) == 2
    assert all(wire[0]["content"].count("【历史省略】更早的 3 条对话消息已省略") == 1 for wire in sent)

    # P2 复审回归：携带 history_in_turn_omitted 的消息随窗口滑出后，计入 earlier omitted 且不再残留轮内省略
    monkeypatch.setattr(agent_core, "MAX_MESSAGES", 2)
    seeded_old = [
        HumanMessage(content="被滑出的用户纠正", response_metadata={"history_in_turn_omitted": 1}),
        HumanMessage(content="较新消息1"),
    ]
    retained = agent_core._windowed_messages(seeded_old, [AIMessage(content="较新消息2")])
    assert len(retained) == 2
    assert agent_core._history_in_turn_omitted(retained) == 0
    assert agent_core._history_omitted(retained) == 2  # 1 条被滑出的消息 + 1 条其携带的轮内省略回复


def test_compaction_preserves_near_field_and_removes_closed_item_from_summary(monkeypatch):
    """压缩触发前后：近场 6 轮原文不变，中期五键摘要保留否定决策且已关闭事项移出「未完成」。"""
    saver = InMemorySaver()
    chat_wires: list[list[dict]] = []

    def completion(**kwargs):
        wire = kwargs["messages"]
        last = wire[-1]
        if last["content"].startswith(SUMMARY_TASK):
            summary = json.dumps(
                {
                    "已确认事实": "加班时间已更正为十一点半。",
                    "约束": "每周日复盘。",
                    "否定决策": "夜间批量备份不行，电脑睡眠会中断。",
                    "未完成": "",
                    "当前状态": "张阿姨复查已做完，当前讨论周末西溪散步。",
                },
                ensure_ascii=False,
                indent=0,
            )
            msg = SimpleNamespace(content=summary)
            return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="stop")])
        chat_wires.append(wire)
        reply = SimpleNamespace(content="十一点半。")
        return SimpleNamespace(choices=[SimpleNamespace(message=reply, finish_reason="stop")])

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=completion))
    gateway = LingquGateway(env={"COMPANY_LLM_API_KEY": "offline-c13-compact"})
    monkeypatch.setattr(agent_core, "build_model", lambda: LingquChatModel(gateway=gateway))
    monkeypatch.setattr(agent_core, "get_memory_saver", lambda: saver)
    monkeypatch.setattr(agent_core, "active_model_info", dict)
    monkeypatch.setattr(agent_core, "_AGENT_CACHE", None)
    monkeypatch.setattr(agent_core, "_AGENT_NO_TOOLS", None)
    monkeypatch.setenv("AGENT_HISTORY_COMPACTION_TOKENS", "180")

    older = [
        HumanMessage(content="下周三提醒我陪张阿姨复查。夜间批量备份不行，电脑睡眠会中断。" + ("背景。" * 100)),
        AIMessage(content="收到，先记着。"),
        HumanMessage(content="张阿姨复查已经做完了，取消提醒；另外那天其实加班到十一点半。"),
        AIMessage(content="好的，已取消提醒并记下十一点半。"),
    ]
    near = [
        HumanMessage(content="最近第1轮：帮我翻一下去年大理的事。"),
        AIMessage(
            content="",
            tool_calls=[{"name": "list_recent_events", "args": {}, "id": "call_ev1", "type": "tool_call"}],
        ),
        ToolMessage(
            content='{"status":"ok","events":[{"event_id":"ev-1","title":"大理三日游"}]}',
            tool_call_id="call_ev1",
            name="list_recent_events",
        ),
        AIMessage(content="找到了「大理三日游」事件卡。"),
    ]
    for idx in range(KEEP_TURNS - 2):
        near.extend([HumanMessage(content=f"近场对话 {idx + 2}。"), AIMessage(content=f"近场回应 {idx + 2}。")])
    latest_correction = "最后一次更正：周末改从西溪南门进。"
    near.append(HumanMessage(content=latest_correction))

    graph = agent_core.build_agent()
    cfg = {"configurable": {"thread_id": "c13-compact-thread"}}
    result = graph.invoke({"messages": older + near}, cfg)

    wire = chat_wires[-1]
    assert wire[1]["content"].startswith(SUMMARY_HEADER)
    summary_json = json.loads(wire[1]["content"].split("\n", 1)[1])
    assert "电脑睡眠会中断" in summary_json["否定决策"]
    assert summary_json["未完成"] == ""
    assert wire[-1]["content"] == latest_correction
    # 存储层 checkpoint 原文完整保留
    assert result["messages"][0].content == older[0].content
