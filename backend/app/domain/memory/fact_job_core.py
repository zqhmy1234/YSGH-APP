"""Fact Job 的数据类 + 确定性纯函数 + 原子写回辅助（T34 从 worker 纯搬移）。

从 ``app.workers.fact_job`` 抽出，行为一字不改。分层约束（§3.4 R1）：
本模块**不 import sqlalchemy / app.services**；DB 操作只使用注入 session 的
API（``get/add/execute/flush/commit``）与 ORM 模型自身的 ``__table__`` 构造
语句。模型类作为参数注入，保留 worker 层 monkeypatch 测试缝（test_fact_job
的 SQLite 镜像表）。

worker 仍保留：路径 bootstrap、LingquDigestClient、run_fact_job 编排、CLI。
"""
from __future__ import annotations

import hashlib
import json
import logging
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

logger = logging.getLogger("yishu.fact_job")

# ---- Contract constants (do not change without a new DIGEST_VERSION) ----
WINDOW_MAX_CHARS = 3000
DIGEST_VERSION = "fact_job:v1"
DIGEST_SOURCE = "fact_job_digest"
EVIDENCE_TYPE_USER_STATEMENT = "user_explicit_statement"
MAX_PROPOSALS_PER_WINDOW = 5
MAX_EVIDENCE_MESSAGES = 6
SNIPPET_MAX_CHARS = 200
DIGEST_SYSTEM_PROMPT = (
    "你是记忆素材抽取器。只从用户原话中抽出用户明确陈述的事实素材，"
    "逐条输出 JSON 字符串数组。不要推测、不要补全、不要输出 id、不要解释。"
    "没有可抽取内容时输出 []。"
)


class DigestUnavailable(RuntimeError):
    """Digest model call failed or returned unusable output → gap, never a fake draft."""


@dataclass(frozen=True)
class FactMessage:
    """One user statement with its backend-owned anchor."""

    message_id: str
    content: str
    taken_at: str | None = None

    def __post_init__(self) -> None:
        if not self.message_id or not str(self.message_id).strip():
            raise ValueError("FactMessage.message_id must be a real backend message id")
        if not self.content or not self.content.strip():
            raise ValueError("FactMessage.content must not be empty")


@dataclass(frozen=True)
class DigestWindow:
    """A ≤3000-char processing window; ``message_ids`` are the real anchors."""

    index: int
    text: str
    message_ids: tuple[str, ...]
    content_hash: str
    source_texts: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if len(self.text) > WINDOW_MAX_CHARS:
            raise ValueError("DigestWindow exceeds WINDOW_MAX_CHARS")
        if not self.message_ids:
            raise ValueError("DigestWindow requires at least one real message_id")


@dataclass(frozen=True)
class Proposal:
    """One extracted draft candidate, fully anchored by its window."""

    text: str
    window_index: int
    content_hash: str
    message_ids: tuple[str, ...]
    draft_token: str
    source_snippet: str = ""

    def evidence(self) -> list[dict[str, str]]:
        anchors: list[dict[str, str]] = []
        for message_id in self.message_ids[:MAX_EVIDENCE_MESSAGES]:
            anchors.append(
                {
                    "type": EVIDENCE_TYPE_USER_STATEMENT,
                    "label": "用户明确陈述",
                    "message_id": message_id,
                    "snippet": self.source_snippet[:SNIPPET_MAX_CHARS],
                    "normalized_content_hash": self.content_hash,
                }
            )
        return anchors


@dataclass(frozen=True)
class DigestRequest:
    """Lingqu ``purpose=digest`` call shape (no tools, no agent loop)."""

    system: str = DIGEST_SYSTEM_PROMPT
    user: str = ""
    purpose: str = "digest"
    max_tokens: int = 600
    temperature: float = 0.1
    window_index: int = 0


class DigestClient(Protocol):
    """Minimal seam for the Lingqu gateway (and for deterministic tests)."""

    def complete(self, request: DigestRequest) -> str:
        """Return the model's raw reply text."""


@dataclass(frozen=True)
class BatchSnapshot:
    """Pre-commit state used for explicit rollback compensation."""

    batch_hash: str
    existing_draft_ids: frozenset[int] = field(default_factory=frozenset)
    had_batch_receipt: bool = False
    had_gap_receipt: bool = False

    @property
    def max_draft_id(self) -> int:
        return max(self.existing_draft_ids) if self.existing_draft_ids else 0


