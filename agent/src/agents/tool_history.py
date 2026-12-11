"""C-04: Degrade prior-turn tool results to compact one-line projections for model input.

Design invariants:
  - Current-turn tool results stay intact (using current-turn recall dedup / web preview)
    so the model can answer using them without re-invoking tools in a loop (H-08 lesson).
  - Prior-turn tool results (before the latest genuine user turn) are projected to one
    line in the model view only; checkpoint messages keep full raw payloads for
    evidence refs, OutputValidator checks, and next-turn web collection saves.
  - Default model-side reference is ``ref=call:<tool_call_id>`` (valid while the
    checkpoint retains the message). ``fetch_url_content(preview_only=true)`` also
    preserves ``source_call_id=<tool_call_id>`` so a follow-up turn can still save full text.
  - Write/delete results preserve real success/failure/duplicate and ``undoable`` facts.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any
from uuid import UUID

from yishu.turn_markers import current_turn_start

HISTORICAL_TOOL_PREFIX = "[历史回执]"
MAX_HISTORICAL_LINE_CHARS = 180
_MAX_CONCLUSION_CHARS = 64
_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")

_WRITE_TOOLS = frozenset(
    {
        "save_memory",
        "update_memory_summary",
        "delete_memory",
        "save_knowledge_collection",
        "delete_knowledge_collection",
        "link_memory_to_collection",
        "record_person",
    }
)
_DELETE_TOOLS = frozenset({"delete_memory", "delete_knowledge_collection"})
_FAILED_STATUSES = frozenset(
    {
        "rejected",
        "unavailable",
        "error",
        "failed",
        "not_found",
        "invalid_entry_id",
        "empty_summary",
        "duplicate_entry_id",
        "supersedes_not_found",
    }
)


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _str_field(data: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = data.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""


def _opaque_id(value: Any) -> str:
    """Keep opaque IDs intact without truncation; strip only control line breaks."""
    if not isinstance(value, str):
        return ""
    return value.replace("\r", "").replace("\n", "").strip()


def _one_line(value: Any, limit: int = _MAX_CONCLUSION_CHARS) -> str:
    text = " ".join(str(value or "").split()).strip()
    if limit > 0 and len(text) > limit:
        return text[: max(1, limit - 1)] + "…"
    return text


def _content_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, Mapping) and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "".join(parts)
    return str(content)


def _undoable_label(data: Mapping[str, Any]) -> str:
    if "undoable" not in data:
        return ""
    if data.get("undoable") is True:
        days = data.get("restore_days")
        return f"可撤销({days}天内可找回)" if _is_int(days) and days > 0 else "可撤销"
    if data.get("undoable") is False:
        return "不可撤销(永久删除)"
    return ""


def _count_collection(data: Mapping[str, Any]) -> tuple[str, int] | None:
    raw_hits = data.get("hits")
    raw_summaries = data.get("summaries")
    if isinstance(raw_hits, list) or isinstance(raw_summaries, list):
        if raw_hits is not None and not isinstance(raw_hits, list):
            return None
        if raw_summaries is not None and not isinstance(raw_summaries, list):
            return None
        raw_memories = data.get("memories")
        if raw_memories is not None and not isinstance(raw_memories, list):
            return None
        hits = len(raw_hits) if isinstance(raw_hits, list) else 0
        summaries = len(raw_summaries) if isinstance(raw_summaries, list) else 0
        memories = len(raw_memories) if isinstance(raw_memories, list) else 0
        raw_count = data.get("count")
        count_val = raw_count if _is_int(raw_count) and raw_count >= 0 else 0
        total = max(hits + summaries, memories, count_val)
        return ("条记忆", total)
    for key, unit in (
        ("memories", "条记忆"),
        ("collections", "条收藏"),
        ("favorites", "条收藏"),
        ("events", "个事件"),
        ("items", "条"),
    ):
        value = data.get(key)
        if isinstance(value, list):
            return (unit, len(value))
    for key in ("count", "total", "total_memories", "total_collections"):
        value = data.get(key)
        if _is_int(value) and value >= 0:
            return ("条", value)
    return None


def _validated_person_id(value: Any) -> str:
    """Validate and return a full, untruncated person_id (UUID or compact safe identifier)."""
    if not isinstance(value, str):
        return ""
    candidate = value.strip()
    if not candidate:
        return ""
    try:
        UUID(candidate)
    except ValueError:
        return candidate if _SAFE_ID_RE.fullmatch(candidate) else ""
    return candidate


def _summarize_json_payload(
    tool_name: str,
    data: Mapping[str, Any],
    raw_len: int,
    ref_id: str,
) -> tuple[str, tuple[str, ...], bool]:
    """Return ``(conclusion, extra_refs, replaces_default_ref)`` from a parsed tool JSON dict.

    Structured references in ``extra_refs`` (e.g. ``person_id=...`` or
    ``source_call_id=...``) are appended outside the conclusion budget so IDs
    are never truncated. When ``replaces_default_ref`` is True (web previews),
    ``source_call_id=<id>`` carries the full opaque tool_call_id once without
    duplicating ``ref=call:<id>``.
    """
    success = data.get("success")
    status = _str_field(data, "status")
    duplicate = data.get("duplicate") is True
    deleted = data.get("deleted")
    suppressed = _one_line(_str_field(data, "suppressed"), 56)
    undo_label = _undoable_label(data)
    detail = _one_line(_str_field(data, "receipt", "message", "reason"), 56)

    if tool_name == "fetch_url_content":
        if success is False:
            return (f"失败:{_one_line(_str_field(data, 'message') or '抓取失败', 44)}", (), False)
        title = _one_line(_str_field(data, "title", "url") or "网页", 24)
        text_len = data.get("text_length")
        if not (_is_int(text_len) and text_len >= 0):
            text_len = len(_content_text(data.get("text_content")))
        if data.get("preview_only") is True and ref_id:
            return (f"已抓「{title}」({text_len}字)", (f"source_call_id={ref_id}",), True)
        return (f"已抓「{title}」({text_len}字)", (), False)

    if tool_name in _DELETE_TOOLS or "undoable" in data:
        if success is False or deleted is False or status in _FAILED_STATUSES:
            msg = _one_line(_str_field(data, "message", "reason") or "未删除", 40)
            parts = [f"失败({status or 'false'})"]
            if undo_label:
                parts.append(undo_label)
            if msg:
                parts.append(msg)
            return (",".join(parts), (), False)
        parts = ["成功:已删"]
        if undo_label:
            parts.append(undo_label)
        elif detail:
            parts.append(detail)
        return (",".join(parts), (), False)

    if tool_name in _WRITE_TOOLS:
        if duplicate:
            return (f"重复未新写:{detail or '已存在'}", (), False)
        if status == "exists":
            pid = _validated_person_id(data.get("person_id"))
            extra_refs = (f"person_id={pid}",) if pid else ()
            return ("已存在未覆盖", extra_refs, False)
        if success is False or status in _FAILED_STATUSES:
            return (f"失败({status or 'false'}):{detail or '未生效'}", (), False)
        if status == "updated" or tool_name == "update_memory_summary":
            return (f"成功:已更新,{detail}" if detail else "成功:已更新", (), False)
        if tool_name == "record_person":
            state = _one_line(_str_field(data, "effective_state") or detail, 36)
            pid = _validated_person_id(data.get("person_id"))
            extra_refs = (f"person_id={pid}",) if pid else ()
            return (f"成功:已记人物({state})" if state else "成功:已记人物", extra_refs, False)
        return (f"成功:{detail}" if detail else "成功", (), False)

    if suppressed:
        return (f"受限:{suppressed}", (), False)
    if success is False or status in _FAILED_STATUSES:
        return (f"失败({status or 'false'}):{detail or '未成功'}", (), False)

    if tool_name == "find_file":
        items = data.get("items") if isinstance(data.get("items"), list) else []
        mode = "含正文" if data.get("text_included") is True else "元数据"
        return (f"找到{len(items)}份文件({mode})", (), False)

    if tool_name == "export_knowledge_collections":
        total = data.get("total_collections")
        if not (_is_int(total) and total >= 0):
            total = data.get("total")
        if _is_int(total) and total >= 0:
            return (f"已导出{total}条收藏", (), False)
        return (f"成功:{detail or '已导出'}", (), False)

    counted = _count_collection(data)
    if counted is not None:
        unit, count = counted
        prefix = f"{status}," if status and status != "ok" else ""
        return (f"{prefix}返回{count}{unit}", (), False)

    if detail:
        return (f"成功:{detail}", (), False)
    return (f"状态={status or 'ok'}({raw_len}字)", (), False)


def _summarize_plain_text(tool_name: str, text: str) -> str:
    stripped = text.strip()
    if tool_name == "read_skill":
        if stripped.startswith("读取技能失败"):
            return f"失败:{_one_line(stripped, 44)}"
        first_line = next((line.lstrip("# ").strip() for line in stripped.splitlines() if line.strip()), "")
        label = _one_line(first_line, 20) or "技能"
        return f"已读「{label}」"
    if not stripped:
        return "空结果"
    compact = _one_line(stripped, 40)
    if len(stripped) > 40:
        return f"{compact}({len(stripped)}字)"
    return compact


def format_historical_tool_result(tool_name: str, raw_content: Any, tool_call_id: str) -> str:
    """Format a completed prior-turn tool result into one bounded line."""
    name = _one_line(tool_name, 48) or "tool"
    raw_call_id = _opaque_id(tool_call_id)
    ref_id = raw_call_id or "unknown"
    text = _content_text(raw_content)

    extra_refs: tuple[str, ...] = ()
    replaces_default_ref = False
    conclusion = ""
    stripped = text.strip()
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
        except (ValueError, TypeError, RecursionError):
            parsed = None
        if isinstance(parsed, Mapping):
            conclusion, extra_refs, replaces_default_ref = _summarize_json_payload(name, parsed, len(text), raw_call_id)

    if not conclusion:
        conclusion = _summarize_plain_text(name, text)

    ref_parts = list(extra_refs)
    if not replaces_default_ref:
        ref_parts.append(f"ref=call:{ref_id}")

    prefix = f"{HISTORICAL_TOOL_PREFIX}{name}"
    tail = "|".join(ref_parts)
    line = f"{prefix}|{_one_line(conclusion, _MAX_CONCLUSION_CHARS)}|{tail}"
    if len(line) > MAX_HISTORICAL_LINE_CHARS:
        # Preserve opaque reference IDs verbatim; spend the remaining budget on the conclusion.
        available = MAX_HISTORICAL_LINE_CHARS - len(prefix) - len(tail) - 2
        if available >= 2:
            line = f"{prefix}|{_one_line(conclusion, available)}|{tail}"
        else:
            line = f"{prefix}|{tail}"
    return line


def _tool_names_by_call_id(messages: Sequence[Any]) -> dict[str, str]:
    names: dict[str, str] = {}
    for msg in messages:
        for call in getattr(msg, "tool_calls", None) or ():
            if isinstance(call, Mapping):
                call_id = call.get("id")
                name = call.get("name")
                if isinstance(call_id, str) and call_id and isinstance(name, str) and name:
                    names[call_id] = name
    return names


def project_tool_history(
    messages: Sequence[Any],
    *,
    current_turn_projector: Callable[[Any], Any] | None = None,
) -> list[Any]:
    """Project prior-turn ToolMessages to one line while keeping current-turn results intact.

    ``messages`` is never mutated in place; updated ToolMessages are produced via
    ``model_copy(update={"content": ...})`` so checkpoint payloads remain untouched.
    """
    turn_start = current_turn_start(messages)
    call_names = _tool_names_by_call_id(messages)
    projected: list[Any] = []
    for index, message in enumerate(messages):
        is_tool = getattr(message, "type", None) == "tool"
        if not is_tool:
            projected.append(message)
            continue
        if index < turn_start:
            call_id = str(getattr(message, "tool_call_id", "") or "")
            tool_name = str(getattr(message, "name", "") or call_names.get(call_id) or "tool")
            one_line = format_historical_tool_result(tool_name, getattr(message, "content", ""), call_id)
            if hasattr(message, "model_copy"):
                projected.append(message.model_copy(update={"content": one_line}))
            elif isinstance(message, Mapping):
                projected.append({**message, "content": one_line})
            else:
                projected.append(message)
        elif current_turn_projector is not None:
            projected.append(current_turn_projector(message))
        else:
            projected.append(message)
    return projected


__all__ = [
    "HISTORICAL_TOOL_PREFIX",
    "MAX_HISTORICAL_LINE_CHARS",
    "format_historical_tool_result",
    "project_tool_history",
]
