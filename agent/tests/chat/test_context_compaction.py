import json
import os
import re
import sys
from types import SimpleNamespace
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph.message import REMOVE_ALL_MESSAGES
from sqlalchemy.engine import make_url

from adapters.lingqu.gateway import LingquGateway
from agents import agent as agent_core
from agents import context_compaction
from agents.context_compaction import KEEP_TURNS, SUMMARY_HEADER, SUMMARY_TASK
from lingqu_chat_model import LingquChatModel
from utils.output_validator import build_evidence_refs

CORRECTION = "用户将那次加班的结束时间纠正为十一点。"
SECOND_CORRECTION = "第二次更正，那天其实加班到十二点。"
SECOND_SUMMARY = "用户将那次加班的结束时间纠正为十二点。"
TOOL_QUESTION = "请查这条测试记忆。"
TOOL_RESULT = "测试记忆编号是 384。"
TIME = re.compile(r"(?:加班到|纠正为)([一二三四五六七八九十]+点)")


class RecordingProvider:
    def __init__(self):
        self.chat_calls = []
        self.summary_calls = []
        self.summary_wire_bytes = 0
        self.tool_runs = []
        self.tool_result = TOOL_RESULT
        self.outcome = "ok"

    def complete(self, **kwargs):
        wire = kwargs["messages"]
        last = wire[-1]
        if last["content"].startswith(SUMMARY_TASK):
            assert not kwargs.get("tools")
            self.summary_wire_bytes += _wire_bytes(wire)
            return self._summarize(last["content"])

        assert [item["role"] for item in wire if item["role"] == "system"] == ["system"]
        assert wire[0]["role"] == "system"
        messages = tuple(wire[1:])
        self.chat_calls.append(messages)
        if last["role"] == "tool":
            return self._reply(TOOL_RESULT)
        if last["content"] == TOOL_QUESTION:
            function = SimpleNamespace(name="search_memories", arguments='{"query":"测试记忆"}')
            return self._reply("", finish="tool_calls", calls=[SimpleNamespace(function=function)])
        # Deliberately give later user turns priority over the older summary.
        times = TIME.findall(" ".join(item["content"] for item in messages if item["role"] == "user"))
        return self._reply(f"{times[-1]}。" if times else "好。")

    def _summarize(self, text):
        source = json.loads(text.removeprefix(SUMMARY_TASK))
        self.summary_calls.append(source)
        if self.outcome == "error":
            raise TimeoutError("test summary timeout")
        if self.outcome == "empty":
            return self._reply("")
        if self.outcome == "length":
            return self._reply(CORRECTION, finish="length")
        user_text = [item["text"] for item in source["older_turns"] if item["role"] == "user"]
        times = TIME.findall(" ".join([source["previous_summary"], *user_text]))
        summary = f"用户将那次加班的结束时间纠正为{times[-1]}。" if times else "早期对话记录了其他话题。"
        return self._reply(summary)

    @staticmethod
    def _reply(content, *, finish="stop", calls=()):
        message = SimpleNamespace(content=content, tool_calls=calls)
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason=finish)])


@pytest.fixture
def harness(monkeypatch):
    provider = RecordingProvider()
    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=provider.complete))
    fixture_key = "offline-compaction-fixture"
    gateway = LingquGateway(env={"COMPANY_LLM_API_KEY": fixture_key, "LINGQU_FALLBACK_ENABLED": "0"})
    checkpointer = MemorySaver()

    @tool
    def search_memories(query: str) -> str:
        """Return a read-only memory fixture."""
        provider.tool_runs.append(query)
        return provider.tool_result

    monkeypatch.setattr(agent_core, "_AGENT_CACHE", None)
    monkeypatch.setattr(agent_core, "_AGENT_NO_TOOLS", None)
    monkeypatch.setattr(agent_core, "active_model_info", dict)
    monkeypatch.setattr(agent_core, "get_memory_saver", lambda: checkpointer)
    monkeypatch.setattr(agent_core, "build_model", lambda: LingquChatModel(gateway=gateway))
    monkeypatch.setattr(agent_core, "_TOOL_LIST", lambda: [search_memories])
    monkeypatch.setenv("AGENT_HISTORY_COMPACTION_TOKENS", "200")
    return provider


def _config(thread="compaction"):
    return {"configurable": {"thread_id": thread}}


