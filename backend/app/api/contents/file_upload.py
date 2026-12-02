"""D1 多类型文件收件端点（2026-11-27）：POST /api/v1/contents/upload-file

与既有 `/contents/upload`（仅照片）并行，按 §D1 的收件承诺：
  · 魔数零信任：`sniff_and_check` 一次做完类型识别 + 每类独立上限
  · 伪装文件 422（回显"魔数"）、超限 413（回显"上限"与该类 MB 数）
  · 七类全收；敏感文件**不**走 moderate 拒绝、不进保险箱——按类型原样收、
    同一管线入队、正文/元数据照常进检索
  · 抽出的正文在 API 侧同步写进 content.text（记忆双写当场可见），
    worker 侧 file_kind handler 再抽取/分类/向量化（幂等，不重复副作用）

## 分层（A1 收编 · 2026-11-28）

本模块只留 **HTTP 语义 + 纯校验**：
  · HTTP：multipart 解析、按类上限流式读取、413/422 状态码映射、错误码文案；
  · 纯校验：魔数/上限（L2 `app.ports.file_kinds`）、正文抽取与 MIME
    （L2 `app.ports.text_extract`）、meta JSON 与来源白名单（L2 `INTAKE_SOURCES`）；
  · 持久化编排（存原件 → 写 contents → 入队 pipeline → 记忆双写 → 幂等回放）
    整体搬入 L2 端口 `FileIntakePort`，实现见 `app.infra.file_intake`，由 `Depends`
    注入 —— 本模块不再 import 任何 `app.services.*`。

注册：本模块由 `api/contents/__init__.py` 末尾 import，端点挂共享 router。
"""
from __future__ import annotations

import inspect
import json
import logging
from typing import Any, BinaryIO

from fastapi import Depends, File, Form, UploadFile
from sqlalchemy.orm import Session

from app.api.contents.serializers import _to_out, router
from app.api.deps import get_current_user
from app.core.errors import (
    ERR_CONTENT_005,
    ERR_CONTENT_006,
    ERR_CONTENT_007,
    ERR_CONTENT_010,
    ApiError,
)
from app.db.models import Content, User
from app.db.session import get_db
from app.infra.file_intake import get_file_intake_port
from app.ports.file_intake import INTAKE_SOURCES, FileIntakePort
from app.ports.file_kinds import (
    KIND_OFFICE,
    SNIFF_TOO_LARGE,
    max_bytes_for,
    sniff_and_check,
    sniff_for_cap,
)
from app.ports.text_extract import build_search_text, mime_for, parse_ts
from app.schemas.common import ApiResponse
from app.schemas.content import ContentOut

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

# 文件来源白名单（L2 契约）：照片链路 source 枚举 + 服务间镜像写入的 "agent"
_ALLOWED_SOURCES = frozenset(INTAKE_SOURCES)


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
    intake: FileIntakePort = Depends(get_file_intake_port),
    user: User = Depends(get_current_user),
):
    """多类型文件中转上传（原件 → storage → contents → 管线 → 检索）。

    multipart 表单：
      file: 任意清单内类型文件（魔数为准，扩展名/content-type 仅辅助）
      meta: JSON {remark, source, taken_at, extra, client_generated_id}
            —— remark 建议带人物/时间/情绪，供无正文类型入检索

    失败语义：魔数不符 422 CONTENT_006（含"魔数"）；超该类上限 413 CONTENT_007
    （含"上限"）；meta 非法/source 非法/taken_at 非法 422 CONTENT_005。
    不静默失败、不编造 URL。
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
    cgid = str(meta_obj.get("client_generated_id") or "")[:64] or None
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

    # 持久化编排（存原件 / 写行 / 入队 / 记忆双写 / 幂等回放）走 L2 端口
    receipt = intake.store_and_enqueue(
        str(user.id),
        data,
        filename,
        kind,
        mime,
        text,
        {
            "remark": remark,
            "source": source,
            "taken_at": taken_at,
            "extra": extra,
            "client_generated_id": cgid,
        },
    )

    # D1 §314：上传成功后立即预转预览（与主入库解耦，失败只记日志）。
    # 幂等命中（同一 client_generated_id 重放）不算"新上传"，与搬迁前一致不重复投递。
    if receipt.idempotent:
        logger.info("命中幂等记录，跳过预览预转 content=%s", receipt.content_id)
    else:
        try:
            from app.workers.preview_job import enqueue_preview

            enqueue_preview(receipt.content_id)
        except Exception:  # noqa: BLE001 —— 预览是附加层，失败绝不否定上传成功
            logger.warning("预览预转入队失败 content=%s", receipt.content_id, exc_info=True)

    row = db.get(Content, receipt.content_id)
    if row is None:  # 防线：回执与库不一致（端口刚提交过，理论不可达）
        raise ApiError(ERR_CONTENT_010, "文件记录不存在", http=404)
    return ApiResponse(data=_to_out(row))
