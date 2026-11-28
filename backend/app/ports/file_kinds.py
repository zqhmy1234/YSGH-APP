"""L2 纯契约逻辑：多类型文件魔数识别与上限（A1 收编 · 2026-11-28）

从 `app/services/file_kinds.py` 原样搬入 L2（零逻辑改写）；services 模块只保留
兼容 re-export。

多类型文件收件：魔数零信任识别 + 每类独立上限（D1 · 2026-11-27）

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

__all__ = [
    "ALL_KINDS",
    "KIND_AUDIO",
    "KIND_IMAGE",
    "KIND_OFFICE",
    "KIND_PDF",
    "KIND_TEXT",
    "KIND_VIDEO",
    "KIND_ZIP",
    "MB",
    "SNIFF_BAD_MAGIC",
    "SNIFF_OK",
    "SNIFF_TOO_LARGE",
    "SNIFF_TRUNCATED",
    "SniffResult",
    "detect_file_kind",
    "ext_kind",
    "file_too_large",
    "max_bytes_for",
    "sniff_and_check",
    "sniff_for_cap",
    "text_markup_detected",
]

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

# ── SniffResult 结构化结果码（端点据此判 413/422，不再靠中文子串）──────────
SNIFF_OK = "OK"
SNIFF_TOO_LARGE = "TOO_LARGE"
SNIFF_BAD_MAGIC = "BAD_MAGIC"
SNIFF_TRUNCATED = "TRUNCATED"

# ── 魔数签名 ──────────────────────────────────────────────────────────────
_PDF_MAGIC = b"%PDF-"
_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_GIF_MAGIC = b"GIF8"
_WEBP_RIFF = b"RIFF"
_WEBP_TAG = b"WEBP"
_HEIF_BRANDS = {b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1", b"avif"}
_ISO_BMFF_FTYP = b"ftyp"
# ISO-BMFF major brand：M4A/M4B 是纯音频，其余（isom/mp41/avc1/...）按视频
_AUDIO_BRANDS = {b"M4A ", b"M4B "}
_ZIP_MAGIC = b"PK\x03\x04"
_ZIP_EOCD = b"PK\x05\x06"
_ZIP_CENTRAL = b"PK\x01\x02"
_EOCD_MAX_TAIL = 22 + 0xFFFF  # EOCD 固定 22 字节 + 最大 64 KiB ZIP 注释
_CENTRAL_MAX_BYTES = 4 * 1024 * 1024  # central directory 扫描上限（防 DoS）
# 真正的 OOXML 主部件；只在 central directory 里认，local header 不作唯一判据
_OFFICE_MAIN_PARTS = {
    "word/document.xml",
    "xl/workbook.xml",
    "xl/sharedstrings.xml",
    "ppt/presentation.xml",
}
_ID3 = b"ID3"
_WAV_RIFF = b"RIFF"
_WAV_TAG = b"WAVE"
_FLAC_MAGIC = b"fLaC"
_AMR_MAGICS = (b"#!AMR-WB\n", b"#!AMR\n", b"#!AMR")
# 纯文本伪装标记：可 UTF-8/GB18030 解码，但含 HTML/JS 特征的一律拒
_TEXT_MARKUP_MARKERS = (
    "<script", "<html", "<!doctype", "<iframe", "javascript:", "onerror=", "onload=",
)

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


def _zip_entry_names(data: bytes) -> list[str] | None:
    """从尾部 EOCD 定位 central directory，返回真实条目名；无合法 EOCD → None。

    central directory 在**文件尾部**（不是头部）：local header 里的 `word/` 字样
    可被任意普通 zip 伪造，不能作为 Office 判据。注释长度自洽校验防止签名
    出现在注释中被误认。
    """
    tail = data[max(0, len(data) - _EOCD_MAX_TAIL):]
    search_end = len(tail)
    while True:
        pos = tail.rfind(_ZIP_EOCD, 0, search_end)
        if pos < 0:
            return None
        candidate = tail[pos:]
        if len(candidate) >= 22:
            comment_len = int.from_bytes(candidate[20:22], "little")
            if comment_len == len(candidate) - 22:
                break
        search_end = pos

    directory_offset = int.from_bytes(candidate[16:20], "little")
    directory_size = int.from_bytes(candidate[12:16], "little")
    if directory_size == 0 or directory_size > _CENTRAL_MAX_BYTES:
        return []
    directory = data[directory_offset:directory_offset + directory_size]
    names: list[str] = []
    index = 0
    while index + 46 <= len(directory):
        if directory[index:index + 4] != _ZIP_CENTRAL:
            break
        name_len = int.from_bytes(directory[index + 28:index + 30], "little")
        extra_len = int.from_bytes(directory[index + 30:index + 32], "little")
        entry_comment_len = int.from_bytes(directory[index + 32:index + 34], "little")
        raw_name = directory[index + 46:index + 46 + name_len]
        if not raw_name:
            break
        try:
            names.append(raw_name.decode("utf-8"))
        except UnicodeDecodeError:
            names.append(raw_name.decode("latin-1", errors="replace"))
        index += 46 + name_len + extra_len + entry_comment_len
    return names


def _is_office_zip(names: list[str] | None) -> bool:
    """central directory 中存在真实 OOXML 主部件才算 Office。"""
    if not names:
        return False
    lowered = {name.lower().lstrip("/") for name in names}
    return bool(lowered & _OFFICE_MAIN_PARTS)


def _is_mp3_frame_sync(data: bytes) -> bool:
    """MPEG 音频帧同步校验：11-bit sync + 合法版本/层/码率字段。"""
    if len(data) < 4 or data[0] != 0xFF:
        return False
    # UTF-16 LE BOM (FF FE) 的字节形状与 MPEG 帧头相似，必须先排除
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return False
    second, third = data[1], data[2]
    if (second & 0xE0) != 0xE0:          # 11 位同步头必须全 1
        return False
    if ((second >> 3) & 0x03) == 0x01:   # version=01 为保留值
        return False
    if ((second >> 1) & 0x03) == 0x00:   # layer=00 为保留值
        return False
    if ((third >> 4) & 0x0F) in (0x00, 0x0F):  # 码率索引 0000/1111 非法
        return False
    return True


def _decode_text(raw: bytes) -> str | None:
    """与抽取层一致的编码降级链：UTF-8(sig) → GB18030 → UTF-16(BOM)。"""
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        try:
            return raw.decode("utf-16")
        except UnicodeDecodeError:
            return None
    for encoding in ("utf-8-sig", "gb18030"):
        # 末尾多字节字符可能被截断（尤其头部嗅探只截 4KB）：逐字节回退重试。
        for end in (len(raw), len(raw) - 1, len(raw) - 2, len(raw) - 3):
            if end <= 0:
                break
            try:
                return raw[:end].decode(encoding)
            except UnicodeDecodeError:
                continue
    return None


def _contains_markup(text: str) -> bool:
    """HTML/JS 标记检测：输入是**完整**解码文本，不是固定窗口切片。"""
    lowered = text.lower()
    return any(marker in lowered for marker in _TEXT_MARKUP_MARKERS)


def text_markup_detected(data: bytes) -> bool:
    """公开守卫：完整字节流里是否藏 HTML/JS 标记（供抽取层二次复扫）。

    不能只看前 N 字节——脚本可垫在窗口之后或跨窗口边界；文本类上限仅 10MB
    （csv 归 office 50MB），全量解码是线性成本，远小于把脚本喂给模型的危害。
    """
    text = _decode_text(data)
    return text is not None and _contains_markup(text)


def _is_plain_text_sample(text: str) -> bool:
    """GB18030 几乎能解任意字节，需再验可打印比例，防二进制伪装成文本。"""
    sample = text[:4096]
    if not sample.strip():
        return False
    control = sum(1 for ch in sample if ord(ch) < 32 and ch not in "\r\n\t")
    return control / len(sample) < 0.02


def detect_file_kind(data: bytes, filename: str | None = None) -> str | None:
    """按魔数识别类型；无法识别或伪装（MZ/HTML 等）返回 None。

    魔数优先于扩展名：PDF 字节 + .jpg 名 → pdf。
    ZIP 家族（PK）解析尾部 central directory 细分 office vs zip。
    纯文本无魔数 → 扩展名命中 + 编码降级链 + 非 HTML/JS 标记才算；
    m4a/flac/amr 无真实魔数一律拒（零信任，不信扩展名）。
    """
    head = data[:16]
    if head.startswith(_PDF_MAGIC):
        return KIND_PDF

    if head.startswith(_ZIP_MAGIC):
        return KIND_OFFICE if _is_office_zip(_zip_entry_names(data)) else KIND_ZIP

    if head.startswith(_JPEG_MAGIC) or head.startswith(_PNG_MAGIC) or head.startswith(_GIF_MAGIC):
        return KIND_IMAGE
    if len(data) >= 12 and head[:4] == _WEBP_RIFF and head[8:12] == _WEBP_TAG:
        return KIND_IMAGE
    if len(data) >= 12 and head[4:8] == _ISO_BMFF_FTYP:
        brand = head[8:12]
        if brand in _HEIF_BRANDS:
            return KIND_IMAGE
        if brand in _AUDIO_BRANDS:
            return KIND_AUDIO
        return KIND_VIDEO

    if head.startswith(_ID3) or head.startswith(_FLAC_MAGIC):
        return KIND_AUDIO
    if any(head.startswith(magic) for magic in _AMR_MAGICS):
        return KIND_AUDIO
    if head[:4] == _WAV_RIFF and len(data) >= 12 and data[8:12] == _WAV_TAG:
        return KIND_AUDIO
    if _is_mp3_frame_sync(data):
        return KIND_AUDIO

    ext = _ext_of(filename or "")
    if ext in (".txt", ".md", ".csv"):
        # 全量解码 + 全量标记扫描：QA 回归的 4KB 后脚本/跨边界标签必须全拒。
        # 只喂 4KB 头部的 sniff_for_cap 仍走这里，但端点完整读取后会再判一次。
        text = _decode_text(data)
        if text is None or not _is_plain_text_sample(text) or _contains_markup(text):
            return None
        return KIND_OFFICE if ext == ".csv" else KIND_TEXT

    # 无扩展名兜底：音频/视频等二进制必须有真实魔数。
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
    reason: str = ""          # 失败时可回显给客户端的明确文案（文案保持不变）
    code: str = SNIFF_OK      # 结构化结果码：端点据此判 413/422，不再解析中文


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
        return SniffResult(False, None, "文件魔数与类型不符或类型不支持", SNIFF_BAD_MAGIC)
    if kind == KIND_PDF:
        integrity_reason = _pdf_integrity_reason(data)
        if integrity_reason:
            return SniffResult(False, KIND_PDF, integrity_reason, SNIFF_TRUNCATED)
    actual_size = size_bytes if size_bytes is not None else len(data)
    if file_too_large(actual_size, kind):
        return SniffResult(
            False, kind, f"{kind} 文件超过单类上限 {_LIMITS_MB[kind]}MB", SNIFF_TOO_LARGE
        )
    return SniffResult(True, kind, "", SNIFF_OK)


def sniff_for_cap(data: bytes, filename: str) -> SniffResult:
    """流式收件的头部嗅探：只识别类型，跳过需完整文件的 PDF 完整性校验。

    端点先读 4 KiB 调本函数决定该类读取上限，读完后再用 sniff_and_check 做
    完整性 + 真实上限复核。ZIP 魔数此时无法区分 Office，调用方取两类上限
    较大值作为流式读取上限。
    """
    kind = detect_file_kind(data, filename)
    if kind is None:
        return SniffResult(False, None, "文件魔数与类型不符或类型不支持", SNIFF_BAD_MAGIC)
    return SniffResult(True, kind, "", SNIFF_OK)
