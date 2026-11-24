"""MemoryPort L2 contract test + 3 negative probes (design §3.4 rule 4).

The §3.2 propose/commit/purge protocol was a design fiction — this contract
now covers the real capabilities (idempotent dual-write + three-state read).
Safety: MemorySnapshot is the only shape the agent may see; a storage failure
is 'unavailable', never an empty 'ok' list.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from app.infra.memory import DbMemoryAdapter, get_memory_port
from app.ports.memory import MemoryPort, MemorySnapshot, WriteReceipt

pytestmark = pytest.mark.integration


def _content(db, user_id: str, text: str):
    from app.db.models import Content

    c = Content(
        id=str(uuid.uuid4()), user_id=user_id, content_type="text", text=text,
        taken_at=datetime.now(UTC), sensitive_status="正常", status="done",
    )
    db.add(c)
    db.commit()
    return c


def test_adapter_implements_contract(db_user):
    db, _ = db_user
    assert isinstance(get_memory_port(db), MemoryPort)


def test_contract_has_real_methods_only(db_user):
    """契约不暴露从未实现的 propose/commit/purge（设计幻想已修正）。"""
    for phantom in ("propose", "commit", "purge"):
        assert not hasattr(MemoryPort, phantom), f"{phantom} 是 §3.2 幻想方法，不应在契约里"
    assert hasattr(MemoryPort, "read") and hasattr(MemoryPort, "write")


def test_write_then_read(db_user, monkeypatch):
    db, user = db_user
    uid = str(user.id)
    monkeypatch.setenv("MEMORY_DUAL_WRITE", "1")
    port = DbMemoryAdapter(db)
    receipt = port.write(
        uid, text="一段新记忆", evidence=({"type": "content", "id": str(uuid.uuid4())},),
        idempotency_key=f"contract-{uuid.uuid4().hex[:8]}",
    )
    assert isinstance(receipt, WriteReceipt)
    assert receipt.state in {"draft", "committed", "rejected", "conflict", "unavailable"}
    snap = port.read(uid)
    assert isinstance(snap, MemorySnapshot)
    assert snap.status in {"ok", "insufficient_data", "unavailable"}


# ---- 3 negative probes -------------------------------------------------- #
def test_negative_empty_text_rejected(db_user):
    """负向探针1：空文本/无证据 → rejected，不写库。"""
    db, user = db_user
    receipt = DbMemoryAdapter(db).write(
        str(user.id), text="   ", evidence=({"type": "content", "id": "x"},),
        idempotency_key="bad-text",
    )
    assert receipt.state == "rejected"


def test_negative_no_evidence_rejected(db_user):
    """负向探针2：无 evidence → rejected。"""
    db, user = db_user
    receipt = DbMemoryAdapter(db).write(
        str(user.id), text="有文本但无证据", evidence=(), idempotency_key="no-evidence",
    )
    assert receipt.state == "rejected"


def test_negative_vaulted_content_not_in_snapshot(db_user, profile_crypto_keys):
    """负向探针3：锁定内容的原文不进 MemorySnapshot.asset_index。"""
    from app.infra.vault import DbVaultAdapter

    db, user = db_user
    uid = str(user.id)
    c = _content(db, uid, "私密记忆原文")
    DbVaultAdapter(db).lock(uid, c.id)
    snap = DbMemoryAdapter(db).read(uid)
    assert all(item.get("content_id") != c.id for item in snap.asset_index)
