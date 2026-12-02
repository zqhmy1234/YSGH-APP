"""T2 服务间端点：文件卡片 / 导出 / C1 关联 —— 测试先行（2026-11-27）

纯逻辑用例不依赖 PG/Qdrant/Redis，裸 `uv run --with pytest` 环境可跑；
需要真实 DB + FastAPI 的端到端用例标 integration 并显式 skip。

钉死的用户可感知承诺（§D1 / §C1 / §C2）：
  · 卡片字段齐全：id / 名 / 类型 / 时间 / 大小 / 预览 URL(5min) / 下载 URL(15min)
  · 三态失败：not_found / rejected / unavailable；签票失败不给空 URL、不编造
  · Office 没有派生预览 → 降级"仅下载"，不返回假预览
  · C2：空收藏不给链接；非空 → Markdown 落存储 + 15min 签名 URL
  · C1：memory_id 必须是 m_<12hex>；整数 ID 明确参数错；关联幂等
"""
from __future__ import annotations

import ast
from pathlib import Path

import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
AGENT_FILE_MODULE = BACKEND_ROOT / "app" / "api" / "contents" / "agent_file.py"
# 2026-12-01（#50 拆模块）：App 收藏检索从 agent_file.py 搬到 agent_favorites.py，
# 原因是 agent_file.py 已到 590 行、再加端点会越过结构棘轮 600 行阈值。
AGENT_FAVORITES_MODULE = BACKEND_ROOT / "app" / "api" / "contents" / "agent_favorites.py"
HELPERS_MODULE = BACKEND_ROOT / "app" / "services" / "file_cards.py"

FAKE_USER = "22222222-2222-4222-8222-222222222222"


def _row(**kwargs) -> dict:
    """一条 contents 记录的极简投影（纯 dict，不 import sqlalchemy）。"""
    base: dict = {
        "id": "11111111-1111-4111-8111-111111111111",
        "file_name": "房产证扫描件.pdf",
        "content_type": "pdf",
        "file_kind": "pdf",
        "mime": "application/pdf",
        "size_bytes": 2_300_000,
        "created_at": "2026-08-12T10:00:00+00:00",
        "cos_key": f"files/{FAKE_USER}/abc.pdf",
        "thumbnail_key": None,
        "extra": {},
    }
    base.update(kwargs)
    return base


# ── 1. 卡片字段与三态 ─────────────────────────────────────────────────────
@pytest.mark.unit
def test_card_has_all_user_visible_fields_and_ttls() -> None:
    from app.services.file_cards import DOWNLOAD_TTL, PREVIEW_TTL, build_card

    calls: list[tuple[str, int]] = []

    def signer(key: str, ttl: int) -> str:
        calls.append((key, ttl))
        return f"https://sig/{key}?ttl={ttl}"

    card, ok = build_card(_row(), sign_preview=signer, sign_download=signer)
    assert ok is True
    assert card is not None
    assert card["content_id"] == "11111111-1111-4111-8111-111111111111"
    assert card["file_name"] == "房产证扫描件.pdf"
    assert card["file_kind"] == "pdf"
    assert card["size_bytes"] == 2_300_000
    assert card["created_at"] == "2026-08-12T10:00:00+00:00"
    assert card["download_url"].startswith("https://sig/")
    assert card["preview_url"].startswith("https://sig/")
    assert PREVIEW_TTL == 300 and DOWNLOAD_TTL == 900
    assert (card["download_url"].endswith("ttl=900"))
    assert (card["preview_url"].endswith("ttl=300"))


@pytest.mark.unit
def test_signing_failure_never_fabricates_url() -> None:
    from app.services.file_cards import build_card

    def broken(_key: str, _ttl: int) -> str:
        raise RuntimeError("COS 故障")

    card, ok = build_card(_row(), sign_preview=broken, sign_download=broken)
    assert ok is False
    assert card is None, "签票失败绝不给空 URL/编造 URL"


