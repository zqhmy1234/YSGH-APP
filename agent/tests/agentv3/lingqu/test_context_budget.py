import json
import logging
import re
import sys
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from adapters.lingqu.catalog import load_catalog
from adapters.lingqu.contracts import ModelRequest
from adapters.lingqu.credentials import Credential
from adapters.lingqu.engine import LiteLLMEngine
from adapters.lingqu.gateway import LingquGateway
from lingqu_chat_model import LingquChatModel
from yishu.context_budget import (
    ENV_BLOCKING_TOKENS,
    ENV_ERROR_TOKENS,
    ENV_INPUT_TOKENS,
    ENV_WARNING_TOKENS,
    ContextBudgetBlockedError,
    _estimate,
    fit_chat_context,
    resolve_budget_thresholds,
)
from yishu.direct_chat_model import BudgetedChatOpenAI
from yishu.errors import classify_error
from yishu.turn_markers import history_summary_metadata, validation_feedback_metadata

from .test_catalog import CATALOG


@pytest.fixture(autouse=True)
def _clean_budget_env(monkeypatch):
    for key in (ENV_INPUT_TOKENS, ENV_WARNING_TOKENS, ENV_ERROR_TOKENS, ENV_BLOCKING_TOKENS):
        monkeypatch.delenv(key, raising=False)


def _wire_tokens(messages, tools=()):
    tool_tokens = _estimate(tools) if tools else 0
    return sum(_estimate(message) + 3 for message in messages) + tool_tokens + 3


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


# ── C-07 三档阈值（warning / error / blocking）────────────────────────────


def _set_tiers(monkeypatch, *, warning=None, error=None, blocking=None, legacy=None):
    for key, value in (
        (ENV_WARNING_TOKENS, warning),
        (ENV_ERROR_TOKENS, error),
        (ENV_BLOCKING_TOKENS, blocking),
        (ENV_INPUT_TOKENS, legacy),
    ):
        if value is None:
            monkeypatch.delenv(key, raising=False)
        else:
            monkeypatch.setenv(key, str(value))


def _fake_openai_response(text="收到"):
    return {
        "id": "chatcmpl-fixture",
        "object": "chat.completion",
        "created": 1,
        "model": "qwen3.8-flash",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
    }


def _fake_openai_stream(text="收到"):
    return iter(
        [
            {
                "id": "chatcmpl-stream-fixture",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "qwen3.8-flash",
                "choices": [{"index": 0, "delta": {"role": "assistant", "content": text}, "finish_reason": None}],
            },
            {
                "id": "chatcmpl-stream-fixture",
                "object": "chat.completion.chunk",
                "created": 1,
                "model": "qwen3.8-flash",
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            },
        ]
    )


def _parse_sse(body: str) -> list[tuple[str, dict]]:
    frames: list[tuple[str, dict]] = []
    event = ""
    data_lines: list[str] = []
    for line in body.splitlines():
        if not line:
            if data_lines:
                frames.append((event, json.loads("".join(data_lines))))
                event = ""
                data_lines = []
            continue
        if line.startswith("event:"):
            event = line.split(":", 1)[1].strip()
        elif line.startswith("data:"):
            data_lines.append(line.split(":", 1)[1].strip())
    if data_lines:
        frames.append((event, json.loads("".join(data_lines))))
    return frames


