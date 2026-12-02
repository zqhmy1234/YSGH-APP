import logging
import re
import sys
from types import SimpleNamespace

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from adapters.lingqu.catalog import load_catalog
from adapters.lingqu.contracts import ModelRequest
from adapters.lingqu.credentials import Credential
from adapters.lingqu.engine import LiteLLMEngine
from adapters.lingqu.gateway import LingquGateway
from lingqu_chat_model import LingquChatModel
from yishu.context_budget import fit_chat_context
from yishu.direct_chat_model import BudgetedChatOpenAI
from yishu.turn_markers import history_summary_metadata, validation_feedback_metadata

from .test_catalog import CATALOG


def _schema():
    return {"type": "function", "function": {"name": "recall", "description": "查找记忆"}}


def test_lingqu_trims_only_old_turn_and_counts_tool_results_once(monkeypatch, caplog):
    monkeypatch.delenv("AGENT_CONTEXT_INPUT_TOKENS", raising=False)
    sent = []

    def completion(**kwargs):
        sent.append(kwargs)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="收到"), finish_reason="stop")],
        )

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=completion))
    call = {"role": "assistant", "tool_calls": [{"id": "current-call"}], "reasoning_content": "推理"}
    result = {"role": "tool", "tool_call_id": "current-call", "content": "不能写入诊断日志"}
    messages = [
        {"role": "system", "content": "系统指令"},
        {"role": "user", "content": "旧消息" * 300},
        {"role": "assistant", "tool_calls": [{"id": "earlier-call"}]},
        {"role": "tool", "tool_call_id": "earlier-call", "content": "早期回执"},
        {"role": "user", "content": "当前消息"},
        call,
        result,
    ]
    profile = load_catalog(CATALOG).default().model_copy(update={"context_window": 1024})
    request = ModelRequest(
        system="系统指令",
        user="当前消息",
        messages=tuple(messages),
        tools=(_schema(),),
        max_tokens=768,
    )
    LiteLLMEngine().complete(profile, request, Credential("offline-fixture"))

    (payload,) = sent
    assert payload["messages"][0]["content"].startswith("系统指令\n\n【请求预算】")
    assert "省略了 3 条" in payload["messages"][0]["content"]
    assert payload["messages"][1:] == messages[-3:]
    assert payload["tools"] == [_schema()]
    assert messages[0]["content"] == "系统指令"

    fields = {name: int(value) for name, value in re.findall(r"(\w+)=(\d+)", caplog.text)}
    assert fields["input_limit"] == 256
    assert fields["input_tokens"] <= 256 < fields["input_tokens_before"]
    assert fields["tool_result_tokens"] > 0
    assert fields["input_tokens"] == 3 + sum(
        fields[name] for name in ("system_tokens", "tool_schema_tokens", "history_tokens", "tool_result_tokens")
    )
    assert "不能写入诊断日志" not in caplog.text


def test_budget_preserves_current_turn_when_it_alone_exceeds_limit(monkeypatch, caplog):
    monkeypatch.setenv("AGENT_CONTEXT_INPUT_TOKENS", "30")
    messages = [{"role": "user", "content": "很长的新消息" * 200}]
    assert fit_chat_context(messages, [], model="test") == messages
    assert "omitted_messages=0" in caplog.text
    assert "over_budget=true" in caplog.text


def test_budget_keeps_recent_turns_that_fit(monkeypatch):
    monkeypatch.setenv("AGENT_CONTEXT_INPUT_TOKENS", "250")
    messages = [
        {"role": "user", "content": "较早" * 200},
        {"role": "assistant", "content": "旧回复"},
        {"role": "user", "content": "最近一轮"},
        {"role": "assistant", "content": "最近回复"},
        {"role": "user", "content": "当前消息"},
    ]
    result = fit_chat_context(messages, [], model="test")
    assert result[0]["role"] == "system"
    assert "省略了 2 条" in result[0]["content"]
    assert result[1:] == messages[2:]


def test_direct_budget_uses_chat_completions_payload(monkeypatch, caplog):
    monkeypatch.setenv("AGENT_CONTEXT_INPUT_TOKENS", "240")
    model = BudgetedChatOpenAI(
        model="qwen3.8-flash",
        api_key="offline-fixture",  # allowlist secret: synthetic value for offline test
    )
    payload = model._get_request_payload(
        [("system", "base"), ("user", "过去" * 300), ("assistant", "回复"), ("user", "本轮")],
        tools=[_schema()],
    )
    assert [message["role"] for message in payload["messages"]] == ["system", "user"]
    assert payload["messages"][1]["content"] == "本轮"
    assert "省略了 2 条" in payload["messages"][0]["content"]
    assert payload["tools"] == [_schema()]
    assert "input_limit=240" in caplog.text


