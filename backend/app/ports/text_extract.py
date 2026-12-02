"""L2 纯契约逻辑：多类型文件正文抽取 / 检索文本（A1 收编 · 2026-11-28）

从 `app/services/file_extract.py` 原样搬入 L2（零逻辑改写），并收编
`sync_common.parse_ts`（ISO 时间解析）；services 模块仅保留兼容别名。

多类型文件正文抽取（D1 · 2026-11-27；差距 6/7/8 升级）。

生产路径按需加载 pypdf / python-docx / python-pptx / openpyxl（已写进
requirements.txt），覆盖家庭场景的关键精度：
  · PDF：pypdf extract_text(layout) 处理 CID/ToUnicode；加密、空文本层返回空 + 状态；
    手写 BT/ET 词法仅作 pypdf 缺失/解析失败/UTF-8 乱码纠偏的降级
  · Office：docx 段落/表格/页眉页脚/脚注/批注/文本框，pptx 备注，xlsx 日期；
    手写 ElementTree 仅作库缺失时的降级
  · ZIP：内部 txt/md/csv 文本（条目/总量/单件/压缩比四重上限，防炸弹）
  · 纯文本：UTF-8(sig)/GB18030/UTF-16 直读
图片/音频/视频本身没有可抽正文 → 返回空串，由 `build_metadata_text` 生成
文件名/类型/MIME/备注/时间的可检索文本（用户拍板：抽不出正文也要能搜到）。

安全：正文唯一来源是解析库结果（PDF 不回退全字节扫描，字典/注释/JS 不进正文）；
XML 先拒绝 DOCTYPE/ENTITY（防 billion-laughs）；ZIP 分块读且限条目/总量/单件/
压缩比；宏与外链不执行、不发网络请求；输出截断到 MAX_EXTRACT_CHARS。
"""
from __future__ import annotations

import io
import re
import zipfile
import zlib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from app.ports.file_kinds import (
    KIND_AUDIO,
    KIND_IMAGE,
    KIND_OFFICE,
    KIND_PDF,
    KIND_TEXT,
    KIND_VIDEO,
    KIND_ZIP,
    text_markup_detected,
)

__all__ = [
    "MAX_EXTRACT_CHARS",
    "build_metadata_text",
    "build_search_text",
    "extract_office_text",
    "extract_pdf_text",
    "extract_pdf_text_with_status",
    "extract_text",
    "extract_text_with_status",
    "mime_for",
    "parse_ts",
]


def parse_ts(value: str | None) -> datetime | None:
    """ISO 时间串 → aware datetime（从 sync_common 搬入，零逻辑改写）。"""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt


MAX_EXTRACT_CHARS = 64 * 1024
# 差距8：条目数收紧 + 压缩比上限（Zip Bomb 加固）
_MAX_ZIP_ENTRIES = 1000
_MAX_ZIP_TOTAL_BYTES = 64 * 1024 * 1024
_MAX_ZIP_MEMBER_BYTES = 256 * 1024
_MAX_ZIP_RATIO = 100
_ZIP_READ_CHUNK = 64 * 1024

# 抽取状态标记（返回给 handler 落 extra.extract_status / extract_detail）
STATUS_EXTRACTED = "extracted"
STATUS_ENCRYPTED = "encrypted"
STATUS_CID_NO_TOUNICODE = "cid_without_tounicode"
STATUS_EMPTY_TEXT_LAYER = "empty_text_layer"

_STREAM_RE = re.compile(rb"stream\r?\n(.*?)\r?\nendstream", re.DOTALL)
# TJ 数组内的字符串 / 十六进制串；Tj 单串在 _TEXT_OP_RE 里单独捕获
_TJ_PART_RE = re.compile(rb"<([0-9a-fA-F\s]+)>|\(((?:\\.|[^\\)])*)\)", re.DOTALL)
_TEXT_OP_RE = re.compile(
    rb"\[(.*?)\]\s*TJ|\(((?:\\.|[^\\)])*)\)\s*Tj|<([0-9a-fA-F\s]+)>\s*Tj|(T\*|Td|TD|ET)",
    re.DOTALL,
)
_ESCAPE_BYTES: dict[int, bytes] = {
    ord("n"): b"\n",
    ord("r"): b"\r",
    ord("t"): b"\t",
    ord("b"): b"\b",
    ord("f"): b"\f",
}

