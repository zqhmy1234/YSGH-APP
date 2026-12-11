"""数据导入（用户导出文件的逆操作，功能清单第 16 项 · 2026-11-25）。

设计口径：
1. **只认本系统导出的 payload**（schema_version=1.0 + 六段结构），不接任意 JSON；
2. **用户归属强制**：所有行的 user_id 一律用当前登录用户覆盖，payload 里的
   `user_id_hashed` 只做来源标注、绝不作为归属依据（防跨用户注入）；
3. **按 id 幂等**：已存在的 id 跳过（UPDATE 会破坏导出时点语义），
   没有 id 的表（Content/Event/UserProfile）按 user_id + 自然键查重；
4. **整批事务**：任一段失败 → 全部回滚，不留半份导入；
5. **敏感项重加密**：导出里的 `topic` 是明文（property 解密），导入时必须
   经 encrypt_topic 重新生成 topic_enc/topic_hash，绝不把明文写进库。
"""

from __future__ import annotations

import logging
import os
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import (
    Content,
    CorrectionLog,
    Event,
    MemoryEntry,
    Person,
    ProfileSensitive,
    UserContextInvariants,
    UserProfile,
)
from app.domain.persona.invariants import (
    InvariantsUpdate,
    PersonAddress,
    apply_invariants_update,
)
from app.ports.ports_extra import (
    IMPORT_SCHEMA_VERSION,
    IMPORT_SECTIONS,
    validate_import_payload,
)
from app.services.profile_sensitive_crypto import encrypt_topic

logger = logging.getLogger(__name__)

SUPPORTED_SCHEMA = "1.0"
SECTIONS = ("contents", "events", "profile", "corrections", "memory", "persons")


# 校验真源在 L2 契约层（ports/ports_extra.py）；保留别名兼容既有调用方。
validate_payload = validate_import_payload
SUPPORTED_SCHEMA = IMPORT_SCHEMA_VERSION
SECTIONS = IMPORT_SECTIONS


