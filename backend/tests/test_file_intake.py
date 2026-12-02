"""D1 多类型文件收件管线：测试先行（2026-11-27）

覆盖 §D1 的用户可感知承诺：
  1. 七类各自上限 + 魔数零信任（伪装必拒、超限文案含"上限"）
  2. 每类一个 handler，PDF/Office/文本抽正文，其余类型落元数据文本
  3. 正文/元数据能进检索（vectors + memory 都拿到 text）
  4. 敏感文件按类型原样收、照常进检索（不打旁路、不进保险箱）
  5. 两个架构坑的机器可查护栏：
     - 坑A：handler 必须 import 进 pipeline.py 顶层命名空间才会被 globals().get 解析
     - 坑B：不许复用 content_type 做分发 key（text 会撞现有 _process_text）

本文件的 @pytest.mark.unit 部分**零外部依赖**，可在
`uv run --with pytest python -m pytest ... --noconftest` 裸环境跑；
需要 PostgreSQL/FastAPI 的端到端用例标 @pytest.mark.integration 并显式 skip。
"""
from __future__ import annotations

import ast
import io
import os
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape

import app.services.file_kinds as fk
import pytest
from app.services.file_extract import (
    _zip_text,
    extract_office_text,
    extract_pdf_text_with_status,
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
    detect_file_kind,
    max_bytes_for,
    sniff_and_check,
)

BACKEND_ROOT = Path(__file__).resolve().parents[1]
PIPELINE_PATH = BACKEND_ROOT / "app" / "services" / "pipeline.py"

# 七类 handler 的期望名字（注册与 re-export 都按这张表断言）
EXPECTED_HANDLERS: dict[str, str] = {
    KIND_PDF: "handle_pdf",
    KIND_OFFICE: "handle_office",
    KIND_IMAGE: "handle_image",
    KIND_AUDIO: "handle_audio",
    KIND_VIDEO: "handle_video",
    KIND_ZIP: "handle_zip",
    KIND_TEXT: "handle_text_file",
}

# ── 拟真语料：每条带人物 / 时间 / 地点 / 情绪四要素（设计纪律 §四）────────
PDF_TEXT = "房产证扫描件：权利人李桂芳，2026年8月12日登记于朝阳区，我看到后很安心。"
DOCX_TEXT = "体检报告：李桂芳，2026年9月3日在协和医院复查，血压138/86，等待结果时很紧张。"
XLSX_TEXT = "家庭账本：2026年9月李桂芳在超市买菜320元，月底对账时很踏实。"
TXT_TEXT = "备忘：2026年8月12日陪李桂芳去房管局，拿到房产证时心里很踏实。"
SENSITIVE_PDF_TEXT = (
    "体检报告_敏感：李桂芳，2026年9月3日在协和医院复查，身份证110101199003074322，"
    "医生告知结果时我很焦虑。"
)

META_REMARKS: dict[str, str] = {
    KIND_IMAGE: "李桂芳 2026年10月1日在洱海边拍的近照，笑得很开心",
    KIND_AUDIO: "李桂芳 2026年9月3日复查录音，医生说血压稳定，我松了一口气",
    KIND_VIDEO: "小满 2026年10月2日在学校表演，李桂芳在台下很骄傲",
    KIND_ZIP: "旧照片打包：李桂芳 2026年8月整理旧照，翻到奶奶的信时很感慨",
}

# ── 拟真字节构造（不用外部库；魔数与文件结构都真实）────────────────────
def _pdf_bytes(text: str, *, compressed: bool = False) -> bytes:
    """最小可解析 PDF：一条 BT/ET 文本流（可 Flate 压缩）。"""
    import zlib

    # PDF 文字串用 UTF-8 字节；转义括号与反斜杠
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = ("BT /F1 12 Tf 72 720 Td (" + escaped + ") Tj ET\n").encode("utf-8")
    if compressed:
        stream = zlib.compress(stream)
    filter_entry = b" /Filter /FlateDecode" if compressed else b""
    head = f"%PDF-1.7\n1 0 obj\n<< /Length {len(stream)}{''} >>\n".encode("ascii")
    head = head.replace(b" >>", filter_entry + b" >>")
    return head + b"stream\n" + stream + b"endstream\nendobj\n%%EOF\n"


