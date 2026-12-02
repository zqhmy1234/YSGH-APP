"""G3 审计差距闭合 —— 测试先行（2026-11-28）

逐项钉死本轮承诺：
  1. SKILL.md frontmatter 用 yaml.safe_load：多行（|）/带引号/含冒号的值都能读出 name+description
  2. find_file status=ok 但 items 全被白名单过滤空 → success=false 且 message 诚实（不说"已找到"）
  3. save_knowledge_collection 的 APIError 分支 → 结构化失败返回（不再裸 raise Exception）
  4. url_fetch_tools 不再有 _export_unavailable_reason 死代码 / Coze 过时注释
  5. read_skill 本会话去重；skill_catalog lru_cache；重试轮不注入 inject_skills
  6. C2 新契约：export_markdown 只发 {scope, collection_ids}，本地不拼 Markdown
  7. sp 路由补全（find_file / 导出 / 关联 / skill 渐进披露），tools 数组 18 项逐项同序
  8. sp 宣传的每个工具名都必须在运行时可调用（防"宣传了调不到"）
"""

from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
AGENT_PY = REPO / "agent" / "src" / "agents" / "agent.py"
CONFIG = REPO / "agent" / "config" / "agent_llm_config.json"


class _FakeBackend:
    """BackendClient 替身：只记录调用与返回。"""

    def __init__(self, data: dict | None = None, error: Exception | None = None) -> None:
        self.data = data
        self.error = error
        self.calls: list[tuple[str, str, dict]] = []

    def export_markdown(self, **kwargs) -> object:
        self.calls.append(("export_markdown", "POST", kwargs))
        if self.error:
            raise self.error
        from clients.backend_client import BackendResponse

        return BackendResponse(200, self.data or {})


# ── 差距 1：frontmatter 用 yaml.safe_load ───────────────────────────────
@pytest.fixture
def skill_dir(monkeypatch, tmp_path):
    """把 SKILLS_DIR 指到临时目录，并清掉 skill_catalog 的 lru_cache。"""
    from agents import skills

    d = tmp_path / "skills"
    d.mkdir()
    monkeypatch.setattr(skills, "SKILLS_DIR", d)
    skills.skill_catalog.cache_clear()
    skills.skill_catalog_payload.cache_clear()
    yield d
    skills.skill_catalog.cache_clear()
    skills.skill_catalog_payload.cache_clear()


def _write_skill(d: Path, front: str, body: str = "# 步骤\n" + "按步骤执行。" * 40) -> None:
    (d / "record-memory").mkdir(parents=True, exist_ok=True)
    (d / "record-memory" / "SKILL.md").write_text(f"---\n{front}\n---\n\n{body}\n", encoding="utf-8")


def test_frontmatter_multiline_yaml_block_is_parsed(skill_dir) -> None:
    """YAML `|` 折叠的多行 description 必须完整读出（旧 split 只会取首行）。"""
    from agents.skills import _parse_frontmatter, _parse_skill

    _write_skill(
        skill_dir,
        "name: record-memory\ndescription: |\n  用户说一句带情绪的话时判断归记忆还是收藏，\n  并按固定回执格式确认。",
    )
    meta, parsed_body = _parse_frontmatter(
        (skill_dir / "record-memory" / "SKILL.md").read_text(encoding="utf-8"),
        "record-memory",
    )
    assert meta["name"] == "record-memory"
    assert "判断归记忆还是收藏" in meta["description"]
    assert "按固定回执格式确认" in meta["description"]
    description, body = _parse_skill("record-memory")
    assert "判断归记忆还是收藏" in description
    assert "按固定回执格式确认" in description
    assert "按步骤执行" in body


def test_frontmatter_quoted_value_with_colon_is_parsed(skill_dir) -> None:
    """带引号且含冒号/特殊字符的 description 不能被 `split(':', 1)` 截断。"""
    from agents.skills import _parse_frontmatter

    _write_skill(
        skill_dir,
        "name: record-memory\ndescription: '用户说\"记一下\"：判断归记忆还是收藏（含冒号:与引号）'",
    )
    meta, _ = _parse_frontmatter(
        (skill_dir / "record-memory" / "SKILL.md").read_text(encoding="utf-8"),
        "record-memory",
    )
    assert meta["description"] == '用户说"记一下"：判断归记忆还是收藏（含冒号:与引号）'


