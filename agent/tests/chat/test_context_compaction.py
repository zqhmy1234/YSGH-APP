import json
import os
import re
import sys
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage, RemoveMessage, ToolMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.postgres import PostgresSaver
from langgraph.graph.message import REMOVE_ALL_MESSAGES
from sqlalchemy.engine import make_url

from adapters.lingqu.gateway import LingquGateway
from agents import agent as agent_core, context_compaction
from agents.context_compaction import KEEP_TURNS, MAX_SUMMARY_CHARS, SKELETON_GAP, SUMMARY_HEADER, SUMMARY_TASK
from agents.history_summary_check import SUMMARY_CHECK_TASK
from agents.tool_history import HISTORICAL_TOOL_PREFIX, MAX_HISTORICAL_LINE_CHARS
from lingqu_chat_model import LingquChatModel
from utils.output_validator import build_evidence_refs, stream_agent_with_validation
from yishu.context_budget import ContextBudgetBlockedError, _estimate
from yishu.turn_markers import validation_feedback_metadata


def _summary(*, fact="", constraint="", rejection="", pending="", status=""):
    return json.dumps(
        {"已确认事实": fact, "约束": constraint, "否定决策": rejection, "未完成": pending, "当前状态": status},
        ensure_ascii=False,
        indent=0,
    )


CORRECTED_FACT = "用户将那次加班的结束时间纠正为十一点。"
CORRECTION = _summary(fact=CORRECTED_FACT)
SECOND_CORRECTION = "第二次更正，那天其实加班到十二点。"
SECOND_SUMMARY = _summary(fact="用户将那次加班的结束时间纠正为十二点。")
REJECTION_QUESTION = "上次那个办法为什么不行？"
REJECTION_PREFIX = "夜间批量备份不可行"
REJECTION_REASON = f"{REJECTION_PREFIX}，因为电脑睡眠会中断备份。"
TOOL_QUESTION = "请查这条测试记忆。"
TOOL_RESULT = "测试记忆编号是 384。"
TIME = re.compile(r"(?:加班到|纠正为)([一二三四五六七八九十]+点)")


class RecordingProvider:
    def __init__(self):
        self.chat_calls = []
        self.summary_calls = []
        self.summary_wire_bytes = 0
        self.summary_checks = []
        self.check_reply = '{"verdict":"no_constraints","checks":[]}'
        self.check_finish = "stop"
        self.tool_runs = []
        self.tool_result = TOOL_RESULT
        self.outcome = "ok"
        self.summary_reply = None

    def complete(self, **kwargs):
        wire = kwargs["messages"]
        last = wire[-1]
        if wire[0].get("content") == SUMMARY_CHECK_TASK:
            assert not kwargs.get("tools")
            self.summary_checks.append(json.loads(last["content"]))
            if self.check_finish == "timeout":
                raise TimeoutError("offline summary-check timeout")
            return self._reply(self.check_reply, finish=self.check_finish)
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
        if last["content"] == REJECTION_QUESTION:
            # This offline reply reads the reason only from the actual outbound section.
            summaries = _sent_summaries(messages)
            reason = json.loads(summaries[0])["否定决策"] if summaries else ""
            return self._reply(reason or "缺少先前决定。")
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
        if self.outcome == "tool_calls":
            function = SimpleNamespace(name="search_memories", arguments='{"query":"测试记忆"}')
            return self._reply(CORRECTION, finish="tool_calls", calls=[SimpleNamespace(function=function)])
        if self.summary_reply is not None:
            return self._reply(self.summary_reply)
        user_text = [item["text"] for item in source["older_turns"] if item["role"] == "user"]
        times = TIME.findall(" ".join([source["previous_summary"], *user_text]))
        summary = f"用户将那次加班的结束时间纠正为{times[-1]}。" if times else "早期对话记录了其他话题。"
        rejection = next((text.split("\n", 1)[0] for text in user_text if text.startswith(REJECTION_PREFIX)), "")
        return self._reply(_summary(fact=summary, rejection=rejection))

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
    monkeypatch.delenv("AGENT_HISTORY_SUMMARY_CHECK", raising=False)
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


@pytest.mark.parametrize("outcome", ["error", "empty", "length", "tool_calls"])
def test_failed_summary_keeps_original_history(harness, outcome):
    harness.outcome = outcome
    graph = agent_core.build_agent()
    result = graph.invoke({"messages": _history()}, _config())

    assert len(harness.summary_calls) == 1
    assert result.get("history_summary") is None
    assert "加班到十点" in harness.chat_calls[-1][0]["content"]
    assert harness.chat_calls[-1][-1]["content"] == "那天我几点下班？"
    assert harness.tool_runs == []


