"""兼容别名（A1 收编）：实现已搬至 `app.ports.text_extract`。

本模块以 sys.modules 别名指向 L2 实现（而非简单 re-export），保证既有测试对
本模块全局符号的 monkeypatch（如 `fe.extract_text`）仍作用于同一份实现。
新增代码请直接使用 L2 模块。
"""
from __future__ import annotations

import sys

from app.ports import text_extract as _impl

sys.modules[__name__] = _impl