@pytest.mark.unit
def test_download_failure_marks_unavailable_even_if_preview_ok() -> None:
    from app.services.file_cards import build_card

    card, ok = build_card(
        _row(),
        sign_preview=lambda key, ttl: "https://sig/preview",
        sign_download=lambda key, ttl: "",
    )
    assert ok is False and card is None


@pytest.mark.unit
@pytest.mark.parametrize(
    "row, expected_preview",
    [
        (_row(content_type="office", cos_key=f"files/{FAKE_USER}/a.docx"), None),
        (
            _row(
                content_type="office",
                extra={"preview_key": f"previews/{FAKE_USER}/a.pdf"},
                cos_key=f"files/{FAKE_USER}/a.docx",
            ),
            f"https://sig/previews/{FAKE_USER}/a.pdf?ttl=300",
        ),
        (_row(content_type="image"), f"https://sig/files/{FAKE_USER}/abc.pdf?ttl=300"),
    ],
)
def test_office_without_derived_preview_degrades_to_download_only(
    row: dict, expected_preview: str | None
) -> None:
    from app.services.file_cards import build_card

    def signer(key: str, ttl: int) -> str:
        return f"https://sig/{key}?ttl={ttl}"

    card, ok = build_card(row, sign_preview=signer, sign_download=signer)
    assert ok is True
    assert card is not None
    assert card["preview_url"] == expected_preview
    assert card["download_only"] is (expected_preview is None)


@pytest.mark.unit
def test_failure_states_are_explicit() -> None:
    from app.services.file_cards import RESULT_NOT_FOUND, RESULT_REJECTED, RESULT_UNAVAILABLE, result

    assert result(RESULT_NOT_FOUND).status == "not_found"
    assert result(RESULT_REJECTED).status == "rejected"
    assert result(RESULT_UNAVAILABLE).status == "unavailable"
    assert result(RESULT_NOT_FOUND).items == []


# ── 2. C2 导出 ───────────────────────────────────────────────────────────
@pytest.mark.unit
def test_empty_markdown_never_returns_a_link() -> None:
    from app.services.file_cards import EMPTY_MARKDOWN_MESSAGE, validate_markdown

    with pytest.raises(ValueError) as exc:
        validate_markdown("   \n\t ")
    assert EMPTY_MARKDOWN_MESSAGE in str(exc.value)


@pytest.mark.unit
def test_markdown_export_filename_is_safe() -> None:
    from app.services.file_cards import export_object_key

    key = export_object_key(FAKE_USER, "体检报告 / 收藏")
    assert key.startswith(f"exports/{FAKE_USER}/")
    assert key.endswith(".md")
    assert "/" not in key.split("/")[-1]
    assert " " not in key.split("/")[-1]
    assert ".." not in key


# ── 3. C1 关联 ───────────────────────────────────────────────────────────
@pytest.mark.unit
def test_memory_id_must_be_string_pattern() -> None:
    from app.services.file_cards import validate_link_input

    assert validate_link_input(12, "m_abcdef123456") == (12, "m_abcdef123456")
    with pytest.raises(ValueError, match="m_"):
        validate_link_input(12, 99)  # type: ignore[arg-type]
    for bad in ("m_ABCDEF123456", "m_short", "abcdef123456", 123):
        with pytest.raises(ValueError):
            validate_link_input(12, bad)  # type: ignore[arg-type]


@pytest.mark.unit
def test_memory_active_rule() -> None:
    """已失效（valid_to 非空）/ 被替代的记忆不能关联。"""
    from app.services.file_cards import is_active_memory

    assert is_active_memory({"valid_to": None, "superseded_by": None}) is True
    assert is_active_memory({"valid_to": "2026-09-01", "superseded_by": None}) is False
    assert is_active_memory({"valid_to": None, "superseded_by": "m_abcdef123456"}) is False