@pytest.mark.parametrize(
    "bad_reply",
    [
        "只有散文摘要。",
        '{"已确认事实":"旧值"}',
        CORRECTION.replace('"约束": ""', '"约束": ["待确认"]'),
        CORRECTION.replace('"约束": ""', '"约束": "原约束", "约束": "覆盖值"'),
        CORRECTION.replace('"约束": ""', '"额外字段": "额外", "约束": ""'),
        _summary(fact=" \t", status="\n"),
        _summary(fact="无效控制字符\x00"),
        _summary(fact="超长" * 600),
    ],
    ids=["not-json", "missing", "not-string", "duplicate", "extra", "empty", "control", "over-cap"],
)
def test_invalid_structure_preserves_previous_checkpoint_before_self_check(harness, monkeypatch, bad_reply):
    monkeypatch.setenv("AGENT_HISTORY_SUMMARY_CHECK", "1")
    graph = agent_core.build_agent()
    first = graph.invoke({"messages": _history()}, _config())
    harness.summary_reply = bad_reply

    result = graph.invoke({"messages": [HumanMessage(content=SECOND_CORRECTION)]}, _config())

    assert len(harness.summary_calls) == 2 and len(harness.summary_checks) == 1
    assert result["history_summary"] == first["history_summary"]
    assert _sent_summaries(harness.chat_calls[-1]) == [CORRECTION]
    assert result["messages"][-1].content == "十二点。"


def test_summary_orders_all_five_fields_in_the_complete_1200_character_block(harness):
    prefix = '确认过"引号"、反斜杠\\和换行\n仍作为一个字段。'
    padding = MAX_SUMMARY_CHARS - len(SUMMARY_HEADER) - 1 - len(_summary(fact=prefix))
    fact = prefix + "字" * padding
    fields = json.loads(_summary(fact=fact))
    harness.summary_reply = json.dumps(dict(reversed(list(fields.items()))), ensure_ascii=False)

    result = agent_core.build_agent().invoke({"messages": _budget_history(12_001)}, _config())

    wire_summary = harness.chat_calls[-1][0]["content"]
    saved = result["history_summary"]["text"]
    assert saved == _summary(fact=fact)
    assert wire_summary == f"{SUMMARY_HEADER}\n{saved}"
    assert len(wire_summary) == 1_200


def test_compacted_rejected_method_keeps_its_reason_in_the_outbound_summary(harness):
    history = _history()
    history[0] = HumanMessage(content=REJECTION_REASON + "\n" + ("随后把问题记在手账上。" * 180))
    history[1] = AIMessage(content="收到。这条路先不继续。")
    history[-1] = HumanMessage(content=REJECTION_QUESTION)

    result = agent_core.build_agent().invoke({"messages": history}, _config())

    wire = harness.chat_calls[-1]
    summary = json.loads(_sent_summaries(wire)[0])
    assert summary["否定决策"].startswith(REJECTION_REASON)
    assert result["messages"][-1].content.startswith(REJECTION_REASON)
    assert all(REJECTION_PREFIX not in item["content"] for item in wire[1:])
    assert result["messages"][0].content == history[0].content


@pytest.mark.parametrize("legacy_padding", ["", '带引号"和反斜杠\\的旧内容\t' * 150], ids=["short", "oversize"])
def test_legacy_checkpoint_recovers_then_rolls_from_its_complete_text(harness, legacy_padding):
    graph = agent_core.build_agent()
    history = _history()[:-1]
    history[2] = HumanMessage(id="legacy-cursor", content=SECOND_CORRECTION)
    legacy_text = "旧摘要开头。" + legacy_padding + CORRECTED_FACT
    legacy = {"text": legacy_text, "first_remaining_id": "legacy-cursor"}
    config = _config("old-checkpoint")
    graph.update_state(config, {"messages": history, "history_summary": legacy}, as_node="model")

    agent_core._AGENT_CACHE = None
    restored = agent_core.build_agent()
    assert restored.get_state(config).values["history_summary"] == legacy
    harness.summary_reply = "无法解析的刷新结果"
    failed = restored.invoke({"messages": [HumanMessage(content="再确认下班时间。")]}, config)

    assert harness.summary_calls[0]["previous_summary"] == legacy_text
    assert failed["history_summary"] == legacy
    wire = harness.chat_calls[-1]
    projected = json.loads(_sent_summaries(wire)[0])
    assert list(projected) == ["已确认事实", "约束", "否定决策", "未完成", "当前状态"]
    assert projected["当前状态"].endswith(CORRECTED_FACT)
    if legacy_padding:
        assert "旧摘要前段省略" in projected["当前状态"]
    else:
        assert projected["当前状态"] == "旧摘要未分类：" + legacy_text
    assert len(wire[0]["content"]) <= 1_200
    assert failed["messages"][0].content == history[0].content
    assert failed["messages"][-1].content == "十二点。"

    harness.summary_reply = None
    refreshed = restored.invoke({"messages": [HumanMessage(content="请记住我最新说的时间。")]}, config)
    assert harness.summary_calls[-1]["previous_summary"] == legacy_text
    assert refreshed["history_summary"]["text"] == SECOND_SUMMARY
    assert refreshed["history_summary"]["first_remaining_id"] != "legacy-cursor"
    assert _sent_summaries(harness.chat_calls[-1]) == [SECOND_SUMMARY]


