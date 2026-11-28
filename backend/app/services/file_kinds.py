"""兼容 shim：文件类型魔数识别已迁至 L2 `app.ports.file_kinds`（A1 · 2026-11-28）。

保留本模块只为兼容既有测试/调用点；唯一实现在 L2，禁止在本文件复制逻辑。
新代码请直接 import `app.ports.file_kinds`。
"""
from __future__ import annotations

from app.ports.file_kinds import *  # noqa: F401,F403 —— 兼容 re-export，__all__ 在 L2 定义
