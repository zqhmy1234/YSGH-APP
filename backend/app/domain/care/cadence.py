"""第 6 项「发不发」规则收敛（纯函数，零 DB / 零 IO，全确定性、零 LLM）。

设计稿 §六逐条落地：静默时段 / 每日上限 / 近 3 天递减 / 兜底冷却 / 危机旁路。
防误报不在这里重复——已在 T02 `should_record` 记录入口挡过。

参数全部由调用方传入（Dispatcher 负责从 DB 汇总），本模块不读时钟、不读配置，
因此每条规则都能被单测钉死。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

# 产品口径：固定 +08:00，不读容器 TZ（与 notify.REVIEW_TZ 同口径）。
LOCAL_TZ = timezone(timedelta(hours=8), name="Asia/Shanghai")
QUIET_START_HOUR = 22
QUIET_END_HOUR = 8
DAILY_CAP = 1
FALLBACK_FAILED_THRESHOLD = 2
FALLBACK_COOLDOWN_DAYS = 3
CRISIS_BYPASS_LEVELS = frozenset({"t2", "t3"})
CASUAL_LEVELS = frozenset({"t1", "none"})

Action = Literal["send", "skip", "bypass_crisis", "fallback"]


@dataclass(frozen=True)
class CareHistory:
    """该用户近 3 天的终态汇总（Dispatcher 从 care_signals 算好后传入）。"""

    sent_today: int = 0
    sent_last_3d: int = 0
    failed_last_3d: int = 0


@dataclass(frozen=True)
class Decision:
    """一条确定的派发决策。

    `action`:
      · send           —— 走正规聊天链路，1 次 LLM；
      · bypass_crisis  —— t2/t3 固定话术，0 次 LLM；
      · fallback       —— 连续失败后的固定陪伴话术，0 次 LLM；
      · skip           —— 不发，写 SKIPPED + reason。
    """

    action: Action
    reason: str
    cadence_tier: str | None = None
    crisis_level: str | None = None
    signal_ids: tuple[str, ...] = ()


def _ids(signals: list[Any]) -> tuple[str, ...]:
    return tuple(str(getattr(item, "id", "")) for item in signals if getattr(item, "id", None))


def _is_quiet(local_now: datetime) -> bool:
    """固定 +08:00 的 22:00–08:00 静默（边界含 22，不含 8）。"""
    hour = local_now.astimezone(LOCAL_TZ).hour
    return hour >= QUIET_START_HOUR or hour < QUIET_END_HOUR


def decide_dispatch(
    signals: list[Any],
    *,
    local_now: datetime,
    sent_last_3d: CareHistory,
    last_care_at: datetime | None,
) -> Decision:
    """按 §六规则决定这一批信号发不发、用哪个措辞档。

    Args:
        signals: 同一用户待处理的 CareSignal（至少一条，含 crisis_level / id）。
        local_now: tz-aware 当前时刻；静默时段按 +08:00 换算。
        sent_last_3d: 近 3 天终态汇总（含今日 SENT 数）。
        last_care_at: 上一次兜底话术发送时间（care_fallback_cooldown.last_fallback_at）。

    Returns:
        Decision。无信号 → skip("no_signal")。
    """
    # tz-naive 时间在 +08 换算时会按宿主 TZ 猜，静默时段就会随部署机漂移——拒绝。
    if local_now.tzinfo is None or local_now.utcoffset() is None:
        raise ValueError("local_now 必须 tz-aware")
    if last_care_at is not None and (
        last_care_at.tzinfo is None or last_care_at.utcoffset() is None
    ):
        raise ValueError("last_care_at 必须 tz-aware")

    ids = _ids(signals)
    if not signals:
        return Decision(action="skip", reason="no_signal", signal_ids=ids)

    # 危机旁路最高优先级：t2/t3 固定话术 + 热线，0 LLM；不受递减/静默影响。
    crisis_levels = [
        str(getattr(item, "crisis_level", "none") or "none") for item in signals
    ]
    bypass = next((level for level in crisis_levels if level in CRISIS_BYPASS_LEVELS), None)
    if bypass is not None:
        return Decision(
            action="bypass_crisis",
            reason=f"crisis_bypass:{bypass}",
            crisis_level=bypass,
            signal_ids=ids,
        )

    # 静默 +08:00 22:00–08:00：不发，之后 job 会再扫（信号仍是 NEW）。
    if _is_quiet(local_now):
        return Decision(action="skip", reason="quiet_hours", signal_ids=ids)

    # 每天最多 1 条：当天已有 SENT 就不发。
    if sent_last_3d.sent_today >= DAILY_CAP:
        return Decision(action="skip", reason="daily_cap", signal_ids=ids)

    # 兜底：近 3 天 FAILED≥2 且用户级冷却 ≥3 天 → 固定陪伴话术一条。
    cooled_down = last_care_at is None or (
        local_now - last_care_at.astimezone(LOCAL_TZ)
    ) >= timedelta(days=FALLBACK_COOLDOWN_DAYS)
    if sent_last_3d.failed_last_3d >= FALLBACK_FAILED_THRESHOLD and cooled_down:
        return Decision(
            action="fallback",
            reason=f"fallback:failed={sent_last_3d.failed_last_3d}",
            cadence_tier="companion",
            signal_ids=ids,
        )

    # 递减：近 3 天 SENT 0 → normal / 1 → light / ≥2 → companion。
    sent = sent_last_3d.sent_last_3d
    tier = "normal" if sent == 0 else ("light" if sent == 1 else "companion")
    return Decision(
        action="send",
        reason=f"cadence:{tier}:sent_3d={sent}",
        cadence_tier=tier,
        signal_ids=ids,
    )


__all__ = ["CareHistory", "Decision", "decide_dispatch"]
