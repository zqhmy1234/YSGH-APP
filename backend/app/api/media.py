"""媒体票据下发端点（Valet Key · 2026-08-31 新增）

## 它解决什么

`GET /api/v1/thumbnails/{content_id}` 只认 Authorization Bearer，但 uni-app x 的
`<image :src>` **发不出自定义 header** —— 移动端历史照片因此永远显示不出来。
本端点提供一条「URL 自证」通路：票据（exp + uid + sig）在 query 里，
`<image :src="BASE + url">` 可以直接加载，无需任何 header。

## 安全模型

| 层 | 机制 |
| --- | --- |
| 签发 | HMAC-SHA256(secret, key\\nexp\\nuid)，只有服务端能造 |
| 时效 | 缩略图 24h / 原图 15m（config.media_*_ttl） |
| 归属 | key 用户段必须匹配票据 uid（media_url.key_belongs_to_user） |
| 前缀 | 只允许 `services/storage_keys.py::MEDIA_NAMESPACES` 内的键（photos/ voice/ thumbnails/ wechat/ files/） |
| 路径 | 拒绝 `..` / 绝对路径 / 反斜杠（storage._safe_path，防目录遍历） |

⚠️ **本端点刻意不挂 `get_current_user`** —— 票据即凭证，这是 Valet Key 的定义。
（若要求 Bearer，则 `<image>` 依然加载不了，本端点就失去存在意义。）

## 与 /thumbnails 的分工

- `/thumbnails/{content_id}`：Bearer + 懒生成兜底，Windows 端/其它已接入方继续用
- `/media/{key}`：票据直连，移动端 `<image>` 用；不做懒生成（缩略图应在入库时生成）

将来切 COS 生产后端后，`get_download_url` 直接返回 COS 原生 presigned URL，
**不再经过本端点**（客户端零改动）——本端点仅服务 fs/minio/fake 后端。
"""
import logging
import re

from fastapi import Depends, Request
from fastapi.responses import Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api import make_router
from app.api.deps import get_current_user, uuid4_str
from app.core.errors import ERR_MEDIA_001, ERR_MEDIA_002, ERR_MEDIA_003, ApiError
from app.db.models import Content, User
from app.db.session import get_db
from app.services.external.media_url import content_type_for, verify_media
from app.services.external.storage import StorageError, get_storage_backend
from app.services.storage_keys import is_media_key_allowed

# HTTP 字节范围（§D1:313 承诺：PDF 可分片加载，浏览器 PDF.js 要 206 + Content-Range）
_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")

logger = logging.getLogger("yishu.media")

router = make_router(prefix="/api/v1/media", tags=["media"])


