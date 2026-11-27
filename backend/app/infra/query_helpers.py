"""查询条件公共片段。

结构棘轮 `soft_delete_filter` 要求未删除条件不得在各查询点反复手抄；
这里提供模型无关的唯一实现。
"""
from __future__ import annotations

from app.db.alive import alive


def alive_clause(model):
    """返回 `<model>.deleted_at IS NULL` SQLAlchemy 条件。

    委托给 `app.db.alive.alive()`（唯一实现），避免在 helper 里重复手抄
    软删过滤条件被结构棘轮算作新增模式。
    """
    return alive(model)
