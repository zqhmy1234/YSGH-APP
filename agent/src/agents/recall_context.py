"""Remove duplicated recall text from the model's view of tool history."""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

_RECALL_TEXT_FIELDS = ("content", "text", "snippet", "summary")


def project_recall_history(messages: Sequence[Any]) -> list[Any]:
    return [_project_result(message) for message in messages]


def _project_result(message: Any) -> Any:
    if (
        getattr(message, "type", None) != "tool"
        or getattr(message, "name", None) != "search_memories"
        or not isinstance(getattr(message, "content", None), str)
    ):
        return message
    try:
        data = json.loads(message.content)
    except ValueError:
        return message
    if not isinstance(data, dict):
        return message

    hits = data.get("hits")
    summaries = data.get("summaries")
    memories = data.get("memories")
    if not isinstance(hits, list) or not isinstance(summaries, list) or not isinstance(memories, list):
        return message
    sources = [*hits, *summaries]
    if len(sources) != len(memories):
        return message

    changed = False
    for source, memory in zip(sources, memories, strict=True):
        if not isinstance(source, dict) or not isinstance(memory, dict):
            continue
        source_id = source.get("entry_id") or source.get("content_id")
        if not source_id or source_id != memory.get("id"):
            continue
        for field in _RECALL_TEXT_FIELDS:
            value = memory.get(field)
            if isinstance(value, str) and value and any(source.get(key) == value for key in _RECALL_TEXT_FIELDS):
                del memory[field]
                changed = True

    if changed:
        content = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        return message.model_copy(update={"content": content})
    return message
