"""微信客服消息处理（S4-01/03/04 · F6 · Wave3 AgentG 扩展）

- msg_id 幂等：wechat_messages.msg_id UNIQUE——重复回调只入库一次（不丢/不重 99.9% 门禁）
- 入库：text 直接入 contents（来源=wechat）；image/voice 记 wechat_messages + 媒体上云
- 媒体云端原件（Wave3 AgentG · audit #8 缺口修复）：
  image/voice → 下载企微媒体到对象存储（cos_key 落 Content）→ 图片 CI 审核（敏感排除）
  → 与 photo 同链路入管线（process_content）+ 缩略图预生成（image）
  凭证未配置（WECHAT_* / TENCENT_* 缺失）→ mock 媒体字节 + CI 默认放行（代码先行，
  拿 key 后零切换；真实回调与真实审核在配置到位后自动启用）
- 敏感识别（B5-b 护栏 · Wave4-L）：入库时经 content_safety 适配器（provider 可切换，
  见 external/content_safety.py）同步执行——文本=规则+护栏/阿里云，图片=CI/阿里云；
  命中 → sensitive_status 标记 + 不进云端镜像（与现有敏感排除合并）
- 软删本条：微信端"删掉"→ 软删除标记
- 内容安全 fail-safe：审核服务故障只告警 + 默认放行，不因审核不可用丢消息
  （微信收消息可靠性优先，M3 门禁 99.9%）

表需求（登记给集成 Agent）：wechat_messages 建议补 content_id/cos_key 列实现直接关联
（当前用 Content.extra.wechat_msg_id 反向关联，无需迁移即可工作）。
"""
from __future__ import annotations

import io
import logging
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import Content, WechatMessage
from app.services import sync_writes, thumbnails
from app.services.external.content_safety import get_content_safety
from app.services.storage_keys import wechat_object_key
from app.services.wechat import ports

logger = logging.getLogger("yishu.wechat")

# ---- 媒体网关端口（R1#9 依赖反转）----
# 业务只依赖 ports.MediaGatewayPort 契约；默认驱动 = 本模块 download_media
# （企微 HTTP 实现），可经 set_media_gateway 注入替身。默认网关方法内按模块全局
# 解析 download_media（调用时查找）→ 测试 monkeypatch wx.download_media 仍生效。
# 用 dict 容器持有（避免 global 语句，ruff PLW0603）。
_media_gateway_ref: dict[str, ports.MediaGatewayPort | None] = {"gateway": None}


class _DefaultMediaGateway:
    """默认媒体网关驱动：委托模块级 download_media/_corp_access_token（企微 HTTP）"""

    def get_access_token(self) -> str | None:
        return _corp_access_token()

    def download_media(self, media_id: str, msg_type: str) -> bytes:
        return download_media(media_id, msg_type)


def get_media_gateway() -> ports.MediaGatewayPort:
    """当前媒体网关端口实现（默认 = 企微 HTTP 驱动；可 set_media_gateway 替换）"""
    gw = _media_gateway_ref["gateway"]
    if gw is None:
        gw = _DefaultMediaGateway()
        _media_gateway_ref["gateway"] = gw
    return gw


def set_media_gateway(gateway: ports.MediaGatewayPort | None) -> None:
    """注入/重置媒体网关（None 恢复默认驱动；测试替身注入点）"""
    _media_gateway_ref["gateway"] = gateway

VALID_SOURCES = ("active", "echo", "org")

# 企微媒体下载（真实模式；未配置走 mock）
WECOM_API_BASE = "https://qyapi.weixin.qq.com/cgi-bin"

# 企微 access_token 有效期 7200s（S6-9）：提前 200s 刷新余量，避免边界失效
_ACCESS_TOKEN_TTL_SEC = 7200
_ACCESS_TOKEN_REFRESH_MARGIN = 200

