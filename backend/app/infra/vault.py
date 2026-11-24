"""L0 infrastructure adapter for VaultPort (L2 slice 2).

Real implementation moved from ``services/vault.py`` (not a forwarding shell).
Design: user decision 2026-11-24 — content-level locking (one row at a time),
no original-text encryption; the lock filters ACCESS ENTRIES (echo/search/
export/share), not the stored text.

Layering fix vs. the old service: ``_require_alive_content`` used to import
``app.api.deps.load_alive_content`` (L0 → L3 back-edge). It is implemented here
locally with the same query and error contract (ERR_CONTENT_010 / 404), so
infra no longer depends on the API layer.
"""
from __future__ import annotations

import hashlib
import hmac
import time
from datetime import UTC, datetime
from typing import Literal

from fastapi import Depends
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.errors import ERR_CONTENT_010, ApiError
from app.db.models import Content, VaultEntry
from app.db.session import get_db
from app.ports.ports_extra import VaultItemView, VaultPort
from app.services.audit import record_audit
from app.services.profile_sensitive_crypto import validate_profile_field_keys
from app.services.query_helpers import alive_clause  # 结构棘轮：软删过滤走公共 helper

# 解锁令牌：HKDF 从服务端 HMAC key 派生专用子密钥，带内容 id + 签发时间，
# 短时效（5 分钟）、单次语义（解锁后条目删除即失效）。
_UNLOCK_INFO = b"b6.vault.unlock:v1"
_UNLOCK_TTL_S = 300


def _unlock_key() -> bytes:
    _, hmac_key = validate_profile_field_keys()
    return hmac.new(hmac_key, _UNLOCK_INFO, hashlib.sha256).digest()


def _sign(user_id: str, content_id: str, issued_at: int, generation: int) -> str:
    # generation = vault_entry.id：每次重新上锁生成新行 ⇒ 旧令牌天然失效
    msg = f"{user_id}:{content_id}:{issued_at}:{generation}".encode()
    return hmac.new(_unlock_key(), msg, hashlib.sha256).hexdigest()


def _unlock_token(user_id: str, content_id: str, generation: int) -> str:
    issued = int(time.time())
    return f"v1.{generation}.{issued}.{_sign(user_id, content_id, issued, generation)}"


def _verify_token(user_id: str, content_id: str, token: str, generation: int) -> bool:
    try:
        version, gen_s, issued_s, signature = token.split(".", 3)
        if version != "v1" or int(gen_s) != generation:
            return False
        issued = int(issued_s)
        if abs(int(time.time()) - issued) > _UNLOCK_TTL_S:
            return False
        return hmac.compare_digest(signature, _sign(user_id, content_id, issued, generation))
    except (ValueError, AttributeError):
        return False


def _current_entry(db: Session, user_id: str, content_id: str) -> VaultEntry | None:
    return db.execute(
        select(VaultEntry).where(
            VaultEntry.user_id == user_id,
            VaultEntry.content_id == content_id,
            VaultEntry.unlocked_at.is_(None),
        )
    ).scalar_one_or_none()


def _require_alive_content(db: Session, user_id: str, content_id: str) -> Content:
    """本人未删除内容；不存在/已删/非本人统一 404（IDOR 不可探测）。

    与 api.deps.load_alive_content 同查询、同错误码、同文案——但归属校验
    属于 infra 自己的职责，不再反向依赖 L3。
    """
    import uuid as _uuid

    # 畸形 ID 视同不存在（404），不让 PG 的 UUID 转换异常升级成 500；
    # 不区分「格式非法」与「不存在」——保持 IDOR 存在性不可探测语义。
    try:
        _uuid.UUID(str(content_id))
    except (ValueError, AttributeError, TypeError) as exc:
        raise ApiError(ERR_CONTENT_010, "内容不存在或无权访问", http=404) from exc
    row = db.execute(
        select(Content).where(
            Content.id == content_id,
            Content.user_id == user_id,
            alive_clause(Content),
        )
    ).scalar_one_or_none()
    if row is None:
        raise ApiError(ERR_CONTENT_010, "内容不存在或无权访问", http=404)
    return row


