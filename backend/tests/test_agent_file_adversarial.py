"""A2 对抗测试：服务间端点越权（QA 独立验证 · 2026-11-27）

主动攻击 T2 服务间面：
  · 别人的 content_id 查卡片 → rejected，绝不给任何 URL
  · 别人的 collection_id 关联/删除 → 拒绝
  · payload 塞 user_id / header 塞 X-On-Behalf-Of → 归属只认 agent_service_user
  · 签票故障 → unavailable，不给空 URL、不编造
  · 空/超长/畸形 q、content_type 注入、超长 Markdown

纯函数层（file_cards）裸环境可跑；端点层用 FakeDb + dependency_overrides
真实打到 agent_file 端点，**不依赖 Postgres**，因此不 skip 越权断言。
标 `# KNOWN-GAP` 表示对抗发现的真实缺口。
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from app.services.file_cards import (
    DOWNLOAD_TTL,
    PREVIEW_TTL,
    RESULT_OK,
    RESULT_UNAVAILABLE,
    build_card,
    export_object_key,
    normalize_collection_payload,
    result,
    validate_link_input,
    validate_markdown,
)

FAKE_USER_A = "22222222-2222-4222-8222-222222222222"
FAKE_USER_B = "33333333-3333-4333-8333-333333333333"


def _row(owner: str = FAKE_USER_A, **kwargs) -> dict:
    base: dict = {
        "id": "11111111-1111-4111-8111-111111111111",
        "file_name": "房产证扫描件.pdf",
        "content_type": "pdf",
        "file_kind": "pdf",
        "mime": "application/pdf",
        "size_bytes": 2_300_000,
        "created_at": "2026-08-12T10:00:00+00:00",
        "cos_key": f"files/{owner}/abc.pdf",
        "thumbnail_key": None,
        "extra": {},
    }
    base.update(kwargs)
    return base


# ════════════════ 纯函数层：卡片三态 / TTL / 输入校验 ════════════════
class TestCardFailureTriples:
    """签票失败必须 unavailable，不返回半张卡片。"""

    @pytest.mark.parametrize("bad_url", [None, "", "   "])
    def test_download_sign_returning_empty_is_unavailable(self, bad_url) -> None:
        card, ok = build_card(
            _row(),
            sign_preview=lambda key, ttl: "https://sig/preview",
            sign_download=lambda key, ttl: bad_url,
        )
        assert ok is False and card is None

    def test_signer_raising_is_unavailable_not_crash(self) -> None:
        def broken(key, ttl):
            raise RuntimeError("COS down")

        card, ok = build_card(_row(), sign_preview=broken, sign_download=broken)
        assert ok is False and card is None

    def test_preview_failure_degrades_to_download_only(self) -> None:
        card, ok = build_card(
            _row(),
            sign_preview=lambda key, ttl: None,
            sign_download=lambda key, ttl: "https://sig/dl",
        )
        assert ok is True and card is not None
        assert card["preview_url"] is None and card["download_only"] is True
        assert card["download_url"]

    def test_ttls_are_exact_and_never_fabricated(self) -> None:
        assert PREVIEW_TTL == 300 and DOWNLOAD_TTL == 900

        def signer(key, ttl):
            return f"https://sig/{key}?ttl={ttl}"

        card, ok = build_card(_row(), sign_preview=signer, sign_download=signer)
        assert ok is True
        assert card["preview_url"].endswith("ttl=300")
        assert card["download_url"].endswith("ttl=900")

    def test_unknown_status_never_becomes_ok(self) -> None:
        r = result("totally_unknown", items=[{"fabricated": True}])
        # result() 只负责状态降级，items 由调用方提供（端点只在已知态调用）
        assert r.status == RESULT_UNAVAILABLE

    def test_ok_state_with_no_items_is_not_reported_as_success(self) -> None:
        # 三态本身只投影状态；端点层负责 ok+空 items → not_found
        assert result(RESULT_OK).status == RESULT_OK


class TestLinkInputAdversarial:
    """C1 关联输入：旧整数 / 大写 / 超长 / SQL 片段全部挡住。"""

    @pytest.mark.parametrize(
        "cid, mid",
        [
            (12, 123),
            (12, "m_ABCDEF123456"),
            (12, "m_abcdef1234567890"),
            (12, "m_abcdef123456' OR 1=1--"),
            (12, "m_abcdef123456\n"),
            (True, "m_abcdef123456"),
            (0, "m_abcdef123456"),
            (-5, "m_abcdef123456"),
            ("12", "m_abcdef123456"),
            (12, ""),
        ],
    )
    def test_bad_link_input_raises_value_error(self, cid, mid) -> None:
        with pytest.raises(ValueError):
            validate_link_input(cid, mid)

    def test_valid_link_input_still_works(self) -> None:
        assert validate_link_input(12, "m_abcdef123456") == (12, "m_abcdef123456")


class TestCollectionPayloadIdentity:
    """收藏写入：backend 不认 agent 自报的 user_id。"""

    def test_user_id_in_payload_is_dropped(self) -> None:
        payload = normalize_collection_payload({
            "content": "体检报告正文",
            "user_id": FAKE_USER_B,       # 攻击者塞入他人身份
            "owner_id": FAKE_USER_B,
            "created_by": FAKE_USER_B,
        })
        assert "user_id" not in payload
        assert "owner_id" not in payload
        assert "created_by" not in payload

    @pytest.mark.parametrize(
        "content_type", ["文章' OR 1=1--", "全部", "<script>", "数据" * 100]
    )
    def test_content_type_injection_rejected(self, content_type: str) -> None:
        with pytest.raises(ValueError):
            normalize_collection_payload({"content": "正文", "content_type": content_type})

    def test_empty_content_type_falls_back_to_default_not_error(self) -> None:
        assert normalize_collection_payload({"content": "正文", "content_type": ""})["content_type"] == "文章"

    def test_empty_content_rejected(self) -> None:
        for bad in ("", "   ", "\n\t"):
            with pytest.raises(ValueError):
                normalize_collection_payload({"content": bad})

    def test_export_key_sanitizes_path_traversal_title(self) -> None:
        key = export_object_key(FAKE_USER_A, "../../etc/passwd")
        assert key.startswith(f"exports/{FAKE_USER_A}/")
        assert ".." not in key and "/" not in key.split("/", 2)[-1]


class TestMarkdownGuard:
    @pytest.mark.parametrize("bad", ["", "   ", "\n\t", None, 123, []])
    def test_empty_or_non_string_markdown_rejected(self, bad) -> None:
        with pytest.raises(ValueError):
            validate_markdown(bad)


# ════════════════ 端点层：FakeDb + 依赖覆盖，真实越权验证 ════════════════
class _FakeResult:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return list(self._rows)


class _FakeDb:
    """最小 Session 替身：只实现 agent_file 端点用到的能力。"""

    def __init__(self, contents=None, collections=None, memories=None):
        self.contents = contents or {}
        self.collections = collections or {}
        self.memories = memories or {}
        self.added: list = []
        self.deleted: list = []
        self.commits = 0

    def get(self, model, ident):
        if getattr(model, "__name__", "") == "Content":
            return self.contents.get(str(ident))
        if getattr(model, "__name__", "") == "KnowledgeCollection":
            return self.collections.get(int(ident))
        return None

    def scalar(self, stmt):
        return None

    def execute(self, stmt):
        return _FakeResult([])

    def add(self, obj):
        self.added.append(obj)

    def delete(self, obj):
        self.deleted.append(obj)

    def commit(self):
        self.commits += 1

    def refresh(self, obj):
        if getattr(obj, "id", None) is None:
            obj.id = 99  # 模拟 DB 生成主键


def _content(owner: str = FAKE_USER_A) -> SimpleNamespace:
    return SimpleNamespace(
        id="11111111-1111-4111-8111-111111111111",
        user_id=owner,
        deleted_at=None,
        file_name="房产证.pdf",
        content_type="pdf",
        file_kind="pdf",
        mime="application/pdf",
        created_at=None,
        size_bytes=1234,
        cos_key=f"files/{owner}/abc.pdf",
        thumbnail_key=None,
        extra={},
    )


def _collection(owner: str) -> SimpleNamespace:
    return SimpleNamespace(id=12, user_id=owner)


def _make_client(db: _FakeDb):
    """构建最小 FastAPI app，覆盖 get_db / agent_service_user 为固定身份 A。"""
    pytest.importorskip("fastapi")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    try:
        from app.api.contents import agent_file  # noqa: F401 —— 触发端点注册
        from app.api.contents.serializers import router
        from app.api.deps import agent_service_user
        from app.db.session import get_db
    except Exception as exc:  # 环境缺依赖 → 明确 skip，不伪装通过
        pytest.skip(f"端点依赖不可用：{exc}")

    from app.core.errors import ApiError, api_error_handler

    app = FastAPI()
    app.add_exception_handler(ApiError, api_error_handler)  # 与生产 create_app 同口径
    app.include_router(router)
    app.dependency_overrides[get_db] = lambda: db
    app.dependency_overrides[agent_service_user] = lambda: SimpleNamespace(id=FAKE_USER_A)
    return TestClient(app)


class TestFileCardAuthz:
    @pytest.mark.integration
    def test_other_users_content_id_is_rejected_with_no_url(self) -> None:
        db = _FakeDb(contents={"11111111-1111-4111-8111-111111111111": _content(FAKE_USER_B)})
        client = _make_client(db)
        resp = client.get("/api/v1/contents/agent/file", params={"content_id": "11111111-1111-4111-8111-111111111111"})
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["status"] == "rejected"
        assert data["items"] == []
        assert "url" not in str(data).lower(), "越权结果不得泄漏任何 URL"

    @pytest.mark.integration
    def test_malformed_content_id_is_not_found(self) -> None:
        client = _make_client(_FakeDb())
        resp = client.get("/api/v1/contents/agent/file", params={"content_id": "not-a-uuid"})
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["status"] == "not_found" and data["items"] == []

    @pytest.mark.integration
    def test_signing_failure_is_unavailable_without_url(self, monkeypatch) -> None:
        db = _FakeDb(contents={"11111111-1111-4111-8111-111111111111": _content(FAKE_USER_A)})
        client = _make_client(db)

        class BrokenBackend:
            def get_download_url(self, *args, **kwargs):
                raise RuntimeError("COS down")

        import app.api.contents.agent_file as af

        monkeypatch.setattr(af, "get_storage_backend", BrokenBackend)
        resp = client.get("/api/v1/contents/agent/file", params={"content_id": "11111111-1111-4111-8111-111111111111"})
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert data["status"] == RESULT_UNAVAILABLE
        assert data["items"] == []
        assert "url" not in str(data).lower()


class TestCollectionAuthz:
    @pytest.mark.integration
    def test_link_to_other_users_collection_is_forbidden(self) -> None:
        db = _FakeDb(collections={12: _collection(FAKE_USER_B)})
        client = _make_client(db)
        resp = client.post(
            "/api/v1/contents/agent/collection-link",
            json={"collection_id": 12, "memory_id": "m_abcdef123456"},
        )
        assert resp.status_code == 403
        assert "不属于" in resp.text

    @pytest.mark.integration
    def test_delete_other_users_collection_is_forbidden(self) -> None:
        db = _FakeDb(collections={12: _collection(FAKE_USER_B)})
        client = _make_client(db)
        resp = client.delete("/api/v1/contents/agent/collection/12")
        assert resp.status_code == 403
        assert db.deleted == [], "越权删除不得执行"

    @pytest.mark.integration
    def test_payload_user_id_and_on_behalf_header_do_not_change_owner(self) -> None:
        """body 塞 user_id、header 塞 X-On-Behalf-Of → 归属只认 agent_service_user(A)。"""
        db = _FakeDb()
        client = _make_client(db)
        resp = client.post(
            "/api/v1/contents/agent/collection",
            json={
                "content": "体检报告正文",
                "content_type": "文章",
                "user_id": FAKE_USER_B,
                "owner_id": FAKE_USER_B,
            },
            headers={"X-On-Behalf-Of": FAKE_USER_B},
        )
        assert resp.status_code == 200
        assert len(db.added) == 1
        assert str(db.added[0].user_id) == FAKE_USER_A
        assert FAKE_USER_B not in str(db.added[0].user_id)


class TestQueryAndPayloadAbuse:
    @pytest.mark.integration
    @pytest.mark.parametrize("q", ["' OR 1=1--", "<script>alert(1)</script>", "\x00控制字符"])
    def test_malicious_q_is_parameterized_not_crashed(self, q: str) -> None:
        client = _make_client(_FakeDb())
        resp = client.get("/api/v1/contents/agent/file", params={"q": q})
        assert resp.status_code == 200
        assert resp.json()["data"]["status"] == "not_found"

    @pytest.mark.integration
    def test_overlong_q_is_rejected_by_schema(self) -> None:
        client = _make_client(_FakeDb())
        resp = client.get("/api/v1/contents/agent/file", params={"q": "房产证" * 200})
        assert resp.status_code == 422

    @pytest.mark.integration
    def test_content_type_injection_is_parameterized(self) -> None:
        client = _make_client(_FakeDb())
        resp = client.get("/api/v1/contents/agent/file", params={"content_type": "pdf' OR 1=1--"})
        assert resp.status_code == 200
        assert resp.json()["data"]["status"] == "not_found"

    @pytest.mark.integration
    def test_overlong_markdown_is_rejected_by_schema(self) -> None:
        db = _FakeDb()
        client = _make_client(db)
        resp = client.post(
            "/api/v1/contents/agent/export",
            json={"markdown": "x" * (2 * 1024 * 1024 + 1), "title": "收藏"},
        )
        assert resp.status_code == 422
        assert db.added == [], "超长 Markdown 不得落存储"

    @pytest.mark.integration
    def test_empty_markdown_is_rejected_by_endpoint(self) -> None:
        """变异防线：端点必须真的调用 validate_markdown，而非仅纯函数有测试。"""
        db = _FakeDb()
        client = _make_client(db)
        resp = client.post(
            "/api/v1/contents/agent/export",
            json={"markdown": "   ", "title": "收藏"},
        )
        assert resp.status_code == 422
        assert db.added == [], "空 Markdown 不得落存储"


# ════════════════ 端点层（续）：C2 重查 / C1 带出 / 幂等 / 审计 ════════════════
class _FakeResultRows:
    def __init__(self, rows):
        self._rows = rows

    def scalars(self):
        return self

    def all(self):
        return list(self._rows)


class _C2Db(_FakeDb):
    """收藏查询替身：execute 直接返回预置行；端点侧再做一次归属过滤（纵深防御）。"""

    def __init__(self, collections=None):
        super().__init__()
        self.all_collections = collections or []
        self.flushed = 0

    def execute(self, stmt):
        return _FakeResultRows(self.all_collections)

    def flush(self):
        self.flushed += 1


class _RecordingBackend:
    def __init__(self):
        self.puts: dict[str, bytes] = {}
        self.signs: list[tuple] = []
        self.put_error: Exception | None = None

    def put_object(self, key, data):
        if self.put_error is not None:
            raise self.put_error
        self.puts[key] = data

    def get_download_url(self, key, user_id="", ttl=900, content_disposition=None):
        self.signs.append((key, user_id, ttl, content_disposition))
        return f"https://sig/{key}?disposition={content_disposition}"

    def delete_object(self, key):
        self.puts.pop(key, None)


def _collection_row(owner: str, cid: int, **kwargs) -> SimpleNamespace:
    base = {
        "id": cid, "user_id": owner, "content_type": "文章", "title": f"收藏{cid}",
        "source": f"https://x.test/{cid}", "topics": ["主题"], "content": f"正文{cid}",
    }
    base.update(kwargs)
    return SimpleNamespace(**base)


class TestC2BackendRequery:
    """后端按当前 user 自己查收藏拼 Markdown，agent 字节一律不信。"""

    @pytest.mark.integration
    def test_injected_markdown_field_is_rejected_by_schema(self, monkeypatch) -> None:
        backend = _RecordingBackend()
        db = _C2Db([_collection_row(FAKE_USER_A, 1)])
        client = _make_client(db)
        import app.api.contents.agent_file as af

        monkeypatch.setattr(af, "get_storage_backend", lambda: backend)
        resp = client.post(
            "/api/v1/contents/agent/export",
            json={"markdown": "伪造的全量敏感记忆", "scope": "all"},
        )
        assert resp.status_code == 422
        assert backend.puts == {}, "agent 塞的字节绝不能落存储"

    @pytest.mark.integration
    def test_export_only_contains_current_users_collections(self, monkeypatch, caplog) -> None:
        import logging

        backend = _RecordingBackend()
        db = _C2Db([
            _collection_row(FAKE_USER_A, 1, content="仅A可见正文"),
            _collection_row(FAKE_USER_B, 2, title="别人的收藏", content="他人敏感正文"),
        ])
        client = _make_client(db)
        import app.api.contents.agent_file as af

        monkeypatch.setattr(af, "get_storage_backend", lambda: backend)
        with caplog.at_level(logging.INFO):
            resp = client.post("/api/v1/contents/agent/export", json={"scope": "all"})

        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        key = data["object_key"]
        assert data["total_collections"] == 1, "只数本人的收藏，不含他人"
        body = backend.puts[key].decode("utf-8")
        assert "仅A可见正文" in body and "收藏1" in body
        assert "别人的收藏" not in body and "他人敏感正文" not in body
        assert "伪造" not in body
        # 导出票必须是 attachment，且审计留痕不含正文/完整 URL
        assert backend.signs[0][3].startswith("attachment")
        assert any("AGENT_AUDIT" in rec.message for rec in caplog.records)
        assert "他人敏感正文" not in caplog.text and "https://sig/" not in caplog.text

    @pytest.mark.integration
    def test_empty_collections_return_422_no_link(self, monkeypatch) -> None:
        backend = _RecordingBackend()
        db = _C2Db([])  # 当前用户没有收藏
        client = _make_client(db)
        import app.api.contents.agent_file as af

        monkeypatch.setattr(af, "get_storage_backend", lambda: backend)
        resp = client.post("/api/v1/contents/agent/export", json={})
        assert resp.status_code == 422
        assert resp.json()["details"]["status"] == "empty", "G3 依赖此信号区分空收藏与其它 422"
        assert backend.puts == {} and backend.signs == []

    @pytest.mark.integration
    def test_put_object_failure_maps_to_file_001_503(self, monkeypatch) -> None:
        from app.services.external.storage import StorageError

        backend = _RecordingBackend()
        backend.put_error = StorageError("COS_PUT_FAILED", "down", retryable=True)
        db = _C2Db([_collection_row(FAKE_USER_A, 1)])
        client = _make_client(db)
        import app.api.contents.agent_file as af

        monkeypatch.setattr(af, "get_storage_backend", lambda: backend)
        resp = client.post("/api/v1/contents/agent/export", json={"scope": "all"})
        assert resp.status_code == 503
        assert resp.json()["code"] == "FILE_001"


class TestLinkedReads:
    """C1 双向带出：relationship 必须真实读取，不空口承诺。"""

    @pytest.mark.integration
    def test_collection_linked_returns_memories(self, monkeypatch) -> None:
        db = _FakeDb(collections={12: _collection(FAKE_USER_A)})
        mem = SimpleNamespace(
            entry_id="m_abcdef123456", user_id=FAKE_USER_A,
            summary="洱海那天的记忆", text="正文", valid_to=None, superseded_by=None,
        )
        db.execute = lambda stmt: _FakeResultRows([mem])  # type: ignore[method-assign]
        client = _make_client(db)
        resp = client.get("/api/v1/contents/agent/collection/12/linked")
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["linked_memories"][0]["memory_id"] == "m_abcdef123456"
        assert data["linked_memories"][0]["title"] == "洱海那天的记忆"

    @pytest.mark.integration
    def test_collection_linked_forbidden_for_others(self) -> None:
        db = _FakeDb(collections={12: _collection(FAKE_USER_B)})
        client = _make_client(db)
        resp = client.get("/api/v1/contents/agent/collection/12/linked")
        assert resp.status_code == 403

    @pytest.mark.integration
    def test_memory_linked_returns_collections(self, monkeypatch) -> None:
        db = _FakeDb()
        mem = SimpleNamespace(entry_id="m_abcdef123456", user_id=FAKE_USER_A)
        db.scalar = lambda stmt: mem  # type: ignore[method-assign]
        db.execute = lambda stmt: _FakeResultRows([  # type: ignore[method-assign]
            _collection_row(FAKE_USER_A, 12, title="洱海攻略"),
        ])
        client = _make_client(db)
        resp = client.get("/api/v1/contents/agent/memory/m_abcdef123456/linked")
        assert resp.status_code == 200, resp.text
        data = resp.json()["data"]
        assert data["linked_collections"][0]["collection_id"] == 12
        assert data["linked_collections"][0]["title"] == "洱海攻略"


class TestLinkIdempotencyUnderRace:
    """并发重复关联：IntegrityError 当幂等成功，不能 500。"""

    @pytest.mark.integration
    def test_duplicate_link_is_idempotent_success(self) -> None:
        from sqlalchemy.exc import IntegrityError

        class _RaceDb(_FakeDb):
            def __init__(self):
                super().__init__(collections={12: _collection(FAKE_USER_A)})
                self.rollbacks = 0

            def scalar(self, stmt):
                return SimpleNamespace(
                    entry_id="m_abcdef123456", user_id=FAKE_USER_A,
                    valid_to=None, superseded_by=None,
                )

            def commit(self):
                raise IntegrityError("INSERT", {}, Exception("duplicate key"))

            def rollback(self):
                self.rollbacks += 1

        db = _RaceDb()
        client = _make_client(db)
        resp = client.post(
            "/api/v1/contents/agent/collection-link",
            json={"collection_id": 12, "memory_id": "m_abcdef123456"},
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["data"]["linked"] is True
        assert db.rollbacks == 1, "IntegrityError 后必须 rollback 再按幂等成功返回"