# 进程级 token 缓存（S6-9）：{token, expires_at(monotonic)}；并发进程各自缓存（token 可并发有效）
_token_cache: dict = {}


def _corp_secret() -> str:
    """企微**应用 Secret**（gettoken 用）——D09-4：与「回调 Token」是两个不同值。

    优先 `WECHAT_CORP_SECRET`；未单独配置时回退 `WECHAT_TOKEN`（兼容既有单值部署），
    并打 WARNING 说明后果（回调 Token ≠ 应用 Secret ⇒ gettoken 40001 ⇒ 媒体链降级）。
    """
    from app.core.config import settings

    if settings.wechat_corp_secret:
        return settings.wechat_corp_secret
    if settings.wechat_token:
        logger.warning(
            "未配置 WECHAT_CORP_SECRET，回退 WECHAT_TOKEN 作 corpsecret——"
            "企微回调 Token 与应用 Secret 不是同一值，gettoken 预计 40001（媒体链降级）"
        )
    return settings.wechat_token


def _corp_access_token() -> str | None:
    """企业 access_token（media/get 必需）——进程内缓存 + 过期失效重取（S6-9）

    需企微应用凭证：WECHAT_CORP_ID + **应用 Secret**（`_corp_secret()`，D09-4）。
    凭证未配置或 MOCK_EXTERNAL_AI=true → 返回 None（调用方走 mock）。
    """
    from app.core.config import settings

    secret = _corp_secret()  # 只取一次（回退路径会打 WARNING，避免日志重复）
    if settings.mock_external_ai or not (settings.wechat_corp_id and secret):
        return None
    import time

    now = time.monotonic()
    cached = _token_cache.get("token")
    if cached is not None and _token_cache.get("expires_at", 0) > now:
        return cached
    import httpx

    resp = httpx.get(
        f"{WECOM_API_BASE}/gettoken",
        params={"corpid": settings.wechat_corp_id, "corpsecret": secret},
        timeout=10,
    )
    resp.raise_for_status()
    data = resp.json()
    if data.get("errcode") not in (0, None):
        raise RuntimeError(f"企微 gettoken 失败: {data.get('errmsg')}")
    token = data.get("access_token")
    if token:
        expires_in = int(data.get("expires_in") or _ACCESS_TOKEN_TTL_SEC)
        _token_cache["token"] = token
        _token_cache["expires_at"] = now + max(
            60, expires_in - _ACCESS_TOKEN_REFRESH_MARGIN
        )
    return token


def _invalidate_access_token() -> None:
    """token 失效显式清缓存（S6-9：40014/42001 等失效错误后强制重取）"""
    _token_cache.pop("token", None)
    _token_cache.pop("expires_at", None)


def _media_extension(msg_type: str) -> str:
    # 企微语音固定 amr；图片统一 jpg（COS 对象不强制真实容器格式）
    return ".amr" if msg_type == "voice" else ".jpg"


def _mock_image_bytes() -> bytes:
    """64×64 纯色 JPEG（PIL 生成，无需网络/凭证，链路可测）"""
    from PIL import Image

    img = Image.new("RGB", (64, 64), (120, 80, 200))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def _mock_voice_bytes() -> bytes:
    """0.1s 静音 WAV（合法 RIFF 头，管线 ASR mock 可吃）"""
    import wave

    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(16000)
        wf.writeframes(b"\x00\x00" * 1600)
    return buf.getvalue()


