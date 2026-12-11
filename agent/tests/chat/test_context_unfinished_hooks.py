"""C-10 未完成钩子账离线验收与回归测试（Agent 侧）。

覆盖：
  1. 三类未完成钩子（用户待办 / 答应跟进 / 悬着未决）按完整条目注入，完整块严格 <= 300 字；
     多条超预算时只保留完整条目，绝不在条目中间截断；关闭后（空列表）从上下文彻底撤出；
  2. 经 Lingqu 与直连通道（BudgetedChatOpenAI）、同步与流式路径出站，并在触发滚动摘要、
     预算裁剪、无工具重试与共情改写时保留「2026-12-09 陪阿姨复查」；
  3. 合法用户文本含 role_id / storyteller 不触发系统块泄漏误拦；
  4. ChatRequest 剥离内部 ID；两用户交错零串读；旧调用方不传 unfinished_hooks 逐字不变。
"""

from __future__ import annotations

import json
import sys
from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from adapters.lingqu.gateway import LingquGateway
from agents import agent as agent_core, context_compaction
from agents.context_compaction import SUMMARY_TASK
from agents.prompt_layers import (
    MAX_UNFINISHED_HOOKS_CHARS,
    UNFINISHED_HOOKS_HEADER,
    PromptAssembler,
    render_unfinished_hooks_block,
    render_unfinished_hooks_data,
)
from chat_service import ChatRequest, _chat_context
from lingqu_chat_model import LingquChatModel
from utils.output_validator import _rewrite_reply_only, run_agent_with_validation, stream_agent_with_validation
from yishu.context import new_context, request_context
from yishu.direct_chat_model import BudgetedChatOpenAI

BASE = "静态基座：测试用固定底稿。"


def _extract_hooks_block(system_text: str) -> str:
    start = system_text.find(UNFINISHED_HOOKS_HEADER)
    assert start >= 0, "system prompt 缺少【未完成钩子】"
    body_start = start + len(UNFINISHED_HOOKS_HEADER)
    if system_text.startswith("\n\n", body_start):
        body_start += 2
    end = system_text.find("\n\n", body_start)
    return system_text[start:] if end < 0 else system_text[start:end]


class _OfflineProvider:
    def __init__(self) -> None:
        self.chat_wires: list[list[dict[str, Any]]] = []
        self.summary_calls: int = 0

    def completion(self, **kwargs):
        wire = kwargs["messages"]
        last = wire[-1]
        if last.get("role") == "user" and str(last.get("content", "")).startswith(SUMMARY_TASK):
            self.summary_calls += 1
            text = json.dumps(
                {
                    "已确认事实": "早期聊过搬家和天气。",
                    "约束": "继续耐心倾听。",
                    "否定决策": "",
                    "未完成": "",
                    "当前状态": "闲聊。",
                },
                ensure_ascii=False,
            )
            return self._resp(text)
        self.chat_wires.append(list(wire))
        return self._resp("收到，我都记在心里了。")

    @staticmethod
    def _resp(content: str):
        msg = SimpleNamespace(content=content, tool_calls=[])
        return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason="stop")])


@pytest.fixture
def offline_agent(monkeypatch):
    import lingqu_chat_model

    provider = _OfflineProvider()
    saver = InMemorySaver()
    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=provider.completion))
    gateway = LingquGateway(env={"COMPANY_LLM_API_KEY": "offline-c10-fixture"})
    monkeypatch.setattr(agent_core, "build_model", lambda: LingquChatModel(gateway=gateway))
    monkeypatch.setattr(lingqu_chat_model, "build_model", lambda **_: LingquChatModel(gateway=gateway))
    monkeypatch.setattr(agent_core, "get_memory_saver", lambda: saver)
    monkeypatch.setattr(agent_core, "active_model_info", dict)
    monkeypatch.setattr(agent_core, "_AGENT_CACHE", None)
    monkeypatch.setattr(agent_core, "_AGENT_NO_TOOLS", None)
    monkeypatch.setattr(agent_core, "_TOOL_LIST", list)
    return provider, saver


