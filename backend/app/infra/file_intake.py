"""L0 infrastructure adapter for FileIntakePort (A1 收编 · 2026-11-28).

把 `POST /api/v1/contents/upload-file` 端点体里的**持久化编排等价搬迁**到这里：

  1. 幂等键命中 → 返回既有记录（`idempotent=True`；状态仍 processing 时补入队）
  2. 原件落对象存储（`files/{uid}/{uuid}{ext}`，服务端命名空间，客户端不可直传覆盖）
  3. 写 `contents` 行（commit 失败 → 删对象防孤儿，再抛）
  4. 变更日志（`log_content_created`，端间一致性）
  5. 正文非空时记忆双写（`MemoryPort`，附加层失败不回滚文件）
  6. 入队 pipeline（唯一键幂等；失败留痕不阻断，`enqueue_failed=True`）

端点侧因此只剩 HTTP 语义（multipart 解析、流式读取、413/422 映射、错误码文案）与
纯校验（魔数、来源白名单、taken_at 解析、正文抽取），本适配器**不做**魔数/大小判定。

依赖：同一请求的 ORM `Session`（由 `get_db` 注入，**不出现**在 L2 契约里）+ `StoragePort`；
记忆写入复用 `app.infra.memory.DbMemoryAdapter`（infra → infra，同层）。
"""
from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import Depends
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.core.queue import enqueue_unique
from app.db.models import Content
from app.db.session import get_db
from app.infra.memory import DbMemoryAdapter
from app.infra.query_helpers import alive_clause  # 结构棘轮：软删过滤走公共 helper
from app.infra.storage import get_storage_port
from app.ports.file_intake import FileIntakePort, IntakeReceipt
from app.ports.storage import StoragePort
from app.ports.text_extract import parse_ts
from app.services.pipeline import process_content
from app.services.sync_writes import log_content_created

logger = logging.getLogger("yishu.file_intake")


def object_key(user_id: str, filename: str, kind: str) -> str:
    """原件对象键：`files/{uid}/{uuid}{ext}`（服务端命名空间）。

    扩展名清洗与搬迁前逐字一致：取最后一段、只留 alnum、最长 16、为空回落 kind
    —— 客户端文件名里的 `/`、`\\`、`..` 因此不可能进键（路径穿越护栏）。
    """
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else kind
    ext = "".join(ch for ch in ext if ch.isalnum())[:16] or kind
    return f"files/{user_id}/{uuid.uuid4().hex}.{ext}"


def mark_enqueue_failed(db: Session, record: Content, exc: Exception) -> None:
    """入队失败留痕：保持 status=processing 且**不刷新 updated_at**。

    requeue_job 扫 updated_at 超龄（默认 1h）的 processing 重投；直接 SQL UPDATE
    并显式 `updated_at=Content.updated_at` 避免 ORM onupdate 重置超龄计时器。
    （自 `api/contents/file_upload._mark_enqueue_failed` 原样搬迁，语义零改动。）
    """
    extra = dict(getattr(record, "extra", None) or {})
    extra["enqueue_failed_at"] = datetime.now(UTC).isoformat()
    extra["error"] = {
        "code": "ENQUEUE_FAILED",
        "message": f"{type(exc).__name__}: {exc}"[:500],
        "retryable": True,
    }
    db.execute(
        update(Content)
        .where(Content.id == record.id)
        .values(extra=extra, updated_at=Content.updated_at)
    )
    db.commit()
    record.extra = extra  # 同步内存态，API 回执可见


def _normalize_meta(meta: dict[str, Any]) -> dict[str, Any]:
    """端口 meta → 落库字段（端点已完成语义校验，这里只做类型收敛）。

    `taken_at` 允许传 datetime（推荐，端点已用 `parse_ts` 解析）或 ISO 串（防御式
    兼容），final 一律为 aware datetime 或 None。
    """
    raw_taken = meta.get("taken_at")
    if isinstance(raw_taken, datetime):
        taken_at: datetime | None = raw_taken
    else:
        taken_at = parse_ts(str(raw_taken)) if raw_taken else None
    raw_extra = meta.get("extra")
    extra = dict(raw_extra) if isinstance(raw_extra, dict) else None
    remark = str(meta.get("remark") or "")[:2000] or None
    cgid = str(meta.get("client_generated_id") or "")[:64] or None
    return {
        "source": str(meta.get("source") or "app"),
        "taken_at": taken_at,
        "extra": extra,
        "remark": remark,
        "client_generated_id": cgid,
    }


