"""T4 五个 skill + SkillsMiddleware 挂载 —— 测试先行（2026-11-27）

承诺：启动时只注入 name/description（渐进披露），模型按需 read_skill 读正文；
skill 不进 _TOOL_LIST、不计入工具数 parity、不改 sp。
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
SKILLS_DIR = REPO / "agent" / "src" / "skills"
AGENT_PY = REPO / "agent" / "src" / "agents" / "agent.py"
EXPECTED = (
    "record-memory",
    "revise-memory",
    "record-person",
    "manage-collection",
    "review-memory",
)


@pytest.mark.parametrize("name", EXPECTED)
def test_skill_file_has_frontmatter_and_real_instructions(name: str) -> None:
    path = SKILLS_DIR / name / "SKILL.md"
    assert path.exists(), f"缺 skill: {name}"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n"), f"{name} 缺 YAML frontmatter"
    front, body = text[4:].split("\n---\n", 1)
    assert f"name: {name}" in front
    assert "description:" in front
    assert len(body.strip()) > 200, f"{name} 正文过短，不像可执行指令"


def test_catalog_lists_names_and_descriptions_only() -> None:
    from agents.skills import skill_catalog

    catalog = skill_catalog()
    for name in EXPECTED:
        assert name in catalog
    # 渐进披露：目录里不能出现整篇正文
    assert "回执格式固定" not in catalog or len(catalog) < 2000


def test_read_skill_is_whitelisted_and_path_safe() -> None:
    from agents.skills import read_skill_body

    body = read_skill_body("record-person")
    assert "复述" in body and "点头" in body
    for bad in ("../../etc/passwd", "__init__", "no-such-skill", ""):
        with pytest.raises(ValueError):
            read_skill_body(bad)


def test_skills_middleware_mounted_but_tools_not_in_parity() -> None:
    tree = ast.parse(AGENT_PY.read_text(encoding="utf-8"))
    tool_list = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_TOOL_LIST")
    tool_src = ast.unparse(tool_list)
    for name in ("read_skill", "inject_skills"):
        assert name not in tool_src, f"{name} 不应进 _TOOL_LIST（不计入 parity）"

    source = AGENT_PY.read_text(encoding="utf-8")
    assert "inject_skills" in source
    assert "middleware=[handle_tool_errors, inject_turn_context, inject_skills]" in source
    cfg = json.loads((REPO / "agent" / "config" / "agent_llm_config.json").read_text(encoding="utf-8"))
    assert len(cfg["tools"]) == 16  # skill 不改变工具数（C2 导出纳入后 15→16）
