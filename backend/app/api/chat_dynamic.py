"""Chat dynamic prompt payload builders (2026-11-28).

Why a separate module: ``chat.py`` is already at the filesize ratchet, and these
two builders are pure projections. They contain no route state and no LLM logic.

Privacy boundaries:
  · environment only carries date/timezone (facts), never user id / device id;
  · memory snapshot only carries the agent-facing narrative text + valid_from,
    never entry_id / user_id / vaulted asset ids.
"""
from __future__ import annotations

from typing import Any

from app.core.timeutil import app_local_tz_name, local_now
from app.ports.memory import MemorySnapshot

MAX_RECENT_MEMORIES = 5
MAX_MEMORY_TEXT_CHARS = 200


def environment_payload() -> dict[str, Any]:
    """本轮环境事实：应用本地日期 + 时区（不猜平台/能力）。"""
    now = local_now()
    return {
        "local_date": now.date().isoformat(),
        "timezone": app_local_tz_name(),
    }


def memory_snapshot_payload(snapshot: MemorySnapshot | None) -> dict[str, Any] | None:
    """把 canonical MemorySnapshot 投影成 prompt 可见的最小形状。

    ``status`` / ``note`` 原样保留（三态与 read model 同源）；``recent`` 只取
    narrative 最近 5 条，按 valid_from + 原句。digest 不在这里重复注入——它
    已由 persona.profile_digest 走 consent gate 单独注入。
    """
    if snapshot is None:
        return None
    recent: list[dict[str, str]] = []
    for episode in snapshot.narrative[:MAX_RECENT_MEMORIES]:
        text = str(episode.text or "").strip()
        if not text:
            continue
        recent.append(
            {
                "text": text[:MAX_MEMORY_TEXT_CHARS],
                "valid_from": str(episode.valid_from or "").strip()[:32],
            }
        )
    return {
        "status": str(snapshot.status),
        "note": str(snapshot.note or "").strip()[:64],
        "recent": recent,
    }


__all__ = ["environment_payload", "memory_snapshot_payload"]