# PDF 正文的唯一合法来源：内容流里 BT...ET 文本对象块内的 Tj/TJ 字符串。
# 不能按行黑名单过滤字典关键字——把诱导文案换成独立一行就绕过；也不能把
# 原始字节的可打印段当正文——对象体/字典/注释都会变成提示注入内容。
_BT_ET_RE = re.compile(rb"\bBT\b(.*?)\bET\b", re.DOTALL)

# 由魔数识别后的 kind + 扩展名派生 MIME（不信客户端 content-type 头）
_MIME_BY_EXT: dict[str, str] = {
    ".pdf": "application/pdf",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".xls": "application/vnd.ms-excel",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ".ppt": "application/vnd.ms-powerpoint",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".csv": "text/csv",
    ".txt": "text/plain",
    ".md": "text/markdown",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
    ".heic": "image/heic",
    ".heif": "image/heif",
    ".gif": "image/gif",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".m4a": "audio/mp4",
    ".flac": "audio/flac",
    ".amr": "audio/amr",
    ".mp4": "video/mp4",
    ".mov": "video/quicktime",
    ".zip": "application/zip",
}


def mime_for(kind: str, filename: str) -> str:
    """按扩展名给出 MIME；无映射时按 kind 给保守默认值（不采信客户端头）。"""
    ext = Path(filename or "").suffix.lower()
    if ext in _MIME_BY_EXT:
        return _MIME_BY_EXT[ext]
    fallbacks: dict[str, str] = {
        KIND_PDF: "application/pdf",
        KIND_OFFICE: "application/octet-stream",
        KIND_IMAGE: "image/jpeg",
        KIND_AUDIO: "audio/mpeg",
        KIND_VIDEO: "video/mp4",
        KIND_ZIP: "application/zip",
        KIND_TEXT: "text/plain",
    }
    return fallbacks.get(kind, "application/octet-stream")


# ── 可选依赖加载器（生产用真库，缺失时手写解析器降级）─────────────────────
# 单测可 monkeypatch 这些函数返回 None，验证零依赖降级路径仍可用。
def _load_pdf_reader() -> Any | None:
    try:
        from pypdf import PdfReader

        return PdfReader
    except ImportError:
        return None


def _load_docx_document() -> Any | None:
    try:
        from docx import Document

        return Document
    except ImportError:
        return None


def _load_pptx_presentation() -> Any | None:
    try:
        from pptx import Presentation

        return Presentation
    except ImportError:
        return None


def _load_openpyxl_workbook() -> Any | None:
    try:
        from openpyxl import load_workbook

        return load_workbook
    except ImportError:
        return None


