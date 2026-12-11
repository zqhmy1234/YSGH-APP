import json
import sys
from types import SimpleNamespace

import httpx
import pytest
from langchain_core.messages import HumanMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver

from adapters.lingqu.gateway import LingquGateway
from agents import agent as agent_core
from agents.context_compaction import _history_tokens
from agents.tool_history import HISTORICAL_TOOL_PREFIX, MAX_HISTORICAL_LINE_CHARS
from clients.backend_client import BackendResponse
from lingqu_chat_model import LingquChatModel
from tools import memory_tools, url_fetch_tools
from tools.web_context import WEB_PREVIEW_CHARS, resolve_fetched_page
from yishu.direct_chat_model import BudgetedChatOpenAI
from yishu.fetch import FetchClient


def test_collection_saves_full_web_body_from_projected_reference(monkeypatch):
    article_url = "https://example.test/article"
    full_text = "甲" * 30_000
    writes = []
    previews = []

    def fetch(url):
        assert url == article_url
        html = f"<title>测试文章</title><article>{full_text}</article>".encode()
        return FetchClient()._extract(url, html, "html")

    def create_collection(data):
        writes.append(data)
        return BackendResponse(200, {"saved": True, "collection_id": 12})

    def complete(**kwargs):
        last = kwargs["messages"][-1]
        calls = []
        answer = ""
        if last["role"] == "user":
            tools = {item["function"]["name"]: item["function"]["parameters"] for item in kwargs["tools"]}
            assert "web_history" not in tools["save_knowledge_collection"]["properties"]
            if last["content"] == "测试其他会话引用。":
                reference = json.loads(previews[0])["source_call_id"]
                function = SimpleNamespace(
                    name="save_knowledge_collection", arguments=json.dumps({"source_call_id": reference})
                )
            else:
                function = SimpleNamespace(
                    name="fetch_url_content", arguments=json.dumps({"url": article_url, "preview_only": True})
                )
            calls.append(SimpleNamespace(function=function))
        else:
            data = json.loads(last["content"])
            if data.get("preview_only"):
                previews.append(last["content"])
                assert len(data["text_content"]) == WEB_PREVIEW_CHARS
                assert data["preview_truncated"] and data["text_length"] == len(full_text)
                assert data["source_call_id"] == last["tool_call_id"]
                function = SimpleNamespace(
                    name="save_knowledge_collection",
                    arguments=json.dumps({"source_call_id": data["source_call_id"]}),
                )
                calls.append(SimpleNamespace(function=function))
            else:
                answer = "存好了。" if data["success"] else "找不到这次抓取。"
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=answer, tool_calls=calls),
                    finish_reason="tool_calls" if calls else "stop",
                )
            ]
        )

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=complete))
    monkeypatch.setattr(url_fetch_tools, "_init_fetch_client", lambda: SimpleNamespace(fetch=fetch))
    monkeypatch.setattr(memory_tools, "_get_client", object)
    monkeypatch.setattr(memory_tools, "_get_user_id", lambda: "offline-user")
    monkeypatch.setattr(memory_tools, "_find_related_collections", lambda *_a, **_kw: [])
    monkeypatch.setattr(
        memory_tools, "get_backend_client", lambda: SimpleNamespace(create_collection=create_collection)
    )
    checkpoint = MemorySaver()
    fixture_key = "offline-web-fixture"
    gateway = LingquGateway(env={"COMPANY_LLM_API_KEY": fixture_key})
    monkeypatch.setattr(agent_core, "_AGENT_CACHE", None)
    monkeypatch.setattr(agent_core, "active_model_info", dict)
    monkeypatch.setattr(agent_core, "get_memory_saver", lambda: checkpoint)
    monkeypatch.setattr(agent_core, "build_model", lambda: LingquChatModel(gateway=gateway))
    monkeypatch.setattr(
        agent_core, "_TOOL_LIST", lambda: [url_fetch_tools.fetch_url_content, memory_tools.save_knowledge_collection]
    )
    graph = agent_core.build_agent()
    result = graph.invoke(
        {"messages": [HumanMessage(content=f"请收藏 {article_url}")]}, {"configurable": {"thread_id": "offline-web"}}
    )

    (saved,) = writes
    assert saved["content"] == full_text
    assert saved["source"] == article_url and saved["title"] == "测试文章"
    raw = next(msg for msg in result["messages"] if isinstance(msg, ToolMessage) and msg.name == "fetch_url_content")
    assert json.loads(raw.content)["text_content"] == full_text
    assert result["messages"][-1].content == "存好了。"
    (preview,) = previews
    before = _history_tokens([raw])
    preview_message = raw.model_copy(update={"content": preview})
    assert resolve_fetched_page([preview_message], raw.tool_call_id) is None
    after = _history_tokens([preview_message])
    assert after < before
    print(f"30,000-char web result: {before} -> {after} estimated tokens")

    foreign = graph.invoke(
        {"messages": [HumanMessage(content="测试其他会话引用。")]},
        {"configurable": {"thread_id": "offline-web-other"}},
    )
    assert foreign["messages"][-1].content == "找不到这次抓取。"
    assert writes == [saved]