def test_skeleton_only_shortens_eligible_old_replies_until_the_budget_fits(harness, monkeypatch):
    history = _history()
    first_reply = "较早回复开头。" + "展开的背景。" * 110 + "较早回复结尾。"
    second_reply = "第二轮仍然完整。" * 40
    recent_reply = "近场必须保留。" * 85
    history[1] = AIMessage(id="first-reply", content=first_reply)
    history[3] = AIMessage(content=second_reply)
    history[-2] = AIMessage(content=recent_reply)
    monkeypatch.setenv("AGENT_HISTORY_COMPACTION_TOKENS", str(context_compaction._history_tokens(history) - 100))
    graph = agent_core.build_agent()
    result = graph.invoke({"messages": history}, _config())
    wire = harness.chat_calls[-1]

    assert result.get("history_summary") is None
    assert harness.summary_calls == []
    assert wire[0]["content"] == history[0].content
    assert SKELETON_GAP in wire[1]["content"]
    assert wire[1]["content"].startswith("较早回复开头。")
    assert wire[1]["content"].endswith("较早回复结尾。")
    assert wire[2]["content"] == history[2].content
    assert wire[3]["content"] == second_reply
    assert wire[-2]["content"] == recent_reply
    assert wire[5]["tool_calls"][0]["id"] == wire[6]["tool_call_id"] == "call_recent"
    assert result["messages"][1].id == "first-reply"
    assert result["messages"][1].content == first_reply

    monkeypatch.setenv("AGENT_HISTORY_COMPACTION_TOKENS", "0")
    monkeypatch.setattr(agent_core, "_AGENT_CACHE", None)
    restored = agent_core.build_agent()
    restored.invoke({"messages": [HumanMessage(content="再确认一次。")]}, _config())
    assert SKELETON_GAP not in str(harness.chat_calls[-1])
    assert harness.chat_calls[-1][1]["content"] == first_reply


def test_summary_failure_uses_skeleton_but_summary_reads_unabridged_checkpoint(harness):
    history = _history()
    old_reply = "详细回复开头。" + "过去的答复细节。" * 100 + "详细回复结尾。"
    history[1] = AIMessage(content=old_reply)
    harness.outcome = "error"

    result = agent_core.build_agent().invoke({"messages": history}, _config())
    assert result.get("history_summary") is None
    assert len(harness.summary_calls) == 1
    assert {"role": "assistant", "text": old_reply} in harness.summary_calls[0]["older_turns"]
    assert SKELETON_GAP in harness.chat_calls[-1][1]["content"]
    assert result["messages"][1].content == old_reply
    assert result["messages"][-1].content == "十一点。"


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


def test_summary_check_accepts_evidence_and_stays_out_of_stream(harness, monkeypatch):
    monkeypatch.setenv("AGENT_HISTORY_SUMMARY_CHECK", "1")
    harness.check_reply = json.dumps(
        {
            "verdict": "preserved",
            "checks": [{"source": "更正，那天其实加班到十一点。", "evidence": CORRECTED_FACT}],
        },
        ensure_ascii=False,
    )
    graph = agent_core.build_agent()
    config = _config()
    chunks = list(graph.stream({"messages": _history()}, config, stream_mode="messages"))

    assert [message.content for message, _ in chunks if message.content] == ["十一点。"]
    assert len(harness.summary_calls) == len(harness.summary_checks) == 1
    check = harness.summary_checks[0]
    assert check["older_turns"] == harness.summary_calls[0]["older_turns"]
    assert check["candidate_summary"] == CORRECTION
    assert any(item["text"].startswith("最近第一个问题") for item in check["retained_turns"])
    assert "近期工具结果" not in str(check)
    state = graph.get_state(config).values
    assert state["history_summary"]["text"] == CORRECTION
    assert "更正，那天其实加班到十一点。" in [message.content for message in state["messages"]]
    assert _sent_summaries(harness.chat_calls[-1]) == [CORRECTION]


@pytest.mark.parametrize(
    ("check_reply", "finish", "outcome"),
    [
        ('{"verdict":"missing","checks":[]}', "stop", "missing"),
        ("ordinary text", "stop", "invalid_response"),
        ('{"verdict":"preserved","checks":[]}', "stop", "invalid_response"),
        ('{"verdict":"no_constraints","checks":[]}', "length", "invalid_response"),
        (
            '{"verdict":"preserved","checks":[{"source":"更正","evidence":"编造出来的证据"}]}',
            "stop",
            "invalid_evidence",
        ),
        (
            '{"verdict":"preserved","checks":[{"source":"编造出来的原文","evidence":"十一点"}]}',
            "stop",
            "invalid_evidence",
        ),
        ("", "timeout", "unavailable"),
    ],
)
def test_summary_check_rejects_unverified_candidate(harness, monkeypatch, caplog, check_reply, finish, outcome):
    monkeypatch.setenv("AGENT_HISTORY_SUMMARY_CHECK", "1")
    monkeypatch.setenv("AGENT_DEBUG_LLM_BODY", "1")
    harness.check_reply = check_reply
    harness.check_finish = finish
    history = _history()
    marker = "已排除自动删除，要求每次先由我确认。"
    history[0] = HumanMessage(content=history[0].content + marker)

    result = agent_core.build_agent().invoke({"messages": history}, _config())

    assert len(harness.summary_calls) == len(harness.summary_checks) == 1
    assert result.get("history_summary") is None
    assert _sent_summaries(harness.chat_calls[-1]) == []
    assert result["messages"][0].content.endswith(marker)
    assert harness.chat_calls[-1][0]["content"].endswith(marker)
    assert "history_summary_check" in caplog.text
    assert f"outcome={outcome}" in caplog.text
    assert marker not in caplog.text