def _docx_bytes(text: str) -> bytes:
    """真正 ZIP 封装的 docx：word/document.xml 在前（魔数嗅探前 4KB 可见）。"""
    bio = io.BytesIO()
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>" + escape(text) + "</w:t></w:r></w:p></w:body></w:document>"
    )
    with zipfile.ZipFile(bio, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", xml)
        zf.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
    return bio.getvalue()


def _xlsx_bytes(text: str) -> bytes:
    """真正 ZIP 封装的 xlsx：sharedStrings + 一个单元格引用。"""
    bio = io.BytesIO()
    shared = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        "<si><t>" + escape(text) + "</t></si></sst>"
    )
    sheet = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetData><row r="1"><c r="A1" t="s"><v>0</v></c></row></sheetData></worksheet>'
    )
    with zipfile.ZipFile(bio, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("xl/sharedStrings.xml", shared)
        zf.writestr("xl/worksheets/sheet1.xml", sheet)
        zf.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
    return bio.getvalue()


def _zip_bytes(text: str) -> bytes:
    bio = io.BytesIO()
    with zipfile.ZipFile(bio, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("note.txt", text)
    return bio.getvalue()


REAL_CORPUS: tuple[tuple[str, str, bytes], ...] = (
    (KIND_PDF, "房产证扫描件.pdf", _pdf_bytes(PDF_TEXT)),
    (KIND_OFFICE, "体检报告.docx", _docx_bytes(DOCX_TEXT)),
    (KIND_OFFICE, "家庭账本.xlsx", _xlsx_bytes(XLSX_TEXT)),
    (KIND_IMAGE, "妈的近照.jpg", b"\xff\xd8\xff\xe0\x00\x10JFIF" + b"\x00" * 24),
    (KIND_AUDIO, "复查录音.wav", b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\x00" * 24),
    (KIND_VIDEO, "小满表演.mp4", b"\x00\x00\x00\x18ftypisom" + b"\x00" * 24),
    (KIND_ZIP, "旧照片打包.zip", _zip_bytes(META_REMARKS[KIND_ZIP])),
    (KIND_TEXT, "备忘.txt", TXT_TEXT.encode("utf-8")),
)


class _FakeContent:
    """轻量 Content 替身：handler 只读这些属性，避免裸环境 import sqlalchemy。"""

    def __init__(self, kind: str, filename: str, data: bytes, *, remark: str = "") -> None:
        self.id = "11111111-1111-4111-8111-111111111111"
        self.user_id = "22222222-2222-4222-8222-222222222222"
        self.content_type = kind
        self.file_kind = kind
        self.file_name = filename
        self.mime = "application/octet-stream"
        self.cos_key = f"files/{self.user_id}/fake"
        self.text: str | None = None
        self.extra: dict = {"remark": remark} if remark else {}
        self.sensitive_status = "正常"
        self.sensitive_tags: dict | None = None
        self.data = data


# ── 1. 七类收件：魔数 / 上限 / 明确文案 ───────────────────────────────────
@pytest.mark.unit
@pytest.mark.parametrize("kind, filename, data", REAL_CORPUS)
def test_realistic_corpus_sniffs_ok(kind: str, filename: str, data: bytes) -> None:
    """七份拟真语料（含人物/时间/情绪）全部按魔数识别并放行。"""
    result = sniff_and_check(data, filename, len(data))
    assert result.ok is True, f"{filename} 应被受理，实际 {result}"
    assert result.kind == kind, f"{filename} 魔数识别为 {result.kind}，应为 {kind}"
    assert detect_file_kind(data, filename) == kind


@pytest.mark.unit
def test_pdf_magic_wins_over_fake_extension() -> None:
    """PDF 字节 + .jpg 名 → PDF；魔数优先于客户端元数据。"""
    assert detect_file_kind(_pdf_bytes(PDF_TEXT), "看错了.jpg") == KIND_PDF


@pytest.mark.unit
@pytest.mark.parametrize(
    "spoof, filename",
    [
        (b"MZ\x90\x00\x03\x00\x00\x00" + b"\x00" * 32, "房产证扫描件.pdf"),
        (b"<!DOCTYPE html><script>alert(1)</script>" + b"\x00" * 32, "体检报告.docx"),
        (b"\x7fELF\x02\x01\x01\x00" + b"\x00" * 32, "复查录音.wav"),
    ],
)
def test_magic_spoof_rejected_with_clear_reason(spoof: bytes, filename: str) -> None:
    """伪装文件（exe/html 改名）必须拒，且回显含"魔数"。"""
    result = sniff_and_check(spoof, filename, len(spoof))
    assert result.ok is False
    assert "魔数" in result.reason


@pytest.mark.unit
@pytest.mark.parametrize(
    "kind, filename, data",
    [(k, n, d) for k, n, d in REAL_CORPUS],
)
def test_each_kind_over_limit_has_explicit_message(
    kind: str, filename: str, data: bytes
) -> None:
    """每类独立上限：超 1 字节即拒，文案含"上限"且带该类 MB 数值。"""
    over = sniff_and_check(data, filename, max_bytes_for(kind) + 1)
    assert over.ok is False
    assert "上限" in over.reason
    assert str(max_bytes_for(kind) // (1024 * 1024)) in over.reason


@pytest.mark.unit
def test_limit_is_per_kind_not_global() -> None:
    """上限不是统一值：image 20MB 超、video 200MB 同体积放行。"""
    size = max_bytes_for(KIND_IMAGE) + 1
    assert sniff_and_check(b"\xff\xd8\xff\xe0JFIF", "a.jpg", size).ok is False
    assert sniff_and_check(b"\x00\x00\x00\x18ftypisom", "a.mp4", size).ok is True


# ── 2. 正文抽取（人物/时间/情绪都要抽出来）──────────────────────────────
@pytest.mark.unit
def test_pdf_text_extracted_uncompressed_and_compressed() -> None:
    from app.services.file_extract import extract_pdf_text

    for data in (_pdf_bytes(PDF_TEXT), _pdf_bytes(PDF_TEXT, compressed=True)):
        text = extract_pdf_text(data)
        assert "李桂芳" in text and "2026年8月12日" in text and "安心" in text, text


@pytest.mark.unit
def test_office_text_extracted_docx_and_xlsx() -> None:
    from app.services.file_extract import extract_office_text

    docx = extract_office_text(_docx_bytes(DOCX_TEXT), "体检报告.docx")
    assert "李桂芳" in docx and "2026年9月3日" in docx and "紧张" in docx, docx
    xlsx = extract_office_text(_xlsx_bytes(XLSX_TEXT), "家庭账本.xlsx")
    assert "李桂芳" in xlsx and "2026年9月" in xlsx and "踏实" in xlsx, xlsx


@pytest.mark.unit
def test_plain_text_read_directly() -> None:
    from app.services.file_extract import extract_text

    text = extract_text(KIND_TEXT, TXT_TEXT.encode("utf-8"), "备忘.txt")
    assert "李桂芳" in text and "2026年8月12日" in text and "踏实" in text


@pytest.mark.unit
@pytest.mark.parametrize("kind, filename, data", REAL_CORPUS)
def test_extracted_text_or_metadata_contains_four_elements(
    kind: str, filename: str, data: bytes
) -> None:
    """无正文类型也要靠元数据带人物/时间/情绪（否则入检索也是空壳）。"""
    from app.services.file_extract import build_metadata_text, extract_text

    content = _FakeContent(kind, filename, data, remark=META_REMARKS.get(kind, ""))
    text = extract_text(kind, data, filename) or build_metadata_text(content)
    assert "李桂芳" in text or "小满" in text, (filename, text)
    assert "2026" in text, (filename, text)
    assert any(
        word in text for word in ("安心", "紧张", "踏实", "开心", "骄傲", "感慨", "焦虑", "松了一口气")
    ), (filename, text)


# ── 3. handler 分发表：避开坑A / 坑B ─────────────────────────────────────
def _pipeline_tree() -> ast.Module:
    return ast.parse(PIPELINE_PATH.read_text(encoding="utf-8"))


def _literal(node: ast.AST) -> str:
    """从 ast 取字符串常量或 file_kinds.KIND_* 常量。"""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.Name):
        return getattr(fk, node.id) if node.id.startswith("KIND_") else node.id
    raise AssertionError(f"无法解析节点为类型常量: {ast.dump(node)}")


@pytest.mark.unit
def test_pipeline_reexports_all_file_handlers() -> None:
    """坑A：handler 必须 import 进 pipeline.py 顶层，globals().get 才查得到。"""
    imported: set[str] = set()
    for node in ast.walk(_pipeline_tree()):
        if isinstance(node, ast.ImportFrom) and node.module == "app.services.file_handlers":
            imported.update(alias.name for alias in node.names)
    missing = set(EXPECTED_HANDLERS.values()) - imported
    assert not missing, f"pipeline.py 未 import 这些 handler，将静默不执行: {missing}"


@pytest.mark.unit
def test_pipeline_registers_all_kinds_in_separate_registry() -> None:
    """坑B：文件类型进独立注册表（带前缀），不污染 content_type 注册表。"""
    tree = _pipeline_tree()
    file_calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Name)
        and n.func.id == "register_file_kind_handler"
    ]
    registered: dict[str, str] = {}
    for call in file_calls:
        assert len(call.args) == 2, "register_file_kind_handler(kind, handler)"
        registered[_literal(call.args[0])] = _literal(call.args[1])
    assert registered == EXPECTED_HANDLERS, registered

    content_calls = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Name)
        and n.func.id == "register_content_handler"
    ]
    assert {_literal(n.args[0]) for n in content_calls} == {"text", "voice", "photo"}