# ── 4. 端点接线（AST 守卫：漏挂 = Agent 侧调不通）─────────────────────────
@pytest.mark.unit
def test_agent_endpoints_wired_with_service_auth_and_hidden_schema() -> None:
    tree = ast.parse(AGENT_FILE_MODULE.read_text(encoding="utf-8"))
    routes = {
        node.decorator_list[i].args[0].value: node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef)
        for i, dec in enumerate(node.decorator_list)
        if (
            isinstance(dec, ast.Call)
            and isinstance(dec.func, ast.Attribute)
            and dec.func.attr in ("get", "post", "delete")
            and dec.args
            and isinstance(dec.args[0], ast.Constant)
        )
    }
    assert "/agent/file" in routes
    assert "/agent/export" in routes
    assert "/agent/collection-link" in routes
    assert "/agent/collection" in routes
    assert "/agent/collection/{collection_id}" in routes
    for path, fn in routes.items():
        dec = next(
            d for d in fn.decorator_list if isinstance(d, ast.Call) and d.args
        )
        keywords = {kw.arg: kw.value for kw in dec.keywords}
        assert "include_in_schema" in keywords, path
        assert isinstance(keywords["include_in_schema"], ast.Constant)
        assert keywords["include_in_schema"].value is False, path
        defaults = [ast.unparse(d) for d in fn.args.defaults]
        assert any("agent_service_user" in d for d in defaults), path


@pytest.mark.unit
def test_collection_write_payload_is_normalized_before_insert() -> None:
    """B2/B5 写迁 HTTP：backend 重新校验枚举与字段，不信 agent 自报。"""
    from app.services.file_cards import normalize_collection_payload

    payload = normalize_collection_payload(
        {
            "content": "2026年10月1日李桂芳在洱海边很开心",
            "content_type": "文章",
            "topics": ["旅行", "旅行", ""],
            "mood": "愉悦",
            "title": "  洱海骑行  ",
        }
    )
    assert payload["content_type"] == "文章"
    assert payload["topics"] == ["旅行"]
    assert payload["title"] == "洱海骑行"
    assert "user_id" not in payload  # 归属只能取自 agent_service_user
    with pytest.raises(ValueError):
        normalize_collection_payload({"content": "x", "content_type": "非法类型"})


# ── 5. 端到端（需 PG + Redis + FastAPI，裸验证环境跳过）──────────────────
def _minimal_pdf_bytes(text: str) -> bytes:
    """最小可解析 PDF：一条 BT/ET 文本流（与 test_file_intake 同一构造口径）。"""
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = ("BT /F1 12 Tf 72 720 Td (" + escaped + ") Tj ET\n").encode("utf-8")
    head = f"%PDF-1.7\n1 0 obj\n<< /Length {len(stream)} >>\n".encode("ascii")
    return head + b"stream\n" + stream + b"endstream\nendobj\n%%EOF\n"