def test_summary_check_rejected_refresh_retains_last_verified_cursor(harness, monkeypatch):
    monkeypatch.setenv("AGENT_HISTORY_SUMMARY_CHECK", "1")
    graph = agent_core.build_agent()
    config = _config()
    first = graph.invoke({"messages": _history()}, config)
    harness.check_reply = '{"verdict":"missing","checks":[]}'
    result = graph.invoke({"messages": [HumanMessage(content=SECOND_CORRECTION)]}, config)

    assert len(harness.summary_calls) == len(harness.summary_checks) == 2
    assert harness.summary_checks[-1]["previous_summary"] == CORRECTION
    assert result["history_summary"] == first["history_summary"]
    assert _sent_summaries(harness.chat_calls[-1]) == [CORRECTION]
    assert result["messages"][-1].content == "十二点。"


def test_summary_check_runs_only_when_summary_candidate_reaches_commit(harness, monkeypatch):
    graph = agent_core.build_agent()
    graph.invoke({"messages": _history()}, _config("default-off"))
    assert len(harness.summary_calls) == 1
    assert harness.summary_checks == []

    monkeypatch.setenv("AGENT_HISTORY_SUMMARY_CHECK", "1")
    monkeypatch.setattr(agent_core, "_AGENT_CACHE", None)
    graph = agent_core.build_agent()
    graph.invoke({"messages": [HumanMessage(content="短对话")]}, _config("no-summary"))
    harness.outcome = "length"
    graph.invoke({"messages": _history()}, _config("incomplete-summary"))
    assert len(harness.summary_calls) == 2
    assert harness.summary_checks == []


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
    next_wire = harness.chat_calls[-1]
    prior_tool = next(item for item in next_wire if item["role"] == "tool")
    assert prior_tool["tool_call_id"] == raw.tool_call_id
    assert prior_tool["content"].startswith(f"{HISTORICAL_TOOL_PREFIX}search_memories|")
    assert f"ref=call:{raw.tool_call_id}" in prior_tool["content"]
    assert len(prior_tool["content"]) <= MAX_HISTORICAL_LINE_CHARS
    # Checkpoint raw payload and evidence refs stay intact across turns.
    stored_after = graph.get_state(_config()).values["messages"]
    stored_raw = next(
        msg for msg in stored_after if isinstance(msg, ToolMessage) and msg.tool_call_id == raw.tool_call_id
    )
    assert stored_raw.content == harness.tool_result
    assert [ref["snippet"] for ref in build_evidence_refs(result["messages"])] == ["原始记忆", "摘要"]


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
        item["content"].split("\n", 1)[1]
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
    first_result = graph.invoke({"messages": _budget_history(1_200, question=TOOL_QUESTION)}, _config())
    tool_wire = harness.chat_calls[-1]
    assert tool_wire[-1]["content"] == harness.tool_result
    assert not harness.summary_calls
    call_id = tool_wire[-1]["tool_call_id"]

    for followup in range(KEEP_TURNS):
        graph.invoke({"messages": [HumanMessage(content=f"简短追问 {followup}。")]}, _config())
        wire = harness.chat_calls[-1]
        results = [item for item in wire if item["role"] == "tool"]
        assert len(results) == 1
        assert results[0]["tool_call_id"] == call_id
        assert results[0]["content"].startswith(f"{HISTORICAL_TOOL_PREFIX}search_memories|")
        assert f"ref=call:{call_id}" in results[0]["content"]
        assert len(results[0]["content"]) <= MAX_HISTORICAL_LINE_CHARS
        assert any(call["id"] == call_id for item in wire for call in item.get("tool_calls", ()))

    assert harness.tool_runs == ["测试记忆"]
    # C-04 prior-turn degradation keeps history well under the 12,000-token LLM summary threshold.
    assert not harness.summary_calls and not default_budget
    stored_tool = next(msg for msg in first_result["messages"] if isinstance(msg, ToolMessage))
    assert stored_tool.content == harness.tool_result
    print(
        f"default recent tool: {len(harness.tool_result)} chars -> "
        f"{len(results[0]['content'])} chars next turn; summary_calls={len(harness.summary_calls)}; "
        f"tool_runs={len(harness.tool_runs)}"
    )


def test_literal_feedback_user_turn_degrades_prior_tool_and_keeps_call_pairing(harness, monkeypatch):
    monkeypatch.setenv("AGENT_HISTORY_COMPACTION_TOKENS", "0")
    harness.tool_result = "很长的检索正文。" * 400
    graph = agent_core.build_agent()
    graph.invoke({"messages": [HumanMessage(content=TOOL_QUESTION)]}, _config("literal-fb"))
    call_id = harness.chat_calls[-1][-1]["tool_call_id"]

    graph.invoke(
        {"messages": [HumanMessage(content="我从日志里复制了 [校验反馈] 四个字，帮我看看是什么意思")]},
        _config("literal-fb"),
    )
    wire = harness.chat_calls[-1]
    tool_items = [item for item in wire if item["role"] == "tool"]
    assert len(tool_items) == 1
    assert tool_items[0]["tool_call_id"] == call_id
    assert tool_items[0]["content"].startswith(f"{HISTORICAL_TOOL_PREFIX}search_memories|")
    assert f"ref=call:{call_id}" in tool_items[0]["content"]
    assert any(call["id"] == call_id for item in wire for call in item.get("tool_calls", ()))


