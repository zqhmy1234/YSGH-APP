"""可撤销窗口：一个东西删了还能不能找回，由这里决定，不靠话术约定。

为什么单独一个模块
------------------
历史缺陷（台账 D-018）：同一个会话里，模型先说过"这是软删，以后还能找回来"，
六轮之后又说"这次删除是永久的，找不回来"。根因不是模型记性差，而是**两个对象
本来就不一样**——记忆是软删、收藏是硬删——但接口只回了 `soft=true` 这种开发字段，
模型没有可读的依据，只能自己编。

现在两个删除接口都回同一组字段：

    undoable: bool        能不能找回（唯一的判定依据）
    restore_days: int     可找回的窗口天数；`0` 表示不可找回
    restore_until: date   截止日期（按这个说"到哪天之前"）

模型只读这三个字段说话，不再靠猜。

关于 30 天
----------
产品口径是「删除一律软删，30 天内可找回」。目前**没有**物理清理任务，
行实际一直保留——所以 30 天是**保守承诺**：按它说的话永远成立，
不会出现"跟用户说能找回、其实已经清掉了"。
"""
from __future__ import annotations

from datetime import date, timedelta

# 记忆条目软删后的可恢复天数（产品拍板值，勿随意改）
ENTRY_RESTORE_DAYS = 30


def entry_restore_until(deleted_on: date) -> date:
    """软删当天的可恢复到哪一天。"""
    return deleted_on + timedelta(days=ENTRY_RESTORE_DAYS)


def entry_undo_payload(deleted_on: date | None = None) -> dict:
    """给删除接口用的统一字段组。"""
    if deleted_on is None:
        return {"undoable": True, "restore_days": ENTRY_RESTORE_DAYS, "restore_until": None}
    return {
        "undoable": True,
        "restore_days": ENTRY_RESTORE_DAYS,
        "restore_until": entry_restore_until(deleted_on).isoformat(),
    }


# 硬删对象（目前只有「收藏」）：不可找回，字段照样要给，形状一致才不会被猜
PERMANENT_UNDO_PAYLOAD = {"undoable": False, "restore_days": 0, "restore_until": None}