@pytest.mark.integration
def test_find_file_card_and_sensitive_search_e2e(monkeypatch) -> None:
    """真实链路：用户上传房产证 → agent 用 find_file 找回 → 拿到 15 分钟签名下载票。

    2026-11-29 修复（原用例在任何环境都跑不绿）：
      · 依赖 `YISHU_AGENT_TOKEN` 环境变量 —— 没有任何 fixture 设过，未设即 KeyError；
      · 依赖库中预置「房产证扫描件.pdf」—— 没有任何 fixture 创建过，补上前置后变 not_found。
    现改为自给自足：用例自持入站 token、自己登录造用户、自己上传文件。
    """
    pytest.importorskip("sqlalchemy")
    pytest.importorskip("fastapi")
    import os
    import uuid

    if not os.environ.get("YISHU_TEST_DATABASE_URL"):
        pytest.skip("需 YISHU_TEST_DATABASE_URL + FastAPI client（--noconftest 下不可用）")

    from app.core.config import settings
    from app.main import app
    from fastapi.testclient import TestClient

    agent_token = "e2e-agent-token-local"  # noqa: S105 - synthetic test credential
    monkeypatch.setattr(settings, "agent_service_token_inbound", agent_token)

    with TestClient(app) as client:
        login = client.post(
            "/api/v1/auth/wechat",
            json={"code": f"af-{uuid.uuid4().hex[:10]}", "device_id": "agent-file-e2e"},
        )
        assert login.status_code == 200, login.text
        token_data = login.json()["data"]
        user_id = token_data["user"]["id"]
        auth = {"Authorization": f"Bearer {token_data['access_token']}"}

        upload = client.post(
            "/api/v1/contents/upload-file",
            files={
                "file": (
                    "房产证扫描件.pdf",
                    _minimal_pdf_bytes("房屋所有权人 李桂芳 不动产权证 第 0031842 号"),
                    "application/pdf",
                )
            },
            data={"meta": "{}"},
            headers=auth,
        )
        assert upload.status_code == 200, upload.text

        headers = {"X-Agent-Token": agent_token, "X-On-Behalf-Of": user_id}
        r = client.get("/api/v1/contents/agent/file?q=房产证", headers=headers)
        assert r.status_code == 200, r.text
        data = r.json()["data"]
        assert data["status"] == "ok", data
        assert data["items"][0]["file_name"] == "房产证扫描件.pdf"

        # 下载票：真实对象存储（COS/MinIO/S3）是 http 绝对地址；fake 后端是
        # `/api/v1/media/...` 相对签名路径（同一签发语义，走 media 路由下发）。
        # 断言两种后端都必须带签名参数与 attachment 处置，比单看 http 前缀更强。
        url = data["items"][0]["download_url"]
        assert url, "下载 URL 不得为空"
        assert url.startswith("http") or url.startswith("/api/v1/media/"), url
        assert "exp=" in url and "uid=" in url, f"下载票必须带过期与归属签名：{url}"
        assert "disposition=attachment" in url, f"下载必须走 attachment：{url}"
        assert data["expires_in"] == 900


# ══════════════ 6. C2 后端重查收藏域（新契约 · 审计闭合）═══════════════
@pytest.mark.unit
def test_export_schema_removes_markdown_and_rejects_injected_bytes() -> None:
    """契约：请求体只有 scope/collection_ids；塞 markdown 字节必须被拒。"""
    from app.schemas.agent_file import MarkdownExportIn
    from pydantic import ValidationError

    fields = set(MarkdownExportIn.model_fields)
    assert "markdown" not in fields, "markdown 字段已删除——backend 绝不信任 agent 送来的字节"
    assert "scope" in fields and "collection_ids" in fields
    req = MarkdownExportIn()
    assert req.scope == "all" and req.collection_ids == []
    with pytest.raises(ValidationError):
        MarkdownExportIn(markdown="伪造的全量敏感记忆", scope="all")


@pytest.mark.unit
def test_collection_markdown_matches_agent_four_element_format() -> None:
    """backend 拼的 Markdown 必须与 agent 原 build_collection_markdown 同格式。"""
    from app.services.file_cards import build_collection_markdown

    rows = [
        {
            "content_type": "文章", "title": "洱海骑行攻略", "source": "https://x.test/a",
            "topics": ["旅行", "云南"], "content": "正文A",
        },
        {
            "content_type": "文章", "title": None, "source": "", "topics": [], "content": "正文B",
        },
        {
            "content_type": "数据", "title": "体检数据", "source": "本地", "topics": None,
            "content": "正文C",
        },
    ]
    md = build_collection_markdown(rows)
    assert md.startswith("# 我的收藏\n")
    assert "## 文章" in md and "## 数据" in md
    assert "### 洱海骑行攻略" in md and "### （无标题）" in md
    assert "- 来源：https://x.test/a" in md
    assert "- 主题：旅行、云南" in md
    assert "- 来源：" not in md.split("### （无标题）")[1].split("###")[0]
    assert "正文A" in md and "正文B" in md and "正文C" in md
    with pytest.raises(ValueError):
        build_collection_markdown([])