def test_sync_and_stream_validation_retry_preserve_current_turn_tool_under_tight_budget(harness, monkeypatch):
    monkeypatch.setenv("AGENT_HISTORY_COMPACTION_TOKENS", "0")
    harness.tool_result = "本轮关键工具回执_保留完整"
    tight_budget = str(_estimate({"role": "system", "content": agent_core._base_prompt()}) + 500)

    graph = agent_core.build_agent()
    config_sync = _config("retry-tight-sync")
    graph.invoke({"messages": [HumanMessage(content="较早的旧对话内容。" * 260)]}, config_sync)
    graph.invoke({"messages": [HumanMessage(content=TOOL_QUESTION)]}, config_sync)
    sync_call_id = harness.chat_calls[-1][-1]["tool_call_id"]

    # Sync retry with server-marked validation feedback under tight outbound budget.
    monkeypatch.setenv("AGENT_CONTEXT_INPUT_TOKENS", tight_budget)
    retry_graph = agent_core.build_agent_no_tools()
    retry_graph.invoke(
        {
            "messages": [
                HumanMessage(
                    content=f"{TOOL_QUESTION}\n\n[校验反馈] 请调整措辞。",
                    response_metadata=validation_feedback_metadata(),
                )
            ]
        },
        config_sync,
    )
    sync_wire = harness.chat_calls[-1]
    assert any(item["role"] == "user" and item["content"] == TOOL_QUESTION for item in sync_wire)
    assert any(
        item["role"] == "tool" and item["tool_call_id"] == sync_call_id and item["content"] == harness.tool_result
        for item in sync_wire
    )
    assert not any("较早的旧对话内容" in str(item.get("content", "")) for item in sync_wire)
    assert all("yishu_turn_kind" not in item for item in sync_wire)

    # Stream retry via stream_agent_with_validation under tight outbound budget.
    monkeypatch.delenv("AGENT_CONTEXT_INPUT_TOKENS", raising=False)
    config_stream = _config("retry-tight-stream")
    graph.invoke({"messages": [HumanMessage(content="流式更早旧对话。" * 260)]}, config_stream)
    monkeypatch.setattr(
        "utils.output_validator.OutputValidator.validate",
        lambda self, reply, msgs=None: (False, "回复里夹了英文") if "重试已修正" not in reply else (True, ""),
    )
    retry_wires = []

    def _stream_complete(**kwargs):
        wire = kwargs["messages"]
        if any("[校验反馈]" in str(item.get("content", "")) for item in wire if item.get("role") == "user"):
            retry_wires.append(wire)
            return harness._reply("重试已修正。")
        return harness.complete(**kwargs)

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=_stream_complete))
    monkeypatch.setenv("AGENT_CONTEXT_INPUT_TOKENS", tight_budget)
    events = list(stream_agent_with_validation(graph, TOOL_QUESTION, config_stream, max_rounds=2))
    assert any(kind == "replace" and payload == "重试已修正。" for kind, payload in events)
    assert len(retry_wires) == 1
    stream_wire = retry_wires[0]
    assert stream_wire[0]["role"] == "system" and "省略了" in stream_wire[0]["content"]
    assert any(item["role"] == "user" and item["content"] == TOOL_QUESTION for item in stream_wire)
    assert any(item["role"] == "tool" and item["content"] == harness.tool_result for item in stream_wire)
    assert not any("流式更早旧对话" in str(item.get("content", "")) for item in stream_wire)
    assert all("yishu_turn_kind" not in item for item in stream_wire)