@pytest.mark.unit
def test_resolver_uses_pipeline_globals_and_precedes_content_type() -> None:
    """_resolve_file_kind_handler 用 pipeline globals() 解析，且优先于旧分发。"""
    source = PIPELINE_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    fn = next(
        n
        for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name == "_resolve_file_kind_handler"
    )
    uses_globals = any(
        isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "get"
        and isinstance(n.func.value, ast.Call)
        and isinstance(n.func.value.func, ast.Name)
        and n.func.value.func.id == "globals"
        for n in ast.walk(fn)
    )
    assert uses_globals, "必须 globals().get(name)，否则 monkeypatch/re-export 失效"

    impl = next(
        n
        for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name == "_process_content_impl"
    )
    segment = ast.get_source_segment(source, impl) or ""
    assert segment.index("_resolve_file_kind_handler") < segment.index("_resolve_handler(")
    assert "_index_after_commit" in segment


@pytest.mark.unit
def test_index_after_commit_indexes_the_extracted_text() -> None:
    """handler 写入 content.text → _index_after_commit 用它入向量库（进检索）。"""
    source = PIPELINE_PATH.read_text(encoding="utf-8")
    tree = ast.parse(source)
    fn = next(
        n
        for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name == "_index_after_commit"
    )
    segment = ast.get_source_segment(source, fn) or ""
    assert "content.text" in segment, "索引必须以 content.text 为文本源"
    assert "_index_content" in segment, "必须真正调用向量索引"


