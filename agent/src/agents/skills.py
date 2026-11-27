"""渐进披露的 skill 加载中间件（T4 · 2026-11-27）。

本仓 LangChain 1.0.3 的 `langchain.agents.middleware` **没有** SkillsMiddleware /
FilesystemMiddleware（设计稿按更新版本写的）。这里用现成的 `@dynamic_prompt`
中间件 + 一个白名单 `read_skill` 工具实现同样的渐进披露语义：
  · 启动时只把 5 个 skill 的 name/description 注入 system prompt
  · 模型按需调 read_skill(name) 读正文，不把 5 篇正文一次性塞进上下文
  · read_skill 只经 create_agent 的 tools 参数挂入，**不进 _TOOL_LIST**、不计入
    工具数 parity、不改 sp 配置文件

路径安全：只认固定白名单 name，不接受路径/扩展名/相对跳转；读文件前还要
确认 SKILL.md 解析后的真实路径仍在 skills 目录内，拒绝符号链接逃逸。
"""
from __future__ import annotations

import logging
from pathlib import Path

from langchain.agents.middleware import dynamic_prompt
from langchain.tools import tool

logger = logging.getLogger(__name__)

SKILLS_DIR = Path(__file__).resolve().parents[1] / "skills"
ALLOWED_SKILLS: frozenset[str] = frozenset(
    {
        "record-memory",
        "revise-memory",
        "record-person",
        "manage-collection",
        "review-memory",
    }
)


class SkillPathEscapeError(ValueError):
    """SKILL.md 解析后跳出允许目录（符号链接逃逸）；仍属 ValueError 家族。"""


def _parse_skill(name: str) -> tuple[str, str]:
    """读 SKILL.md → (description, body)；白名单外与越界路径一律拒。"""
    if name not in ALLOWED_SKILLS:
        raise ValueError(f"未知 skill {name!r}（可选 {'/'.join(sorted(ALLOWED_SKILLS))}）")
    allowed_root = SKILLS_DIR.resolve()
    skill_md = (SKILLS_DIR / name / "SKILL.md").resolve()
    if not skill_md.is_relative_to(allowed_root):
        raise SkillPathEscapeError(
            f"skill {name} 的 SKILL.md 指向允许目录之外，拒绝读取"
        )
    text = skill_md.read_text(encoding="utf-8")
    if not text.startswith("---\n") or "\n---\n" not in text[4:]:
        raise ValueError(f"skill {name} 的 SKILL.md frontmatter 格式错误")
    front, body = text[4:].split("\n---\n", 1)
    description = ""
    for line in front.splitlines():
        if line.startswith("description:"):
            description = line.split(":", 1)[1].strip()
            break
    return description, body.strip()


def skill_catalog() -> str:
    """启动时注入的目录：只有 name + description（渐进披露的上半截）。"""
    lines = ["[可用技能] 下面每项只给了名称与用途；需要完整步骤时先调 read_skill(name)，不要凭名称猜。"]
    for name in sorted(ALLOWED_SKILLS):
        try:
            description, _ = _parse_skill(name)
        except (OSError, ValueError) as exc:
            logger.warning("skill 目录项读取失败 name=%s: %s", name, exc)
            continue
        lines.append(f"- {name}：{description}")
    lines.append("调用 read_skill 后再按正文步骤执行；技能不算工具清单里的工具。")
    return "\n".join(lines)


def read_skill_body(name: str) -> str:
    """白名单内的 skill 正文；越界路径返回明确错误串而非外部文件内容。"""
    try:
        _description, body = _parse_skill(name)
    except SkillPathEscapeError as exc:
        return f"读取技能失败：{exc}"
    return body


@tool
def read_skill(name: str) -> str:
    """按需读取某个技能的完整操作步骤。

    Args:
        name: record-memory / revise-memory / record-person / manage-collection / review-memory 之一。
    """
    try:
        return read_skill_body(name)
    except (OSError, ValueError) as exc:
        return f"读取技能失败：{exc}"


@dynamic_prompt
def inject_skills(request) -> str:
    """把技能目录追加到当前 system prompt（不改 sp 文件）。"""
    base = request.system_prompt or ""
    return f"{base}\n\n{skill_catalog()}" if base else skill_catalog()
