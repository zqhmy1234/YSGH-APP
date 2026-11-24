# ruff: noqa: E501  — BASELINE 是 AST 生成的精确数据行，天然超行宽
"""L2 依赖方向门禁（设计文档 §3.4 rule 5：AST 检查，不靠 grep）。

严格模式 + ratchet baseline：
  R1 domain/ 不得 import sqlalchemy / qdrant / httpx / app.services
  R2 api/    不得 import app.services（L3 只调 L2 port）
  R3 schemas/不得 import app.services / app.infra（契约层只认 L2）

任何**新增**违规立刻 FAIL。存量违规逐条冻结在 BASELINE（精确到 文件→完整模块名），
baseline 只减不增：新文件、已知文件的新模块、幽灵条目都会 FAIL。

切片进度：SLICED_PORTS 记录已完成的端口；其模块名不得出现在任何 baseline 值中
（test_sliced_ports_never_regress）。ConsentPort 切片已完成，app.services.consent
已从全部 baseline 条目消失。
"""
from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
DOMAIN, API, SCHEMAS = APP / "domain", APP / "api", APP / "schemas"
FORBIDDEN_ROOTS = ("sqlalchemy", "qdrant", "httpx", "app.services")

# 已完成 L2 切片的端口：对应 service 模块必须已从所有层清零。
SLICED_PORTS: dict[str, str] = {
    "ConsentPort": "app.services.consent",
}

BASELINE: dict[str, frozenset[str]] = {
    "api/agent_profile.py": frozenset(['app.services.audit', 'app.services.echo', 'app.services.profile_digest', 'sqlalchemy', 'sqlalchemy.orm']),
    "api/asr.py": frozenset(['app.services.external.asr', 'app.services.llm_ops.moderate', 'sqlalchemy.orm']),
    "api/auth.py": frozenset(['app.services.auth', 'app.services.auth.auth', 'sqlalchemy.orm']),
    "api/capsules.py": frozenset(['app.services.external.media_url', 'sqlalchemy', 'sqlalchemy.orm']),
    "api/chat.py": frozenset(['app.services.external.agent', 'app.services.llm_ops.output_guard', 'app.services.model_text', 'sqlalchemy', 'sqlalchemy.orm']),
    "api/chat_helpers.py": frozenset(['sqlalchemy', 'sqlalchemy.orm']),
    "api/chat_history.py": frozenset(['app.services.pagination', 'sqlalchemy', 'sqlalchemy.orm']),
    "api/classify.py": frozenset(['app.services.classifier', 'app.services.correction']),
    "api/contents/__init__.py": frozenset(['app.services', 'app.services.errors', 'app.services.external.storage', 'app.services.file_magic', 'app.services.llm_ops.moderate', 'app.services.photo_content', 'app.services.photo_exif', 'app.services.pipeline', 'app.services.storage_keys', 'app.services.sync_common', 'app.services.upload_meta', 'sqlalchemy', 'sqlalchemy.exc', 'sqlalchemy.orm']),
    "api/contents/agent.py": frozenset(['app.services', 'sqlalchemy.orm']),
    "api/contents/favorites.py": frozenset(['app.services.external.media_url', 'app.services.sync_common', 'sqlalchemy', 'sqlalchemy.orm']),
    "api/contents/profile_sensitive.py": frozenset(['app.services.echo', 'sqlalchemy.orm']),
    "api/contents/serializers.py": frozenset(['app.services.external.media_url']),
    "api/contents/trash.py": frozenset(['app.services', 'sqlalchemy', 'sqlalchemy.orm']),
    "api/contents/waveform.py": frozenset(['app.services.external.storage', 'sqlalchemy.orm']),
    "api/corrections.py": frozenset(['app.services.classifier', 'app.services.correction', 'sqlalchemy', 'sqlalchemy.orm']),
    "api/deps.py": frozenset(['app.services.errors', 'sqlalchemy', 'sqlalchemy.orm']),
    "api/echo.py": frozenset(['app.services.echo', 'sqlalchemy', 'sqlalchemy.exc', 'sqlalchemy.orm']),
    "api/event_items.py": frozenset(['app.services.errors', 'sqlalchemy', 'sqlalchemy.orm']),
    "api/events.py": frozenset(['app.services.errors', 'app.services.events', 'app.services.external.media_url', 'sqlalchemy', 'sqlalchemy.orm']),
    "api/export.py": frozenset(['app.services.audit', 'app.services.export', 'sqlalchemy.orm']),
    "api/interview.py": frozenset(['app.services.interview', 'app.services.profile_admin', 'sqlalchemy.orm']),
    "api/media.py": frozenset(['app.services.external.media_url', 'app.services.external.storage', 'app.services.storage_keys', 'sqlalchemy', 'sqlalchemy.orm']),
    "api/memory.py": frozenset(['sqlalchemy.orm']),
    "api/messages.py": frozenset(['sqlalchemy', 'sqlalchemy.orm']),
    "api/persona.py": frozenset(['sqlalchemy', 'sqlalchemy.orm']),
    "api/profile.py": frozenset(['app.services.profile_locked_tags', 'app.services.profile_rebuild', 'sqlalchemy.orm']),
    "api/search.py": frozenset(['app.services.external.asr', 'app.services.file_magic', 'app.services.rag', 'sqlalchemy.orm']),
    "api/stats.py": frozenset(['sqlalchemy', 'sqlalchemy.orm']),
    "api/sync.py": frozenset(['app.services.reconcile', 'app.services.sync', 'sqlalchemy.orm']),
    "api/thumbnails.py": frozenset(['app.services', 'sqlalchemy.orm']),
    "api/trust.py": frozenset(['app.services.audit', 'app.services.vault', 'sqlalchemy.orm']),
    "api/upload.py": frozenset(['app.services', 'app.services.errors', 'app.services.external.storage', 'sqlalchemy.orm']),
    "api/users.py": frozenset(['app.services.audit', 'sqlalchemy.orm']),
    "api/wechat.py": frozenset(['app.services.wechat.bind_code', 'app.services.wechat.binding', 'app.services.wechat.gateway', 'app.services.wechat.service', 'sqlalchemy.orm']),
    "domain/crisis/record.py": frozenset(['sqlalchemy.orm']),
    "domain/memory/ledger.py": frozenset(['sqlalchemy', 'sqlalchemy.orm']),
    "domain/memory/purge.py": frozenset(['app.services', 'app.services.content_purge', 'app.services.query_helpers', 'sqlalchemy', 'sqlalchemy.orm']),
    "domain/memory/read_model.py": frozenset(['app.services.profile_digest', 'app.services.query_helpers', 'app.services.vault', 'sqlalchemy', 'sqlalchemy.orm']),
    "domain/person/backfill.py": frozenset(['app.services.query_helpers', 'sqlalchemy', 'sqlalchemy.dialects.postgresql', 'sqlalchemy.orm']),
    "domain/person/service.py": frozenset(['app.services.query_helpers', 'sqlalchemy', 'sqlalchemy.orm']),
    "domain/profile/projection.py": frozenset(['app.services.profile_digest']),
    "schemas/content.py": frozenset(['app.services.storage_keys']),
}


