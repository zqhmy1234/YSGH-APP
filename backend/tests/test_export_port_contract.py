"""ExportPort L2 contract test + 3 negative probes (design §3.4 rule 4).

Rules exercised:
  - DbExportAdapter implements ExportPort (runtime_checkable Protocol)
  - payload() returns structured ExportPayload, not a raw ORM dict
  - as_dict() preserves the existing API/zip shape
  - negative probes: cross-user isolation, forged cursor, vault-filtered data
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from app.infra.export import DbExportAdapter
from app.infra.vault import DbVaultAdapter
from app.ports.ports_extra import ExportPayload, ExportPort

pytestmark = pytest.mark.integration


def _content(db, user_id: str, text: str = "一段记忆"):
    from app.db.models import Content

    c = Content(
        id=str(uuid.uuid4()), user_id=user_id, content_type="text", text=text,
        taken_at=datetime.now(UTC), sensitive_status="正常", status="done",
    )
    db.add(c)
    db.commit()
    return c


def test_adapter_implements_export_port(db_user):
    db, _ = db_user
    assert isinstance(DbExportAdapter(db), ExportPort)


def test_payload_is_structured_dto(db_user):
    db, user = db_user
    uid = str(user.id)
    _content(db, uid, "可导出内容")
    payload = DbExportAdapter(db).payload(uid)
    assert isinstance(payload, ExportPayload)
    assert isinstance(payload.contents, tuple)
    assert payload.schema_version == "1.0"
    data = payload.as_dict()
    assert data["schema_version"] == payload.schema_version
    assert len(data["contents"]) == len(payload.contents)
    assert "exported_at" in data and "next_cursor" in data
    # 审判 P1：UTC 时间必须是 Z 后缀，与 api/export.py::_json_default 同口径
    assert data["exported_at"].endswith("Z"), (
        f"exported_at 格式回归：{data['exported_at']}（应为 ...Z，不是 +00:00）"
    )


# ---- 3 negative probes -------------------------------------------------- #
def test_negative_cross_user_isolation(db_user, make_user):
    """负向探针1：A 的导出不含 B 的内容。"""
    db, user = db_user
    other = make_user(db, "export-contract-other")
    try:
        uid, oid = str(user.id), str(other.id)
        mine = _content(db, uid, "我的")
        foreign = _content(db, oid, "他人的")
        data = DbExportAdapter(db).payload(uid).as_dict()
        ids = [c["content_id"] for c in data["contents"]]
        assert mine.id in ids and foreign.id not in ids
    finally:
        db.delete(other)
        db.commit()


def test_negative_forged_cursor(db_user):
    """负向探针2：伪造 cursor → ValueError（422），不静默返回空导出。"""
    from app.core.errors import ApiError

    db, user = db_user
    with pytest.raises(ValueError):
        DbExportAdapter(db).payload(str(user.id), cursor="not-a-valid-cursor")
    assert ApiError is not None  # 端点层把 ValueError 转 422


def test_negative_vaulted_content_excluded(db_user, profile_crypto_keys):
    """负向探针3：锁定内容不进导出（连存在性都不泄露）。"""
    db, user = db_user
    uid = str(user.id)
    c = _content(db, uid, "私密内容")
    DbVaultAdapter(db).lock(uid, c.id)
    data = DbExportAdapter(db).payload(uid).as_dict()
    assert c.id not in [item["content_id"] for item in data["contents"]]
    # memory evidence 指向锁定内容的也不得残留
    for mem in data.get("memory", []):
        for ev in mem.get("evidence") or []:
            assert ev.get("id") != c.id