class DbFileIntakeAdapter:
    """Persistence-backed `FileIntakePort`；Session 与存储端口按请求注入。"""

    def __init__(self, db: Session, storage: StoragePort | None = None) -> None:
        self._db = db
        # 缺省自建（与 `get_file_intake_port` 的 DI 走同一实现，二者等价）
        self._storage: StoragePort = storage if storage is not None else get_storage_port()
        self._memory = DbMemoryAdapter(db)

    # ── 契约实现 ──────────────────────────────────────────────────────
    def store_and_enqueue(
        self,
        user_id: str,
        data: bytes,
        filename: str,
        kind: str,
        mime: str,
        text: str,
        meta: dict[str, Any],
    ) -> IntakeReceipt:
        """收件并返回回执；幂等键命中时返回既有记录（idempotent=True）。"""
        db = self._db
        meta_fields = _normalize_meta(meta)
        cgid = meta_fields["client_generated_id"]

        # 幂等：同用户同 client_generated_id 命中即返回（状态仍 processing 时补入队）
        if cgid:
            existing = self._alive_by_cgid(user_id, cgid)
            if existing is not None:
                enqueue_failed = False
                if existing.status == "processing":
                    try:
                        enqueue_unique(process_content, str(existing.id), str(existing.id))
                    except Exception as exc:  # noqa: BLE001 —— 补偿留给 requeue_job
                        mark_enqueue_failed(db, existing, exc)
                        enqueue_failed = True
                        logger.warning("命中幂等记录补入队失败 content=%s: %s", existing.id, exc)
                return self._receipt(existing, idempotent=True, enqueue_failed=enqueue_failed)

        # 原件落 files/{uid}/{uuid}{ext}（服务端命名空间，客户端不可直传覆盖）
        cos_key = object_key(user_id, filename, kind)
        self._storage.put_object(cos_key, data)

        record = Content(
            user_id=user_id,
            content_type=kind,  # 仅作展示/筛选；分发走 file_kind 独立表
            file_kind=kind,
            file_name=filename[:255],
            mime=mime[:255],
            text=text,
            cos_key=cos_key,
            size_bytes=len(data),
            taken_at=meta_fields["taken_at"],
            remark=meta_fields["remark"],
            extra=meta_fields["extra"],
            source=meta_fields["source"],
            client_generated_id=cgid,
            status="processing",
        )
        try:
            db.add(record)
            db.commit()
        except Exception:
            db.rollback()
            self._storage.best_effort_delete(cos_key)  # 防孤儿对象（失败不影响错误语义）
            raise
        db.refresh(record)
        log_content_created(db, user_id, str(record.id))

        memory_reason = self._dual_write_memory(user_id, str(record.id), text)

        enqueue_failed = False
        try:
            enqueue_unique(process_content, str(record.id), str(record.id))
        except Exception as exc:  # noqa: BLE001 —— 入队失败留痕，requeue_job 扫超龄 processing 重投
            mark_enqueue_failed(db, record, exc)
            enqueue_failed = True
            logger.warning("文件上传后入队失败，等待 requeue_job 补偿 content=%s: %s", record.id, exc)

        return self._receipt(
            record,
            idempotent=False,
            memory_reason=memory_reason,
            enqueue_failed=enqueue_failed,
        )

    # ── 内部实现 ──────────────────────────────────────────────────────
    def _alive_by_cgid(self, user_id: str, cgid: str) -> Content | None:
        """「同用户 + 同幂等键 + 未删除」的内容行。

        与 `app.api.deps.find_alive_content_by_cgid` 同语义：L0 不得反向 import L3，
        故这里复用唯一软删出口 `alive_clause`（结构棘轮 soft_delete_filter 的
        单一实现），不手抄 `deleted_at` 条件。
        """
        return self._db.scalar(
            select(Content).where(
                Content.user_id == user_id,
                Content.client_generated_id == cgid,
                alive_clause(Content),
            )
        )

    def _dual_write_memory(self, user_id: str, content_id: str, text: str) -> str:
        """有正文才双写记忆（与 create_content 同口径）；异常不否定已入库文件。

        返回记忆写入回执的 reason（供回执诊断），失败返回空串。
        """
        if not text.strip():
            return ""
        try:
            receipt = self._memory.write(
                user_id,
                text=text,
                evidence=({"type": "content", "id": content_id},),
                idempotency_key=f"content:{content_id}",
                summary=text[:120],
                kind="episode",
            )
            self._db.commit()
            reason = str(receipt.reason or "")
            if reason.startswith("shadow"):
                logger.warning("文件记忆影子写降级 content=%s: %s", content_id, reason)
            return reason
        except Exception:  # noqa: BLE001 —— 附加层失败不回滚文件
            self._db.rollback()
            logger.warning("文件记忆双写失败 content=%s", content_id, exc_info=True)
            return ""

    @staticmethod
    def _receipt(
        row: Content,
        *,
        idempotent: bool,
        memory_reason: str = "",
        enqueue_failed: bool = False,
    ) -> IntakeReceipt:
        """ORM 行 → 不可变回执（不泄漏 ORM/Session 类型）。"""
        extra = dict(row.extra or {})
        return IntakeReceipt(
            content_id=str(row.id),
            cos_key=str(row.cos_key or ""),
            status=str(row.status or ""),
            file_name=str(row.file_name or ""),
            file_kind=str(row.file_kind or ""),
            mime=str(row.mime or ""),
            text=str(row.text or ""),
            size_bytes=int(row.size_bytes or 0),
            taken_at=row.taken_at,
            remark=row.remark,
            extra=extra or None,
            source=str(row.source or "app"),
            client_generated_id=row.client_generated_id,
            created_at=row.created_at,
            idempotent=idempotent,
            memory_reason=memory_reason,
            enqueue_failed=enqueue_failed,
        )


def get_file_intake_port(
    db: Session = Depends(get_db),
    storage: StoragePort = Depends(get_storage_port),
) -> FileIntakePort:
    """FastAPI dependency provider —— 绑定请求 Session 与存储端口。"""
    return DbFileIntakeAdapter(db, storage)


__all__ = [
    "DbFileIntakeAdapter",
    "get_file_intake_port",
    "mark_enqueue_failed",
    "object_key",
]