def test_c07_exact_threshold_boundaries(monkeypatch, caplog):
    """Exact <= / >= boundary checks around warning, error, and blocking."""
    single_turn = [
        {"role": "system", "content": "系统提示"},
        {"role": "user", "content": "单轮边界测试正文"},
    ]
    total = _wire_tokens(single_turn)

    # 1) total == warning - 1 -> normal (INFO, untouched)
    _set_tiers(monkeypatch, warning=total + 1, error=total + 20, blocking=total + 40)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        out = fit_chat_context(list(single_turn), [], model="boundary-test")
    assert out == single_turn
    assert "budget_tier_before=normal" in caplog.text
    assert "budget_tier=normal" in caplog.text
    assert "omitted_messages=0" in caplog.text
    assert "blocked=false" in caplog.text
    assert any(rec.levelno == logging.INFO and "model_context_budget" in rec.message for rec in caplog.records)

    # 2) total == warning -> warning (WARNING log, messages untouched)
    _set_tiers(monkeypatch, warning=total, error=total + 20, blocking=total + 40)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        out = fit_chat_context(list(single_turn), [], model="boundary-test")
    assert out == single_turn
    assert "budget_tier_before=warning" in caplog.text
    assert "budget_tier=warning" in caplog.text
    assert "omitted_messages=0" in caplog.text
    assert "blocked=false" in caplog.text
    assert any(rec.levelno == logging.WARNING and "model_context_budget" in rec.message for rec in caplog.records)

    # 3) total == error - 1 -> still warning (no compaction)
    _set_tiers(monkeypatch, warning=total - 10, error=total + 1, blocking=total + 40)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        out = fit_chat_context(list(single_turn), [], model="boundary-test")
    assert out == single_turn
    assert "budget_tier=warning" in caplog.text
    assert "omitted_messages=0" in caplog.text

    # 4) total == error on multi-turn -> triggers whole-turn compaction to < error
    multi_turn = [
        {"role": "system", "content": "系统提示"},
        {"role": "user", "content": "较早一轮提问" * 30},
        {"role": "assistant", "content": "较早一轮回复" * 30},
        {"role": "user", "content": "本轮最新问题"},
    ]
    multi_total = _wire_tokens(multi_turn)
    _set_tiers(monkeypatch, warning=multi_total - 50, error=multi_total, blocking=multi_total + 50)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        trimmed = fit_chat_context(list(multi_turn), [], model="boundary-test")
    assert "省略了 2 条" in trimmed[0]["content"]
    assert trimmed[1:] == multi_turn[-1:]
    assert _wire_tokens(trimmed) < multi_total
    assert "budget_tier_before=error" in caplog.text
    assert "omitted_messages=2" in caplog.text
    assert "blocked=false" in caplog.text

    # 5) total == blocking - 1 (single turn, cannot trim) -> error tier, NOT blocked
    _set_tiers(monkeypatch, warning=total - 10, error=total - 5, blocking=total + 1)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        out = fit_chat_context(list(single_turn), [], model="boundary-test")
    assert out == single_turn
    assert "budget_tier=error" in caplog.text
    assert "over_budget=true" in caplog.text
    assert "blocked=false" in caplog.text

    # 6) total == blocking (single turn, cannot trim) -> blocked (ERROR log + exception)
    _set_tiers(monkeypatch, warning=total - 10, error=total - 5, blocking=total)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        with pytest.raises(ContextBudgetBlockedError) as exc_info:
            fit_chat_context(list(single_turn), [], model="boundary-test")
    err = exc_info.value
    assert err.input_tokens == total
    assert err.blocking_tokens == total
    assert err.omitted_messages == 0
    assert "budget_tier=blocking" in caplog.text
    assert "blocked=true" in caplog.text
    assert any(rec.levelno == logging.ERROR and "model_context_budget" in rec.message for rec in caplog.records)


def test_c07_compaction_can_rescue_before_blocking_and_avoids_notice_inflation(monkeypatch, caplog):
    """When pre-trim tokens >= blocking, whole-turn compaction rescues if post-trim < blocking."""
    messages = [
        {"role": "system", "content": "系统提示"},
        {"role": "user", "content": "旧历史问题" * 80},
        {"role": "assistant", "content": "旧历史回答" * 80},
        {"role": "user", "content": "当前问题"},
    ]
    before = _wire_tokens(messages)
    after_est = _wire_tokens([messages[0], messages[-1]]) + 40
    assert after_est < before

    _set_tiers(monkeypatch, warning=after_est - 20, error=after_est + 50, blocking=before - 10)
    with caplog.at_level(logging.INFO):
        trimmed = fit_chat_context(list(messages), [], model="rescue-test")
    assert "省略了 2 条" in trimmed[0]["content"]
    assert trimmed[1:] == messages[-1:]
    assert "budget_tier_before=blocking" in caplog.text
    assert "blocked=false" in caplog.text

    # Tiny prior turn shorter than omission notice must not inflate payload into blocking.
    tiny_prior = [
        {"role": "system", "content": "系统提示"},
        {"role": "user", "content": "嗯"},
        {"role": "user", "content": "本轮很长的新消息" * 40},
    ]
    tiny_total = _wire_tokens(tiny_prior)
    _set_tiers(monkeypatch, warning=tiny_total - 40, error=tiny_total - 20, blocking=tiny_total + 5)
    caplog.clear()
    out = fit_chat_context(list(tiny_prior), [], model="no-inflate")
    assert out == tiny_prior
    assert "omitted_messages=0" in caplog.text
    assert "blocked=false" in caplog.text