@pytest.mark.unit
def test_registry_key_is_namespaced_and_resolution_is_explicit(monkeypatch) -> None:
    from app.services.file_kind_registry import (
        FILE_KIND_HANDLERS,
        file_kind_key,
        register_file_kind_handler,
        resolve_file_kind_handler,
    )

    def sample_handler(db, content) -> str:
        return "ok"

    # ⚠️ 绝不能直接 register_file_kind_handler 覆盖全局表：同进程后续真实 PDF
    # 分发会被静默打残（正是坑A）。用 monkeypatch.setitem，测试结束自动还原。
    key = file_kind_key(KIND_PDF)
    original = FILE_KIND_HANDLERS.get(key)

    assert key == "file_kind:pdf"
    monkeypatch.setitem(FILE_KIND_HANDLERS, key, "sample_handler")
    assert FILE_KIND_HANDLERS[key] == "sample_handler"
    assert resolve_file_kind_handler(KIND_PDF, {"sample_handler": sample_handler}) is sample_handler
    # 坑A 的反面证据：未 import 进命名空间 → 没有处理器，绝不静默用错处理器
    assert resolve_file_kind_handler(KIND_PDF, {}) is None
    with pytest.raises(ValueError):
        register_file_kind_handler("unknown-kind", sample_handler)
    monkeypatch.undo()
    # 还原后 PDF 仍指向原有真处理器（若 pipeline 已导入则是 handle_pdf）
    assert FILE_KIND_HANDLERS.get(key) == original


# ── 4. handler 行为：正文入 content.text，敏感文件不旁路 ─────────────────
@pytest.mark.unit
def test_handler_writes_text_and_keeps_sensitive_searchable(monkeypatch) -> None:
    import app.services.file_handlers as handlers

    content = _FakeContent(KIND_PDF, "体检报告_敏感.pdf", _pdf_bytes(SENSITIVE_PDF_TEXT))
    monkeypatch.setattr(handlers, "_load_bytes", lambda _key: content.data)
    hook_calls: list[str] = []

    def _mark_sensitive(db, row) -> None:
        hook_calls.append("sensitive")
        row.sensitive_status = "待复核"
        row.sensitive_tags = {"categories": ["健康"]}
        # 敏感标记绝不能清掉正文——清了就检索不到（用户拍板核心）

    monkeypatch.setattr(handlers, "_apply_ingest_hooks", _mark_sensitive)
    outcome = handlers.handle_pdf(None, content)

    assert outcome == "extracted"
    assert "李桂芳" in (content.text or "") and "焦虑" in (content.text or "")
    assert "房产证" not in (content.text or "")
    assert hook_calls == ["sensitive"], "敏感文件必须走同一管线打标，不旁路"
    assert content.sensitive_status == "待复核"
    assert "焦虑" in (content.text or ""), "敏感文件打标后正文仍须可检索"


@pytest.mark.unit
def test_non_text_handlers_store_searchable_metadata(monkeypatch) -> None:
    import app.services.file_handlers as handlers

    cases = [
        (KIND_IMAGE, "妈的近照.jpg", handlers.handle_image),
        (KIND_AUDIO, "复查录音.wav", handlers.handle_audio),
        (KIND_VIDEO, "小满表演.mp4", handlers.handle_video),
        (KIND_ZIP, "旧照片打包.zip", handlers.handle_zip),
    ]
    for kind, filename, handler in cases:
        content = _FakeContent(kind, filename, b"", remark=META_REMARKS[kind])
        monkeypatch.setattr(handlers, "_load_bytes", lambda _key, c=content: c.data)
        monkeypatch.setattr(handlers, "_apply_ingest_hooks", lambda *_: None)
        outcome = handler(None, content)
        assert outcome == "metadata_only", (filename, outcome)
        text = content.text or ""
        assert filename in text, (filename, text)
        assert "李桂芳" in text or "小满" in text, (filename, text)
        assert "2026" in text, (filename, text)


