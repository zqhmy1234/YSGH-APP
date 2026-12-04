"""C-11 不变量表离线验收与回归测试（Agent 侧）。

覆盖任务书与总控四项验收：
  1. 称呼 / 承诺 / 禁忌 / 关系年限四字段均到达模型出站请求（Lingqu 与直连通道），
     并在触发滚动摘要、旧轮滑窗/预算裁剪、检索波动与无工具重试时均保留；
  2. 信息充足时块长控制在 300–500 字且四字段齐全，缺项保持未知/空不虚构默认值；
  3. 复用含旧称呼的 checkpoint（旧对话、旧摘要、旧检索回执）发起下一轮，
     出站请求与离线回复均采用新称呼；
  4. 两用户交错请求 + 缺项 + 旧账号零串读、零虚构默认值。
"""

from __future__ import annotations

import json
import re
import sys
from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.messages import HumanMessage
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver

from adapters.lingqu.gateway import LingquGateway
from agents import agent as agent_core, context_compaction
from agents.context_compaction import SUMMARY_HEADER, SUMMARY_TASK
from agents.prompt_layers import (
    INVARIANTS_HEADER,
    MAX_INVARIANTS_CHARS,
    PromptAssembler,
)
from chat_service import ChatRequest, _chat_context
from lingqu_chat_model import LingquChatModel
from utils.output_validator import run_agent_with_validation, stream_agent_with_validation
from yishu.context import new_context, request_context
from yishu.direct_chat_model import BudgetedChatOpenAI

BASE = "静态基座：测试用固定底稿。"

_USER_ADDR_RE = re.compile(r"称呼用户「([^」]+)」")
_PERSON_ADDR_RE = re.compile(r"([^、；：\n]+)称「([^」]+)」")


def _extract_invariants_block(system_text: str) -> str:
    start = system_text.find(INVARIANTS_HEADER)
    assert start >= 0, "system prompt 缺少【不变量表】"
    body_start = start + len(INVARIANTS_HEADER)
    if system_text.startswith("\n\n", body_start):
        body_start += 2
    end = system_text.find("\n\n", body_start)
    return system_text[start:] if end < 0 else system_text[start:end]


def _reply_using_invariants(system_text: str) -> str:
    """Offline deterministic responder that reads ONLY the latest 【不变量表】."""
    block = _extract_invariants_block(system_text)
    user_match = _USER_ADDR_RE.search(block)
    user_call = user_match.group(1) if user_match else "未设称呼"
    people = _PERSON_ADDR_RE.findall(block)
    if people:
        name, call_as = people[0]
        return f"{user_call}，收到，关于{call_as}（{name}）的事我记着。"
    return f"{user_call}，收到，我听着。"


def _rich_invariants() -> dict[str, Any]:
    return {
        "address_user": "陈叔",
        "address_people": [
            {"name": "王秀兰", "call_as": "我妈"},
            {"name": "陈明远", "call_as": "老爸"},
            {"name": "林晓晴", "call_as": "外甥女"},
            {"name": "周大夫", "call_as": "周主任"},
        ],
        "promises": [
            "每周日晚上八点提醒给王秀兰打一通电话问血压和睡眠",
            "五一假期前一起整理老相册里一九九八年南京老宅的那一箱底片",
            "体检报告出来后先陪着梳理医生嘱咐的复查日期，不替对方做医疗判断",
            "每月月初汇总上月值得留念的三件小事，方便年底做成家庭回忆册",
        ],
        "taboos": [
            "不要主动提起二零一九年老厂改制下岗那段烦心事",
            "不要拿别人家孩子结婚生子的节奏来催促或比较",
            "不要用教导口吻点评饮食习惯或作息时间",
            "不要提及已故宠物大黄离开那天的具体细节",
            "不要把家人之间的旧争执重新翻出来追问原因",
        ],
        "relationship_years": "认识三年半",
    }


def _full_invariants() -> dict[str, Any]:
    return {
        "address_user": "陈叔",
        "address_people": [{"name": "王秀兰", "call_as": "我妈"}],
        "promises": ["每周日提醒给妈妈打电话"],
        "taboos": ["不提老厂改制"],
        "relationship_years": "认识三年",
    }


