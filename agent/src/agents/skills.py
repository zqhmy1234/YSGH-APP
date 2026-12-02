"""渐进披露的 skill 加载中间件（T4 · 2026-11-27；G3 加固 2026-11-28）。

本仓 LangChain 1.0.3 的 `langchain.agents.middleware` **没有** SkillsMiddleware /
FilesystemMiddleware（设计稿按更新版本写的）。这里用现成的 `@dynamic_prompt`
中间件 + 一个白名单 `read_skill` 工具实现同样的渐进披露语义：
  · 启动时只把 7 个 skill 的 name/description 注入 system prompt
  · 模型按需调 read_skill(name) 读正文，不把 7 篇正文一次性塞进上下文
  · read_skill 只经 create_agent 的 tools 参数挂入，**不进 _TOOL_LIST**、不计入
    工具数 parity、不改 sp 配置文件

路径安全：只认固定白名单 name，不接受路径/扩展名/相对跳转；读文件前还要
确认 SKILL.md 解析后的真实路径仍在 skills 目录内，拒绝符号链接逃逸。

G3 加固（2026-11-28）：
  · frontmatter 改 `yaml.safe_load`，支持多行（`|`）/引号/含冒号的值；
  · `skill_catalog()` 加 lru_cache —— SKILL.md 是部署时静态资源，避免每轮
    模型调用重读全部文件；
  · `read_skill` 记"本轮已读"，重复请求只回简短提示，不再把整篇正文重复
    注入上下文。用「带锁 dict + 会话键」而非 ContextVar：LangChain 每次
    tool.invoke 会复制 ContextVar 上下文（写入传不回调用方），会话键取
    request_context 的 user_id/run_id，无上下文时退回线程 id，线程安全。
"""

from __future__ import annotations

import logging
import threading
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from langchain.agents.middleware import dynamic_prompt
from langchain.tools import tool

from yishu.context import request_context

logger = logging.getLogger(__name__)

SKILLS_DIR = Path(__file__).resolve().parents[1] / "skills"
ALLOWED_SKILLS: frozenset[str] = frozenset(
    {
        "record-memory",
        "revise-memory",
        "record-person",
        "manage-collection",
        "review-memory",
        # 2026-12-01（#14 / #20）：新增两个能力都配技能，否则模型不会主动选——
        # find-file 管"要不要取正文/怎么处理截断与无正文"，
        # recall-events 管"口语指代的一段经历怎么锚到 event_id"。
        "find-file",
        "recall-events",
    }
)

# 本轮已读 skill：会话键 → 已读 name 集合。带锁保证并发安全；有界（超限即清）
# 避免长期运行的进程无限增长。每轮 agent 运行开头由 _prepare_run 重置。
_READ_LOCK = threading.Lock()
_SESSION_READS: dict[str, set[str]] = {}
_MAX_SESSIONS = 512


def _session_key() -> str:
    """会话键：优先 (user_id, run_id)，无上下文时退回线程 id。"""
    ctx = request_context.get()
    if ctx is not None:
        user_id = str(getattr(ctx, "user_id", "") or "")
        run_id = str(getattr(ctx, "run_id", "") or "")
        if user_id or run_id:
            return f"{user_id}:{run_id}"
    return f"thread:{threading.get_ident()}"


def reset_read_skills() -> None:
    """重置"本轮已读"集合；由 agent._prepare_run 在每次运行开头调用。"""
    with _READ_LOCK:
        _SESSION_READS.pop(_session_key(), None)


def _already_read(name: str) -> bool:
    with _READ_LOCK:
        return name in _SESSION_READS.get(_session_key(), set())


def _mark_read(name: str) -> None:
    key = _session_key()
    with _READ_LOCK:
        names = _SESSION_READS.setdefault(key, set())
        names.add(name)
        # 宁可偶尔少去重，也不让会话字典无限增长。
        if len(_SESSION_READS) > _MAX_SESSIONS:
            _SESSION_READS.clear()


class SkillPathEscapeError(ValueError):
    """SKILL.md 解析后跳出允许目录（符号链接逃逸）；仍属 ValueError 家族。"""


def _parse_frontmatter(text: str, name: str) -> tuple[dict[str, Any], str]:
    """把 SKILL.md 拆成 (frontmatter 映射, 正文)；格式错/非法 YAML 一律拒。

    分隔符仍是 `---` 独占一行（frontmatter 与正文的边界）。frontmatter 内容
    交给 `yaml.safe_load`，不再用 `line.startswith("description:")` 手撕——
    后者遇到多行 `description: |`、带引号、值里含冒号时会读错或截断。
    """
    if not text.startswith("---\n") or "\n---\n" not in text[4:]:
        raise ValueError(f"skill {name} 的 SKILL.md frontmatter 格式错误")
    front, body = text[4:].split("\n---\n", 1)
    try:
        meta = yaml.safe_load(front)
    except yaml.YAMLError as exc:
        raise ValueError(f"skill {name} 的 SKILL.md frontmatter 不是合法 YAML: {exc}") from exc
    if not isinstance(meta, dict):
        raise ValueError(f"skill {name} 的 SKILL.md frontmatter 必须是映射")
    return meta, body.strip()


