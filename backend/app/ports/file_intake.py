"""L2 契约：多类型文件收件（A1 · 2026-11-28）。

端点只做 HTTP 语义与纯校验；原件落存储、Content 写库、管线入队、记忆双写
统一由 `app.infra.file_intake.DbFileIntakeAdapter` 实现（复用既有 services），
本模块只定义契约与不可变回执。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

# 收件来源白名单（L2 契约常量，端点据此回 422）：照片链路
# `app.services.upload_meta.PHOTO_SOURCES` 是本元组的子集，多的 "agent" 供服务间
# 镜像写入使用。测试 `tests/test_intake_port_contract.py` 守住两者的包含关系，
# 防止两条链路各自漂移。
INTAKE_SOURCES: tuple[str, ...] = ("app", "windows", "wechat", "import", "agent")


@dataclass(frozen=True)
class IntakeReceipt:
    """一次收件的不可变回执（不含 ORM / 存储实现细节）。"""

    content_id: str
    cos_key: str
    status: str = "processing"
    file_name: str = ""
    file_kind: str = ""
    mime: str = ""
    text: str = ""
    size_bytes: int = 0
    taken_at: datetime | None = None
    remark: str | None = None
    extra: dict[str, Any] | None = None
    source: str = "app"
    client_generated_id: str | None = None
    created_at: datetime | None = None
    idempotent: bool = False
    memory_reason: str = ""
    enqueue_failed: bool = False


@runtime_checkable
class FileIntakePort(Protocol):
    """文件收件端口：一次调用完成存储/入库/入队/记忆双写。"""

    def store_and_enqueue(
        self,
        user_id: str,
        data: bytes,
        filename: str,
        kind: str,
        mime: str,
        text: str,
        meta: dict[str, Any],
    ) -> IntakeReceipt:
        """收件并返回内容 id；幂等键命中时返回既有记录（idempotent=True）。

        `meta` 的键（实现侧按此读取，缺省均有默认值）：

        * ``remark``：备注（建议带人物/时间/情绪，供无正文类型入检索），截断 2000
        * ``source``：来源，取值须在 :data:`INTAKE_SOURCES`；端点已校验
        * ``taken_at``：拍摄/记录时间，``datetime``（推荐）或 ISO8601 串
        * ``extra``：自由扩展字段（dict）
        * ``client_generated_id``：幂等键，同用户同键视为同一次收件

        `kind` / `mime` / `text` 由调用方按纯校验结果传入（魔数与上限判定不在本端口内），
        本方法只负责持久化编排，不修改它们。
        """


__all__ = ["FileIntakePort", "INTAKE_SOURCES", "IntakeReceipt"]
