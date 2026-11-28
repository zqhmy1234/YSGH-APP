"""D1 承诺稿 §314 预览派生层单测（测试先行；2026-11-28）

全程 mock 外部转换引擎：
  * LibreOffice：`subprocess.run` 打桩，假装在 --outdir 里写出 pdf/html；
  * imageio-ffmpeg：`subprocess.run` 打桩写出 JPEG 首帧。

**本文件不验证真实转换**：本机没有 soffice，所有"成功"都是桩行为。
PDF 首页缩略图未实现，PDF 走浏览器原生预览 + presigned 分片。
"""
from __future__ import annotations

import hashlib
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.core.config import settings
from app.services.external.storage import get_storage_backend
from app.services.file_cards import build_card
from app.services.file_kinds import (
    KIND_AUDIO,
    KIND_IMAGE,
    KIND_OFFICE,
    KIND_PDF,
    KIND_VIDEO,
)
from app.services.preview_derive import (
    PREVIEW_PREFIX,
    DerivedPreview,
    PreviewConversionError,
    PreviewUnavailable,
    artifact_key,
    derive_preview,
    extract_video_first_frame,
    preview_key_prefix,
    resolve_card_preview_key,
    sanitize_html,
)

_JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32 + b"\xff\xd9"
_PDF = b"%PDF-1.7\n1 0 obj\n<< /Type /Catalog >>\nendobj\ntrailer\n<<>>\n%%EOF\n"
_SHA = "a" * 64
_SHA16 = _SHA[:16]


def _fake_run_success(monkeypatch, *, html: str | None = None, pdf: bytes | None = None):
    """把 subprocess.run 换成假 LibreOffice/ffmpeg：按 --outdir 写产物。"""

    def fake_run(cmd, **kwargs):
        if "--convert-to" not in cmd:
            # ffmpeg：输出路径是最后一个参数
            Path(cmd[-1]).write_bytes(_JPEG)
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
        outdir = None
        for i, arg in enumerate(cmd):
            if arg == "--outdir" and i + 1 < len(cmd):
                outdir = Path(cmd[i + 1])
        assert outdir is not None, cmd
        outdir.mkdir(parents=True, exist_ok=True)
        stems = [p for p in Path(str(cmd[-1])).name.split(".") if p]
        stem = stems[0] if stems else "input"
        target = cmd[cmd.index("--convert-to") + 1]
        if target == "pdf":
            (outdir / f"{stem}.pdf").write_bytes(pdf if pdf is not None else _PDF)
        elif target == "html":
            (outdir / f"{stem}.html").write_text(
                html if html is not None else "<p>ok</p>", encoding="utf-8"
            )
        return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

    monkeypatch.setattr(subprocess, "run", fake_run)


def _fake_run_fail(monkeypatch, returncode: int = 1):
    def fake_run(cmd, **kwargs):
        return SimpleNamespace(returncode=returncode, stdout=b"", stderr=b"boom")

    monkeypatch.setattr(subprocess, "run", fake_run)


def _mock_soffice(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda name, *a, **k: "/fake/soffice" if name == "soffice" else None)


def _seed(backend, key: str, data: bytes = _PDF) -> None:
    """单测前置：把原件放进 fake 存储（转换引擎只认对象键，不认本地路径）。"""
    backend.put_object(key, data)


# ── 必测 1：mock 成功 → 派生 key + 缓存命中不重转 ────────────────────────────
def test_office_success_produces_derived_key_and_cache_hit(monkeypatch):
    _mock_soffice(monkeypatch)
    calls: list[list[str]] = []
    _fake_run_success(monkeypatch)
    stub = subprocess.run  # 先装桩，再包一层计数，避免递归

    def counted(cmd, **kwargs):
        calls.append(list(cmd))
        return stub(cmd, **kwargs)

    monkeypatch.setattr(subprocess, "run", counted)
    backend = get_storage_backend()
    assert backend is not None
    _seed(backend, "files/u1/a.docx")

    first = derive_preview(
        source_key="files/u1/a.docx",
        kind=KIND_OFFICE,
        file_name="恶意.docx",
        sha256_hex=_SHA,
        backend=backend,
    )
    pdf_key = artifact_key(_SHA, "pdf")
    assert first.preview_key == pdf_key
    assert first.preview_key.startswith(f"{PREVIEW_PREFIX}{_SHA16}/")
    assert backend.object_exists(pdf_key)
    assert backend.object_exists(artifact_key(_SHA, "preview.html"))
    assert len(calls) == 2  # pdf + html 两次转换

    second = derive_preview(
        source_key="files/u1/another-name.docx",
        kind=KIND_OFFICE,
        file_name="另一份.docx",
        sha256_hex=_SHA,
        backend=backend,
    )
    assert second.cached is True
    assert second.preview_key == pdf_key
    assert len(calls) == 2  # 命中缓存：不再调 subprocess


