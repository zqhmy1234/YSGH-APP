"""L2 纯契约逻辑：文件卡片 / 导出 / 关联（A1 收编 · 2026-11-28）

从 `app/services/file_cards.py` 原样搬入 L2（零逻辑改写）；services 模块只保留
兼容 re-export。不 import sqlalchemy / FastAPI / COS —— 裸 pytest 环境可直接单测。
DB 查询与签票由 `app/api/contents/agent_file.py` 负责，本模块只做
"输入校验 + 卡片投影 + 失败三态"，保证失败时**不编 URL、不给空链接**。
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "ALLOWED_COLLECTION_TYPES",
    "CardResult",
    "DOWNLOAD_TTL",
    "EMPTY_MARKDOWN_MESSAGE",
    "PREVIEW_TTL",
    "RESULT_NOT_FOUND",
    "RESULT_OK",
    "RESULT_REJECTED",
    "RESULT_UNAVAILABLE",
    "Signer",
    "attachment_filename",
    "build_card",
    "build_collection_markdown",
    "escape_like",
    "export_object_key",
    "is_active_memory",
    "normalize_collection_payload",
    "project_text",
    "result",
    "summarize_text",
    "validate_link_input",
    "validate_markdown",
]

PREVIEW_TTL = 300    # 5 分钟（§D1 预览）
DOWNLOAD_TTL = 900   # 15 分钟（§D1 下载）

# 单份文件进模型上下文的正文上限（#14，2026-12-01）。
# 为什么是 4000：证件/体检报告/合同这类"用户要求总结或问答"的文件，正文主体
# 通常在 1-3 千字；4000 字（约 4-6k tokens）足够覆盖主体且不会把一篇 10 万字的
# 书稿整篇塞进上下文。超过部分由模型按 truncated 如实告知"只看了前 4000 字"，
# 需要更多应让用户下载原件，而不是无上限续读。
TEXT_MAX_CHARS = 4000

# 一次 include_text 最多带几份文件的正文（总量上限 3 × 4000 ≈ 1.2 万字）。
# 用户问"把这几份报告都总结一下"时最多 3 份；再多必须逐份取，避免一次爆上下文。
TEXT_MODE_MAX_ITEMS = 3

# 收藏搜索的摘要长度：只是让模型认出是哪一条，正文仍要用 find_file/include_text
# 或阅读原文；200 字足够区分条目，且 20 条 × 200 = 4000 字仍可控。
FAVORITE_SNIPPET_CHARS = 200

RESULT_OK = "ok"
RESULT_NOT_FOUND = "not_found"
RESULT_REJECTED = "rejected"
RESULT_UNAVAILABLE = "unavailable"

EMPTY_MARKDOWN_MESSAGE = "收藏为空，没有可导出的内容"
_INVALID_MEMORY_ID = "memory_id 必须为 m_ 加 12 位小写十六进制字符串（如 m_abcdef123456）"

# 不带 ^$：统一用 fullmatch 校验，避免 `$` 接受尾随换行（m_abcdef123456\n）。
_MEMORY_ID_RE = re.compile(r"m_[0-9a-f]{12}")
Signer = Callable[[str, int], str | None]


@dataclass(frozen=True)
class CardResult:
    """Agent 侧拿到的三态结果；items 为空时 status 说明是哪一种失败。"""

    status: str
    items: list[dict[str, Any]] = field(default_factory=list)
    reason: str = ""
    expires_in: int = DOWNLOAD_TTL

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "items": list(self.items),
            "reason": self.reason,
            "expires_in": self.expires_in,
        }


def result(status: str, *, reason: str = "", items: list[dict[str, Any]] | None = None) -> CardResult:
    """构造一个三态结果（未知状态按 unavailable 处理，不静默当成功）。"""
    allowed = (RESULT_OK, RESULT_NOT_FOUND, RESULT_REJECTED, RESULT_UNAVAILABLE)
    safe_status = status if status in allowed else RESULT_UNAVAILABLE
    return CardResult(status=safe_status, items=items or [], reason=reason)


def _sign(signer: Signer, key: str | None, ttl: int) -> str | None:
    if not key:
        return None
    try:
        url = signer(key, ttl)
    except Exception:  # noqa: BLE001 —— 签票故障转 unavailable，绝不编造
        return None
    # 空串/纯空白都不是可用 URL（"   " 会变成假的可点链接）。
    if not isinstance(url, str) or not url.strip():
        return None
    return url.strip()


def build_card(
    row: dict[str, Any], *, sign_preview: Signer, sign_download: Signer
) -> tuple[dict[str, Any] | None, bool]:
    """一条 contents 投影 → (卡片, 是否可用)。

    下载票签不出即 unavailable（返回 None），因为卡片没有可点开的原件；
    预览票签不出/无派生件则降级"仅下载"，不影响卡片可用性。
    """
    download_url = _sign(sign_download, row.get("cos_key"), DOWNLOAD_TTL)
    if download_url is None:
        return None, False

    extra = row.get("extra") if isinstance(row.get("extra"), dict) else {}
    preview_key = extra.get("preview_key") or row.get("thumbnail_key")
    content_type = str(row.get("content_type") or "")
    if content_type == "office" and not preview_key:
        # LibreOffice 异步转换尚未产出 → 不返回指向 docx 原件的"假预览"
        preview_url = None
    elif preview_key or row.get("cos_key"):
        preview_url = _sign(sign_preview, preview_key or row.get("cos_key"), PREVIEW_TTL)
    else:
        preview_url = None

    card: dict[str, Any] = {
        "content_id": row.get("id"),
        "file_name": row.get("file_name"),
        "content_type": content_type,
        "file_kind": row.get("file_kind"),
        "mime": row.get("mime"),
        "created_at": row.get("created_at"),
        "size_bytes": row.get("size_bytes"),
        "preview_url": preview_url,
        "download_url": download_url,
        "download_only": preview_url is None,
    }
    return card, True


def validate_markdown(markdown: str) -> str:
    """C2：空收藏不给链接；非空 Markdown 原样返回（不改内容）。"""
    if not isinstance(markdown, str) or not markdown.strip():
        raise ValueError(EMPTY_MARKDOWN_MESSAGE)
    return markdown


def project_text(raw: Any, *, max_chars: int = TEXT_MAX_CHARS) -> dict[str, Any]:
    """文件正文 → agent 可见的受限投影（#14）。

    **默认不外发**：只有调用方显式 include_text=True 才会走到这里；本函数只负责
    "截断 + 如实标注"，不做任何"空字符串冒充成功"的处理：
      · 没抽到正文（None/空/纯空白）→ text=None、text_status="empty"，
        模型必须说"这份文件没有可读正文"，不能编造摘要；
      · 有正文 → text 截到 max_chars，text_chars 记**原文**字符数、
        truncated 标明是否截断，模型据此说明"只看了前 N 字"。

    截断按字符（非字节）——中文一字一字符，避免按字节切出半个汉字。
    """
    if not isinstance(raw, str):
        return {"text": None, "text_chars": 0, "truncated": False, "text_status": "empty"}
    stripped = raw.strip()
    if not stripped:
        return {"text": None, "text_chars": 0, "truncated": False, "text_status": "empty"}
    limit = max(1, int(max_chars))
    return {
        "text": stripped[:limit],
        "text_chars": len(stripped),
        "truncated": len(stripped) > limit,
        "text_status": "ok",
    }


def summarize_text(raw: Any, *, max_chars: int = FAVORITE_SNIPPET_CHARS) -> str:
    """收藏正文 → 单行摘要（#50）：折叠空白后截断，避免把整篇正文塞进搜索结果。

    返回空串表示没有正文（调用方应如实说明"这条收藏没有正文可展示"，不编造）。
    """
    if not isinstance(raw, str):
        return ""
    collapsed = " ".join(raw.split())
    return collapsed[: max(1, int(max_chars))]


def export_object_key(user_id: str, title: str) -> str:
    """导出对象键：exports/{uid}/{uuid}.md（标题只用于可读性，路径安全化）。"""
    import uuid

    safe = unicodedata.normalize("NFKC", title or "收藏")
    safe = "".join(ch if ch.isalnum() else "_" for ch in safe)[:24] or "collection"
    return f"exports/{user_id}/{uuid.uuid4().hex}-{safe}.md"


def validate_link_input(collection_id: Any, memory_id: Any) -> tuple[int, str]:
    """C1：collection_id 是整数，memory_id 必须是现行字符串 ID。"""
    if isinstance(collection_id, bool) or not isinstance(collection_id, int) or collection_id <= 0:
        raise ValueError("collection_id 必须为正整数")
    if not isinstance(memory_id, str) or not _MEMORY_ID_RE.fullmatch(memory_id):
        raise ValueError(_INVALID_MEMORY_ID)
    return collection_id, memory_id


ALLOWED_COLLECTION_TYPES = ("文章", "帖子", "观点", "数据", "图片", "其他")


def normalize_collection_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """B2/B5 写迁 HTTP：backend 侧重新校验收藏字段，不信 agent 自报的 user_id。"""
    content = str(payload.get("content") or "").strip()
    if not content:
        raise ValueError("content 不能为空")
    content_type = str(payload.get("content_type") or "文章").strip()
    if content_type not in ALLOWED_COLLECTION_TYPES:
        raise ValueError(
            "content_type 必须是 " + "/".join(ALLOWED_COLLECTION_TYPES)
        )
    raw_topics = payload.get("topics") or []
    topics: list[str] = []
    if isinstance(raw_topics, list):
        for topic in raw_topics:
            text = str(topic).strip()
            if text and text not in topics:
                topics.append(text[:32])
    elif isinstance(raw_topics, str) and raw_topics.strip():
        topics = [raw_topics.strip()[:32]]

    out: dict[str, Any] = {
        "content": content,
        "content_type": content_type,
        "content_format": str(payload.get("content_format") or "text")[:20],
        "topics": topics,
    }
    for key, limit in (
        ("title", 500), ("author", 200), ("source", 500),
        ("mood", 20), ("image_url", 500),
    ):
        value = str(payload.get(key) or "").strip()
        if value:
            out[key] = value[:limit]
    return out


def is_active_memory(row: dict[str, Any] | None) -> bool:
    """active = 未失效且未被替代（软删语义在 memory_entries 上是 valid_to）。"""
    if not row:
        return False
    return row.get("valid_to") is None and not row.get("superseded_by")


def build_collection_markdown(rows: list[dict[str, Any]]) -> str:
    """C2 后端权威拼装：按 content_type 分组拼 Markdown（标题/来源/正文/主题）。

    与 agent 侧 `tools.file_tools.build_collection_markdown` **逐字同格式**，但数据源
    换成 backend 自己按当前 user 查出的 knowledge_collections —— 不读 memories/
    sensitive 等敏感表，也不信任 agent 送来的任何字节。空列表直接抛错（不给链接）。
    """
    if not rows:
        raise ValueError(EMPTY_MARKDOWN_MESSAGE)

    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        kind = str(row.get("content_type") or "其他")
        grouped.setdefault(kind, []).append(row)

    lines: list[str] = ["# 我的收藏", ""]
    for kind, items in grouped.items():
        lines.append(f"## {kind}")
        lines.append("")
        for item in items:
            lines.append(f"### {item.get('title') or '（无标题）'}")
            source = str(item.get("source") or "").strip()
            if source:
                lines.append(f"- 来源：{source}")
            topics = item.get("topics")
            if isinstance(topics, list) and topics:
                lines.append("- 主题：" + "、".join(str(t) for t in topics))
            lines.append("")
            lines.append(str(item.get("content") or "").strip())
            lines.append("")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def escape_like(value: str) -> str:
    """把用户输入里的 LIKE 通配符当字面量（配合 ilike(..., escape='\\\\')）。

    不转义时 `%` 匹配任意串、`_` 匹配任意单字符，搜索"100%"会命中全部记录——
    既是语义 bug 也是可控的越界枚举面。反斜杠要先转义，否则会吃掉后面的转义符。
    """
    text = str(value or "")
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def attachment_filename(name: str | None) -> str:
    """导出票 Content-Disposition 文件名：NFKC + ASCII 安全化，防响应头注入。

    只保留 ASCII 字母数字与 `.` `_` `-`；中文/空格/路径分隔符/引号/CRLF 一律
    降级为下划线。取末段 basename 防目录穿越；空/纯占位回落 `download`。
    """
    raw = unicodedata.normalize("NFKC", str(name or "收藏"))
    base = raw.replace("\\", "/").split("/")[-1].strip() or "collection"
    safe = "".join(
        ch if (ch.isascii() and (ch.isalnum() or ch in "._-")) else "_" for ch in base
    )[:120]
    # 全是不可读占位（如纯中文名）时回落 download；否则保留原扩展名
    # （下载票要 abc.pdf 而不是 abc.pdf.md，导出票本身已是 .md）。
    if not safe or set(safe) <= {".", "_"}:
        return "download"
    return safe