def test_frontmatter_invalid_yaml_is_rejected(skill_dir) -> None:
    """非法 YAML frontmatter 必须抛 ValueError（不静默读成空 description）。"""
    from agents.skills import _parse_frontmatter

    _write_skill(skill_dir, "name: record-memory\ndescription: [unclosed\n")
    with pytest.raises(ValueError, match="frontmatter"):
        _parse_frontmatter(
            (skill_dir / "record-memory" / "SKILL.md").read_text(encoding="utf-8"),
            "record-memory",
        )


# ── 差距 2：ok-but-empty message ───────────────────────────────────────
def test_find_file_ok_but_all_items_filtered_is_honest(monkeypatch) -> None:
    """status=ok 但 items 全被白名单过滤空：success=false 且不能说'已找到文件'。"""
    from types import SimpleNamespace

    import tools.file_tools as ft
    from clients.backend_client import BackendResponse
    from tools.file_tools import find_file

    fake_find = SimpleNamespace(
        find_file=lambda **kwargs: BackendResponse(200, {"status": "ok", "items": [{"text": "正文"}, {"foo": "bar"}]})
    )
    monkeypatch.setattr(ft, "get_backend_client", lambda: fake_find)
    out = json.loads(find_file.invoke({"query": "房产证"}))
    assert out["success"] is False
    assert out["items"] == []
    assert "已找到文件" not in out["message"]
    assert "不要编造" in out["message"]


# ── 差距 3：memory_tools APIError 结构化失败 ───────────────────────────
def test_save_collection_api_error_returns_structured_failure(monkeypatch) -> None:
    """APIError 分支必须回结构化失败，而不是裸 raise Exception（模型只看到 Exception）。"""
    from types import SimpleNamespace

    import tools.memory_tools as mt
    from yishu.db_errors import APIError

    def boom(*_a, **_k):
        raise APIError("insert knowledge_collections failed: postgresql+psycopg://secret")

    monkeypatch.setattr(mt, "get_backend_client", lambda: SimpleNamespace(create_collection=boom))
    out = json.loads(
        mt.save_knowledge_collection.invoke(
            {"content": "2026年10月1日李桂芳在洱海边很开心", "content_type": "文章", "title": "洱海"}
        )
    )
    assert out["success"] is False
    assert "secret" not in out["message"]
    assert "psycopg" not in out["message"]
    assert "暂不可用" in out["message"]


# ── 差距 4：死代码清理 ─────────────────────────────────────────────────
def test_export_unavailable_reason_is_gone() -> None:
    """已删除的历史预检函数与 Coze 注释不得复活。"""
    from tools import url_fetch_tools as uft

    assert not hasattr(uft, "_export_unavailable_reason")
    source = (REPO / "agent" / "src" / "tools" / "url_fetch_tools.py").read_text(encoding="utf-8")
    # 导出预检专属的 Coze 存储配置痕迹必须消失；`_init_fetch_client` 里讲 fetch
    # 从 Coze 迁到本地适配器的历史说明不属于"导出过时注释"，保留无妨。
    assert "COZE_BUCKET_ENDPOINT_URL" not in source
    assert "COZE_BUCKET_NAME" not in source
    assert "S3SyncStorage" not in source


# ── 差距 5：read_skill 去重 / catalog 缓存 / 重试轮不注入 ──────────────
def test_read_skill_dedups_within_session(skill_dir) -> None:
    """同一 skill 本会话重复请求只回简短提示，不再整篇重复注入正文。"""
    from agents import skills

    _write_skill(skill_dir, "name: record-memory\ndescription: 记录一句话", body="# 正文\n" + "步骤细节。" * 60)
    skills.reset_read_skills()
    first = skills.read_skill.invoke({"name": "record-memory"})
    second = skills.read_skill.invoke({"name": "record-memory"})
    assert "步骤细节" in first
    assert len(second) < len(first) // 2
    assert "已" in second and "不要重复" in second
    skills.reset_read_skills()