def _entry_out(r: VaultEntry) -> dict:
    return {
        "content_id": r.content_id,
        "note": r.note,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "granted_roles": r.granted_roles or [],
    }


class DbVaultAdapter:
    """Persistence-backed VaultPort. Session-bound per request via DI."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def lock(self, user_id: str, content_id: str, *, note: str | None = None) -> dict:
        if note is not None and len(note) > 200:
            raise ValueError("note 不得超过 200 字符（与 API 契约一致）")
        _require_alive_content(self._db, user_id, content_id)
        row = _current_entry(self._db, user_id, content_id)
        if row is None:
            row = VaultEntry(user_id=user_id, content_id=content_id, note=note)
            self._db.add(row)
            try:
                self._db.flush()
            except IntegrityError:
                # 并发双锁：回读既有行，不把 500 抛给调用方（幂等承诺）
                self._db.rollback()
                row = _current_entry(self._db, user_id, content_id)
                if row is None:  # 极端情况：对方已解锁，重试一次
                    return self.lock(user_id, content_id, note=note)
                return _entry_out(row)
            try:
                record_audit(
                    self._db, user_id, action="vault_lock", target=content_id,
                    detail={"note": note} if note else {}, actor_id=user_id,
                )
                self._db.commit()
            except Exception:  # noqa: BLE001 —— 审计失败整体回滚，不留无审计的锁
                self._db.rollback()
                raise
            self._db.refresh(row)
        return _entry_out(row)

    def unlock(
        self, user_id: str, content_id: str, key: str
    ) -> Literal["ok", "wrong_key", "not_locked", "unavailable"]:
        row = _current_entry(self._db, user_id, content_id)
        if row is None:
            return "not_locked"
        if not _verify_token(user_id, content_id, key, int(row.id)):
            return "wrong_key"
        row.unlocked_at = datetime.now(UTC)
        try:
            record_audit(
                self._db, user_id, action="vault_unlock", target=content_id, actor_id=user_id,
            )
            self._db.commit()
        except Exception:  # noqa: BLE001 —— 审计失败整体回滚，锁仍在
            self._db.rollback()
            raise
        return "ok"

    def token(self, user_id: str, content_id: str) -> str:
        """解锁令牌（等同密码，不写日志；只在本人在场时调用）。"""
        _require_alive_content(self._db, user_id, content_id)
        entry = _current_entry(self._db, user_id, content_id)
        if entry is None:
            raise ValueError("内容未锁定，无解锁令牌")
        return _unlock_token(user_id, content_id, int(entry.id))

    def locked_ids(self, user_id: str) -> frozenset[str]:
        """当前仍锁定的 content_id 集合；解锁后条目不再包含。"""
        rows = self._db.execute(
            select(VaultEntry.content_id).where(
                VaultEntry.user_id == user_id,
                VaultEntry.unlocked_at.is_(None),
            )
        ).scalars().all()
        return frozenset(rows)

    def list(self, user_id: str, *, limit: int = 100) -> tuple[VaultItemView, ...]:
        q = (
            select(VaultEntry)
            .where(VaultEntry.user_id == user_id, VaultEntry.unlocked_at.is_(None))
            .order_by(VaultEntry.created_at.desc())
            .limit(min(max(limit, 1), 200))
        )
        return tuple(
            VaultItemView(
                content_id=r.content_id,
                created_at=r.created_at.isoformat() if r.created_at else "",
                note=r.note or "",
                granted_roles=tuple(r.granted_roles or ()),
            )
            for r in self._db.execute(q).scalars().all()
        )


def get_vault_port(db: Session = Depends(get_db)) -> VaultPort:
    """FastAPI dependency provider — binds the request session to the port."""
    return DbVaultAdapter(db)


__all__ = ["DbVaultAdapter", "get_vault_port"]