def test_person_exists_next_turn_update_uses_full_uuid_from_c04_history(monkeypatch):
    """Turn 1 calls real record_person(mode=create) -> status=exists with a 36-char UUID;
    turn 2 reads the full UUID from the C-04 one-line history projection and updates it.
    """
    from clients.backend_client import BackendResponse
    from tools import person_tools

    full_uuid = "12345678-9abc-4def-8123-456789abcdef"
    updates: list[tuple[str, dict]] = []

    class _FakeBackend:
        def list_persons(self, limit: int = 100):
            return BackendResponse(
                200,
                [{"person_id": full_uuid, "display_name": "王秀兰", "effective_state": "家人"}],
            )

        def update_person(self, person_id: str, payload: dict):
            assert str(UUID(person_id)) == full_uuid
            updates.append((person_id, payload))
            return BackendResponse(200, {"person_id": person_id, "effective_state": "家人·亲密"})

    def complete(**kwargs):
        wire = kwargs["messages"]
        last = wire[-1]
        if last["role"] == "user" and "帮我记一下" in last["content"]:
            call = SimpleNamespace(
                function=SimpleNamespace(
                    name="record_person",
                    arguments=json.dumps({"mode": "create", "display_name": "王秀兰", "kin_term": "老妈"}),
                )
            )
            return RecordingProvider._reply("", finish="tool_calls", calls=[call])
        if last["role"] == "tool":
            data = json.loads(last["content"])
            if data.get("status") == "exists":
                return RecordingProvider._reply("已经记过王秀兰了，要更新她的称呼吗？")
            assert data.get("status") == "ok" and data.get("person_id") == full_uuid
            return RecordingProvider._reply("已经帮你更新好王秀兰的称呼了。")
        assert last["role"] == "user" and "更新" in last["content"]
        prior_person = next(item for item in wire if item["role"] == "tool")
        assert prior_person["content"].startswith(f"{HISTORICAL_TOOL_PREFIX}record_person|")
        extracted_id = next(
            part.split("=", 1)[1] for part in prior_person["content"].split("|") if part.startswith("person_id=")
        )
        assert str(UUID(extracted_id)) == full_uuid
        call = SimpleNamespace(
            function=SimpleNamespace(
                name="record_person",
                arguments=json.dumps({"mode": "update", "person_id": extracted_id, "kin_term": "妈妈"}),
            )
        )
        return RecordingProvider._reply("", finish="tool_calls", calls=[call])

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=complete))
    monkeypatch.setattr(person_tools, "get_backend_client", _FakeBackend)
    gateway = LingquGateway(env={"COMPANY_LLM_API_KEY": "offline-person-fixture", "LINGQU_FALLBACK_ENABLED": "0"})
    saver = MemorySaver()
    monkeypatch.setattr(agent_core, "_AGENT_CACHE", None)
    monkeypatch.setattr(agent_core, "_AGENT_NO_TOOLS", None)
    monkeypatch.setattr(agent_core, "active_model_info", dict)
    monkeypatch.setattr(agent_core, "get_memory_saver", lambda: saver)
    monkeypatch.setattr(agent_core, "build_model", lambda: LingquChatModel(gateway=gateway))
    monkeypatch.setattr(agent_core, "_TOOL_LIST", lambda: [person_tools.record_person])
    monkeypatch.setenv("AGENT_HISTORY_COMPACTION_TOKENS", "0")

    graph = agent_core.build_agent()
    cfg = _config("person-exists-update")
    turn1 = graph.invoke({"messages": [HumanMessage(content="帮我记一下王秀兰，是我老妈")]}, cfg)
    assert "更新" in turn1["messages"][-1].content
    assert updates == []

    turn2 = graph.invoke({"messages": [HumanMessage(content="确认更新她的称呼为妈妈")]}, cfg)
    assert "更新好" in turn2["messages"][-1].content
    assert updates == [(full_uuid, {"kin_term": "妈妈"})]


def test_malformed_recall_tool_result_in_history_does_not_break_next_turn(harness, monkeypatch):
    """A malformed historical recall payload (e.g. hits=[], summaries=42) must degrade
    conservatively instead of raising TypeError on subsequent turns.
    """
    monkeypatch.setenv("AGENT_HISTORY_COMPACTION_TOKENS", "0")
    harness.tool_result = json.dumps({"hits": [], "summaries": 42}, ensure_ascii=False)
    graph = agent_core.build_agent()
    cfg = _config("malformed-recall")

    turn1 = graph.invoke({"messages": [HumanMessage(content=TOOL_QUESTION)]}, cfg)
    raw = next(msg for msg in turn1["messages"] if isinstance(msg, ToolMessage))
    assert raw.content == harness.tool_result

    turn2 = graph.invoke({"messages": [HumanMessage(content="顺便再聊两句，昨晚加班到十一点。")]}, cfg)
    assert turn2["messages"][-1].content == "十一点。"
    wire = harness.chat_calls[-1]
    prior_tool = next(item for item in wire if item["role"] == "tool")
    assert prior_tool["tool_call_id"] == raw.tool_call_id
    assert prior_tool["content"].startswith(f"{HISTORICAL_TOOL_PREFIX}search_memories|")
    assert f"ref=call:{raw.tool_call_id}" in prior_tool["content"]
    assert len(prior_tool["content"]) <= MAX_HISTORICAL_LINE_CHARS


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
            reopened_wire = harness.chat_calls[-1]
            reopened_tools = [item for item in reopened_wire if item["role"] == "tool"]
            assert reopened_tools
            assert all(
                item["content"].startswith(HISTORICAL_TOOL_PREFIX)
                and f"ref=call:{item['tool_call_id']}" in item["content"]
                for item in reopened_tools
            )
            stored_tools = [
                msg for msg in restored.get_state(config).values["messages"] if isinstance(msg, ToolMessage)
            ]
            assert any(msg.content == TOOL_RESULT for msg in stored_tools)
    finally:
        if checkpoint_ready:
            with PostgresSaver.from_conn_string(postgres_dsn) as cleanup_saver:
                cleanup_saver.delete_thread(thread_id)