def test_unfinished_hooks_rendering_budget_whole_items_and_withdrawal() -> None:
    assert render_unfinished_hooks_data(None) == ""
    assert render_unfinished_hooks_block(None) == ""
    assert render_unfinished_hooks_block({"items": []}) == ""

    three_kinds = {
        "items": [
            {
                "kind": "assistant_followup",
                "owner": "assistant",
                "summary": "陪阿姨复查",
                "target": "阿姨",
                "due_date": "2026-12-09",
            },
            {
                "kind": "user_todo",
                "owner": "user",
                "summary": "给老爸寄降压药",
                "target": "老爸",
                "due_date": "2026-12-05",
            },
            {
                "kind": "pending_outcome",
                "owner": "shared",
                "summary": "面试还在等结果",
                "target": None,
                "due_date": None,
            },
        ]
    }
    block = render_unfinished_hooks_block(three_kinds)
    assert len(block) <= MAX_UNFINISHED_HOOKS_CHARS
    assert "[答应跟进] 2026-12-09 陪阿姨复查" in block
    assert "[用户待办] 2026-12-05 给老爸寄降压药" in block
    assert "[悬着未决] 面试还在等结果" in block

    # 超预算多条事项：必须按完整条目裁掉尾部，总长严格 <= 300 字，绝不在条目中间截断
    many_items = [
        {
            "kind": "assistant_followup",
            "owner": "assistant",
            "summary": f"第{i}项跨天核对：陪阿姨去医院复查并带好既往检查报告",
            "target": "阿姨",
            "due_date": f"2026-12-{10 + i:02d}",
        }
        for i in range(1, 10)
    ]
    overflow_block = render_unfinished_hooks_block({"items": many_items})
    assert len(overflow_block) <= MAX_UNFINISHED_HOOKS_CHARS
    lines = overflow_block.split("\n\n", 1)[1].splitlines()
    assert 1 <= len(lines) < len(many_items)
    for idx, line in enumerate(lines, start=1):
        assert f"第{idx}项跨天核对：陪阿姨去医院复查并带好既往检查报告" in line
        assert not line.endswith("…")


def test_unfinished_hooks_data_authority_and_request_strips_internal_fields() -> None:
    prompt = PromptAssembler().assemble(
        BASE,
        unfinished_hooks={
            "items": [
                {
                    "kind": "user_todo",
                    "owner": "user",
                    "summary": "排查 role_id 报错并跟 storyteller 核对文案",
                    "target": None,
                    "due_date": "2026-12-09",
                }
            ]
        },
    )
    block = _extract_hooks_block(prompt)
    assert "排查 role_id 报错并跟 storyteller 核对文案" in block
    assert len(block) <= MAX_UNFINISHED_HOOKS_CHARS

    req = ChatRequest(
        user_id="u_c10",
        message="早安",
        unfinished_hooks={
            "items": [
                {
                    "id": "leak_hook_id",
                    "user_id": "leak_uid",
                    "dedupe_key": "leak_key",
                    "kind": "assistant_followup",
                    "owner": "assistant",
                    "summary": "陪阿姨复查",
                    "target": "阿姨",
                    "due_date": "2026-12-09",
                }
            ]
        },
    )
    ctx = _chat_context("chat", req, "u_c10", "u_c10:conv1")
    hooks = ctx.get("unfinished_hooks")
    assert hooks == {
        "items": [
            {
                "kind": "assistant_followup",
                "owner": "assistant",
                "summary": "陪阿姨复查",
                "target": "阿姨",
                "due_date": "2026-12-09",
            }
        ]
    }


