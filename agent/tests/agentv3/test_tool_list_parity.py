"""工具清单单一真源门禁：_TOOL_LIST() 与 config.tools 必须逐项同序。

历史教训：曾把工具数硬编码为 13，而运行时真实列表是 12，启动日志误导运维排查。
这里同时锁长度、集合与**顺序**——只比集合会漏掉配置换序导致的展示漂移。
"""

from __future__ import annotations

import json
from pathlib import Path

from agents.agent import _TOOL_LIST

CONFIG = Path(__file__).resolve().parents[2] / "config" / "agent_llm_config.json"
# D1 find_file 纳入后 14 → 15；2026-11-28 C2 导出工具重新纳入后 15 → 16
# 2026-12-01 #50 search_favorites / #20 list_recent_events 纳入后 16 → 18
# （插在 find_file 之后、person 两工具之前，末尾两项断言不变）
EXPECTED_COUNT = 18
NEW_TOOLS = ("list_persons", "record_person")


def _configured_tools() -> list[str]:
    return list(json.loads(CONFIG.read_text(encoding="utf-8")).get("tools") or [])


def test_runtime_and_config_tool_lists_match_exactly():
    runtime = [getattr(item, "name", "") for item in _TOOL_LIST()]
    configured = _configured_tools()
    assert len(runtime) == EXPECTED_COUNT
    assert len(configured) == EXPECTED_COUNT
    assert runtime == configured, f"工具名或顺序漂移：runtime={runtime} config={configured}"


def test_person_tools_registered_once_in_both_lists():
    runtime = [getattr(item, "name", "") for item in _TOOL_LIST()]
    configured = _configured_tools()
    for name in NEW_TOOLS:
        assert runtime.count(name) == 1, f"{name} 在运行时清单重复或缺失"
        assert configured.count(name) == 1, f"{name} 在配置清单重复或缺失"


def test_new_tools_are_last_and_in_registration_order():
    """第25项两工具追加在末尾，顺序与 _TOOL_LIST 中的注册顺序一致。"""
    assert _configured_tools()[-2:] == list(NEW_TOOLS)
    assert [getattr(item, "name", "") for item in _TOOL_LIST()][-2:] == list(NEW_TOOLS)