def test_c07_lingqu_warning_error_and_blocking_zero_provider_calls(monkeypatch, caplog):
    """Verify Lingqu outbound path for warning (untouched), error (old turns), and blocking (0 calls, no fallback)."""
    sent = []

    def completion(**kwargs):
        sent.append(kwargs)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="收到"), finish_reason="stop")],
        )

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=completion))
    gateway = LingquGateway(
        catalog=load_catalog(CATALOG),
        env={
            "COMPANY_LLM_API_KEY": "offline-fixture",
            "LINGQU_FALLBACK_ENABLED": "1",
            "LINGQU_FALLBACK_CHAIN": "qwen/qwen4-max,glm/glm-5.3",
        },
    )
    model = LingquChatModel(gateway=gateway)

    lc_messages = [
        SystemMessage(content="系统指令"),
        HumanMessage(content="第一轮旧问题" * 40),
        AIMessage(content="第一轮旧回答" * 40),
        HumanMessage(content="本轮查记忆"),
        AIMessage(
            content="",
            tool_calls=[{"name": "search_memories", "args": {}, "id": "call_lq_1", "type": "tool_call"}],
        ),
        ToolMessage(content="本轮私密工具回执正文_不可入日志", tool_call_id="call_lq_1", name="search_memories"),
    ]
    wire_sample = [
        {"role": "system", "content": "系统指令"},
        {"role": "user", "content": "第一轮旧问题" * 40},
        {"role": "assistant", "content": "第一轮旧回答" * 40},
        {"role": "user", "content": "本轮查记忆"},
        {
            "role": "assistant",
            "content": "",
            "reasoning_content": "",
            "tool_calls": [
                {"id": "call_lq_1", "type": "function", "function": {"name": "search_memories", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "content": "本轮私密工具回执正文_不可入日志", "tool_call_id": "call_lq_1"},
    ]
    full_tokens = _wire_tokens(wire_sample)
    current_turn_tokens = _wire_tokens([wire_sample[0], *wire_sample[3:]])

    # 1) Warning: untouched payload, 1 provider call
    _set_tiers(monkeypatch, warning=full_tokens, error=full_tokens + 200, blocking=full_tokens + 400)
    caplog.clear()
    with caplog.at_level(logging.INFO):
        model.invoke(lc_messages)
    assert len(sent) == 1
    assert sent[0]["messages"] == wire_sample
    assert "budget_tier=warning" in caplog.text
    assert "omitted_messages=0" in caplog.text
    assert "本轮私密工具回执正文_不可入日志" not in caplog.text

    # 2) Error: trims only old whole turn, keeps current turn & tool pairing intact
    _set_tiers(monkeypatch, warning=current_turn_tokens - 10, error=full_tokens, blocking=full_tokens + 400)
    sent.clear()
    caplog.clear()
    with caplog.at_level(logging.INFO):
        model.invoke(lc_messages)
    assert len(sent) == 1
    err_wire = sent[0]["messages"]
    assert "省略了 2 条" in err_wire[0]["content"]
    assert err_wire[1:] == wire_sample[3:]
    assert "omitted_messages=2" in caplog.text
    assert "blocked=false" in caplog.text

    # 3) Blocking: still >= blocking after trimming old turns -> 0 provider calls, no fallback
    _set_tiers(
        monkeypatch,
        warning=max(1, current_turn_tokens - 30),
        error=max(2, current_turn_tokens - 10),
        blocking=current_turn_tokens,
    )
    sent.clear()
    caplog.clear()
    before_telemetry = len(gateway.telemetry.snapshot())
    with caplog.at_level(logging.INFO):
        with pytest.raises(ContextBudgetBlockedError) as exc_info:
            model.invoke(lc_messages)
    assert len(sent) == 0
    assert exc_info.value.omitted_messages == 2
    assert exc_info.value.input_tokens >= current_turn_tokens
    # Gateway recorded exactly 1 error (no fallback attempt).
    new_rows = gateway.telemetry.snapshot()[before_telemetry:]
    assert len(new_rows) == 1
    assert new_rows[0]["status"] == "error"
    assert new_rows[0]["error_kind"] == "context_overflow"
    assert "blocked=true" in caplog.text
    assert "本轮私密工具回执正文_不可入日志" not in caplog.text


def test_c07_direct_warning_error_and_blocking_zero_provider_calls(monkeypatch, caplog):
    """Verify Direct (BudgetedChatOpenAI) sync and stream paths for warning, error, and blocking."""
    provider_calls = []

    def fake_raw_create(**kwargs):
        provider_calls.append(kwargs)
        resp = _fake_openai_response("直连收到")
        return SimpleNamespace(parse=lambda: resp, headers={})

    def fake_create(**kwargs):
        provider_calls.append(kwargs)
        if kwargs.get("stream"):
            return _fake_openai_stream("直连流式收到")
        return _fake_openai_response("直连收到")

    model = BudgetedChatOpenAI(
        model="qwen3.8-flash",
        api_key="offline-fixture",  # allowlist secret: synthetic value for offline test
        max_tokens=512,
    )
    monkeypatch.setattr(
        model,
        "client",
        SimpleNamespace(create=fake_create, with_raw_response=SimpleNamespace(create=fake_raw_create)),
    )

    lc_messages = [
        SystemMessage(content="直连系统提示"),
        HumanMessage(content="直连旧问题" * 40),
        AIMessage(content="直连旧回答" * 40),
        HumanMessage(content="直连本轮查询"),
        AIMessage(
            content="",
            tool_calls=[{"name": "find_file", "args": {}, "id": "call_dir_c07", "type": "tool_call"}],
        ),
        ToolMessage(content="直连本轮工具正文_不可入日志", tool_call_id="call_dir_c07", name="find_file"),
    ]
    baseline_payload = model._get_request_payload(lc_messages, tools=[_schema()])
    full_tokens = _wire_tokens(baseline_payload["messages"], baseline_payload["tools"])
    current_only_tokens = _wire_tokens(
        [baseline_payload["messages"][0], *baseline_payload["messages"][3:]],
        baseline_payload["tools"],
    )

    # 1) Warning: untouched payload, 1 provider call
    _set_tiers(monkeypatch, warning=full_tokens, error=full_tokens + 200, blocking=full_tokens + 400)
    provider_calls.clear()
    caplog.clear()
    with caplog.at_level(logging.INFO):
        reply = model.invoke(lc_messages, tools=[_schema()])
    assert reply.content == "直连收到"
    assert len(provider_calls) == 1
    assert provider_calls[0]["messages"] == baseline_payload["messages"]
    assert "budget_tier=warning" in caplog.text
    assert "omitted_messages=0" in caplog.text
    assert "output_reserve=512" in caplog.text
    assert "直连本轮工具正文_不可入日志" not in caplog.text

    # 2) Error: trims only old whole turn, preserves current turn & tool pairing
    _set_tiers(monkeypatch, warning=current_only_tokens - 10, error=full_tokens, blocking=full_tokens + 400)
    provider_calls.clear()
    caplog.clear()
    with caplog.at_level(logging.INFO):
        model.invoke(lc_messages, tools=[_schema()])
    assert len(provider_calls) == 1
    sent_msgs = provider_calls[0]["messages"]
    assert "省略了 2 条" in sent_msgs[0]["content"]
    assert sent_msgs[1:] == baseline_payload["messages"][3:]
    assert "omitted_messages=2" in caplog.text

    # 3) Blocking: both sync invoke() and stream() make 0 provider calls
    _set_tiers(
        monkeypatch,
        warning=max(1, current_only_tokens - 30),
        error=max(2, current_only_tokens - 10),
        blocking=current_only_tokens,
    )
    provider_calls.clear()
    with pytest.raises(ContextBudgetBlockedError):
        model.invoke(lc_messages, tools=[_schema()])
    assert len(provider_calls) == 0

    with pytest.raises(ContextBudgetBlockedError):
        list(model.stream(lc_messages, tools=[_schema()]))
    assert len(provider_calls) == 0


def test_c07_config_precedence_defaults_partial_and_invalid(monkeypatch, caplog):
    """Verify precedence with AGENT_CONTEXT_INPUT_TOKENS & Lingqu window, partial tiers, and invalid fallback."""
    # 1) Legacy-only defaults: no blocking, inclusive ceiling preserved
    _set_tiers(monkeypatch, legacy=300)
    t_legacy = resolve_budget_thresholds(input_limit=500)
    assert t_legacy.tiered is False
    assert t_legacy.input_limit == 300
    assert t_legacy.effective_blocking is None
    assert t_legacy.trim_ceiling == 300

    # 2) Explicit ERROR overrides legacy AGENT_CONTEXT_INPUT_TOKENS
    _set_tiers(monkeypatch, warning=200, error=400, blocking=600, legacy=150)
    t_override = resolve_budget_thresholds(input_limit=10000)
    assert t_override.tiered is True
    assert (t_override.warning, t_override.error, t_override.blocking) == (200, 400, 600)
    assert t_override.trim_ceiling == 399
    assert t_override.effective_blocking == 600

    # 3) Omitted ERROR inherits valid AGENT_CONTEXT_INPUT_TOKENS when other tiers are set
    _set_tiers(monkeypatch, warning=200, blocking=600, legacy=400)
    t_inherit = resolve_budget_thresholds(input_limit=10000)
    assert t_inherit.tiered is True
    assert (t_inherit.warning, t_inherit.error, t_inherit.blocking) == (200, 400, 600)

    # 4) Lingqu physical window (context_window - output_reserve) caps trim & blocking
    _set_tiers(monkeypatch, warning=100, error=500, blocking=800)
    t_window = resolve_budget_thresholds(input_limit=256)
    assert t_window.tiered is True
    assert t_window.trim_ceiling == 256
    assert t_window.effective_blocking == 257

    # 5) Partial: warning-only never trims or blocks
    _set_tiers(monkeypatch, warning=50)
    t_warn_only = resolve_budget_thresholds()
    assert t_warn_only.tiered is True
    assert t_warn_only.trim_ceiling is None
    assert t_warn_only.effective_blocking is None

    # 6) Partial: blocking-only still attempts whole-turn trim before blocking
    _set_tiers(monkeypatch, blocking=150)
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "旧消息" * 60},
        {"role": "assistant", "content": "旧回复" * 60},
        {"role": "user", "content": "短问题"},
    ]
    rescued = fit_chat_context(list(messages), [], model="blocking-only")
    assert "省略了 2 条" in rescued[0]["content"]
    assert rescued[1:] == messages[-1:]

    # 7) Invalid values & unordered/equal combinations log warning and fall back to C-06 baseline
    invalid_cases = [
        {"warning": "abc", "error": "300", "blocking": "500"},
        {"warning": "0", "error": "300", "blocking": "500"},
        {"warning": "-10", "error": "300", "blocking": "500"},
        {"warning": "100", "error": "100", "blocking": "500"},
        {"warning": "400", "error": "300", "blocking": "500"},
        {"warning": "100", "error": "500", "blocking": "500"},
        {"warning": "100", "error": "600", "blocking": "500"},
        {"warning": "500", "blocking": "400"},
        {"warning": "200", "blocking": "400", "legacy": "500"},
    ]
    for case in invalid_cases:
        _set_tiers(monkeypatch, **case)
        caplog.clear()
        with caplog.at_level(logging.WARNING):
            resolved = resolve_budget_thresholds(input_limit=900)
        assert resolved.tiered is False, f"expected fallback for {case}"
        assert resolved.effective_blocking is None
        assert "model_context_budget_invalid" in caplog.text


def test_c07_http_and_sse_error_channels_for_blocking(monkeypatch):
    """Blocking budget error surfaces via /v1/chat (HTTP 413 JSON) and /v1/chat/stream (SSE error frame)."""
    import chat_service

    blocked_exc = ContextBudgetBlockedError(
        model="deepseek/deepseek-v4.1-flash",
        input_tokens_before=520,
        input_tokens=410,
        blocking_tokens=400,
        omitted_messages=4,
    )
    classified = classify_error(blocked_exc)
    assert classified.kind == "context_budget_exceeded"
    assert classified.http_status == 413
    assert classified.retryable is False

    # Wrapped exception is also recognized via cause chain.
    try:
        raise RuntimeError("wrapped") from blocked_exc
    except RuntimeError as wrapped:
        assert classify_error(wrapped) == classified

    monkeypatch.setattr(chat_service, "SERVICE_TOKEN", "")
    monkeypatch.setattr(chat_service, "_require_token", lambda _tok: None)
    monkeypatch.setattr(chat_service, "run_agent", lambda *a, **kw: (_ for _ in ()).throw(blocked_exc))

    def _failing_stream(*_a, **_kw):
        raise blocked_exc
        yield  # pragma: no cover

    monkeypatch.setattr(chat_service, "run_agent_stream", _failing_stream)

    client = TestClient(chat_service.app, raise_server_exceptions=False)
    payload = {"user_id": "u_c07_test", "message": "测试预算阻断"}

    resp = client.post("/v1/chat", json=payload)
    assert resp.status_code == 413
    body = resp.json()
    assert body["error"]["kind"] == "context_budget_exceeded"
    assert body["error"]["retryable"] is False
    assert "超出预算" in body["error"]["message"]
    assert "context_budget_blocked" not in body["error"]["message"]
    assert body["user_id"] == "u_c07_test"

    stream_resp = client.post("/v1/chat/stream", json=payload)
    assert stream_resp.status_code == 200
    frames = _parse_sse(stream_resp.text)
    assert frames[0] == ("status", {"stage": "accepted"})
    error_frames = [data for event, data in frames if event == "error"]
    assert len(error_frames) == 1
    assert error_frames[0]["kind"] == "context_budget_exceeded"
    assert error_frames[0]["retryable"] is False
    assert "超出预算" in error_frames[0]["message"]
    assert "context_budget_blocked" not in error_frames[0]["message"]
    assert not any(event == "done" for event, _ in frames)


def test_c07_lingqu_blocking_never_logs_user_or_tool_body_even_with_debug_body(monkeypatch, caplog):
    """Even when AGENT_DEBUG_LLM_BODY=1, budget blocking must not emit user or tool text in logs."""
    monkeypatch.setenv("AGENT_DEBUG_LLM_BODY", "1")
    sent = []

    def completion(**kwargs):
        sent.append(kwargs)
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="收到"), finish_reason="stop")],
        )

    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=completion))
    gateway = LingquGateway(
        catalog=load_catalog(CATALOG),
        env={
            "COMPANY_LLM_API_KEY": "offline-fixture",
            "LINGQU_FALLBACK_ENABLED": "1",
            "LINGQU_FALLBACK_CHAIN": "qwen/qwen4-max,glm/glm-5.3",
        },
    )
    model = LingquChatModel(gateway=gateway)
    user_marker = "用户隐私提问正文_DEBUG开启也不得写出"
    tool_marker = "工具隐私回执正文_DEBUG开启也不得写出"
    lc_messages = [
        SystemMessage(content="系统指令_不可入日志"),
        HumanMessage(content="早期对话消息" * 30),
        AIMessage(content="早期回复消息" * 30),
        HumanMessage(content=user_marker),
        AIMessage(
            content="",
            tool_calls=[{"name": "search_memories", "args": {}, "id": "call_dbg_1", "type": "tool_call"}],
        ),
        ToolMessage(content=tool_marker, tool_call_id="call_dbg_1", name="search_memories"),
    ]
    _set_tiers(monkeypatch, warning=10, error=20, blocking=30)

    caplog.clear()
    with caplog.at_level(logging.INFO):
        with pytest.raises(ContextBudgetBlockedError):
            model.invoke(lc_messages)

    assert len(sent) == 0
    rows = gateway.telemetry.snapshot()
    assert len(rows) == 1
    assert rows[0]["status"] == "error"
    assert rows[0]["error_kind"] == "context_overflow"
    assert "model_context_budget" in caplog.text
    assert "blocked=true" in caplog.text
    assert "llm_request_failed" not in caplog.text
    assert user_marker not in caplog.text
    assert tool_marker not in caplog.text
    assert "系统指令_不可入日志" not in caplog.text