@dataclass(frozen=True)
class FactJobResult:
    """Observable outcome of one worker run."""

    status: str  # ok | noop | gap
    batch_hash: str
    windows_total: int
    windows_processed: int
    draft_count: int
    skipped_count: int
    gaps: tuple[dict[str, str], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "batch_hash": self.batch_hash,
            "windows_total": self.windows_total,
            "windows_processed": self.windows_processed,
            "draft_count": self.draft_count,
            "skipped_count": self.skipped_count,
            "gaps": list(self.gaps),
        }


# ---- Pure helpers (deterministic, DB-free) ----
def normalize_content(text: str) -> str:
    """NFKC + whitespace collapse: the shared normalization for content hash."""
    return " ".join(unicodedata.normalize("NFKC", text or "").split())


def content_hash(text: str) -> str:
    """sha256 of the normalized statement."""
    return hashlib.sha256(normalize_content(text).encode("utf-8")).hexdigest()


def compute_batch_hash(user_id: str, windows: Sequence[DigestWindow]) -> str:
    """Deterministic batch key: same user + same ordered windows ⇒ same hash."""
    payload = {
        "version": DIGEST_VERSION,
        "user_id": user_id,
        "source": DIGEST_SOURCE,
        "windows": [
            {"index": w.index, "content_hash": w.content_hash, "message_ids": list(w.message_ids)}
            for w in windows
        ],
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _gap_key(batch_hash: str) -> str:
    return hashlib.sha256(f"gap:{batch_hash}".encode()).hexdigest()


def _draft_reason(batch_hash: str, statement_hash: str) -> str:
    return f"fact_job|batch={batch_hash}|h={statement_hash}|source={DIGEST_SOURCE}"


def build_windows(
    messages: Sequence[FactMessage], max_chars: int = WINDOW_MAX_CHARS
) -> list[DigestWindow]:
    """Greedily pack statements into ≤``max_chars`` windows, preserving order."""
    if max_chars < 16:
        raise ValueError("max_chars too small for a meaningful digest window")
    chunks: list[tuple[str, str, str]] = []
    for message in messages:
        normalized = normalize_content(message.content)
        if not normalized:
            continue
        for start in range(0, len(normalized), max_chars):
            chunks.append((message.message_id, normalized[start : start + max_chars], message.content))

    windows: list[DigestWindow] = []
    parts: list[str] = []
    ids: list[str] = []
    sources: list[str] = []
    index = 0

    def seal() -> None:
        nonlocal parts, ids, sources, index
        if not parts:
            return
        text = "\n".join(parts)
        windows.append(
            DigestWindow(
                index=index,
                text=text,
                message_ids=tuple(dict.fromkeys(ids)),
                content_hash=content_hash(text),
                source_texts=tuple(dict.fromkeys(sources)),
            )
        )
        index += 1
        parts, ids, sources = [], [], []

    for message_id, chunk, raw_text in chunks:
        extra = len(chunk) + (1 if parts else 0)
        if parts and len("\n".join(parts)) + extra > max_chars:
            seal()
        parts.append(chunk)
        ids.append(message_id)
        sources.append(raw_text)
    seal()
    return windows


def _digest_request(window: DigestWindow) -> DigestRequest:
    return DigestRequest(
        user=f"素材窗口（按行）：\n{window.text}\n只输出 JSON 字符串数组。",
        window_index=window.index,
    )


def parse_proposals(raw: str) -> tuple[str, ...]:
    """Parse a digest reply into plain statements; malformed → gap."""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:].strip()
    try:
        data = json.loads(text)
    except (ValueError, TypeError) as exc:
        raise DigestUnavailable(f"digest reply is not JSON: {type(exc).__name__}") from exc
    if isinstance(data, dict):
        data = data.get("proposals") or data.get("statements") or []
    if not isinstance(data, list):
        raise DigestUnavailable("digest reply JSON is not a list")
    out: list[str] = []
    seen: set[str] = set()
    for item in data:
        value = item.get("text") or item.get("statement") or item.get("content") if isinstance(item, dict) else item
        if not isinstance(value, str):
            continue
        statement = normalize_content(value)
        if not statement or statement in seen:
            continue
        seen.add(statement)
        out.append(statement)
        if len(out) >= MAX_PROPOSALS_PER_WINDOW:
            break
    return tuple(out)


