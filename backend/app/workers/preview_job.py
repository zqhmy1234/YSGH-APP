"""D1 承诺稿 §314 预览派生 worker（2026-11-28）。

两种运行形态，同一个文件：
  1. 被入队调用：`enqueue_preview()` 把 `preview_worker(content_id)` 投到**独立
     `preview` 队列**，由本文件的常驻进程消费；
  2. 常驻进程：`python -m app.workers.preview_job`（RQ Worker 监听 preview 队列，
     `with_scheduler=True` 让 Retry 重投可被调度）。容器部署按此入口启动。

分工：
  * `enqueue_preview()` —— best-effort 入队；**永不抛异常**，失败只记日志，
    上传成功语义不受影响；两条触发路径（上传后 + 卡片懒兜底）共用
    `enqueue_unique` 的确定性 job_id + SETNX，不会重复转。
  * `preview_worker()` —— 读原件 → 调 `services.preview_derive` → 把派生 key
    写回 `contents.extra.preview_key`，供文件卡片签预览票。
  * 转换失败 **不写任何 extra 标记**（不缓存失败态），卡片自然降级仅下载；
    下次触发可重试。

缓存键与票据
------------
派生产物规范键 `previews/<sha16>/<kind>` 已纳入 `storage_keys.SERVER_NAMESPACES`；
`media_url.key_belongs_to_user()` 对 `previews/` 显式放行（内容寻址键不含 uid
段，归属由票据 HMAC 绑定的 uid 保证）。因此**不做双写别名**，规范键直接签票。

临时文件
--------
LibreOffice/ffmpeg 的输入、输出、profile 全部在 `tempfile` 目录（容器 /tmp
tmpfs 512m）内，finally 里清理，不落宿主盘。
"""
from __future__ import annotations

import hashlib
import logging
from typing import Any

from sqlalchemy import update

from app.core.config import settings
from app.db.models import Content
from app.db.session import SessionLocal
from app.services.external.storage import get_storage_backend
from app.services.preview_derive import derive_preview, is_preview_object_key

logger = logging.getLogger("yishu.preview.job")

QUEUE_PREVIEW = "preview"   # 独立低优队列；preview 容器只消费它，不抢 high/low


def enqueue_preview(content_id: str) -> bool:
    """入队预转（去重）；无论 Redis/RQ 怎样都不抛异常。

    Returns:
        True = 已入队 / 已有在途 job；False = 开关关闭 / 入队失败。
    """
    if not getattr(settings, "preview_enabled", True) or not content_id:
        return False
    try:
        from app.core.queue import enqueue_unique

        enqueue_unique(
            preview_worker,
            str(content_id),                 # 幂等 key：同 content 同 job_id
            str(content_id),
            queue_name=QUEUE_PREVIEW,
            job_timeout=int(getattr(settings, "preview_job_timeout_s", 180)),
        )
        return True
    except Exception as exc:  # noqa: BLE001 —— 入队失败只记日志，不否定主流程
        logger.warning("预览 job 入队失败 content=%s: %s", content_id, exc)
        return False


def _content_digest(cos_key: str, backend) -> str:
    """以原件内容算 sha256（§314 缓存键口径）；读不到时按键派生稳定摘要。"""
    try:
        return hashlib.sha256(backend.get_object(cos_key)).hexdigest()
    except Exception:  # noqa: BLE001 —— 原件暂时不可读，交给 derive 层处理
        return hashlib.sha256(cos_key.encode("utf-8")).hexdigest()


def preview_worker(content_id: str) -> dict[str, Any]:
    """转换一个 content 的预览；成功写 extra.preview_key，失败静默降级。"""
    summary: dict[str, Any] = {"content_id": str(content_id), "status": "skipped"}
    db = SessionLocal()
    try:
        row = db.get(Content, str(content_id))
        if row is None or row.deleted_at is not None or not row.cos_key:
            summary["reason"] = "content 不存在、已删除或无原件"
            return summary

        backend = get_storage_backend()
        digest = _content_digest(row.cos_key, backend)
        result = derive_preview(
            source_key=row.cos_key,
            kind=str(row.file_kind or row.content_type or ""),
            file_name=str(row.file_name or ""),
            sha256_hex=digest,
            backend=backend,
        )
        summary.update(
            {"status": "ok", "engine": result.engine, "cached": result.cached}
        )

        if not is_preview_object_key(result.preview_key):
            # 图片/音频/PDF 本体：预览票指原件（原生可看），不写 preview_key。
            # 但 PDF 可能附带首页缩略图派生件，要记进 extra 供卡片/列表用。
            if result.artifacts:
                extra = dict(getattr(row, "extra", None) or {})
                extra["preview_artifacts"] = dict(result.artifacts)
                db.execute(
                    update(Content)
                    .where(Content.id == row.id)
                    .values(extra=extra, updated_at=Content.updated_at)
                )
                db.commit()
                summary["artifacts"] = dict(result.artifacts)
            summary["status"] = "native"
            return summary

        extra = dict(getattr(row, "extra", None) or {})
        extra["preview_key"] = result.preview_key
        extra["preview_artifacts"] = dict(result.artifacts)
        # 显式保留 updated_at：不重置 requeue_job 的 processing 超龄计时器
        db.execute(
            update(Content)
            .where(Content.id == row.id)
            .values(extra=extra, updated_at=Content.updated_at)
        )
        db.commit()
        summary["preview_key"] = result.preview_key
        logger.info(
            "预览派生完成 content=%s engine=%s cached=%s key=%s",
            content_id, result.engine, result.cached, result.preview_key,
        )
        return summary
    except Exception as exc:  # noqa: BLE001 —— 引擎不可用/转换/存储故障统一降级
        # 失败不写 extra —— 不缓存失败态；卡片保持 download_only，下次可重试。
        db.rollback()
        summary.update({"status": "unavailable", "reason": f"{type(exc).__name__}: {exc}"[:300]})
        logger.warning("预览派生降级 content=%s: %s", content_id, summary["reason"])
        return summary
    finally:
        db.close()


def _get_worker_class():
    """复用 `app.workers.worker.get_worker_class()`，不再本地抄一份平台判断。

    2026-11-29：此处原先自己判 platform.system()（只认 Windows），macOS 会落到
    fork 版 Worker ⇒ 与 process_content 完全同类的 SIGABRT（RQ 每 job fork，
    macOS 自 High Sierra 起 fork 后碰系统框架即崩）。统一到单一实现，
    并支持 `YISHU_WORKER_CLASS` 覆盖（simple/spawn/fork/auto）。
    """
    from app.workers.worker import get_worker_class

    return get_worker_class()


def main() -> None:
    """常驻入口：只消费 preview 队列；scheduler 保证 Retry 任务能重投。"""
    from app.core.queue import get_queue, redis

    worker = _get_worker_class()(
        [get_queue(QUEUE_PREVIEW)],
        connection=redis,
    )
    logger.info("preview RQ worker 启动，监听队列: %s", QUEUE_PREVIEW)
    worker.work(with_scheduler=True)


if __name__ == "__main__":
    main()
