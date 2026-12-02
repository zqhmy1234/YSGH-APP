"""Measure model-bound tool results with synthetic inputs and no network."""

import json
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from agents import skills
from agents.context_compaction import DEFAULT_HISTORY_TOKENS, _history_tokens, _model_history
from agents.recall_context import project_recall_history
from agents.tool_history import HISTORICAL_TOOL_PREFIX
from clients.backend_client import BackendResponse
from lingqu_chat_model import split_messages
from tools import file_tools, memory_tools, url_fetch_tools
from yishu.context_budget import _estimate
from yishu.fetch import FetchClient


def _measure(label, payload):
    message = ToolMessage(content=payload, tool_call_id="call_fixture")
    _, wire = split_messages([message])
    assert wire[0]["content"] == payload
    estimate = _history_tokens([message])
    print(f"{label}: chars={len(payload)} bytes={len(payload.encode('utf-8'))} estimated_tokens={estimate}")
    return estimate


@pytest.fixture
def file_payloads(monkeypatch):
    contracts = Path(__file__).resolve().parents[3] / "backend/app/ports/file_cards.py"
    project_text = run_path(str(contracts))["project_text"]
    cards = [
        {
            "content_id": f"file-{index}",
            "file_name": f"测试文件{index}.pdf",
            "content_type": "pdf",
            "file_kind": "pdf",
            **project_text("档案内容。" * 1_000),
        }
        for index in range(3)
    ]

    def find_file(*, limit, **_kwargs):
        return BackendResponse(200, {"status": "ok", "items": cards[:limit]})

    monkeypatch.setattr(file_tools, "get_backend_client", lambda: SimpleNamespace(find_file=find_file))
    return {
        "metadata": file_tools.find_file.invoke({"query": "测试文件", "limit": 1}),
        "one": file_tools.find_file.invoke({"query": "测试文件", "limit": 1, "include_text": True}),
        "three": file_tools.find_file.invoke({"query": "测试文件", "limit": 3, "include_text": True}),
    }


def test_file_and_skill_context_sizes(file_payloads):
    assert "text" not in json.loads(file_payloads["metadata"])["items"][0]
    rows = json.loads(file_payloads["three"])["items"]
    assert len(rows) == 3 and all(row["truncated"] and len(row["text"]) == 4_000 for row in rows)
    totals = {key: _measure(f"find_file/{key}", value) for key, value in file_payloads.items()}
    assert totals["metadata"] < totals["one"] < totals["three"] < DEFAULT_HISTORY_TOKENS
    skills.reset_read_skills()
    try:
        first = skills.read_skill.invoke({"name": "find-file"})
        repeat = skills.read_skill.invoke({"name": "find-file"})
        assert _measure("read_skill/repeat", repeat) < _measure("read_skill/find-file", first)
    finally:
        skills.reset_read_skills()


@pytest.mark.parametrize("length", [4_000, 12_000, 30_000])
def test_fetch_context_size(monkeypatch, length):
    def fetch(url):
        html = f"<article>{'甲' * length}</article>".encode()
        return FetchClient()._extract(url, html, "html")

    monkeypatch.setattr(url_fetch_tools, "_init_fetch_client", lambda: SimpleNamespace(fetch=fetch))
    payload = url_fetch_tools.fetch_url_content.invoke({"url": "https://example.test/article"})
    assert json.loads(payload)["text_length"] == length
    estimate = _measure(f"fetch_url_content/{length}", payload)
    assert (estimate > DEFAULT_HISTORY_TOKENS) == (length == 30_000)