@pytest.mark.unit
def test_like_wildcards_are_escaped() -> None:
    """%/_ 是 LIKE 通配符，必须转义后才是字面量。"""
    from app.services.file_cards import escape_like

    assert escape_like("100%_x") == "100\\%\\_x"
    assert escape_like("a\\b") == "a\\\\b"
    assert escape_like("房产证") == "房产证"


@pytest.mark.unit
def test_agent_file_source_uses_ilike_escape_parameter() -> None:
    """AST 守卫：q 的 LIKE 必须带 escape 参数，不能裸 f'%{q}%'。"""
    import ast

    tree = ast.parse(AGENT_FILE_MODULE.read_text(encoding="utf-8"))
    ilike_calls = [
        n for n in ast.walk(tree)
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Attribute)
        and n.func.attr == "ilike"
    ]
    assert ilike_calls, "未找到 ilike 调用"
    for call in ilike_calls:
        kws = {kw.arg for kw in call.keywords}
        assert "escape" in kws, "ilike 缺 escape= → 通配符未按字面量处理"


# ══════════════ 7. 预览 inline / 下载 attachment（§D1）═══════════════
@pytest.mark.unit
def test_cos_presign_passes_response_content_disposition(monkeypatch) -> None:
    """签名 URL 必须携带 response-content-disposition（inline / attachment）。"""
    from urllib.parse import urlencode

    from app.services.external import storage as st

    captured: dict = {}

    class _FakeClient:
        def get_presigned_url(self, **kwargs):
            captured.update(kwargs)
            params = kwargs.get("Params") or {}
            return "https://cos.test/signed?" + urlencode(params)

    monkeypatch.setattr(st, "build_cos_raw_client", _FakeClient)
    monkeypatch.setattr(st.settings, "cos_bucket", "test-bucket", raising=False)
    backend = st.CosStorageBackend()

    preview = backend.get_download_url("k.md", user_id="u", ttl=300, content_disposition="inline")
    assert "inline" in preview
    assert captured["Params"]["response-content-disposition"] == "inline"

    export = backend.get_download_url(
        "k.md", user_id="u", ttl=900,
        content_disposition='attachment; filename="collection.md"',
    )
    assert "attachment" in export
    assert captured["Params"]["response-content-disposition"].startswith("attachment")


@pytest.mark.unit
def test_fake_and_fs_backends_pass_content_disposition_through() -> None:
    """fs/fake 共用的 HMAC 票据也要透传 disposition 提示（供媒体端点设置响应头）。"""
    from app.services.external.storage import FakeStorageBackend, _with_disposition

    url = FakeStorageBackend().get_download_url(
        "files/u/a.pdf", user_id="u", ttl=900, content_disposition="inline"
    )
    assert url and "disposition=inline" in url
    # fs 后端走同一 helper（不落盘即可验证透传逻辑）。
    assert "disposition=inline" in _with_disposition(
        "/api/v1/media/files/u/a.pdf?exp=1&uid=u&sig=x", "inline"
    )


@pytest.mark.unit
def test_attachment_filename_is_sanitized() -> None:
    """文件名不能带引号/CRLF/路径分隔符——防响应头注入。"""
    from app.services.file_cards import attachment_filename

    mixed = attachment_filename("体检报告 / 收藏.md")
    assert mixed.endswith(".md")
    assert mixed.isascii(), "非 ASCII 文件名要降级为安全占位，避免响应头编码问题"
    name = attachment_filename('../../etc/"evil"\r\nX: y.pdf')
    assert "/" not in name and "\\" not in name
    assert '"' not in name and "\r" not in name and "\n" not in name
    assert name and attachment_filename(None)


