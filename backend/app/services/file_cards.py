"""服务间文件卡片 / 导出 / 关联的纯逻辑（T2 · 2026-11-27）

不 import sqlalchemy / FastAPI / COS —— 裸 pytest 环境可直接单测。
DB 查询与签票由 `app/api/contents/agent_file.py` 负责，本模块只做
"输入校验 + 卡片投影 + 失败三态"，保证失败时**不编 URL、不给空链接**。
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

PREVIEW_TTL = 300    # 5 分钟（§D1 预览）
DOWNLOAD_TTL = 900   # 15 分钟（§D1 下载）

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
