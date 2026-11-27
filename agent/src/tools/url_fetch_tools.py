"""
忆光 - 链接内容提取与知识管理工具
提供链接内容提取、删除收藏、导出收藏等功能
"""

import json
import logging
import os
from typing import Any

from langchain.tools import tool

from clients.backend_client import (
    BackendContractError,
    BackendUnavailable,
    get_backend_client,
)
from storage.database.supabase_client import get_supabase_client
from tools.file_tools import build_collection_markdown
from yishu.context import new_context, request_context
from yishu.db_errors import APIError

logger = logging.getLogger(__name__)


def _get_client():
    """获取Supabase客户端"""
    return get_supabase_client()


def _local_collections() -> list[dict[str, Any]]:
    """B3/B4 收藏读本地化：knowledge_collections 已在本仓 ORM 映射、
    无 consent 闸 —— 直接读本地 Postgres（不绕 backend HTTP）。"""
    response = (
        _get_client()
        .table("knowledge_collections")
        .select("*")
        .eq("user_id", _get_user_id())
        .order("created_at", desc=True)
        .limit(500)
        .execute()
    )
    return list(response.data) if response.data else []


def _export_unavailable_reason() -> str:
    """导出功能是否可用；**空串表示可用**，否则返回不可用原因（2026-10-05 新增）。

    ## 为什么必须在入口预检

    `export_knowledge_collections` 依赖 Coze 平台的两样东西：
      · 私有包 `coze_coding_dev_sdk`（提供 `S3SyncStorage`）
      · 环境变量 `COZE_BUCKET_ENDPOINT_URL` / `COZE_BUCKET_NAME`

    去 Coze 改造后这两样在本项目**都不存在** ⇒ 这个工具**必然失败**。
    而它同时满足两个"会被调用"的条件：
      · 挂在 `build_agent` 的工具列表里；
      · 被 system prompt 明确宣传（"用户需要导出收藏时使用"）。
    于是用户一说"导出我的收藏"，LLM 就会调它、拿到一个含内部模块路径的报错、
    然后**可能反复重试** —— 这正是 save_memory 曾经单轮 32~66s 的同一根因族：
    **一个静默/必然失败的工具挂在列表里 = 延迟炸弹**。

    预检把"必然失败"提前成"立刻给出可读结论"，不让用户干等一整轮 agent 循环。
    预检成本是一次 import 尝试 + 两次字典查，可忽略。

    ## 判定顺序

    先查依赖再查配置：缺依赖时即便配了凭据也用不了（配置是必要条件而非充分条件），
    报"缺依赖"对运维更有指向性。
    """
    try:
        import coze_coding_dev_sdk.s3  # noqa: F401 —— 仅探测可用性
    except ImportError:
        # ⚠️ 2026-10-06：**不要把内部包名写进 reason**。reason 会拼进返回体，
        # 返回体会作为 ToolMessage 进 LLM 上下文——把私有包名喂给模型
        # 毫无价值且属于内部信息外泄。给运维看的细节走日志（见调用点 log_event）。
        return "导出所需的存储依赖未安装"
    if not os.getenv("COZE_BUCKET_ENDPOINT_URL") or not os.getenv("COZE_BUCKET_NAME"):
        return "未配置对象存储（COZE_BUCKET_ENDPOINT_URL / COZE_BUCKET_NAME）"
    return ""


def _get_user_id() -> str:
    """从请求上下文取当前 user_id（**fail-closed**，2026-10-04）。

    与 `tools/memory_tools._get_user_id` **必须同口径**：原实现同样回落到
    `os.getenv("COZE_USER_ID", "default")` 这个全局共享身份，一旦上下文缺失，
    `delete_knowledge_collection` / `export_knowledge_collections` /
    `link_memory_to_collection` 会作用在**所有人的**收藏上（跨用户串档），
    而且不报错。两个文件必须一起改，否则修一边等于没修。
    """
    ctx = request_context.get()
    if ctx and ctx.user_id:
        return ctx.user_id
    from yishu.observability import log_audit

    log_audit("user_id_missing_reject", tool="url_fetch_tools")
    raise PermissionError("缺少 user_id，拒绝执行收藏操作（防止跨用户串档）")