def _history():
    older = [
        HumanMessage(content="那天加班到十点。" * 90),
        AIMessage(content="记住了。"),
        HumanMessage(content="更正，那天其实加班到十一点。"),
        AIMessage(content="收到。"),
    ]
    recent = [
        HumanMessage(content="最近第一个问题。" * 45),
        AIMessage(
            content="",
            tool_calls=[{"name": "search_memories", "args": {}, "id": "call_recent", "type": "tool_call"}],
        ),
        ToolMessage(content="近期工具结果", tool_call_id="call_recent"),
        AIMessage(content="找到了。"),
    ]
    for i in range(KEEP_TURNS - 2):
        recent.extend([HumanMessage(content=f"最近话题 {i}。"), AIMessage(content="嗯。")])
    return older + recent + [HumanMessage(content="那天我几点下班？")]


def test_compacts_real_graph_and_rolls_summary_on_next_turn(harness):
    graph = agent_core.build_agent()
    history = _history()
    result = graph.invoke({"messages": history}, _config())

    assert result["messages"][-1].content == "十一点。"
    assert result["history_summary"]["text"] == CORRECTION
    assert len(result["messages"]) == len(history) + 1
    assert "更正，那天其实加班到十一点。" in str(harness.summary_calls[0]["older_turns"])
    first = harness.chat_calls[0]
    assert first[0]["content"].startswith(SUMMARY_HEADER)
    assert "加班到十点" not in str(first)
    assert first[2]["tool_calls"][0]["id"] == first[3]["tool_call_id"] == "call_recent"
    assert first[-1]["content"] == history[-1].content

    agent_core._AGENT_CACHE = None  # Recreate the graph while retaining only its checkpointer.
    restored = agent_core.build_agent()
    chunks = list(
        restored.stream({"messages": [HumanMessage(content="再确认一下。")]}, _config(), stream_mode="messages")
    )
    assert [message.content for message, _ in chunks if message.content] == ["十一点。"]
    assert len(harness.summary_calls) == 2
    assert harness.summary_calls[1]["previous_summary"] == CORRECTION
    assert "最近第一个问题" in str(harness.summary_calls[1]["older_turns"])
    assert "加班到十点" not in str(harness.summary_calls[1]["older_turns"])
    assert "call_recent" not in str(harness.chat_calls[-1])

    retry = agent_core.build_agent_no_tools()
    retry.invoke({"messages": [HumanMessage(content="再说一次。")]}, _config())
    assert len(harness.summary_calls) == 2
    assert harness.chat_calls[-1][0]["content"].startswith(SUMMARY_HEADER)


@pytest.mark.parametrize("outcome", ["error", "empty", "length"])
def test_failed_summary_keeps_original_history(harness, outcome):
    harness.outcome = outcome
    graph = agent_core.build_agent()
    result = graph.invoke({"messages": _history()}, _config())

    assert len(harness.summary_calls) == 1
    assert result.get("history_summary") is None
    assert "加班到十点" in harness.chat_calls[-1][0]["content"]
    assert harness.chat_calls[-1][-1]["content"] == "那天我几点下班？"


def test_two_corrections_in_one_compaction_keep_the_latest_value(harness):
    history = _history()
    history[4:4] = [HumanMessage(content=SECOND_CORRECTION), AIMessage(content="收到。")]
    result = agent_core.build_agent().invoke({"messages": history}, _config())

    source = [item["text"] for item in harness.summary_calls[0]["older_turns"] if item["role"] == "user"]
    assert source[-2:] == ["更正，那天其实加班到十一点。", SECOND_CORRECTION]
    assert result["history_summary"]["text"] == SECOND_SUMMARY
    assert _sent_summaries(harness.chat_calls[-1]) == [SECOND_SUMMARY]
    assert result["messages"][-1].content == "十二点。"


def test_reset_clears_summary_in_the_same_thread(harness):
    graph = agent_core.build_agent()
    config = _config()
    result = graph.invoke({"messages": _history()}, config)
    assert result["history_summary"]["text"] == CORRECTION

    retry = agent_core.build_agent_no_tools()
    retry.invoke({"messages": [RemoveMessage(id=REMOVE_ALL_MESSAGES), HumanMessage(content="清空后重新开始")]}, config)
    assert _sent_summaries(harness.chat_calls[-1]) == []
    assert retry.get_state(config).values.get("history_summary") is None


