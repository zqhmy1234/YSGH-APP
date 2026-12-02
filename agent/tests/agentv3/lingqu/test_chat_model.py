"""LingquChatModel 契约测试：协议翻译、工具 id、流式口径、唯一出口。

测试使用 FakeGateway 或 LiteLLM 出站桩，无需网络或外部凭证。
"""

from __future__ import annotations

import ast
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_core.tools import tool

from adapters.lingqu.contracts import LLMRequest, LLMResponse, ToolCall
from adapters.lingqu.gateway import LingquGateway
from lingqu_chat_model import LingquChatModel, build_model, split_messages

_GATEWAY_FILE = Path(__file__).resolve().parents[3] / "src" / "adapters" / "lingqu" / "gateway.py"


class FakeGateway:
    """Records every LLMRequest and returns a scripted reply."""

    def __init__(self, reply: LLMResponse | None = None) -> None:
        self.reply = reply or LLMResponse(text="我在听。", finish="stop")
        self.calls: list = []

    def complete(self, request):
        self.calls.append(request)
        return self.reply


def _tool_call_reply() -> LLMResponse:
    return LLMResponse(
        text="",
        finish="tool_calls",
        tool_calls=(ToolCall(name="save_memory", arguments={"content": "今天很开心", "limit": 3}),),
    )


def test_llm_type_is_lingqu():
    model = LingquChatModel(gateway=FakeGateway())
    assert model._llm_type == "lingqu"


def test_bind_tools_produces_openai_function_schema():
    @tool
    def search_memories(query: str) -> str:
        """搜索记忆。"""
        return query

    model = LingquChatModel(gateway=FakeGateway())
    bound = model.bind_tools([search_memories])
    assert model.bound_tools == (), "bind_tools 必须返回副本，不污染原模型"
    (schema,) = bound.bound_tools
    assert schema["type"] == "function"
    assert schema["function"]["name"] == "search_memories"
    assert "query" in schema["function"]["parameters"]["properties"]


def test_tool_call_ids_are_unique_call_hex():
    model = LingquChatModel(gateway=FakeGateway(_tool_call_reply()))
    first: AIMessage = model.invoke([HumanMessage(content="记一下")])
    second: AIMessage = model.invoke([HumanMessage(content="再记一下")])
    ids = [call["id"] for call in [*first.tool_calls, *second.tool_calls]]
    assert len(set(ids)) == 2
    for call_id in ids:
        assert re.fullmatch(r"call_[0-9a-f]{32}", call_id), call_id
    # 类型不被字符串化：LangGraph 下一轮要按签名校验工具入参。
    assert first.tool_calls[0]["args"]["limit"] == 3


def test_stream_emits_at_least_one_chunk_without_fake_tokens():
    """拍板 §32.4：整段返回、至少 1 chunk、不伪造逐 token。

    LangChain 自身会在末尾追加一个空的 ``chunk_position='last'`` 终止帧，
    那是框架行为；适配器只产 1 个内容 chunk（见下方 raw 断言）。
    """
    gateway = FakeGateway(LLMResponse(text="我在听。", finish="stop"))
    model = LingquChatModel(gateway=gateway)
    chunks = list(model.stream([HumanMessage(content="在吗")]))
    assert len(chunks) >= 1
    assert chunks[0].content == "我在听。"
    assert len(list(model._stream([HumanMessage(content="在吗")]))) == 1
    assert len(gateway.calls) == 2


def test_stream_with_tool_calls_carries_id():
    model = LingquChatModel(gateway=FakeGateway(_tool_call_reply()))
    chunks = list(model.stream([HumanMessage(content="记一下")]))
    assert len(chunks) >= 1
    assert len(chunks[0].tool_calls) == 1
    assert re.fullmatch(r"call_[0-9a-f]{32}", chunks[0].tool_calls[0]["id"])


def test_generate_and_stream_use_the_same_gateway_call():
    gateway = FakeGateway(LLMResponse(text="同一份调用", finish="stop"))
    model = LingquChatModel(gateway=gateway)
    assert model.invoke([HumanMessage(content="q")]).content == "同一份调用"
    assert list(model.stream([HumanMessage(content="q")]))[0].content == "同一份调用"
    assert len(gateway.calls) == 2  # 每次恰好一次，没有内部重试
    assert gateway.calls[0].purpose == gateway.calls[1].purpose == "chat"


def test_split_messages_keeps_order_and_tool_call_ids():
    messages = [
        SystemMessage(content="固定底稿"),
        HumanMessage(content="记一下"),
        AIMessage(
            content="",
            tool_calls=[{"name": "save_memory", "args": {"content": "x"}, "id": "call_deadbeef", "type": "tool_call"}],
        ),
        ToolMessage(content="ok", tool_call_id="call_deadbeef"),
    ]
    system, wire = split_messages(messages)
    assert system == "固定底稿"
    assert [item["role"] for item in wire] == ["user", "assistant", "tool"]
    assert wire[1]["tool_calls"][0]["id"] == "call_deadbeef"
    assert wire[2]["tool_call_id"] == "call_deadbeef"


