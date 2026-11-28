"""D1 多类型文件收件端点（2026-11-27）：POST /api/v1/contents/upload-file

与既有 `/contents/upload`（仅照片）并行，按 §D1 的收件承诺：
  · 魔数零信任：`sniff_and_check` 一次做完类型识别 + 每类独立上限
  · 伪装文件 422（回显"魔数"）、超限 413（回显"上限"与该类 MB 数）
  · 七类全收；敏感文件**不**走 moderate 拒绝、不进保险箱——按类型原样收、
    同一管线入队、正文/元数据照常进检索
  · 抽出的正文在 API 侧同步写进 content.text（记忆双写当场可见），
    worker 侧 file_kind handler 再抽取/分类/向量化（幂等，不重复副作用）

注册：本模块由 `api/contents/__init__.py` 末尾 import，端点挂共享 router。
"""
from __future__ import annotations

import inspect
import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any, BinaryIO

from fastapi import Depends, File, Form, UploadFile
from sqlalchemy import update
from sqlalchemy.orm import Session

from app.api.contents.serializers import _to_out, router
from app.api.deps import find_alive_content_by_cgid, get_current_user
from app.core.errors import (
    ERR_CONTENT_005,
    ERR_CONTENT_006,
    ERR_CONTENT_007,
    ApiError,
)
from app.core.queue import enqueue_unique
from app.db.models import Content, User
from app.db.session import get_db
from app.infra.memory import get_memory_port
from app.ports.memory import MemoryPort
from app.schemas.common import ApiResponse
from app.schemas.content import ContentOut
from app.services.external.storage import best_effort_delete, get_storage_backend
from app.services.file_extract import build_search_text, mime_for
from app.services.file_kinds import (
    KIND_OFFICE,
    SNIFF_TOO_LARGE,
    max_bytes_for,
    sniff_and_check,
    sniff_for_cap,
)
from app.services.pipeline import process_content
from app.services.sync_common import parse_ts
from app.services.sync_writes import log_content_created
from app.services.upload_meta import PHOTO_SOURCES

logger = logging.getLogger("yishu.contents.file_upload")

# 差距9：整个 HTTP body 的硬上限（1 MiB 留给 multipart 开销）；本版本 FastAPI
# 支持路由级 max_body_size，老版本（>=0.115 但 <新增参数）由下面流式读取兜底。
MAX_BODY_SIZE = 201 * 1024 * 1024
_SNIFF_BYTES = 4 * 1024       # 头部嗅探只读 4KB
_READ_CHUNK = 1 * 1024 * 1024  # 分块累加读，内存峰值降到该类上限
_ZIP_LOCAL_MAGIC = b"PK\x03\x04"

_ROUTE_KWARGS: dict[str, Any] = {}
if "max_body_size" in inspect.signature(router.post).parameters:
    _ROUTE_KWARGS["max_body_size"] = MAX_BODY_SIZE

# 文件来源沿用既有 source 枚举（ContentCreate 还允许 agent 镜像写入）
_ALLOWED_SOURCES = set(PHOTO_SOURCES) | {"agent"}


def _read_upload_bounded(file_obj: BinaryIO, filename: str) -> tuple[bytes, str]:
    """头部嗅探 kind → 按该类上限分块读取；超限立即 413，不无限读 200MB+。

    ZIP 家族头部无法区分 Office/ZIP（central directory 在尾部），流式阶段取
    两类中较大上限；完整读取后由 sniff_and_check 按真实 kind 复核最终上限。
    """
    head = file_obj.read(_SNIFF_BYTES)
    if not head:
        raise ApiError(ERR_CONTENT_006, "文件为空", http=422)
    verdict = sniff_for_cap(head, filename)
    if not verdict.ok or verdict.kind is None:
        raise ApiError(
            ERR_CONTENT_006,
            verdict.reason or "文件魔数与类型不符或类型不支持",
            http=422,
        )
    kind = verdict.kind
    cap = max_bytes_for(kind)
    if head[:4] == _ZIP_LOCAL_MAGIC:
        cap = max(cap, max_bytes_for(KIND_OFFICE))
    cap = min(cap, MAX_BODY_SIZE)

    data = bytearray(head)
    while True:
        chunk = file_obj.read(_READ_CHUNK)
        if not chunk:
            break
        if len(data) + len(chunk) > cap:
            raise ApiError(
                ERR_CONTENT_007,
                f"{kind} 文件超过单类上限 {cap // (1024 * 1024)}MB",
                http=413,
            )
        data.extend(chunk)
    return bytes(data), kind