# ── 必测 2：mock 失败 → 不缓存失败态，抛错供上层降级 ──────────────────────────
def test_office_failure_raises_and_does_not_cache(monkeypatch):
    _mock_soffice(monkeypatch)
    _fake_run_fail(monkeypatch)
    backend = get_storage_backend()
    _seed(backend, "files/u1/bad.docx")
    with pytest.raises(PreviewConversionError):
        derive_preview(
            source_key="files/u1/bad.docx",
            kind=KIND_OFFICE,
            sha256_hex="b" * 64,
            backend=backend,
        )
    keys = [k for k in backend._store if k.startswith(PREVIEW_PREFIX)]  # noqa: SLF001
    assert keys == []


# ── 必测 3：恶意 docx 外链剥离（javascript: + http(s) 变不可点击文本）────────
def test_sanitize_html_strips_javascript_and_external_links():
    malicious = (
        '<html><body>'
        '<script>alert(1)</script>'
        '<a href="javascript:alert(document.cookie)">点我</a>'
        '<a href="HTTPS://evil.example/phish">外链</a>'
        '<a href="https://ok.example/path" onclick="steal()">外部</a>'
        '<img src="java&#115;cript:alert(1)" alt="图">'
        '<a href="/safe/relative">站内</a>'
        '</body></html>'
    )
    safe = sanitize_html(malicious)
    assert "javascript:" not in safe.lower()
    assert "<script" not in safe.lower()
    assert "onclick" not in safe.lower()
    assert 'href="https' not in safe.lower()
    assert 'src="java' not in safe.lower()
    # 外链降级为不可点击文本，内容不丢
    assert "https://evil.example/phish" in safe.lower()
    # 站内相对链接保留可点
    assert 'href="/safe/relative"' in safe


def test_malicious_docx_html_is_sanitized_in_artifact(monkeypatch):
    _mock_soffice(monkeypatch)
    _fake_run_success(
        monkeypatch,
        html='<a href="javascript:alert(1)">x</a><a href="http://evil.test">y</a>',
    )
    backend = get_storage_backend()
    _seed(backend, "files/u1/evil.docx")
    result = derive_preview(
        source_key="files/u1/evil.docx",
        kind=KIND_OFFICE,
        sha256_hex="c" * 64,
        backend=backend,
    )
    html = backend.get_object(result.artifacts["preview.html"]).decode("utf-8")
    assert "javascript:" not in html.lower()
    assert 'href="http' not in html.lower()
    assert "http://evil.test" in html  # 变成纯文本


# ── 必测 4：soffice 不在 → PreviewUnavailable 走降级 ─────────────────────────
def test_soffice_missing_raises_unavailable(monkeypatch):
    monkeypatch.setattr(shutil, "which", lambda *a, **k: None)
    monkeypatch.setattr(settings, "preview_soffice_path", "")
    with pytest.raises(PreviewUnavailable):
        derive_preview(
            source_key="files/u1/x.docx",
            kind=KIND_OFFICE,
            sha256_hex="d" * 64,
            backend=get_storage_backend(),
        )


