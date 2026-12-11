"""Server-owned turn markers stored in message metadata (never trusted from user text).

Why metadata instead of text matching:
  - A user can type literal "[校验反馈]" or "【早期对话摘要】" in their own message.
    Matching content substrings treats that real user turn as a synthetic continuation
    and leaks the previous turn's tool calls or breaks outbound budget trimming.
  - Storing a server-owned key in ``response_metadata`` persists through LangGraph
    checkpoints and stays out of provider wire payloads.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

TURN_KIND_KEY = "yishu_turn_kind"
KIND_VALIDATION_FEEDBACK = "validation_feedback"
KIND_HISTORY_SUMMARY = "history_summary"

_SYNTHETIC_TURN_KINDS = frozenset({KIND_VALIDATION_FEEDBACK, KIND_HISTORY_SUMMARY})


def validation_feedback_metadata() -> dict[str, str]:
    """Metadata attached to server-generated validation retry feedback messages."""
    return {TURN_KIND_KEY: KIND_VALIDATION_FEEDBACK}


def history_summary_metadata() -> dict[str, str]:
    """Metadata attached to synthetic rolling summary messages."""
    return {TURN_KIND_KEY: KIND_HISTORY_SUMMARY}


def turn_kind(message: Any) -> str:
    """Read the server-assigned turn kind from a LangChain message or mapping."""
    meta = getattr(message, "response_metadata", None)
    if isinstance(meta, Mapping):
        kind = meta.get(TURN_KIND_KEY)
        if isinstance(kind, str) and kind:
            return kind
    if isinstance(message, Mapping):
        nested = message.get("response_metadata")
        if isinstance(nested, Mapping):
            kind = nested.get(TURN_KIND_KEY)
            if isinstance(kind, str) and kind:
                return kind
    return ""


def is_validation_feedback(message: Any) -> bool:
    return turn_kind(message) == KIND_VALIDATION_FEEDBACK


def is_history_summary(message: Any) -> bool:
    return turn_kind(message) == KIND_HISTORY_SUMMARY


def is_synthetic_turn_message(message: Any) -> bool:
    return turn_kind(message) in _SYNTHETIC_TURN_KINDS


def is_human_message(message: Any) -> bool:
    role = getattr(message, "type", None)
    if role == "human":
        return True
    if isinstance(message, Mapping):
        return message.get("role") == "user" or message.get("type") == "human"
    return False


def is_real_user_message(message: Any) -> bool:
    """True only for genuine user turns (excludes validation feedback and summaries)."""
    return is_human_message(message) and not is_synthetic_turn_message(message)


def current_turn_start(messages: Sequence[Any]) -> int:
    """Index of the latest genuine user message; returns 0 if none is present."""
    for index in range(len(messages) - 1, -1, -1):
        if is_real_user_message(messages[index]):
            return index
    return 0


def user_non_boundary_indices(
    source_messages: Sequence[Any],
    wire_messages: Sequence[Mapping[str, Any]],
) -> tuple[int, ...]:
    """Align synthetic human messages in ``source_messages`` to ``wire_messages`` user indices.

    Matching by relative user-message order works regardless of whether system messages
    were folded or prepended during wire conversion, without adding private keys to wire dicts.
    """
    source_flags = [is_synthetic_turn_message(msg) for msg in source_messages if is_human_message(msg)]
    wire_user_indices = [idx for idx, msg in enumerate(wire_messages) if msg.get("role") == "user"]
    if len(source_flags) != len(wire_user_indices):
        return ()
    return tuple(idx for idx, is_synthetic in zip(wire_user_indices, source_flags, strict=True) if is_synthetic)


__all__ = [
    "KIND_HISTORY_SUMMARY",
    "KIND_VALIDATION_FEEDBACK",
    "TURN_KIND_KEY",
    "current_turn_start",
    "history_summary_metadata",
    "is_history_summary",
    "is_human_message",
    "is_real_user_message",
    "is_synthetic_turn_message",
    "is_validation_feedback",
    "turn_kind",
    "user_non_boundary_indices",
    "validation_feedback_metadata",
]
