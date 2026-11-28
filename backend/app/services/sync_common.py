"""B4 同步公共工具（审查 P1-09 收敛：sync/reconcile 共用，消除复制粘贴漂移）

原 _parse_ts 在 sync.py 与 reconcile.py 各存一份、TOMBSTONE_FIELD 各定义一次
（注释互相提示"保持一致"）——改一处漏一处。现统一到本模块。
"""
from __future__ import annotations

from datetime import datetime

from app.ports.text_extract import parse_ts as parse_ts  # A1 收编：显式 re-export（实现已在 L2）

# 软删除墓碑字段名（B4-2：entity 级墓碑）
TOMBSTONE_FIELD = "*"


def lww_wins(server_ts: datetime, client_ts: datetime) -> bool:
    """LWW 判定：client 是否更新（防御 TypeError 不 500）"""
    try:
        return client_ts > server_ts
    except TypeError:
        return True
