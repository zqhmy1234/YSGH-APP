"""
忆光 - 链接内容提取与知识管理工具
提供链接内容提取、删除收藏、导出收藏等功能
"""

import json
import logging
from typing import Any

from langchain.tools import tool

from clients.backend_client import (
    BackendContractError,
    BackendRejected,
    BackendUnavailable,
    get_backend_client,
)
from yishu.context import new_context, request_context
from yishu.db_errors import APIError

logger = logging.getLogger(__name__)


def _get_user_id() -> str:
    """从请求上下文取当前 user_id（**fail-closed**，2026-10-04）。

    与 `tools/memory_tools._get_user_id` **必须同口径**：原实现同样回落到
    `COZE_USER_ID` 这个全局共享身份，一旦上下文缺失，
    `delete_knowledge_collection` / `link_memory_to_collection` 会作用在
    **所有人的**收藏上（跨用户串档），而且不报错。两个文件必须一起改，
    否则修一边等于没修。

    2026-11-28：C2 导出已改由 backend 从服务间身份取 user，本函数不再参与
    导出链；保留仅供本文件其余写工具沿用同一 fail-closed 口径。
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
def fetch_url_content(url: str, preview_only: bool = False) -> str:
    """抓一个网页的正文（只取，不保存）。
    Args:
        url: 必填。
        preview_only: 为收藏抓取时传 true。模型收到预览和 source_call_id，保存时引用该编号。

    Returns:
        success=true 时含 title、text_content、images、links。
        success=false 时只有 message（没有 status 字段），常见原因是拒内网地址、
        超时 20 秒、正文超 2MB、页面抓不到。失败就照实说抓不到，
        不要凭标题或 URL 猜内容。

    收藏网页时用 preview_only=true，再把 source_call_id 交给 save_knowledge_collection，
    由工具读取同一份完整正文。后端上限 200,000 字符，超限明确拒绝。
    只有回复里引用时才限短句，见 sp【总闸】版权细则。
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
                **({"preview_only": True} if preview_only else {}),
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

    和 `delete_memory` 相反：那边是软删、能找回。所以对收藏**不要使用**「以后还能找回」
    「30 天内」这类词；依据返回值里的 `undoable=false` 说话。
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
            # D-018：收藏是硬删。和记忆删除回同一组字段，模型不用记两套口径。
            return json.dumps(
                {
                    "success": True,
                    "status": "ok",
                    "undoable": bool(data.get("undoable", False)),
                    "restore_days": data.get("restore_days", 0),
                    "restore_until": data.get("restore_until"),
                    "message": f"收藏 {collection_id} 已永久删除，找不回来",
                },
                ensure_ascii=False,
            )
        return json.dumps({"success": False, "message": f"未找到ID为 {collection_id} 的收藏"}, ensure_ascii=False)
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
    将用户的所有知识收藏导出为 Markdown 文件，并返回 15 分钟有效的下载链接。

    当用户要求导出、备份收藏内容时使用此工具。收藏正文由 backend 按服务间
    身份重查拼装并签名，agent 不读取收藏正文、不持有对象存储凭据。

    Returns:
        JSON。三态按态说话：空收藏给"没有可导出内容"；backend 故障给
        "暂不可用、不要重试"；成功才给 url。任何失败态都不编造链接。
    """
    # C2（2026-11-28 新契约）：只发 scope/collection_ids，backend 自己查库拼
    # Markdown 并签 URL。agent 侧不再读本地库、不再拼 Markdown。
    try:
        response = get_backend_client().export_markdown(scope="all", collection_ids=[])
        data = response.data if isinstance(response.data, dict) else {}
        # 空收藏由 backend 明确告知才说空；不靠"url 为空"猜（那是失败态）。
        if data.get("status") == "empty" or data.get("empty") is True:
            return json.dumps(
                {"success": False, "url": None, "message": "当前没有可导出的收藏内容"},
                ensure_ascii=False,
            )
        url = str(data.get("url") or "")
        if not url:
            return json.dumps(
                {
                    "success": False,
                    "url": None,
                    "message": "导出签名失败，请如实告知用户稍后再试，不要重试本工具",
                },
                ensure_ascii=False,
            )
        # 条数只透传 backend 给的，不自己编；backend 未给就用中性措辞。
        total = data.get("total_collections") or data.get("total")
        if isinstance(total, int) and total > 0:
            message = f"已导出 {total} 条收藏，下载链接有效期 15 分钟"
        else:
            message = "已导出收藏，下载链接有效期 15 分钟"
        result: dict[str, Any] = {
            "success": True,
            "url": url,
            "expires_in": int(data.get("expires_in") or 900),
            "message": message,
        }
        if isinstance(total, int) and total > 0:
            result["total_collections"] = total
        return json.dumps(result, ensure_ascii=False)
    except BackendContractError as exc:
        # C2 契约：backend 空收藏以 422 + details.status=empty 回报（不带 data 信封）。
        # 这是一态明确的"没有可导出内容"，不是服务故障。
        if str((exc.details or {}).get("status") or "") == "empty":
            return json.dumps(
                {"success": False, "url": None, "message": "当前没有可导出的收藏内容"},
                ensure_ascii=False,
            )
        logger.warning("导出请求契约错误", exc_info=True)
        return json.dumps(
            {"success": False, "url": None, "message": "收藏导出服务暂不可用，请如实告知用户稍后再试，不要重试本工具"},
            ensure_ascii=False,
        )
    except BackendUnavailable:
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
            return json.dumps({"success": False, "message": "关联失败，请稍后重试"}, ensure_ascii=False)
        return json.dumps(
            {
                "success": True,
                "collection_id": data.get("collection_id", collection_id),
                "memory_id": data.get("memory_id", memory_id),
                "message": f"收藏 {collection_id} 已关联记忆 {memory_id}",
            },
            ensure_ascii=False,
        )
    except BackendRejected as exc:
        # 业务拒绝：收藏或记忆不存在、越权等，照实说，不说成"功能没上线"
        logger.info("关联被拒 code=%s", exc.code)
        return json.dumps(
            {
                "success": False,
                "status": "rejected",
                "reason": exc.code or "rejected",
                "message": exc.detail or "这条没关联上（收藏或记忆不存在，或者不属于你）",
            },
            ensure_ascii=False,
        )
    except (BackendUnavailable, BackendContractError):
        logger.warning("关联写端点不可用", exc_info=True)
        return json.dumps({"success": False, "message": "关联服务暂不可用，请稍后重试"}, ensure_ascii=False)
    except Exception as exc:  # noqa: BLE001 —— 内部细节只进日志
        logger.error("关联记忆失败: %s", exc)
        return json.dumps({"success": False, "message": "关联失败，请稍后重试"}, ensure_ascii=False)