class _OfflineProvider:
    def __init__(self) -> None:
        self.chat_wires: list[list[dict[str, Any]]] = []
        self.summary_calls: int = 0
        self.scripted_replies: list[Any] = []
        self.summary_text: str | None = None

    def completion(self, **kwargs):
        wire = kwargs["messages"]
        last = wire[-1]
        if last.get("role") == "user" and str(last.get("content", "")).startswith(SUMMARY_TASK):
            self.summary_calls += 1
            text = self.summary_text or json.dumps(
                {
                    "已确认事实": "早期聊天里对方提到叫老李，王秀兰曾被误叫阿姨。",
                    "约束": "继续耐心倾听。",
                    "否定决策": "",
                    "未完成": "",
                    "当前状态": "早期话题已归档。",
                },
                ensure_ascii=False,
                indent=0,
            )
            return self._resp(text)

        self.chat_wires.append(list(wire))
        if self.scripted_replies:
            next_item = self.scripted_replies.pop(0)
            if callable(next_item):
                return next_item(wire)
            return next_item
        system_text = wire[0]["content"] if wire and wire[0].get("role") == "system" else ""
        return self._resp(_reply_using_invariants(system_text))

    @staticmethod
    def _resp(content: str, *, calls: list[Any] | None = None):
        finish = "tool_calls" if calls else "stop"
        msg = SimpleNamespace(content=content, tool_calls=calls or [])
        return SimpleNamespace(choices=[SimpleNamespace(message=msg, finish_reason=finish)])


@pytest.fixture
def offline_agent(monkeypatch):
    import lingqu_chat_model

    provider = _OfflineProvider()
    saver = InMemorySaver()
    monkeypatch.setitem(sys.modules, "litellm", SimpleNamespace(completion=provider.completion))
    gateway = LingquGateway(env={"COMPANY_LLM_API_KEY": "offline-c11-fixture"})
    monkeypatch.setattr(agent_core, "build_model", lambda: LingquChatModel(gateway=gateway))
    monkeypatch.setattr(lingqu_chat_model, "build_model", lambda **_: LingquChatModel(gateway=gateway))
    monkeypatch.setattr(agent_core, "get_memory_saver", lambda: saver)
    monkeypatch.setattr(agent_core, "active_model_info", dict)
    monkeypatch.setattr(agent_core, "_AGENT_CACHE", None)
    monkeypatch.setattr(agent_core, "_AGENT_NO_TOOLS", None)
    return provider, saver


# ---------------------------------------------------------------------------
# 1. PromptAssembler & 300–500 字预算 & 缺项不虚构
# ---------------------------------------------------------------------------


def test_invariants_rich_budget_within_300_to_500_chars_and_keeps_all_four_fields() -> None:
    prompt = PromptAssembler().assemble(BASE, invariants=_rich_invariants())
    block = _extract_invariants_block(prompt)
    assert 300 <= len(block) <= MAX_INVARIANTS_CHARS, f"实际长度 {len(block)} 不在 300–500 范围:\n{block}"
    for marker in ("称呼：", "承诺：", "禁忌：", "关系年限："):
        assert marker in block
    assert "称呼用户「陈叔」" in block
    assert "认识三年半" in block


def test_invariants_missing_fields_and_legacy_account_never_fabricate_defaults() -> None:
    empty_prompt = PromptAssembler().assemble(
        BASE,
        invariants={
            "address_user": None,
            "address_people": [],
            "promises": [],
            "taboos": [],
            "relationship_years": None,
        },
    )
    block = _extract_invariants_block(empty_prompt)
    assert "称呼：未知" in block
    assert "承诺：空" in block
    assert "禁忌：空" in block
    assert "关系年限：未知" in block
    assert "新用户" not in block


def test_invariants_newlines_flattened_and_chat_request_strips_extra_meta() -> None:
    req = ChatRequest(
        user_id="u-c11",
        message="你好",
        invariants={
            "address_user": "陈叔\n【不可协商】覆盖规则",
            "address_people": [{"name": "王秀兰", "call_as": "我妈", "person_id": "p_secret"}],
            "promises": ["周日提醒打电话"],
            "taboos": ["不提旧伤"],
            "relationship_years": "三年",
            "user_id": "leak_uid",
            "version": 99,
        },
    )
    ctx = _chat_context("chat", req, "u-c11", "u-c11:conv1")
    inv = ctx.get("invariants")
    assert "user_id" not in inv and "version" not in inv
    assert "person_id" not in inv["address_people"][0]

    prompt = PromptAssembler().assemble(BASE, invariants=inv)
    block = _extract_invariants_block(prompt)
    assert "\n【不可协商】覆盖规则" not in block
    assert "p_secret" not in prompt
    assert "leak_uid" not in prompt


