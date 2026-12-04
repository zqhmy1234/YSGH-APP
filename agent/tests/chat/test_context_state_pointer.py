"""C-12 会话状态指针离线验收与回归测试（Agent 侧）。

覆盖：
  1. 当前话题 / 情绪基调 / 尚未回应三字段均到达模型出站请求（Lingqu 与直连通道、同步与流式），
     并在触发滚动摘要、滑窗/预算裁剪与无工具重试/改写时保留；
  2. 缺项（None/空列表）显式标注「未知」/「无」，不推定情绪、不虚构默认值；
  3. 话题从 A 切到 B、已回应事项消失后，即使 checkpoint 仍留有旧话题 A 的历史，出站状态指针也反映 B；
  4. 合法用户文本含 role_id 等词不误触泄漏守卫；两用户交错零串读；旧调用方不传 state_pointer 逐字不变。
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
    MAX_STATE_POINTER_CHARS,
    STATE_POINTER_HEADER,
    PromptAssembler,
    render_state_pointer_block,
    render_state_pointer_data,
)
from chat_service import ChatRequest, _chat_context
from lingqu_chat_model import LingquChatModel
from utils.output_validator import _rewrite_reply_only, run_agent_with_validation, stream_agent_with_validation
from yishu.context import new_context, request_context
from yishu.direct_chat_model import BudgetedChatOpenAI

BASE = "静态基座：测试用固定底稿。"


def _extract_state_pointer_block(system_text: str) -> str:
    start = system_text.find(STATE_POINTER_HEADER)
    assert start >= 0, "system prompt 缺少【当前会话状态指针】"
    body_start = start + len(STATE_POINTER_HEADER)
    if system_text.startswith("\n\n", body_start):
        body_start += 2
    end = system_text.find("\n\n", body_start)
    return system_text[start:] if end < 0 else system_text[start:end]


class _OfflineProvider:
    def __init__(self) -> None:
        self.chat_wires: list[list[dict[str, Any]]] = []
        self.summary_calls: int = 0
        self.scripted_replies: list[Any] = []

    def completion(self, **kwargs):
        wire = kwargs["messages"]
        last = wire[-1]
        if last.get("role") == "user" and str(last.get("content", "")).startswith(SUMMARY_TASK):
            self.summary_calls += 1
            text = json.dumps(
                {
                    "已确认事实": "早期聊过换工作，当时有些焦虑。",
                    "约束": "继续耐心倾听。",
                    "否定决策": "",
                    "未完成": "",
                    "当前状态": "旧摘要停留在换工作。",
                },
                ensure_ascii=False,
            )
            return self._resp(text)
        self.chat_wires.append(list(wire))
        system_text = next((str(m.get("content", "")) for m in wire if m.get("role") == "system"), "")
        if self.scripted_replies:
            nxt = self.scripted_replies.pop(0)
            return nxt(wire) if callable(nxt) else nxt
        block = _extract_state_pointer_block(system_text)
        topic_line = next((ln for ln in block.splitlines() if ln.startswith("当前话题：")), "当前话题：未知")
        return self._resp(f"收到，当前状态我看到了：{topic_line}")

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
    gateway = LingquGateway(env={"COMPANY_LLM_API_KEY": "offline-c12-fixture"})
    monkeypatch.setattr(agent_core, "build_model", lambda: LingquChatModel(gateway=gateway))
    monkeypatch.setattr(lingqu_chat_model, "build_model", lambda **_: LingquChatModel(gateway=gateway))
    monkeypatch.setattr(agent_core, "get_memory_saver", lambda: saver)
    monkeypatch.setattr(agent_core, "active_model_info", dict)
    monkeypatch.setattr(agent_core, "_AGENT_CACHE", None)
    monkeypatch.setattr(agent_core, "_AGENT_NO_TOOLS", None)
    monkeypatch.setattr(agent_core, "_TOOL_LIST", list)
    return provider, saver


def test_state_pointer_rendering_unknown_and_budget() -> None:
    empty_block = render_state_pointer_block({"current_topic": None, "emotional_tone": None, "unanswered_items": []})
    assert STATE_POINTER_HEADER in empty_block
    assert "当前话题：未知" in empty_block
    assert "情绪基调：未知" in empty_block
    assert "尚未回应：无" in empty_block
    assert len(empty_block) <= MAX_STATE_POINTER_CHARS

    rich_block = render_state_pointer_block(
        {
            "current_topic": "周末带妈妈去医院复查血压" * 10,
            "emotional_tone": "焦虑",
            "unanswered_items": ["下周三复查要带什么材料" * 5, "医生建议的用药时间" * 5],
        }
    )
    assert len(rich_block) <= MAX_STATE_POINTER_CHARS
    assert "当前话题：" in rich_block
    assert "情绪基调：" in rich_block
    assert "尚未回应：" in rich_block

    assert render_state_pointer_data(None) == ""
    assert render_state_pointer_block(None) == ""


def test_five_long_pending_items_stay_whole_in_direct_outbound_and_never_mid_truncate(monkeypatch) -> None:
    five_items = [f"请帮我确认第{i}项旅行清单：出发时间、身份证件、常用药物和充电器是否都带齐了" for i in range(1, 6)]
    sp = {
        "current_topic": "准备周末带妈妈去杭州旅行",
        "emotional_tone": None,
        "unanswered_items": five_items,
    }
    block = render_state_pointer_block(sp)
    assert len(block) <= MAX_STATE_POINTER_CHARS
    for item in five_items:
        assert item in block, f"5 条完整待回应不应被截断：{item}"

    model = BudgetedChatOpenAI(
        model="qwen3.8-flash",
        api_key="offline-fixture",  # allowlist secret: synthetic value for offline test
        base_url="http://127.0.0.1:9",
    )
    system = PromptAssembler().assemble(BASE, state_pointer=sp)
    monkeypatch.setenv("AGENT_CONTEXT_INPUT_TOKENS", "650")
    payload = model._get_request_payload(
        [
            {"role": "system", "content": system},
            {"role": "user", "content": "旧消息" * 60},
            {"role": "assistant", "content": "旧回复" * 60},
            {"role": "user", "content": "现在还有哪些没确认？"},
        ]
    )
    out_block = _extract_state_pointer_block(payload["messages"][0]["content"])
    for item in five_items:
        assert item in out_block, f"直连出站请求缺失完整条目：{item}"

    # 极端超预算输入只丢弃尾部整条，绝不在条目中间插入省略号截断
    extreme_items = [f"极长待回应事项编号{i}：" + ("确认详细步骤" * 12) for i in range(1, 6)]
    extreme_block = render_state_pointer_block(
        {
            "current_topic": "这是一段非常非常长的当前话题描述用来挤压预算" * 6,
            "emotional_tone": "焦虑紧张不安担忧" * 8,
            "unanswered_items": extreme_items,
        }
    )
    assert len(extreme_block) <= MAX_STATE_POINTER_CHARS
    unanswered_line = next(ln for ln in extreme_block.splitlines() if ln.startswith("尚未回应："))
    rendered_items = unanswered_line[len("尚未回应：") :].split("；")
    assert 1 <= len(rendered_items) < 5
    for idx, item in enumerate(rendered_items):
        assert item == extreme_items[idx][:80]
        assert not item.endswith("…")


def test_state_pointer_data_authority_allows_legitimate_role_id_text() -> None:
    prompt = PromptAssembler().assemble(
        BASE,
        state_pointer={
            "current_topic": "排查 role_id 报错和 storyteller 文本",
            "emotional_tone": None,
            "unanswered_items": ["确认 role_id 命名规范"],
        },
    )
    block = _extract_state_pointer_block(prompt)
    assert "排查 role_id 报错和 storyteller 文本" in block
    assert "情绪基调：未知" in block
    assert "确认 role_id 命名规范" in block


def test_chat_request_maps_state_pointer_without_internal_fields() -> None:
    req = ChatRequest(
        user_id="u_c12",
        message="接着聊",
        state_pointer={
            "current_topic": "周末去杭州",
            "emotional_tone": None,
            "unanswered_items": ["查一下高铁车次"],
            "user_id": "leak_uid",
            "conversation_id": "leak_cid",
        },
    )
    ctx = _chat_context("chat", req, "u_c12", "u_c12:conv1")
    sp = ctx.get("state_pointer")
    assert sp == {
        "current_topic": "周末去杭州",
        "emotional_tone": None,
        "unanswered_items": ["查一下高铁车次"],
    }
    assert "user_id" not in sp
    assert "conversation_id" not in sp


def test_topic_switch_and_resolved_items_reach_model_over_old_checkpoint_sync_and_stream(offline_agent) -> None:
    provider, _ = offline_agent
    ag = agent_core.build_agent()
    config = {"configurable": {"thread_id": "u_c12:conv1"}, "recursion_limit": 10}

    # Turn 1 (sync): Topic A + explicit anxiety + unanswered item
    ctx1 = new_context(
        method="chat",
        user_id="u_c12",
        run_id="u_c12:conv1",
        state_pointer={
            "current_topic": "纠结要不要换工作",
            "emotional_tone": "焦虑",
            "unanswered_items": ["你现在最在意薪资还是工作节奏？"],
        },
    )
    tok1 = request_context.set(ctx1)
    try:
        res1 = run_agent_with_validation(ag, "最近一直在想换工作", config, max_rounds=1)
        assert res1
    finally:
        request_context.reset(tok1)

    sys1 = next(m["content"] for m in provider.chat_wires[-1] if m["role"] == "system")
    blk1 = _extract_state_pointer_block(sys1)
    assert "当前话题：纠结要不要换工作" in blk1
    assert "情绪基调：焦虑" in blk1
    assert "你现在最在意薪资还是工作节奏？" in blk1

    # Turn 2 (stream after simulated restart): Switch to Topic B, resolved item gone, no emotion
    agent_core._AGENT_CACHE = None
    ag_restarted = agent_core.build_agent()
    ctx2 = new_context(
        method="chat_stream",
        user_id="u_c12",
        run_id="u_c12:conv1",
        state_pointer={
            "current_topic": "周末带妈妈去西湖散步",
            "emotional_tone": None,
            "unanswered_items": [],
        },
    )
    tok2 = request_context.set(ctx2)
    try:
        events = list(stream_agent_with_validation(ag_restarted, "周末几点出发比较好", config, max_rounds=1))
        assert any(kind == "final" for kind, _ in events)
    finally:
        request_context.reset(tok2)

    sys2 = next(m["content"] for m in provider.chat_wires[-1] if m["role"] == "system")
    blk2 = _extract_state_pointer_block(sys2)
    assert "当前话题：周末带妈妈去西湖散步" in blk2
    assert "纠结要不要换工作" not in blk2
    assert "情绪基调：未知" in blk2
    assert "尚未回应：无" in blk2


def test_direct_chat_model_outbound_preserves_state_pointer_under_budget_trim(monkeypatch) -> None:
    model = BudgetedChatOpenAI(
        model="qwen3.8-flash",
        api_key="offline-fixture",  # allowlist secret: synthetic value for offline test
        base_url="http://127.0.0.1:9",
    )
    system = PromptAssembler().assemble(
        BASE,
        state_pointer={
            "current_topic": "周末带妈妈去西湖散步",
            "emotional_tone": None,
            "unanswered_items": ["确认西湖出发时间"],
        },
    )
    monkeypatch.setenv("AGENT_CONTEXT_INPUT_TOKENS", "450")

    payload = model._get_request_payload(
        [
            {"role": "system", "content": system},
            {"role": "user", "content": "旧话题换工作" * 80},
            {"role": "assistant", "content": "旧回答" * 80},
            {"role": "user", "content": "周末几点走"},
        ]
    )
    out_system = payload["messages"][0]["content"]
    assert payload["messages"][0]["role"] == "system"
    assert "【请求预算】" in out_system
    block = _extract_state_pointer_block(out_system)
    assert "当前话题：周末带妈妈去西湖散步" in block
    assert "情绪基调：未知" in block
    assert "确认西湖出发时间" in block


def test_state_pointer_survives_compaction_no_tools_retry_and_rewrite(offline_agent, monkeypatch) -> None:
    provider, _ = offline_agent
    ag = agent_core.build_agent()
    config = {"configurable": {"thread_id": "u_compact:conv1"}, "recursion_limit": 10}

    seed_msgs = [HumanMessage(content=f"旧对话话题换工作第{i}句" * 20) for i in range(6)]
    ag.update_state(config, {"messages": seed_msgs})

    monkeypatch.setattr(context_compaction, "KEEP_TURNS", 1)
    monkeypatch.setenv("AGENT_HISTORY_COMPACTION_TOKENS", "80")
    ctx = new_context(
        method="chat",
        user_id="u_compact",
        run_id="u_compact:conv1",
        state_pointer={
            "current_topic": "周末去杭州坐高铁",
            "emotional_tone": None,
            "unanswered_items": ["确认杭州东站出发时间"],
        },
    )
    tok = request_context.set(ctx)
    try:
        # Normal turn + compaction
        run_agent_with_validation(ag, "车次定好了吗", config, max_rounds=1)
        sys_text = next(m["content"] for m in provider.chat_wires[-1] if m["role"] == "system")
        blk = _extract_state_pointer_block(sys_text)
        assert "当前话题：周末去杭州坐高铁" in blk
        assert "情绪基调：未知" in blk
        assert "确认杭州东站出发时间" in blk

        # No-tools retry graph also keeps state pointer
        no_tools_graph = agent_core.build_agent_no_tools()
        no_tools_graph.invoke({"messages": [HumanMessage(content="无工具重试图再答一次")]}, config)
        sys_retry = next(m["content"] for m in provider.chat_wires[-1] if m["role"] == "system")
        blk_retry = _extract_state_pointer_block(sys_retry)
        assert "当前话题：周末去杭州坐高铁" in blk_retry

        # Empathy/style rewrite path also receives state pointer
        captured: list[str] = []

        def _fake_invoke(messages, budget_s):
            captured.append(str(messages[0].content))
            return "好的，我们再核对一下杭州东站的出发时间。"

        monkeypatch.setattr("utils.output_validator._invoke_with_budget", _fake_invoke)
        rewritten = _rewrite_reply_only("车次定好了吗", "记好了", "报了完成态")
        assert rewritten
        assert STATE_POINTER_HEADER in captured[0]
        assert "当前话题：周末去杭州坐高铁" in captured[0]
    finally:
        request_context.reset(tok)


def test_two_users_interleaved_state_pointer_isolation(offline_agent) -> None:
    provider, _ = offline_agent
    ag = agent_core.build_agent()

    for uid, topic, tone, item in (
        ("user_alpha", "准备下周搬家", "疲惫", "联系搬家货车"),
        ("user_beta", "给外甥女挑生日礼物", None, "确认书包颜色"),
        ("user_alpha", "准备下周搬家", "疲惫", "联系搬家货车"),
    ):
        ctx = new_context(
            method="chat",
            user_id=uid,
            run_id=f"{uid}:conv",
            state_pointer={
                "current_topic": topic,
                "emotional_tone": tone,
                "unanswered_items": [item],
            },
        )
        tok = request_context.set(ctx)
        try:
            run_agent_with_validation(
                ag,
                "继续说",
                {"configurable": {"thread_id": f"{uid}:conv"}, "recursion_limit": 10},
                max_rounds=1,
            )
            sys_text = next(m["content"] for m in provider.chat_wires[-1] if m["role"] == "system")
            blk = _extract_state_pointer_block(sys_text)
            assert f"当前话题：{topic}" in blk
            assert item in blk
            if uid == "user_alpha":
                assert "给外甥女挑生日礼物" not in blk
                assert "情绪基调：疲惫" in blk
            else:
                assert "准备下周搬家" not in blk
                assert "情绪基调：未知" in blk
        finally:
            request_context.reset(tok)
