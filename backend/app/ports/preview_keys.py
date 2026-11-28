"""L2 纯契约逻辑：派生预览对象键布局与卡片预览键判定（A1 收编 · 2026-11-28）

从 `app/services/preview_derive.py` 原样搬入 L2（零逻辑改写），preview_derive
模块只 re-export 这些符号。纯字符串逻辑，不依赖存储后端 / 转换引擎。
"""
from __future__ import annotations

from typing import Any

from app.ports.file_kinds import KIND_AUDIO, KIND_IMAGE, KIND_PDF

__all__ = [
    "ARTIFACT_FIRSTFRAME",
    "ARTIFACT_HTML",
    "ARTIFACT_PDF",
    "ARTIFACT_THUMB",
    "PREVIEW_PREFIX",
    "artifact_key",
    "is_preview_object_key",
    "preview_key_prefix",
    "resolve_card_preview_key",
]

PREVIEW_PREFIX = "previews/"             # 派生产物规范命名空间（§314）
ARTIFACT_PDF = "pdf"
ARTIFACT_HTML = "preview.html"
ARTIFACT_FIRSTFRAME = "firstframe.jpg"
ARTIFACT_THUMB = "thumb.png"


# ── key 布局 ────────────────────────────────────────────────────────────────
def preview_key_prefix(sha256_hex: str) -> str:
    """`previews/<sha256前16>`（§314 规范键前缀）。"""
    return f"{PREVIEW_PREFIX}{str(sha256_hex)[:16]}"


def artifact_key(sha256_hex: str, kind: str) -> str:
    """`previews/<sha256前16>/<kind>`；kind 白名单防路径穿越。"""
    allowed = {ARTIFACT_PDF, ARTIFACT_HTML, ARTIFACT_FIRSTFRAME, ARTIFACT_THUMB}
    if kind not in allowed:
        raise ValueError(f"非法派生产物类型: {kind!r}")
    return f"{preview_key_prefix(sha256_hex)}/{kind}"


def is_preview_object_key(key: str | None) -> bool:
    """是否派生命名空间下的键（含 `files/<uid>/previews/...` 投递别名）。"""
    if not isinstance(key, str) or not key:
        return False
    return key.startswith(PREVIEW_PREFIX) or "/previews/" in key


def resolve_card_preview_key(row: dict[str, Any]) -> str | None:
    """纯函数：卡片该签哪把 key（被 agent_file 投影层调用）。

    PDF / 图片 / 音频：原件 key 原生可看，不动；
    Office / 视频：只有 extra.preview_key 指向派生件时才返回，否则 None
    ⇒ build_card 置 download_only=True、preview_url=None（不编造）。
    """
    kind = str(row.get("file_kind") or row.get("content_type") or "").lower()
    cos_key = row.get("cos_key")
    if kind in (KIND_PDF, KIND_IMAGE, KIND_AUDIO):
        return cos_key if isinstance(cos_key, str) and cos_key else None
    extra = row.get("extra") if isinstance(row.get("extra"), dict) else {}
    derived = extra.get("preview_key")
    return derived if is_preview_object_key(derived) else None
