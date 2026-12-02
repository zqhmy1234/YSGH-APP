"""Estimate and trim the input of an OpenAI-compatible chat request."""

from __future__ import annotations

import json
import logging
import os
from collections import Counter
from collections.abc import Collection
from typing import Any

from yishu.observability import log_event

_SYSTEM_ROLES = {"system", "developer"}


def _estimate(value: Any) -> int:
    # A deterministic approximation across providers, including JSON keys and Unicode content.
    serialized = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    return (len(serialized.encode("utf-8", errors="surrogatepass")) + 2) // 3


def _message_section(message: dict[str, Any]) -> str:
    role = message.get("role")
    if role in _SYSTEM_ROLES:
        return "system"
    return "tool_result" if role in {"tool", "function"} else "history"


def _notice(omitted_messages: int) -> str:
    return f"【请求预算】本次请求额外省略了 {omitted_messages} 条较早的对话消息。请以可见记录为准。"


def _add_notice(messages: list[dict[str, Any]], omitted: int) -> list[dict[str, Any]]:
    if messages[0].get("role") in _SYSTEM_ROLES and isinstance(messages[0].get("content"), str):
        first = messages[0]
        messages[0] = {**first, "content": f"{first['content']}\n\n{_notice(omitted)}"}
        return messages
    role = "developer" if any(message.get("role") == "developer" for message in messages) else "system"
    return [{"role": role, "content": _notice(omitted)}, *messages]


def fit_chat_context(
    messages: list[dict[str, Any]],
    tools: tuple[dict[str, Any], ...] | list[dict[str, Any]],
    *,
    model: str,
    input_limit: int | None = None,
    output_reserve: int | None = None,
    non_boundary_indices: Collection[int] | None = None,
) -> list[dict[str, Any]]:
    """Keep the newest turn and remove older whole turns from the outbound request."""
    configured = os.getenv("AGENT_CONTEXT_INPUT_TOKENS")
    if configured:
        try:
            cap = int(configured)
            if cap <= 0:
                raise ValueError
        except ValueError:
            log_event("model_context_budget_invalid", level=logging.WARNING)
        else:
            input_limit = cap if input_limit is None else min(cap, input_limit)

    sizes = [_estimate(message) + 3 for message in messages]
    sections = [_message_section(message) for message in messages]
    tokens = Counter[str]()
    for section, size in zip(sections, sizes, strict=True):
        tokens[section] += size
    tool_tokens = _estimate(tools) if tools else 0
    input_tokens = sum(sizes) + tool_tokens + 3
    before = input_tokens
    omitted = 0
    skip_boundaries = frozenset(non_boundary_indices or ())
    if input_limit is not None and input_tokens > input_limit:
        start = 0
        for boundary, message in enumerate(messages):
            if message.get("role") != "user" or boundary == start or boundary in skip_boundaries:
                continue
            for index in range(start, boundary):
                if sections[index] != "system":
                    tokens[sections[index]] -= sizes[index]
                    input_tokens -= sizes[index]
                    omitted += 1
            start = boundary
            # Use a whole system message as the upper estimate for the notice.
            notice_tokens = _estimate({"role": "developer", "content": _notice(omitted)}) + 3
            if omitted and input_tokens + notice_tokens <= input_limit:
                break
        if omitted:
            messages = _add_notice(
                [message for index, message in enumerate(messages[:start]) if sections[index] == "system"]
                + messages[start:],
                omitted,
            )
            system_tokens = sum(_estimate(message) + 3 for message in messages if _message_section(message) == "system")
            input_tokens += system_tokens - tokens["system"]
            tokens["system"] = system_tokens

    log_event(
        "model_context_budget",
        level=logging.WARNING if input_limit is not None and before > input_limit else logging.INFO,
        model=model,
        input_limit=input_limit,
        output_reserve=output_reserve,
        input_tokens_before=before,
        input_tokens=input_tokens,
        system_tokens=tokens["system"],
        tool_schema_tokens=tool_tokens,
        history_tokens=tokens["history"],
        tool_result_tokens=tokens["tool_result"],
        omitted_messages=omitted,
        over_budget=input_limit is not None and input_tokens > input_limit,
    )
    return messages
