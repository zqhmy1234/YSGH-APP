"""D1 `find_file` 工具 + C2 Markdown 拼装（T3 · 2026-11-27）。

硬约束：
  · Agent **不把文件正文/字节读进模型上下文** —— 只把 backend 回的卡片元数据
    原样交给模型，由客户端渲染可点开的卡片。
  · 签票/原件取回必须 HTTP（agent 进程禁 import COS client）。
  · 三态按态说话：not_found / rejected / unavailable；backend 挂了不给空结果。
"""
from __future__ import annotations

import json
from typing import Any

from langchain.tools import tool

from clients.backend_client import (
    BackendContractError,
    BackendResponse,
    BackendUnavailable,
    get_backend_client,
)


def build_collection_markdown(rows: list[dict[str, Any]]) -> str:
    """C2：按 content_type 分组拼 Markdown（标题 / 来源 / 正文 / 主题）。

    只导收藏域，不含 App 的敏感全量记忆；空列表直接抛错（不给空文件链接）。
    """
    if not rows:
        raise ValueError("收藏为空，没有可导出的内容")

    grouped: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        kind = str(row.get("content_type") or "其他")
        grouped.setdefault(kind, []).append(row)

    lines: list[str] = ["# 我的收藏", ""]
    for kind, items in grouped.items():
        lines.append(f"## {kind}")
        lines.append("")
        for item in items:
            lines.append(f"### {item.get('title') or '（无标题）'}")
            source = str(item.get("source") or "").strip()
            if source:
                lines.append(f"- 来源：{source}")
            topics = item.get("topics")
            if isinstance(topics, list) and topics:
                lines.append("- 主题：" + "、".join(str(t) for t in topics))
            lines.append("")
            lines.append(str(item.get("content") or "").strip())
            lines.append("")
        lines.append("")
    return "\n".join(lines).strip() + "\n"


def _card_result(data: Any) -> dict[str, Any]:
    """backend 200 响应 → 工具返回体（原样透传三态，不猜、不编 URL）。"""
    if not isinstance(data, dict):
        return {
            "success": False,
            "status": "unavailable",
            "items": [],
            "message": "文件服务返回了无法识别的结果，请稍后重试",
        }
    status = str(data.get("status") or "unavailable")
    items = data.get("items") if isinstance(data.get("items"), list) else []
    success = status == "ok" and bool(items)
    reason = str(data.get("reason") or "")
    message = {
        "ok": "已找到文件，卡片元数据如下（由客户端渲染，未读取文件正文）",
        "not_found": reason or "没有找到符合条件的文件（也可能已被删除）",
        "rejected": reason or "这份文件不属于当前用户，不能提供",
        "unavailable": reason or "文件服务暂不可用，请稍后重试",
    }.get(status, reason or "文件服务返回了未知状态")
    return {
        "success": success,
        "status": status,
        "items": items,
        "reason": reason,
        "message": message,
        "expires_in": data.get("expires_in", 900),
    }


@tool
def find_file(
    query: str = "",
    content_type: str | None = None,
    limit: int = 10,
) -> str:
    """找回用户以前提交过的文件（含很久以前、已滚出对话窗口的）。

    什么时候用：用户说「上个月发的那个房产证 PDF 再发我一下」「把我的体检报告找出来」。
    返回的是**文件卡片元数据**（文件名/类型/时间/大小/预览URL/下载URL），
    由客户端渲染成可点开的卡片；工具不读取也不返回文件正文/字节。

    Args:
        query: 文件名、正文或备注里的关键词（如"房产证""体检报告"）。
        content_type: 可选，按文件类型过滤（pdf/office/image/audio/video/zip/text）。
        limit: 返回条数，默认 10，最大 50。

    Returns:
        JSON。status=not_found/rejected/unavailable 时按态如实转述，不要编造下载链接。
    """
    try:
        response: BackendResponse = get_backend_client().find_file(
            q=query, content_type=content_type, limit=max(1, min(int(limit), 50))
        )
    except (BackendUnavailable, BackendContractError):
        return json.dumps(
            {
                "success": False,
                "status": "unavailable",
                "items": [],
                "message": "文件服务暂不可用，请稍后重试",
            },
            ensure_ascii=False,
        )
    return json.dumps(_card_result(response.data), ensure_ascii=False)