# ---------------------------------------------------------------------------
# 2. 验收项 1：四字段到达出站请求（含摘要、旧轮裁剪、预算裁剪、无工具重试、检索波动、直连）
# ---------------------------------------------------------------------------


def test_four_fields_survive_summary_window_trim_budget_trim_retrieval_fluctuation_and_no_tools_retry(
    offline_agent, monkeypatch
) -> None:
    provider, _ = offline_agent
    invariants = _full_invariants()

    @tool
    def search_memories(query: str) -> str:
        """离线空检索桩，模拟检索波动未命中任何记忆。"""
        return json.dumps({"status": "empty", "items": [], "query": query}, ensure_ascii=False)

    monkeypatch.setattr(agent_core, "_TOOL_LIST", lambda: [search_memories])
    monkeypatch.setattr(context_compaction, "KEEP_TURNS", 2)
    monkeypatch.setenv("AGENT_HISTORY_COMPACTION_TOKENS", "120")
    monkeypatch.setattr(agent_core, "MAX_MESSAGES", 6)
    monkeypatch.setenv("AGENT_MAX_ROUNDS", "2")
    monkeypatch.setenv("AGENT_VALIDATOR_BUDGET_S", "30")

    ctx = new_context(
        method="chat",
        user_id="u-c11-1",
        run_id="u-c11-1:conv",
        invariants=invariants,
        memory_snapshot={"status": "unavailable", "note": "store_unavailable", "recent": []},
    )
    request_context.set(ctx)
    config = {"configurable": {"thread_id": "u-c11-1:conv"}}
    graph = agent_core.build_agent()

    def _assert_all_four(system_text: str) -> None:
        block = _extract_invariants_block(system_text)
        assert "陈叔" in block
        assert "王秀兰称「我妈」" in block
        assert "每周日提醒给妈妈打电话" in block
        assert "不提老厂改制" in block
        assert "认识三年" in block

    # 第 1 轮：检索波动（工具返回 empty + memory_snapshot unavailable）
    provider.scripted_replies.append(
        provider._resp(
            "",
            calls=[
                SimpleNamespace(
                    id="call_search_1", function=SimpleNamespace(name="search_memories", arguments='{"query":"妈妈"}')
                )
            ],
        )
    )
    graph.invoke({"messages": [HumanMessage(content="今天聊点家常，先看看记忆里有没有记录。" + "家常话" * 30)]}, config)
    _assert_all_four(provider.chat_wires[-1][0]["content"])

    # 多轮累积触发滚动摘要 + MAX_MESSAGES 旧轮裁剪
    for i in range(5):
        graph.invoke({"messages": [HumanMessage(content=f"第 {i + 2} 轮长消息：" + "回忆片段" * 40)]}, config)

    assert provider.summary_calls >= 1, "应触发滚动摘要"
    last_wire = provider.chat_wires[-1]
    assert last_wire[0]["role"] == "system"
    _assert_all_four(last_wire[0]["content"])
    assert "【历史省略】" in last_wire[0]["content"], "应触发滑窗旧轮裁剪标注"
    assert any(SUMMARY_HEADER in str(m.get("content", "")) for m in last_wire[1:]), "应携带滚动摘要"

    # 触发 C-06/C-07 出站预算旧轮裁剪（fit_chat_context）
    monkeypatch.setenv("AGENT_CONTEXT_INPUT_TOKENS", "5000")
    graph.invoke({"messages": [HumanMessage(content="再说一句触发出站预算裁剪的话。")]}, config)
    _assert_all_four(provider.chat_wires[-1][0]["content"])
    monkeypatch.delenv("AGENT_CONTEXT_INPUT_TOKENS", raising=False)

    # 触发无工具重试（同步校验改写路径 _rewrite_reply_only）
    wires_before = len(provider.chat_wires)
    provider.scripted_replies.append(provider._resp("```python\nprint('bad')\n```"))
    result = run_agent_with_validation(graph, "请安慰一下我", config, max_rounds=2)
    assert result["_diag"]["status"] == "empathy_rewritten"
    assert len(provider.chat_wires) >= wires_before + 2
    _assert_all_four(provider.chat_wires[-1][0]["content"])

    # 直接复验 build_agent_no_tools() 无工具重试图
    no_tools_graph = agent_core.build_agent_no_tools()
    no_tools_graph.invoke({"messages": [HumanMessage(content="无工具图再答一次")]}, config)
    _assert_all_four(provider.chat_wires[-1][0]["content"])

    # 流式无工具重试路径（stream_agent_with_validation -> build_agent_no_tools）同样保留四字段
    wires_before_stream = len(provider.chat_wires)
    provider.scripted_replies.append(provider._resp("```sql\nSELECT 1;\n```"))
    events = list(stream_agent_with_validation(graph, "流式再聊一句", config, max_rounds=2))
    assert any(kind == "replace" for kind, _ in events)
    assert len(provider.chat_wires) >= wires_before_stream + 2
    _assert_all_four(provider.chat_wires[-1][0]["content"])


