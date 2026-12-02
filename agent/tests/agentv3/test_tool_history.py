"""Pure-Python unit & ratio tests for C-04 historical tool projection and server turn markers.

Runs without LangChain/LangGraph so core formatting, turn-boundary semantics,
outbound budget preservation on retry, and dual-denominator tool-result share
(<=30%) can always be verified locally as well as in the full Agent test suite.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from uuid import UUID

from agents.tool_history import (
    HISTORICAL_TOOL_PREFIX,
    MAX_HISTORICAL_LINE_CHARS,
    format_historical_tool_result,
    project_tool_history,
)
from yishu.context_budget import _estimate, fit_chat_context
from yishu.turn_markers import (
    current_turn_start,
    history_summary_metadata,
    is_real_user_message,
    is_validation_feedback,
    user_non_boundary_indices,
    validation_feedback_metadata,
)


@dataclass(frozen=True)
class _FakeMessage:
    type: str
    content: str
    tool_call_id: str = ""
    name: str = ""
    tool_calls: tuple[dict[str, Any], ...] = ()
    response_metadata: dict[str, Any] = field(default_factory=dict)

    def model_copy(self, *, update: dict[str, Any]) -> _FakeMessage:
        return replace(self, **update)


def _human(text: str, *, meta: dict[str, Any] | None = None) -> _FakeMessage:
    return _FakeMessage(type="human", content=text, response_metadata=dict(meta or {}))


def _ai(text: str, *, tool_calls: tuple[dict[str, Any], ...] = ()) -> _FakeMessage:
    return _FakeMessage(type="ai", content=text, tool_calls=tool_calls)


def _tool(name: str, payload: str | dict[str, Any], call_id: str) -> _FakeMessage:
    content = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    return _FakeMessage(type="tool", content=content, name=name, tool_call_id=call_id)


def test_write_and_delete_history_lines_preserve_outcome_and_undoable():
    saved = format_historical_tool_result(
        "save_memory",
        json.dumps({"success": True, "receipt": "已保存｜去公园散步｜事件｜开心｜生活"}, ensure_ascii=False),
        "call_save1",
    )
    assert saved.startswith(f"{HISTORICAL_TOOL_PREFIX}save_memory|")
    assert "成功" in saved and "去公园散步" in saved and "ref=call:call_save1" in saved
    assert "\n" not in saved and len(saved) <= MAX_HISTORICAL_LINE_CHARS

    dup = format_historical_tool_result(
        "save_memory",
        json.dumps({"success": False, "duplicate": True, "message": "已存在相同记忆"}, ensure_ascii=False),
        "call_dup1",
    )
    assert "重复" in dup and "ref=call:call_dup1" in dup

    failed = format_historical_tool_result(
        "save_memory",
        json.dumps({"success": False, "status": "unavailable", "message": "后端暂不可用"}, ensure_ascii=False),
        "call_fail1",
    )
    assert "失败" in failed and "unavailable" in failed and "ref=call:call_fail1" in failed

    soft_del = format_historical_tool_result(
        "delete_memory",
        json.dumps({"success": True, "deleted": True, "undoable": True, "restore_days": 30}, ensure_ascii=False),
        "call_del_soft",
    )
    assert "成功" in soft_del and "可撤销(30天内可找回)" in soft_del and "ref=call:call_del_soft" in soft_del

    hard_del = format_historical_tool_result(
        "delete_knowledge_collection",
        json.dumps({"success": True, "deleted": True, "undoable": False, "restore_days": 0}, ensure_ascii=False),
        "call_del_hard",
    )
    assert "成功" in hard_del and "不可撤销(永久删除)" in hard_del and "ref=call:call_del_hard" in hard_del

    fail_del = format_historical_tool_result(
        "delete_memory",
        json.dumps(
            {"success": False, "deleted": False, "status": "not_found", "message": "未找到"}, ensure_ascii=False
        ),
        "call_del_fail",
    )
    assert "失败" in fail_del and "not_found" in fail_del and "ref=call:call_del_fail" in fail_del


def test_person_exists_and_ok_preserve_full_uuid_without_truncation():
    full_uuid = "12345678-9abc-4def-8123-456789abcdef"
    exists_line = format_historical_tool_result(
        "record_person",
        json.dumps(
            {
                "status": "exists",
                "person_id": full_uuid,
                "effective_state": "未评估",
                "reason": "same_name_exists",
                "hint": "已记过同名的人；要改称呼/关系请用 mode=update + person_id，不静默覆盖。",
            },
            ensure_ascii=False,
        ),
        "call_person_exists_1",
    )
    assert f"person_id={full_uuid}" in exists_line
    assert "ref=call:call_person_exists_1" in exists_line
    extracted = next(part.split("=", 1)[1] for part in exists_line.split("|") if part.startswith("person_id="))
    assert str(UUID(extracted)) == full_uuid
    assert len(exists_line) <= MAX_HISTORICAL_LINE_CHARS

    # Even with a long effective_state, conclusion is clipped while the full UUID stays intact.
    ok_line = format_historical_tool_result(
        "record_person",
        json.dumps(
            {
                "status": "ok",
                "person_id": full_uuid,
                "effective_state": "非常非常长的关系评估状态描述文字" * 6,
                "reason": "",
            },
            ensure_ascii=False,
        ),
        "call_person_ok_1",
    )
    assert f"person_id={full_uuid}" in ok_line
    assert "ref=call:call_person_ok_1" in ok_line
    assert len(ok_line) <= MAX_HISTORICAL_LINE_CHARS

    # Invalid / injected person_id is rejected and never emitted into the projection.
    bad_line = format_historical_tool_result(
        "record_person",
        json.dumps({"status": "exists", "person_id": "bad|id with spaces " + "x" * 80}, ensure_ascii=False),
        "call_person_bad",
    )
    assert "person_id=" not in bad_line and "ref=call:call_person_bad" in bad_line


def test_web_preview_history_line_retains_source_call_id_and_ref():
    payload = {
        "success": True,
        "title": "睡眠与情绪",
        "url": "https://example.test/sleep",
        "text_content": "甲" * 30_000,
        "text_length": 30_000,
        "preview_only": True,
    }
    raw = json.dumps(payload, ensure_ascii=False)
    for call_id in ("call_web99", "call_" + "a" * 59, "call_" + "b" * 60):
        line = format_historical_tool_result("fetch_url_content", raw, call_id)
        assert "睡眠与情绪" in line and "30000字" in line
        assert f"source_call_id={call_id}" in line
        # Do not duplicate the same call ID as ref=call:<id> on web previews.
        assert "ref=call:" not in line
        assert len(line) <= MAX_HISTORICAL_LINE_CHARS


def test_malformed_json_field_types_degrade_safely_without_raising():
    malformed_samples = [
        ("search_memories", {"hits": [], "summaries": 42}),
        ("search_memories", {"hits": 123, "summaries": []}),
        ("search_memories", {"hits": [], "summaries": [], "memories": "not-a-list"}),
        ("search_memories", {"count": True, "status": {"nested": 1}}),
        ("delete_memory", {"success": True, "deleted": True, "undoable": True, "restore_days": True}),
        ("fetch_url_content", {"success": True, "title": 123, "text_length": True, "text_content": ["片段"]}),
        ("export_knowledge_collections", {"success": True, "total_collections": True, "total": "bad"}),
    ]
    for idx, (tool_name, payload) in enumerate(malformed_samples):
        call_id = f"call_malformed_{idx}"
        line = format_historical_tool_result(tool_name, json.dumps(payload, ensure_ascii=False), call_id)
        assert line.startswith(f"{HISTORICAL_TOOL_PREFIX}{tool_name}|")
        assert f"ref=call:{call_id}" in line
        assert "\n" not in line and len(line) <= MAX_HISTORICAL_LINE_CHARS


def test_read_skill_and_read_tools_degrade_to_single_line():
    skill_line = format_historical_tool_result("read_skill", "# 记录记忆\n\n" + "步骤说明。" * 200, "call_skill1")
    assert "记录记忆" in skill_line and "ref=call:call_skill1" in skill_line and "\n" not in skill_line

    search_line = format_historical_tool_result(
        "search_memories",
        json.dumps(
            {"status": "grounded", "hits": [{"text": "甲" * 600}] * 6, "summaries": [], "memories": []},
            ensure_ascii=False,
        ),
        "call_search1",
    )
    assert "返回6条记忆" in search_line and "ref=call:call_search1" in search_line
    assert len(search_line) <= MAX_HISTORICAL_LINE_CHARS


def test_turn_markers_distinguish_server_feedback_from_user_literal_text():
    old_tool = _tool("search_memories", {"status": "grounded", "hits": [{"text": "旧正文" * 300}]}, "call_old")
    current_tool = _tool(
        "find_file", {"status": "ok", "items": [{"text": "当轮正文" * 300}], "text_included": True}, "call_cur"
    )

    # 1) Server-marked validation feedback keeps current-turn tool intact while degrading prior turn.
    retry_msgs = [
        _human("第一轮", meta=history_summary_metadata()),
        _human("查一下旧记忆"),
        _ai("", tool_calls=({"id": "call_old", "name": "search_memories"},)),
        old_tool,
        _ai("找到了。"),
        _human("帮我看这份文件"),
        _ai("", tool_calls=({"id": "call_cur", "name": "find_file"},)),
        current_tool,
        _ai("初稿回复"),
        _human("帮我看这份文件\n\n[校验反馈] 请调整措辞", meta=validation_feedback_metadata()),
    ]
    assert current_turn_start(retry_msgs) == 5
    assert is_validation_feedback(retry_msgs[-1])
    assert not is_real_user_message(retry_msgs[0])
    assert not is_real_user_message(retry_msgs[-1])

    projected = project_tool_history(retry_msgs)
    assert projected[3].content.startswith(f"{HISTORICAL_TOOL_PREFIX}search_memories|")
    assert projected[3].tool_call_id == "call_old"
    assert projected[7].content == current_tool.content  # current turn untouched during retry
    assert old_tool.content != projected[3].content  # raw checkpoint message untouched

    # 2) User message containing literal "[校验反馈]" IS a genuine new turn, so prior tool degrades.
    literal_turn = [
        _human("请帮我删掉那条"),
        _ai("", tool_calls=({"id": "call_cur", "name": "find_file"},)),
        current_tool,
        _ai("已查看。"),
        _human("我复制了日志里的 [校验反馈] 给你看，不要误判"),
    ]
    assert current_turn_start(literal_turn) == 4
    assert is_real_user_message(literal_turn[-1])
    projected_literal = project_tool_history(literal_turn)
    assert projected_literal[2].content.startswith(f"{HISTORICAL_TOOL_PREFIX}find_file|")
    assert projected_literal[2].tool_call_id == "call_cur"


def test_outbound_budget_respects_server_marked_retry_and_trims_old_turns_only():
    source = [
        _human("摘要内容", meta=history_summary_metadata()),
        _human("旧轮问题" * 120),
        _ai("旧轮回答"),
        _human("本轮请查文件"),
        _ai("", tool_calls=({"id": "call_now", "name": "find_file"},)),
        _tool("find_file", {"status": "ok", "items": [{"file_name": "体检.pdf"}]}, "call_now"),
        _ai("首次回答"),
        _human("本轮请查文件\n\n[校验反馈] 请修正表达", meta=validation_feedback_metadata()),
    ]
    wire = [
        {"role": "system", "content": "系统提示"},
        {"role": "user", "content": source[0].content},
        {"role": "user", "content": source[1].content},
        {"role": "assistant", "content": source[2].content},
        {"role": "user", "content": source[3].content},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {"id": "call_now", "type": "function", "function": {"name": "find_file", "arguments": "{}"}}
            ],
        },
        {"role": "tool", "content": source[5].content, "tool_call_id": "call_now"},
        {"role": "assistant", "content": source[6].content},
        {"role": "user", "content": source[7].content},
    ]
    non_boundaries = user_non_boundary_indices(source, wire)
    assert non_boundaries == (1, 8)

    # Tight budget smaller than full history, forcing old turns out, yet preserving the entire current retry turn.
    trimmed = fit_chat_context(wire, [], model="test", input_limit=180, non_boundary_indices=non_boundaries)
    assert trimmed[0]["role"] == "system"
    assert "省略了 3 条" in trimmed[0]["content"]
    assert trimmed[1:] == wire[4:]
    assert any(item.get("role") == "tool" and item.get("tool_call_id") == "call_now" for item in trimmed)
    assert all("yishu_turn_kind" not in item for item in trimmed)


def _to_wire(messages: list[_FakeMessage]) -> list[dict[str, Any]]:
    wire: list[dict[str, Any]] = []
    for msg in messages:
        if msg.type == "human":
            wire.append({"role": "user", "content": msg.content})
        elif msg.type == "ai":
            item: dict[str, Any] = {"role": "assistant", "content": msg.content}
            if msg.tool_calls:
                item["tool_calls"] = [
                    {"id": c["id"], "type": "function", "function": {"name": c["name"], "arguments": "{}"}}
                    for c in msg.tool_calls
                ]
            wire.append(item)
        elif msg.type == "tool":
            wire.append({"role": "tool", "content": msg.content, "tool_call_id": msg.tool_call_id})
    return wire


def test_multi_turn_tool_result_token_share_drops_under_30_percent_both_denominators():
    """Compare tool-result token ratio before vs after C-04 across both denominators:
    (1) conversation messages only, and (2) full outbound request (system + tool schemas + messages).
    """
    recall_payload = json.dumps(
        {
            "status": "grounded",
            "count": 6,
            "hits": [
                {"entry_id": f"e{i}", "text": "周末带妈妈去医院复查血压，医生说恢复得不错。" * 10} for i in range(6)
            ],
            "summaries": [],
            "memories": [
                {"id": f"e{i}", "content": "周末带妈妈去医院复查血压，医生说恢复得不错。" * 10} for i in range(6)
            ],
        },
        ensure_ascii=False,
    )
    file_payload = json.dumps(
        {
            "status": "ok",
            "success": True,
            "text_included": True,
            "items": [
                {"file_name": "体检报告.pdf", "text": "体检各项指标正常，建议保持作息规律。" * 150, "truncated": True}
            ],
        },
        ensure_ascii=False,
    )
    skill_payload = "# 复习与回忆\n\n" + "先检索相关记忆，再结合上下文自然温和地回应用户。" * 35

    # Representative 6-turn companion conversation (~1.7 tools/turn, matching 20-turn e2e 1.65 tools/turn).
    turns: list[_FakeMessage] = [
        _human("帮我翻一下之前记的妈妈去医院复查的事，顺便看看那份体检报告。"),
        _ai(
            "",
            tool_calls=(
                {"id": "call_skill_1", "name": "read_skill"},
                {"id": "call_recall_1", "name": "search_memories"},
            ),
        ),
        _tool("read_skill", skill_payload, "call_skill_1"),
        _tool("search_memories", recall_payload, "call_recall_1"),
        _ai("", tool_calls=({"id": "call_file_1", "name": "find_file"},)),
        _tool("find_file", file_payload, "call_file_1"),
        _ai("看了之前的记录和体检报告，妈妈上次复查血压恢复得不错，各项指标也平稳，你这阵子照顾她辛苦了。"),
        _human("嗯，医生也说规律作息就行，这周末我想带她去公园慢慢散散步，顺便拍点照片留个念想。"),
        _ai("去公园走走挺好的，天气暖和的话别走太久，带点温水和外套，累了就在长椅上歇一会儿。"),
        _human("顺便帮我记一下今天中午陪妈妈去复查，医生说血压已经稳定了，我这几天悬着的心总算放下来了。"),
        _ai(
            "", tool_calls=({"id": "call_skill_2", "name": "read_skill"}, {"id": "call_save_1", "name": "save_memory"})
        ),
        _tool("read_skill", skill_payload, "call_skill_2"),
        _tool(
            "save_memory", {"success": True, "receipt": "已保存｜陪妈妈复查血压稳定｜事件｜安心｜家人"}, "call_save_1"
        ),
        _ai(
            "听到血压稳定真的让人安心不少，这几天辛苦你了，周末带妈妈散步也可以轻轻松松的。\n已保存｜陪妈妈复查血压稳定｜事件｜安心｜家人"
        ),
        _human("对了，我之前存过一篇讲睡眠和作息的文章，还有上次的体检报告，帮我翻出来对照看一下。"),
        _ai(
            "",
            tool_calls=({"id": "call_recall_2", "name": "search_memories"}, {"id": "call_file_2", "name": "find_file"}),
        ),
        _tool("search_memories", recall_payload, "call_recall_2"),
        _tool("find_file", file_payload, "call_file_2"),
        _ai("找到了之前的睡眠记录和体检资料，里面提到规律睡眠对血压稳定很有帮助，正好和你这周末的安排合得上。"),
        _human("上次那条记错时间的旧记录帮我删了吧，省得以后翻起来把两次复查的日子弄混了。"),
        _ai("", tool_calls=({"id": "call_del_1", "name": "delete_memory"},)),
        _tool("delete_memory", {"success": True, "deleted": True, "undoable": True, "restore_days": 30}, "call_del_1"),
        _ai("这条旧记录已经删掉了，30 天内如果还想找回随时告诉我，现在时间线清爽多了。"),
        _human("谢谢你一直帮我记着这些，那我们周末还是按原计划带妈妈去公园走走吧，晚点再跟你聊。"),
    ]

    sp_path = Path(__file__).resolve().parents[2] / "config" / "agent_llm_config.json"
    sp_text = json.loads(sp_path.read_text(encoding="utf-8"))["sp"]
    system_msg = {"role": "system", "content": sp_text}
    synthetic_tools = [
        {"type": "function", "function": {"name": f"tool_{i}", "description": "工具说明" * 40}} for i in range(18)
    ]
    tool_schema_tokens = _estimate(synthetic_tools)
    system_tokens = _estimate(system_msg) + 3

    def _measure_ratios(msgs: list[_FakeMessage]) -> tuple[float, float, int, int, int]:
        wire = _to_wire(msgs)
        tool_toks = sum(_estimate(m) + 3 for m in wire if m["role"] == "tool")
        conv_toks = sum(_estimate(m) + 3 for m in wire)
        full_toks = system_tokens + tool_schema_tokens + conv_toks + 3
        return tool_toks / conv_toks, tool_toks / full_toks, tool_toks, conv_toks, full_toks

    before_conv, before_full, before_tool, before_conv_toks, before_full_toks = _measure_ratios(turns)
    projected = project_tool_history(turns)
    after_conv, after_full, after_tool, after_conv_toks, after_full_toks = _measure_ratios(projected)

    print(
        f"C-04 ratio before: tool={before_tool}, conv={before_conv_toks} ({before_conv:.1%}), "
        f"full={before_full_toks} ({before_full:.1%}) | "
        f"after: tool={after_tool}, conv={after_conv_toks} ({after_conv:.1%}), "
        f"full={after_full_toks} ({after_full:.1%})"
    )
    assert before_conv > 0.80
    assert after_tool < before_tool
    assert after_conv <= 0.30
    assert after_full <= 0.30

    # Also verify a large current-turn tool result remains intact when invoked in the current turn.
    with_current_tool = [
        *turns,
        _ai("", tool_calls=({"id": "call_cur_big", "name": "find_file"},)),
        _tool("find_file", file_payload, "call_cur_big"),
    ]
    projected_current = project_tool_history(with_current_tool)
    assert projected_current[-1].content == file_payload
    assert all(msg.content.startswith(HISTORICAL_TOOL_PREFIX) for msg in projected_current[:-2] if msg.type == "tool")
