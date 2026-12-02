"""灰度分流（任务书 03 · H-10）。

为什么
------
改 prompt、改终止规则、换模型，现在都是**全量生效**。一旦那句改动让"像客服"
回来，只能等用户投诉。金丝雀的意义不是流程好看，是**能 5 分钟退回**。

做法
----
按 `user_id` 做**确定性分桶**（同一用户永远落在同一组，不会一会儿 A 一会儿 B）：
`bucket = sha1(user_id) % 100`，`bucket < pct` → B 组（新行为），其余 A 组。

灰度期间 B 组**真正生效**、A 组只观测（shadow），这样能对比"拦了多少次、
拦错了几次"，而不是拿两组不同的人盲比。

回滚
----
把 `AGENT_ROLLOUT_PCT` 调回 0 就全量回 A 组，**不需要改代码、不需要重启**之外的任何操作。
"""

from __future__ import annotations

import hashlib
import os


def _pct() -> int:
    try:
        return max(0, min(100, int(os.getenv("AGENT_ROLLOUT_PCT", "100"))))
    except (TypeError, ValueError):
        return 100


def bucket_of(user_id: str) -> int:
    """确定性分桶 0–99。空 user_id 归 0（落到 B 组，便于本地联调）。"""
    if not user_id:
        return 0
    h = hashlib.sha1(user_id.encode("utf-8", "ignore"), usedforsecurity=False).hexdigest()
    return int(h[:8], 16) % 100


def variant_for(user_id: str) -> str:
    """返回 "B"（新行为）或 "A"（只观测）。"""
    return "B" if bucket_of(user_id) < _pct() else "A"


def rollout_pct() -> int:
    return _pct()