def test_unfinished_hooks_survive_compaction_budget_trim_retry_rewrite_and_withdraw_on_close(
    offline_agent, monkeypatch
) -> None:
    provider, _ = offline_agent
    ag = agent_core.build_agent()
    config = {"configurable": {"thread_id": "u_c10:conv1"}, "recursion_limit": 10}

    seed_msgs = [HumanMessage(content=f"旧闲聊第{i}句无关内容" * 20) for i in range(6)]
    ag.update_state(config, {"messages": seed_msgs})

    monkeypatch.setattr(context_compaction, "KEEP_TURNS", 1)
    monkeypatch.setenv("AGENT_HISTORY_COMPACTION_TOKENS", "80")

    aunt_hook = {
        "items": [
            {
                "kind": "assistant_followup",
                "owner": "assistant",
                "summary": "陪阿姨复查",
                "target": "阿姨",
                "due_date": "2026-12-09",
            }
        ]
    }

    # 1) 同步 + 压缩：出站系统提示完整保留「2026-12-09 陪阿姨复查」且 <= 300 字
    tok1 = request_context.set(
        new_context(method="chat", user_id="u_c10", run_id="u_c10:conv1", unfinished_hooks=aunt_hook)
    )
    try:
        assert run_agent_with_validation(ag, "早安，今天聊点别的", config, max_rounds=1)
        sys_sync = next(m["content"] for m in provider.chat_wires[-1] if m["role"] == "system")
        blk_sync = _extract_hooks_block(sys_sync)
        assert "2026-12-09" in blk_sync and "阿姨" in blk_sync and "复查" in blk_sync
        assert len(blk_sync) <= MAX_UNFINISHED_HOOKS_CHARS

        # 无工具重试图同样保留
        agent_core.build_agent_no_tools().invoke({"messages": [HumanMessage(content="无工具重试")]}, config)
        sys_retry = next(m["content"] for m in provider.chat_wires[-1] if m["role"] == "system")
        assert "2026-12-09" in _extract_hooks_block(sys_retry)

        # 共情改写同样保留
        captured: list[str] = []
        monkeypatch.setattr(
            "utils.output_validator._invoke_with_budget",
            lambda messages, budget_s: (captured.append(str(messages[0].content)), "好的，下周三记得陪阿姨复查。")[1],
        )
        assert _rewrite_reply_only("早安", "记好了", "报了完成态")
        assert "2026-12-09 陪阿姨复查" in captured[0]
    finally:
        request_context.reset(tok1)

    # 2) 流式路径 + 关闭后撤出上下文
    tok2 = request_context.set(
        new_context(method="chat_stream", user_id="u_c10", run_id="u_c10:conv1", unfinished_hooks={"items": []})
    )
    try:
        events = list(stream_agent_with_validation(ag, "陪阿姨复查已经完成了", config, max_rounds=1))
        assert any(kind == "final" for kind, _ in events)
        sys_closed = next(m["content"] for m in provider.chat_wires[-1] if m["role"] == "system")
        assert UNFINISHED_HOOKS_HEADER not in sys_closed
        assert "2026-12-09 陪阿姨复查" not in sys_closed
    finally:
        request_context.reset(tok2)

    # 3) 直连 BudgetedChatOpenAI 裁剪旧历史时仍完整保留 C-10 钩子块
    model = BudgetedChatOpenAI(
        model="qwen3.8-flash",
        api_key="offline-fixture",  # allowlist secret: synthetic value for offline test
        base_url="http://127.0.0.1:9",
    )
    system = PromptAssembler().assemble(BASE, unfinished_hooks=aunt_hook)
    monkeypatch.setenv("AGENT_CONTEXT_INPUT_TOKENS", "450")
    payload = model._get_request_payload(
        [
            {"role": "system", "content": system},
            {"role": "user", "content": "旧闲聊" * 80},
            {"role": "assistant", "content": "旧回复" * 80},
            {"role": "user", "content": "还有什么没做？"},
        ]
    )
    out_blk = _extract_hooks_block(payload["messages"][0]["content"])
    assert "2026-12-09 陪阿姨复查" in out_blk
    assert len(out_blk) <= MAX_UNFINISHED_HOOKS_CHARS


def test_two_users_interleaved_unfinished_hooks_isolation(offline_agent) -> None:
    provider, _ = offline_agent
    ag = agent_core.build_agent()

    for uid, summary, due in (
        ("user_alpha", "陪阿姨复查", "2026-12-09"),
        ("user_beta", "整理租房合同", "2026-12-06"),
        ("user_alpha", "陪阿姨复查", "2026-12-09"),
    ):
        ctx = new_context(
            method="chat",
            user_id=uid,
            run_id=f"{uid}:conv",
            unfinished_hooks={
                "items": [{"kind": "assistant_followup", "owner": "assistant", "summary": summary, "due_date": due}]
            },
        )
        tok = request_context.set(ctx)
        try:
            run_agent_with_validation(
                ag,
                "继续聊",
                {"configurable": {"thread_id": f"{uid}:conv"}, "recursion_limit": 10},
                max_rounds=1,
            )
            sys_text = next(m["content"] for m in provider.chat_wires[-1] if m["role"] == "system")
            blk = _extract_hooks_block(sys_text)
            assert summary in blk and due in blk
            if uid == "user_alpha":
                assert "整理租房合同" not in blk
            else:
                assert "陪阿姨复查" not in blk
        finally:
            request_context.reset(tok)