# ── 必测 5：视频首帧成功 + 失败降级 ──────────────────────────────────────────
def test_video_firstframe_success_and_failure(monkeypatch):
    _fake_run_success(monkeypatch)
    backend = get_storage_backend()
    _seed(backend, "files/u1/v.mp4", _JPEG)
    ok = derive_preview(
        source_key="files/u1/v.mp4",
        kind=KIND_VIDEO,
        sha256_hex="e" * 64,
        backend=backend,
    )
    frame_key = artifact_key("e" * 64, "firstframe.jpg")
    assert ok.preview_key == frame_key
    assert backend.get_object(frame_key).startswith(b"\xff\xd8\xff")

    _fake_run_fail(monkeypatch)
    _seed(backend, "files/u1/v2.mp4", _JPEG)
    with pytest.raises(PreviewConversionError):
        derive_preview(
            source_key="files/u1/v2.mp4",
            kind=KIND_VIDEO,
            sha256_hex="f" * 64,
            backend=backend,
        )
    assert not backend.object_exists(artifact_key("f" * 64, "firstframe.jpg"))


def test_extract_video_first_frame_returns_none_on_bad_bytes(monkeypatch):
    _fake_run_fail(monkeypatch)
    assert extract_video_first_frame(b"not a video") is None


# ── 必测 6：PDF 缩略图按裁定未实现，PDF 走原生票 ──────────────────────────────
def test_pdf_uses_native_ticket_and_never_calls_external_converter(monkeypatch):
    """PDF 卡片预览始终指原件（原生 + 分片）；首页缩略图是可选附加派生件。"""
    def forbidden_run(cmd, **kwargs):
        raise AssertionError(f"PDF 不应调用外部转换: {cmd}")

    monkeypatch.setattr(subprocess, "run", forbidden_run)
    result = derive_preview(
        source_key="files/u1/manual.pdf",
        kind=KIND_PDF,
        sha256_hex="9" * 64,
        backend=get_storage_backend(),
    )
    assert result.preview_key == "files/u1/manual.pdf"  # 原生票，不是派生键
    assert result.artifacts == {}  # 假后端里无 PDF 原件 → 跳过缩略图
    assert result.engine == "native"


# ── 必测 7：图片/音频原生，不触发转换 ────────────────────────────────────────
@pytest.mark.parametrize("kind", [KIND_IMAGE, KIND_AUDIO, KIND_PDF])
def test_native_kinds_do_not_convert(monkeypatch, kind):
    def forbidden_run(cmd, **kwargs):
        raise AssertionError(f"原生类型不应调用外部转换: {cmd}")

    monkeypatch.setattr(subprocess, "run", forbidden_run)
    backend = get_storage_backend()
    result = derive_preview(
        source_key="files/u1/orig.bin",
        kind=kind,
        sha256_hex="1" * 64,
        backend=backend,
    )
    assert result.preview_key == "files/u1/orig.bin"  # 原生票，不指派生键
    assert result.artifacts.get("pdf") is None  # 原生类型不派生 Office PDF
    # PDF 允许有附加首页缩略图（PyMuPDF 真实渲染），但绝不能调外部转换（上面 forbidden_run 已守）


# ── 必测 8：卡片降级 —— 无派生件则 download_only，不编造 preview_url ───────────
def test_card_download_only_without_derived_preview():
    row = {
        "id": "content-1",
        "file_name": "合同.docx",
        "content_type": KIND_OFFICE,
        "file_kind": KIND_OFFICE,
        "mime": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "created_at": None,
        "size_bytes": 123,
        "cos_key": "files/u1/合同.docx",
        "thumbnail_key": None,
        "extra": {},
    }
    assert resolve_card_preview_key(row) is None
    card, ok = build_card(
        row,
        sign_preview=lambda key, ttl: f"preview://{key}",
        sign_download=lambda key, ttl: f"download://{key}",
    )
    assert ok is True
    assert card is not None
    assert card["download_only"] is True
    assert card["preview_url"] is None


def test_card_points_to_derived_key_after_conversion():
    derived = f"{PREVIEW_PREFIX}{_SHA16}/pdf"
    row = {
        "id": "content-2",
        "file_name": "合同.docx",
        "content_type": KIND_OFFICE,
        "file_kind": KIND_OFFICE,
        "mime": "application/pdf",
        "created_at": None,
        "size_bytes": 123,
        "cos_key": "files/u1/合同.docx",
        "thumbnail_key": None,
        "extra": {"preview_key": derived},
    }
    assert resolve_card_preview_key(row) == derived
    card, ok = build_card(
        row,
        sign_preview=lambda key, ttl: f"preview://{key}",
        sign_download=lambda key, ttl: f"download://{key}",
    )
    assert ok and card is not None
    assert card["preview_url"] == f"preview://{derived}"
    assert card["download_only"] is False


