import json
import sys
from types import SimpleNamespace

from langchain_core.messages import HumanMessage, ToolMessage
from langgraph.checkpoint.memory import MemorySaver

from adapters.lingqu.gateway import LingquGateway
from agents import agent as agent_core
from agents.context_compaction import _history_tokens
from clients.backend_client import BackendResponse
from lingqu_chat_model import LingquChatModel
from tools import memory_tools, url_fetch_tools
from tools.web_context import WEB_PREVIEW_CHARS, resolve_fetched_page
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


def test_collection_rejects_unavailable_reference_and_ambiguous_input(monkeypatch):
    def must_not_write():
        raise AssertionError("invalid reference must return before attempting to save")

    monkeypatch.setattr(memory_tools, "_get_client", must_not_write)
    for args in ({}, {"source_call_id": "call_missing"}, {"content": "预览", "source_call_id": "call_missing"}):
        assert json.loads(memory_tools.save_knowledge_collection.invoke(args))["success"] is False