def _proposals_from_window(
    window: DigestWindow, statements: Sequence[str]
) -> tuple[Proposal, ...]:
    proposals: list[Proposal] = []
    for statement in statements:
        statement_digest = content_hash(statement)
        proposals.append(
            Proposal(
                text=statement,
                window_index=window.index,
                content_hash=statement_digest,
                message_ids=window.message_ids,
                source_snippet=(window.source_texts[0] if window.source_texts else window.text)[
                    :SNIPPET_MAX_CHARS
                ],
                draft_token=f"draft_{hashlib.sha256(f'{window.content_hash}:{statement_digest}'.encode()).hexdigest()[:12]}",
            )
        )
    return tuple(proposals)


# ---- DB orchestration helpers (injected models keep the worker test seam) ----
def _snapshot(
    db: Any,
    user_id: str,
    batch_hash: str,
    *,
    batch_model: Any = None,
    draft_model: Any = None,
) -> BatchSnapshot:
    from app.db.models import MemoryBatch, MemoryDraft

    batch_model = batch_model or MemoryBatch
    draft_model = draft_model or MemoryDraft
    prefix = f"fact_job|batch={batch_hash}|%"
    drafts = draft_model.__table__
    ids = db.execute(
        drafts.select().where(drafts.c.user_id == user_id, drafts.c.reason.like(prefix))
    ).scalars().all()
    batch_row = db.get(batch_model, batch_hash)
    gap_row = db.get(batch_model, _gap_key(batch_hash))
    return BatchSnapshot(
        batch_hash=batch_hash,
        existing_draft_ids=frozenset(int(i) for i in ids),
        had_batch_receipt=batch_row is not None,
        had_gap_receipt=gap_row is not None,
    )


def _restore_snapshot(
    db: Any, user_id: str, snapshot: BatchSnapshot, *, draft_model: Any = None, log_model: Any = None
) -> int:
    """Compensating rollback if the DB backend cannot roll back a savepoint."""
    from app.db.models import MemoryChangeLog, MemoryDraft

    draft_model = draft_model or MemoryDraft
    log_model = log_model or MemoryChangeLog
    prefix = f"fact_job|batch={snapshot.batch_hash}|%"
    drafts = draft_model.__table__
    stale = db.execute(
        drafts.select().where(
            drafts.c.user_id == user_id,
            drafts.c.reason.like(prefix),
            drafts.c.id > snapshot.max_draft_id,
        )
    ).scalars().all()
    for draft_id in stale:
        db.execute(drafts.delete().where(drafts.c.id == draft_id))
    log_table = log_model.__table__
    db.execute(log_table.delete().where(log_table.c.batch_hash == snapshot.batch_hash))
    return len(stale)


def _write_gap(
    db: Any,
    batch_hash: str,
    *,
    user_id: str,
    windows_total: int,
    gaps: Sequence[dict[str, str]],
    previous_failed: Sequence[int] = (),
    batch_model: Any = None,
) -> None:
    from app.db.models import MemoryBatch

    batch_model = batch_model or MemoryBatch
    failed = sorted({int(g["window_index"]) for g in gaps} | set(previous_failed))
    key = _gap_key(batch_hash)
    receipt = {
        "status": "gap",
        "batch_hash": batch_hash,
        "user_id": user_id,
        "windows_total": windows_total,
        "failed_windows": failed,
        "gaps": list(gaps),
        "retryable": True,
        "generated_at": datetime.now(UTC).isoformat(),
    }
    row = db.get(batch_model, key)
    if row is None:
        db.add(batch_model(batch_hash=key, receipt=receipt))
    else:
        row.receipt = receipt
    db.commit()


__all__ = [
    "DIGEST_SOURCE",
    "DIGEST_SYSTEM_PROMPT",
    "DIGEST_VERSION",
    "EVIDENCE_TYPE_USER_STATEMENT",
    "MAX_EVIDENCE_MESSAGES",
    "MAX_PROPOSALS_PER_WINDOW",
    "SNIPPET_MAX_CHARS",
    "WINDOW_MAX_CHARS",
    "BatchSnapshot",
    "DigestClient",
    "DigestRequest",
    "DigestUnavailable",
    "DigestWindow",
    "FactJobResult",
    "FactMessage",
    "Proposal",
    "build_windows",
    "compute_batch_hash",
    "content_hash",
    "normalize_content",
    "parse_proposals",
]