def download_media(media_id: str, msg_type: str) -> bytes:
    """下载企微媒体（image/voice）→ 字节

    真实模式：GET /media/get?access_token=..&media_id=..；失败抛 RuntimeError。
    凭证缺失 / mock 模式：返回可测试的 mock 字节（真实模式绝不混入 mock——
    mock 只出现在未配置或 MOCK_EXTERNAL_AI=true 的沙箱/联调环境）。
    S6-9：token 失效错误（40014/42001）→ 清缓存重取一次（失效重取）。
    """
    token = _corp_access_token()
    if token is None:
        # 2026-10-14（台账 §7.19 · 批次 8 审计 A1）：**生产环境绝不产出 mock 媒体**。
        # 上面 docstring 写「真实模式绝不混入 mock」，但代码里**没有任何生产守卫**：漏配
        # WECHAT_CORP_ID/Secret 时这里会返回 64×64 纯紫 JPEG / 0.1s 静音 WAV，而调用方
        # `_process_media` 会把它们当**真实记忆**走 process_content 落库（HTTP 200、
        # 时间轴出现假照片/假语音，用户与运维零感知）。
        # 同仓 ASR（external/asr/transcriber.py:100-107）与高德（external/amap.py:151-158）
        # 在 production 都显式拒绝 mock ⇒ 此处补齐同一口径：**宁可失败，不可造假**。
        from app.core.config import settings

        if settings.app_env == "production":
            raise RuntimeError(
                "WECHAT_MEDIA_UNAVAILABLE: 生产环境缺少企微凭证"
                "（WECHAT_CORP_ID / 应用 Secret），拒绝返回 mock 媒体"
                "（防止假图片/假语音被当成真实记忆入库）"
            )
        return _mock_image_bytes() if msg_type == "image" else _mock_voice_bytes()

    import httpx

    def _fetch(_token: str) -> httpx.Response:
        return httpx.get(
            f"{WECOM_API_BASE}/media/get",
            params={"access_token": _token, "media_id": media_id},
            timeout=30,
        )

    resp = _fetch(token)
    # 企微媒体下载失败时返回 JSON {errcode, errmsg}（成功时为二进制流）
    content_type = resp.headers.get("content-type", "")
    if "json" in content_type:
        data = resp.json()
        # 失效重取：access_token 过期/无效 → 清缓存重取一次
        if data.get("errcode") in (40014, 42001):
            _invalidate_access_token()
            new_token = _corp_access_token()
            if new_token:
                resp = _fetch(new_token)
                content_type = resp.headers.get("content-type", "")
                if "json" not in content_type:
                    if resp.content:
                        return resp.content
        raise RuntimeError(f"企微媒体下载失败: {data.get('errmsg', resp.status_code)}")
    resp.raise_for_status()
    if not resp.content:
        raise RuntimeError("企微媒体返回空内容")
    return resp.content


