"""检索路由：描述性搜索（B2 RAG，F5）+ 溯源 + 以图搜图（B2-4）+ 音频搜（B 方案）"""
import re
from pathlib import Path
from tempfile import NamedTemporaryFile

from fastapi import Depends, File, Query, UploadFile
from sqlalchemy.orm import Session

from app.api import make_router
from app.api.asr import _asr_error
from app.api.deps import agent_service_user, get_current_user
from app.core.errors import ERR_CONTENT_006, ERR_SEARCH_001, ERR_SEARCH_002, ApiError
from app.db.models import User
from app.db.session import get_db
from app.domain.search import (
    DomainSearchService,
    RecallKernel,
    search_by_audio,
    search_by_image,
)
from app.infra.asr import AsrError, temporary_suffix, validate_audio_bytes
from app.schemas.common import ApiResponse
from app.schemas.search import SearchQuery, SearchResult
from app.services.file_magic import is_photo_bytes

router = make_router(prefix="/api/v1/search", tags=["search"])

# 图片上传上限（以图搜图查询图）
_MAX_IMAGE_BYTES = 10 * 1024 * 1024

# R6#14（安全纵深）：查询图临时文件后缀白名单——suffix 含路径分隔符时
# NamedTemporaryFile 会落到非预期目录（Python 3.11 不拒分隔符），白名单外一律回退 .jpg。
_QUERY_IMAGE_SUFFIX = re.compile(r"^\.(jpg|jpeg|png|webp)$", re.IGNORECASE)


def _safe_image_suffix(filename: str) -> str:
    """查询图临时文件后缀：白名单匹配原样返回，否则默认 .jpg（防路径穿越/格式误判）"""
    raw = Path(filename or "query.jpg").suffix
    return raw if _QUERY_IMAGE_SUFFIX.match(raw) else ".jpg"


