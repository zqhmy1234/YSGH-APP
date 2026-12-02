"""Estimate, trim, and guard the input of an OpenAI-compatible chat request.

Threshold priority and semantics
--------------------------------
1. **Physical model window (highest priority, Lingqu only)**:
   ``window_limit = max(0, profile.context_window - output_reserve)`` passed via
   ``input_limit``. Requests never knowingly bypass the physical model window.
2. **Explicit three-tier thresholds (C-07)**:
   ``AGENT_CONTEXT_WARNING_TOKENS`` < ``AGENT_CONTEXT_ERROR_TOKENS`` <
   ``AGENT_CONTEXT_BLOCKING_TOKENS`` (all positive integers, strictly increasing).
   - ``tokens < warning``: normal outbound path.
   - ``warning <= tokens < error``: log warning only; messages stay unchanged.
   - ``tokens >= error``: trim older whole turns (reusing C-06 compaction + notice)
     until below ``error`` (and within ``window_limit`` if present).
   - ``tokens_after >= blocking``: raise :class:`ContextBudgetBlockedError` before
     calling the model provider (0 provider calls).
   When ``AGENT_CONTEXT_ERROR_TOKENS`` is set, it takes precedence over legacy
   ``AGENT_CONTEXT_INPUT_TOKENS``. When ``AGENT_CONTEXT_ERROR_TOKENS`` is omitted
   but other tier vars are set, a valid ``AGENT_CONTEXT_INPUT_TOKENS`` supplies
   the ``error`` tier. Any invalid or unordered tier configuration logs
   ``model_context_budget_invalid`` and falls back to the C-06 baseline.
3. **Legacy single-limit mode (C-06 compatibility)**:
   When none of the three tier thresholds are configured, behavior is unchanged:
   ``input_limit = min(window_limit, AGENT_CONTEXT_INPUT_TOKENS)`` acts as an
   inclusive ceiling (trim when ``tokens > input_limit``; never block).
"""

from __future__ import annotations

import json
import logging
import os
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from yishu.observability import log_event

_SYSTEM_ROLES = {"system", "developer"}

ENV_INPUT_TOKENS = "AGENT_CONTEXT_INPUT_TOKENS"
ENV_WARNING_TOKENS = "AGENT_CONTEXT_WARNING_TOKENS"
ENV_ERROR_TOKENS = "AGENT_CONTEXT_ERROR_TOKENS"
ENV_BLOCKING_TOKENS = "AGENT_CONTEXT_BLOCKING_TOKENS"


class ContextBudgetBlockedError(RuntimeError):
    """Outbound chat input still reaches the blocking threshold after compaction."""

    def __init__(
        self,
        *,
        model: str,
        input_tokens_before: int,
        input_tokens: int,
        blocking_tokens: int,
        omitted_messages: int,
        warning_tokens: int | None = None,
        error_tokens: int | None = None,
        input_limit: int | None = None,
        output_reserve: int | None = None,
    ) -> None:
        self.model = model
        self.input_tokens_before = input_tokens_before
        self.input_tokens = input_tokens
        self.blocking_tokens = blocking_tokens
        self.omitted_messages = omitted_messages
        self.warning_tokens = warning_tokens
        self.error_tokens = error_tokens
        self.input_limit = input_limit
        self.output_reserve = output_reserve
        super().__init__(
            f"context_budget_blocked: input_tokens={input_tokens} >= blocking_tokens={blocking_tokens} "
            f"(before={input_tokens_before}, omitted={omitted_messages}, model={model})"
        )


@dataclass(frozen=True)
class ContextBudgetThresholds:
    """Resolved outbound token budget configuration."""

    warning: int | None = None
    error: int | None = None
    blocking: int | None = None
    window_limit: int | None = None
    input_limit: int | None = None
    tiered: bool = False

    @property
    def effective_blocking(self) -> int | None:
        if self.blocking is None:
            return None
        if self.window_limit is not None:
            return min(self.blocking, self.window_limit + 1)
        return self.blocking

    @property
    def trim_ceiling(self) -> int | None:
        """Inclusive token target for whole-turn compaction; None disables trimming."""
        if not self.tiered:
            return self.input_limit
        candidates: list[int] = []
        if self.error is not None:
            candidates.append(self.error - 1)
        elif self.blocking is not None:
            candidates.append(self.blocking - 1)
        if self.window_limit is not None:
            candidates.append(self.window_limit)
        return min(candidates) if candidates else None


