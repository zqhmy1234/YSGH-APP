"""导出工具的诚实失败（2026-10-05 立，2026-11-28 C2 重查契约更新）。

原样本：Coze 依赖缺失导致工具必然失败，必须在入口给出可读结论、打断 LLM 重试循环。
现状：C2 已改走 backend 重查 + 签名端点（Coze 不再参与，本地也不再拼 Markdown），
但**同样的诚实失败纪律**仍适用——
  · 空收藏 → 由 backend 报 status=empty，agent 不给空链接
  · backend 不可用 / 执行期异常 → success=False + 不含内部信息 + 明确"不要重试"

2026-11-28：`_export_unavailable_reason` 死代码及其 3 个历史预检单测已随 Coze
依赖彻底移除（函数不再存在）；保留的是导出三态的诚实失败断言，不是预检本身。
"""

from __future__ import annotations

import json

from clients.backend_client import BackendResponse, BackendUnavailable
from tools import url_fetch_tools as uft


def test_export_empty_collection_returns_no_link(monkeypatch):
    """空收藏由 backend 报 status=empty，agent 如实转述、不给空链接。"""
    from types import SimpleNamespace

    fake = SimpleNamespace(export_markdown=lambda **_k: BackendResponse(200, {"status": "empty"}))
    monkeypatch.setattr(uft, "get_backend_client", lambda: fake)
    payload = json.loads(uft.export_knowledge_collections.invoke({}))
    assert payload["success"] is False
    assert payload.get("url") is None
    assert "没有可导出" in payload["message"]


def test_export_message_does_not_leak_internals(monkeypatch):
    """异常原文只进日志；返回体会进 LLM 上下文，不得带 DSN/路径/模块名。"""

    def boom(*_a, **_k):
        raise RuntimeError("postgresql+psycopg://user:hunter2@10.0.0.5:5432/yishu 连接失败")

    monkeypatch.setattr(uft, "get_backend_client", boom)
    payload = json.loads(uft.export_knowledge_collections.invoke({}))
    message = payload["message"]
    assert payload["success"] is False and payload.get("url") is None
    for secret in ("No module named", "Traceback", "C:\\", "/usr/", "hunter2", "://", "coze_coding_dev_sdk"):
        assert secret not in message
    assert "不要重试" in message


def test_export_message_tells_model_not_to_retry(monkeypatch):
    def down():
        raise BackendUnavailable("连接失败")

    monkeypatch.setattr(uft, "get_backend_client", down)
    payload = json.loads(uft.export_knowledge_collections.invoke({}))
    assert payload["success"] is False
    assert "不要重试" in payload["message"]
    assert "收藏" in payload["message"]