@pytest.mark.unit
def test_worker_reextraction_preserves_remark_column(monkeypatch) -> None:
    """worker 二次抽取必须读 contents.remark 列，不能只认 extra，
    否则图/音/视文件在管线跑完后丢失人物/时间/情绪，检索不到。"""
    import app.services.file_handlers as handlers

    content = _FakeContent(KIND_IMAGE, "妈的近照.jpg", b"")
    content.extra = {}  # 明确模拟 remark 落在独立列、不在 extra 里
    content.remark = META_REMARKS[KIND_IMAGE]
    monkeypatch.setattr(handlers, "_load_bytes", lambda _key: b"")
    monkeypatch.setattr(handlers, "_apply_ingest_hooks", lambda *_: None)
    handlers.handle_image(None, content)
    assert "李桂芳" in (content.text or "")
    assert "2026年10月1日" in (content.text or "")
    assert "开心" in (content.text or "")


@pytest.mark.unit
def test_every_file_kind_handler_is_reachable(monkeypatch) -> None:
    """七个 handler 都能从模块顶层按名字取到（坑A 的另一半证据）。"""
    import app.services.file_handlers as handlers

    for name in EXPECTED_HANDLERS.values():
        assert callable(getattr(handlers, name)), name


# ── 5. 端到端集成（需 PG + FastAPI client，裸验证环境显式跳过）──────────
def _integration_ready() -> bool:
    return bool(os.environ.get("YISHU_TEST_DATABASE_URL"))


@pytest.mark.integration
def test_upload_endpoint_and_search_memories_for_sensitive_file() -> None:
    """真实链路：敏感 PDF 上传 → 入库 → process_content → search_memories 命中。"""
    pytest.importorskip("sqlalchemy")
    pytest.importorskip("fastapi")
    if not _integration_ready():
        pytest.skip("需 YISHU_TEST_DATABASE_URL + FastAPI client fixture（--noconftest 下不可用）")

    import uuid

    from app.main import app
    from fastapi.testclient import TestClient

    payload = _pdf_bytes(SENSITIVE_PDF_TEXT)
    with TestClient(app) as client:
        login = client.post(
            "/api/v1/auth/wechat",
            json={"code": f"d1-{uuid.uuid4().hex[:10]}", "device_id": "d1-dev"},
        )
        assert login.status_code == 200, login.text
        auth = {"Authorization": f"Bearer {login.json()['data']['access_token']}"}

        response = client.post(
            "/api/v1/contents/upload-file",
            files={"file": ("体检报告_敏感.pdf", payload, "application/pdf")},
            data={"meta": '{"remark": "李桂芳 2026年9月3日复查，我很焦虑"}'},
            headers=auth,
        )
        assert response.status_code == 200, response.text
        body = response.json()["data"]
        assert body["file_kind"] == KIND_PDF
        assert body["mime"] == "application/pdf"
        assert body["file_name"] == "体检报告_敏感.pdf"
        assert "李桂芳" in (body["text"] or "")

        # 敏感文件照常可搜（不旁路、不进保险箱）
        #
        # 2026-11-29 修复竞态：上传端点只入队，真正的 process_content 由 RQ worker
        # 异步执行（本机实测每条约 30s）。原用例上传后**立刻**搜索，能否命中取决于
        # worker 恰好处理完——队列一积压就必红（实测队列 70+142 时稳定失败），
        # 且队列空闲时会"侥幸通过"，是假绿。现改为先等状态落定再断言。
        import time

        deadline = time.monotonic() + 180
        status = ""
        while time.monotonic() < deadline:
            polled = client.get(
                f"/api/v1/contents/{body['id']}", headers=auth
            )
            if polled.status_code == 200:
                status = (polled.json().get("data") or {}).get("status") or ""
                if status in ("done", "failed"):
                    break
            time.sleep(2)
        assert status == "done", f"内容未在 180s 内处理完成（status={status}）——队列积压或 worker 未消费"

        found = client.post(
            "/api/v1/search",
            json={"q": "李桂芳 体检报告 焦虑", "intent": "text", "limit": 10},
            headers=auth,
        )
        assert found.status_code == 200, found.text
        result = found.json()["data"]
        assert any(
            "体检报告_敏感" in str(hit) or "李桂芳" in str(hit)
            for hit in result["hits"] + result.get("summaries", [])
        ), result


