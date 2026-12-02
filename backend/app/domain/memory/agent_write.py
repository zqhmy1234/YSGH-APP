"""L1 canonical memory write core（T17/T17b，从 api/agent_profile.py 纯搬移）。

只依赖注入的 db session API（``get/add/flush/commit/rollback/begin_nested``），
**不 import sqlalchemy**（§3.4 R1），也不 import app.services（L2 不反向依赖
L3/L0 service）。Pydantic wire 模型留在 L3；本模块接收 duck-typed 请求对象，
返回普通 dict，由 api 层包成响应模型——wire 形状逐字段不变。

证据铁律、整批事务 + 快照回滚、应用写 change log、entry_id + operation_id
双幂等全部保持原语义，详见 ``app.api.agent_profile.write_memory_for_agent``。
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import UTC, datetime
from typing import Any

logger = logging.getLogger(__name__)

ENTRY_ID_RE = re.compile(r"^m_[0-9a-f]{12}$")
_UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")

# LLM 自报 id 的类型别名——永远拒绝（拍板 §32.1）。
_SELF_REPORTED_EVIDENCE_TYPES = frozenset({
    "llm", "llm_self_report", "llm_self_reported", "self_reported", "self_report",
    "model", "ai", "ai_generated", "generated", "hallucinated", "fabricated", "guess",
})
# 允许的真实锚点类型：backend 注入的 message_id、用户明确陈述、内容 id、事件 id。
_ALLOWED_EVIDENCE_TYPES = frozenset({
    "message_id", "user_statement", "content_id", "event_id", "agent_evidence",
})


def valid_evidence(items: list[dict], db: Any | None, user_id: str) -> tuple[list[dict], str]:
    """证据铁律：拒绝 LLM 自报，message_id 必须在 chat_messages/messages 可回指。

    ``db.get`` 等价替代原先的 ``select(...).where(id=..., user_id=...)``：主键
    命中后再校验归属；异常一律 fail-closed。db/user_id 缺失（纯逻辑单测）时
    只做形状校验。
    """
    valid: list[dict] = []
    if not items:
        return [], "missing_evidence"
    for raw in items:
        if not isinstance(raw, dict):
            continue
        etype = str(raw.get("type") or "").strip().lower()
        eid_raw = raw.get("id") if raw.get("id") not in (None, "") else raw.get("content_id")
        eid = str(eid_raw or "").strip()
        if not etype or not eid:
            continue
        if etype in _SELF_REPORTED_EVIDENCE_TYPES or etype not in _ALLOWED_EVIDENCE_TYPES:
            continue
        if etype == "message_id":
            if not _UUID_RE.match(eid) and not eid.isdigit():
                continue
            if db is not None and user_id:
                found = False
                try:
                    if _UUID_RE.match(eid):
                        from app.db.models.chat import ChatMessage

                        row = db.get(ChatMessage, eid)
                        found = row is not None and str(row.user_id) == user_id
                    if not found and eid.isdigit():
                        from app.db.models.message import Message

                        row = db.get(Message, int(eid))
                        found = row is not None and str(row.user_id) == user_id
                except Exception:  # noqa: BLE001 —— 校验库异常 ⇒ fail-closed
                    found = False
                if not found:
                    continue
        item = dict(raw)
        item["type"] = etype
        item["id"] = eid
        valid.append(item)
    if not valid:
        return [], "invalid_evidence"
    return valid, ""


def batch_hash_for(req: Any, user_id: str) -> str:
    """确定性批次键：同输入重跑收敛为同一条 memory_batches 回执。"""
    if req.batch_hash:
        return req.batch_hash
    if req.op == "update_summary":
        # 更新路径只认真正生效的字段：text/evidence 被忽略，不能影响幂等键。
        payload = {
            "user_id": user_id,
            "op": req.op,
            "operation_id": req.operation_id or "",
            "entries": [
                {"entry_id": e.entry_id, "summary": e.summary.strip()}
                for e in req.entries
            ],
        }
    else:
        payload = {
            "user_id": user_id,
            "op": req.op,
            "operation_id": req.operation_id or "",
            "entries": [
                {
                    "entry_id": e.entry_id,
                    "text": e.text,
                    "summary": e.summary,
                    "evidence": sorted(str(x.get("id") or "") for x in e.evidence if isinstance(x, dict)),
                    "category": e.category or "",
                    "mood": e.mood or "",
                    "topics": sorted(str(t) for t in (e.topics or [])),
                    # #55：supersedes 改变"关哪条旧行"这一副作用，必须进幂等键，
                    # 否则同 entry_id 换了纠正目标会被旧批次回执当成重试吞掉。
                    "supersedes": getattr(e, "supersedes", "") or "",
                }
                for e in req.entries
            ],
        }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    ).hexdigest()


def supersede_rejection_reason(db: Any, user_id: str, item: Any) -> str:
    """校验 ``supersedes``（要关闭的旧条目）是否可关；通过返回空串。

    #55：纠正旧记忆必须在**同一个事务**里"写新行 + 关旧行"。旧 id 不存在 /
    不属于本人 / 已经关闭，都必须显式拒绝整笔写入——静默成功会让用户以为
    改好了，实际旧事实还活着（或压根没这条记忆）。
    """
    old_id = str(getattr(item, "supersedes", "") or "").strip()
    if not old_id:
        return ""
    if old_id == item.entry_id:
        return "supersedes_self"
    if not ENTRY_ID_RE.match(old_id):
        return "invalid_supersedes"
    from app.db.models.memory import MemoryEntry

    row = db.get(MemoryEntry, old_id)
    if row is None:
        return "supersedes_not_found"
    if str(row.user_id) != str(user_id):
        return "supersedes_foreign_entry"
    if row.valid_to is not None:
        return "supersedes_already_closed"
    return ""


def close_superseded(
    db: Any,
    *,
    user_id: str,
    old_row: Any,
    new_entry_id: str,
    batch_key: str,
    reason: str,
    evidence: list[dict],
) -> None:
    """关闭被纠正的旧行（valid_to + superseded_by）并留审计。

    只在调用方已开启的事务内调用；本函数不 commit，失败由外层整批回滚。
    口径与 ``DELETE /memory/agent/{entry_id}`` 的软删保持一致：物理行保留，
    ``superseded_by`` 记新条目，correction + change log 各写一条。
    """
    from app.db.models.memory import MemoryChangeLog, MemoryCorrection

    old_row.valid_to = datetime.now(UTC).date()
    old_row.superseded_by = new_entry_id
    db.add(MemoryCorrection(
        user_id=user_id, target_type="entry", target_id=old_row.entry_id,
        field="text", value=new_entry_id, reason="agent_supersede",
    ))
    db.add(MemoryChangeLog(
        user_id=user_id, batch_hash=batch_key, entry_id=old_row.entry_id,
        op="supersede", before=str(old_row.text or "")[:2000], after=new_entry_id,
        reason=reason, evidence=evidence or list(old_row.evidence or []),
    ))


def restore_snapshot(db: Any, snapshot: dict[str, dict]) -> None:
    """失败时把 before-image 显式写回 session（快照回滚的可见证据）。"""
    from app.db.models.memory import MemoryEntry

    for entry_id, before in snapshot.items():
        row = db.get(MemoryEntry, entry_id)
        if row is None:
            continue
        for key, value in before.items():
            if hasattr(row, key):
                setattr(row, key, value)


def update_summaries(
    req: Any,
    db: Any,
    user_id: str,
    batch_key: str,
    operation_id: str,
) -> dict[str, Any]:
    """显式摘要更新：只改 summary，其他字段一律拒绝改；返回 wire-ready dict。"""
    from app.db.models.memory import MemoryBatch, MemoryChangeLog, MemoryEntry
    from app.infra.audit import record_audit

    to_update: list[tuple[Any, Any, list[dict]]] = []
    rejected_results: list[dict] = []
    seen: set[str] = set()

    for item in req.entries:
        if not ENTRY_ID_RE.match(item.entry_id):
            rejected_results.append({"entry_id": item.entry_id, "status": "rejected", "reason": "invalid_entry_id"})
            continue
        if item.entry_id in seen:
            rejected_results.append({"entry_id": item.entry_id, "status": "rejected", "reason": "duplicate_entry_id"})
            continue
        seen.add(item.entry_id)
        row = db.get(MemoryEntry, item.entry_id)
        if row is None:
            rejected_results.append({"entry_id": item.entry_id, "status": "rejected", "reason": "entry_not_found"})
            continue
        if str(row.user_id) != user_id:
            rejected_results.append({"entry_id": item.entry_id, "status": "rejected", "reason": "foreign_entry"})
            continue
        if row.valid_to is not None:
            rejected_results.append({"entry_id": item.entry_id, "status": "rejected", "reason": "entry_closed"})
            continue
        if not (item.summary or "").strip():
            rejected_results.append({"entry_id": item.entry_id, "status": "rejected", "reason": "empty_summary"})
            continue
        to_update.append((item, row, list(row.evidence or [])))

    if rejected_results:
        return {
            "status": "rejected", "reason": "summary_update_rejected",
            "rejected": len(rejected_results), "operation_id": operation_id,
            "batch_hash": batch_key, "results": rejected_results,
        }

    snapshot: dict[str, dict] = {
        item.entry_id: {
            "summary": row.summary, "recorded_at": row.recorded_at,
            "text": row.text, "valid_from": row.valid_from,
            "valid_to": row.valid_to, "evidence": list(row.evidence or []),
        }
        for item, row, _ in to_update
    }
    now = datetime.now(UTC)
    updated = 0
    results: list[dict] = []
    try:
        with db.begin_nested():
            for item, row, evidence in to_update:
                before_summary = str(row.summary or "")
                row.summary = item.summary.strip()
                row.recorded_at = now          # valid_from 不变
                db.add(MemoryChangeLog(
                    user_id=user_id, batch_hash=batch_key, entry_id=item.entry_id,
                    op="update", before=before_summary[:2000], after=row.summary[:2000],
                    reason=f"summary_update:{operation_id or 'agent_update'}", evidence=evidence,
                ))
                record_audit(db, user_id, action="memory_written", target=item.entry_id,
                             detail={"op": "update_summary"})
                updated += 1
                results.append({
                    "entry_id": item.entry_id, "status": "updated",
                    "summary": row.summary, "evidence_reused": True,
                })
            db.add(MemoryBatch(batch_hash=batch_key, receipt={
                "op": "update_summary", "operation_id": operation_id,
                "entry_ids": [item.entry_id for item, _, _ in to_update], "updated": updated,
            }))
            db.flush()
        db.commit()
    except Exception:  # noqa: BLE001 —— 整批回滚 + 快照复原
        db.rollback()
        restore_snapshot(db, snapshot)
        logger.exception("summary update failed; rolled back whole batch batch_hash=%s", batch_key)
        raise

    return {
        "entry_id": req.entries[0].entry_id if len(req.entries) == 1 else "",
        "status": "updated", "operation_id": operation_id, "batch_hash": batch_key,
        "written": updated, "results": results,
    }


__all__ = [
    "ENTRY_ID_RE",
    "batch_hash_for",
    "close_superseded",
    "restore_snapshot",
    "supersede_rejection_reason",
    "update_summaries",
    "valid_evidence",
]