def test_pdf_card_keeps_native_key():
    row = {
        "id": "content-3",
        "file_name": "手册.pdf",
        "content_type": KIND_PDF,
        "file_kind": KIND_PDF,
        "mime": "application/pdf",
        "created_at": None,
        "size_bytes": 10,
        "cos_key": "files/u1/手册.pdf",
        "thumbnail_key": None,
        "extra": {},
    }
    assert resolve_card_preview_key(row) == "files/u1/手册.pdf"


def test_key_layout():
    assert preview_key_prefix(_SHA) == f"{PREVIEW_PREFIX}{_SHA16}"
    assert artifact_key(_SHA, "pdf") == f"{PREVIEW_PREFIX}{_SHA16}/pdf"
    assert artifact_key(_SHA, "firstframe.jpg") == f"{PREVIEW_PREFIX}{_SHA16}/firstframe.jpg"
    assert artifact_key("z" * 64, "firstframe.jpg").endswith("/firstframe.jpg")
    assert hashlib.sha256(_PDF).hexdigest()[:16] != _SHA16


# ── 必测 9：worker 成功回写 extra.preview_key；失败不写（不缓存失败态）──────────
def test_worker_persists_preview_key_and_failure_writes_nothing(monkeypatch):
    from app.workers import preview_job

    backend = get_storage_backend()
    canonical = artifact_key(_SHA, "pdf")
    backend.put_object(canonical, _PDF)

    derived = DerivedPreview(
        preview_key=canonical,
        artifacts={"pdf": canonical},
        cached=False,
        engine="libreoffice",
    )
    monkeypatch.setattr(preview_job, "derive_preview", lambda **kwargs: derived)

    row = SimpleNamespace(
        id="11111111-1111-4111-8111-111111111111",
        user_id="u1",
        cos_key="files/u1/a.docx",
        file_kind=KIND_OFFICE,
        file_name="a.docx",
        extra={},
        deleted_at=None,
    )
    executed: list[object] = []

    class FakeSession:
        def get(self, model, key):
            return row

        def execute(self, statement):
            executed.append(statement)
            # 模拟 DB 应用 UPDATE：从 SQLAlchemy Update 的绑定参数里取 extra
            for column, bind in getattr(statement, "_values", {}).items():
                if getattr(column, "name", "") == "extra":
                    row.extra = bind.value
            return self

        def commit(self):
            return None

        def rollback(self):
            return None

        def close(self):
            return None

    monkeypatch.setattr(preview_job, "SessionLocal", FakeSession)
    summary = preview_job.preview_worker(str(row.id))
    assert summary["status"] == "ok"
    assert executed, "成功路径应写回 extra"
    assert row.extra.get("preview_key") == canonical  # A 方案：规范键直签，无双写别名
    assert backend.object_exists(row.extra["preview_key"])

    # 失败路径：不写 extra、不执行 update
    executed.clear()
    row.extra = {}

    def failing(**kwargs):
        raise PreviewConversionError("mock conversion failed")

    monkeypatch.setattr(preview_job, "derive_preview", failing)
    summary = preview_job.preview_worker(str(row.id))
    assert summary["status"] == "unavailable"
    assert executed == []
    assert row.extra == {}


def test_enqueue_preview_never_raises(monkeypatch):
    from app.core import queue as core_queue
    from app.workers import preview_job

    monkeypatch.setattr(settings, "preview_enabled", True)
    monkeypatch.setattr(
        core_queue, "redis", SimpleNamespace(set=lambda *a, **k: True)
    )

    def broken_enqueue(*args, **kwargs):
        raise RuntimeError("redis down")

    monkeypatch.setattr(core_queue, "enqueue_unique", broken_enqueue)
    assert preview_job.enqueue_preview("content-1") is False  # 吞异常，不抛出

    # 正常路径：进独立 preview 队列，content_id 同时作幂等 key 与任务参数
    seen: dict[str, object] = {}

    def fake_unique(func, key, *args, **kwargs):
        seen.update(func=func, key=key, args=args, kwargs=kwargs)
        return object()

    monkeypatch.setattr(core_queue, "enqueue_unique", fake_unique)
    assert preview_job.enqueue_preview("content-2") is True
    assert seen["func"] is preview_job.preview_worker
    assert seen["key"] == "content-2"
    assert seen["args"] == ("content-2",)
    assert seen["kwargs"]["queue_name"] == preview_job.QUEUE_PREVIEW == "preview"