def test_c07_legacy_and_invalid_fallback_preserve_c06_short_turn_trimming(monkeypatch, caplog):
    """Short-turn sample (before > ceiling, notice makes post-trim >= before):
    - Legacy AGENT_CONTEXT_INPUT_TOKENS, model-window-only, and invalid three-tier fallback
      all preserve C-06 behavior (remove old turn and insert omission notice).
    - Valid three-tier config keeps the net-gain guard so notice inflation cannot trigger blocking.
    """
    short_turns = [
        {"role": "user", "content": "旧"},
        {"role": "assistant", "content": "嗯"},
        {"role": "user", "content": "新问一下"},
    ]
    before = _wire_tokens(short_turns)
    ceiling = before - 1
    assert before == 49 and ceiling == 48

    # 1) Legacy single-limit AGENT_CONTEXT_INPUT_TOKENS
    _set_tiers(monkeypatch, legacy=ceiling)
    out_legacy = fit_chat_context(list(short_turns), [], model="c06-legacy")
    assert out_legacy[0]["role"] == "system" and "省略了 2 条" in out_legacy[0]["content"]
    assert out_legacy[1:] == short_turns[-1:]
    assert _wire_tokens(out_legacy) >= before

    # 2) Model-window-only (input_limit passed by Lingqu)
    _set_tiers(monkeypatch)
    out_window = fit_chat_context(list(short_turns), [], model="c06-window", input_limit=ceiling)
    assert out_window[0]["role"] == "system" and "省略了 2 条" in out_window[0]["content"]
    assert out_window[1:] == short_turns[-1:]

    # 3) Invalid three-tier fallback (both with legacy env and with model window)
    _set_tiers(monkeypatch, warning=300, error=200, blocking=400, legacy=ceiling)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        out_invalid_legacy = fit_chat_context(list(short_turns), [], model="c06-invalid-legacy")
    assert "model_context_budget_invalid" in caplog.text
    assert out_invalid_legacy[0]["role"] == "system" and "省略了 2 条" in out_invalid_legacy[0]["content"]
    assert out_invalid_legacy[1:] == short_turns[-1:]

    _set_tiers(monkeypatch, warning="bad", error=200, blocking=400)
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        out_invalid_window = fit_chat_context(list(short_turns), [], model="c06-invalid-window", input_limit=ceiling)
    assert "model_context_budget_invalid" in caplog.text
    assert out_invalid_window[0]["role"] == "system" and "省略了 2 条" in out_invalid_window[0]["content"]
    assert out_invalid_window[1:] == short_turns[-1:]

    # 4) Valid three-tier config keeps net-gain protection (avoids inflating 49 across blocking=55)
    _set_tiers(monkeypatch, warning=30, error=before, blocking=before + 6)
    out_tiered = fit_chat_context(list(short_turns), [], model="c07-tiered-guard")
    assert out_tiered == short_turns