@router.get("/audio/{content_id}")
def get_content_audio(
    content_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """按 content_id 下发语音字节（Bearer 鉴权 · W0-1 2026-09-02 新增）

    契约（F5 组拍板「本组补端点」，供客户端 uni.downloadFile 带 header 就地播放）：
    - Bearer + content_id 定位（区别于上方票据直连的 /{key:path}）——token 只能走
      header（api.uts:57），<audio>/<image> 带不上，故语音播放必须走本端点
    - 归属校验：他人内容/不存在 → 404 MEDIA_003（与 thumbnails 同口径，防 IDOR）
    - 非语音内容或 cos_key 缺失 → 404 MEDIA_003
    - Content-Type 按存储键扩展名（wav/m4a/aac 已在 media_url._CONTENT_TYPES）；
      未知扩展名回落 application/octet-stream（不用 image/jpeg 兜底——那是图片表的语义）
    - Cache-Control: private, max-age=86400（语音入库后字节不变，可私有缓存）
    - 整文件直出（语音条 ≤60s，体积小）；真流式/Range 待 COS 后端切换时一并做

    ⚠️ 路由声明顺序：必须位于 /{key:path} 兜底路由**之前**，否则被兜底捕获后
    因前缀白名单外的「audio/」键 401。
    """
    cid = uuid4_str(content_id)
    # P2-4（2026-09-10 深扫）：与 contents.py waveform/favorite/PATCH 同族
    # _load_alive_content 口径对齐——补 deleted_at.is_(None)，软删（回收站）期间
    # 音频不下发（恢复后 deleted_at 清空即复原）。原实现漏过滤：本人软删内容仍
    # 可被取回音频，与全项目「deleted_at 内容对外不可达」一致性契约相悖
    content = db.scalar(
        select(Content).where(Content.id == cid, Content.deleted_at.is_(None))
    )
    if (
        content is None
        or content.user_id != user.id
        or content.content_type != "voice"
        or not content.cos_key
    ):
        # 不区分「不存在/非本人/非语音」——统一 404，避免向调用方泄漏内容归属信息
        raise ApiError(ERR_MEDIA_003, "音频不可用", http=404)

    key = content.cos_key
    backend = get_storage_backend()
    try:
        data = backend.get_object(key)
    except (KeyError, ValueError) as exc:
        logger.info("音频对象不可用 key=%s err=%s", key, exc)
        raise ApiError(ERR_MEDIA_003, "音频不可用", http=404) from exc
    except StorageError as exc:
        logger.warning("音频读取失败（存储故障）key=%s code=%s", key, exc.code)
        raise ApiError(ERR_MEDIA_003, "音频不可用", http=404) from exc

    ctype = content_type_for(key)
    if not ctype.startswith("audio/"):
        ctype = "application/octet-stream"
    return Response(
        content=data,
        media_type=ctype,
        headers={
            "Cache-Control": "private, max-age=86400",
            "Accept-Ranges": "none",
        },
    )


def _parse_byte_range(header: str | None, size: int) -> tuple[int, int] | None:
    """解析 `bytes=start-end`；无效/越界返回 None（走完整 200）。

    - `bytes=100-`   → 100 到末尾
    - `bytes=-500`   → 末尾 500 字节
    - `bytes=0-99`   → 前 100 字节
    多段范围（`bytes=0-9,20-29`）不支持，返回 None 让浏览器回退整段。
    """
    if not header or size <= 0:
        return None
    match = _RANGE_RE.match(header.strip())
    if not match:
        return None
    raw_start, raw_end = match.groups()
    if not raw_start and not raw_end:
        return None
    try:
        if raw_start:
            start = int(raw_start)
            end = int(raw_end) if raw_end else size - 1
        else:  # 后缀范围
            suffix = int(raw_end)
            if suffix <= 0:
                return None
            start = max(0, size - suffix)
            end = size - 1
    except ValueError:
        return None
    start = min(start, size - 1)
    end = min(end, size - 1)
    if start > end:
        return None
    return start, end


@router.get("/{key:path}")
def get_media(
    key: str,
    request: Request,
    exp: int | None = None,
    uid: str | None = None,
    sig: str | None = None,
):
    """按票据下发媒体字节（无 Bearer；票据自证）

    失败一律 401 MEDIA_001（不区分"过期"还是"签名错"——避免给攻击者反馈
    有效的 key + 过期时间组合，属 standard practice）。仅当票据有效但对象缺失时 404。
    """
    # 前缀白名单：即便签名有效，也不允许下发白名单外的键（防越权读其它命名空间）
    # D02-2/D09-2（2026-09-25）：白名单与其余 4 处收敛到 storage_keys 单一来源，
    # 并补上 `wechat/` 命名空间（此前微信原件恒 401）。
    if not is_media_key_allowed(key):
        raise ApiError(ERR_MEDIA_001, "媒体票据无效或已过期", http=401)

    ok, reason = verify_media(key, exp or 0, uid or "", sig or "")
    if not ok:
        # P2-6（2026-09-10 深扫）：降级 debug 且只留 reason——票据失败属高频可预期
        # 事件（过期/篡改），info 级刷屏；key/uid 虽非机密但不进日志更稳
        logger.debug("媒体票据校验失败 reason=%s", reason)
        raise ApiError(ERR_MEDIA_001, "媒体票据无效或已过期", http=401)

    backend = get_storage_backend()
    try:
        data = backend.get_object(key)
    except (KeyError, ValueError) as exc:
        # ValueError = 非法键（目录遍历尝试）；对外统一 404，不回显原因
        logger.info("媒体对象不可用 key=%s err=%s", key, exc)
        raise ApiError(ERR_MEDIA_002, "媒体对象不存在", http=404) from exc
    except StorageError as exc:
        logger.warning("媒体读取失败（存储故障）key=%s code=%s", key, exc.code)
        raise ApiError(ERR_MEDIA_002, "媒体对象不存在", http=404) from exc

    # private：URL 含票据，不应进共享缓存/CDN；max-age 取票据剩余秒数
    remaining = max((exp or 0) - _now(), 0)
    ctype = content_type_for(key)
    headers = {
        "Cache-Control": f"private, max-age={remaining}",
        "Accept-Ranges": "bytes",
    }
    # §D1:313 PDF 可分片加载：浏览器 PDF.js 发 Range 头，返回 206 切片而非整段。
    # 全类型统一支持（图片/音视频也受益），不支持的多段 Range 自动回退 200。
    byte_range = _parse_byte_range(request.headers.get("range"), len(data))
    if byte_range is not None:
        start, end = byte_range
        headers["Content-Range"] = f"bytes {start}-{end}/{len(data)}"
        headers["Content-Length"] = str(end - start + 1)
        return Response(
            content=data[start : end + 1],
            status_code=206,
            media_type=ctype,
            headers=headers,
        )
    return Response(content=data, media_type=ctype, headers=headers)


def _now() -> int:
    import time

    return int(time.time())