# ── 必测 10：A 方案 —— previews/ 键可签票，但跨用户票据必失败 ─────────────────
def test_previews_key_ticket_bound_to_signer(monkeypatch):
    import time

    from app.services.external.media_url import _sign, verify_media
    from app.services.storage_keys import is_media_key_allowed

    key = f"{PREVIEW_PREFIX}{'a' * 16}/pdf"
    assert is_media_key_allowed(key) is True
    exp = int(time.time()) + 300
    sig_a = _sign(key, exp, "user-a")
    assert verify_media(key, exp, "user-a", sig_a) == (True, "")
    ok, reason = verify_media(key, exp, "user-b", sig_a)
    assert ok is False and reason == "bad_sig"  # 跳过 uid 段校验没开洞


# ── 必测 11：上传成功后调 enqueue_preview；入队失败不影响 200/返回体 ────────────
def _call_upload_file(monkeypatch, *, preview_impl):
    from app.api.contents import file_upload as upload_mod
    from app.ports.file_intake import IntakeReceipt
    from app.services.file_kinds import SNIFF_OK, SniffResult

    class FakeDB:
        """端点只用 db.get(Content, id) 回读刚写入的行做回执投影。"""

        def get(self, model, key):
            return SimpleNamespace(id=key)

    class FakeIntake:
        """A1：持久化编排已搬进 FileIntakePort，注入替身即可（无需真存储/真库）。"""

        def __init__(self) -> None:
            self.calls: list[dict] = []

        def store_and_enqueue(self, user_id, data, filename, kind, mime, text, meta):
            self.calls.append(
                {
                    "user_id": user_id,
                    "filename": filename,
                    "kind": kind,
                    "mime": mime,
                    "text": text,
                    "meta": dict(meta),
                }
            )
            return IntakeReceipt(
                content_id="11111111-1111-4111-8111-111111111111",
                cos_key=f"files/{user_id}/fake.docx",
                file_kind=kind,
                mime=mime,
                text=text,
            )

    sentinel = {"content_id": "sentinel"}
    intake = FakeIntake()
    monkeypatch.setattr(upload_mod, "_read_upload_bounded", lambda f, n: (b"fake", KIND_OFFICE))
    monkeypatch.setattr(
        upload_mod, "sniff_and_check",
        lambda data, name, size=None: SniffResult(True, KIND_OFFICE, "", SNIFF_OK),
    )
    monkeypatch.setattr(upload_mod, "build_search_text", lambda *a, **k: "正文")
    monkeypatch.setattr(upload_mod, "_to_out", lambda row: sentinel)
    # file_upload 在函数体内局部 import enqueue_preview，打桩打在源模块上
    from app.workers import preview_job

    monkeypatch.setattr(preview_job, "enqueue_preview", preview_impl)
    user = SimpleNamespace(id="11111111-1111-4111-8111-111111111111")
    return upload_mod.upload_file(
        file=SimpleNamespace(filename="a.docx", file=None),
        meta="{}",
        db=FakeDB(),
        intake=intake,
        user=user,
    )


def test_upload_success_enqueues_preview(monkeypatch):
    called: list[str] = []
    resp = _call_upload_file(monkeypatch, preview_impl=called.append)
    assert resp.data == {"content_id": "sentinel"}
    assert len(called) == 1  # 上传成功后立即预转


def test_upload_still_200_when_enqueue_fails(monkeypatch):
    def broken(cid):
        raise RuntimeError("redis down")

    resp = _call_upload_file(monkeypatch, preview_impl=broken)
    assert resp.data == {"content_id": "sentinel"}  # 返回体完全不变