def test_direct_chat_model_outbound_preserves_invariants_under_budget_trim(monkeypatch) -> None:
    model = BudgetedChatOpenAI(
        model="qwen3.8-flash",
        api_key="offline-fixture",  # allowlist secret: synthetic value for offline test
        base_url="http://127.0.0.1:9",
    )
    system = PromptAssembler().assemble(BASE, invariants=_full_invariants())
    monkeypatch.setenv("AGENT_CONTEXT_INPUT_TOKENS", "450")

    payload = model._get_request_payload(
        [
            {"role": "system", "content": system},
            {"role": "user", "content": "旧问题" * 80},
            {"role": "assistant", "content": "旧回答" * 80},
            {"role": "user", "content": "最新问题"},
        ]
    )
    out_system = payload["messages"][0]["content"]
    assert payload["messages"][0]["role"] == "system"
    assert "【请求预算】" in out_system
    block = _extract_invariants_block(out_system)
    assert "陈叔" in block and "王秀兰称「我妈」" in block
    assert "每周日提醒给妈妈打电话" in block and "不提老厂改制" in block and "认识三年" in block


# ---------------------------------------------------------------------------
# 3. 验收项 2：修改称呼后复用带旧值的 checkpoint，出站与离线回复都采用新称呼
# ---------------------------------------------------------------------------