# ── 差距 6/7：生产抽取路径（pypdf / python-docx / openpyxl / python-pptx）──
def _cid_pdf(*, tounicode: bool) -> bytes:
    """Type0/CID 字体 PDF：<0001> Tj；可选 ToUnicode CMap 映射到「李」。"""
    from pypdf import PdfWriter
    from pypdf.generic import (
        ArrayObject,
        DecodedStreamObject,
        DictionaryObject,
        NameObject,
        NumberObject,
        TextStringObject,
    )

    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=300)
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 72 150 Td <0001> Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type0"),
            NameObject("/BaseFont"): NameObject("/TestCID"),
            NameObject("/Encoding"): NameObject("/Identity-H"),
        }
    )
    cid_font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/CIDFontType2"),
            NameObject("/BaseFont"): NameObject("/TestCID"),
            NameObject("/CIDSystemInfo"): DictionaryObject(
                {
                    NameObject("/Registry"): TextStringObject("Adobe"),
                    NameObject("/Ordering"): TextStringObject("Identity"),
                    NameObject("/Supplement"): NumberObject(0),
                }
            ),
        }
    )
    font[NameObject("/DescendantFonts")] = ArrayObject([writer._add_object(cid_font)])
    if tounicode:
        cmap = DecodedStreamObject()
        cmap.set_data(
            b"/CIDInit /ProcSet findresource begin\n12 dict begin\nbegincmap\n"
            b"1 begincodespacerange\n<0000> <FFFF>\nendcodespacerange\n"
            b"1 beginbfchar\n<0001> <674E>\nendbfchar\nendcmap\n"
            b"CMapName currentdict /CMap defineresource pop\nend\nend"
        )
        font[NameObject("/ToUnicode")] = writer._add_object(cmap)
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
    )
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


@pytest.mark.unit
def test_cid_pdf_without_tounicode_returns_empty_not_mojibake() -> None:
    """差距6：CID 无 ToUnicode，宁可空正文 + 状态标记，也不输出乱码。"""
    from app.services.file_extract import extract_pdf_text_with_status

    text, status = extract_pdf_text_with_status(_cid_pdf(tounicode=False))
    assert text == "", f"CID 无 ToUnicode 不得输出乱码: {text!r}"
    assert status == "cid_without_tounicode"


@pytest.mark.unit
def test_cid_pdf_with_tounicode_extracts_real_chinese() -> None:
    """差距6：有 ToUnicode 时 pypdf 正确还原中文（不是 UTF-8 乱码）。"""
    from app.services.file_extract import extract_pdf_text_with_status

    text, status = extract_pdf_text_with_status(_cid_pdf(tounicode=True))
    assert "李" in text, text
    assert status == "extracted"


@pytest.mark.unit
def test_encrypted_pdf_marks_status_and_yields_no_body() -> None:
    """差距6：加密 PDF 返回空 + 状态标记，不编造正文。"""
    from app.services.file_extract import extract_pdf_text_with_status
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.encrypt("secret")
    buf = io.BytesIO()
    writer.write(buf)
    text, status = extract_pdf_text_with_status(buf.getvalue())
    assert text == "" and status == "encrypted"


@pytest.mark.unit
def test_scanned_pdf_empty_text_layer_is_marked() -> None:
    """差距6：无文本层（扫描件）返回空 + 状态标记，不编造正文。"""
    from app.services.file_extract import extract_pdf_text_with_status
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    text, status = extract_pdf_text_with_status(buf.getvalue())
    assert text == "" and status == "empty_text_layer"


@pytest.mark.unit
def test_pypdf_absent_falls_back_to_manual_bt_et(monkeypatch) -> None:
    """差距6：pypdf 未安装时手写 BT/ET 降级仍抽出正文（CI 零依赖）。"""
    import app.services.file_extract as fe

    monkeypatch.setattr(fe, "_load_pdf_reader", lambda: None)
    text, _status = fe.extract_pdf_text_with_status(_pdf_bytes(PDF_TEXT))
    assert "李桂芳" in text


@pytest.mark.unit
def test_xlsx_date_cell_formatted_by_openpyxl() -> None:
    """差距7：openpyxl 把日期序列号还原成可读日期，手写路径只有数字。"""
    from datetime import datetime

    from app.services.file_extract import extract_office_text
    from openpyxl import Workbook

    workbook = Workbook()
    workbook.active["A1"] = datetime(2026, 9, 3)  # noqa: DTZ001 —— Excel 单元格无时区概念
    workbook.active["B1"] = "李桂芳"
    buf = io.BytesIO()
    workbook.save(buf)
    text = extract_office_text(buf.getvalue(), "家庭账本.xlsx")
    assert "2026-09-03" in text, text
    assert "李桂芳" in text


@pytest.mark.unit
def test_pptx_speaker_notes_extracted() -> None:
    """差距7：python-pptx 读取备注页，手写路径漏掉。"""
    from app.services.file_extract import extract_office_text
    from pptx import Presentation

    presentation = Presentation()
    slide = presentation.slides.add_slide(presentation.slide_layouts[6])
    slide.shapes.add_textbox(0, 0, 100, 100).text_frame.text = "小满表演正文"
    slide.notes_slide.notes_text_frame.text = "李桂芳在台下很骄傲"
    buf = io.BytesIO()
    presentation.save(buf)
    text = extract_office_text(buf.getvalue(), "家长会.pptx")
    assert "小满表演正文" in text and "李桂芳在台下很骄傲" in text, text


