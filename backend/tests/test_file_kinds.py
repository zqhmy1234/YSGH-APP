"""多类型文件收件地基：魔数零信任识别 + 每类独立上限（D1 · 2026-11-27）

用户拍板：全类型收、每类各自上限、敏感文件按类型原样收且可检索。
本测试先用拟真语料把契约钉死，再实现 file_kinds.py。
禁占位值：每条语料带真实文件名/类型/魔数。
"""
from __future__ import annotations

import pytest

from app.services.file_kinds import (
    KIND_AUDIO,
    KIND_IMAGE,
    KIND_OFFICE,
    KIND_PDF,
    KIND_TEXT,
    KIND_VIDEO,
    KIND_ZIP,
    detect_file_kind,
    file_too_large,
    max_bytes_for,
    sniff_and_check,
)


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
DOCX = b"PK\x03\x04" + b"\x00" * 2 + b"word/document.xml" + b"\x00" * 20
XLSX = b"PK\x03\x04" + b"\x00" * 2 + b"xl/workbook.xml" + b"\x00" * 20
PPTX = b"PK\x03\x04" + b"\x00" * 2 + b"ppt/presentation.xml" + b"\x00" * 20
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 8
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8
MP3 = b"ID3\x04\x00\x00\x00\x00\x00\x00" + b"\x00" * 8
WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 8
MP4 = b"\x00\x00\x00\x18ftypisom" + b"\x00" * 8
ZIP = b"PK\x03\x04" + b"\x00" * 26  # 无 office 内部条目 → 普通 zip
TXT = "妈今天复查血压 138/86，医生说先不用加药。".encode("utf-8")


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