def _init_fetch_client():
    """初始化链接内容提取客户端。

    去 Coze（2026-09-23 · AG4）：原 `coze_coding_dev_sdk.fetch.FetchClient`（平台代理抓取）
    换为本地适配器 `yishu/fetch.py`（httpx + bs4，**结果契约照上游逐字段对齐**，
    另加 SSRF 防护与体积/超时上限）。`ctx` 参数保留以兼容调用点。
    """
    from yishu.fetch import FetchClient

    ctx = request_context.get() or new_context(method="fetch_url_content")
    return FetchClient(ctx=ctx)


@tool
def fetch_url_content(url: str) -> str:
    """抓一个网页的正文（只取，不保存）。
    Args:
        url: 必填。

    Returns:
        success=true 时含 title、text_content、images、links。
        success=false 时只有 message（没有 status 字段），常见原因是拒内网地址、
        超时 20 秒、正文超 2MB、页面抓不到。失败就照实说抓不到，
        不要凭标题或 URL 猜内容。

    正文可能很长：要保存就先截断，再交给 save_knowledge_collection。
    """
    try:
        client = _init_fetch_client()
        response = client.fetch(url=url)

        if response.status_code != 0:
            return json.dumps(
                {"success": False, "message": f"链接提取失败: {response.status_message}", "url": url},
                ensure_ascii=False,
            )

        # 提取文本内容
        text_parts: list[str] = []
        images: list[dict[str, Any]] = []
        links: list[str] = []

        for item in response.content:
            if item.type == "text":
                text_parts.append(item.text)
            elif item.type == "image":
                images.append(
                    {
                        "image_url": item.image.image_url,
                        "display_url": item.image.display_url,
                        "width": item.image.width,
                        "height": item.image.height,
                    }
                )
            elif item.type == "link":
                links.append(item.url)

        full_text = "\n".join(text_parts)

        return json.dumps(
            {
                "success": True,
                "url": response.url or url,
                "title": response.title,
                "publish_time": getattr(response, "publish_time", None),
                "filetype": getattr(response, "filetype", None),
                "text_content": full_text,
                "text_length": len(full_text),
                "images": images,
                "images_count": len(images),
                "links": links,
            },
            ensure_ascii=False,
        )

    except Exception as e:
        logger.error(f"链接内容提取失败: {e}")
        # 2026-10-14（台账 §7.21 · 批次 8 审计）：**回给模型的 message 不带异常原文**。
        # 原样带 `str(e)` 会把底层库/路径细节（乃至配置片段）送进模型上下文；同仓已按
        # `type(exc).__name__` 加固（agents/agent.py:103-112、本文件 :317-323、
        # storage/local_client.py:429-462），此处是漏网的一处 ⇒ 只回异常类型名，
        # 细节保留在服务端日志（上面那行 logger.error 已带全量）。
        return json.dumps(
            {"success": False, "message": f"链接内容提取失败（{type(e).__name__}）", "url": url}, ensure_ascii=False
        )


@tool
def delete_knowledge_collection(collection_id: int) -> str:
    """永久删除一条收藏（硬删，不可恢复，只删本人的）。
    Args:
        collection_id: 必填整数，只能来自 search_knowledge_collections。

    删之前先跟用户确认是哪一条。

    Returns:
        JSON，含 success 与 message。
    """
    # B5 是写：永久删必须经 backend 授权闸（agent 直连 DELETE 会绕过归属校验）。
    try:
        response = get_backend_client().delete_collection(collection_id=int(collection_id))
        data = response.data if isinstance(response.data, dict) else {}
        if data.get("deleted"):
            return json.dumps(
                {"success": True, "message": f"收藏 {collection_id} 已删除"}, ensure_ascii=False
            )
        return json.dumps(
            {"success": False, "message": f"未找到ID为 {collection_id} 的收藏"}, ensure_ascii=False
        )
    except (BackendUnavailable, BackendContractError):
        logger.warning("收藏删除端点不可用", exc_info=True)
        return json.dumps(
            {"success": False, "message": "收藏服务暂不可用，请如实告知用户稍后再试"},
            ensure_ascii=False,
        )
    except APIError as e:
        logger.error(f"删除知识收藏失败: {e.message}")
        raise Exception(f"删除知识收藏失败: {e.message}") from e


