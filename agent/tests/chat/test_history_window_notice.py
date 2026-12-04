import sys
from types import SimpleNamespace

import pytest
from langchain_core.messages import HumanMessage, RemoveMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph.message import REMOVE_ALL_MESSAGES

from adapters.lingqu.gateway import LingquGateway
from agents import agent as agent_core
from lingqu_chat_model import LingquChatModel


@pytest.fixture
def wire_replay(monkeypatch):
    saver = InMemorySaver()
    sent = []
    replies = []

    def completion(**kwargs):
        sent.append(kwargs["messages"])
        message = replies.pop(0) if replies else SimpleNamespace(content="收到。")
        finish = "tool_calls" if getattr(message, "tool_calls", None) else "stop"
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason=finish)])

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=completion))
    gateway = LingquGateway(env={"COMPANY_LLM_API_KEY": "offline-fixture"})
    monkeypatch.setattr(agent_core, "MAX_MESSAGES", 4)
    monkeypatch.setattr(agent_core, "build_model", lambda: LingquChatModel(gateway=gateway))
    monkeypatch.setattr(agent_core, "get_memory_saver", lambda: saver)
    monkeypatch.setattr(agent_core, "active_model_info", dict)
    monkeypatch.setattr(agent_core, "_AGENT_CACHE", None)
    monkeypatch.setattr(agent_core, "_AGENT_NO_TOOLS", None)
    return sent, replies


def _turn(agent, config, text):
    return agent.invoke({"messages": [HumanMessage(content=text)]}, config)


@pytest.mark.parametrize("streaming", [False, True])
def test_notice_accumulates_after_checkpoint_restore_and_stays_out_of_history(wire_replay, streaming):
    sent, _ = wire_replay
    config = {"configurable": {"thread_id": "window"}}
    graph = agent_core.build_agent()

    _turn(graph, config, "第一轮")
    _turn(graph, config, "第二轮")
    if streaming:
        list(graph.stream({"messages": [HumanMessage(content="第三轮")]}, config, stream_mode="messages"))
    else:
        _turn(graph, config, "第三轮")

    assert all("【历史省略】" not in wire[0]["content"] for wire in sent[:2])
    assert sent[-1][0]["role"] == "system"
    assert sent[-1][0]["content"].count("【历史省略】") == 1
    assert "更早的 1 条对话消息已省略" in sent[-1][0]["content"]

    # The retry graph is built separately and restores the same thread.
    retry = agent_core.build_agent_no_tools()
    _turn(retry, config, "第四轮")
    system = sent[-1][0]["content"]
    assert system.count("【历史省略】") == 1
    assert "更早的 3 条对话消息已省略" in system
    stored = retry.get_state(config).values["messages"]
    assert len(stored) == 4
    assert [message.type for message in stored] == ["human", "ai", "human", "ai"]
    assert all("【历史省略】" not in message.content for message in stored)
    assert all("history_window_omitted" not in message for message in sent[-1])

    _turn(graph, {"configurable": {"thread_id": "fresh"}}, "另一段对话")
    assert "【历史省略】" not in sent[-1][0]["content"]

    retry.invoke(
        {"messages": [RemoveMessage(id=REMOVE_ALL_MESSAGES), HumanMessage(content="清空后重新开始")]},
        config,
    )
    assert "【历史省略】" not in sent[-1][0]["content"]


def test_trimming_tool_group_keeps_wire_history_valid(wire_replay, monkeypatch):
    sent, replies = wire_replay

    def lookup(query: str) -> str:
        """返回本地查找结果。"""
        return query

    monkeypatch.setattr(agent_core, "_TOOL_LIST", lambda: [lookup])
    replies.append(
        SimpleNamespace(
            content="",
            tool_calls=[
                SimpleNamespace(id=call_id, function=SimpleNamespace(name="lookup", arguments='{"query":"本地"}'))
                for call_id in ("call_a", "call_b")
            ],
        )
    )
    graph = agent_core.build_agent()
    config = {"configurable": {"thread_id": "parallel-tools"}}
    _turn(graph, config, "查找两次")

    tool_wire = sent[-1]
    assert [message["role"] for message in tool_wire] == ["system", "user", "assistant", "tool", "tool"]
    calls = tool_wire[2]["tool_calls"]
    assert [call["id"] for call in calls] == [message["tool_call_id"] for message in tool_wire[3:]]

    _turn(graph, config, "下一轮")
    assert [message["role"] for message in sent[-1]] == ["system", "assistant", "user"]
    assert "更早的 4 条对话消息已省略" in sent[-1][0]["content"]


def test_restored_checkpoint_already_over_window_reports_actual_omissions(wire_replay, monkeypatch):
    sent, _ = wire_replay
    config = {"configurable": {"thread_id": "old-window"}}
    monkeypatch.setattr(agent_core, "MAX_MESSAGES", 10)
    graph = agent_core.build_agent()
    for turn in range(3):
        _turn(graph, config, f"历史第 {turn + 1} 轮")
    assert len(graph.get_state(config).values["messages"]) == 6

    monkeypatch.setattr(agent_core, "MAX_MESSAGES", 4)
    _turn(agent_core.build_agent_no_tools(), config, "恢复旧会话")
    assert "更早的 3 条对话消息已省略" in sent[-1][0]["content"]