def test_adapter_sends_full_messages_not_just_system_user():
    gateway = FakeGateway()
    model = LingquChatModel(gateway=gateway)
    model.invoke(
        [
            HumanMessage(content="刚才那条呢"),
            AIMessage(
                content="",
                tool_calls=[{"name": "search_memories", "args": {}, "id": "call_1", "type": "tool_call"}],
            ),
            ToolMessage(content="hit", tool_call_id="call_1"),
        ]
    )
    request = gateway.calls[0]
    assert [item["role"] for item in request.messages] == ["user", "assistant", "tool"]
    assert request.system  # min_length=1 由适配器兜底


@pytest.mark.parametrize("mode", ["plain", "tool_history", "stream"])
def test_provider_receives_complete_system_prompt(monkeypatch, mode):
    sent = []

    def completion(**kwargs):
        sent.append(kwargs["messages"])
        choice = SimpleNamespace(message=SimpleNamespace(content="收到。"), finish_reason="stop")
        return SimpleNamespace(choices=[choice])

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=completion))
    gateway = LingquGateway(env={"COMPANY_LLM_API_KEY": "offline-fixture"})
    model = LingquChatModel(gateway=gateway)
    system = "约定。" * 3_000
    notice = "系统末尾标记"
    messages = [
        SystemMessage(content=system),
        SystemMessage(content=notice),
        HumanMessage(content="帮我核对时间。"),
    ]
    if mode != "plain":
        messages.extend(
            [
                AIMessage(
                    content="",
                    tool_calls=[
                        {"name": "search_memories", "args": {}, "id": "call_1", "type": "tool_call"}
                    ],
                ),
                ToolMessage(content="十一点", tool_call_id="call_1"),
            ]
        )

    if mode == "stream":
        list(model.stream(messages))
    else:
        model.invoke(messages)

    (wire,) = sent
    expected_roles = ["system", "user"]
    if mode != "plain":
        expected_roles.extend(["assistant", "tool"])
    assert [item["role"] for item in wire] == expected_roles
    assert wire[0]["content"] == f"{system}\n\n{notice}"
    if mode != "plain":
        assert wire[2]["tool_calls"][0]["id"] == wire[3]["tool_call_id"] == "call_1"


def test_build_model_direct_channel(monkeypatch):
    sentinel = object()
    import llm_provider

    monkeypatch.setenv("AGENT_LLM_BACKEND", "direct")
    monkeypatch.setattr(llm_provider, "build_chat_model", lambda: sentinel)
    assert build_model() is sentinel


def test_build_model_rejects_unknown_backend(monkeypatch):
    monkeypatch.setenv("AGENT_LLM_BACKEND", "bogus")
    with pytest.raises(ValueError, match="lingqu 或 direct"):
        build_model()


