"""多类型文件收件地基：魔数零信任识别 + 每类独立上限（D1 · 2026-11-27）

用户拍板：全类型收、每类各自上限、敏感文件按类型原样收且可检索。
本测试先用拟真语料把契约钉死，再实现 file_kinds.py。
禁占位值：每条语料带真实文件名/类型/魔数。
"""
from __future__ import annotations

import io
import zipfile

import pytest
from app.services.file_kinds import (
    KIND_AUDIO,
    KIND_IMAGE,
    KIND_OFFICE,
    KIND_PDF,
    KIND_TEXT,
    KIND_VIDEO,
    KIND_ZIP,
    SNIFF_BAD_MAGIC,
    SNIFF_OK,
    SNIFF_TOO_LARGE,
    SNIFF_TRUNCATED,
    detect_file_kind,
    file_too_large,
    max_bytes_for,
    sniff_and_check,
)


def _zip_with(*names: str) -> bytes:
    """真 ZIP（含 central directory）；旧夹具只有 local header 已不合格。"""
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, "w", zipfile.ZIP_DEFLATED) as zf:
        for name in names:
            zf.writestr(name, "placeholder")
    return bio.getvalue()


# ── 真实魔数样本（前 16 字节足够）─────────────────────────────────────────
# 完整 PDF 夹具：文件头 + 对象 + xref + startxref(偏移 9) + %%EOF。
# 必须是结构完整的真 PDF —— sniff_and_check 按行业标准校验 EOF/xref，
# 残缺夹具会被正确拒收，不该让它测"正常收件"的用例。
PDF = (
    b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\n"
    b"xref\n0 1\n0000000000 65535 f \n"
    b"trailer\n<< /Root 1 0 R /Size 1 >>\n"
    b"startxref\n9\n%%EOF\n"
)
DOCX = _zip_with("[Content_Types].xml", "word/document.xml")
XLSX = _zip_with("[Content_Types].xml", "xl/workbook.xml")
PPTX = _zip_with("[Content_Types].xml", "ppt/presentation.xml")
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 8
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8
MP3 = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\x00" * 8
WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 8
MP4 = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 8
ZIP = b"PK\x03\x04" + b"\x00" * 26  # 无 office 内部条目 → 普通 zip
TXT = "妈今天复查血压 138/86，医生说先不用加药。".encode()


@pytest.mark.unit
@pytest.mark.parametrize(
    "data, filename, expected",
    [
        (PDF, "房产证扫描件.pdf", KIND_PDF),
        (DOCX, "体检报告.docx", KIND_OFFICE),
        (XLSX, "家庭账本.xlsx", KIND_OFFICE),
        (PPTX, "小满家长会.pptx", KIND_OFFICE),
        (JPEG, "妈的近照.jpg", KIND_IMAGE),
        (PNG, "疫苗本截图.png", KIND_IMAGE),
        (MP3, "妈讲往事.m4a".replace("m4a", "mp3"), KIND_AUDIO),
        (WAV, "复查录音.wav", KIND_AUDIO),
        (MP4, "小满表演.mp4", KIND_VIDEO),
        (ZIP, "旧照片打包.zip", KIND_ZIP),
        (TXT, "备忘.txt", KIND_TEXT),
    ],
)
def test_detect_kind_by_magic(data: bytes, filename: str, expected: str) -> None:
    """魔数优先识别，不靠扩展名（扩展名只作交叉校验线索）"""
    assert detect_file_kind(data, filename) == expected


@pytest.mark.unit
def test_extension_spoof_rejected() -> None:
    """.exe 改名 .pdf → 魔数是 MZ，必须拒（零信任，不信文件名）"""
    exe_bytes = b"MZ\x90\x00\x03\x00\x00\x00" + b"\x00" * 20
    assert detect_file_kind(exe_bytes, "体检报告.pdf") is None


@pytest.mark.unit
def test_html_spoof_rejected() -> None:
    """HTML 脚本改名 .docx → 拒"""
    html = b"<!DOCTYPE html><script>alert(1)</script>" + b"\x00" * 8
    assert detect_file_kind(html, "报告.docx") is None


@pytest.mark.unit
def test_magic_wins_over_extension() -> None:
    """魔数与扩展名冲突时以魔数为准：PDF 字节 + .jpg 名 → PDF"""
    assert detect_file_kind(PDF, "看错了.jpg") == KIND_PDF