@pytest.mark.unit
def test_docx_footnote_comment_textbox_extracted() -> None:
    """差距7：脚注/批注/文本框也进正文（手写 ElementTree 只认 w:t）。"""
    from app.services.file_extract import extract_office_text

    document_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body><w:p><w:r><w:t>正文内容</w:t></w:r></w:p>"
        "<w:p><w:r><w:pict><v:shape xmlns:v=\"urn:schemas-microsoft-com:vml\">"
        '<w:txbxContent><w:p><w:r><w:t>文本框内容</w:t></w:r></w:p></w:txbxContent>'
        "</v:shape></w:pict></w:r></w:p></w:body></w:document>"
    )
    footnotes_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:footnotes xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:footnote><w:p><w:r><w:t>脚注内容</w:t></w:r></w:p></w:footnote></w:footnotes>'
    )
    comments_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<w:comments xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        '<w:comment><w:p><w:r><w:t>批注内容</w:t></w:r></w:p></w:comment></w:comments>'
    )
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("word/document.xml", document_xml)
        zf.writestr("word/footnotes.xml", footnotes_xml)
        zf.writestr("word/comments.xml", comments_xml)
        zf.writestr("[Content_Types].xml", '<?xml version="1.0"?><Types/>')
    text = extract_office_text(buf.getvalue(), "体检报告.docx")
    for marker in ("正文内容", "文本框内容", "脚注内容", "批注内容"):
        assert marker in text, (marker, text)


@pytest.mark.unit
def test_ooxml_fallback_without_libraries(monkeypatch) -> None:
    """差距7：三个可选库缺失时手写 ElementTree 抽取仍可用。"""
    import app.services.file_extract as fe

    monkeypatch.setattr(fe, "_load_docx_document", lambda: None)
    monkeypatch.setattr(fe, "_load_pptx_presentation", lambda: None)
    monkeypatch.setattr(fe, "_load_openpyxl_workbook", lambda: None)
    assert "李桂芳" in fe.extract_office_text(_docx_bytes(DOCX_TEXT), "体检报告.docx")
    assert "李桂芳" in fe.extract_office_text(_xlsx_bytes(XLSX_TEXT), "家庭账本.xlsx")


# ── 差距 12/13：Protocol 处理器 + 抽取状态回执 ──────────────────────────
@pytest.mark.unit
def test_seven_handlers_are_protocol_instances_with_mount_points() -> None:
    """差距12：7 个薄函数升级为 Protocol 类实例，保留 (db, content) -> str。"""
    import app.services.file_handlers as handlers

    classes = (
        handlers.PdfHandler,
        handlers.OfficeHandler,
        handlers.TextFileHandler,
        handlers.ImageHandler,
        handlers.AudioHandler,
        handlers.VideoHandler,
        handlers.ZipHandler,
    )
    for handler_class in classes:
        assert issubclass(handler_class, handlers.BaseFileHandler)
        for method in ("extract", "thumbnail", "ocr", "passthrough"):
            assert callable(getattr(handler_class, method, None)), (handler_class, method)
        instance = handler_class()
        # 本期未实现的挂载点返回 None，不抛异常影响主链路
        assert instance.thumbnail(None, None, b"") is None
        assert instance.ocr(None, None, b"") is None
    for name in EXPECTED_HANDLERS.values():
        instance = getattr(handlers, name)
        assert callable(instance) and getattr(instance, "__name__", None) == name


@pytest.mark.unit
def test_extract_status_receipt_and_metadata_hint(monkeypatch) -> None:
    """差距13：outcome 落 extra.extract_status；仅元数据时给可检索提示。"""
    import app.services.file_handlers as handlers

    monkeypatch.setattr(handlers, "_apply_ingest_hooks", lambda *_: None)

    pdf = _FakeContent(KIND_PDF, "房产证.pdf", _pdf_bytes(PDF_TEXT))
    monkeypatch.setattr(handlers, "_load_bytes", lambda _key: pdf.data)
    assert handlers.handle_pdf(None, pdf) == "extracted"
    assert pdf.extra["extract_status"] == "extracted"
    assert "仅按文件名检索" not in (pdf.text or "")

    image = _FakeContent(KIND_IMAGE, "妈的近照.jpg", b"")
    monkeypatch.setattr(handlers, "_load_bytes", lambda _key: b"")
    assert handlers.handle_image(None, image) == "metadata_only"
    assert image.extra["extract_status"] == "metadata_only"
    assert image.extra["extract_detail"] == "empty_text_layer"
    assert "仅按文件名检索" in (image.text or ""), "卡片/检索回执要提示只按文件名可搜"