def test_correction_after_compaction_wins_in_recent_messages_then_rolls_into_summary(harness):
    graph = agent_core.build_agent()
    graph.invoke({"messages": _history()}, _config())
    result = graph.invoke({"messages": [HumanMessage(content=SECOND_CORRECTION)]}, _config())
    assert _sent_summaries(harness.chat_calls[-1]) == [CORRECTION]
    assert harness.chat_calls[-1][-1]["content"] == SECOND_CORRECTION
    assert result["messages"][-1].content == "十二点。"

    later = [
        msg
        for i in range(KEEP_TURNS - 1)
        for msg in (HumanMessage(content=f"另一个话题 {i}。" * 70), AIMessage(content="收到。"))
    ]
    result = graph.invoke({"messages": [*later, HumanMessage(content="再确认下班时间。")]}, _config())

    assert harness.summary_calls[-1]["previous_summary"] == CORRECTION
    assert any(item["text"] == SECOND_CORRECTION for item in harness.summary_calls[-1]["older_turns"])
    assert result["history_summary"]["text"] == SECOND_SUMMARY
    assert _sent_summaries(harness.chat_calls[-1]) == [SECOND_SUMMARY]
    assert result["messages"][-1].content == "十二点。"


def test_failed_refresh_keeps_last_good_summary_and_recent_history(harness):
    graph = agent_core.build_agent()
    first = graph.invoke({"messages": _history()}, _config())
    harness.outcome = "error"
    after_error = graph.invoke({"messages": [HumanMessage(content=SECOND_CORRECTION)]}, _config())

    assert len(harness.summary_calls) == 2
    assert after_error["history_summary"] == first["history_summary"]
    wire = harness.chat_calls[-1]
    assert _sent_summaries(wire) == [CORRECTION]
    assert any(item["content"].startswith("最近第一个问题") for item in wire)
    assert wire[-1]["content"] == SECOND_CORRECTION
    assert after_error["messages"][-1].content == "十二点。"


def test_short_history_and_other_threads_have_no_summary(harness):
    graph = agent_core.build_agent()
    graph.invoke({"messages": _history()}, _config())
    graph.invoke({"messages": [HumanMessage(content="新会话")]}, _config(thread="another"))

    assert len(harness.summary_calls) == 1
    assert harness.chat_calls[-1] == ({"role": "user", "content": "新会话"},)


def test_disabling_compaction_restores_full_model_history(harness, monkeypatch):
    graph = agent_core.build_agent()
    graph.invoke({"messages": _history()}, _config())
    monkeypatch.setenv("AGENT_HISTORY_COMPACTION_TOKENS", "0")
    agent_core._AGENT_CACHE = None

    restored = agent_core.build_agent()
    restored.invoke({"messages": [HumanMessage(content="再确认一下。")]}, _config())

    assert len(harness.summary_calls) == 1
    assert "加班到十点" in harness.chat_calls[-1][0]["content"]


def test_model_receives_lightweight_recall_but_checkpoint_preserves_evidence(harness, monkeypatch):
    monkeypatch.setenv("AGENT_HISTORY_COMPACTION_TOKENS", "0")
    hit = {"entry_id": "entry-1", "text": "原始记忆内容", "snippet": "原始记忆", "cite_as": "S1", "evidence_id": "ev-1"}
    summary = {"entry_id": "entry-2", "text": "摘要正文", "snippet": "摘要", "cite_as": "W1", "evidence_id": "ev-2"}
    harness.tool_result = json.dumps(
        {
            "status": "partial",
            "clarify": "你指哪一天？",
            "hits": [hit],
            "summaries": [summary],
            "memories": [
                {**hit, "id": "entry-1", "content": hit["text"], "summary": "独有摘要"},
                {**summary, "id": "entry-2", "content": summary["text"], "summary": summary["snippet"]},
            ],
        },
        ensure_ascii=False,
    )
    graph = agent_core.build_agent()
    result = graph.invoke({"messages": [HumanMessage(content=TOOL_QUESTION)]}, _config())

    raw = next(msg for msg in result["messages"] if isinstance(msg, ToolMessage))
    assert raw.content == harness.tool_result
    assert [ref["snippet"] for ref in build_evidence_refs(result["messages"])] == ["原始记忆", "摘要"]
    projected = json.loads(harness.chat_calls[-1][-1]["content"])
    assert projected["hits"] == [hit] and projected["summaries"] == [summary]
    assert projected["status"] == "partial" and projected["clarify"] == "你指哪一天？"
    assert projected["memories"][0]["id"] == "entry-1"
    assert projected["memories"][0]["summary"] == "独有摘要"
    assert all("content" not in row and "text" not in row for row in projected["memories"])
    assert harness.chat_calls[-1][-1]["tool_call_id"] == raw.tool_call_id

    graph.invoke({"messages": [HumanMessage(content="再确认。")]}, _config())
    assert next(item["content"] for item in harness.chat_calls[-1] if item["role"] == "tool") == json.dumps(
        projected, ensure_ascii=False, separators=(",", ":")
    )


