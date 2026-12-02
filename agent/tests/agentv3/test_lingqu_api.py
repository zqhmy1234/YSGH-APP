"""Lingqu 运维面（CLI / admin）契约测试。

旧版本本文件依赖 `harness` / `api.routes` / `prompts.role_card` 等已删除的
v3 编排层，恢复后在干净工作树里根本无法 import。这里改为只测试**现存**的
Lingqu 运维面：目录校验、脱敏列表、路由表、profile 切换与探针。
"""

from __future__ import annotations

from pathlib import Path

from adapters.lingqu.admin import doctor, list_models
from adapters.lingqu.catalog import load_catalog
from adapters.lingqu.cli import main
from adapters.lingqu.engine import FakeEngine
from adapters.lingqu.gateway import LingquGateway

CATALOG = Path(__file__).resolve().parents[2] / "config" / "lingqu-catalog.json"
_KEY = "company-key-placeholder-for-tests-0001"


def _gateway() -> LingquGateway:
    return LingquGateway(
        catalog=load_catalog(CATALOG),
        engine=FakeEngine(),
        env={"COMPANY_LLM_API_KEY": _KEY},
    )


def test_catalog_check_cli_reports_fourteen_profiles(capsys):
    assert main(["catalog-check"]) == 0
    text = capsys.readouterr().out
    assert '"profiles": 14' in text
    assert '"default_profile": "deepseek/deepseek-v4.1-flash"' in text


def test_list_never_serializes_key():
    data = list_models(_gateway())
    assert _KEY not in str(data)
    assert len(data["profiles"]) == 14
    active = next(profile for profile in data["profiles"] if profile["is_active"])
    assert active["id"] == "deepseek/deepseek-v4.1-flash"
    assert active["credential"] == "company_llm"


def test_doctor_shows_fingerprint_only():
    rows = doctor(_gateway())
    assert _KEY not in str(rows)
    for row in rows:
        assert set(row) <= {"profile", "credential", "fingerprint", "base_url"}
        assert "fingerprint" in row and len(row["fingerprint"]) == 8


def test_routes_include_chat_and_switch_profile_is_process_local():
    gateway = _gateway()
    routes = gateway._policy.all_routes()  # noqa: SLF001 - admin surface under test
    assert "chat" in routes
    assert gateway.active().id == "deepseek/deepseek-v4.1-flash"
    assert gateway.set_active("qwen/qwen3.8-flash").id == "qwen/qwen3.8-flash"
    assert gateway.active().id == "qwen/qwen3.8-flash"
    # 独立实例不受影响：active profile 不是全局状态。
    assert _gateway().active().id == "deepseek/deepseek-v4.1-flash"


def test_probe_returns_ok_with_fake_engine():
    health = _gateway().probe("qwen/qwen3.8-flash")
    assert health.state.value == "ok"
    assert health.profile_id == "qwen/qwen3.8-flash"