def test_gateway_has_no_deleted_harness_or_ports_import():
    tree = ast.parse(_GATEWAY_FILE.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert (node.module or "").split(".")[0] not in {"harness", "ports"}
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert alias.name.split(".")[0] not in {"harness", "ports"}


def test_chat_request_accepts_optional_persona_and_brief():
    """T25：backend 已发的两字段必须能收，且保持可选。"""
    from chat_service import ChatRequest

    plain = ChatRequest(user_id="u1", message="你好")
    assert plain.persona is None and plain.response_brief is None
    request = ChatRequest(
        user_id="u1",
        message="你好",
        persona={"role_id": "gentle-friend", "relationship_note": "她先开口", "version": 3},
        response_brief={"brief_id": "low_mood", "what_she_sees": "他今天很累"},
    )
    assert request.persona.role_id == "gentle-friend"
    assert request.persona.version == 3
    assert request.response_brief.what_she_sees == "他今天很累"


def test_chat_request_carries_anchor_and_profile_digest():
    """D→A 契约：message_id 在 brief 内，profile_digest 在 persona 内。"""
    from chat_service import ChatRequest, _chat_context

    anchor = "11111111-2222-3333-4444-555555555555"
    request = ChatRequest(
        user_id="u1",
        message="你好",
        persona={
            "role_id": "gentle-friend",
            "relationship_note": "她先开口",
            "version": 4,
            "profile_digest": {"status": "ok", "text": "喜欢旅行", "chars": 4},
        },
        response_brief={
            "brief_id": "low_mood",
            "message_id": anchor,
            "what_she_sees": "他今天很累",
        },
    )
    assert request.response_brief.message_id == anchor
    assert request.persona.profile_digest.text == "喜欢旅行"
    ctx = _chat_context("chat", request, "u1", "t1")
    assert ctx.get("message_id") == anchor
    assert ctx.get("persona")["profile_digest"]["status"] == "ok"


def test_prompt_renders_digest_but_never_the_evidence_anchor():
    """message_id 只进上下文给工具用，绝不能进模型可见的 prompt（v2 装配器）。"""
    from agents.agent import _base_prompt
    from agents.prompt_layers import PromptAssembler

    assembler = PromptAssembler()
    anchor = "aaaabbbb-cccc-dddd-eeee-ffff00001111"
    rendered = assembler.assemble(
        _base_prompt(),
        None,
        None,
        {"status": "ok", "text": "她偏爱安静的陪伴", "chars": 8},
        {"brief_id": "task", "message_id": anchor, "what_she_sees": "他来办一件事"},
    )
    assert "她偏爱安静的陪伴" in rendered
    assert anchor not in rendered
    # v2 基座按清单 U021 保留"不得编造 message_id"的**禁令字面量**；
    # 禁止的是 evidence 锚点的真实值，不是这条禁令本身。
    # 档1 起七段合成一段：段首是 BRIEF_HEADER，字段以「标签：值」平铺。
    assert "这一轮她看见什么：他来办一件事" in rendered
    denied = assembler.assemble(
        _base_prompt(),
        None,
        None,
        {"status": "unavailable", "text": "", "chars": 0},
        None,
    )
    assert "未授权个性化画像用途" in denied


def test_digest_call_contract_still_accepted_and_routed():
    """D 链 Fact Job 的调用形状必须可直接跑；purpose Literal 保留 digest。"""
    from adapters.lingqu.catalog import load_catalog
    from adapters.lingqu.engine import FakeEngine
    from adapters.lingqu.gateway import LingquGateway

    engine = FakeEngine()
    gateway = LingquGateway(
        catalog=load_catalog(),
        engine=engine,
        env={
            "COMPANY_LLM_API_KEY": "test-key-0000000001",
            "LINGQU_PROFILE_DIGEST": "qwen/qwen3.8-flash",
        },
    )
    reply = gateway.complete(
        LLMRequest(purpose="digest", system="抽取事实", user="文本", max_tokens=600, temperature=0.1)
    )
    assert isinstance(reply.text, str) and reply.text
    assert engine.calls[-1][0] == "qwen/qwen3.8-flash"
    assert engine.calls[-1][1].max_tokens == 600
    assert engine.calls[-1][1].temperature == 0.1


def test_two_users_get_isolated_prompt_injections():
    """T26：同进程交替请求，各自角色卡只出现在各自 prompt，固定底稿不变。"""
    from langchain.agents import create_agent

    from agents.agent import inject_turn_context
    from yishu.context import new_context, request_context

    base = "固定底稿：你是忆光。"
    gateway = FakeGateway()
    agent = create_agent(
        model=LingquChatModel(gateway=gateway),
        system_prompt=base,
        tools=[],
        middleware=[inject_turn_context],
    )

    def _run(role: str, note: str, seen: str) -> str:
        ctx = new_context(
            method="test",
            user_id=role,
            persona={"role_id": role, "relationship_note": note, "version": 1},
            response_brief={"brief_id": "low_mood", "what_she_sees": seen},
        )
        token = request_context.set(ctx)
        try:
            agent.invoke({"messages": [HumanMessage(content="你好")]})
            return gateway.calls[-1].system
        finally:
            request_context.reset(token)

    a = _run("gentle-friend", "温柔朋友专属约定A", "她看见A的情绪")
    b = _run("strict-mentor", "严谨导师专属约定B", "他看见B的任务")
    a_again = _run("gentle-friend", "温柔朋友专属约定A", "她看见A的情绪")

    for prompt in (a, b, a_again):
        assert prompt.startswith(base), "固定底稿必须保持前缀，不被覆盖"
    for secret_a in ("温柔朋友专属约定A", "她看见A的情绪", "gentle-friend"):
        assert secret_a not in b, f"用户 B 的 prompt 泄漏了 A 的内容: {secret_a}"
    for secret_b in ("严谨导师专属约定B", "他看见B的任务", "strict-mentor"):
        assert secret_b not in a, f"用户 A 的 prompt 泄漏了 B 的内容: {secret_b}"
    assert a == a_again, "同一用户两次请求必须得到同样的注入，不累积"


def test_heal_matches_new_call_hex_tool_call_id():
    """T09：新 id 格式下悬空调用仍能被 ToolMessage 精确配对。"""
    from agents.agent import heal_dangling_tool_calls

    answered_id = "call_" + "a" * 32
    dangling_id = "call_" + "b" * 32
    answered = ToolMessage(content="{}", tool_call_id=answered_id, name="save_memory")
    dangling = AIMessage(
        content="",
        tool_calls=[{"id": dangling_id, "name": "save_memory", "args": {"content": "x"}}],
    )
    updated: dict = {}

    class _Agent:
        def get_state(self, config):
            class _State:
                values = {"messages": [answered, dangling]}

            return _State()

        def update_state(self, config, values):
            updated.update(values)

    assert heal_dangling_tool_calls(_Agent(), {"configurable": {"thread_id": "t"}}) == 1
    (patch,) = updated["messages"]
    assert patch.tool_call_id == dangling_id