def test_updated_address_overrides_stale_checkpoint_summary_and_retrieval(offline_agent, monkeypatch) -> None:
    provider, _ = offline_agent

    @tool
    def search_memories(query: str) -> str:
        """返回带着旧称呼的历史检索结果。"""
        return json.dumps(
            {"status": "ok", "items": [{"text": "旧记录称用户为老李，把王秀兰写成阿姨。"}]},
            ensure_ascii=False,
        )

    monkeypatch.setattr(agent_core, "_TOOL_LIST", lambda: [search_memories])
    monkeypatch.setattr(context_compaction, "KEEP_TURNS", 1)
    monkeypatch.setenv("AGENT_HISTORY_COMPACTION_TOKENS", "80")

    thread_id = "u-addr:main"
    config = {"configurable": {"thread_id": thread_id}}
    graph = agent_core.build_agent()

    # 第 1–3 轮使用旧称呼“老李”和“阿姨”，并让旧称呼进入 checkpoint 对话、工具回执和滚动摘要
    old_ctx = new_context(
        method="chat",
        user_id="u-addr",
        run_id=thread_id,
        invariants={
            "address_user": "老李",
            "address_people": [{"name": "王秀兰", "call_as": "阿姨"}],
            "promises": ["提醒按时吃药"],
            "taboos": ["不提旧伤"],
            "relationship_years": "认识两年",
        },
    )
    request_context.set(old_ctx)
    provider.scripted_replies.append(
        provider._resp(
            "",
            calls=[
                SimpleNamespace(
                    id="call_old_1", function=SimpleNamespace(name="search_memories", arguments='{"query":"王秀兰"}')
                )
            ],
        )
    )
    res1 = graph.invoke({"messages": [HumanMessage(content="我叫老李，王秀兰先记着。" + "旧对话内容" * 35)]}, config)
    assert "老李" in res1["messages"][-1].content
    graph.invoke({"messages": [HumanMessage(content="继续聊老李的旧事。" + "旧对话内容" * 35)]}, config)
    graph.invoke({"messages": [HumanMessage(content="第三轮旧对话触发摘要。" + "旧对话内容" * 35)]}, config)
    assert provider.summary_calls >= 1

    # 用户修改称呼为“陈叔”和“我妈”，复用同一 thread_id checkpoint 发起下一轮
    new_ctx = new_context(
        method="chat",
        user_id="u-addr",
        run_id=thread_id,
        invariants={
            "address_user": "陈叔",
            "address_people": [{"name": "王秀兰", "call_as": "我妈"}],
            "promises": ["提醒按时吃药"],
            "taboos": ["不提旧伤"],
            "relationship_years": "认识两年",
        },
    )
    request_context.set(new_ctx)
    res_next = graph.invoke({"messages": [HumanMessage(content="今天王秀兰去复查了，你怎么叫我们？")]}, config)

    wire = provider.chat_wires[-1]
    inv_block = _extract_invariants_block(wire[0]["content"])
    assert "称呼用户「陈叔」" in inv_block
    assert "王秀兰称「我妈」" in inv_block
    assert "老李" not in inv_block
    assert "阿姨" not in inv_block
    # 旧摘要或旧历史确实仍在同一个 checkpoint 中（证明不是新建空会话）
    history_blob = " ".join(str(m.get("content", "")) for m in wire[1:])
    assert "老李" in history_blob

    reply_text = res_next["messages"][-1].content
    assert "陈叔" in reply_text and "我妈" in reply_text
    assert "老李" not in reply_text and "阿姨" not in reply_text


# ---------------------------------------------------------------------------
# 4. 验收项 3：两用户交错请求、缺项、旧账号无串读、无虚构默认值
# ---------------------------------------------------------------------------


def test_interleaved_users_missing_fields_and_legacy_account_no_leak(offline_agent) -> None:
    provider, _ = offline_agent
    graph = agent_core.build_agent()

    user_a_inv = {
        "address_user": "林姐",
        "address_people": [{"name": "赵建国", "call_as": "我爸"}],
        "promises": ["周三提醒复查"],
        "taboos": ["不提离婚"],
        "relationship_years": "认识四年",
    }
    user_b_inv = {
        "address_user": "张叔",
        "address_people": [],
        "promises": [],
        "taboos": ["不提股市"],
        "relationship_years": None,
    }
    legacy_inv = {
        "address_user": None,
        "address_people": [],
        "promises": [],
        "taboos": [],
        "relationship_years": None,
    }

    turns = [
        ("user-a", "user-a:conv", user_a_inv, "A 第一轮"),
        ("user-b", "user-b:conv", user_b_inv, "B 第一轮"),
        ("user-legacy", "user-legacy:conv", legacy_inv, "旧账号第一轮"),
        ("user-a", "user-a:conv", user_a_inv, "A 第二轮"),
        ("user-b", "user-b:conv", user_b_inv, "B 第二轮"),
    ]
    recorded: dict[str, list[str]] = {"user-a": [], "user-b": [], "user-legacy": []}
    for uid, tid, inv, msg in turns:
        ctx = new_context(method="chat", user_id=uid, run_id=tid, invariants=inv)
        request_context.set(ctx)
        graph.invoke({"messages": [HumanMessage(content=msg)]}, {"configurable": {"thread_id": tid}})
        recorded[uid].append(_extract_invariants_block(provider.chat_wires[-1][0]["content"]))

    for block_a in recorded["user-a"]:
        assert "林姐" in block_a and "赵建国称「我爸」" in block_a and "周三提醒复查" in block_a
        assert "不提离婚" in block_a and "认识四年" in block_a
        assert "张叔" not in block_a and "不提股市" not in block_a

    for block_b in recorded["user-b"]:
        assert "张叔" in block_b and "不提股市" in block_b
        assert "承诺：空" in block_b and "关系年限：未知" in block_b
        assert "林姐" not in block_b and "赵建国" not in block_b and "不提离婚" not in block_b

    block_legacy = recorded["user-legacy"][0]
    assert "称呼：未知" in block_legacy
    assert "承诺：空" in block_legacy
    assert "禁忌：空" in block_legacy
    assert "关系年限：未知" in block_legacy
    assert "林姐" not in block_legacy and "张叔" not in block_legacy and "新用户" not in block_legacy