@pytest.mark.unit
@pytest.mark.parametrize(
    "kind, limit",
    [
        (KIND_PDF, 100),   # MB
        (KIND_OFFICE, 50),
        (KIND_IMAGE, 20),
        (KIND_AUDIO, 100),
        (KIND_VIDEO, 200),
        (KIND_ZIP, 25),
        (KIND_TEXT, 10),
    ],
)
def test_each_kind_has_own_limit(kind: str, limit: int) -> None:
    """每类独立上限，不是统一值（用户拍板）"""
    assert max_bytes_for(kind) == limit * 1024 * 1024


@pytest.mark.unit
def test_limit_boundary() -> None:
    """临界值：等于上限放行，超 1 字节拒绝"""
    limit = max_bytes_for(KIND_PDF)
    assert not file_too_large(limit, KIND_PDF)
    assert file_too_large(limit + 1, KIND_PDF)


@pytest.mark.unit
def test_sniff_and_check_returns_reason() -> None:
    """聚合入口：识别 + 上限一次做完，失败带可回显 reason（给客户端明确文案）"""
    ok = sniff_and_check(PDF, "房产证.pdf", len(PDF))
    assert ok.ok is True
    assert ok.kind == KIND_PDF

    spoof = sniff_and_check(b"MZ\x90\x00" + b"\x00" * 20, "报告.pdf", 24)
    assert spoof.ok is False
    assert "魔数" in spoof.reason

    huge = sniff_and_check(PDF, "超大.pdf", max_bytes_for(KIND_PDF) + 1)
    assert huge.ok is False
    assert "上限" in huge.reason


# ── 差距 1/2/3/4/5/11：先写测试，当前实现应变红 ──────────────────────────
FLAC = b"fLaC" + b"\x00" * 16
AMR_NB = b"#!AMR\n" + b"\x00" * 16
AMR_WB = b"#!AMR-WB\n" + b"\x00" * 16
# 合法 MPEG-1 Layer III 帧头：FF FB 90 00（11-bit sync + 合法版/层/码率）
MP3_FRAME = bytes([0xFF, 0xFB, 0x90, 0x00]) + b"\x00" * 32
M4A = b"\x00\x00\x00\x18ftypM4A " + b"\x00" * 8
M4B = b"\x00\x00\x00\x18ftypM4B " + b"\x00" * 8
HEIC = b"\x00\x00\x00\x18ftypheic" + b"\x00" * 8
HTML = b"<!DOCTYPE html><html><script>alert(1)</script></html>"


@pytest.mark.unit
@pytest.mark.parametrize("data, filename", [
    (HTML, "伪装录音.amr"),
    (HTML, "伪装录音.flac"),
    (HTML, "伪装录音.m4a"),
    (b"\x00\x01\x02UNKNOWNMAGIC123", "无魔数.flac"),
    (b"RANDOMBYTESNOTMAGIC", "无魔数.amr"),
])
def test_audio_extension_fallback_removed(data: bytes, filename: str) -> None:
    """差距1：无真实魔数时 .amr/.flac/.m4a 不得按扩展名放行。"""
    assert detect_file_kind(data, filename) is None


@pytest.mark.unit
@pytest.mark.parametrize("data, filename", [
    (FLAC, "体检录音.flac"),
    (AMR_NB, "复查录音.amr"),
    (AMR_WB, "宽频录音.amr"),
    (MP3_FRAME, "妈讲往事.mp3"),
])
def test_real_audio_magic_accepted(data: bytes, filename: str) -> None:
    """差距1/2：FLAC/AMR/裸 MP3 帧同步都要识别为 audio。"""
    assert detect_file_kind(data, filename) == KIND_AUDIO


@pytest.mark.unit
@pytest.mark.parametrize("header, filename", [
    (bytes([0xFF, 0xFB, 0x00, 0x00]), "坏码率.mp3"),   # bitrate=0000
    (bytes([0xFF, 0xFB, 0xF0, 0x00]), "坏码率2.mp3"),  # bitrate=1111
    (bytes([0xFF, 0xE9, 0x90, 0x00]), "坏版本.mp3"),   # version=01 保留
    (bytes([0xFF, 0xF9, 0x90, 0x00]), "坏层.mp3"),     # layer=00 保留
    (bytes([0xFE, 0xFB, 0x90, 0x00]), "坏同步.mp3"),   # 11-bit sync 不全 1
])
def test_malformed_mp3_frame_rejected(header: bytes, filename: str) -> None:
    """差距2：只匹配 2 字节不够，字段非法不得放行。"""
    assert detect_file_kind(header + b"\x00" * 32, filename) is None


