"""Backend Fact Job (T30/T31) — offline digest worker.

Hard boundary (台账 §32.2 / v2 §6):
  * This module is a **background worker only**.  It is never imported by
    ``api/chat.py`` and never constructs a LangGraph agent or tool loop.
  * It writes **drafts only** (``memory_drafts``), awaiting explicit user
    confirmation.  It never touches ``memory_entries`` / confirmed memory.
  * Its model call goes through Lingqu with ``purpose="digest"`` — the same
    catalog and credentials as the chat path, but no tool loop.
  * Every extracted statement is anchored to a **real** ``message_id`` supplied
    by the caller (the backend's persisted ``chat_messages`` row).  Model output
    is used only for ``text``; ids are never read from it.

Idempotency / atomicity:
  ``batch_hash = sha256(canonical_json(version, user_id, source, window hashes))``
  A successful batch leaves a ``memory_batches`` receipt; re-running with the
  same input is a no-op.  A failed window leaves a separate gap receipt and no
  drafts at all: the whole batch is written inside one savepoint, rolled back
  on any exception, then the gap marker is committed.  The next run resumes
  only the failed windows.

T34: 数据类 / 纯函数 / 原子写回辅助已下沉至 ``app.domain.memory.fact_job_core``；
本文件只保留 worker 专属的路径 bootstrap、Lingqu client、编排与 CLI。
"""
from __future__ import annotations

import argparse
import json
import logging
import sys
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import MemoryBatch, MemoryChangeLog, MemoryDraft
from app.db.session import SessionLocal
from app.domain.memory.fact_job_core import (
    DIGEST_SOURCE,
    DIGEST_SYSTEM_PROMPT,
    DIGEST_VERSION,
    EVIDENCE_TYPE_USER_STATEMENT,
    SNIPPET_MAX_CHARS,
    WINDOW_MAX_CHARS,
    DigestClient,
    DigestRequest,
    DigestUnavailable,
    FactJobResult,
    FactMessage,
    Proposal,
    _digest_request,
    _draft_reason,
    _gap_key,
    _proposals_from_window,
    _restore_snapshot,
    _snapshot,
    _write_gap,
    build_windows,
    compute_batch_hash,
    content_hash,
    parse_proposals,
)

# 旧调用方 / 测试仍从 worker 导入这些符号；真源在 domain core，这里只做再导出。
__all__ = [
    "DIGEST_SOURCE",
    "DIGEST_SYSTEM_PROMPT",
    "DIGEST_VERSION",
    "EVIDENCE_TYPE_USER_STATEMENT",
    "SNIPPET_MAX_CHARS",
    "WINDOW_MAX_CHARS",
    "DigestUnavailable",
    "FactMessage",
    "LingquDigestClient",
    "build_windows",
    "compute_batch_hash",
    "content_hash",
    "main",
    "parse_proposals",
    "run_fact_job",
]

logger = logging.getLogger("yishu.fact_job")

# 常量 / 数据类 / 纯函数从 core 直接 import（同模块可见），保持
# `from app.workers.fact_job import FactMessage, WINDOW_MAX_CHARS, ...` 等既有
# 调用方契约不变；真源唯一，不在 worker 复制常量。
def _ensure_repo_root_on_path() -> Path:
    """Put the repository root on ``sys.path`` before importing the gateway.

    The worker lives in ``<root>/backend/app/workers`` while Lingqu lives in
    ``<root>/agent/src/adapters/lingqu`` — two separate Python package trees.
    Bootstrapping from ``__file__`` makes the import work from any cwd;
    it is idempotent and changes no global config.
    """
    root = Path(__file__).resolve().parents[3]
    if not any(Path(entry).resolve() == root for entry in sys.path if entry):
        sys.path.insert(0, str(root))
    return root


class LingquDigestClient:
    """Call Lingqu's ``LLMRequest(purpose="digest")`` through its gateway.

    The import is deliberately lazy: the worker must start (and write gaps)
    even when the agent-side gateway is temporarily unavailable.  The gateway
    and catalog/credentials are shared with the chat path; no agent loop
    or tool schema is involved.  A chain (T02/T03) owns the gateway
    contract; this client only sends ``system``/``user``/``purpose`` and reads
    ``reply.text``.
    """

    def __init__(
        self,
        gateway: Any | None = None,
        request_factory: Callable[..., Any] | None = None,
    ) -> None:
        self._gateway = gateway
        self._request_factory = request_factory

    def complete(self, request: DigestRequest) -> str:
        if request.purpose != "digest":
            raise DigestUnavailable(f"unsupported purpose: {request.purpose}")
        _ensure_repo_root_on_path()
        try:
            from agent.src.adapters.lingqu.contracts import LLMRequest
            from agent.src.adapters.lingqu.gateway import LingquGateway
        except ImportError as exc:  # gateway restoration is A chain's T02/T03
            raise DigestUnavailable(f"Lingqu gateway unavailable: {exc}") from exc
        factory = self._request_factory or LLMRequest
        gateway = self._gateway or LingquGateway()
        try:
            reply = gateway.complete(
                factory(
                    purpose="digest",
                    system=request.system,
                    user=request.user,
                    max_tokens=request.max_tokens,
                    temperature=request.temperature,
                )
            )
        except Exception as exc:  # noqa: BLE001 — gateway errors are gaps, never fake drafts
            raise DigestUnavailable(f"Lingqu digest call failed: {type(exc).__name__}") from exc
        text = getattr(reply, "text", None)
        if not isinstance(text, str) or not text.strip():
            raise DigestUnavailable("Lingqu digest reply is empty")
        return text


