"""大工具结果落库（任务书 03 · H-08）。

为什么
------
工具回执占上下文约 96%（实测中位 455 字、最大 2856 字）。全部留在历史里，
等于每轮都在搬旧账，又慢又贵。

做法
----
**只压"读类工具"的大结果**，而且**不新增回捞工具**：
标记里直接告诉模型"需要原文就重新调用一次（参数相同）"——
读类工具是幂等的，重跑一次就是天然的回捞路径。
这样既不增加第 19 个工具（每个工具都要吃几百字 schema），
也不会出现"压掉了却拿不回来"。

写类工具（save_memory 等）的结果本来就短，不动。

存放位置
--------
`AGENT_ARTIFACT_DIR`，默认 `/data/artifacts`（容器里是持久 bind mount）。
落盘是为了审计与排障：上下文里省了，服务端还留着原文。
"""
from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path

#: 超过这个长度才落库。中位 455，取 800 ⇒ 约四分之一的结果会被压。
DEFAULT_MAX_INLINE_CHARS = 800

#: 读类工具：结果可重新获取，压掉安全。
READ_TOOLS = frozenset({
    "search_memories", "get_recent_memories", "get_memory_stats",
    "search_knowledge_collections", "get_knowledge_summary", "search_favorites",
    "list_recent_events", "list_persons", "find_file", "fetch_url_content",
    "export_knowledge_collections",
})


def _max_inline() -> int:
    try:
        return int(os.getenv("AGENT_TOOL_RESULT_MAX_CHARS", str(DEFAULT_MAX_INLINE_CHARS)))
    except (TypeError, ValueError):
        return DEFAULT_MAX_INLINE_CHARS


def _dir() -> Path:
    p = Path(os.getenv("AGENT_ARTIFACT_DIR", "/data/artifacts"))
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError:  # 容器外/只读环境：退回临时目录，仍然能跑
        p = Path("/tmp/yishu-artifacts")
        p.mkdir(parents=True, exist_ok=True)
    return p


def maybe_offload(tool: str, text: str) -> tuple[str, str]:
    """给大结果留一份服务端副本，返回 (给模型看的文本, artifact_id)。

    **当前轮不截断**——这是 2026-12-01 实测改的：
    第一版把超长结果换成"摘要 + 需要就再调一次"，结果模型真的去再调，
    再调又被截断，死循环撞 `recursion_limit`，那一轮回复直接报废
    （日志 `validator_status=recursion_salvaged`）。
    截断必须按**历史**粒度做（只压上一轮以前的结果），不能压当前轮——
    当前轮的结果模型正要拿去回答。

    所以这里只做两件事：留档（审计/排障）+ 返回 artifact_id。
    文本原样返回，调用方不得替换。
    """
    limit = _max_inline()
    if tool not in READ_TOOLS or len(text) <= limit:
        return text, ""

    aid = hashlib.sha1(f"{tool}|{text[:200]}|{time.time()}".encode("utf-8", "ignore")).hexdigest()[:12]
    try:
        import json

        (_dir() / f"{aid}.json").write_text(
            json.dumps({"tool": tool, "chars": len(text), "body": text}, ensure_ascii=False),
            encoding="utf-8",
        )
    except OSError:
        return text, ""

    return text, aid