def test_never_splits_or_replays_a_tool_exchange_across_the_cut(harness):
    history = _history()
    history[3] = AIMessage(
        content="",
        tool_calls=[{"name": "search_memories", "args": {}, "id": "call_old", "type": "tool_call"}],
    )
    history.insert(-1, ToolMessage(content="延迟补到的旧结果", tool_call_id="call_old"))
    result = agent_core.build_agent().invoke({"messages": history}, _config())

    assert result.get("history_summary") is None
    assert harness.summary_calls == []
    assert harness.tool_runs == []
    wire = harness.chat_calls[-1]
    assert any(call["id"] == "call_old" for item in wire for call in item.get("tool_calls", ()))
    assert any(item.get("tool_call_id") == "call_old" for item in wire)


def _sent_summaries(wire):
    return [
        json.loads(item["content"].split("\n", 1)[1])
        for item in wire
        if item["role"] == "user" and item["content"].startswith(SUMMARY_HEADER)
    ]


def _wire_bytes(wire):
    return len(json.dumps(wire, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


@pytest.fixture
def default_budget(monkeypatch):
    monkeypatch.delenv("AGENT_HISTORY_COMPACTION_TOKENS")
    compactions = []

    def capture(event, **fields):
        if event == "history_compacted":
            compactions.append(fields)

    monkeypatch.setattr(context_compaction, "log_event", capture)
    return compactions


def _budget_history(estimated_tokens, *, question="那天我几点下班？"):
    older = [HumanMessage(content="更正，那天其实加班到十一点。")]
    older.extend(HumanMessage(content=f"较早的话题 {index}。") for index in range(3))
    messages = []
    for message in older:
        messages.extend([message, AIMessage(content="收到。")])
    for index in range(KEEP_TURNS - 1):
        messages.extend([HumanMessage(content=f"最近话题 {index}。"), AIMessage(content="嗯。")])
    messages.append(HumanMessage(content=question))
    # Even-length padding increments the estimator by exactly one token per pair.
    padding = estimated_tokens - context_compaction._history_tokens(messages)
    per_turn, remainder = divmod(padding, len(older))
    for index, message in enumerate(older):
        message.content += "甲" * (2 * (per_turn + (index < remainder)))
        assert len(message.content) <= 8_000
    assert context_compaction._history_tokens(messages) == estimated_tokens
    return messages


@pytest.mark.parametrize("estimated_tokens", [11_999, 12_000, 12_001])
def test_default_budget_triggers_only_above_threshold(harness, default_budget, estimated_tokens):
    state = agent_core.build_agent().invoke({"messages": _budget_history(estimated_tokens)}, _config())

    assert bool(state.get("history_summary")) == (estimated_tokens > 12_000)
    assert len(harness.summary_calls) == int(estimated_tokens > 12_000)
    print(f"default boundary {estimated_tokens}: summary_calls={len(harness.summary_calls)}")


def test_default_budget_compacts_long_old_history_once(harness, default_budget, monkeypatch):
    graph = agent_core.build_agent()
    followups = [f"简短追问 {index}。" for index in range(8)]
    graph.invoke({"messages": _budget_history(14_000)}, _config("budget-on"))
    for question in followups:
        graph.invoke({"messages": [HumanMessage(content=question)]}, _config("budget-on"))
    assert len(default_budget) == len(harness.summary_calls) == 1
    first = default_budget[0]
    assert first["tokens_before"] == 14_000
    assert first["tokens_after"] < 12_000
    enabled_bytes = sum(map(_wire_bytes, harness.chat_calls)) + harness.summary_wire_bytes

    monkeypatch.setenv("AGENT_HISTORY_COMPACTION_TOKENS", "0")
    monkeypatch.setattr(agent_core, "_AGENT_CACHE", None)
    baseline = agent_core.build_agent()
    call_count = len(harness.chat_calls)
    baseline.invoke({"messages": _budget_history(14_000)}, _config("budget-off"))
    for question in followups:
        baseline.invoke({"messages": [HumanMessage(content=question)]}, _config("budget-off"))
    disabled_bytes = sum(map(_wire_bytes, harness.chat_calls[call_count:]))
    assert len(harness.summary_calls) == 1
    assert enabled_bytes < disabled_bytes
    print(
        f"default long history: {first['tokens_before']} -> {first['tokens_after']} estimated tokens; "
        f"8 short followups, 1 summary; wire bytes off={disabled_bytes}, on={enabled_bytes}"
    )


def test_default_budget_keeps_large_recent_tool_result_until_it_ages_out(harness, default_budget):
    harness.tool_result = "长工具正文。" * 4_700
    graph = agent_core.build_agent()
    graph.invoke({"messages": _budget_history(1_200, question=TOOL_QUESTION)}, _config())
    tool_wire = harness.chat_calls[-1]
    assert tool_wire[-1]["content"] == harness.tool_result
    assert not harness.summary_calls

    for followup in range(KEEP_TURNS):
        graph.invoke({"messages": [HumanMessage(content=f"简短追问 {followup}。")]}, _config())
        results = [item for item in harness.chat_calls[-1] if item["role"] == "tool"]
        assert bool(results) == (followup < KEEP_TURNS - 1)
        if results:
            assert results == [tool_wire[-1]]

    assert harness.tool_runs == ["测试记忆"]
    assert len(harness.summary_calls) == len(default_budget)
    estimates = [event["tokens_after"] for event in default_budget]
    assert estimates[0] > 12_000 and estimates[-1] < 12_000
    print(
        f"default recent tool: {len(harness.tool_result)} chars; "
        f"post-compaction estimates={estimates}; tool_runs={len(harness.tool_runs)}"
    )


@pytest.fixture
def postgres_dsn():
    raw = os.getenv("DATABASE_URL")
    if not raw:
        pytest.skip("DATABASE_URL must point to an isolated PostgreSQL test database")
    url = make_url(raw)
    if url.get_backend_name() != "postgresql" or "test" not in (url.database or "").lower():
        pytest.fail("Expected a PostgreSQL database with 'test' in the name", pytrace=False)
    return url.set(drivername="postgresql").render_as_string(hide_password=False)


@pytest.mark.parametrize("compaction", [False, True], ids=["off", "on"])
def test_postgres_replay_after_reopening_checkpoint(harness, postgres_dsn, compaction, monkeypatch):
    if not compaction:
        monkeypatch.setenv("AGENT_HISTORY_COMPACTION_TOKENS", "0")
    thread_id = uuid4().hex
    config = _config(thread_id)
    checkpoint_ready = False
    try:
        with PostgresSaver.from_conn_string(postgres_dsn) as saver:
            saver.setup()
            checkpoint_ready = True
            monkeypatch.setattr(agent_core, "get_memory_saver", lambda: saver)
            graph = agent_core.build_agent()
            graph.invoke({"messages": _history()}, config)
            result = graph.invoke({"messages": [HumanMessage(content=TOOL_QUESTION)]}, config)
            assert result["messages"][-1].content == TOOL_RESULT
            assert harness.tool_runs == ["测试记忆"]
            summary = result.get("history_summary")
            assert bool(summary) == compaction

        agent_core._AGENT_CACHE = None
        with PostgresSaver.from_conn_string(postgres_dsn) as restored_saver:
            monkeypatch.setattr(agent_core, "get_memory_saver", lambda: restored_saver)
            restored = agent_core.build_agent()
            assert restored.get_state(config).values.get("history_summary") == summary
            result = restored.invoke({"messages": [HumanMessage(content="再确认下班时间。")]}, config)
            assert result["messages"][-1].content == "十一点。"
            assert _sent_summaries(harness.chat_calls[-1]) == ([CORRECTION] if compaction else [])
            assert harness.tool_runs == ["测试记忆"]
    finally:
        if checkpoint_ready:
            with PostgresSaver.from_conn_string(postgres_dsn) as cleanup_saver:
                cleanup_saver.delete_thread(thread_id)