def _parse_skill(name: str) -> tuple[str, str]:
    """读 SKILL.md → (description, body)；白名单外与越界路径一律拒。"""
    if name not in ALLOWED_SKILLS:
        raise ValueError(f"未知 skill {name!r}（可选 {'/'.join(sorted(ALLOWED_SKILLS))}）")
    allowed_root = SKILLS_DIR.resolve()
    skill_md = (SKILLS_DIR / name / "SKILL.md").resolve()
    if not skill_md.is_relative_to(allowed_root):
        raise SkillPathEscapeError(f"skill {name} 的 SKILL.md 指向允许目录之外，拒绝读取")
    text = skill_md.read_text(encoding="utf-8")
    meta, body = _parse_frontmatter(text, name)
    description = str(meta.get("description") or "").strip()
    return description, body


@lru_cache(maxsize=1)
def skill_catalog_payload() -> dict[str, Any]:
    """结构化技能目录：给 PromptAssembler 的 `skill_catalog` 层用。

    只读 name / description 与可选的 triggers / do_not_use；正文仍按需
    `read_skill` 拉取。返回 dict 而不是拼好的字符串，避免装配器再解析文本。
    """
    skills: list[dict[str, Any]] = []
    for name in sorted(ALLOWED_SKILLS):
        try:
            description, _ = _parse_skill(name)
            meta, _ = _parse_frontmatter((SKILLS_DIR / name / "SKILL.md").read_text(encoding="utf-8"), name)
        except (OSError, ValueError) as exc:
            logger.warning("skill 目录项读取失败 name=%s: %s", name, exc)
            continue
        triggers = meta.get("triggers") or []
        do_not_use = meta.get("do_not_use") or []
        if isinstance(triggers, (list, tuple)):
            triggers = "；".join(str(t).strip() for t in triggers if str(t).strip())
        if isinstance(do_not_use, (list, tuple)):
            do_not_use = "；".join(str(t).strip() for t in do_not_use if str(t).strip())
        skills.append(
            {
                "name": name,
                "description": " ".join(description.split()),
                "triggers": str(triggers or ""),
                "do_not_use": str(do_not_use or ""),
            }
        )
    return {"skills": skills}


@lru_cache(maxsize=1)
def skill_catalog() -> str:
    """启动时注入的目录：只有 name + description（渐进披露的上半截）。

    SKILL.md 属部署时静态资源，`lru_cache` 安全；动态改文件后调用
    `skill_catalog.cache_clear()` 即可（测试也用它隔离）。
    """
    lines = [
        "[可用技能] 下面每项只给名称与用途。**下列动作必须先 read_skill(name) 读步骤再执行，"
        "不要凭名称猜**：写/改记忆、记/改人物、存/改/导出收藏、读文件正文、按口语定位事件。",
        "纯查询（统计条数、列人物、搜收藏）可直接调工具，不必先读技能。",
    ]
    for item in skill_catalog_payload()["skills"]:
        lines.append(f"- {item['name']}：{item['description']}")
    lines.append("技能不属于工具清单；read_skill 只是把步骤读进上下文，读一次即可，不要重复读。")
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
        name: record-memory / revise-memory / record-person / manage-collection /
            review-memory / find-file / recall-events 之一。
    """
    if _already_read(name):
        return f"技能 {name} 的正文已在本轮读取过，请直接按已读步骤执行；不要重复请求整篇正文（重复注入会浪费上下文）。"
    try:
        body = read_skill_body(name)
    except (OSError, ValueError) as exc:
        return f"读取技能失败：{exc}"
    # 只有真正读到正文才记"已读"；失败不记，允许下一次带正确参数重试。
    if not body.startswith("读取技能失败"):
        _mark_read(name)
        # 可观测性（2026-12-01）：`read_skill` 不进 `_TOOL_LIST`，所以
        # `tool_dist` 里永远看不到它——行为验证没法回答"这个技能到底有没有被
        # 读过"。这里单独记一条结构化日志，e2e 从 agent 日志里抓 skill= 名字。
        from yishu.observability import log_event  # 延迟导入：模块导入期不依赖观测栈

        log_event("skill_read", skill=name, chars=len(body))
    return body


@dynamic_prompt
def inject_skills(request) -> str:
    """已废弃：技能目录改由 PromptAssembler 的 `skill_catalog` 层注入。

    保留函数仅为历史导入兼容；`build_agent` 不再把本函数挂进 middleware。
    """
    base = request.system_prompt or ""
    return f"{base}\n\n{skill_catalog()}" if base else skill_catalog()
