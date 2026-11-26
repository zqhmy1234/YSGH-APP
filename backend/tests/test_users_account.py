"""账号注销/恢复 HTTP 契约（30 天窗口）。

覆盖：
  * DELETE /users/me 必须显式 confirm；软删内容、关闭普通业务接口，但 /me 可读；
  * POST /users/me/restore 在窗口内恢复内容与账号；
  * 窗口外恢复 → 410 USER_002，普通接口仍 401。
  * 30 天届满硬删：agent checkpoint 删除成功/失败的回执语义（大修 #14）。
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, date, datetime, timedelta

import pytest
from app.db.models import Content, User
from app.db.models.memory import MemoryBatch
from app.db.session import SessionLocal
from sqlalchemy import delete, func, select


@pytest.fixture()
def account_user(client, auth_headers, cleanup_user):
    uid, headers = auth_headers("acct")
    yield uid, headers
    db = SessionLocal()
    cleanup_user(db, uid)
    batch_hash = hashlib.sha256(f"account-purge:{uid}".encode()).hexdigest()
    db.execute(delete(MemoryBatch).where(MemoryBatch.batch_hash == batch_hash))
    db.execute(delete(User).where(User.id == uid))
    db.commit()
    db.close()


class _FakeAgentResponse:
    """urlopen 的最小响应替身：purge 只用 `with` + `.status`。"""

    def __init__(self, status: int = 200, payload: dict | None = None):
        self.status = status
        self._payload = {"ok": True} if payload is None else payload

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def read(self) -> bytes:
        return b'{"ok": true}' if self._payload == {"ok": True} else repr(self._payload).encode()


@pytest.fixture()
def mock_agent_checkpoint_delete(monkeypatch):
    """agent 侧 DELETE /internal/checkpoints/{user_id} 成功桩（200 + ok）。

    domain 层受 test_import_boundary 的 AST 门禁约束禁 import httpx，产品代码走
    urllib.request.urlopen；故 monkeypatch purge 模块的 urlopen（与
    tests/memory/test_purge.py 的 monkeypatch.setattr(module, ...) 同风格）。
    负向测试 patch 同一符号抛 OSError / 返回非 2xx 即可覆盖成功路径。
    """
    from app.domain.memory import purge as purge_mod

    def _ok(request, timeout=None):
        return _FakeAgentResponse(200, {"ok": True})

    monkeypatch.setattr(purge_mod, "urlopen", _ok)
    return _ok


def _make_content(user_id: str) -> str:
    db = SessionLocal()
    row = Content(
        id=str(uuid.uuid4()),
        user_id=user_id,
        content_type="text",
        text="账号注销测试内容",
        status="ready",
        source="app",
    )
    db.add(row)
    db.commit()
    cid = str(row.id)
    db.close()
    return cid


def _content_deleted_at(content_id: str) -> datetime | None:
    db = SessionLocal()
    row = db.execute(select(Content).where(Content.id == content_id)).scalar_one()
    value = row.deleted_at
    db.close()
    return value


def test_delete_soft_deletes_content_allows_me_and_restores(client, account_user):
    uid, headers = account_user
    cid = _make_content(uid)

    assert client.request(
        "DELETE", "/api/v1/users/me", headers=headers, json={}
    ).status_code == 422

    r = client.request(
        "DELETE", "/api/v1/users/me", headers=headers, json={"confirm": "delete"}
    )
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["account_status"] == "pending_deletion"
    assert data["undo_until"]
    assert 29 <= data["days_left"] <= 30
    assert _content_deleted_at(cid) is not None

    me = client.get("/api/v1/users/me", headers=headers)
    assert me.status_code == 200, me.text
    assert me.json()["data"]["account_status"] == "pending_deletion"

    # 普通业务接口必须被账号状态拦下，不能继续写/读
    assert client.get("/api/v1/contents", headers=headers).status_code == 401

    # 幂等：窗口内重复注销不应重置 30 天或失败
    again = client.request(
        "DELETE", "/api/v1/users/me", headers=headers, json={"confirm": "delete"}
    )
    assert again.status_code == 200
    assert again.json()["data"]["account_status"] == "pending_deletion"

    restore = client.post("/api/v1/users/me/restore", headers=headers)
    assert restore.status_code == 200, restore.text
    assert restore.json()["data"]["account_status"] == "active"
    assert _content_deleted_at(cid) is None
    assert client.get("/api/v1/contents", headers=headers).status_code == 200


def test_restore_after_window_returns_410(client, account_user):
    uid, headers = account_user
    r = client.request(
        "DELETE", "/api/v1/users/me", headers=headers, json={"confirm": "delete"}
    )
    assert r.status_code == 200, r.text

    db = SessionLocal()
    user = db.get(User, uid)
    user.deleted_at = datetime.now(UTC) - timedelta(days=31)
    db.commit()
    db.close()

    restore = client.post("/api/v1/users/me/restore", headers=headers)
    assert restore.status_code == 410
    assert restore.json()["code"] == "USER_002"
    assert client.get("/api/v1/users/me", headers=headers).status_code == 410


def test_restore_when_active_returns_409(client, account_user):
    _, headers = account_user
    r = client.post("/api/v1/users/me/restore", headers=headers)
    assert r.status_code == 409
    assert r.json()["code"] == "USER_003"


def test_purge_due_account_is_hard_delete_and_idempotent(
    client, account_user, mock_agent_checkpoint_delete
):
    from app.domain.memory.purge import purge_due_account

    uid, headers = account_user
    client.request("DELETE", "/api/v1/users/me", headers=headers, json={"confirm": "delete"})
    db = SessionLocal()
    user = db.get(User, uid)
    user.deleted_at = datetime.now(UTC) - timedelta(days=31)
    db.commit()

    now = datetime.now(UTC)
    first = purge_due_account(db, uid, now=now)
    assert first.status == "done", first.warnings
    assert first.layers.get("account") == "purged"

    second = purge_due_account(db, uid, now=now)
    assert second.status == "done"
    assert "already_purged" in second.warnings
    db.close()


def test_run_account_purges_selected_due_user(
    client, account_user, mock_agent_checkpoint_delete
):
    from app.workers.cleanup_job import run_account_purges

    uid, headers = account_user
    client.request("DELETE", "/api/v1/users/me", headers=headers, json={"confirm": "delete"})
    db = SessionLocal()
    user = db.get(User, uid)
    user.deleted_at = datetime.now(UTC) - timedelta(days=31)
    db.commit()
    db.close()

    first = run_account_purges(older_than_days=30, limit=50)
    assert first["scanned"] >= 1
    assert first["purged"] >= 1
    assert first["failed"] == 0

    second = run_account_purges(older_than_days=30, limit=50)
    assert second["already_purged"] >= 1
    assert second["failed"] == 0


def test_purge_checkpoint_delete_failure_is_failed_audited_and_retryable(
    client, account_user, monkeypatch
):
    """大修 #14：agent checkpoint 删除失败 → failed + 审计 + 其他层照删 + 不写 purged_at。

    checkpoint 含完整对话历史，失败绝不能静默放行成 done；但也不能阻断
    memory / messages / chat_messages 的物理删除（隐私残留面更小）。
    """
    from app.db.models import AuditLog, Message
    from app.db.models.chat import ChatMessage
    from app.db.models.memory import MemoryEntry
    from app.domain.memory import purge as purge_mod
    from app.domain.memory.purge import purge_due_account

    uid, headers = account_user
    client.request("DELETE", "/api/v1/users/me", headers=headers, json={"confirm": "delete"})

    db = SessionLocal()
    try:
        user = db.get(User, uid)
        user.deleted_at = datetime.now(UTC) - timedelta(days=31)
        db.add(
            MemoryEntry(
                entry_id=f"m-{uuid.uuid4().hex[:12]}",
                user_id=uid,
                kind="episode",
                text="注销前对话记忆",
                valid_from=date(2026, 1, 1),
                evidence=[{"type": "content", "id": "c-evidence"}],
            )
        )
        db.add(Message(user_id=uid, msg_type="care_followup", title="关怀追问", body="你还好吗"))
        db.add(
            ChatMessage(
                user_id=uid,
                conversation_id=str(uuid.uuid4()),
                role="user",
                content="我很难过",
                kind="user",
            )
        )
        db.commit()

        # agent 侧连接失败（urllib 会抛 OSError/URLError，产品代码 catch Exception）
        def _boom(request, timeout=None):
            raise OSError("agent service unreachable")

        monkeypatch.setattr(purge_mod, "urlopen", _boom)

        receipt = purge_due_account(db, uid, now=datetime.now(UTC))

        # 1) 状态与告警：绝不谎报 done
        assert receipt.status == "failed"
        assert receipt.layers["agent_checkpoints"] == "failed"
        assert any(w.startswith("agent_checkpoint_delete_failed") for w in receipt.warnings), receipt.warnings
        # 2) 失败不阻断其他数据层：memory / messages / chat_messages 均已物理删除
        for model in (MemoryEntry, Message, ChatMessage):
            assert db.execute(
                select(func.count()).select_from(model).where(model.user_id == uid)
            ).scalar() == 0, model.__tablename__
        # 3) 审计留痕（purge_memory_layers 会先清空该 user 审计，失败审计在之后写入）
        assert db.execute(
            select(func.count())
            .select_from(AuditLog)
            .where(
                AuditLog.user_id == uid,
                AuditLog.action == "account_purge_checkpoint_failed",
            )
        ).scalar() >= 1
        # 4) 未写 purged_at ⇒ 下轮 job 会重试该层，不会误判已清理
        batch_hash = hashlib.sha256(f"account-purge:{uid}".encode()).hexdigest()
        batch = db.execute(select(MemoryBatch).where(MemoryBatch.batch_hash == batch_hash)).scalar_one()
        assert "purged_at" not in (batch.receipt or {})

        # 5) 重试可行：agent 恢复后同参数再跑一轮 → done 且 purged_at 落库
        def _ok(request, timeout=None):
            return _FakeAgentResponse(200, {"ok": True})

        monkeypatch.setattr(purge_mod, "urlopen", _ok)
        retry = purge_due_account(db, uid, now=datetime.now(UTC))
        assert retry.status == "done", retry.warnings
        db.expire_all()
        batch = db.execute(select(MemoryBatch).where(MemoryBatch.batch_hash == batch_hash)).scalar_one()
        assert "purged_at" in (batch.receipt or {})
    finally:
        db.close()