def test_collection_saves_full_web_body_on_next_turn_after_c04_degradation(monkeypatch):
    """Turn 1 fetches with preview_only; turn 2 sees a one-line C-04 summary carrying
    source_call_id and still saves the full 30,000-char body from checkpoint history.
    """
    article_url = "https://example.test/next-turn-article"
    full_text = "乙" * 30_000
    writes = []
    sent_wires = []

    def fetch(url):
        assert url == article_url
        html = f"<title>次轮收藏文章</title><article>{full_text}</article>".encode()
        return FetchClient()._extract(url, html, "html")

    def create_collection(data):
        writes.append(data)
        return BackendResponse(200, {"saved": True, "collection_id": 19})

    def complete(**kwargs):
        wire = kwargs["messages"]
        sent_wires.append(wire)
        last = wire[-1]
        calls = []
        answer = ""
        if last["role"] == "user" and article_url in last["content"]:
            calls.append(
                SimpleNamespace(
                    function=SimpleNamespace(
                        name="fetch_url_content",
                        arguments=json.dumps({"url": article_url, "preview_only": True}),
                    )
                )
            )
        elif last["role"] == "tool":
            data = json.loads(last["content"])
            if data.get("preview_only") is True and "text_content" in data:
                assert len(data["text_content"]) == WEB_PREVIEW_CHARS
                assert data["source_call_id"] == last["tool_call_id"]
                answer = "已经看完这篇了，需要我帮你收进收藏吗？"
            else:
                assert data["success"] is True
                answer = "次轮也存好完整正文了。"
        elif last["role"] == "user" and "收进收藏" in last["content"]:
            prior_fetch = next(item for item in wire if item["role"] == "tool")
            assert prior_fetch["content"].startswith(f"{HISTORICAL_TOOL_PREFIX}fetch_url_content|")
            assert f"source_call_id={prior_fetch['tool_call_id']}" in prior_fetch["content"]
            assert "ref=call:" not in prior_fetch["content"]
            assert len(prior_fetch["content"]) <= MAX_HISTORICAL_LINE_CHARS
            calls.append(
                SimpleNamespace(
                    function=SimpleNamespace(
                        name="save_knowledge_collection",
                        arguments=json.dumps({"source_call_id": prior_fetch["tool_call_id"]}),
                    )
                )
            )
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=answer, tool_calls=calls),
                    finish_reason="tool_calls" if calls else "stop",
                )
            ]
        )

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=complete))
    monkeypatch.setattr(url_fetch_tools, "_init_fetch_client", lambda: SimpleNamespace(fetch=fetch))
    monkeypatch.setattr(memory_tools, "_get_client", object)
    monkeypatch.setattr(memory_tools, "_get_user_id", lambda: "offline-user")
    monkeypatch.setattr(memory_tools, "_find_related_collections", lambda *_a, **_kw: [])
    monkeypatch.setattr(
        memory_tools, "get_backend_client", lambda: SimpleNamespace(create_collection=create_collection)
    )
    checkpoint = MemorySaver()
    gateway = LingquGateway(env={"COMPANY_LLM_API_KEY": "offline-web-fixture"})
    monkeypatch.setattr(agent_core, "_AGENT_CACHE", None)
    monkeypatch.setattr(agent_core, "active_model_info", dict)
    monkeypatch.setattr(agent_core, "get_memory_saver", lambda: checkpoint)
    monkeypatch.setattr(agent_core, "build_model", lambda: LingquChatModel(gateway=gateway))
    monkeypatch.setattr(
        agent_core, "_TOOL_LIST", lambda: [url_fetch_tools.fetch_url_content, memory_tools.save_knowledge_collection]
    )
    graph = agent_core.build_agent()
    cfg = {"configurable": {"thread_id": "offline-web-next-turn"}}

    turn1 = graph.invoke({"messages": [HumanMessage(content=f"先帮我看看 {article_url}")]}, cfg)
    assert turn1["messages"][-1].content == "已经看完这篇了，需要我帮你收进收藏吗？"
    assert writes == []

    turn2 = graph.invoke({"messages": [HumanMessage(content="好，把刚才那篇收进收藏吧")]}, cfg)
    assert turn2["messages"][-1].content == "次轮也存好完整正文了。"
    (saved,) = writes
    assert saved["content"] == full_text
    assert saved["source"] == article_url and saved["title"] == "次轮收藏文章"
    raw = next(msg for msg in turn2["messages"] if isinstance(msg, ToolMessage) and msg.name == "fetch_url_content")
    assert json.loads(raw.content)["text_content"] == full_text