def _put_object_streaming(backend: Any, key: str, data: bytes) -> None:
    """对象存储写入：后端提供 put_object_stream 时分块喂入；否则一次性 put。

    StorageBackend 抽象当前只声明 put_object(bytes)（见 G2 持有的 storage.py），
    故生产内存峰值由 `_read_upload_bounded` 的类上限决定，不额外复制大对象。
    """
    streamer = getattr(backend, "put_object_stream", None)
    if callable(streamer):
        view = memoryview(data)
        streamer(key, (view[i:i + _READ_CHUNK] for i in range(0, len(view), _READ_CHUNK)))
        return
    backend.put_object(key, data)


def _mark_enqueue_failed(db: Session, record: Content, exc: Exception) -> None:
    """入队失败留痕：保持 status=processing 且**不刷新 updated_at**。

    requeue_job 扫 updated_at 超龄（默认 1h）的 processing 重投；直接 SQL UPDATE
    并显式 `updated_at=Content.updated_at` 避免 ORM onupdate 重置超龄计时器。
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


def _parse_meta(meta: str) -> dict[str, Any]:
    """meta JSON 串 → dict；结构错误抛 CONTENT_005（与照片上传同语义）。"""
    try:
        obj = json.loads(meta) if meta.strip() else {}
    except json.JSONDecodeError as exc:
        raise ApiError(ERR_CONTENT_005, "meta 必须为合法 JSON 对象", http=422) from exc
    if not isinstance(obj, dict):
        raise ApiError(ERR_CONTENT_005, "meta 必须是 JSON 对象", http=422)
    return obj


@router.post("/upload-file", response_model=ApiResponse[ContentOut], **_ROUTE_KWARGS)
def upload_file(
    file: UploadFile = File(...),
    meta: str = Form("{}", max_length=16 * 1024),
    db: Session = Depends(get_db),
    memory: MemoryPort = Depends(get_memory_port),
    user: User = Depends(get_current_user),
):
    """多类型文件中转上传（原件 → storage → contents → 管线 → 检索）。

    multipart 表单：
      file: 任意清单内类型文件（魔数为准，扩展名/content-type 仅辅助）
      meta: JSON {remark, source, taken_at, extra, client_generated_id}
            —— remark 建议带人物/时间/情绪，供无正文类型入检索

    失败语义：魔数不符 422 CONTENT_006（含"魔数"）；超该类上限 413 CONTENT_007
    （含"上限"）；meta 非法 422 CONTENT_005。不静默失败、不编造 URL。
    """
    meta_obj = _parse_meta(meta)
    filename = file.filename or "未命名文件"
    # 头部嗅探 kind → 按该类上限分块读（差距9）；超限时立即 413。
    data, _head_kind = _read_upload_bounded(file.file, filename)

    verdict = sniff_and_check(data, filename, len(data))
    if not verdict.ok:
        # 失败原因逐字回显；状态码按结构化 code 判定，不再解析中文文案。
        # 截断 PDF 只有文件头，此处即明确失败；不写空壳记录、不编造正文。
        http = 413 if verdict.code == SNIFF_TOO_LARGE else 422
        raise ApiError(
            ERR_CONTENT_007 if http == 413 else ERR_CONTENT_006,
            verdict.reason,
            http=http,
        )
    kind = verdict.kind
    if kind is None:  # 理论上 sniff_and_check 已拦，防线保留
        raise ApiError(ERR_CONTENT_006, "文件魔数与类型不符或类型不支持", http=422)

    # 幂等：同用户同 client_generated_id 命中即返回（状态仍 processing 时补入队）
    cgid = str(meta_obj.get("client_generated_id") or "")[:64] or None
    if cgid:
        existing = find_alive_content_by_cgid(db, str(user.id), cgid)
        if existing is not None:
            if existing.status == "processing":
                try:
                    enqueue_unique(process_content, str(existing.id), str(existing.id))
                except Exception as exc:  # noqa: BLE001 —— 补偿留给 requeue_job
                    _mark_enqueue_failed(db, existing, exc)
                    logger.warning("命中幂等记录补入队失败 content=%s: %s", existing.id, exc)
            return ApiResponse(data=_to_out(existing))

    source = str(meta_obj.get("source") or "app")
    if source not in _ALLOWED_SOURCES:
        raise ApiError(
            ERR_CONTENT_005,
            "source 非法（可选 " + "/".join(sorted(_ALLOWED_SOURCES)) + "）",
            http=422,
        )
    taken_at = parse_ts(str(meta_obj["taken_at"])) if meta_obj.get("taken_at") else None
    if meta_obj.get("taken_at") and taken_at is None:
        raise ApiError(ERR_CONTENT_005, "taken_at 格式无效（ISO8601）", http=422)
    extra = meta_obj.get("extra") if isinstance(meta_obj.get("extra"), dict) else None
    remark = str(meta_obj.get("remark") or "")[:2000] or None
    mime = mime_for(kind, filename)

    # 同步抽出正文：memory 双写与 API 回执当场就能看到文字（不必等 worker）；
    # worker 侧 handler 会再抽一次并补分类/向量，按 content_id 幂等。
    text = build_search_text(
        kind,
        data,
        filename,
        file_name=filename,
        mime=mime,
        extra={**(extra or {}), **({"remark": remark} if remark else {})},
        taken_at=taken_at,
    )

    # 原件落 files/{uid}/{uuid}{ext}（服务端命名空间，客户端不可直传覆盖）
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else kind
    ext = "".join(ch for ch in ext if ch.isalnum())[:16] or kind
    cos_key = f"files/{user.id}/{uuid.uuid4().hex}.{ext}"
    backend = get_storage_backend()
    _put_object_streaming(backend, cos_key, data)

    record = Content(
        user_id=str(user.id),
        content_type=kind,  # 仅作展示/筛选；分发走 file_kind 独立表
        file_kind=kind,
        file_name=filename[:255],
        mime=mime[:255],
        text=text,
        cos_key=cos_key,
        size_bytes=len(data),
        taken_at=taken_at,
        remark=remark,
        extra=extra,
        source=source,
        client_generated_id=cgid,
        status="processing",
    )
    try:
        db.add(record)
        db.commit()
    except Exception:
        db.rollback()
        best_effort_delete(cos_key, backend)  # 防孤儿对象（失败不影响错误语义）
        raise
    db.refresh(record)
    log_content_created(db, str(user.id), str(record.id))

    # 有正文才双写记忆（与 create_content 同口径）；异常不否定已入库文件。
    if text.strip():
        try:
            receipt = memory.write(
                str(user.id),
                text=text,
                evidence=({"type": "content", "id": str(record.id)},),
                idempotency_key=f"content:{record.id}",
                summary=text[:120],
                kind="episode",
            )
            db.commit()
            if receipt.reason.startswith("shadow"):
                logger.warning("文件记忆影子写降级 content=%s: %s", record.id, receipt.reason)
        except Exception:  # noqa: BLE001 —— 附加层失败不回滚文件
            db.rollback()
            logger.warning("文件记忆双写失败 content=%s", record.id, exc_info=True)

    try:
        enqueue_unique(process_content, str(record.id), str(record.id))
    except Exception as exc:  # noqa: BLE001 —— 入队失败留痕，requeue_job 扫超龄 processing 重投
        _mark_enqueue_failed(db, record, exc)
        logger.warning("文件上传后入队失败，等待 requeue_job 补偿 content=%s: %s", record.id, exc)

    # D1 §314：上传成功后立即预转预览（与主入库解耦，失败只记日志）
    try:
        from app.workers.preview_job import enqueue_preview

        enqueue_preview(str(record.id))
    except Exception:  # noqa: BLE001 —— 预览是附加层，失败绝不否定上传成功
        logger.warning("预览预转入队失败 content=%s", record.id, exc_info=True)
    return ApiResponse(data=_to_out(record))