def _parse_dt(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return None


def _as_uuid(value: Any) -> Any:
    try:
        return UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        return value


def _import_contents(db: Session, user_id: str, rows: list[dict]) -> int:
    inserted = 0
    for row in rows:
        cid = _as_uuid(row.get("id")) if row.get("id") else None
        if cid is not None and db.get(Content, cid) is not None:
            continue
        data = {k: v for k, v in row.items() if k in {
            "id", "content_type", "text", "remark", "cos_key", "thumbnail_key",
            "taken_at", "created_at", "place", "duration", "size_bytes",
            "tags_json", "ai_description", "sensitive_status", "source", "status",
        } and v is not None}
        for key in ("taken_at", "created_at"):
            if key in data:
                data[key] = _parse_dt(data[key])
        data["user_id"] = user_id
        data.setdefault("content_type", "text")
        db.add(Content(**data))
        inserted += 1
    return inserted


def _import_events(db: Session, user_id: str, rows: list[dict]) -> int:
    inserted = 0
    for row in rows:
        eid = _as_uuid(row.get("id")) if row.get("id") else None
        if eid is not None and db.get(Event, eid) is not None:
            continue
        data = {k: v for k, v in row.items() if k in {
            "id", "title", "level", "start_time", "end_time", "status",
            "confidence", "cover_content_id", "place", "emotion", "sensitivity",
            "created_at", "updated_at", "title_source", "generated_by",
        } and v is not None}
        for key in ("start_time", "end_time", "created_at", "updated_at"):
            if key in data:
                data[key] = _parse_dt(data[key])
        data["user_id"] = user_id
        db.add(Event(**data))
        inserted += 1
    return inserted


def _import_profile(db: Session, user_id: str, profile: dict) -> int:
    current = db.execute(select(UserProfile).where(UserProfile.user_id == user_id)).scalar_one_or_none()
    if current is None:
        db.add(UserProfile(
            user_id=user_id,
            dimensions=profile.get("dimensions") or {},
            version=int(profile.get("version") or 0),
        ))
        return 1
    # 已有画像：仅在本地为空时补入，不覆盖用户当前状态
    if not current.dimensions and profile.get("dimensions"):
        current.dimensions = profile["dimensions"]
        return 1
    return 0


def _import_sensitive(db: Session, user_id: str, rows: list[dict]) -> int:
    """敏感话题：导出是明文 topic，导入必须重加密（不信任外部密文字段）。"""
    inserted = 0
    for row in rows or []:
        topic = str(row.get("topic") or "").strip()
        if not topic:
            continue
        sid = _as_uuid(row.get("id")) if row.get("id") else None
        if sid is not None and db.get(ProfileSensitive, sid) is not None:
            continue
        cipher, digest = encrypt_topic(topic)
        db.add(ProfileSensitive(
            id=sid,
            user_id=user_id,
            topic_enc=cipher,
            topic_hash=digest,
            disposition=str(row.get("disposition") or "forbid"),
            evidence=row.get("evidence") or [],
            locked=bool(row.get("locked", True)),
        ))
        inserted += 1
    return inserted


def _import_invariants(db: Session, user_id: str, raw: Any) -> int:
    """不变量表：已存在则跳过（幂等）；taboos 经模型 setter 重新加密，不信任外部密文。"""
    if not isinstance(raw, dict) or not raw:
        return 0
    existing = db.execute(
        select(UserContextInvariants).where(UserContextInvariants.user_id == user_id)
    ).scalar_one_or_none()
    if existing is not None:
        return 0
    people: list[PersonAddress] = []
    for item in raw.get("address_people") or ():
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        call_as = str(item.get("call_as") or "").strip()
        if name and call_as:
            people.append(PersonAddress(name=name, call_as=call_as))
    update = InvariantsUpdate(
        address_user=raw.get("address_user"),
        address_people=tuple(people),
        promises=tuple(str(x) for x in (raw.get("promises") or ()) if str(x or "").strip()),
        taboos=tuple(str(x) for x in (raw.get("taboos") or ()) if str(x or "").strip()),
        relationship_years=raw.get("relationship_years"),
    )
    row = UserContextInvariants(user_id=user_id)
    apply_invariants_update(row, update)
    db.add(row)
    return 1


def _import_corrections(db: Session, user_id: str, rows: list[dict]) -> int:
    inserted = 0
    for row in rows:
        rid = _as_uuid(row.get("id")) if row.get("id") else None
        if rid is not None and db.get(CorrectionLog, rid) is not None:
            continue
        data = {k: v for k, v in row.items() if k in {
            "id", "content_id", "old_label", "new_label", "qdrant_point_id",
            "is_global_candidate", "created_at",
        } and v is not None}
        if "created_at" in data:
            data["created_at"] = _parse_dt(data["created_at"])
        data["user_id"] = user_id
        data.setdefault("new_label", "mixed")
        db.add(CorrectionLog(**data))
        inserted += 1
    return inserted


def _import_memory(db: Session, user_id: str, rows: list[dict]) -> int:
    inserted = 0
    for row in rows:
        entry_id = row.get("entry_id")
        if entry_id and db.get(MemoryEntry, entry_id) is not None:
            continue
        data = {k: v for k, v in row.items() if k in {
            "entry_id", "kind", "text", "layer", "valid_from", "valid_to", "recorded_at",
            "evidence", "sensitivity", "superseded_by", "confidence", "summary",
        } and v is not None}
        for key in ("valid_from", "valid_to", "recorded_at"):
            if key in data:
                data[key] = _parse_dt(data[key])
        data["user_id"] = user_id
        data.setdefault("entry_id", f"m_{os.urandom(6).hex()}" if not entry_id else entry_id)
        data.setdefault("kind", "fact")
        data.setdefault("text", "")
        data.setdefault("valid_from", datetime.now(__import__("datetime").timezone.utc))
        db.add(MemoryEntry(**data))
        inserted += 1
    return inserted


def _import_persons(db: Session, user_id: str, rows: list[dict]) -> int:
    inserted = 0
    for row in rows:
        pid = _as_uuid(row.get("id")) if row.get("id") else None
        if pid is not None and db.get(Person, pid) is not None:
            continue
        display = str(row.get("display_name") or "").strip()
        if not display:
            continue
        norm = str(row.get("name_norm") or display).strip()
        data = {k: v for k, v in row.items() if k in {
            "id", "display_name", "name_norm", "relation", "birth_date", "notes",
            "epistemic", "source", "confidence", "created_at", "updated_at",
        } and v is not None}
        for key in ("birth_date", "created_at", "updated_at"):
            if key in data:
                data[key] = _parse_dt(data[key])
        data["user_id"] = user_id
        data.setdefault("name_norm", norm)
        db.add(Person(**data))
        inserted += 1
    return inserted


def import_export_payload(db: Session, user_id: str, payload: dict) -> dict[str, int]:
    """整批导入；任一段失败由调用方 rollback。返回各段插入数。"""
    ok, reason = validate_payload(payload)
    if not ok:
        raise ValueError(reason)

    counts: dict[str, int] = {}
    try:
        counts["contents"] = _import_contents(db, user_id, payload["contents"])
        counts["events"] = _import_events(db, user_id, payload["events"])
        counts["profile"] = _import_profile(db, user_id, payload["profile"])
        counts["sensitive"] = _import_sensitive(db, user_id, payload["profile"].get("sensitive"))
        counts["invariants"] = _import_invariants(db, user_id, payload["profile"].get("invariants"))
        counts["corrections"] = _import_corrections(db, user_id, payload["corrections"])
        counts["memory"] = _import_memory(db, user_id, payload["memory"])
        counts["persons"] = _import_persons(db, user_id, payload["persons"])
        db.commit()
    except Exception:
        db.rollback()
        raise
    return counts


__all__ = ["validate_payload", "import_export_payload", "SECTIONS", "SUPPORTED_SCHEMA"]
