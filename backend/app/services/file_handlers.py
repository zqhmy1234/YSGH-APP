"""每类型一个文件处理器（D1 策略层）。

设计约束：
  · 本模块顶层**只依赖纯模块**（file_extract / file_kinds），不 import sqlalchemy /
    COS / LLM —— 裸 pytest 环境可直接导入做单测；重依赖全部在函数内延迟导入。
  · 七个 handler 必须在 pipeline.py 顶层 re-export 后注册到独立 file_kind 分发表；
    pipeline 的 _resolve_file_kind_handler 用 globals().get 解析，漏 import 即静默失效。
  · 抽不出正文的类型（图/音/视）也写元数据文本进 content.text ⇒ 照常向量化、
    照常入记忆检索；敏感文件同样走 _apply_ingest_hooks 打标，不旁路、不进保险箱。
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from app.services.file_extract import build_metadata_text, extract_text
from app.services.file_kinds import (
    KIND_AUDIO,
    KIND_IMAGE,
    KIND_OFFICE,
    KIND_PDF,
    KIND_TEXT,
    KIND_VIDEO,
    KIND_ZIP,
)

if TYPE_CHECKING:  # 避免裸环境 import sqlalchemy
    from sqlalchemy.orm import Session

    from app.db.models import Content

logger = logging.getLogger("yishu.file_handlers")

MAX_STORED_TEXT_CHARS = 64 * 1024


def _load_bytes(cos_key: str) -> bytes:
    """从对象存储取原件字节（延迟 import，测试可整体替换）。"""
    from app.services.external.storage import get_storage_backend

    return get_storage_backend().get_object(cos_key)


def _apply_ingest_hooks(db: Session, content: Content) -> None:
    """沿用 _process_text 的钩子顺序：地点补全必须先于会 commit 的敏感/画像标注。

    敏感标记只打标签（sensitive_tags/sensitive_status），**不清空 text、不拒绝入库**
    ——用户拍板：敏感文件按类型原样收、照常进检索。钩子自身都有异常兜底，
    这里再包一层保证抽取主产物绝不因增强项失败而回滚。
    """
    try:
        from app.services.pipeline_ext import (
            annotate_on_ingest,
            enrich_place_on_ingest,
            mark_sensitive_on_ingest,
        )

        enrich_place_on_ingest(db, content)
        mark_sensitive_on_ingest(db, content)
        annotate_on_ingest(db, content)
    except Exception as exc:  # noqa: BLE001 —— 增强项失败不否定正文抽取
        logger.warning("文件入库增强钩子失败 content=%s: %s", getattr(content, "id", "?"), exc)


def _run_handler(db: Session, content: Content, kind: str) -> str:
    """抽取 → 写回 content.text → 走同一入库钩子；返回 extracted/metadata_only。"""
    data = b""
    cos_key = getattr(content, "cos_key", None)
    if cos_key:
        try:
            data = _load_bytes(cos_key)
        except Exception as exc:  # noqa: BLE001 —— 原件暂时取不到也能入库/等重投
            logger.warning(
                "文件原件回源失败（正文降级为元数据）content=%s kind=%s: %s",
                getattr(content, "id", "?"),
                kind,
                exc,
            )
    filename = str(getattr(content, "file_name", None) or "")
    body = extract_text(kind, data, filename).strip() if data else ""
    metadata = build_metadata_text(content)
    combined = f"{body}\n{metadata}" if body and metadata else body or metadata
    content.text = combined[:MAX_STORED_TEXT_CHARS]
    _apply_ingest_hooks(db, content)
    return "extracted" if body else "metadata_only"


def handle_pdf(db: Session, content: Content) -> str:
    """PDF：抽内容流文字；抽不出时文件名/备注元数据仍可检索。"""
    return _run_handler(db, content, KIND_PDF)


def handle_office(db: Session, content: Content) -> str:
    """Office：docx/pptx/xlsx/csv 抽正文；老二进制格式落元数据文本。"""
    return _run_handler(db, content, KIND_OFFICE)


def handle_text_file(db: Session, content: Content) -> str:
    """纯文本：直读正文（独立 key，绝不落到 content_type=text 的 _process_text）。"""
    return _run_handler(db, content, KIND_TEXT)


def handle_image(db: Session, content: Content) -> str:
    """图片：正文不可抽，落文件名/时间/情绪元数据（可检索、可找回）。"""
    return _run_handler(db, content, KIND_IMAGE)


def handle_audio(db: Session, content: Content) -> str:
    """音频：ASR 链路另行补正文，此处先落元数据保证可检索。"""
    return _run_handler(db, content, KIND_AUDIO)


def handle_video(db: Session, content: Content) -> str:
    """视频：正文不可抽，落元数据；预览派生件由后续转换 worker 生成。"""
    return _run_handler(db, content, KIND_VIDEO)


def handle_zip(db: Session, content: Content) -> str:
    """压缩包：抽内部 txt/md/csv 文本（有上限），其余落元数据。"""
    return _run_handler(db, content, KIND_ZIP)