def run_fact_job(
    db: Session,
    user_id: str,
    messages: Sequence[FactMessage],
    *,
    client: DigestClient | None = None,
    now: datetime | None = None,
) -> FactJobResult:
    """Extract draft proposals for one user's messages; never a half batch.

    ``client`` defaults to :class:`LingquDigestClient`.  ``now`` is accepted for
    deterministic tests; it is recorded in the receipt, never in ``batch_hash``.
    """
    if not user_id:
        raise ValueError("user_id is required")
    digest_client = client or LingquDigestClient()
    all_windows = build_windows(messages)
    windows = list(all_windows)
    batch_hash = compute_batch_hash(user_id, all_windows)
    windows_total = len(all_windows)

    receipt_row = db.execute(
        select(MemoryBatch).where(MemoryBatch.batch_hash == batch_hash)
    ).scalar_one_or_none()
    if receipt_row is not None and (receipt_row.receipt or {}).get("status") != "gap":
        receipt = dict(receipt_row.receipt or {})
        return FactJobResult(
            status="noop",
            batch_hash=batch_hash,
            windows_total=windows_total,
            windows_processed=0,
            draft_count=int(receipt.get("draft_count", 0)),
            skipped_count=int(receipt.get("skipped_count", 0)),
        )

    previous_failed: tuple[int, ...] = ()
    gap_row = receipt_row
    if gap_row is None or (gap_row.receipt or {}).get("status") != "gap":
        candidate = db.execute(
            select(MemoryBatch).where(MemoryBatch.batch_hash == _gap_key(batch_hash))
        ).scalar_one_or_none()
        if candidate is not None and (candidate.receipt or {}).get("status") == "gap":
            gap_row = candidate
    if gap_row is not None and (gap_row.receipt or {}).get("status") == "gap":
        previous_failed = tuple(int(i) for i in (gap_row.receipt or {}).get("failed_windows", []))
        windows = [w for w in windows if w.index in set(previous_failed)]

    gaps: list[dict[str, str]] = []
    candidates: list[Proposal] = []
    for window in windows:
        try:
            raw = digest_client.complete(_digest_request(window))
            statements = parse_proposals(raw)
            candidates.extend(_proposals_from_window(window, statements))
        except Exception as exc:  # noqa: BLE001 — one failed window ⇒ whole batch gap
            logger.warning(
                "fact job window failed user=%s batch=%s window=%s kind=%s",
                user_id, batch_hash, window.index, type(exc).__name__,
            )
            gaps.append(
                {
                    "window_index": str(window.index),
                    "content_hash": window.content_hash,
                    "error_kind": type(exc).__name__,
                }
            )

    if gaps:
        _write_gap(
            db, batch_hash, user_id=user_id, windows_total=windows_total,
            gaps=gaps, previous_failed=previous_failed, batch_model=MemoryBatch,
        )
        return FactJobResult(
            status="gap",
            batch_hash=batch_hash,
            windows_total=windows_total,
            windows_processed=len(windows) - len(gaps),
            draft_count=0,
            skipped_count=0,
            gaps=tuple(gaps),
        )

    snapshot = _snapshot(
        db, user_id, batch_hash, batch_model=MemoryBatch, draft_model=MemoryDraft
    )
    draft_count = 0
    skipped_count = 0
    nested = db.begin_nested()
    try:
        inserted_ids: list[int] = []
        seen_hashes: set[str] = set()
        for proposal in candidates:
            dedup_key = (user_id, proposal.content_hash, DIGEST_SOURCE)
            already = db.execute(
                select(MemoryDraft.id).where(
                    MemoryDraft.user_id == dedup_key[0],
                    MemoryDraft.reason.like(f"%|h={dedup_key[1]}|source={dedup_key[2]}"),
                ).limit(1)
            ).scalar_one_or_none()
            if already is not None or proposal.content_hash in seen_hashes:
                skipped_count += 1
                continue
            seen_hashes.add(proposal.content_hash)
            evidence = proposal.evidence()
            if not evidence:
                skipped_count += 1
                continue
            draft = MemoryDraft(
                user_id=user_id,
                layer="narrative",
                kind="episode",
                text=proposal.text,
                evidence=evidence,
                reason=_draft_reason(batch_hash, proposal.content_hash),
            )
            db.add(draft)
            db.flush()
            inserted_ids.append(int(draft.id))
            db.add(
                MemoryChangeLog(
                    user_id=user_id,
                    batch_hash=batch_hash,
                    entry_id=proposal.draft_token,
                    op="insert",
                    before="",
                    after=proposal.text[:SNIPPET_MAX_CHARS],
                    reason=_draft_reason(batch_hash, proposal.content_hash),
                    evidence=evidence,
                )
            )
            draft_count += 1

        receipt = {
            "status": "ok",
            "batch_hash": batch_hash,
            "user_id": user_id,
            "version": DIGEST_VERSION,
            "source": DIGEST_SOURCE,
            "windows_total": windows_total,
            "draft_ids": inserted_ids,
            "draft_count": draft_count,
            "skipped_count": skipped_count,
            "generated_at": (now or datetime.now(UTC)).isoformat(),
        }
        db.add(MemoryBatch(batch_hash=batch_hash, receipt=receipt))
        gap_row = db.get(MemoryBatch, _gap_key(batch_hash))
        if gap_row is not None:
            db.delete(gap_row)
        db.flush()
        nested.commit()
        db.commit()
    except Exception as exc:  # noqa: BLE001 — rollback to the pre-batch snapshot
        nested.rollback()
        _restore_snapshot(
            db, user_id, snapshot, draft_model=MemoryDraft, log_model=MemoryChangeLog
        )
        commit_gaps = [
            {
                "window_index": str(w.index),
                "content_hash": w.content_hash,
                "error_kind": "commit_failed",
            }
            for w in all_windows
        ]
        try:
            _write_gap(
                db, batch_hash, user_id=user_id, windows_total=windows_total,
                gaps=commit_gaps, previous_failed=previous_failed, batch_model=MemoryBatch,
            )
        except Exception:  # noqa: BLE001 — best effort: DB itself may be unavailable
            db.rollback()
            logger.exception("fact job gap marker failed user=%s batch=%s", user_id, batch_hash)
        logger.exception("fact job batch commit failed user=%s batch=%s", user_id, batch_hash)
        raise DigestUnavailable(f"batch commit failed: {type(exc).__name__}") from exc

    return FactJobResult(
        status="ok",
        batch_hash=batch_hash,
        windows_total=windows_total,
        windows_processed=len(candidates),
        draft_count=draft_count,
        skipped_count=skipped_count,
    )