def test_recall_context_size_and_combined_tool_history(monkeypatch, file_payloads):
    monkeypatch.setenv("AGENT_BACKEND_SEARCH", "1")
    hits = [
        {"entry_id": f"fixture-{i}", "cite_as": f"S{i}", "text": "甲" * 600, "snippet": "甲" * 200} for i in range(10)
    ]

    def search(payload):
        assert payload["limit"] == len(hits)
        return BackendResponse(200, {"status": "grounded", "hits": hits})

    client = SimpleNamespace(configured=True, search=search)
    monkeypatch.setattr(memory_tools, "get_backend_client", lambda: client)
    recall = memory_tools.search_memories.invoke({"query": "测试记忆", "limit": 10})
    assert json.loads(recall)["count"] == len(hits)
    assert _measure("search_memories/10x600", recall) > DEFAULT_HISTORY_TOKENS

    messages = [HumanMessage(content="查找相关文件和记忆。")]
    for index, payload in enumerate((file_payloads["three"], recall), 1):
        call_id = f"call_{index}"
        messages.extend(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {
                            "name": "find_file" if index == 1 else "search_memories",
                            "args": {},
                            "id": call_id,
                            "type": "tool_call",
                        }
                    ],
                ),
                ToolMessage(
                    content=payload, tool_call_id=call_id, name="find_file" if index == 1 else "search_memories"
                ),
            ]
        )
        if index == 1:
            first_only = _history_tokens(messages)
    same_turn = _history_tokens(messages)
    two_turns = _history_tokens(
        [*messages[:3], AIMessage(content="找到文件。"), HumanMessage(content="再查记忆。"), *messages[3:]]
    )
    projected = project_recall_history(messages)
    recall_after = _measure("search_memories/10x600/model_view", projected[-1].content)
    same_turn_after = _history_tokens(projected)
    print(f"three files={first_only}; two tools in one turn={same_turn}->{same_turn_after}; two turns={two_turns}")
    assert first_only < DEFAULT_HISTORY_TOKENS < same_turn < two_turns
    assert recall_after < DEFAULT_HISTORY_TOKENS and same_turn_after < same_turn
    assert messages[-1].content == recall


@pytest.mark.parametrize("payload", ["未完成", '{"memories":[{"content":"旧格式"}],"degraded":true}'])
def test_legacy_recall_results_stay_readable(payload):
    result = ToolMessage(content=payload, name="search_memories", tool_call_id="call_legacy")
    assert project_recall_history([result])[0] is result


