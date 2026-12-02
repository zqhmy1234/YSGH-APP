"""L2 `FileIntakePort` 契约不变量（A1 收编 · 2026-11-28）

收件面被拆成「L3 端点（HTTP + 纯校验）→ L2 端口 → L0 适配器」后，本文件把三件
容易在后续演进中静默漂移的事变成机器可查：

  1. **来源白名单单一来源**：契约常量 `INTAKE_SOURCES` 必须覆盖照片链路的
     `PHOTO_SOURCES` 并额外含服务间镜像用的 `agent` —— 两条上传链路改一处漏一处
     曾让 meta 校验口径分叉。
  2. **回执形状**：`IntakeReceipt` 必须不可变（frozen dataclass），且不泄漏
     ORM/Session 类型；`FileIntakePort` 是 runtime_checkable 的 Protocol。
  3. **对象键清洗**：客户端文件名里的路径穿越片段不可能进对象键
     （键构造在 `app.infra.file_intake.object_key`，纯函数，无外部依赖）。

本文件**零外部依赖**（不连库/不连存储），可在裸环境跑。
"""
from __future__ import annotations

import dataclasses

import pytest

pytest.importorskip("fastapi")  # 适配器模块经 FastAPI Depends 暴露 provider

from app.infra.file_intake import DbFileIntakeAdapter, object_key  # noqa: E402
from app.ports.file_intake import (  # noqa: E402
    INTAKE_SOURCES,
    FileIntakePort,
    IntakeReceipt,
)
from app.services.upload_meta import PHOTO_SOURCES  # noqa: E402


def test_intake_sources_covers_photo_sources_and_agent() -> None:
    """契约白名单必须 ⊇ 照片链路白名单，且含服务间镜像写入用的 agent。"""
    assert set(PHOTO_SOURCES) <= set(INTAKE_SOURCES), (
        f"照片链路来源 {sorted(PHOTO_SOURCES)} 未被契约白名单 {sorted(INTAKE_SOURCES)} 覆盖"
    )
    assert "agent" in INTAKE_SOURCES
    assert len(INTAKE_SOURCES) == len(set(INTAKE_SOURCES)), "白名单不得有重复项"


def test_receipt_is_frozen_and_has_no_orm_types() -> None:
    """回执不可变；字段类型不得出现 sqlalchemy / ORM 行类型。"""
    assert dataclasses.is_dataclass(IntakeReceipt)
    assert IntakeReceipt.__dataclass_params__.frozen is True  # type: ignore[attr-defined]
    names = {f.name for f in dataclasses.fields(IntakeReceipt)}
    assert {"content_id", "cos_key", "idempotent", "enqueue_failed"} <= names
    for f in dataclasses.fields(IntakeReceipt):
        ann = str(f.type)
        assert "sqlalchemy" not in ann and "Session" not in ann, (f.name, ann)


def test_port_protocol_is_runtime_checkable_and_adapter_conforms() -> None:
    """适配器必须满足端口协议（runtime_checkable），且暴露 DI provider。"""
    from app.infra.file_intake import get_file_intake_port

    assert callable(get_file_intake_port)
    # 用 object.__new__ 绕过构造函数（构造只需 Session/storage，契约形状检查不需要）
    adapter = object.__new__(DbFileIntakeAdapter)
    assert isinstance(adapter, FileIntakePort)
    assert callable(adapter.store_and_enqueue)


@pytest.mark.parametrize(
    "evil_name",
    [
        "../../etc/passwd.pdf",
        "..\\..\\windows\\system32\\x.pdf",
        "/etc/passwd.pdf",
        "a/../../b/secret.pdf",
        "体检报告.PDF",
        "无扩展名",
        "",
    ],
)
def test_object_key_never_carries_traversal_or_separators(evil_name: str) -> None:
    """键形如 `files/{uid}/{uuid}.{alnum ext}`：不含 `/`、`\\`、`..` 片段。"""
    uid = "U1"
    key = object_key(uid, evil_name, "pdf")
    prefix, _, tail = key.rpartition("/")
    assert prefix == f"files/{uid}"
    ext = tail.split(".", 1)[1]
    assert ext.isalnum() and len(ext) <= 16, key
    assert "/" not in tail and "\\" not in tail and ".." not in tail
    assert key.startswith(f"files/{uid}/")


def test_object_key_ext_is_bounded_for_overlong_names() -> None:
    """超长/奇怪扩展名不得撑大对象键（截断到 16 个 alnum 字符）。"""
    key = object_key("U1", "a" * 500 + ".pdf", "pdf")
    assert key.endswith(".pdf")
    assert len(key) == len("files/U1/") + 32 + len(".pdf")
