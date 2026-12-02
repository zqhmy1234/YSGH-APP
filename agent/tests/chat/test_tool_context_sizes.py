"""Measure model-bound tool results with synthetic inputs and no network."""

import json
from pathlib import Path
from runpy import run_path
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from agents import skills
from agents.context_compaction import DEFAULT_HISTORY_TOKENS, _history_tokens
from agents.recall_context import project_recall_history
from clients.backend_client import BackendResponse
from lingqu_chat_model import split_messages
from tools import file_tools, memory_tools, url_fetch_tools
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