def test_skill_catalog_is_lru_cached(skill_dir) -> None:
    """skill_catalog 加 lru_cache：连读两次只触发一次磁盘读。"""
    from agents import skills

    skills.skill_catalog.cache_clear()
    skills.skill_catalog_payload.cache_clear()
    calls = {"n": 0}
    real = skills._parse_skill

    def counted(name):
        calls["n"] += 1
        return real(name)

    monkeypatch_target = skills
    original = monkeypatch_target._parse_skill
    monkeypatch_target._parse_skill = counted
    try:
        a = skills.skill_catalog()
        b = skills.skill_catalog()
        assert a == b
        expected = len(skills.ALLOWED_SKILLS)
        assert calls["n"] == expected, f"期望每个技能读 1 次盘（{expected} 次），实际 {calls['n']}"
    finally:
        monkeypatch_target._parse_skill = original
        skills.skill_catalog.cache_clear()


def test_retry_agent_does_not_inject_skills() -> None:
    """无工具重试轮 middleware 不得含 inject_skills（该轮无工具可读 skill）。"""
    tree = ast.parse(AGENT_PY.read_text(encoding="utf-8"))
    fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "build_agent_no_tools")
    src = ast.unparse(fn)
    assert "inject_turn_context" in src
    assert "inject_skills" not in src
    # 技能目录统一走 assembler 的 skill_catalog 层，主 agent 也不再挂 inject_skills。
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "build_agent")
    assert "inject_skills" not in ast.unparse(main)


# ── 差距 6：C2 新契约 ─────────────────────────────────────────────────
def test_export_markdown_client_sends_scope_not_markdown(monkeypatch) -> None:
    """backend_client.export_markdown 只发 {scope, collection_ids}，不发 markdown 字节。"""
    from clients.backend_client import BackendClient, BackendResponse

    seen: dict = {}

    def fake_request(self, method, path, *, json_body=None, **kwargs):
        seen.update({"method": method, "path": path, "json_body": json_body})
        return BackendResponse(200, {"url": "https://sig/x.md"})

    monkeypatch.setattr(BackendClient, "request", fake_request)
    client = BackendClient(base_url="http://backend.test", token="t")  # noqa: S106 —— 测试假令牌
    client.export_markdown()
    assert seen["path"] == "/api/v1/contents/agent/export"
    assert seen["method"] == "POST"
    assert seen["json_body"] == {"scope": "all", "collection_ids": []}
    assert "markdown" not in seen["json_body"]
    assert "title" not in seen["json_body"]


def test_export_tool_uses_backend_rebuild(monkeypatch) -> None:
    """导出工具直接调 backend 重查，不再本地拼 Markdown。"""
    import tools.url_fetch_tools as uft

    # total_collections 由 backend 权威统计，agent 只透传并如实播报，不自己数。
    fake = _FakeBackend(data={"url": "https://sig/export.md", "expires_in": 900, "total_collections": 3})
    monkeypatch.setattr(uft, "get_backend_client", lambda: fake)
    out = json.loads(uft.export_knowledge_collections.invoke({}))
    assert out["success"] is True
    assert out["url"] == "https://sig/export.md"
    assert out["total_collections"] == 3
    assert "已导出 3 条收藏" in out["message"]
    assert fake.calls[0][2] == {"scope": "all", "collection_ids": []}
    assert "markdown" not in fake.calls[0][2]


@pytest.mark.parametrize("empty_data", [{"status": "empty"}, {"empty": True}])
def test_export_empty_collection_is_honest(monkeypatch, empty_data) -> None:
    """空收藏：backend 说空才说空，不给空链接、不编造。"""
    import tools.url_fetch_tools as uft

    fake = _FakeBackend(data=empty_data)
    monkeypatch.setattr(uft, "get_backend_client", lambda: fake)
    out = json.loads(uft.export_knowledge_collections.invoke({}))
    assert out["success"] is False
    assert out.get("url") is None
    assert "没有可导出" in out["message"]