def _parse_positive_int_env(name: str) -> tuple[int | None, bool, bool]:
    """Parse an optional positive-int env var -> ``(value, invalid, provided)``."""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return None, False, False
    try:
        value = int(raw.strip())
        if value <= 0:
            raise ValueError
    except ValueError:
        return None, True, True
    return value, False, True


def _resolve_tier_value(explicit: int | None, env_name: str) -> tuple[int | None, bool, bool]:
    """Resolve one tier threshold from explicit kwarg or env var."""
    if explicit is not None:
        if isinstance(explicit, bool) or not isinstance(explicit, int) or explicit <= 0:
            return None, True, True
        return explicit, False, True
    return _parse_positive_int_env(env_name)


def resolve_budget_thresholds(
    *,
    input_limit: int | None = None,
    warning_tokens: int | None = None,
    error_tokens: int | None = None,
    blocking_tokens: int | None = None,
) -> ContextBudgetThresholds:
    """Resolve three-tier thresholds alongside legacy ``AGENT_CONTEXT_INPUT_TOKENS`` and model window."""
    window_limit = max(0, input_limit) if input_limit is not None else None
    legacy_cap, legacy_invalid, _ = _parse_positive_int_env(ENV_INPUT_TOKENS)
    if legacy_invalid:
        log_event(
            "model_context_budget_invalid",
            level=logging.WARNING,
            field=ENV_INPUT_TOKENS,
            reason="non_positive_int",
        )

    base_input_limit = (
        legacy_cap
        if window_limit is None
        else (min(legacy_cap, window_limit) if legacy_cap is not None else window_limit)
    )

    warning, warn_invalid, warn_provided = _resolve_tier_value(warning_tokens, ENV_WARNING_TOKENS)
    error, err_invalid, err_provided = _resolve_tier_value(error_tokens, ENV_ERROR_TOKENS)
    blocking, block_invalid, block_provided = _resolve_tier_value(blocking_tokens, ENV_BLOCKING_TOKENS)

    if not (warn_provided or err_provided or block_provided):
        return ContextBudgetThresholds(
            window_limit=window_limit,
            input_limit=base_input_limit,
            tiered=False,
        )

    if warn_invalid or err_invalid or block_invalid:
        invalid_fields = [
            name
            for name, bad in (
                (ENV_WARNING_TOKENS, warn_invalid),
                (ENV_ERROR_TOKENS, err_invalid),
                (ENV_BLOCKING_TOKENS, block_invalid),
            )
            if bad
        ]
        log_event(
            "model_context_budget_invalid",
            level=logging.WARNING,
            field=",".join(invalid_fields),
            reason="invalid_threshold_value",
        )
        return ContextBudgetThresholds(
            window_limit=window_limit,
            input_limit=base_input_limit,
            tiered=False,
        )

    # Explicit AGENT_CONTEXT_ERROR_TOKENS overrides AGENT_CONTEXT_INPUT_TOKENS;
    # otherwise a valid legacy cap supplies the error tier when other tiers are configured.
    effective_error = error if error is not None else legacy_cap

    ordered_pairs = (
        (warning, effective_error),
        (effective_error, blocking),
        (warning, blocking),
    )
    if any(low is not None and high is not None and not (low < high) for low, high in ordered_pairs):
        log_event(
            "model_context_budget_invalid",
            level=logging.WARNING,
            reason="unordered_thresholds",
            warning_tokens=warning,
            error_tokens=effective_error,
            blocking_tokens=blocking,
        )
        return ContextBudgetThresholds(
            window_limit=window_limit,
            input_limit=base_input_limit,
            tiered=False,
        )

    reported_limit: int | None
    if window_limit is not None and effective_error is not None:
        reported_limit = min(window_limit, effective_error)
    elif window_limit is not None:
        reported_limit = window_limit
    else:
        reported_limit = effective_error

    return ContextBudgetThresholds(
        warning=warning,
        error=effective_error,
        blocking=blocking,
        window_limit=window_limit,
        input_limit=reported_limit,
        tiered=True,
    )


