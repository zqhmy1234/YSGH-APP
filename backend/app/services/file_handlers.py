"""每类型一个文件处理器（D1 策略层 · 差距12/13 升级为 Protocol + 7 类）。

设计约束：
  · 本模块顶层**只依赖纯模块**（file_extract / file_kinds），不 import sqlalchemy /
    COS / LLM —— 裸 pytest 环境可直接导入做单测；重依赖全部在函数内延迟导入。
  · 七个 handler 以「类实例」形式暴露（handle_pdf 等名字不变），实例实现
    __call__(db, content) -> str，pipeline 的注册/解析/调用签名完全不变。
  · FileHandlerProtocol 定义 extract/thumbnail/ocr/passthrough 四个可覆写挂载点；
    thumbnail/ocr 本期不实现（返回 None），但为扫描件 OCR、缩略图预留位置。
  · 抽不出正文的类型（图/音/视）也写元数据文本进 content.text ⇒ 照常向量化、
    照常入记忆检索；敏感文件同样走 _apply_ingest_hooks 打标，不旁路、不进保险箱。
  · 差距13：_run_handler 的 extracted/metadata_only outcome 落
    content.extra.extract_status（不新增列），仅元数据时附「仅按文件名检索」提示。
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Protocol, runtime_checkable

from app.services.file_extract import (
    STATUS_EMPTY_TEXT_LAYER,
    STATUS_EXTRACTED,
    build_metadata_text,
    extract_text_with_status,
)
from app.services.file_kinds import (
    KIND_AUDIO,
    KIND_IMAGE,
    KIND_OFFICE,
    KIND_PDF,
    KIND_TEXT,
    KIND_VIDEO,
    KIND_ZIP,
    text_markup_detected,
)

if TYPE_CHECKING:  # 避免裸环境 import sqlalchemy
    from sqlalchemy.orm import Session

    from app.db.models import Content

logger = logging.getLogger("yishu.file_handlers")

MAX_STORED_TEXT_CHARS = 64 * 1024
METADATA_ONLY_HINT = "仅按文件名检索"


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


@runtime_checkable
class FileHandlerProtocol(Protocol):
    """文件处理器协议：主入口 __call__ + 三个可覆写能力挂载点。"""

    kind: str

    def __call__(self, db: Session, content: Content) -> str:
        """抽取并写回 content.text，返回 extracted/metadata_only。"""
        ...

    def extract(self, db: Session, content: Content, data: bytes) -> str:
        """正文抽取（协议默认实现由 BaseFileHandler 提供）。"""
        ...

    def thumbnail(self, db: Session, content: Content, data: bytes) -> bytes | None:
        """缩略图派生（本期未实现，返回 None）。"""
        ...

    def ocr(self, db: Session, content: Content, data: bytes) -> str | None:
        """OCR 补正文（本期未实现，返回 None；扫描件 PDF 的后续挂载点）。"""
        ...

    def passthrough(self, db: Session, content: Content, data: bytes) -> str | None:
        """原件直通派生（默认等同 extract）。"""
        ...


class BaseFileHandler:
    """协议默认实现：抽取 → 写回 → 钩子 → 状态回执；子类只需声明 kind。"""

    kind: str = ""

    def extract(self, db: Session, content: Content, data: bytes) -> str:
        return extract_text_with_status(
            self.kind, data, str(getattr(content, "file_name", None) or "")
        )[0]

    def thumbnail(self, db: Session, content: Content, data: bytes) -> bytes | None:
        """本期不实现；返回 None 而不是抛错，避免误调打断主链路。"""
        return None

    def ocr(self, db: Session, content: Content, data: bytes) -> str | None:
        """本期不实现；扫描件 OCR 将来在此挂载。"""
        return None

    def passthrough(self, db: Session, content: Content, data: bytes) -> str | None:
        return self.extract(db, content, data)

    def __call__(self, db: Session, content: Content) -> str:
        return _run_handler(db, content, self.kind)


def _run_handler(db: Session, content: Content, kind: str) -> str:
    """抽取 → 写回 content.text → 走同一入库钩子；返回 extracted/metadata_only。

    状态回执落 content.extra（JSONB，不新增列）：extract_status 为二值 outcome，
    extract_detail 记录 PDF 加密/CID 无映射/空文本层等具体原因；仅元数据时
    在可检索文本里附「仅按文件名检索」，卡片/检索回执能明确提示。
    """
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
    body, detail = (
        extract_text_with_status(kind, data, filename)
        if data
        else ("", STATUS_EMPTY_TEXT_LAYER)
    )
    body = body.strip()
    # 写回前最后一道闸：抽取层/统一守卫若被改坏，脚本也进不了 content.text。
    if body and text_markup_detected(body.encode("utf-8")):
        body = ""
        detail = STATUS_EMPTY_TEXT_LAYER
    metadata = build_metadata_text(content)
    combined = f"{body}\n{metadata}" if body and metadata else body or metadata
    outcome = "extracted" if body else "metadata_only"
    if outcome == "metadata_only":
        combined = f"{combined}\n{METADATA_ONLY_HINT}" if combined else METADATA_ONLY_HINT
    content.text = combined[:MAX_STORED_TEXT_CHARS]

    extra = dict(getattr(content, "extra", None) or {})
    extra["extract_status"] = outcome
    extra["extract_detail"] = STATUS_EXTRACTED if body else detail
    content.extra = extra

    _apply_ingest_hooks(db, content)
    return outcome


class PdfHandler(BaseFileHandler):
    """PDF：抽内容流文字（生产 pypdf）；抽不出时元数据仍可检索。"""

    kind = KIND_PDF


class OfficeHandler(BaseFileHandler):
    """Office：docx/pptx/xlsx/csv 抽正文；老二进制格式落元数据文本。"""

    kind = KIND_OFFICE


class TextFileHandler(BaseFileHandler):
    """纯文本：直读正文（独立 key，绝不落到 content_type=text 的 _process_text）。"""

    kind = KIND_TEXT


class ImageHandler(BaseFileHandler):
    """图片：正文不可抽，落文件名/时间/情绪元数据；OCR 挂载点预留。"""

    kind = KIND_IMAGE


class AudioHandler(BaseFileHandler):
    """音频：ASR 链路另行补正文，此处先落元数据保证可检索。"""

    kind = KIND_AUDIO


class VideoHandler(BaseFileHandler):
    """视频：正文不可抽，落元数据；预览派生件由后续转换 worker 生成。"""

    kind = KIND_VIDEO


class ZipHandler(BaseFileHandler):
    """压缩包：抽内部 txt/md/csv 文本（有四重上限），其余落元数据。"""

    kind = KIND_ZIP


# 七个模块级实例：名字/调用签名与旧薄函数完全一致，pipeline 无需改动分发。
handle_pdf = PdfHandler()
handle_office = OfficeHandler()
handle_text_file = TextFileHandler()
handle_image = ImageHandler()
handle_audio = AudioHandler()
handle_video = VideoHandler()
handle_zip = ZipHandler()

for _name, _handler in (
    ("handle_pdf", handle_pdf),
    ("handle_office", handle_office),
    ("handle_text_file", handle_text_file),
    ("handle_image", handle_image),
    ("handle_audio", handle_audio),
    ("handle_video", handle_video),
    ("handle_zip", handle_zip),
):
    # 注册表存的是 handler.__name__：实例补上同名属性即可被 pipeline.globals() 解析
    _handler.__name__ = _name  # type: ignore[attr-defined]