# ── 差距 7：sp 路由 ────────────────────────────────────────────────────
def test_sp_has_all_new_routes_and_tools_unchanged() -> None:
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    sp = cfg["sp"]
    assert "find_file" in sp
    assert "导出" in sp and "export_knowledge_collections" in sp
    assert "link_memory_to_collection" in sp
    assert "read_skill" in sp
    # 过时口径必须消失
    assert "该工具只认旧编号" not in sp
    assert "| 要把收藏和记忆关联 | 不做 |" not in sp
    # tools 数组逐项同序，共 18 项（2026-12-01 补 search_favorites / list_recent_events），find_file 在位
    expected = [
        "save_memory",
        "search_memories",
        "get_recent_memories",
        "get_memory_stats",
        "update_memory_summary",
        "delete_memory",
        "save_knowledge_collection",
        "search_knowledge_collections",
        "get_knowledge_summary",
        "delete_knowledge_collection",
        "link_memory_to_collection",
        "export_knowledge_collections",
        "fetch_url_content",
        "find_file",
        "search_favorites",
        "list_recent_events",
        "list_persons",
        "record_person",
    ]
    assert cfg["tools"] == expected
    assert len(cfg["tools"]) == 18


def test_every_new_tool_named_in_sp_is_callable_at_runtime() -> None:
    """sp 宣传的每个工具都必须真能被模型调到：_TOOL_LIST（18）或 read_skill 挂载（+1）。"""
    from agents.agent import _TOOL_LIST
    from agents.skills import read_skill

    runtime_names = {getattr(item, "name", "") for item in _TOOL_LIST()} | {read_skill.name}
    for name in (
        "find_file",
        "export_knowledge_collections",
        "link_memory_to_collection",
        "search_favorites",
        "list_recent_events",
        "read_skill",
    ):
        assert name in runtime_names, f"sp 宣传了 {name}，但运行时工具清单里没有"
    assert "[*tools, read_skill]" in AGENT_PY.read_text(encoding="utf-8")
    assert len(_TOOL_LIST()) == 18


# ── 差距 6 补充：G2 实际契约（空收藏 = 422 + details.status=empty）──────
def test_export_empty_collection_via_422_details(monkeypatch) -> None:
    """backend 用 422 + details.status=empty 报空收藏 → agent 说"没有可导出"，不是服务故障。"""
    from types import SimpleNamespace

    import tools.url_fetch_tools as uft
    from clients.backend_client import BackendContractError

    def boom(*_a, **_k):
        raise BackendContractError("contract_422:/api/v1/contents/agent/export", details={"status": "empty"})

    monkeypatch.setattr(uft, "get_backend_client", lambda: SimpleNamespace(export_markdown=boom))
    out = json.loads(uft.export_knowledge_collections.invoke({}))
    assert out["success"] is False
    assert out.get("url") is None
    assert "没有可导出" in out["message"]
    assert "暂不可用" not in out["message"]


def test_client_surfaces_422_details_for_empty_state(monkeypatch) -> None:
    """BackendClient 必须把 422 的 details 段带出来，供工具层判空收藏态。"""
    from clients.backend_client import BackendClient, BackendContractError
    from yishu.context import new_context, request_context

    class _FakeResponse:
        status_code = 422

        def json(self):
            return {"code": "CONTENT_005", "message": "收藏为空", "details": {"status": "empty"}}

    class _FakeHttpClient:
        def __init__(self, *_a, **_k) -> None:
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_a) -> bool:
            return False

        def request(self, *_a, **_k):
            return _FakeResponse()

    monkeypatch.setattr("clients.backend_client.httpx.Client", _FakeHttpClient)
    request_context.set(new_context(method="test", user_id="u1", run_id="r1"))
    client = BackendClient(base_url="http://backend.test", token="t")  # noqa: S106 —— 测试假令牌
    with pytest.raises(BackendContractError) as caught:
        client.export_markdown()
    assert caught.value.details == {"status": "empty"}