def _classify_tier(token_count: int, thresholds: ContextBudgetThresholds) -> str:
    if not thresholds.tiered:
        if thresholds.input_limit is not None and token_count > thresholds.input_limit:
            return "error"
        return "normal"
    effective_blocking = thresholds.effective_blocking
    if effective_blocking is not None and token_count >= effective_blocking:
        return "blocking"
    if (thresholds.error is not None and token_count >= thresholds.error) or (
        thresholds.window_limit is not None and token_count > thresholds.window_limit
    ):
        return "error"
    if thresholds.warning is not None and token_count >= thresholds.warning:
        return "warning"
    return "normal"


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
    warning_tokens: int | None = None,
    error_tokens: int | None = None,
    blocking_tokens: int | None = None,
) -> list[dict[str, Any]]:
    """Evaluate three-tier thresholds, trim older whole turns on error, and guard blocking."""
    thresholds = resolve_budget_thresholds(
        input_limit=input_limit,
        warning_tokens=warning_tokens,
        error_tokens=error_tokens,
        blocking_tokens=blocking_tokens,
    )

    sizes = [_estimate(message) + 3 for message in messages]
    sections = [_message_section(message) for message in messages]
    tokens = Counter[str]()
    for section, size in zip(sections, sizes, strict=True):
        tokens[section] += size
    tool_tokens = _estimate(tools) if tools else 0
    input_tokens = sum(sizes) + tool_tokens + 3
    before = input_tokens
    tier_before = _classify_tier(before, thresholds)
    omitted = 0
    skip_boundaries = frozenset(non_boundary_indices or ())
    trim_ceiling = thresholds.trim_ceiling

    if trim_ceiling is not None and input_tokens > trim_ceiling:
        candidate_tokens = Counter(tokens)
        candidate_input = input_tokens
        candidate_omitted = 0
        start = 0
        for boundary, message in enumerate(messages):
            if message.get("role") != "user" or boundary == start or boundary in skip_boundaries:
                continue
            for index in range(start, boundary):
                if sections[index] != "system":
                    candidate_tokens[sections[index]] -= sizes[index]
                    candidate_input -= sizes[index]
                    candidate_omitted += 1
            start = boundary
            # Use a whole system message as the upper estimate for the notice.
            notice_tokens = _estimate({"role": "developer", "content": _notice(candidate_omitted)}) + 3
            if candidate_omitted and candidate_input + notice_tokens <= trim_ceiling:
                break
        if candidate_omitted:
            candidate_messages = _add_notice(
                [message for index, message in enumerate(messages[:start]) if sections[index] == "system"]
                + messages[start:],
                candidate_omitted,
            )
            system_tokens = sum(
                _estimate(message) + 3 for message in candidate_messages if _message_section(message) == "system"
            )
            candidate_input += system_tokens - candidate_tokens["system"]
            candidate_tokens["system"] = system_tokens
            # In three-tier mode, only apply compaction if it reduces size (or satisfies
            # the ceiling), so adding the omission notice cannot push a non-blocking
            # payload across blocking. Legacy C-06 paths keep unconditional trimming.
            if not thresholds.tiered or candidate_input < before or candidate_input <= trim_ceiling:
                messages = candidate_messages
                tokens = candidate_tokens
                input_tokens = candidate_input
                omitted = candidate_omitted

    tier_after = _classify_tier(input_tokens, thresholds)
    effective_blocking = thresholds.effective_blocking
    blocked = effective_blocking is not None and input_tokens >= effective_blocking
    over_budget = blocked or (trim_ceiling is not None and input_tokens > trim_ceiling)

    if blocked:
        level = logging.ERROR
    elif tier_before != "normal" or tier_after != "normal" or over_budget:
        level = logging.WARNING
    else:
        level = logging.INFO

    log_event(
        "model_context_budget",
        level=level,
        model=model,
        input_limit=thresholds.input_limit,
        output_reserve=output_reserve,
        warning_tokens=thresholds.warning,
        error_tokens=thresholds.error,
        blocking_tokens=effective_blocking,
        budget_tier_before=tier_before,
        budget_tier=tier_after,
        input_tokens_before=before,
        input_tokens=input_tokens,
        system_tokens=tokens["system"],
        tool_schema_tokens=tool_tokens,
        history_tokens=tokens["history"],
        tool_result_tokens=tokens["tool_result"],
        omitted_messages=omitted,
        over_budget=over_budget,
        blocked=blocked,
    )

    if blocked and effective_blocking is not None:
        raise ContextBudgetBlockedError(
            model=model,
            input_tokens_before=before,
            input_tokens=input_tokens,
            blocking_tokens=effective_blocking,
            omitted_messages=omitted,
            warning_tokens=thresholds.warning,
            error_tokens=thresholds.error,
            input_limit=thresholds.input_limit,
            output_reserve=output_reserve,
        )
    return messages


__all__ = [
    "ENV_BLOCKING_TOKENS",
    "ENV_ERROR_TOKENS",
    "ENV_INPUT_TOKENS",
    "ENV_WARNING_TOKENS",
    "ContextBudgetBlockedError",
    "ContextBudgetThresholds",
    "fit_chat_context",
    "resolve_budget_thresholds",
]