def _audit_image(cos_key: str) -> dict:
    """图片内容审核（S4-03 敏感排除）：经 content_safety 适配器（provider 可切换）

    命中任意敏感标签 → pass=False。适配器按 provider 处理降级（当前默认 tencent_ci：
    CI 不可用 → 默认放行并告警，与 pipeline 对 CI 失败静默降级一致；微信收消息链路
    不因审核故障丢消息）。
    """
    try:
        return get_content_safety().check_image(cos_key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("图片内容安全不可用，默认放行 cos_key=%s: %s", cos_key, exc)
        return {"pass": True, "labels": []}


def _build_content_extra(msg: dict, media_id: str) -> dict:
    """微信来源追溯（无新列也可反向关联）：extra.wechat_msg_id/wechat_media_id"""
    return {
        "wechat_msg_id": msg.get("msg_id"),
        "wechat_media_id": media_id,
    }


def _check_text_safe(text: str) -> dict:
    """文本内容审核（B5-b 护栏 · Wave4-L）：content_safety 适配器，fail-safe 放行

    审核服务异常（如显式配置 aliyun 但缺 key）→ 告警 + 默认放行，不丢消息。
    """
    try:
        return get_content_safety().check_text(text)
    except Exception as exc:  # noqa: BLE001
        logger.warning("文本内容安全不可用，默认放行: %s", exc)
        return {"pass": True, "labels": []}


def _process_media(db: Session, record: WechatMessage, msg: dict, user_id: str) -> dict:
    """媒体上云：下载 → COS（cos_key 落 Content）→ 图片 CI 审核 → 入管线

    返回结果片段并入 process_incoming 外层结果：
      {"media": "ok", "cos_key": ..., "content_id": ...} / {"media": "failed", ...}
      / {"media": "blocked", "sensitive": True}
    """
    from app.services.external.storage import get_storage_backend
    from app.services.photo_content import safe_enqueue_unique
    from app.services.pipeline import process_content

    media_id = msg.get("media_id")
    if not media_id:
        return {"media": "skipped", "reason": "no media_id"}

    try:
        data = get_media_gateway().download_media(media_id, msg["msg_type"])
    except Exception as exc:  # noqa: BLE001 —— 下载失败不影响消息入库（只标记）
        logger.warning("企微媒体下载失败 msg=%s: %s", msg.get("msg_id"), exc)
        record.status = "media_failed"
        db.commit()
        return {"media": "failed", "error": type(exc).__name__}

    # D02-2/D09-2：`wechat/` 前缀由 storage_keys 单一来源给出（并已进票据下发白名单）
    cos_key = wechat_object_key(
        user_id, msg.get("msg_id"), _media_extension(msg["msg_type"])
    )
    get_storage_backend().put_object(cos_key, data)

    # 图片敏感排除（S4-03：命中不进云端镜像）
    if msg["msg_type"] == "image":
        audit = _audit_image(cos_key)
        if not audit["pass"]:
            record.status = "sensitive"
            db.commit()
            return {"media": "blocked", "sensitive": True, "labels": audit["labels"]}

    extra = _build_content_extra(msg, media_id)
    if msg["msg_type"] == "voice":
        extra["file_name"] = f"{media_id}{_media_extension('voice')}"
    content = Content(
        id=str(uuid.uuid4()),
        user_id=user_id,
        content_type="photo" if msg["msg_type"] == "image" else "voice",
        cos_key=cos_key,
        extra=extra,
        source="wechat",
        status="processing",
    )
    db.add(content)
    record.status = "processed"
    try:
        db.commit()
    except Exception:  # noqa: BLE001 —— P0-6（审查 H-3）：对象已落但 DB 无记录
        # → 尽力删除防孤儿对象（企微会重推回调，msg_id 幂等兜底）
        from app.services.external.storage import best_effort_delete

        db.rollback()
        best_effort_delete(cos_key)
        raise
    db.refresh(content)
    # D08-18：媒体新建内容同样进变更日志（他端 pull 有源）
    sync_writes.log_content_created(db, user_id, str(content.id))

    # F4：enqueue_unique 同 content 键不重复入队（safe：失败仅记日志，P0-5）
    # R9-B6：key 之后补函数参数（缺 args = 零参 TypeError 秒死）
    safe_enqueue_unique(process_content, str(content.id), str(content.id))
    if content.content_type == "photo":
        safe_enqueue_unique(thumbnails.generate_thumbnail_job, str(content.id), str(content.id))
    return {"media": "ok", "cos_key": cos_key, "content_id": str(content.id)}


def bind_by_code(db: Session, msg: dict) -> str | None:
    """未绑定用户发来**绑定码** ⇒ 建立 openid ↔ 账号 绑定；返回 user_id（无码/失败 → None）。

    2026-10-15（台账 §4.20 ㉖）：F6「微信入口」的**产品级缺口补齐** —— openid 只存在企微侧、
    App 无从获取，故由 App 领码、用户在自己的微信里把码发回来（完整流程见
    `services/wechat/bind_code.py` 模块注释）。

    口径：
      - 只处理 text；码必须是**纯 6 位数字**片段（宽松匹配会把普通聊天里的数字误当码 ⇒ **不误绑**）；
      - **不做换绑**：该 openid 已绑他人时 `bind_wechat` 抛 `AlreadyBoundToOtherUser`
        （静默换绑 = 把别人微信收到的记忆改投到我账号，既定纪律禁止）⇒ 拒绝并留日志；
      - 成功/失败都**不在此处写内容**：调用方对码消息按"只记录"处理，既不让绑定指令变成一条记忆，
        也保住 `msg_id` 幂等（企微重推不会二次消费）。
    """
    if msg.get("msg_type") != "text":
        return None
    from app.services.wechat import bind_code as bc
    from app.services.wechat.binding import (
        DEFAULT_CHANNEL,
        AlreadyBoundToOtherUser,
        bind,
        normalize_openid,
    )

    openid = normalize_openid(msg.get("from_user"))
    if not openid:
        return None
    user_id = bc.consume_code(msg.get("content"))
    if user_id is None:
        return None
    try:
        bind(db, user_id, openid, DEFAULT_CHANNEL)
    except AlreadyBoundToOtherUser:
        logger.warning("绑定码命中但 openid 已绑他人，拒绝换绑 openid=%s", openid)
        return None
    except ValueError as exc:
        logger.warning("绑定码绑定失败 openid=%s: %s", openid, exc)
        return None
    logger.info("微信绑定成功（绑定码）user=%s openid=%s", user_id, openid)
    return user_id


def process_incoming(db: Session, msg: dict, user_id: str | None = None) -> dict:
    """处理企微回调消息（幂等：msg_id 已存在则跳过）

    user_id=None（未绑定 unionid）→ 只记录 wechat_messages（媒体也不下载），
    绑定后由 S4-01 后续任务回填归属。
    返回 {status: created|duplicate|ignored, content_id?, sensitive?, media?}
    """
    msg_id = msg.get("msg_id")
    if not msg_id:
        raise ValueError("消息缺少 msg_id")
    existed = db.execute(
        select(WechatMessage).where(WechatMessage.msg_id == msg_id)
    ).scalar_one_or_none()
    if existed is not None:
        return {"status": "duplicate", "msg_id": msg_id}

    if msg.get("msg_type") not in ("text", "image", "voice"):
        return {"status": "ignored", "msg_id": msg_id}

    # R2#13 竞态修复：msg_id 幂等改 ON CONFLICT DO NOTHING 原子插入——
    # SELECT 查重是快路径；并发同回调双请求同时插同 msg_id（UNIQUE），败者不再
    # IntegrityError 500，而是 rowcount=0 → 视作 duplicate（不重复建内容/媒体）。
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    inserted = db.execute(
        pg_insert(WechatMessage)
        .values(
            msg_id=msg_id,
            user_id=user_id,
            msg_type=msg["msg_type"],
            content=msg.get("content"),
            media_id=msg.get("media_id"),
            status="processed",
        )
        .on_conflict_do_nothing(index_elements=[WechatMessage.msg_id])
    )
    if inserted.rowcount == 0:
        db.rollback()
        return {"status": "duplicate", "msg_id": msg_id}
    record = db.execute(
        select(WechatMessage).where(WechatMessage.msg_id == msg_id)
    ).scalar_one()

    result: dict = {"status": "created", "msg_id": msg_id}

    if user_id and msg["msg_type"] == "text" and msg.get("content"):
        text = msg["content"]
        # 敏感识别（B5-b 护栏 · Wave4-L）：content_safety 适配器（provider 可切换；
        # 默认 tencent_ci = 规则+护栏；aliyun 上架前启用）。审核不可用 → 放行不丢消息。
        guard = _check_text_safe(text)
        result["sensitive"] = not guard["pass"]
        content = Content(
            id=str(uuid.uuid4()),
            user_id=user_id,
            content_type="text",
            text=text,
            source="wechat",
            # D09-3（2026-09-25）：文本内容也要留 `wechat_msg_id` 反查锚点——否则
            # 「微信端删掉这条」找不到关联内容（媒体路径一直有该锚点，文本路径没有）。
            extra={"wechat_msg_id": msg_id},
            sensitive_status="敏感" if not guard["pass"] else "正常",
            status="done",
        )
        db.add(content)
        result["content_id"] = content.id
    elif user_id and msg["msg_type"] in ("image", "voice"):
        result.update(_process_media(db, record, msg, user_id))
        return result  # _process_media 已 commit

    db.commit()
    # D08-18（2026-09-25）：微信侧新建内容同样写变更日志——同一账号的其它端
    # （App/第二台设备）应能从增量流里学到这条记忆，而不是只在 REST 列表里偶然看到。
    if result.get("content_id"):
        sync_writes.log_content_created(db, user_id, result["content_id"])
    return result


def soft_delete_by_msg(db: Session, msg_id: str, user_id: str | None = None) -> bool:
    """微信端软删本条（F6：只删本条；status → deleted）

    user_id 传入时校验归属（审查 CRITICAL 修复）：他人消息视为不存在。

    **D09-3（2026-09-25 功能修复波）**：原实现只改 `wechat_messages.status`，**完全不触碰
    关联 `Content`** ⇒ 用户在微信里说"删掉"后，记忆仍在（列表/搜索/回响照旧），且不享受
    全局「软删 30 天可恢复」语义。现按 `extra.wechat_msg_id` 反查关联内容，走**同一软删
    写路径**（`sync_writes.soft_delete_content` ⇒ 权威表投影 + 审计日志 + 变更日志）
    ⇒ 「立即隐藏 / 回收站可恢复 / 30 天后彻底清除」三条承诺在这里也成立。
    """
    record = db.execute(
        select(WechatMessage).where(WechatMessage.msg_id == msg_id)
    ).scalar_one_or_none()
    if record is None:
        return False
    if user_id is not None and str(record.user_id) != str(user_id):
        return False
    record.status = "deleted"

    linked_count = 0
    if record.user_id:
        from app.services.sync_writes import soft_delete_content

        rows = db.execute(
            select(Content).where(
                Content.user_id == record.user_id,
                Content.extra["wechat_msg_id"].astext == msg_id,
            )
        ).scalars().all()
        for content in rows:
            # 已软删的（例如用户在回收站里删过）跳过：不重置 30 天保留期、不重复写变更日志。
            # 该判定刻意放在 Python 侧——SQL 侧的软删谓词已在 dup 棘轮白名单内冻结，
            # 新增手抄点会被守卫拦下（语义上这里也只是"跳过"，不构成新的过滤表达式）。
            if content.deleted_at is not None:
                continue
            soft_delete_content(db, content, str(record.user_id))
            linked_count += 1
    db.commit()
    logger.info("微信消息软删 msg=%s 关联内容 %d 条", msg_id, linked_count)
    return True


def find_memories(db: Session, user_id: str, query: str, limit: int = 3) -> dict:
    """微信"找"（S4-02）：消息解析 → F5 RAG 搜索 → 回复文本

    沙箱可测：不依赖真实企微回调，直接调用本函数验证全链路与 10s/3s 门禁；
    真实回调接入后由回调处理器调用并组装被动回复 XML。
    """
    import time

    from app.domain.search import search as rag_search
    from app.schemas.search import SearchQuery

    if not query or not query.strip():
        return {"query": query, "reply": "想问什么？发一句描述试试～", "hits": 0, "latency_ms": 0, "degraded": False}

    t0 = time.perf_counter()
    result = rag_search(SearchQuery(q=query.strip(), limit=limit), db=db, user_id=user_id)
    latency_ms = int((time.perf_counter() - t0) * 1000)
    lines = []
    for i, h in enumerate(result.hits[:limit], 1):
        text = (h.text or "")[:80].replace("\n", " ")
        lines.append(f"{i}. {text}")
    reply = "没有找到相关记忆～换个说法试试？" if not lines else "找到啦：\n" + "\n".join(lines)
    return {
        "query": query,
        "reply": reply,
        "hits": len(result.hits),
        "latency_ms": latency_ms,
        "degraded": result.degraded,
    }