# ══════════════ 8. 鉴权加固：入站专用 token + OBO 审计 ══════════════
@pytest.mark.unit
def test_inbound_token_config_and_fallback_helper() -> None:
    """入站专用 token 有独立配置项；缺失回退旧 token（向后兼容）。"""
    from types import SimpleNamespace

    from app.core.config import resolve_agent_inbound_token

    assert resolve_agent_inbound_token(
        SimpleNamespace(**{"agent_service_token_inbound": "new-key", "agent_service_token": "old-key"})
    ) == "new-key"
    assert resolve_agent_inbound_token(
        SimpleNamespace(**{"agent_service_token_inbound": "", "agent_service_token": "old-key"})
    ) == "old-key"


@pytest.mark.unit
def test_obo_audit_logs_fingerprint_not_raw_token(monkeypatch, caplog) -> None:
    """OBO 代执行必须留痕；token 只记指纹，绝不记明文。"""
    import logging
    from types import SimpleNamespace

    from app.api import deps

    monkeypatch.setattr(
        deps, "settings",
        SimpleNamespace(**{"agent_service_token": "legacy", "agent_service_token_inbound": "s3cr3t-token"}),
    )
    user_obj = SimpleNamespace(id=FAKE_USER, status=1, deleted_at=None)
    db = SimpleNamespace(get=lambda model, ident: user_obj)
    request = SimpleNamespace(
        headers={"X-Agent-Token": "s3cr3t-token", "X-On-Behalf-Of": FAKE_USER},
        state=SimpleNamespace(request_id="req-123"),
        url=SimpleNamespace(path="/api/v1/contents/agent/export"),
        method="POST",
        client=SimpleNamespace(host="127.0.0.1"),
    )
    with caplog.at_level(logging.INFO):
        resolved = deps.agent_service_user(request, db)
    assert resolved is user_obj
    assert "s3cr3t-token" not in caplog.text, "OBO 审计不得记明文 token"
    assert FAKE_USER in caplog.text and "req-123" in caplog.text


@pytest.mark.unit
def test_legacy_token_still_works_after_inbound_split(monkeypatch) -> None:
    """旧 token + 旧调用方必须仍工作（兼容不破坏）。"""
    from types import SimpleNamespace

    import pytest as _pytest
    from app.api import deps
    from app.core.errors import ApiError

    monkeypatch.setattr(
        deps, "settings",
        SimpleNamespace(**{"agent_service_token": "legacy-token", "agent_service_token_inbound": ""}),
    )
    user_obj = SimpleNamespace(id=FAKE_USER, status=1, deleted_at=None)
    db = SimpleNamespace(get=lambda model, ident: user_obj)
    request = SimpleNamespace(
        headers={"X-Agent-Token": "legacy-token", "X-On-Behalf-Of": FAKE_USER},
        state=SimpleNamespace(), url=SimpleNamespace(path="/x"), method="GET",
        client=SimpleNamespace(host="127.0.0.1"),
    )
    assert deps.agent_service_user(request, db) is user_obj

    bad = SimpleNamespace(**{**request.__dict__, "headers": {"X-Agent-Token": "wrong"}})
    with _pytest.raises(ApiError):
        deps.agent_service_user(bad, db)


# ══════════════ 9. C1 双向关联真实读取 ══════════════
@pytest.mark.unit
def test_linked_schemas_expose_ids_and_titles() -> None:
    """关联回执必须有 id + 标题，不能只回空壳。"""
    from app.schemas.agent_file import (
        CollectionLinkedOut,
        LinkedCollectionOut,
        LinkedMemoryOut,
        MemoryLinkedOut,
    )

    col_out = CollectionLinkedOut(
        collection_id=12,
        linked_memories=[LinkedMemoryOut(memory_id="m_abcdef123456", title="洱海记忆")],
    )
    mem_out = MemoryLinkedOut(
        memory_id="m_abcdef123456",
        linked_collections=[
            LinkedCollectionOut(collection_id=12, title="洱海攻略", content_type="文章")
        ],
    )
    assert col_out.linked_memories[0].memory_id == "m_abcdef123456"
    assert mem_out.linked_collections[0].title == "洱海攻略"