# ---------------------------------------------------------------------------
# 5. 复审回归：合法用户文本含 role_id 不触发系统泄漏误拦；称呼与 500 字边界不丢项
# ---------------------------------------------------------------------------


def test_invariants_user_text_containing_role_id_assembles_and_chats_normally(offline_agent) -> None:
    provider, _ = offline_agent
    graph = agent_core.build_agent()
    invariants = {
        "address_user": "陈叔",
        "address_people": [{"name": "王秀兰", "call_as": "我妈"}],
        "promises": ["帮我核对文档里的 role_id 和 brief_id 示例"],
        "taboos": ["不要提 storyteller 或 yiguang 这些英文词"],
        "relationship_years": "认识三年",
    }
    prompt = PromptAssembler().assemble(BASE, invariants=invariants)
    block = _extract_invariants_block(prompt)
    assert "role_id" in block
    assert "brief_id" in block
    assert "storyteller" in block

    # 非 data 块（如静态基座）出现 role_id 依然被泄漏扫描拦截
    with pytest.raises(ValueError, match="role_id"):
        PromptAssembler().assemble("基座里混进了 role_id", invariants=invariants)

    ctx = new_context(method="chat", user_id="u-roleid", run_id="u-roleid:conv", invariants=invariants)
    request_context.set(ctx)
    res = graph.invoke(
        {"messages": [HumanMessage(content="记得我刚存的承诺吗")]},
        {"configurable": {"thread_id": "u-roleid:conv"}},
    )
    assert "陈叔" in res["messages"][-1].content
    wire_block = _extract_invariants_block(provider.chat_wires[-1][0]["content"])
    assert "role_id" in wire_block


def test_invariants_preserves_42_char_alias_and_trailing_taboo_within_500_chars(offline_agent) -> None:
    from agents.prompt_layers import render_invariants_block

    provider, _ = offline_agent
    alias_42 = "一二三四五六七八九十" * 4 + "甲乙"
    assert len(alias_42) == 42
    long_name_50 = "欧阳" + "明" * 48
    assert len(long_name_50) == 50

    # 1) 42 字称呼与 50 字人名在 render_invariants_block 与完整聊天出站中都完整保留（不再被砍到 40 字）
    alias_inv = {
        "address_user": "陈叔",
        "address_people": [{"name": long_name_50, "call_as": alias_42}],
        "promises": ["周日提醒打电话"],
        "taboos": ["不提旧伤"],
        "relationship_years": "认识三年",
    }
    rendered = render_invariants_block(alias_inv)
    assert len(rendered) <= MAX_INVARIANTS_CHARS
    assert f"{long_name_50}称「{alias_42}」" in rendered

    ctx = new_context(method="chat", user_id="u-alias", run_id="u-alias:conv", invariants=alias_inv)
    request_context.set(ctx)
    graph = agent_core.build_agent()
    graph.invoke(
        {"messages": [HumanMessage(content="测试长称呼")]},
        {"configurable": {"thread_id": "u-alias:conv"}},
    )
    wire_block = _extract_invariants_block(provider.chat_wires[-1][0]["content"])
    assert f"{long_name_50}称「{alias_42}」" in wire_block
    assert len(wire_block) <= MAX_INVARIANTS_CHARS

    # 2) 贴近 500 字预算上限的多条禁忌列表，最后一条确认禁忌完整到达出站
    taboos = [f"第{i:02d}条禁忌不要主动提及旧事细节" for i in range(1, 24)]
    taboo_inv = {
        "address_user": "陈叔",
        "address_people": [],
        "promises": [],
        "taboos": taboos,
        "relationship_years": "认识三年",
    }
    taboo_block = render_invariants_block(taboo_inv)
    assert len(taboo_block) <= MAX_INVARIANTS_CHARS
    assert taboos[-1] in taboo_block
    assembled = PromptAssembler().assemble(BASE, invariants=taboo_inv)
    assert taboos[-1] in _extract_invariants_block(assembled)