@pytest.mark.unit
@pytest.mark.parametrize("data, expected", [
    (M4A, KIND_AUDIO),
    (M4B, KIND_AUDIO),
    (MP4, KIND_VIDEO),
    (HEIC, KIND_IMAGE),
])
def test_isobmff_major_brand_subdivision(data: bytes, expected: str) -> None:
    """差距3：ftyp 按 major brand 细分音频/视频/图片。"""
    assert detect_file_kind(data, "媒体文件.dat") == expected


@pytest.mark.unit
@pytest.mark.parametrize("encoding", ["utf-8-sig", "gb18030", "utf-16"])
def test_text_encoding_fallback_chain(encoding: str) -> None:
    """差距4：UTF-8(sig) → GB18030 → UTF-16 与抽取层一致。"""
    text = "体检报告：李桂芳"
    assert detect_file_kind(text.encode(encoding), "体检报告.txt") == KIND_TEXT


@pytest.mark.unit
def test_html_renamed_txt_rejected() -> None:
    """差距1：可解码但含 HTML/JS 标记不得当纯文本放行。"""
    assert detect_file_kind(HTML, "备忘.txt") is None
    assert detect_file_kind(b"javascript:alert(1)\n" + b"x" * 64, "备忘.md") is None


@pytest.mark.unit
def test_zip_office_uses_central_directory_not_local_header() -> None:
    """差距5：local header 里的 word/ 字样不算证据，须看 central directory。"""
    forged_local = b"PK\x03\x04" + b"\x00" * 2 + b"word/document.xml" + b"\x00" * 20
    assert detect_file_kind(forged_local, "伪装.docx") == KIND_ZIP
    plain_with_folder = _zip_with("word/notes.txt", "hello.txt")
    assert detect_file_kind(plain_with_folder, "普通包.zip") == KIND_ZIP
    assert detect_file_kind(DOCX, "真报告.docx") == KIND_OFFICE


@pytest.mark.unit
def test_sniff_result_has_structured_code() -> None:
    """差距11：code 判 413/422，不再靠中文子串；reason 文案不变。"""
    good = sniff_and_check(PDF, "房产证.pdf")
    assert good.code == SNIFF_OK and good.reason == ""
    large = sniff_and_check(PDF, "超大.pdf", max_bytes_for(KIND_PDF) + 1)
    assert large.code == SNIFF_TOO_LARGE and "上限" in large.reason
    bad = sniff_and_check(b"MZ\x90\x00" + b"\x00" * 20, "报告.pdf")
    assert bad.code == SNIFF_BAD_MAGIC and "魔数" in bad.reason
    trunc = sniff_and_check(b"%PDF-1.7\n", "截断.pdf")
    assert trunc.code == SNIFF_TRUNCATED and "不完整" in trunc.reason


@pytest.mark.unit
@pytest.mark.parametrize(
    "payload, filename",
    [
        (b"normal diary content. " * 400 + b"<html><script>alert('xss')</script></html>", "日记.txt"),
        (b"a" * 4094 + b"<script>alert(1)</script>", "备忘.md"),  # 标签跨 4KB 边界
        (b"normal " * 700 + b"<script>alert('xss')</script>", "账本.csv"),
        (b"x" * 4090 + b"<iframe src='evil.com'></iframe>", "脚本.md"),
        (b"y" * 4090 + b"javascript:alert(1)", "诱导.txt"),
    ],
)
def test_markup_after_sniff_window_is_rejected(payload: bytes, filename: str) -> None:
    """QA 回归：HTML/JS 垫在 4KB 之后或跨边界，改名 .txt/.md/.csv 全拒。"""
    assert detect_file_kind(payload, filename) is None
    verdict = sniff_and_check(payload, filename, len(payload))
    assert verdict.ok is False
    assert verdict.code == SNIFF_BAD_MAGIC


@pytest.mark.unit
def test_legitimate_angle_brackets_in_text_are_allowed() -> None:
    """防误杀：普通文本里的数学比较符/引用尖括号不是 HTML/JS 标记。"""
    text = "体检记录：血压 138/86 < 140，医生说 3 < 5 属正常；引用 <备忘录> 一份。"
    data = text.encode("utf-8")
    assert detect_file_kind(data, "体检记录.txt") == KIND_TEXT
    assert sniff_and_check(data, "体检记录.txt", len(data)).ok is True