def test_budget_does_not_modify_messages_below_limit(monkeypatch, caplog):
    monkeypatch.delenv("AGENT_CONTEXT_INPUT_TOKENS", raising=False)
    messages = [{"role": "system", "content": "system"}, {"role": "user", "content": "hello"}]
    with caplog.at_level(logging.INFO):
        assert fit_chat_context(messages, [], model="test", input_limit=300) == messages
    assert "omitted_messages=0" in caplog.text


def test_lingqu_tight_budget_preserves_current_turn_tool_on_sync_and_stream_retry(monkeypatch):
    sent = []

    def completion(**kwargs):
        sent.append(kwargs["messages"])
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="已修正"), finish_reason="stop")],
        )

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=completion))
    monkeypatch.setenv("AGENT_CONTEXT_INPUT_TOKENS", "260")
    gateway = LingquGateway(catalog=load_catalog(CATALOG), env={"COMPANY_LLM_API_KEY": "offline-fixture"})
    model = LingquChatModel(gateway=gateway)
    messages = [
        SystemMessage(content="系统提示"),
        HumanMessage(content="早期摘要", response_metadata=history_summary_metadata()),
        HumanMessage(content="更早的旧消息" * 180),
        AIMessage(content="旧回复"),
        HumanMessage(content="本轮请查文件"),
        AIMessage(
            content="",
            tool_calls=[{"name": "find_file", "args": {}, "id": "call_cur_1", "type": "tool_call"}],
        ),
        ToolMessage(content="本轮体检报告关键结果", tool_call_id="call_cur_1", name="find_file"),
        AIMessage(content="首次草稿回复"),
        HumanMessage(
            content="本轮请查文件\n\n[校验反馈] 请调整措辞",
            response_metadata=validation_feedback_metadata(),
        ),
    ]
    model.invoke(messages)
    list(model.stream(messages))

    assert len(sent) == 2
    for wire in sent:
        assert wire[0]["role"] == "system" and "省略了 3 条" in wire[0]["content"]
        assert [item["role"] for item in wire[1:]] == ["user", "assistant", "tool", "assistant", "user"]
        assert wire[1]["content"] == "本轮请查文件"
        assert wire[3]["tool_call_id"] == "call_cur_1" and wire[3]["content"] == "本轮体检报告关键结果"
        assert all("yishu_turn_kind" not in item for item in wire)


def test_direct_budget_preserves_current_turn_tool_on_validation_retry(monkeypatch):
    monkeypatch.setenv("AGENT_CONTEXT_INPUT_TOKENS", "260")
    model = BudgetedChatOpenAI(
        model="qwen3.8-flash",
        api_key="offline-fixture",  # allowlist secret: synthetic value for offline test
    )
    lc_messages = [
        SystemMessage(content="base"),
        HumanMessage(content="过去" * 260),
        AIMessage(content="旧回复"),
        HumanMessage(content="本轮查询"),
        AIMessage(
            content="",
            tool_calls=[{"name": "find_file", "args": {}, "id": "call_dir_1", "type": "tool_call"}],
        ),
        ToolMessage(content="本轮完整回执", tool_call_id="call_dir_1", name="find_file"),
        AIMessage(content="初稿"),
        HumanMessage(
            content="本轮查询\n\n[校验反馈] 请改写",
            response_metadata=validation_feedback_metadata(),
        ),
    ]
    payload = model._get_request_payload(lc_messages, tools=[_schema()])
    wire = payload["messages"]
    assert "省略了 2 条" in wire[0]["content"]
    assert [item["role"] for item in wire[1:]] == ["user", "assistant", "tool", "assistant", "user"]
    assert wire[1]["content"] == "本轮查询"
    assert wire[3]["tool_call_id"] == "call_dir_1" and wire[3]["content"] == "本轮完整回执"
    assert all("yishu_turn_kind" not in item for item in wire)


def test_tight_budget_treats_literal_feedback_user_text_as_normal_turn(monkeypatch):
    sent = []

    def completion(**kwargs):
        sent.append(kwargs["messages"])
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="收到"), finish_reason="stop")],
        )

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=completion))
    monkeypatch.setenv("AGENT_CONTEXT_INPUT_TOKENS", "220")
    gateway = LingquGateway(catalog=load_catalog(CATALOG), env={"COMPANY_LLM_API_KEY": "offline-fixture"})
    model = LingquChatModel(gateway=gateway)
    model.invoke(
        [
            SystemMessage(content="系统提示"),
            HumanMessage(content="前一轮问题" * 200),
            AIMessage(content="前一轮回答"),
            HumanMessage(content="用户原文里带了 [校验反馈] 四个字，这是新的一轮"),
        ]
    )
    (wire,) = sent
    assert "省略了 2 条" in wire[0]["content"]
    assert [item["role"] for item in wire[1:]] == ["user"]
    assert "[校验反馈]" in wire[1]["content"]
