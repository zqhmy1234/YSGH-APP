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
@pytest.mark.integration
def test_find_file_card_and_sensitive_search_e2e() -> None:
    pytest.importorskip("sqlalchemy")
    pytest.importorskip("fastapi")
    import os

    if not os.environ.get("YISHU_TEST_DATABASE_URL"):
        pytest.skip("需 YISHU_TEST_DATABASE_URL + FastAPI client（--noconftest 下不可用）")
    from app.main import app
    from fastapi.testclient import TestClient

    with TestClient(app) as client:
        # 由 conftest 的 agent_headers 工厂提供 X-Agent-Token / X-On-Behalf-Of
        headers = {
            "X-Agent-Token": os.environ["YISHU_AGENT_TOKEN"],
            "X-On-Behalf-Of": os.environ["YISHU_TEST_USER_ID"],
        }
        r = client.get("/api/v1/contents/agent/file?q=房产证", headers=headers)
        assert r.status_code == 200, r.text
        data = r.json()["data"]
        assert data["status"] == "ok"
        assert data["items"][0]["file_name"] == "房产证扫描件.pdf"
        assert data["items"][0]["download_url"].startswith("http")
        assert data["expires_in"] == 900
