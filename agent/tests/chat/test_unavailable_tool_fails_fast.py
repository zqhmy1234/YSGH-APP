"""导出工具的诚实失败（2026-10-05 立，2026-11-27 C2 改造后更新）。

原样本：Coze 依赖缺失导致工具必然失败，必须在入口给出可读结论、打断 LLM 重试循环。
现状：C2 已改走 backend 签名端点（Coze 不再参与），但**同样的诚实失败纪律**仍适用——
  · 空收藏 → 不给空链接，明确说没有可导出内容
  · backend 不可用 / 执行期异常 → success=False + 不含内部信息 + 明确"不要重试"
保留 `_export_unavailable_reason` 的旧预检单测（函数尚在，供历史审计追溯）。
"""
from __future__ import annotations

import json

import pytest

from clients.backend_client import BackendUnavailable
from tools import url_fetch_tools as uft


@pytest.fixture
def no_coze_sdk(monkeypatch):
    """模拟 Coze 私有包未安装（仅供旧预检函数的历史用例使用）。"""
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name.startswith("coze_coding_dev_sdk"):
            raise ImportError(f"No module named {name!r}")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    monkeypatch.delenv("COZE_BUCKET_ENDPOINT_URL", raising=False)
    monkeypatch.delenv("COZE_BUCKET_NAME", raising=False)


def test_export_empty_collection_returns_no_link(monkeypatch):
    monkeypatch.setattr(uft, "_local_collections", lambda: [])
    payload = json.loads(uft.export_knowledge_collections.invoke({}))
    assert payload["success"] is False
    assert payload.get("url") is None
    assert "没有可导出" in payload["message"]


def test_export_message_does_not_leak_internals(no_coze_sdk, monkeypatch):
    """异常原文只进日志；返回体会进 LLM 上下文，不得带 DSN/路径/模块名。"""
    monkeypatch.setattr(
        uft,
        "_local_collections",
        lambda: [{"title": "t", "content_type": "文章", "content": "正文", "source": "x"}],
    )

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
    monkeypatch.setattr(
        uft,
        "_local_collections",
        lambda: [{"title": "t", "content_type": "文章", "content": "正文", "source": "x"}],
    )

    def down():
        raise BackendUnavailable("连接失败")

    monkeypatch.setattr(uft, "get_backend_client", down)
    payload = json.loads(uft.export_knowledge_collections.invoke({}))
    assert payload["success"] is False
    assert "不要重试" in payload["message"]
    assert "收藏" in payload["message"]


def test_reason_prefers_missing_dependency_over_missing_config(monkeypatch):
    """历史预检函数：缺依赖 + 缺配置时优先报依赖，且 reason 不含内部包名。"""
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name.startswith("coze_coding_dev_sdk"):
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    monkeypatch.delenv("COZE_BUCKET_ENDPOINT_URL", raising=False)
    monkeypatch.delenv("COZE_BUCKET_NAME", raising=False)
    reason = uft._export_unavailable_reason()
    assert "依赖" in reason or "存储" in reason
    assert "coze_coding_dev_sdk" not in reason


def test_env_missing_but_dependency_present_reports_config(monkeypatch):
    import sys
    import types

    pkg = types.ModuleType("coze_coding_dev_sdk")
    sub = types.ModuleType("coze_coding_dev_sdk.s3")
    pkg.s3 = sub
    monkeypatch.setitem(sys.modules, "coze_coding_dev_sdk", pkg)
    monkeypatch.setitem(sys.modules, "coze_coding_dev_sdk.s3", sub)
    monkeypatch.delenv("COZE_BUCKET_ENDPOINT_URL", raising=False)
    monkeypatch.delenv("COZE_BUCKET_NAME", raising=False)
    reason = uft._export_unavailable_reason()
    assert "对象存储" in reason
    assert "coze_coding_dev_sdk" not in reason


def test_preflight_passes_when_everything_configured(monkeypatch):
    import sys
    import types

    pkg = types.ModuleType("coze_coding_dev_sdk")
    sub = types.ModuleType("coze_coding_dev_sdk.s3")
    pkg.s3 = sub
    monkeypatch.setitem(sys.modules, "coze_coding_dev_sdk", pkg)
    monkeypatch.setitem(sys.modules, "coze_coding_dev_sdk.s3", sub)
    monkeypatch.setenv("COZE_BUCKET_ENDPOINT_URL", "https://bucket.example")
    monkeypatch.setenv("COZE_BUCKET_NAME", "demo")
    assert uft._export_unavailable_reason() == ""