@pytest.mark.unit
def test_markup_never_enters_search_text_or_handler_text(monkeypatch) -> None:
    """QA 回归：4KB 之后的脚本既不能进检索文本，也不能进 handler 写库正文。"""
    import app.services.file_handlers as handlers
    from app.services.file_extract import build_search_text

    payload = b"normal diary content. " * 400 + b"<html><script>alert('xss')</script></html>"
    search = build_search_text(KIND_TEXT, payload, "日记.txt", file_name="日记.txt")
    assert "<script" not in search and "alert" not in search, search

    monkeypatch.setattr(handlers, "_apply_ingest_hooks", lambda *_: None)
    content = _FakeContent(KIND_TEXT, "日记.txt", payload)
    monkeypatch.setattr(handlers, "_load_bytes", lambda _key: content.data)
    handlers.handle_text_file(None, content)
    assert "<script" not in (content.text or "") and "alert" not in (content.text or "")


@pytest.mark.unit
def test_build_search_text_second_gate_drops_markup(monkeypatch) -> None:
    """第二道闸：即便抽取层被改坏返回脚本正文，检索文本也必须滤掉。"""
    import app.services.file_extract as fe

    evil = "正常日记。<script>alert('xss')</script>"
    monkeypatch.setattr(fe, "extract_text", lambda *_args, **_kwargs: evil)
    result = fe.build_search_text(KIND_TEXT, b"anything", "日记.txt", file_name="日记.txt")
    assert "<script" not in result and "alert" not in result, result
    assert "日记.txt" in result, "元数据仍须可检索（只丢正文，不丢文件名）"


def _pdf_with_script_text() -> bytes:
    """生产形状 PDF：页文本层含 JS 字样（pypdf 可抽出）。"""
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=300)
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 72 150 Td (report <script>alert\\(1\\)</script>) Tj ET")
    page[NameObject("/Contents")] = writer._add_object(stream)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})}
    )
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


def _docx_with_script_text() -> bytes:
    from docx import Document

    document = Document()
    document.add_paragraph("体检报告 <script>alert(1)</script>")
    buf = io.BytesIO()
    document.save(buf)
    return buf.getvalue()


@pytest.mark.unit
@pytest.mark.parametrize(
    "kind, filename, builder, handler_name, raw_extractor",
    [
        (
            KIND_PDF,
            "报告.pdf",
            _pdf_with_script_text,
            "handle_pdf",
            lambda d, n: extract_pdf_text_with_status(d)[0],
        ),
        (
            KIND_OFFICE,
            "报告.docx",
            _docx_with_script_text,
            "handle_office",
            extract_office_text,
        ),
        (
            KIND_ZIP,
            "打包.zip",
            lambda: _zip_bytes("备忘 <script>alert(1)</script>"),
            "handle_zip",
            lambda d, n: _zip_text(d),
        ),
    ],
)
def test_worker_path_never_writes_markup_into_content_text(
    kind: str, filename: str, builder, handler_name: str, raw_extractor, monkeypatch
) -> None:
    """QA 回归：worker 异步重抽（PDF/DOCX/ZIP）不得把脚本写回 content.text。"""
    import app.services.file_handlers as handlers

    data = builder()
    # 前置证据：原始抽取器确实能抽出脚本（守卫在更外层，否则本用例会假绿）
    assert "<script" in raw_extractor(data, filename)

    body, _detail = extract_text_with_status(kind, data, filename)
    assert "<script" not in body, (kind, body)

    content = _FakeContent(kind, filename, data)
    monkeypatch.setattr(handlers, "_load_bytes", lambda _key, d=data: d)
    monkeypatch.setattr(handlers, "_apply_ingest_hooks", lambda *_: None)
    getattr(handlers, handler_name)(None, content)
    assert "<script" not in (content.text or ""), (kind, content.text)
    assert content.extra["extract_status"] == "metadata_only"


@pytest.mark.unit
@pytest.mark.parametrize(
    "text",
    [
        "血压 < 120，医生说正常",
        "1 < 2 成立",
        "配置节点 <node> 有效",
        "页面显示 &lt;script&gt; 实体",
        "比较符 <= 与箭头 -> 正常",
        "onload 字样只是说明文字",
    ],
)
def test_markup_guard_does_not_false_positive_on_plain_angle_brackets(text: str) -> None:
    """QA 的 6 个合法含 '<' 文本：统一出口必须原样放行（不是宁杀错不放过）。"""
    body, status = extract_text_with_status(KIND_TEXT, text.encode(), "备忘.txt")
    assert body == text, (text, body)
    assert status == "extracted"


@pytest.mark.unit
def test_chinese_cid_pdf_survives_unified_markup_guard() -> None:
    """合法中文 PDF（ToUnicode）不得被统一守卫误清。"""
    body, status = extract_text_with_status(KIND_PDF, _cid_pdf(tounicode=True), "体检报告.pdf")
    assert "李" in body and status == "extracted", (body, status)