@router.post("/image", response_model=ApiResponse[SearchResult])
def search_by_image_api(
    file: UploadFile = File(..., description="查询图片（jpg/png，≤10MB）"),
    limit: int = Query(10, ge=1, le=50),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """以图搜图（B2-4）：上传图片 → Qwen3-VL caption → image_vec 相似检索

    查询向量 = BGE-M3(caption)（caption 向量化方案）；返回与描述性搜索同构结果。
    """
    data = file.file.read()
    if len(data) == 0:
        raise ApiError(ERR_SEARCH_001, "空图片文件", http=422)
    if len(data) > _MAX_IMAGE_BYTES:
        raise ApiError(ERR_SEARCH_002, f"图片超过 {_MAX_IMAGE_BYTES // 1024 // 1024}MB 上限", http=422)
    # R6#14（安全纵深）：查询图魔数校验——扩展名/content_type 头均不可信，
    # 与照片上传链路同款嗅探（防 HTML/脚本投毒进 VL 模型）
    if not is_photo_bytes(data):
        raise ApiError(ERR_CONTENT_006, "文件内容与图片格式不符（魔数校验失败）", http=422)
    suffix = _safe_image_suffix(file.filename or "query.jpg")
    with NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
        tmp.write(data)
        tmp_path = tmp.name
    try:
        result = search_by_image(tmp_path, SearchQuery(q="[image]", limit=limit), db=db, user_id=user.id)
    finally:
        Path(tmp_path).unlink(missing_ok=True)
    return ApiResponse(data=result)


@router.post("/audio", response_model=ApiResponse[SearchResult])
def search_by_audio_api(
    file: UploadFile = File(..., description="查询音频（M4A/WAV/MP3/AAC 等，≤8MB）"),
    limit: int = Query(10, ge=1, le=50),
    preferred: str = Query("auto", pattern="^(auto|funasr|sensevoice|mock)$"),
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """音频搜全模态（B 方案 2026-11-01）：上传录音 → ASR 转写 → 复用文本检索

    为什么要有这条端点（客户端其实也能两步走：/asr/transcribe → /search）：
    自动化评测与契约校验没有客户端就驱动不了音频检索；且后端单跳把"转写失败"
    与"搜不到"区分开（各自有独立错误码/日志），两步走时用户只看到一句"搜索失败"。

    返回结构与 `POST /api/v1/search` **完全同构**（同一 `SearchResult`）：
    `query/rewritten_query` = 转写文本（用户要能看到"这句话被听成了什么"），
    `intent` = 转写文本走路由的结果（text/image/mixed），客户端无需另写解析分支。

    错误映射复用 ASR 域（`_asr_error`）：音频参数/格式问题 → 422 ASR_001，
    转写服务不可用 → 503 ASR_002——两处各写一份码表必然漂移。
    """
    data = file.file.read()
    try:
        audio_format = validate_audio_bytes(data, file.filename)
    except AsrError as exc:
        raise _asr_error(exc) from exc
    # 临时文件保留真实扩展名：Fun-ASR Flash 依此构造 format 与 MIME
    tmp_path: str | None = None
    try:
        with NamedTemporaryFile(suffix=temporary_suffix(audio_format), delete=False) as tmp:
            tmp.write(data)
            tmp_path = tmp.name
        try:
            result = search_by_audio(
                tmp_path,
                SearchQuery(q="[audio]", limit=limit),
                db=db,
                user_id=user.id,
                # preferred 透传给 ASR 双通道（mock=离线评测/单测；auto=生产默认）
                preferred=preferred,
            )
        except AsrError as exc:
            raise _asr_error(exc) from exc
    finally:
        if tmp_path is not None:
            Path(tmp_path).unlink(missing_ok=True)
    return ApiResponse(data=result)


@router.post("", response_model=ApiResponse[SearchResult])
def search(
    req: SearchQuery,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """描述性搜索主链路（API-003）：
    query → LLM 改写/路由 → 多路召回（Qdrant dense+sparse RRF）→ payload filter
    → bge-reranker 粗排 → qwen-flash 精排 → 溯源。

    验收：Top3≥70% + P95<3s（M1 门禁，RET-014/RET-018）。

    安全修复（审查 MAJOR）：个人记忆检索必须登录后可用（此前未鉴权）。
    """
    port = DomainSearchService(db, user_id=str(user.id))
    return ApiResponse(data=port.search(req))


@router.post("/agent", response_model=ApiResponse[SearchResult], include_in_schema=False)
def search_for_agent(
    req: SearchQuery,
    db: Session = Depends(get_db),
    user: User = Depends(agent_service_user),
):
    """服务间检索：供 agent 服务以某用户身份复用本后端的 RAG 检索（W2 检索升级）。

    ## 为什么单独一条端点（而不是让原端点兼容服务间头）

    两条通道的信任模型完全不同：JWT 是「用户本人」，`X-Agent-Token` 是
    「持有共享密钥的服务、代任意用户行事」。把它们塞进同一个依赖，等于让
    一条可横向越权的通道挂在所有用户端点上。分开后暴露面最小：
    只此一个路径、`include_in_schema=False`（不入 OpenAPI 文档，不给扫描器指路）、
    鉴权逻辑独立可审计（`deps.agent_service_user`）。

    ## 与用户端点的差异（诚实标注，2026-11-25 T20/T24）

    · 本端点走 **Recall Kernel**（dense/sparse=Qdrant+BGE-M3，keyword=PG 精确
      补充，ledger=canonical 带证据条目），不再复用用户端 ``DomainSearchService``。
      用户端保持既有 RAG 管线不变，避免一次性改动影响 B9 门禁基线。
    · 时间参数 ``time_from/time_to`` 只作**列内精排权重**，不做 payload 硬过滤；
      时间窗外的事实仍在候选集。
    · ``alternates``（≤6）每个改写独立一票，RRF k=60；原文列 ``hits``（S1..）
      与摘要列 ``summaries``（W1..）独立排序独立截断；rerank 在 RRF 之后做
      列内精排、不参与投票（拍板 §32.3）。
    · 三态 ``status ∈ {grounded,partial,empty}`` + ``gap``：任一 dense/sparse/
      keyword 通道失败返回 ``partial`` + gap code，绝不静默伪装"没记录"；
      只有原文列真查过才允许 ``empty``。歧义查询返回 ``clarify``。
    · T32 敏感观察期未届满前默认走非敏感路径（``sensitive_filtered=true``），
      旧明文列不删。

    ## 审计

    服务间调用记一条结构化日志（只记 user_id 与查询长度，不记正文——
    与本项目日志隐私纪律一致），便于事后回答"谁在什么时候代谁查了什么"。
    """
    import logging

    logging.getLogger(__name__).info(
        "agent_search user_id=%s q_len=%s alternates=%s limit=%s",
        user.id,
        len(req.q or ""),
        len(req.alternates),
        req.limit,
    )
    kernel = RecallKernel(db, user_id=str(user.id))
    return ApiResponse(data=kernel.search(req))
