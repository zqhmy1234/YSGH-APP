"""多类型文件正文抽取（D1 · 2026-11-27）——纯函数、零外部依赖。

为什么不用 pypdf/python-docx：本仓 requirements 没有它们，且 CI 的 D1 单测在
`uv run --with pytest`（裸环境）里跑，只能依赖标准库。这里用
PDF 内容流词法（Tj/TJ）+ OOXML 的 ZIP/XML 结构覆盖家庭场景最常见的类型：
  · PDF：FlateDecode 流解压 → Tj/TJ 字符串 → UTF-8/UTF-16/GB18030 解码
  · Office：docx（w:t）/ pptx（a:t）/ xlsx（sharedStrings + 单元格）/ csv
  · ZIP：内部 txt/md/csv 文本（有上限，防压缩炸弹）
  · 纯文本：UTF-8/GB18030 直读
图片/音频/视频本身没有可抽正文 → 返回空串，由 `build_metadata_text` 生成
文件名/类型/MIME/备注/时间的可检索文本（用户拍板：抽不出正文也要能搜到）。

安全：XML 先拒绝 DOCTYPE/ENTITY（防 billion-laughs）；ZIP 限条目数与解压总量；
所有输出截断到 MAX_EXTRACT_CHARS，不把整本 PDF 塞进向量/上下文。
"""
from __future__ import annotations

import io
import re
import zipfile
import zlib
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET

from app.services.file_kinds import (
    KIND_AUDIO,
    KIND_IMAGE,
    KIND_OFFICE,
    KIND_PDF,
    KIND_TEXT,
    KIND_VIDEO,
    KIND_ZIP,
)

MAX_EXTRACT_CHARS = 64 * 1024
_MAX_ZIP_ENTRIES = 2000
_MAX_ZIP_TOTAL_BYTES = 64 * 1024 * 1024
_MAX_ZIP_MEMBER_BYTES = 256 * 1024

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


def _text_from_content_stream(stream: bytes) -> str:
    """从 PDF 内容流提取 Tj/TJ/换行；无文本返回空串。"""
    pieces: list[str] = []
    for match in _TEXT_OP_RE.finditer(stream):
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
        else:  # Td / T* / ET → 换行，避免词黏在一起
            pieces.append("\n")
    return "".join(pieces)


def _pdf_stream_bytes(data: bytes, match: re.Match[bytes]) -> bytes:
    """按流的字典判断 FlateDecode；解压失败退回原始字节（不抛、不阻塞入库）。"""
    prefix = data[max(0, match.start() - 256) : match.start()]
    if b"/FlateDecode" in prefix:
        try:
            return zlib.decompress(match.group(1))
        except zlib.error:
            return match.group(1)
    return match.group(1)


def extract_pdf_text(data: bytes) -> str:
    """PDF 正文抽取：内容流 → Tj/TJ；失败时降级到整篇可打印串扫描。"""
    chunks: list[str] = []
    for match in _STREAM_RE.finditer(data):
        text = _text_from_content_stream(_pdf_stream_bytes(data, match)).strip()
        if text:
            chunks.append(text)
    result = "\n".join(chunks).strip()
    if result:
        return result[:MAX_EXTRACT_CHARS]
    # 降级：某些扫描件把文字放在非标准流里，扫 UTF-8 可打印段
    decoded = data.decode("utf-8", errors="ignore")
    runs = re.findall(r"[\u4e00-\u9fffA-Za-z0-9，。：；、（）\-\s]{8,}", decoded)
    return "\n".join(run.strip() for run in runs if run.strip())[:MAX_EXTRACT_CHARS]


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


def _xlsx_text(zf: zipfile.ZipFile, names: list[str]) -> str:
    shared: list[str] = []
    shared_name = next(
        (n for n in names if n.lower().endswith("xl/sharedstrings.xml")), None
    )
    if shared_name:
        root = _xml_root(zf.read(shared_name))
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
        root = _xml_root(zf.read(name))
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
    """普通 zip 内 txt/md/csv 正文（限条目/单件/总量，防压缩炸弹）。"""
    if not zipfile.is_zipfile(io.BytesIO(data)):
        return ""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            if len(infos) > _MAX_ZIP_ENTRIES:
                return ""
            if sum(info.file_size for info in infos) > _MAX_ZIP_TOTAL_BYTES:
                return ""
            chunks: list[str] = []
            for info in infos:
                if info.filename.lower().endswith((".txt", ".md", ".csv")):
                    raw = zf.read(info)
                    if len(raw) > _MAX_ZIP_MEMBER_BYTES:
                        raw = raw[:_MAX_ZIP_MEMBER_BYTES]
                    text = _bytes_to_text(raw).strip()
                    if text:
                        chunks.append(f"[{info.filename}]\n{text}")
                if len(chunks) >= 10:
                    break
            return "\n".join(chunks)[:MAX_EXTRACT_CHARS]
    except (zipfile.BadZipFile, RuntimeError):
        return ""


def extract_office_text(data: bytes, filename: str) -> str:
    """Office 正文抽取：docx/pptx/xlsx 走 OOXML，csv 直读；老二进制格式留空。"""
    ext = Path(filename or "").suffix.lower()
    if ext == ".csv":
        return _bytes_to_text(data[:MAX_EXTRACT_CHARS])
    if not zipfile.is_zipfile(io.BytesIO(data)):
        # .doc/.xls/.ppt 是 OLE 复合文档，标准库无法可靠抽取；不猜、不编正文
        return ""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            infos = zf.infolist()
            if len(infos) > _MAX_ZIP_ENTRIES:
                return ""
            if sum(info.file_size for info in infos) > _MAX_ZIP_TOTAL_BYTES:
                return ""
            names = [info.filename for info in infos]
            lower = [n.lower() for n in names]
            if "word/document.xml" in lower:
                parts: list[str] = []
                for name in names:
                    low = name.lower()
                    if not (low.startswith("word/") and low.endswith(".xml")):
                        continue
                    if not ("document" in low or "header" in low or "footer" in low):
                        continue
                    parts.append(_xml_paragraphs(_xml_root(zf.read(name)), "p", "t"))
                return "\n".join(p for p in parts if p)[:MAX_EXTRACT_CHARS]
            if any(n.startswith("ppt/slides/") and n.endswith(".xml") for n in lower):
                parts = []
                for name in names:
                    if name.lower().startswith("ppt/slides/") and name.lower().endswith(".xml"):
                        parts.append(_xml_paragraphs(_xml_root(zf.read(name)), "p", "t"))
                return "\n".join(p for p in parts if p)[:MAX_EXTRACT_CHARS]
            if "xl/sharedstrings.xml" in lower:  # lower 已小写，勿用驼峰比较
                return _xlsx_text(zf, names)[:MAX_EXTRACT_CHARS]
            return ""
    except (zipfile.BadZipFile, RuntimeError, KeyError):
        return ""


def extract_text(kind: str, data: bytes, filename: str = "") -> str:
    """按 file_kind 抽正文；图片/音频/视频无正文 → 空串（由元数据兜底）。"""
    if kind == KIND_PDF:
        return extract_pdf_text(data)
    if kind == KIND_OFFICE:
        return extract_office_text(data, filename)
    if kind == KIND_TEXT:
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
    """上传端点同步生成入库正文：抽出的正文 + 元数据；两者都进检索。"""
    body = extract_text(kind, data, filename).strip()
    metadata = "；".join(_metadata_parts(kind, file_name or filename, mime, extra, taken_at))
    combined = f"{body}\n{metadata}" if body and metadata else body or metadata
    return combined[:MAX_EXTRACT_CHARS]