def _bytes_to_text(raw: bytes) -> str:
    """PDF/Office 字节串 → 文本：BOM / UTF-8 / GB18030 / latin-1 逐级降级。"""
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", errors="replace")
    if raw.startswith(b"\xff\xfe"):
        return raw[2:].decode("utf-16-le", errors="replace")
    for encoding in ("utf-8", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", errors="replace")


def _unescape_pdf_string(raw: bytes) -> bytes:
    """解开 PDF 文字串的 \\n / \\ddd 八进制等转义。"""
    out = bytearray()
    index = 0
    while index < len(raw):
        current = raw[index]
        if current != 0x5C or index + 1 >= len(raw):  # 不是反斜杠
            out.append(current)
            index += 1
            continue
        nxt = raw[index + 1]
        if nxt in _ESCAPE_BYTES:
            out.extend(_ESCAPE_BYTES[nxt])
            index += 2
        elif 0x30 <= nxt <= 0x37:  # 1~3 位八进制
            end = index + 2
            while end < len(raw) and end < index + 4 and 0x30 <= raw[end] <= 0x37:
                end += 1
            out.append(int(raw[index + 1 : end], 8) & 0xFF)
            index = end
        elif nxt in (0x0A, 0x0D):  # 行续接：两个字节都丢
            index += 2
        else:
            out.append(nxt)
            index += 2
    return bytes(out)


def _pdf_hex_string(raw: bytes) -> str:
    cleaned = re.sub(rb"\s+", b"", raw)
    if len(cleaned) % 2:
        cleaned += b"0"
    try:
        return _bytes_to_text(bytes.fromhex(cleaned.decode("ascii")))
    except ValueError:
        return ""


def _text_from_ops(ops: bytes) -> str:
    """从一段 PDF 文本操作符里取 Tj/TJ 字符串与换行；非字符串操作符不进正文。"""
    pieces: list[str] = []
    for match in _TEXT_OP_RE.finditer(ops):
        if match.group(1) is not None:  # [...] TJ
            for part in _TJ_PART_RE.finditer(match.group(1)):
                if part.group(1) is not None:
                    pieces.append(_pdf_hex_string(part.group(1)))
                else:
                    pieces.append(_bytes_to_text(_unescape_pdf_string(part.group(2))))
        elif match.group(2) is not None:  # (...) Tj
            pieces.append(_bytes_to_text(_unescape_pdf_string(match.group(2))))
        elif match.group(3) is not None:  # <...> Tj
            pieces.append(_pdf_hex_string(match.group(3)))
        else:  # Td / T* → 换行，避免词黏在一起
            pieces.append("\n")
    return "".join(pieces)


def _bt_et_text(data: bytes) -> str:
    """只取 BT...ET 块内的正文；块外任何字节（字典/对象/独立行）都不算正文。

    没有可解析的 BT/ET 块时返回空串——靠 contents 元数据（文件名/大小/备注）
    兜底可检索，绝不让原始字节里的可打印段冒充正文。
    """
    lines: list[str] = []
    for block in _BT_ET_RE.finditer(data):
        text = _text_from_ops(block.group(1)).strip()
        if text:
            lines.append(text)
    return "\n".join(lines)


def _pdf_stream_bytes(data: bytes, match: re.Match[bytes]) -> bytes:
    """按流的字典判断 FlateDecode；解压失败退回原始字节（不抛、不阻塞入库）。"""
    prefix = data[max(0, match.start() - 256) : match.start()]
    if b"/FlateDecode" in prefix:
        try:
            return zlib.decompress(match.group(1))
        except zlib.error:
            return match.group(1)
    return match.group(1)


def _manual_pdf_text(data: bytes) -> str:
    """手写 BT/ET 降级：只取内容流 BT...ET 块内 Tj/TJ；无块即空，不猜正文。"""
    chunks: list[str] = []
    for match in _STREAM_RE.finditer(data):
        text = _bt_et_text(_pdf_stream_bytes(data, match))
        if text:
            chunks.append(text)
    result = "\n".join(chunks).strip()
    if result:
        return result[:MAX_EXTRACT_CHARS]
    # 非标准 stream 标记时仍只扫原始 BT...ET 块；无块即空，不猜正文。
    return _bt_et_text(data)[:MAX_EXTRACT_CHARS]


def _cjk_count(text: str) -> int:
    return sum(1 for char in text if "\u4e00" <= char <= "\u9fff")


def _has_cid_without_tounicode(reader: Any) -> bool:
    """检测 Type0/CID 字体缺 ToUnicode：pypdf 输出会是控制字符乱码，不可信。"""
    try:
        for page in reader.pages:
            resources = page.get("/Resources")
            if not resources:
                continue
            fonts = resources.get("/Font")
            if not fonts:
                continue
            for key in fonts.keys():
                font = fonts[key].get_object()
                if str(font.get("/Subtype", "")) != "/Type0":
                    continue
                if "/ToUnicode" not in font:
                    return True
    except Exception:  # noqa: BLE001 —— 探测失败按"无证据"处理，不阻断抽取
        return False
    return False


def extract_pdf_text_with_status(data: bytes) -> tuple[str, str]:
    """PDF 正文抽取（生产走 pypdf）+ 状态标记。

    安全边界：正文**唯一**来源是 pypdf 的 extract_text 结果（只读页面内容流），
    不回退全字节扫描，PDF 字典/注释/JS 字符串一律不进正文。手写 BT/ET 仅在
    pypdf 缺失、解析失败或 pypdf 按 PDFDocEncoding 把 UTF-8 中文解成乱码时，
    作为兼容降级参与；CID 无 ToUnicode、加密、空文本层一律返回空 + 状态。

    Returns:
        (text, status)：status ∈ extracted/encrypted/cid_without_tounicode/
        empty_text_layer。
    """
    reader_cls = _load_pdf_reader()
    if reader_cls is None:  # CI 零依赖降级
        text = _manual_pdf_text(data)
        return text, STATUS_EXTRACTED if text else STATUS_EMPTY_TEXT_LAYER

    try:
        reader = reader_cls(io.BytesIO(data))
    except Exception:  # noqa: BLE001 —— 非标准/损坏 PDF 走手写降级，不 500
        text = _manual_pdf_text(data)
        return text, STATUS_EXTRACTED if text else STATUS_EMPTY_TEXT_LAYER

    if reader.is_encrypted:
        return "", STATUS_ENCRYPTED
    if _has_cid_without_tounicode(reader):
        return "", STATUS_CID_NO_TOUNICODE

    try:
        text = "\n".join(
            (page.extract_text(extraction_mode="layout") or "") for page in reader.pages
        ).strip()
    except Exception:  # noqa: BLE001 —— 单页解析失败不否定整份文件
        text = ""

    # 手写版只作兼容纠偏：某些历史夹具把 UTF-8 字节直接写进 PDF 字符串，
    # pypdf 按 PDFDocEncoding 解出乱码；手写 BT/ET 按 UTF-8 解出正确中文。
    manual = _manual_pdf_text(data)
    if manual and _cjk_count(manual) > _cjk_count(text):
        text = manual
    if not text:
        return "", STATUS_EMPTY_TEXT_LAYER
    return text[:MAX_EXTRACT_CHARS], STATUS_EXTRACTED


def extract_pdf_text(data: bytes) -> str:
    """PDF 正文抽取：只取内容流 BT...ET 块内的 Tj/TJ；没有则空正文。"""
    return extract_pdf_text_with_status(data)[0]


def _xml_root(data: bytes) -> ET.Element | None:
    """安全 XML 解析：优先 defusedxml；裸环境降级时先拒 DOCTYPE/ENTITY。"""
    upper = data[:4096].upper()
    if b"<!DOCTYPE" in upper or b"<!ENTITY" in upper:
        return None
    try:
        try:
            from defusedxml.ElementTree import fromstring as _fromstring
        except ImportError:  # 仅 D1 裸单测环境：DOCTYPE/ENTITY 已在上方被拒
            from xml.etree.ElementTree import fromstring as _fromstring  # noqa: S314

        return _fromstring(data)  # noqa: S314 —— defusedxml 优先；降级分支已拒 DTD/ENTITY
    except ET.ParseError:
        return None


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _xml_texts_by(root: ET.Element | None, local_name: str) -> list[str]:
    if root is None:
        return []
    return [(el.text or "") for el in root.iter() if _local_name(el.tag) == local_name]


def _xml_paragraphs(root: ET.Element | None, paragraph_tag: str, text_tag: str) -> str:
    """按段落聚合文字（docx w:p/w:t、pptx a:p/a:t）。"""
    if root is None:
        return ""
    lines: list[str] = []
    for para in root.iter():
        if _local_name(para.tag) != paragraph_tag:
            continue
        text = "".join(
            (el.text or "")
            for el in para.iter()
            if _local_name(el.tag) == text_tag
        ).strip()
        if text:
            lines.append(text)
    return "\n".join(lines)


def _zip_limits_ok(infos: list[zipfile.ZipInfo]) -> bool:
    """条目数 / 解压总量 / 压缩比三重上限，任一超标即整包拒。"""
    if len(infos) > _MAX_ZIP_ENTRIES:
        return False
    if sum(info.file_size for info in infos) > _MAX_ZIP_TOTAL_BYTES:
        return False
    for info in infos:
        if info.file_size <= 0:
            continue  # 空成员（stored 时 compress_size 也为 0）不参与比值
        if info.compress_size == 0:
            return False  # 声称有内容却零压缩字节：畸形/伪造条目
        if info.file_size / info.compress_size > _MAX_ZIP_RATIO:
            return False
    return True


def _read_zip_member(zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> bytes:
    """分块读成员（不再 zf.read 一次性解压），单成员硬顶 _MAX_ZIP_MEMBER_BYTES。"""
    out = bytearray()
    try:
        with zf.open(info) as reader:
            while len(out) < _MAX_ZIP_MEMBER_BYTES:
                block = reader.read(min(_ZIP_READ_CHUNK, _MAX_ZIP_MEMBER_BYTES - len(out)))
                if not block:
                    break
                out.extend(block)
    except (zipfile.BadZipFile, RuntimeError, EOFError, OSError, zlib.error):
        return bytes(out)
    return bytes(out)


def _xlsx_text(zf: zipfile.ZipFile, names: list[str]) -> str:
    shared: list[str] = []
    shared_name = next(
        (n for n in names if n.lower().endswith("xl/sharedstrings.xml")), None
    )
    if shared_name:
        root = _xml_root(_read_zip_member(zf, zf.getinfo(shared_name)))
        for item in root.iter() if root is not None else ():
            if _local_name(item.tag) == "si":
                shared.append(
                    "".join(_xml_texts_by(item, "t")).strip()
                )
    sheet_names = [
        n for n in names if n.lower().startswith("xl/worksheets/") and n.lower().endswith(".xml")
    ]
    lines: list[str] = []
    for name in sheet_names[:20]:
        root = _xml_root(_read_zip_member(zf, zf.getinfo(name)))
        if root is None:
            continue
        for cell in root.iter():
            if _local_name(cell.tag) != "c":
                continue
            cell_type = cell.attrib.get("t", "")
            value = "".join(_xml_texts_by(cell, "v")).strip()
            if cell_type == "s" and value.isdigit() and int(value) < len(shared):
                value = shared[int(value)]
            elif cell_type == "inlineStr":
                value = "".join(_xml_texts_by(cell, "t")).strip()
            if value:
                lines.append(value)
    return "\n".join(lines)


def _zip_text(data: bytes) -> str:
    """普通 zip 内 txt/md/csv 正文（条目/总量/单件/压缩比四重上限）。"""
    if not zipfile.is_zipfile(io.BytesIO(data)):
        return ""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            if not _zip_limits_ok(infos):
                return ""
            chunks: list[str] = []
            for info in infos:
                if info.filename.lower().endswith((".txt", ".md", ".csv")):
                    raw = _read_zip_member(zf, info)
                    text = _bytes_to_text(raw).strip()
                    if text:
                        chunks.append(f"[{info.filename}]\n{text}")
                if len(chunks) >= 10:
                    break
            return "\n".join(chunks)[:MAX_EXTRACT_CHARS]
    except (zipfile.BadZipFile, RuntimeError):
        return ""


def extract_office_text(data: bytes, filename: str) -> str:
    """Office 正文抽取：生产用 python-docx/openpyxl/python-pptx，缺失时手写降级。

    安全边界：宏/外链文件只作普通 ZIP 条目读取（不执行、不发网络请求），
    XML 解析先拒 DOCTYPE/ENTITY；ZIP 四重上限同样适用。
    """
    ext = Path(filename or "").suffix.lower()
    if ext == ".csv":
        # 纵深防御：即便恶意文件绕过收件嗅探（如历史库存），也不让脚本进正文。
        if text_markup_detected(data):
            return ""
        return _bytes_to_text(data[:MAX_EXTRACT_CHARS])
    if not zipfile.is_zipfile(io.BytesIO(data)):
        # .doc/.xls/.ppt 是 OLE 复合文档，标准库无法可靠抽取；不猜、不编正文
        return ""

    def _collector() -> tuple[list[str], Any]:
        parts: list[str] = []
        seen: set[str] = set()

        def add(text: str) -> None:
            cleaned = (text or "").strip()
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                parts.append(cleaned)

        return parts, add

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            if not _zip_limits_ok(infos):
                return ""
            names = [info.filename for info in infos]
            lower = [n.lower() for n in names]

            if "word/document.xml" in lower:
                parts, add = _collector()
                for name in names:
                    low = name.lower()
                    if not (low.startswith("word/") and low.endswith(".xml")):
                        continue
                    if not ("document" in low or "header" in low or "footer" in low):
                        continue
                    add(_xml_paragraphs(_xml_root(_read_zip_member(zf, zf.getinfo(name))), "p", "t"))
                # python-docx：表格、页眉页脚（宏不执行）
                document_cls = _load_docx_document()
                if document_cls is not None:
                    try:
                        document = document_cls(io.BytesIO(data))
                        for paragraph in document.paragraphs:
                            add(paragraph.text)
                        for table in document.tables:
                            for row in table.rows:
                                add("\t".join(cell.text for cell in row.cells))
                        for section in document.sections:
                            for paragraph in section.header.paragraphs:
                                add(paragraph.text)
                            for paragraph in section.footer.paragraphs:
                                add(paragraph.text)
                    except Exception:  # noqa: BLE001, S110 —— 库解析失败走手写结果
                        pass
                # 脚注/批注：手写安全 XML（DOCTYPE/ENTITY 已在 _xml_root 拒绝）
                for auxiliary in ("word/footnotes.xml", "word/comments.xml"):
                    if auxiliary in lower:
                        add(
                            _xml_paragraphs(
                                _xml_root(_read_zip_member(zf, zf.getinfo(auxiliary))), "p", "t"
                            )
                        )
                return "\n".join(parts)[:MAX_EXTRACT_CHARS]

            if any(n.startswith("ppt/slides/") and n.endswith(".xml") for n in lower):
                parts, add = _collector()
                for name in names:
                    if name.lower().startswith("ppt/slides/") and name.lower().endswith(".xml"):
                        add(_xml_paragraphs(_xml_root(_read_zip_member(zf, zf.getinfo(name))), "p", "t"))
                # python-pptx：形状文字 + 演讲者备注
                presentation_cls = _load_pptx_presentation()
                if presentation_cls is not None:
                    try:
                        presentation = presentation_cls(io.BytesIO(data))
                        for slide in presentation.slides:
                            for shape in slide.shapes:
                                if shape.has_text_frame:
                                    add(shape.text_frame.text)
                            if slide.has_notes_slide:
                                add(slide.notes_slide.notes_text_frame.text)
                    except Exception:  # noqa: BLE001, S110 —— 库解析失败走手写结果
                        pass
                return "\n".join(parts)[:MAX_EXTRACT_CHARS]

            if "xl/sharedstrings.xml" in lower or "xl/workbook.xml" in lower:
                # openpyxl：日期序列号还原为 ISO 日期；keep_links=False 不解析外链
                workbook_cls = _load_openpyxl_workbook()
                if workbook_cls is not None:
                    try:
                        workbook = workbook_cls(io.BytesIO(data), data_only=True, keep_links=False)
                        lines: list[str] = []
                        for sheet in workbook.worksheets[:20]:
                            for row in sheet.iter_rows():
                                for cell in row:
                                    value = cell.value
                                    if value is None:
                                        continue
                                    if hasattr(value, "isoformat"):
                                        value = value.isoformat()
                                    item = str(value).strip()
                                    if item:
                                        lines.append(item)
                        result = "\n".join(lines)[:MAX_EXTRACT_CHARS]
                        if result:
                            return result
                    except Exception:  # noqa: BLE001, S110 —— 库解析失败走手写结果
                        pass
                return _xlsx_text(zf, names)[:MAX_EXTRACT_CHARS]

            # 普通 zip 被误判成 Office（无 OOXML 主部件）→ 回退 ZIP 分类抽正文
            return _zip_text(data)[:MAX_EXTRACT_CHARS]
    except (zipfile.BadZipFile, RuntimeError, KeyError, OSError):
        return ""


def extract_text_with_status(kind: str, data: bytes, filename: str = "") -> tuple[str, str]:
    """抽正文 + 状态标记（供 handler 落 extra.extract_status / extract_detail）。

    统一守卫下沉到这一层：上传同步路径与 worker 异步重抽（PDF/DOCX/PPTX/XLSX/
    ZIP 等所有 kind）都经过此处，命中 HTML/JS 标记即空正文 + 空文本层状态，
    杜绝「上传挡住、worker 又写回脚本」的第二道闸绕过。
    """
    if kind == KIND_PDF:
        body, detail = extract_pdf_text_with_status(data)
    else:
        body = extract_text(kind, data, filename)
        detail = STATUS_EXTRACTED if body else STATUS_EMPTY_TEXT_LAYER
    if body and text_markup_detected(body.encode("utf-8")):
        return "", STATUS_EMPTY_TEXT_LAYER
    return body, detail


def extract_text(kind: str, data: bytes, filename: str = "") -> str:
    """按 file_kind 抽正文；图片/音频/视频无正文 → 空串（由元数据兜底）。"""
    if kind == KIND_PDF:
        return extract_pdf_text(data)
    if kind == KIND_OFFICE:
        return extract_office_text(data, filename)
    if kind == KIND_TEXT:
        # 与收件嗅探同一守卫：脚本垫在抽取窗口之后/跨边界都不进 content.text。
        if text_markup_detected(data):
            return ""
        return _bytes_to_text(data[:MAX_EXTRACT_CHARS])
    if kind == KIND_ZIP:
        return _zip_text(data)
    if kind in (KIND_IMAGE, KIND_AUDIO, KIND_VIDEO):
        return ""
    return ""


def _metadata_parts(
    kind: str,
    file_name: str,
    mime: str,
    extra: dict[str, Any] | None,
    taken_at: Any,
) -> list[str]:
    """拼可检索元数据片段：文件名 + 类型 + MIME + 备注（人物/时间/情绪）。"""
    parts: list[str] = []
    if file_name:
        parts.append(file_name)
    if kind:
        parts.append(f"类型:{kind}")
    if mime:
        parts.append(f"MIME:{mime}")
    details = extra if isinstance(extra, dict) else {}
    for key in ("remark", "people", "emotion", "description"):
        value = details.get(key)
        if isinstance(value, (str, int, float)) and str(value).strip():
            parts.append(str(value).strip())
    if taken_at is not None:
        parts.append(f"时间:{taken_at.isoformat() if hasattr(taken_at, 'isoformat') else taken_at}")
    return parts


def build_metadata_text(content: Any) -> str:
    """Content ORM（或任意同名字段对象）→ 元数据可检索文本。"""
    parts = _metadata_parts(
        kind=str(getattr(content, "file_kind", None) or ""),
        file_name=str(getattr(content, "file_name", None) or ""),
        mime=str(getattr(content, "mime", None) or ""),
        extra=getattr(content, "extra", None),
        taken_at=None,
    )
    # remark 是 contents 独立列（不在 extra 里）；worker 二次抽取必须带上，
    # 否则无正文类型（图/音/视）的人物/时间/情绪会在管线跑完后丢失、搜不到。
    remark = getattr(content, "remark", None)
    if remark and str(remark).strip():
        parts.append(str(remark).strip())
    taken = getattr(content, "taken_at", None)
    if taken is not None:
        parts.append(f"时间:{taken.isoformat() if hasattr(taken, 'isoformat') else taken}")
    return "；".join(parts)


def build_search_text(
    kind: str,
    data: bytes,
    filename: str,
    *,
    file_name: str = "",
    mime: str = "",
    extra: dict[str, Any] | None = None,
    taken_at: Any = None,
) -> str:
    """上传端点同步生成入库正文：抽出的正文 + 元数据；两者都进检索。

    第二道闸：正文入检索前再扫一次 HTML/JS 标记。第一道在 extract_text/
    detect_file_kind（收件全量复判），这里防止抽取层将来被改坏或被绕过时
    脚本仍进 content.text；只丢正文，文件名等元数据保留可检索。
    """
    body = extract_text(kind, data, filename).strip()
    if body and text_markup_detected(body.encode("utf-8")):
        body = ""
    metadata = "；".join(_metadata_parts(kind, file_name or filename, mime, extra, taken_at))
    combined = f"{body}\n{metadata}" if body and metadata else body or metadata
    return combined[:MAX_EXTRACT_CHARS]
