"""L0 infrastructure adapter for MemoryPort (L2 slice 6).

The §3.2 two-phase propose/commit/purge protocol was a design fiction — no
such implementation existed. The real capabilities are:
  - read: L1 read_snapshot (three-state MemorySnapshot, vault-filtered)
  - write: L1 MemoryWritePort dual-write (old authoritative + optional shadow),
    single idempotent entry keyed by idempotency_key
Purge belongs to LifecyclePort (account lifecycle), not here.

Both domain functions stay in L1; this adapter only binds the request session
and exposes the L2 contract.
"""
from __future__ import annotations

from fastapi import Depends
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.domain.memory.ledger import MemoryWritePort
from app.domain.memory.read_model import read_snapshot
from app.infra.vault import DbVaultAdapter
from app.ports.memory import MemoryPort, MemorySnapshot, WriteReceipt


class DbMemoryAdapter:
    """Persistence-backed MemoryPort. Session-bound per request via DI."""

    def __init__(self, db: Session) -> None:
        self._db = db
        self._write = MemoryWritePort.from_env()

    def read(self, user_id: str) -> MemorySnapshot:
        # vault_port bound to the same request session (infra→infra, same layer)
        return read_snapshot(self._db, user_id, vault_port=DbVaultAdapter(self._db))

    def write(
        self,
        user_id: str,
        *,
        text: str,
        evidence: tuple[dict, ...],
        idempotency_key: str,
        summary: str = "",
        kind: str = "episode",
    ) -> WriteReceipt:
        result = self._write.write(
            self._db,
            user_id=user_id,
            text=text,
            evidence=evidence,
            idempotency_key=idempotency_key,
            summary=summary,
            kind=kind,
        )
        return result.receipt  # 只暴露契约 DTO，不泄漏 MemoryWriteResult 内部字段


def get_memory_port(db: Session = Depends(get_db)) -> MemoryPort:
    """FastAPI dependency provider — binds the request session to the port."""
    return DbMemoryAdapter(db)


__all__ = ["DbMemoryAdapter", "get_memory_port"]