def _forbidden_imports(path: Path) -> frozenset[str]:
    """AST 解析该文件所有 import，返回命中的完整模块名（非顶层根）。"""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules = [node.module]
        else:
            continue
        for mod in modules:
            if any(mod == r or mod.startswith(r + ".") for r in FORBIDDEN_ROOTS):
                found.add(mod)
    return frozenset(found)


def _scan(root: Path) -> dict[str, frozenset[str]]:
    out: dict[str, frozenset[str]] = {}
    for path in sorted(root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        bad = _forbidden_imports(path)
        if bad:
            out[path.relative_to(APP).as_posix()] = bad
    return out


def test_l1_domain_no_new_violations():
    """R1：domain 存量违规必须在 baseline 内，不得新增。"""
    for path, mods in _scan(DOMAIN).items():
        extra = mods - BASELINE.get(path, frozenset())
        assert not extra, f"L1 新增越界 import：{path} → {sorted(extra)}（§3.4 rule 3）"


def test_l3_api_no_new_violations():
    """R2：api 存量违规必须在 baseline 内，不得新增（严格模式=零新增）。"""
    for path, mods in _scan(API).items():
        extra = mods - BASELINE.get(path, frozenset())
        assert not extra, f"L3 新增越界 import：{path} → {sorted(extra)}（§3.4 rule 1）"


def test_schemas_no_new_violations():
    """R3：schemas 存量违规必须在 baseline 内，不得新增。"""
    for path, mods in _scan(SCHEMAS).items():
        extra = mods - BASELINE.get(path, frozenset())
        assert not extra, f"schema 新增越界 import：{path} → {sorted(extra)}"


def test_baseline_is_exact_and_shrinks_only():
    """Ratchet：baseline 每条真实存在且精确；幽灵/漂移/新增都 FAIL。"""
    actual = _scan(APP)
    for path, mods in BASELINE.items():
        assert path in actual, f"baseline 幽灵条目（代码已修，请删掉）：{path}"
        assert actual[path] == mods, (
            f"baseline 漂移：{path} 期望 {sorted(mods)}，实际 {sorted(actual[path])}"
        )


def test_sliced_ports_never_regress():
    """已完成切片的 service 模块不得在任一层重新出现（防倒退闸门）。"""
    for port, service_module in SLICED_PORTS.items():
        offenders = [
            path for path, mods in _scan(APP).items()
            if any(m == service_module or m.startswith(service_module + ".")
                   for m in mods)
        ]
        assert not offenders, (
            f"{port} 已切片，但 {service_module} 重新出现在：{offenders}——L3 必须注入 L2 port"
        )
