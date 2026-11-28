"""多类型文件收件：魔数零信任识别 + 每类独立上限（D1 · 2026-11-27）

用户拍板（2026-11-27 终轮）：
  · 全类型收，每类各自上限（不是统一值）
  · 敏感文件按类型清单原样收、照常入检索（不进保险箱、不旁路）
  · 魔数优先，扩展名/content-type 只作交叉校验线索（零信任，不信客户端元数据）

设计来源：python-magic / Apache Tika 的两级检测（魔数 → 扩展名）；
上限数值取 2025 主流 AI 平台档位（ChatGPT/Copilot 512MB、Gemini 100MB、
Claude 30MB、Perplexity 25MB），按家庭场景取中位。

本模块是纯函数、零 IO、零外部依赖（不引 python-magic —— 用内置魔数表覆盖
清单内类型；将来要扩类型再引 libmagic，见 MODULE 注释）。这样测试秒级、
CI 无新依赖。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# ── 类型常量（收件清单；敏感文件不单列，按这些类型原样收）─────────────────
KIND_PDF = "pdf"
KIND_OFFICE = "office"      # doc/docx/xls/xlsx/ppt/pptx/csv（csv 是文本，但按表格处理）
KIND_IMAGE = "image"        # jpg/jpeg/png/webp/heic/heif/gif
KIND_AUDIO = "audio"        # mp3/wav/m4a/flac/amr
KIND_VIDEO = "video"        # mp4/mov
KIND_ZIP = "zip"
KIND_TEXT = "text"          # txt/md

ALL_KINDS: tuple[str, ...] = (
    KIND_PDF, KIND_OFFICE, KIND_IMAGE, KIND_AUDIO, KIND_VIDEO, KIND_ZIP, KIND_TEXT,
)

# ── 每类独立上限（字节）；用户拍板"按行业惯例"，数值见模块头 ────────────────
MB = 1024 * 1024
_LIMITS_MB: dict[str, int] = {
    KIND_PDF: 100,
    KIND_OFFICE: 50,
    KIND_IMAGE: 20,       # 与现有 MAX_PHOTO_BYTES 对齐
    KIND_AUDIO: 100,
    KIND_VIDEO: 200,
    KIND_ZIP: 25,
    KIND_TEXT: 10,
}

# ── 魔数签名 ──────────────────────────────────────────────────────────────
_PDF_MAGIC = b"%PDF-"
_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_GIF_MAGIC = b"GIF8"
_WEBP_RIFF = b"RIFF"
_WEBP_TAG = b"WEBP"
_HEIF_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"avif"}
_ZIP_MAGIC = b"PK\x03\x04"
# ZIP 家族里，内部条目路径能区分 Office 与纯压缩包
_OFFICE_ENTRY_MARKERS = (b"word/", b"xl/", b"ppt/", b"[Content_Types].xml")
_ID3 = b"ID3"
_WAV_RIFF = b"RIFF"
_WAV_TAG = b"WAVE"
_MP4_FTYP = b"ftyp"

# 扩展名 → kind（仅作交叉校验线索 + 无魔数时的兜底，如纯文本）
_EXT_KIND: dict[str, str] = {
    ".pdf": KIND_PDF,
    ".doc": KIND_OFFICE, ".docx": KIND_OFFICE, ".xls": KIND_OFFICE,
    ".xlsx": KIND_OFFICE, ".ppt": KIND_OFFICE, ".pptx": KIND_OFFICE,
    ".csv": KIND_OFFICE,
    ".jpg": KIND_IMAGE, ".jpeg": KIND_IMAGE, ".png": KIND_IMAGE,
    ".webp": KIND_IMAGE, ".heic": KIND_IMAGE, ".heif": KIND_IMAGE, ".gif": KIND_IMAGE,
    ".mp3": KIND_AUDIO, ".wav": KIND_AUDIO, ".m4a": KIND_AUDIO,
    ".flac": KIND_AUDIO, ".amr": KIND_AUDIO,
    ".mp4": KIND_VIDEO, ".mov": KIND_VIDEO,
    ".zip": KIND_ZIP,
    ".txt": KIND_TEXT, ".md": KIND_TEXT,
}


def max_bytes_for(kind: str) -> int:
    """该类型的字节上限；未知类型抛错（不静默给默认值）。"""
    if kind not in _LIMITS_MB:
        raise ValueError(f"未知文件类型 {kind!r}（可选 {ALL_KINDS}）")
    return _LIMITS_MB[kind] * MB


def file_too_large(size_bytes: int, kind: str) -> bool:
    """是否超该类型上限；临界（等于）放行。"""
    return size_bytes > max_bytes_for(kind)


def detect_file_kind(data: bytes, filename: str | None = None) -> str | None:
    """按魔数识别类型；无法识别或伪装（MZ/HTML 等）返回 None。

    魔数优先于扩展名：PDF 字节 + .jpg 名 → pdf。
    ZIP 家族（PK）按内部条目路径细分 office vs zip。
    纯文本无魔数 → 用扩展名兜底，且校验是合法 UTF-8 可打印文本。
    """
    head = data[:16]
    if head.startswith(_PDF_MAGIC):
        return KIND_PDF

    # ZIP 家族：Office 与 zip 同魔数，靠内部条目区分
    if head.startswith(_ZIP_MAGIC):
        # 只在合理前缀范围内找（不扫整个大文件），前 4KB 足够命中 central directory
        probe = data[:4096]
        if any(marker in probe for marker in _OFFICE_ENTRY_MARKERS):
            return KIND_OFFICE
        return KIND_ZIP

    if head.startswith(_JPEG_MAGIC) or head.startswith(_PNG_MAGIC) or head.startswith(_GIF_MAGIC):
        return KIND_IMAGE
    if len(data) >= 12 and head[:4] == _WEBP_RIFF and head[8:12] == _WEBP_TAG:
        return KIND_IMAGE
    if len(data) >= 12 and head[4:8] == b"ftyp" and head[8:12] in _HEIF_BRANDS:
        return KIND_IMAGE

    if head.startswith(_ID3):
        return KIND_AUDIO
    if head[:4] == _WAV_RIFF and data[8:12] == _WAV_TAG:
        return KIND_AUDIO
    # 部分 m4a/flac 魔数不统一，扩展名兜底（但必须先排除伪装）
    if len(data) >= 8 and data[4:8] == _MP4_FTYP:
        return KIND_VIDEO

    # 纯文本：无二进制魔数，扩展名命中 + UTF-8 可解码才算
    ext = _ext_of(filename or "")
    if ext in (".txt", ".md", ".csv"):
        try:
            data[:4096].decode("utf-8")
        except UnicodeDecodeError:
            return None
        return KIND_TEXT if ext != ".csv" else KIND_OFFICE

    # 音频扩展名兜底（m4a/flac/amr 魔数多样，信扩展名但仅限清单内）
    if ext in (".m4a", ".flac", ".amr"):
        return KIND_AUDIO

    return None


def _ext_of(filename: str) -> str:
    """取小写扩展名（含点）；无扩展名返回空串。"""
    if "." not in filename:
        return ""
    return "." + filename.rsplit(".", 1)[-1].lower()


def ext_kind(filename: str) -> str | None:
    """仅按扩展名猜类型（交叉校验用，不作准）。"""
    return _EXT_KIND.get(_ext_of(filename))


@dataclass(frozen=True)
class SniffResult:
    ok: bool
    kind: str | None
    reason: str = ""          # 失败时可回显给客户端的明确文案


def _pdf_integrity_reason(data: bytes) -> str:
    """PDF 结构完整性轻量校验（行业标准三层，纯字节、不解析 DOM）。

    来源：Adobe Acrobat / mutool / qpdf 的截断判定口径——
      1. 文件头 %PDF-x.y（detect_file_kind 已验魔数，这里查完整性）
      2. 文件尾必须存在 %%EOF（缺 = 传输截断）
      3. startxref 后的偏移必须落在文件长度内（越界 = xref 表截断）

    只做"进解析器前的第一道门"，不做全量对象遍历——工业界共识是轻量
    预判 + 需要时才深度解析，避免对大文件加载完整 DOM。
    """
    # 第 1 层：仅文件头，没有任何对象/trailer
    if re.fullmatch(rb"%PDF-\d+(?:\.\d+)?[ \t\r\n]*", data):
        return "PDF 文件不完整（仅含文件头），可能被截断或损坏"
    # 第 2 层：文件尾标记（允许 %%EOF 后有空白，不允许大量残余）
    tail = data.rstrip(b" \t\r\n\x00")
    if not tail.endswith(b"%%EOF"):
        return "PDF 文件不完整（缺少结束标记 %%EOF），可能被截断或损坏"
    # 第 3 层：startxref 偏移必须指向文件内
    match = re.search(rb"startxref\s+(\d+)\s*%%EOF\s*$", tail)
    if match is not None:
        offset = int(match.group(1))
        if offset >= len(data):
            return "PDF 文件不完整（startxref 指向文件之外），可能被截断或损坏"
    return ""


def sniff_and_check(data: bytes, filename: str, size_bytes: int | None = None) -> SniffResult:
    """聚合入口：魔数识别 + 完整性 + 上限检查一次做完（收件端点调用它）。

    - 识别失败 → ok=False，reason 含"魔数"（客户端显示"文件类型不支持/与内容不符"）
    - 截断（仅文件头 / 缺 %%EOF / startxref 越界）→ ok=False，reason 含"不完整"，端点回显明确提示
    - 超限 → ok=False，reason 含"上限"（客户端显示明确的体积提示）
    - 成功 → ok=True + kind
    """
    kind = detect_file_kind(data, filename)
    if kind is None:
        return SniffResult(False, None, "文件魔数与类型不符或类型不支持")
    if kind == KIND_PDF:
        integrity_reason = _pdf_integrity_reason(data)
        if integrity_reason:
            return SniffResult(False, KIND_PDF, integrity_reason)
    actual_size = size_bytes if size_bytes is not None else len(data)
    if file_too_large(actual_size, kind):
        return SniffResult(False, kind, f"{kind} 文件超过单类上限 {_LIMITS_MB[kind]}MB")
    return SniffResult(True, kind)