def test_multi_turn_c04_projection_cuts_tool_share_below_30_percent(monkeypatch, file_payloads):
    """Verify C-04 reduces multi-turn tool-result share to <=30% on both denominators
    (conversation messages and full outbound request) while keeping current-turn large results intact.
    """
    monkeypatch.setenv("AGENT_BACKEND_SEARCH", "1")
    hits = [
        {
            "entry_id": f"fixture-{i}",
            "cite_as": f"S{i}",
            "text": "周末带妈妈复查血压恢复平稳。" * 15,
            "snippet": "复查血压平稳",
        }
        for i in range(6)
    ]
    client = SimpleNamespace(
        configured=True,
        search=lambda _payload: BackendResponse(200, {"status": "grounded", "hits": hits}),
    )
    monkeypatch.setattr(memory_tools, "get_backend_client", lambda: client)
    recall = memory_tools.search_memories.invoke({"query": "复查", "limit": 6})
    skills.reset_read_skills()
    try:
        skill_body = skills.read_skill.invoke({"name": "find-file"})
    finally:
        skills.reset_read_skills()

    messages = [
        HumanMessage(content="帮我翻一下之前记的妈妈去医院复查的事，顺便看看那份体检报告。"),
        AIMessage(
            content="",
            tool_calls=[
                {"name": "read_skill", "args": {"name": "find-file"}, "id": "call_s1", "type": "tool_call"},
                {"name": "search_memories", "args": {"query": "复查"}, "id": "call_r1", "type": "tool_call"},
            ],
        ),
        ToolMessage(content=skill_body, tool_call_id="call_s1", name="read_skill"),
        ToolMessage(content=recall, tool_call_id="call_r1", name="search_memories"),
        AIMessage(
            content="",
            tool_calls=[{"name": "find_file", "args": {"query": "体检"}, "id": "call_f1", "type": "tool_call"}],
        ),
        ToolMessage(content=file_payloads["one"], tool_call_id="call_f1", name="find_file"),
        AIMessage(
            content="看了之前的记录和体检报告，妈妈上次复查血压恢复得不错，各项指标也平稳，你这阵子照顾她辛苦了。"
        ),
        HumanMessage(content="嗯，医生也说规律作息就行，这周末我想带她去公园慢慢散散步，顺便拍点照片留个念想。"),
        AIMessage(content="去公园走走挺好的，天气暖和的话别走太久，带点温水和外套，累了就在长椅上歇一会儿。"),
        HumanMessage(
            content="顺便帮我记一下今天中午陪妈妈去复查，医生说血压已经稳定了，我这几天悬着的心总算放下来了。"
        ),
        AIMessage(
            content="",
            tool_calls=[
                {"name": "save_memory", "args": {"content": "陪妈妈复查"}, "id": "call_w1", "type": "tool_call"}
            ],
        ),
        ToolMessage(
            content=json.dumps(
                {"success": True, "receipt": "已保存｜陪妈妈复查血压稳定｜事件｜安心｜家人"},
                ensure_ascii=False,
            ),
            tool_call_id="call_w1",
            name="save_memory",
        ),
        AIMessage(content="听到血压稳定真的让人安心不少，这几天辛苦你了，周末带妈妈散步也可以轻轻松松的。"),
        HumanMessage(content="对了，上次那份报告和之前的睡眠记忆再帮我对照看一眼。"),
        AIMessage(
            content="",
            tool_calls=[
                {"name": "search_memories", "args": {"query": "睡眠"}, "id": "call_r2", "type": "tool_call"},
                {"name": "find_file", "args": {"query": "报告"}, "id": "call_f2", "type": "tool_call"},
            ],
        ),
        ToolMessage(content=recall, tool_call_id="call_r2", name="search_memories"),
        ToolMessage(content=file_payloads["one"], tool_call_id="call_f2", name="find_file"),
        AIMessage(content="对照看过之前的睡眠记录和体检报告了，规律睡眠对血压稳定很有帮助，正好和周末安排合得上。"),
        HumanMessage(content="上次那条记错时间的旧记录帮我删了吧，省得以后翻起来把两次复查的日子弄混了。"),
        AIMessage(
            content="",
            tool_calls=[{"name": "delete_memory", "args": {"entry_id": "m_1"}, "id": "call_d1", "type": "tool_call"}],
        ),
        ToolMessage(
            content=json.dumps(
                {"success": True, "deleted": True, "undoable": True, "restore_days": 30},
                ensure_ascii=False,
            ),
            tool_call_id="call_d1",
            name="delete_memory",
        ),
        AIMessage(content="这条旧记录已经删掉了，30 天内如果还想找回随时告诉我，现在时间线清爽多了。"),
        HumanMessage(content="谢谢你一直帮我记着这些，那我们周末还是按原计划带妈妈去公园走走吧，晚点再跟你聊。"),
    ]

    sp_path = Path(__file__).resolve().parents[2] / "config" / "agent_llm_config.json"
    sp_text = json.loads(sp_path.read_text(encoding="utf-8"))["sp"]
    system_tokens = _estimate({"role": "system", "content": sp_text}) + 3
    tool_schema_tokens = _estimate(
        [{"type": "function", "function": {"name": f"tool_{i}", "description": "工具说明" * 40}} for i in range(18)]
    )

    def _ratios(seq):
        _, wire = split_messages(seq)
        tool_toks = sum(_estimate(m) + 3 for m in wire if m["role"] == "tool")
        conv_toks = sum(_estimate(m) + 3 for m in wire)
        full_toks = system_tokens + tool_schema_tokens + conv_toks + 3
        return tool_toks / conv_toks, tool_toks / full_toks, tool_toks, conv_toks, full_toks

    before_conv, before_full, before_tool, before_conv_toks, before_full_toks = _ratios(messages)
    projected = _model_history(messages)
    after_conv, after_full, after_tool, after_conv_toks, after_full_toks = _ratios(projected)
    print(
        f"multi-turn C-04 before: tool={before_tool}, conv={before_conv_toks} ({before_conv:.1%}), "
        f"full={before_full_toks} ({before_full:.1%}) | "
        f"after: tool={after_tool}, conv={after_conv_toks} ({after_conv:.1%}), "
        f"full={after_full_toks} ({after_full:.1%})"
    )
    assert before_conv > 0.80
    assert after_conv <= 0.30 and after_full <= 0.30

    # Current-turn large tool result stays intact when invoked in the latest turn.
    current_turn_messages = [
        *messages,
        AIMessage(
            content="",
            tool_calls=[{"name": "find_file", "args": {"include_text": True}, "id": "call_cur", "type": "tool_call"}],
        ),
        ToolMessage(content=file_payloads["three"], tool_call_id="call_cur", name="find_file"),
    ]
    projected_cur = _model_history(current_turn_messages)
    assert projected_cur[-1].content == file_payloads["three"]
    assert all(
        msg.content.startswith(HISTORICAL_TOOL_PREFIX) for msg in projected_cur[:-2] if isinstance(msg, ToolMessage)
    )