@pytest.mark.parametrize("id_len", [64, 65])
def test_direct_long_tool_call_id_saves_full_web_body_on_next_turn(monkeypatch, id_len):
    """Direct channel provider responses with 64/65-char tool_call_ids keep the opaque ID
    untruncated inside <=180-char C-04 history lines and still save full text on turn 2.
    """
    article_url = "https://example.test/direct-long-id"
    full_text = "丙" * 30_000
    long_call_id = "call_" + ("x" * (id_len - 5))
    assert len(long_call_id) == id_len
    writes = []

    def fetch(url):
        assert url == article_url
        html = f"<title>长编号测试文章</title><article>{full_text}</article>".encode()
        return FetchClient()._extract(url, html, "html")

    def create_collection(data):
        writes.append(data)
        return BackendResponse(200, {"saved": True, "collection_id": 23})

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        wire = body["messages"]
        last = wire[-1]
        tool_calls = []
        answer = ""
        if last["role"] == "user" and article_url in last["content"]:
            tool_calls = [
                {
                    "id": long_call_id,
                    "type": "function",
                    "function": {
                        "name": "fetch_url_content",
                        "arguments": json.dumps({"url": article_url, "preview_only": True}),
                    },
                }
            ]
        elif last["role"] == "tool":
            data = json.loads(last["content"])
            if data.get("preview_only") is True and "text_content" in data:
                assert data["source_call_id"] == long_call_id
                answer = "这篇长编号文章看完了，要不要收藏？"
            else:
                assert data["success"] is True
                answer = "长编号次轮也存好了。"
        else:
            assert last["role"] == "user" and "收藏" in last["content"]
            prior_fetch = next(item for item in wire if item["role"] == "tool")
            assert prior_fetch["tool_call_id"] == long_call_id
            assert prior_fetch["content"].startswith(f"{HISTORICAL_TOOL_PREFIX}fetch_url_content|")
            assert f"source_call_id={long_call_id}" in prior_fetch["content"]
            assert "ref=call:" not in prior_fetch["content"]
            assert len(prior_fetch["content"]) <= MAX_HISTORICAL_LINE_CHARS
            extracted = next(
                part.split("=", 1)[1]
                for part in prior_fetch["content"].split("|")
                if part.startswith("source_call_id=")
            )
            assert extracted == long_call_id
            tool_calls = [
                {
                    "id": f"call_save_{id_len}",
                    "type": "function",
                    "function": {
                        "name": "save_knowledge_collection",
                        "arguments": json.dumps({"source_call_id": extracted}),
                    },
                }
            ]

        message = {"role": "assistant", "content": answer}
        if tool_calls:
            message["tool_calls"] = tool_calls
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-offline-direct",
                "object": "chat.completion",
                "created": 1_700_000_000,
                "model": "qwen3.8-flash",
                "choices": [{"index": 0, "message": message, "finish_reason": "tool_calls" if tool_calls else "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    try:
        direct_model = BudgetedChatOpenAI(
            model="qwen3.8-flash",
            api_key="offline-fixture",  # allowlist secret: synthetic value for offline test
            base_url="https://example.test/v1",
            max_retries=0,
            streaming=False,
            http_client=http_client,
        )
        monkeypatch.setattr(url_fetch_tools, "_init_fetch_client", lambda: SimpleNamespace(fetch=fetch))
        monkeypatch.setattr(memory_tools, "_get_client", object)
        monkeypatch.setattr(memory_tools, "_get_user_id", lambda: "offline-user")
        monkeypatch.setattr(memory_tools, "_find_related_collections", lambda *_a, **_kw: [])
        monkeypatch.setattr(
            memory_tools, "get_backend_client", lambda: SimpleNamespace(create_collection=create_collection)
        )
        checkpoint = MemorySaver()
        monkeypatch.setattr(agent_core, "_AGENT_CACHE", None)
        monkeypatch.setattr(agent_core, "_AGENT_NO_TOOLS", None)
        monkeypatch.setattr(agent_core, "active_model_info", dict)
        monkeypatch.setattr(agent_core, "get_memory_saver", lambda: checkpoint)
        monkeypatch.setattr(agent_core, "build_model", lambda: direct_model)
        monkeypatch.setattr(
            agent_core,
            "_TOOL_LIST",
            lambda: [url_fetch_tools.fetch_url_content, memory_tools.save_knowledge_collection],
        )
        monkeypatch.setenv("AGENT_HISTORY_COMPACTION_TOKENS", "0")

        graph = agent_core.build_agent()
        cfg = {"configurable": {"thread_id": f"offline-web-direct-{id_len}"}}
        turn1 = graph.invoke({"messages": [HumanMessage(content=f"请先看看 {article_url}")]}, cfg)
        assert "要不要收藏" in turn1["messages"][-1].content
        assert writes == []

        turn2 = graph.invoke({"messages": [HumanMessage(content="好，帮我收藏这篇")]}, cfg)
        assert "存好了" in turn2["messages"][-1].content
        (saved,) = writes
        assert saved["content"] == full_text
        assert saved["source"] == article_url and saved["title"] == "长编号测试文章"
    finally:
        http_client.close()


def test_collection_rejects_unavailable_reference_and_ambiguous_input(monkeypatch):
    def must_not_write():
        raise AssertionError("invalid reference must return before attempting to save")

    monkeypatch.setattr(memory_tools, "_get_client", must_not_write)
    for args in ({}, {"source_call_id": "call_missing"}, {"content": "预览", "source_call_id": "call_missing"}):
        assert json.loads(memory_tools.save_knowledge_collection.invoke(args))["success"] is False