@tool
def export_knowledge_collections() -> str:
    """
    将用户的所有知识收藏导出为 Markdown 文件，并上传到对象存储。

    当用户要求导出、备份收藏内容时使用此工具。
    生成的文件会返回一个可下载的链接。

    Returns:
        导出结果的JSON字符串，包含下载链接
    """
    # C2（2026-11-27）：不再复活 Coze —— 本地收藏库读行 → Markdown →
    # backend 服务间端点签 15min URL（对象存储与票据都留在 backend）。
    try:
        rows = _local_collections()
        if not rows:
            return json.dumps(
                {"success": False, "url": None, "message": "当前没有可导出的收藏内容"},
                ensure_ascii=False,
            )
        markdown = build_collection_markdown(rows)
        response = get_backend_client().export_markdown(markdown=markdown, title="我的收藏")
        data = response.data if isinstance(response.data, dict) else {}
        url = str(data.get("url") or "")
        if not url:
            return json.dumps(
                {"success": False, "url": None, "message": "导出签名失败，请稍后重试"},
                ensure_ascii=False,
            )
        return json.dumps(
            {
                "success": True,
                "url": url,
                "expires_in": int(data.get("expires_in") or 900),
                "total_collections": len(rows),
                "message": f"已导出 {len(rows)} 条收藏，下载链接有效期 15 分钟",
            },
            ensure_ascii=False,
        )
    except (BackendUnavailable, BackendContractError):
        logger.warning("导出签名不可用", exc_info=True)
        return json.dumps(
            {"success": False, "url": None, "message": "收藏导出服务暂不可用，请如实告知用户稍后再试，不要重试本工具"},
            ensure_ascii=False,
        )
    except Exception as exc:  # noqa: BLE001 —— 内部细节只进日志，不进 LLM 上下文
        logger.error("导出知识收藏失败: %s", exc)
        return json.dumps(
            {"success": False, "url": None, "message": "收藏导出暂不可用，请如实告知用户稍后再试，不要重试本工具"},
            ensure_ascii=False,
        )


@tool
def link_memory_to_collection(collection_id: int, memory_id: str) -> str:
    """把一条收藏和一条记忆关联起来，日后搜到一条能带出另一条。

    Args:
        collection_id: 收藏编号（整数，只能来自 search_knowledge_collections）。
        memory_id: 记忆编号，**现行格式是 m_ 加 12 位小写十六进制字符串**，
            不是旧版整数编号。格式错会明确报错，不要换一个编号重试。

    Returns:
        JSON，success=true 表示关联成功（重复关联幂等，不会产生重复行）。
    """
    import re

    # fullmatch 而非 `^...$`：后者会接受尾随换行（m_abcdef123456\n）。
    if not re.fullmatch(r"m_[0-9a-f]{12}", str(memory_id)):
        return json.dumps(
            {
                "success": False,
                "message": "memory_id 必须是 m_ 加 12 位小写十六进制字符串（如 m_abcdef123456）；旧的整数编号已不可用",
            },
            ensure_ascii=False,
        )
    try:
        response = get_backend_client().link_collection_memory(
            collection_id=int(collection_id), memory_id=str(memory_id)
        )
        data = response.data if isinstance(response.data, dict) else {}
        if not data.get("linked"):
            return json.dumps(
                {"success": False, "message": "关联失败，请稍后重试"}, ensure_ascii=False
            )
        return json.dumps(
            {
                "success": True,
                "collection_id": data.get("collection_id", collection_id),
                "memory_id": data.get("memory_id", memory_id),
                "message": f"收藏 {collection_id} 已关联记忆 {memory_id}",
            },
            ensure_ascii=False,
        )
    except (BackendUnavailable, BackendContractError):
        logger.warning("关联写端点不可用", exc_info=True)
        return json.dumps(
            {"success": False, "message": "关联服务暂不可用，请稍后重试"}, ensure_ascii=False
        )
    except Exception as exc:  # noqa: BLE001 —— 内部细节只进日志
        logger.error("关联记忆失败: %s", exc)
        return json.dumps(
            {"success": False, "message": "关联失败，请稍后重试"}, ensure_ascii=False
        )