# ---- Operational entry point (RQ / cron, never the HTTP chat path) ----
def _messages_from_payload(payload: Mapping[str, Any]) -> list[FactMessage]:
    rows = payload.get("messages") or []
    if not isinstance(rows, list):
        raise ValueError("payload.messages must be a list")
    return [
        FactMessage(
            message_id=str(row["message_id"]),
            content=str(row["content"]),
            taken_at=row.get("taken_at"),
        )
        for row in rows
        if isinstance(row, Mapping) and row.get("message_id") and row.get("content")
    ]


def main(argv: Sequence[str] | None = None) -> int:
    """CLI: ``python -m app.workers.fact_job --input payload.json [--dry-run]``."""
    parser = argparse.ArgumentParser(description="Run the backend Fact Job (offline).")
    parser.add_argument("--user-id", default="", help="Override payload.user_id")
    parser.add_argument("--input", required=True, help="JSON file with {user_id, messages:[...]}")
    parser.add_argument("--dry-run", action="store_true", help="Only compute windows/batch_hash")
    args = parser.parse_args(argv)

    payload = json.loads(Path(args.input).read_text(encoding="utf-8"))
    user_id = str(args.user_id or payload.get("user_id") or "")
    if not user_id:
        parser.error("user_id is required (--user-id or payload.user_id)")
    messages = _messages_from_payload(payload)
    windows = build_windows(messages)
    batch_hash = compute_batch_hash(user_id, windows)
    print(
        json.dumps(
            {
                "user_id": user_id,
                "messages": len(messages),
                "windows": len(windows),
                "batch_hash": batch_hash,
                "dry_run": args.dry_run,
            },
            ensure_ascii=False,
        )
    )
    if args.dry_run:
        return 0
    db = SessionLocal()
    try:
        result = run_fact_job(db, user_id, messages)
        print(json.dumps(result.as_dict(), ensure_ascii=False))
        return 0 if result.status in ("ok", "noop") else 1
    except Exception as exc:  # noqa: BLE001 — CLI reports failure; gap already stored when applicable
        logger.exception("fact job failed user=%s", user_id)
        print(f"fact job failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