# ── QA 打回修复的回归断言（2026-11-28）─────────────────────────────────
@pytest.mark.parametrize(
    "tag",
    ["svg", "style", "iframe", "object", "form", "math", "template", "embed", "script"],
)
def test_self_closing_drop_tag_does_not_swallow_following_body(tag):
    """自闭合危险标签没有 endtag——不得递增 drop_depth 吞掉后续正文。"""
    safe = sanitize_html(f"<p>前</p><{tag}/><p>后</p>")
    assert "前" in safe and "后" in safe, f"<{tag}/> 吞掉了后续正文"
    assert f"<{tag}" not in safe.lower(), "危险自闭合标签本身应被剥掉"


def test_derived_key_content_type_is_not_image_jpeg():
    """派生键无点扩展名：content_type_for 必须按 kind 段判，否则 PDF/HTML 渲染失败。"""
    from app.services.external.media_url import content_type_for

    assert content_type_for(f"{PREVIEW_PREFIX}{_SHA16}/pdf") == "application/pdf"
    assert content_type_for(f"{PREVIEW_PREFIX}{_SHA16}/preview.html").startswith("text/html")
    assert content_type_for(f"{PREVIEW_PREFIX}{_SHA16}/thumb.png") == "image/png"
    # 不误伤既有命名空间
    assert content_type_for("photos/U1/a.jpg") == "image/jpeg"


def test_real_signer_preview_ttl_is_300_seconds(monkeypatch):
    """走真实 _signers（不是测试自己的 lambda signer）——承诺 §313 预览票 5 分钟。

    QA 实证：既有 test_agent_file.py 的 ttl=300 断言用自建 signer，绕过 _signers，
    放任派生键被 preview_url_ttl=86400 覆盖成 24h 仍假绿。
    """
    from app.api.contents import agent_file

    captured: dict = {}

    class FakeBackend:
        def get_download_url(self, key, user_id="", ttl=900, content_disposition=None):
            captured.update(key=key, user_id=user_id, ttl=ttl, disposition=content_disposition)
            return "https://sig/preview"

    # A1（2026-11-28）：签票能力经 L2 `StoragePort` 注入（`_signers(user_id, storage)`），
    # 端点不再持 `get_storage_backend` 引用；这里把假后端包进真实适配器验证委托链。
    from app.infra.storage import StorageBackendAdapter

    preview, _download = agent_file._signers("user-a", StorageBackendAdapter(FakeBackend()))
    # 派生键（正是此前被覆盖成 86400 的那条路径）
    preview(f"{PREVIEW_PREFIX}{_SHA16}/pdf", 300)
    assert captured["ttl"] == 300, "派生键预览票必须是 5 分钟"
    assert captured["disposition"] == "inline"
    # 原生 PDF 同样是 300
    preview("files/user-a/体检报告.pdf", 300)
    assert captured["ttl"] == 300


# ── PDF 首页缩略图：真实 PyMuPDF 渲染（非 mock）────────────────────────────
def test_pdf_thumbnail_real_render_with_pymupdf():
    """PyMuPDF 装不上是误判（pypi 源超时，换镜像即可）；这里真实渲染中文 PDF。"""
    pymupdf = pytest.importorskip("pymupdf")
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_text((72, 72), "体检报告 Physical Exam", fontname="china-s", fontsize=16)
    pdf_bytes = doc.tobytes()
    doc.close()
    assert pdf_bytes.startswith(b"%PDF")

    from app.services.preview_derive import ARTIFACT_THUMB, render_pdf_first_page

    thumb = render_pdf_first_page(pdf_bytes)
    assert thumb and thumb.startswith(b"\x89PNG\r\n\x1a\n"), "真实渲染应产出 PNG"

    # 走完整 derive_preview：原件指回自身，缩略图进 artifacts
    backend = get_storage_backend()
    backend.put_object("files/u1/体检报告.pdf", pdf_bytes)
    result = derive_preview(
        source_key="files/u1/体检报告.pdf", kind=KIND_PDF,
        sha256_hex=hashlib.sha256(pdf_bytes).hexdigest(), backend=backend,
    )
    assert result.preview_key == "files/u1/体检报告.pdf"
    assert ARTIFACT_THUMB in result.artifacts
    assert result.engine == "pymupdf"
    assert backend.object_exists(result.artifacts[ARTIFACT_THUMB])
