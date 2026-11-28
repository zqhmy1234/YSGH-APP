"""file_kind 处理器分发表（D1）——与 content_type 注册表**物理隔离**。

为什么不复用 pipeline.CONTENT_HANDLERS：
  · 现有 key 是 text/voice/photo；file_kinds 产出 pdf/office/image/...
  · 复用会让 file_kind="text" 命中现有 _process_text（跳过文件正文），
    file_kind="image" 与 photo 语义分裂 ⇒ 静默不抽正文、不入检索
  · 因此独立 dict + 前缀 key（file_kind:pdf），加新类型不改主链路

解析仍由 pipeline._resolve_file_kind_handler 用 **pipeline 模块自己的 globals()**
完成（本模块的 resolve 仅用于纯环境单测与语义说明）：handler 必须 import
进 pipeline.py 顶层，否则 globals().get 返回 None，静默不执行。
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from app.services.file_kinds import ALL_KINDS

FILE_KIND_PREFIX = "file_kind:"

# key → handler.__name__；存字符串而非函数对象，与 CONTENT_HANDLERS 同语义
FILE_KIND_HANDLERS: dict[str, str] = {}


def file_kind_key(kind: str) -> str:
    """带前缀的分发 key（隔离 content_type 命名空间）。"""
    return f"{FILE_KIND_PREFIX}{kind}"


def register_file_kind_handler(kind: str, handler: Callable[..., Any]) -> None:
    """注册某 file_kind 的处理器（幂等覆盖；未知类型直接抛错，不静默吞）。"""
    if kind not in ALL_KINDS:
        raise ValueError(f"未知文件类型 {kind!r}（可选 {ALL_KINDS}）")
    # 支持函数与「带 __name__ 的处理器实例」；无 __name__ 时退回类名。
    name = getattr(handler, "__name__", None) or type(handler).__name__
    FILE_KIND_HANDLERS[file_kind_key(kind)] = name


def resolve_file_kind_handler(
    kind: str | None, namespace: Mapping[str, Any]
) -> Callable[..., Any] | None:
    """按 kind 在给定命名空间解析处理器；未注册或未 import 返回 None。

    `namespace` 由调用方传 pipeline.globals()——解析发生在**处理器定义所在的
    模块**，这是 monkeypatch 能生效的前提（同 CONTENT_HANDLERS 的既有语义）。
    """
    if not kind:
        return None
    name = FILE_KIND_HANDLERS.get(file_kind_key(kind))
    if not name:
        return None
    target = namespace.get(name)
    return target if callable(target) else None
