"""B5-04 purge: four layers, one receipt, retryable.

Order matters: PG content rows are committed first, then Qdrant vectors and COS
objects are best-effort cleaned, and only then the memory schema rows. A failure
returns ``failed`` with the layer that did not finish; rerunning is idempotent
because every delete is a predicate, not a counter-driven loop.

2026-11-25 用户拍板：``profile_sensitive`` 在账号注销 30 天窗口届满后
**随其他数据一起清除**（原先"保护性保留"的口径已作废）；导出仍含敏感项，
以保障用户备份/迁移完整。receipt 同时记录 purged 数与旧 retained 字段（恒 0，
兼容既有日志字段）。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal
from urllib.request import Request, urlopen

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db.models import (
    AuditLog,
    CareFallbackCooldown,
    CareSignal,
    ChatCommitmentState,
    ChatMessage,
    ChatStatePointer,
    ChatUnfinishedHook,
    ConsentGrant,
    Content,
    ContentPerson,
    EchoExclusion,
    EchoHistory,
    EchoPreference,
    Message,
    Person,
    ProfileSensitive,
    User,
    UserContextInvariants,
    VaultEntry,
)
from app.db.models.memory import (
    MemoryBatch,
    MemoryChangeLog,
    MemoryCorrection,
    MemoryDraft,
    MemoryEntry,
    MemoryFactClaim,
)
from app.infra.query_helpers import alive_clause

PurgeStatus = Literal["done", "failed"]
LayerName = Literal["pg_contents", "qdrant", "cos", "memory", "agent_checkpoints"]
GRACE_DAYS = 30
# agent 侧 checkpoint 删除端点（T03 建）：属于**内部**接口，超时短、失败即 failed+审计。
_AGENT_CHECKPOINT_TIMEOUT_S = 10.0
_AUDIT_CHECKPOINT_FAILED = "account_purge_checkpoint_failed"


@dataclass
class PurgeReceipt:
    status: PurgeStatus
    layers: dict[str, str] = field(default_factory=dict)
    counts: dict[str, int] = field(default_factory=dict)
    retained_profile_sensitive: int = 0  # 旧口径兼容：2026-11-25 起恒 0（不再保留）
    purged_profile_sensitive: int = 0    # 本次清除的敏感话题行数
    warnings: list[str] = field(default_factory=list)
    undo_until: datetime | None = None
    restored: bool = False


def _window_until(deleted_at: datetime) -> datetime:
    if deleted_at.tzinfo is None:
        deleted_at = deleted_at.replace(tzinfo=UTC)
    return deleted_at + timedelta(days=GRACE_DAYS)


def account_undo_until(deleted_at: datetime) -> datetime:
    """Public 30-day boundary shared by the domain and the auth dependency."""
    return _window_until(deleted_at)


def _account_key(user_id: str) -> str:
    return hashlib.sha256(f"account-purge:{user_id}".encode()).hexdigest()


def _batch_receipt(db: Session, user_id: str) -> dict | None:
    row = db.execute(
        select(MemoryBatch).where(MemoryBatch.batch_hash == _account_key(user_id))
    ).scalar_one_or_none()
    return dict(row.receipt or {}) if row is not None else None


def _set_batch_receipt(db: Session, user_id: str, receipt: dict) -> None:
    row = db.execute(
        select(MemoryBatch).where(MemoryBatch.batch_hash == _account_key(user_id))
    ).scalar_one_or_none()
    if row is None:
        db.add(MemoryBatch(batch_hash=_account_key(user_id), receipt=receipt))
    else:
        row.receipt = receipt


def _count(db: Session, model, user_id: str) -> int:
    return int(db.execute(select(func.count()).select_from(model).where(model.user_id == user_id)).scalar() or 0)


def _delete_agent_checkpoints(user_id: str) -> None:
    """删除 agent 侧 PostgresSaver 中该用户的全部 checkpoint。

    第 6 项 v6 §八 / 大修 #14：agent 侧提供 `DELETE /internal/checkpoints/{user_id}`
    （T03 建），按 `{user_id}:%` 前缀清 checkpoints / checkpoint_writes。

    用标准库 `urllib` 而非 httpx：`domain/` 层受 test_import_boundary 的 AST 门禁
    约束，禁止 import httpx / app.services；`urllib` 属标准库，不新增越界。
    复用 `settings.agent_service_token`（X-Agent-Token）与 `external/agent.py`
    的出站口径一致；token 为空时不带头（本地开发形态）。

    Raises:
        HTTPError / URLError / OSError: 任何非 2xx、超时、连接失败。调用方必须
            把它记成 failed + 审计，**绝不静默放行**——checkpoint 里含完整对话
            历史，静默失败等于隐私残留。
    """
    base = settings.agent_service_base_url.rstrip("/")
    url = f"{base}/internal/checkpoints/{user_id}"
    headers = {"Accept": "application/json"}
    if settings.agent_service_token:
        headers["X-Agent-Token"] = settings.agent_service_token
    # S310：URL 由配置拼接，协议恒为 http(s)（base_url 来自本后端配置）。
    request = Request(url, method="DELETE", headers=headers)  # noqa: S310
    with urlopen(request, timeout=_AGENT_CHECKPOINT_TIMEOUT_S) as response:  # noqa: S310
        status = int(getattr(response, "status", 200) or 200)
    if status >= 400:
        raise OSError(f"agent checkpoint 删除返回 HTTP {status}")


def _audit_checkpoint_failure(db: Session, user_id: str, reason: str) -> None:
    """把 checkpoint 删除失败留痕到 user 可见的审计表。

    用 Core insert（`AuditLog.__table__.insert()`）而不是 `db.add()`：
      · 不额外引入 ORM 副作用；
      · 与 `purge_memory_layers` 里的 delete 同构，重试幂等（每次失败一条新记录）。

    调用点必须在 `purge_memory_layers` **之后**——后者会按 user_id 清空审计行，
    先写再删等于没写。
    """
    db.execute(
        AuditLog.__table__.insert().values(
            user_id=user_id,
            action=_AUDIT_CHECKPOINT_FAILED,
            target="agent_checkpoints",
            detail={"reason": reason[:200]},
        )
    )


def purge_memory_layers(db: Session, user_id: str) -> dict[str, int]:
    """Delete memory/derived rows for one user; never touches profile_sensitive.

    第 6 项 v6 §八 / 大修 #14：chat_messages（含 hidden 行）、messages、
    care_signals、care_fallback_cooldown 一并按 user_id 物理删除——漏掉任何一类
    都会留下"用户已注销但仍可关联到情绪状态/对话"的隐私残留。
    """
    counts: dict[str, int] = {}
    for name, model in (
        ("memory_drafts", MemoryDraft),
        ("memory_entries", MemoryEntry),
        ("memory_fact_claims", MemoryFactClaim),
        ("memory_corrections", MemoryCorrection),
        ("memory_change_log", MemoryChangeLog),
    ):
        result = db.execute(delete(model).where(model.user_id == user_id))
        counts[name] = int(result.rowcount or 0)
    result = db.execute(delete(ContentPerson).where(ContentPerson.person_id.in_(
        select(Person.id).where(Person.user_id == user_id)
    )))
    counts["content_persons"] = int(result.rowcount or 0)
    result = db.execute(delete(Person).where(Person.user_id == user_id))
    counts["persons"] = int(result.rowcount or 0)
    for name, model in (
        ("echo_exclusions", EchoExclusion),
        ("echo_preference", EchoPreference),
        ("echo_history", EchoHistory),  # 2026-11-24 四路审判：划掉/展示历史是可关联个人的行为数据
        ("consent_grant", ConsentGrant),
        ("vault_entry", VaultEntry),
        ("chat_commitment_states", ChatCommitmentState),
        ("chat_messages", ChatMessage),
        ("chat_state_pointers", ChatStatePointer),
        ("chat_unfinished_hooks", ChatUnfinishedHook),
        ("messages", Message),
        ("care_signals", CareSignal),
        ("care_fallback_cooldown", CareFallbackCooldown),
        ("user_context_invariants", UserContextInvariants),
        ("audit_log", AuditLog),
    ):
        result = db.execute(delete(model).where(model.user_id == user_id))
        counts[name] = int(result.rowcount or 0)
    return counts


def hard_purge_user_assets(db: Session, user_id: str) -> PurgeReceipt:
    """Full purge: contents -> vectors/objects -> memory schema -> agent checkpoints.

    Account-level path; callers must already have authorization and must pass
    the user's own id (the query is user-scoped). User-facing deletion only
    reaches this through ``purge_due_account`` after the 30-day undo window;
    ``workers/cleanup_job.run_account_purges`` is the scheduled entry.
    """
    receipt = PurgeReceipt(status="done")
    sensitive_before = _count(db, ProfileSensitive, user_id)
    # 1) snapshot object keys before deleting rows; ORM rows are unreadable after.
    rows = db.execute(
        select(Content.id, Content.cos_key, Content.thumbnail_key).where(Content.user_id == user_id)
    ).all()
    content_ids = [str(row[0]) for row in rows]
    targets = [(str(row[0]), row[1] or "", row[2] or "") for row in rows]

    try:
        from app.services.content_purge import delete_dependent_rows, purge_objects, purge_vectors

        delete_dependent_rows(db, content_ids)
        db.execute(delete(Content).where(Content.user_id == user_id))
        db.commit()
        receipt.layers["pg_contents"] = "done"
        receipt.counts["contents"] = len(content_ids)

        vec_ok, vec_warn = purge_vectors(content_ids)
        receipt.counts["vectors"] = int(vec_ok)
        if vec_warn:
            receipt.warnings.extend(vec_warn)
            receipt.layers["qdrant"] = "failed"
        else:
            receipt.layers["qdrant"] = "done"

        obj_ok, obj_warn = purge_objects(targets)
        receipt.counts["objects"] = int(obj_ok)
        if obj_warn:
            receipt.warnings.extend(obj_warn)
            receipt.layers["cos"] = "failed"
        else:
            receipt.layers["cos"] = "done"

        # 2) memory schema last: a failed external cleanup must not erase the
        #    ledger that lets a retry find what still needs cleaning.
        receipt.counts.update(purge_memory_layers(db, user_id))
        # 2026-11-25：注销清除敏感话题（用户拍板；与"导出含敏感项"配套）
        db.execute(delete(ProfileSensitive).where(ProfileSensitive.user_id == user_id))
        db.commit()
        receipt.purged_profile_sensitive = sensitive_before
        receipt.retained_profile_sensitive = 0
        receipt.layers["memory"] = "done"

        # 3) agent 侧 PostgresSaver checkpoint（大修 #14）：失败**不再静默放行**。
        #    放在最后是为了不阻断其他删除；失败记 failed + 审计，purge_due_account
        #    因 status=failed 不写 purged_at ⇒ 下次 job 会重试这一层。
        try:
            _delete_agent_checkpoints(user_id)
            receipt.layers["agent_checkpoints"] = "done"
        except Exception as exc:  # noqa: BLE001 —— 外部服务任何失败都要落回执
            detail = f"{type(exc).__name__}: {exc}"
            receipt.layers["agent_checkpoints"] = "failed"
            receipt.warnings.append(f"agent_checkpoint_delete_failed:{type(exc).__name__}")
            # 审计必须在 purge_memory_layers 之后写（它会清空该 user 的 audit_log）。
            _audit_checkpoint_failure(db, user_id, detail)
        db.commit()
    except Exception as exc:  # noqa: BLE001 —— 状态只允许 done/failed，异常也要回执
        db.rollback()
        receipt.status = "failed"
        receipt.warnings.append(f"purge_failed:{type(exc).__name__}")
        for layer in ("pg_contents", "qdrant", "cos", "memory", "agent_checkpoints"):
            receipt.layers.setdefault(layer, "failed")
    else:
        if any(value == "failed" for value in receipt.layers.values()):
            receipt.status = "failed"
    return receipt


__all__ = [
    "PurgeReceipt",
    "PurgeStatus",
    "account_undo_until",
    "hard_purge_user_assets",
    "purge_due_account",
    "purge_memory_layers",
    "request_account_purge",
    "restore_account_purge",
]


def request_account_purge(
    db: Session,
    user_id: str,
    *,
    actor_id: str | None = None,
    now: datetime | None = None,
) -> PurgeReceipt:
    """Start the 30-day undo window. Nothing is physically deleted here.

    Contents are soft-deleted through the single ``sync_writes.soft_delete_content``
    entry (tombstone + deleted_logs + change log), so the existing trash/restore
    flow keeps working. Memory rows and ``profile_sensitive`` stay intact until
    ``purge_due_account`` runs after the window.
    """
    now = now or datetime.now(UTC)
    receipt = PurgeReceipt(status="done")
    user = db.execute(select(User).where(User.id == user_id)).scalar_one_or_none()
    if user is None:
        receipt.status = "failed"
        receipt.warnings.append("user_not_found")
        return receipt
    if user.deleted_at is not None:
        receipt.undo_until = _window_until(user.deleted_at)
        receipt.counts["contents"] = 0
        receipt.layers.update(
            {"pg_contents": "already_pending", "qdrant": "pending", "cos": "pending", "memory": "pending"}
        )
        return receipt
    try:
        from app.services import sync_writes

        rows = db.execute(
            select(Content).where(Content.user_id == user_id, alive_clause(Content))
        ).scalars().all()
        for row in rows:
            sync_writes.soft_delete_content(db, row, actor_id or user_id, change_ts=now, anchor=now)
        user.status = 0
        user.deleted_at = now
        user.deleted_by = actor_id or user_id
        _set_batch_receipt(
            db,
            user_id,
            {
                "kind": "account_purge",
                "content_ids": [str(row.id) for row in rows],
                "requested_at": now.isoformat(),
            },
        )
        db.commit()
        receipt.counts["contents"] = len(rows)
        receipt.undo_until = now + timedelta(days=GRACE_DAYS)
        receipt.layers.update(
            {"pg_contents": "soft_deleted", "qdrant": "pending", "cos": "pending", "memory": "pending"}
        )
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        receipt.status = "failed"
        receipt.warnings.append(f"account_purge_failed:{type(exc).__name__}")
    return receipt


def restore_account_purge(
    db: Session,
    user_id: str,
    *,
    now: datetime | None = None,
) -> PurgeReceipt:
    """Undo inside the 30-day window; after it, returns failed without touching data."""
    now = now or datetime.now(UTC)
    receipt = PurgeReceipt(status="done")
    user = db.execute(select(User).where(User.id == user_id)).scalar_one_or_none()
    batch = _batch_receipt(db, user_id)
    if user is None or batch is None or user.deleted_at is None:
        receipt.status = "failed"
        receipt.warnings.append("no_pending_account_purge")
        return receipt
    receipt.undo_until = _window_until(user.deleted_at)
    if now > receipt.undo_until:
        receipt.status = "failed"
        receipt.warnings.append("undo_window_expired")
        return receipt
    try:
        from app.services import sync_writes

        ids = [str(value) for value in (batch.get("content_ids") or [])]
        rows = db.execute(
            select(Content).where(Content.id.in_(ids), Content.deleted_at.is_not(None))
        ).scalars().all()
        for row in rows:
            sync_writes.restore_content(db, row, user_id, when=now)
        user.status = 1
        user.deleted_at = None
        user.deleted_by = None
        batch["restored_at"] = now.isoformat()
        _set_batch_receipt(db, user_id, batch)
        db.commit()
        receipt.restored = True
        receipt.counts["contents"] = len(rows)
        receipt.layers.update(
            {"pg_contents": "restored", "qdrant": "pending", "cos": "pending", "memory": "pending"}
        )
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        receipt.status = "failed"
        receipt.warnings.append(f"account_restore_failed:{type(exc).__name__}")
    return receipt


def purge_due_account(
    db: Session,
    user_id: str,
    *,
    now: datetime | None = None,
) -> PurgeReceipt:
    """Cleanup job entry: only hard-deletes after the 30-day window."""
    now = now or datetime.now(UTC)
    user = db.execute(select(User).where(User.id == user_id)).scalar_one_or_none()
    if user is None:
        return PurgeReceipt(status="failed", warnings=["user_not_found"])
    if user.deleted_at is None:
        return PurgeReceipt(status="failed", warnings=["not_pending"])
    until = _window_until(user.deleted_at)
    if now <= until:
        return PurgeReceipt(
            status="done",
            layers={"pg_contents": "soft_deleted", "qdrant": "pending", "cos": "pending", "memory": "pending"},
            undo_until=until,
        )
    batch = _batch_receipt(db, user_id)
    if batch and batch.get("purged_at"):
        return PurgeReceipt(
            status="done",
            layers={"pg_contents": "purged", "qdrant": "purged", "cos": "purged", "memory": "purged"},
            undo_until=until,
            warnings=["already_purged"],
        )
    receipt = hard_purge_user_assets(db, user_id)
    if receipt.status == "done":
        batch = batch or {"kind": "account_purge"}
        batch["purged_at"] = now.isoformat()
        _set_batch_receipt(db, user_id, batch)
        db.commit()
        receipt.layers["account"] = "purged"
    receipt.undo_until = until
    return receipt