def test_c07_tiered_budget_preserves_checkpoint_and_tool_pairing_on_error_and_blocking(harness, monkeypatch):
    """End-to-end graph test for C-07 three-tier thresholds:
    - error tier compacts old whole turns during tight-budget validation retries while
      preserving current-turn tool pairing/receipts and raw checkpoint history;
    - blocking tier stops outbound calls (0 new provider calls) while keeping tool
      pairing and current-turn tool evidence intact in the checkpoint.
    """
    monkeypatch.setenv("AGENT_HISTORY_COMPACTION_TOKENS", "0")
    for key in (
        "AGENT_CONTEXT_INPUT_TOKENS",
        "AGENT_CONTEXT_WARNING_TOKENS",
        "AGENT_CONTEXT_ERROR_TOKENS",
        "AGENT_CONTEXT_BLOCKING_TOKENS",
    ):
        monkeypatch.delenv(key, raising=False)

    harness.tool_result = json.dumps(
        {
            "status": "grounded",
            "hits": [
                {
                    "entry_id": "m_c07_ev1",
                    "cite_as": "S1",
                    "snippet": "本轮关键工具证据正文",
                    "text": "本轮关键工具证据正文",
                }
            ],
        },
        ensure_ascii=False,
    )
    sp_tokens = _estimate({"role": "system", "content": agent_core._base_prompt()})
    error_budget = sp_tokens + 600
    warning_budget = sp_tokens + 200
    blocking_budget = sp_tokens + 1400

    graph = agent_core.build_agent()
    cfg = _config("c07-tiered-e2e")
    old_user_text = "较早一轮的历史内容。" * 260
    graph.invoke({"messages": [HumanMessage(content=old_user_text)]}, cfg)
    graph.invoke({"messages": [HumanMessage(content=TOOL_QUESTION)]}, cfg)
    call_id = harness.chat_calls[-1][-1]["tool_call_id"]

    # 1) Tight error tier on validation retry: compacts old turn, keeps tool pairing & current receipt.
    monkeypatch.setenv("AGENT_CONTEXT_WARNING_TOKENS", str(warning_budget))
    monkeypatch.setenv("AGENT_CONTEXT_ERROR_TOKENS", str(error_budget))
    monkeypatch.setenv("AGENT_CONTEXT_BLOCKING_TOKENS", str(blocking_budget))
    retry_graph = agent_core.build_agent_no_tools()
    retry_graph.invoke(
        {
            "messages": [
                HumanMessage(
                    content=f"{TOOL_QUESTION}\n\n[校验反馈] 请调整语气。",
                    response_metadata=validation_feedback_metadata(),
                )
            ]
        },
        cfg,
    )
    retry_wire = harness.chat_calls[-1]
    assert any(item["role"] == "user" and item["content"] == TOOL_QUESTION for item in retry_wire)
    assert any(
        item["role"] == "tool" and item["tool_call_id"] == call_id and item["content"] == harness.tool_result
        for item in retry_wire
    )
    assert not any("较早一轮的历史内容" in str(item.get("content", "")) for item in retry_wire)

    # 2) Blocking tier right after a current-turn tool call: 0 outbound calls for the post-tool
    #    model step, while checkpoint preserves raw history, tool pairing, and current-turn evidence.
    for key in ("AGENT_CONTEXT_WARNING_TOKENS", "AGENT_CONTEXT_ERROR_TOKENS", "AGENT_CONTEXT_BLOCKING_TOKENS"):
        monkeypatch.delenv(key, raising=False)
    cfg_block = _config("c07-tiered-block-tool")
    graph.invoke({"messages": [HumanMessage(content=old_user_text)]}, cfg_block)
    post_tool_calls = []

    def _block_after_tool(**kwargs):
        wire = kwargs["messages"]
        post_tool_calls.append(wire)
        if wire[-1]["role"] == "tool":
            raise AssertionError("provider must not be called when post-tool turn reaches blocking")
        return harness.complete(**kwargs)

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=_block_after_tool))
    # First model call (user question only) passes; after tool execution returns multi-hit receipt,
    # the next model call reaches blocking before hitting provider.
    pre_tool_budget = sp_tokens + 450
    monkeypatch.setenv("AGENT_CONTEXT_WARNING_TOKENS", str(sp_tokens + 150))
    monkeypatch.setenv("AGENT_CONTEXT_ERROR_TOKENS", str(sp_tokens + 300))
    monkeypatch.setenv("AGENT_CONTEXT_BLOCKING_TOKENS", str(pre_tool_budget))
    harness.tool_result = json.dumps(
        {
            "status": "grounded",
            "hits": [
                {
                    "entry_id": f"m_c07_ev{i}",
                    "cite_as": f"S{i}",
                    "snippet": f"本轮关键工具证据片段_{i}_" + ("细节" * 40),
                    "text": f"本轮关键工具证据正文_{i}_" + ("内容" * 80),
                }
                for i in range(1, 9)
            ],
        },
        ensure_ascii=False,
    )
    with pytest.raises(ContextBudgetBlockedError):
        graph.invoke({"messages": [HumanMessage(content=TOOL_QUESTION)]}, cfg_block)
    assert len(post_tool_calls) == 1

    stored = graph.get_state(cfg_block).values["messages"]
    assert any(isinstance(m, HumanMessage) and m.content == old_user_text for m in stored)
    tool_calls = {tc["id"] for m in stored if isinstance(m, AIMessage) for tc in (m.tool_calls or ()) if tc.get("id")}
    tool_results = {m.tool_call_id for m in stored if isinstance(m, ToolMessage) and m.tool_call_id}
    assert tool_calls and tool_calls <= tool_results
    evidence = build_evidence_refs(stored)
    assert any(ref["entry_id"] == "m_c07_ev1" and ref["cite_as"] == "S1" for ref in evidence)

    # 3) Stream validation retry under tight three-tier error budget, then blocking budget.
    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=harness.complete))
    harness.tool_result = "流式三档工具回执"
    for key in ("AGENT_CONTEXT_WARNING_TOKENS", "AGENT_CONTEXT_ERROR_TOKENS", "AGENT_CONTEXT_BLOCKING_TOKENS"):
        monkeypatch.delenv(key, raising=False)
    cfg_stream = _config("c07-tiered-stream-retry")
    graph.invoke({"messages": [HumanMessage(content="流式更早历史。" * 260)]}, cfg_stream)
    monkeypatch.setattr(
        "utils.output_validator.OutputValidator.validate",
        lambda self, reply, msgs=None: (False, "回复里夹了英文") if "三档重试已修正" not in reply else (True, ""),
    )
    retry_wires = []

    def _stream_complete(**kwargs):
        wire = kwargs["messages"]
        if any("[校验反馈]" in str(item.get("content", "")) for item in wire if item.get("role") == "user"):
            retry_wires.append(wire)
            return harness._reply("三档重试已修正。")
        return harness.complete(**kwargs)

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=_stream_complete))
    monkeypatch.setenv("AGENT_CONTEXT_WARNING_TOKENS", str(warning_budget))
    monkeypatch.setenv("AGENT_CONTEXT_ERROR_TOKENS", str(error_budget))
    monkeypatch.setenv("AGENT_CONTEXT_BLOCKING_TOKENS", str(blocking_budget))
    events = list(stream_agent_with_validation(graph, TOOL_QUESTION, cfg_stream, max_rounds=2))
    assert any(kind == "replace" and payload == "三档重试已修正。" for kind, payload in events)
    assert len(retry_wires) == 1
    assert "省略了" in retry_wires[0][0]["content"]
    assert any(item["role"] == "tool" and item["content"] == "流式三档工具回执" for item in retry_wires[0])

    # Tight blocking triggered specifically on entering validation retry:
    # round 1 completes (2 provider calls: tool call + draft), tool runs once,
    # and the retry round is blocked before outbound with 0 retry provider calls.
    cfg_stream_block = _config("c07-tiered-stream-retry-block")
    for key in ("AGENT_CONTEXT_WARNING_TOKENS", "AGENT_CONTEXT_ERROR_TOKENS", "AGENT_CONTEXT_BLOCKING_TOKENS"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=harness.complete))
    graph.invoke({"messages": [HumanMessage(content="流式重试阻断旧历史。" * 260)]}, cfg_stream_block)

    round1_wires = []
    retry_wires.clear()
    tool_runs_before = len(harness.tool_runs)

    def _stream_retry_block_complete(**kwargs):
        wire = kwargs["messages"]
        if any("[校验反馈]" in str(item.get("content", "")) for item in wire if item.get("role") == "user"):
            retry_wires.append(wire)
            raise AssertionError("retry round must be blocked before calling provider")
        round1_wires.append(wire)
        return harness.complete(**kwargs)

    def _fail_then_tighten_for_retry(self, reply, msgs=None):
        monkeypatch.setenv("AGENT_CONTEXT_WARNING_TOKENS", "10")
        monkeypatch.setenv("AGENT_CONTEXT_ERROR_TOKENS", "20")
        monkeypatch.setenv("AGENT_CONTEXT_BLOCKING_TOKENS", str(sp_tokens + 10))
        return False, "回复里夹了英文"

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=_stream_retry_block_complete))
    monkeypatch.setattr("utils.output_validator.OutputValidator.validate", _fail_then_tighten_for_retry)
    monkeypatch.setenv("AGENT_CONTEXT_WARNING_TOKENS", str(warning_budget))
    monkeypatch.setenv("AGENT_CONTEXT_ERROR_TOKENS", str(error_budget))
    monkeypatch.setenv("AGENT_CONTEXT_BLOCKING_TOKENS", str(blocking_budget))

    with pytest.raises(ContextBudgetBlockedError):
        list(stream_agent_with_validation(graph, TOOL_QUESTION, cfg_stream_block, max_rounds=2))
    assert len(round1_wires) == 2
    assert len(retry_wires) == 0
    assert len(harness.tool_runs) == tool_runs_before + 1

    stored_stream = graph.get_state(cfg_stream_block).values["messages"]
    stream_tool_calls = {
        tc["id"] for m in stored_stream if isinstance(m, AIMessage) for tc in (m.tool_calls or ()) if tc.get("id")
    }
    stream_tool_results = {m.tool_call_id for m in stored_stream if isinstance(m, ToolMessage) and m.tool_call_id}
    assert stream_tool_calls and stream_tool_calls <= stream_tool_results