# ══════════════ 10. #14 文件正文 include_text（默认仍不外发）══════════════
@pytest.mark.unit
def test_project_text_truncates_and_never_fakes_empty_success() -> None:
    """正文投影：4000 字截断 + 原文长度如实上报；没正文返回 empty，不是空串。"""
    from app.ports.file_cards import TEXT_MAX_CHARS, project_text

    assert TEXT_MAX_CHARS == 4000, "单份文件上下文预算变动必须同步注释与文档"
    out = project_text("字" * 5000)
    assert len(out["text"]) == TEXT_MAX_CHARS
    assert out["text_chars"] == 5000
    assert out["truncated"] is True
    assert out["text_status"] == "ok"

    exact = project_text("字" * 4000)
    assert exact["truncated"] is False

    empty = project_text("  \n ")
    assert empty["text"] is None and empty["text_status"] == "empty"
    assert empty["text_chars"] == 0 and empty["truncated"] is False
    assert project_text(None)["text_status"] == "empty"


@pytest.mark.unit
def test_text_mode_limits_are_bounded() -> None:
    """一次最多 3 份 × 4000 字，防止"全部文件正文"一次性进上下文。"""
    from app.ports.file_cards import TEXT_MAX_CHARS, TEXT_MODE_MAX_ITEMS

    assert TEXT_MODE_MAX_ITEMS == 3
    assert TEXT_MAX_CHARS * TEXT_MODE_MAX_ITEMS <= 12_000


@pytest.mark.unit
def test_include_text_is_opt_in_and_defaults_off() -> None:
    """默认响应不得带正文：schema 的正文四字段默认 None/False。"""
    from app.schemas.agent_file import AgentFileCard

    card = AgentFileCard(content_id="11111111-1111-4111-8111-111111111111")
    assert card.text is None and card.text_status is None
    assert card.truncated is None and card.text_chars is None

    tree = ast.parse(AGENT_FILE_MODULE.read_text(encoding="utf-8"))
    fn = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "agent_find_file"
    )
    args = {a.arg for a in fn.args.args + fn.args.kwonlyargs}
    assert "include_text" in args


# ══════════════ 11. #50 App 收藏检索（≠ knowledge_collections）════════════
@pytest.mark.unit
def test_favorite_snippet_is_single_line_and_bounded() -> None:
    """收藏摘要必须折叠空白并截断，不能把整篇正文带进搜索结果。"""
    from app.ports.file_cards import FAVORITE_SNIPPET_CHARS, summarize_text

    assert FAVORITE_SNIPPET_CHARS == 200
    out = summarize_text("洱海 骑行\n\n" + "字" * 1000)
    assert "\n" not in out
    assert len(out) == FAVORITE_SNIPPET_CHARS
    assert summarize_text(None) == ""


@pytest.mark.unit
def test_app_favorite_search_route_is_agent_only() -> None:
    """新端点必须：挂 agent 鉴权、不进 OpenAPI、只读 GET。"""
    tree = ast.parse(AGENT_FAVORITES_MODULE.read_text(encoding="utf-8"))
    fn = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.FunctionDef) and node.name == "agent_search_favorites"
    )
    dec = fn.decorator_list[0]
    assert isinstance(dec, ast.Call) and dec.args[0].value == "/agent/favorites"
    assert dec.func.attr == "get"
    keywords = {kw.arg: kw.value for kw in dec.keywords}
    assert keywords["include_in_schema"].value is False
    defaults = [ast.unparse(d) for d in fn.args.defaults]
    assert any("agent_service_user" in d for d in defaults)
    # 参数只有 query/limit，不接受 user_id（归属只能来自服务间身份）
    params = {a.arg for a in fn.args.args}
    assert "query" in params and "limit" in params
    assert "user_id" not in params
