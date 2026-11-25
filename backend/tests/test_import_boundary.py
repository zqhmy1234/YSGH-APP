# ruff: noqa: E501  — BASELINE 是 AST 生成的精确数据行，天然超行宽
"""L2 依赖方向门禁（设计文档 §3.4 rule 5：AST 检查，不靠 grep）。

严格模式 + ratchet baseline：
  R1 domain/ 不得 import sqlalchemy / qdrant / httpx / app.services
  R2 api/    不得 import app.services（L3 只调 L2 port）
  R3 schemas/不得 import app.services / app.infra（契约层只认 L2）

任何**新增**违规立刻 FAIL。存量违规逐条冻结在 BASELINE（精确到 文件→完整模块名），
baseline 只减不增：新文件、已知文件的新模块、幽灵条目都会 FAIL。

切片进度：SLICED_PORTS 记录已完成的端口，按 RETIRED_MODULES（已删模块，
test_retired_modules_stay_deleted）、L3_MUST_USE_PORT / PORT_MUST_BE_USED（L3
直调检查）做真防倒退。已完成 12 刀：Consent / Vault / Export / Lifecycle /
Crisis / Memory / Echo / Person / Search / Guard / Persona / Timeline。
Ingest 经全码审计判定为幻想契约已标废弃；Eval 未落地，均不计入切片。
"""
from __future__ import annotations

import ast
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
DOMAIN, API, SCHEMAS = APP / "domain", APP / "api", APP / "schemas"
FORBIDDEN_ROOTS = ("sqlalchemy", "qdrant", "httpx", "app.services")

# AST 解析缓存（门禁效率）：本文件按「每个 port × 每个 .py」调 _imports_module，
# 原实现每次都重新 read_text + ast.parse ⇒ 实测 121s。缓存以 (mtime_ns, size) 为
# 签名，文件一变即失效——**判定语义不变**，真违规（改了 import）依然立刻被抓到。
_PARSE_CACHE: dict[Path, tuple[int, int, ast.Module]] = {}

# 门禁扫的是**本仓源码**，不是本地虚拟环境/site-packages。实测 backend/.venv312
# 有 21519 个 .py（占全仓 .py 的 98%），把它们当业务代码反复 AST 解析既慢又会把
# 测试进程撑爆。排除的是第三方依赖目录，不减免本仓任何一处 import 检查。
NON_SOURCE_DIRS = frozenset({
    ".venv", ".venv312", "venv", "__pycache__", "node_modules", ".git", ".wt", ".cowork-temp",
})


def _iter_py_files(root: Path):
    """只遍历本仓源码 .py（venv/__pycache__ 等第三方目录不参与分层判定）。"""
    for path in root.rglob("*.py"):
        if NON_SOURCE_DIRS.intersection(path.parts):
            continue
        yield path


def _parsed_tree(path: Path) -> ast.Module:
    """同一文件一次进程内只解析一次；签名变化（含外部改动）自动重解析。"""
    stat = path.stat()
    signature = (stat.st_mtime_ns, stat.st_size)
    cached = _PARSE_CACHE.get(path)
    if cached is not None and cached[0] == signature:
        return cached[1]
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    _PARSE_CACHE[path] = (signature, tree)
    return tree

# 已完成 L2 切片的端口：对应 service 模块必须已从所有层清零。
SLICED_PORTS: dict[str, str] = {
    "ConsentPort": "app.services.consent",
    "VaultPort": "app.services.vault",
    "ExportPort": "app.services.export",
    "LifecyclePort": "app.services.b6_ports",
    "CrisisPort": "app.domain.crisis.record",
    "MemoryPort": "app.domain.memory.ledger",
    "EchoPort": "app.services.echo",
    "PersonPort": "app.domain.person.service",
    "SearchPort": "app.services.rag",
    "GuardPort": "app.services.llm_ops.output_guard",
    "TimelinePort": "app.services.events.timeline",
    "PersonaPort": "app.domain.persona.service",
}

BASELINE: dict[str, frozenset[str]] = {
    "api/agent_profile.py": frozenset(['app.services.profile_digest', 'app.services.profile_digest.build_agent_digest', 'sqlalchemy', 'sqlalchemy.orm', 'sqlalchemy.orm.Session', 'sqlalchemy.select']),
    "api/asr.py": frozenset(['app.services.llm_ops.moderate', 'app.services.llm_ops.moderate.moderate', 'app.services.llm_ops.moderate.verdict_action', 'sqlalchemy.orm', 'sqlalchemy.orm.Session']),
    "api/auth.py": frozenset(['app.services.auth', 'app.services.auth.auth', 'app.services.auth.auth._hash_refresh_token', 'app.services.auth.auth._rotate_refresh_token', 'sqlalchemy.orm', 'sqlalchemy.orm.Session']),
    "api/capsules.py": frozenset(['app.services.external.media_url', 'app.services.external.media_url.content_urls', 'sqlalchemy', 'sqlalchemy.orm', 'sqlalchemy.orm.Session', 'sqlalchemy.select']),
    "api/chat.py": frozenset(['app.services.external.agent', 'app.services.external.agent.AgentServiceError', 'app.services.external.agent.call_agent_chat', 'app.services.external.agent.stream_agent_chat', 'app.services.model_text', 'app.services.model_text.strip_model_markup', 'sqlalchemy', 'sqlalchemy.orm', 'sqlalchemy.orm.Session', 'sqlalchemy.select']),
    "api/chat_helpers.py": frozenset(['sqlalchemy', 'sqlalchemy.orm', 'sqlalchemy.orm.Session', 'sqlalchemy.select']),
    "api/chat_history.py": frozenset(['app.services.pagination', 'app.services.pagination.decode_ts_cursor', 'app.services.pagination.encode_ts_cursor', 'sqlalchemy', 'sqlalchemy.and_', 'sqlalchemy.or_', 'sqlalchemy.orm', 'sqlalchemy.orm.Session', 'sqlalchemy.select']),
    "api/classify.py": frozenset(['app.services.classifier', 'app.services.classifier.classify_job', 'app.services.correction', 'app.services.correction.arbitrate_job']),
    "api/contents/__init__.py": frozenset(['app.services', 'app.services.errors', 'app.services.errors.NotFoundError', 'app.services.events.aggregate', 'app.services.events.aggregate.aggregate_user', 'app.services.external.storage', 'app.services.external.storage.get_storage_backend', 'app.services.file_magic', 'app.services.file_magic.is_photo_bytes', 'app.services.llm_ops.moderate', 'app.services.llm_ops.moderate.moderate', 'app.services.llm_ops.moderate.verdict_action', 'app.services.photo_content', 'app.services.photo_content.DuplicateError', 'app.services.photo_content.ModerateRejectError', 'app.services.photo_content.reflow_violation', 'app.services.photo_content.register_photo_content', 'app.services.photo_exif', 'app.services.photo_exif.extract_exif_datetime', 'app.services.photo_exif.extract_exif_gps', 'app.services.pipeline', 'app.services.pipeline.process_content', 'app.services.storage_keys', 'app.services.storage_keys.user_scoped_prefixes', 'app.services.sync_common', 'app.services.sync_common.parse_ts', 'app.services.sync_writes', 'app.services.upload_meta', 'app.services.upload_meta.ALLOWED_PHOTO_EXTS', 'app.services.upload_meta.MAX_PHOTO_BYTES', 'app.services.upload_meta.MetaValidationError', 'app.services.upload_meta.parse_photo_meta', 'sqlalchemy', 'sqlalchemy.delete', 'sqlalchemy.exc', 'sqlalchemy.exc.IntegrityError', 'sqlalchemy.func', 'sqlalchemy.orm', 'sqlalchemy.orm.Session', 'sqlalchemy.select']),
    "api/contents/agent.py": frozenset(['app.services', 'app.services.sync_writes', 'sqlalchemy.orm', 'sqlalchemy.orm.Session']),
    "api/contents/favorites.py": frozenset(['app.services.external.media_url', 'app.services.external.media_url.content_urls', 'app.services.sync_common', 'app.services.sync_common.parse_ts', 'sqlalchemy', 'sqlalchemy.orm', 'sqlalchemy.orm.Session', 'sqlalchemy.select']),
    "api/contents/profile_sensitive.py": frozenset(['sqlalchemy.orm', 'sqlalchemy.orm.Session']),
    "api/contents/serializers.py": frozenset(['app.services.external.media_url', 'app.services.external.media_url.content_urls']),
    "api/contents/trash.py": frozenset(['app.services', 'app.services.content_purge', 'app.services.sync_writes', 'sqlalchemy', 'sqlalchemy.orm', 'sqlalchemy.orm.Session', 'sqlalchemy.select']),
    "api/contents/waveform.py": frozenset(['app.services.external.storage', 'app.services.external.storage.StorageError', 'app.services.external.storage.get_storage_backend', 'sqlalchemy.orm', 'sqlalchemy.orm.Session']),
    "api/corrections.py": frozenset(['app.services.classifier', 'app.services.classifier.VALID_CLASSES', 'app.services.correction', 'app.services.correction.record_correction', 'sqlalchemy', 'sqlalchemy.orm', 'sqlalchemy.orm.Session', 'sqlalchemy.select']),
    "api/deps.py": frozenset(['app.services.errors', 'app.services.errors.NotFoundError', 'sqlalchemy', 'sqlalchemy.orm', 'sqlalchemy.orm.Session', 'sqlalchemy.select']),
    "api/echo.py": frozenset(['sqlalchemy.orm', 'sqlalchemy.orm.Session']),
    "api/event_items.py": frozenset(['app.services.errors', 'app.services.errors.NotFoundError', 'sqlalchemy', 'sqlalchemy.func', 'sqlalchemy.orm', 'sqlalchemy.orm.Session', 'sqlalchemy.select']),
    "api/events.py": frozenset(['app.services.errors', 'app.services.errors.ConflictError', 'app.services.errors.NotFoundError', 'app.services.errors.ValidationError', 'app.services.events', 'app.services.events.confirm_event', 'app.services.events.encode_timeline_cursor', 'app.services.events.get_event_items', 'app.services.events.get_event_last_activity', 'app.services.events.l3_lifecycle', 'app.services.events.merge_events', 'app.services.events.set_event_cover', 'app.services.events.split_event', 'app.services.events.sync_client_events_safe', 'app.services.external.media_url', 'app.services.external.media_url.content_urls', 'sqlalchemy', 'sqlalchemy.func', 'sqlalchemy.orm', 'sqlalchemy.orm.Session', 'sqlalchemy.select']),
    "api/export.py": frozenset(['sqlalchemy.orm', 'sqlalchemy.orm.Session']),
    "api/interview.py": frozenset(['app.services.interview', 'app.services.interview.QUESTIONS', 'app.services.interview.get_profile', 'app.services.interview.submit_answers', 'app.services.profile_admin', 'app.services.profile_admin.clear_profile', 'sqlalchemy.orm', 'sqlalchemy.orm.Session']),
    "api/media.py": frozenset(['app.services.external.media_url', 'app.services.external.media_url.content_type_for', 'app.services.external.media_url.verify_media', 'app.services.external.storage', 'app.services.external.storage.StorageError', 'app.services.external.storage.get_storage_backend', 'app.services.storage_keys', 'app.services.storage_keys.is_media_key_allowed', 'sqlalchemy', 'sqlalchemy.orm', 'sqlalchemy.orm.Session', 'sqlalchemy.select']),
    "api/memory.py": frozenset(['sqlalchemy.orm', 'sqlalchemy.orm.Session']),
    "api/messages.py": frozenset(['sqlalchemy', 'sqlalchemy.func', 'sqlalchemy.orm', 'sqlalchemy.orm.Session', 'sqlalchemy.select', 'sqlalchemy.update']),
    "api/profile.py": frozenset(['app.services.profile_locked_tags', 'app.services.profile_locked_tags.get_locked_tags', 'app.services.profile_locked_tags.replace_locked_tags', 'app.services.profile_rebuild', 'app.services.profile_rebuild.rebuild_user_profile', 'sqlalchemy.orm', 'sqlalchemy.orm.Session']),
    "api/rules/echo.py": frozenset(['app.services.llm_ops.base', 'app.services.llm_ops.base.moderate', 'app.services.llm_ops.moderate', 'app.services.llm_ops.moderate.verdict_action', 'sqlalchemy', 'sqlalchemy.exc', 'sqlalchemy.exc.IntegrityError', 'sqlalchemy.orm', 'sqlalchemy.orm.Session', 'sqlalchemy.select']),
    "api/rules/person.py": frozenset(['sqlalchemy', 'sqlalchemy.dialects.postgresql', 'sqlalchemy.dialects.postgresql.insert', 'sqlalchemy.orm', 'sqlalchemy.orm.Session', 'sqlalchemy.select']),
    "api/search.py": frozenset(['app.services.file_magic', 'app.services.file_magic.is_photo_bytes', 'sqlalchemy.orm', 'sqlalchemy.orm.Session']),
    "api/stats.py": frozenset(['sqlalchemy', 'sqlalchemy.func', 'sqlalchemy.orm', 'sqlalchemy.orm.Session', 'sqlalchemy.select']),
    "api/sync.py": frozenset(['app.services.reconcile', 'app.services.reconcile.reconcile_snapshot', 'app.services.sync', 'app.services.sync.pull_changes', 'app.services.sync.push_ops_safe', 'sqlalchemy.orm', 'sqlalchemy.orm.Session']),
    "api/thumbnails.py": frozenset(['app.services', 'app.services.thumbnails', 'sqlalchemy.orm', 'sqlalchemy.orm.Session']),
    "api/trust.py": frozenset(['sqlalchemy.orm', 'sqlalchemy.orm.Session']),
    "api/upload.py": frozenset(['app.services', 'app.services.errors', 'app.services.errors.ConflictError', 'app.services.errors.NotFoundError', 'app.services.errors.TooLargeError', 'app.services.external.storage', 'app.services.external.storage.cos_sts_configured', 'app.services.external.storage.get_storage_backend', 'app.services.upload', 'sqlalchemy.orm', 'sqlalchemy.orm.Session']),
    "api/users.py": frozenset(['sqlalchemy.orm', 'sqlalchemy.orm.Session']),
    "api/wechat.py": frozenset(['app.services.wechat.bind_code', 'app.services.wechat.bind_code.CODE_TTL_SECONDS', 'app.services.wechat.bind_code.issue_code', 'app.services.wechat.binding', 'app.services.wechat.binding.AlreadyBoundToOtherUser', 'app.services.wechat.binding.bind', 'app.services.wechat.binding.list_bindings', 'app.services.wechat.binding.resolve_user_id', 'app.services.wechat.binding.unbind', 'app.services.wechat.gateway', 'app.services.wechat.gateway.handle_message', 'app.services.wechat.gateway.verify_url', 'app.services.wechat.service', 'app.services.wechat.service.bind_by_code', 'app.services.wechat.service.find_memories', 'app.services.wechat.service.process_incoming', 'app.services.wechat.service.soft_delete_by_msg', 'sqlalchemy.orm', 'sqlalchemy.orm.Session']),
    "domain/memory/ledger.py": frozenset(['sqlalchemy', 'sqlalchemy.orm', 'sqlalchemy.orm.Session', 'sqlalchemy.select']),
    "domain/memory/purge.py": frozenset(['app.services', 'app.services.content_purge', 'app.services.content_purge.delete_dependent_rows', 'app.services.content_purge.purge_objects', 'app.services.content_purge.purge_vectors', 'app.services.sync_writes', 'sqlalchemy', 'sqlalchemy.delete', 'sqlalchemy.func', 'sqlalchemy.orm', 'sqlalchemy.orm.Session', 'sqlalchemy.select']),
    "domain/memory/read_model.py": frozenset(['app.services.profile_digest', 'app.services.profile_digest.build_agent_digest', 'sqlalchemy', 'sqlalchemy.func', 'sqlalchemy.orm', 'sqlalchemy.orm.Session', 'sqlalchemy.select']),
    "domain/person/service.py": frozenset(['sqlalchemy', 'sqlalchemy.orm', 'sqlalchemy.orm.Session', 'sqlalchemy.select']),
    "domain/profile/projection.py": frozenset(['app.services.profile_digest', 'app.services.profile_digest.DIGEST_MAX_CHARS', 'app.services.profile_digest.ProfileDigestOut', 'app.services.profile_digest.SECTIONS', 'app.services.profile_digest.build_agent_digest']),
    "domain/search/__init__.py": frozenset(['app.services.llm_ops.rerank', 'app.services.llm_ops.rerank.llm_rerank', 'sqlalchemy', 'sqlalchemy.select']),
    "domain/search/image.py": frozenset(['app.services.llm_ops', 'app.services.llm_ops.image_caption']),
    "domain/search/pg_fallback.py": frozenset(['sqlalchemy', 'sqlalchemy.String', 'sqlalchemy.cast', 'sqlalchemy.or_', 'sqlalchemy.select']),
    "domain/search/recall.py": frozenset(['app.services.external.media_url', 'app.services.external.media_url.content_urls', 'sqlalchemy', 'sqlalchemy.select']),
    "domain/search/recall_kernel.py": frozenset(['app.services.llm_ops.rerank', 'app.services.llm_ops.rerank.llm_rerank', 'sqlalchemy', 'sqlalchemy.select']),
    "domain/search/rewrite.py": frozenset(['app.services.llm_ops', 'app.services.llm_ops.rewrite_query', 'app.services.ner', 'app.services.ner.extract_entities']),
    "schemas/content.py": frozenset(['app.services.storage_keys', 'app.services.storage_keys.CONTENT_KEY_PATTERN']),
}

def _forbidden_imports(path: Path) -> frozenset[str]:
    """AST 解析所有 import 形态，返回命中的完整模块名（非顶层根）。

    覆盖（审判 P1-3：原实现只查 Import/ImportFrom，可被动态 import 绕过）：
      - import app.services.foo        → ast.Import.alias.name
      - from app.services import foo   → ast.ImportFrom.module
      - from app import services       → ImportFrom.module + alias 拼装
      - importlib.import_module("app.services.foo") / __import__("...")
      - getattr(importlib, "import_module")(...)  → 以常量字符串访问的变体
    相对导入（level>0）在 backend 内解析为 app.*，同样拼装检查。
    """
    tree = _parsed_tree(path)
    found: set[str] = set()

    def add(mod: str) -> None:
        if any(mod == r or mod.startswith(r + ".") for r in FORBIDDEN_ROOTS):
            found.add(mod)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:  # `from .services import x` → app.services
                base = "app." + base if base else "app"
            add(base)
            # `from app import services` → 父模块 app.services
            for alias in node.names:
                add(f"{base}.{alias.name}" if base else alias.name)
        elif isinstance(node, ast.Call):
            # 动态 import：import_module / __import__，含 getattr 变体
            # （审判 P1：getattr(importlib,'import_module')(...) 曾漏检）。
            fname = ""
            if isinstance(node.func, ast.Name):
                fname = node.func.id
            elif isinstance(node.func, ast.Attribute):
                fname = node.func.attr
            elif isinstance(node.func, ast.Call) and isinstance(node.func.func, ast.Name) \
                    and node.func.func.id == "getattr":
                # getattr(mod, 'import_module') → 取第二个常量参数
                if len(node.func.args) >= 2:
                    attr = node.func.args[1]
                    if isinstance(attr, ast.Constant) and isinstance(attr.value, str):
                        fname = attr.value
            if fname in {"import_module", "__import__"} and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    add(arg.value)
            # eval/exec 的常量字符串是源码片段，按「含禁用模块名」判定
            if fname in {"eval", "exec"} and node.args:
                arg = node.args[0]
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    for root in FORBIDDEN_ROOTS:
                        if root in arg.value:
                            found.add(root)
    return frozenset(found)


def _scan(root: Path) -> dict[str, frozenset[str]]:
    out: dict[str, frozenset[str]] = {}
    for path in sorted(_iter_py_files(root)):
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


def test_l3_rules_not_imported_by_lower_layers():
    """R4：业务规则在 L3(api/rules)，L0/L1 不得反向依赖（用户分层定义）。"""
    from app.api import rules as rules_mod  # 仅用于定位路径，不做运行时检查

    rules_path = Path(rules_mod.__file__).parent.relative_to(APP).as_posix()
    offenders = []
    for root in (APP / "domain", APP / "infra"):
        for path in root.rglob("*.py"):
            if "__pycache__" in path.parts:
                continue
            tree = _parsed_tree(path)
            for node in ast.walk(tree):
                hit = False
                if isinstance(node, ast.ImportFrom) and node.module:
                    hit = node.module.startswith("app.api.rules")
                elif isinstance(node, ast.Import):
                    hit = any(a.name.startswith("app.api.rules") for a in node.names)
                if hit:
                    offenders.append(path.relative_to(APP).as_posix())
    assert not offenders, (
        f"下层不得 import L3 规则层 {rules_path}/：{sorted(set(offenders))}"
    )


def test_baseline_is_exact_and_shrinks_only():
    """Ratchet：baseline 每条真实存在且精确；幽灵/漂移/新增都 FAIL。"""
    actual = _scan(APP)
    for path, mods in BASELINE.items():
        assert path in actual, f"baseline 幽灵条目（代码已修，请删掉）：{path}"
        assert actual[path] == mods, (
            f"baseline 漂移：{path} 期望 {sorted(mods)}，实际 {sorted(actual[path])}"
        )


# 审判 P2-1：原 SLICED_PORTS 断言只查 _scan() 结果，而 _scan 只收 FORBIDDEN_ROOTS
# （app.services 等）——app.domain.memory.ledger / person.service 根本不进扫描，
# 对那几条是永真断言（假防倒退）。拆成两类做真检查：
#   RETIRED_MODULES  = 已删除的模块：文件不得重建、全仓不得 import
#   L3_MUST_USE_PORT = 仍在的 domain 实现：L3 不得越过 port 直接 import
# 值 = (路径, 模块根)。包级删除（SearchPort）用目录路径 + 模块根，
# 这样 from app.services.rag.recall import ... 这类子模块倒退也能抓到（审判 P1-1）。
RETIRED_MODULES: dict[str, tuple[str, str]] = {
    "ConsentPort": ("app/services/consent.py", "app.services.consent"),
    "VaultPort": ("app/services/vault.py", "app.services.vault"),
    "ExportPort": ("app/services/export.py", "app.services.export"),
    "LifecyclePort": ("app/services/b6_ports.py", "app.services.b6_ports"),
    "CrisisPort": ("app/domain/crisis/record.py", "app.domain.crisis.record"),
    "EchoPort": ("app/services/echo.py", "app.services.echo"),
    "SearchPort": ("app/services/rag", "app.services.rag"),
}
# 值 = (具体模块, 被 port 接管的符号集)：父包 re-export 时按符号精确判定，
# 不误伤 `from app.domain.memory import unavailable_snapshot` 这类合法 L1 公共 API。
L3_MUST_USE_PORT: dict[str, tuple[str, frozenset[str]]] = {
    "MemoryPort": ("app.domain.memory.ledger", frozenset({"MemoryWritePort", "MemoryWriteResult"})),
    "PersonPort": ("app.domain.person.service", frozenset({"create_person", "list_persons", "soft_delete_person"})),
}
# 契约对齐型：实现留原层（L0），但 L3 必须走 Port 适配器，不得直调实现模块。
PORT_MUST_BE_USED: dict[str, str] = {
    "GuardPort": "app.services.llm_ops.output_guard",
    "TimelinePort": "app.services.events.timeline",
    "PersonaPort": "app.domain.persona.service",
}
assert set(RETIRED_MODULES) | set(L3_MUST_USE_PORT) | set(PORT_MUST_BE_USED) == set(SLICED_PORTS), (
    "SLICED_PORTS 每个端口必须归入 RETIRED_MODULES 或 L3_MUST_USE_PORT"
)


def _imports_module(path: Path, module: str, symbols: frozenset[str] = frozenset()) -> bool:
    """AST 查是否 import 指定模块，或其父包 re-export 了被 port 接管的符号。

    审判 P2-1 延伸：`from app.domain.person import create_person` 走父包 re-export，
    只查 `app.domain.person.service` 会漏；但 `from app.domain.person import
    PersonRuleError` 是合法 L1 公共 API——按符号精确判定，不误伤。
    """
    parent = module.rsplit(".", 1)[0] if "." in module else module
    # 目录扫描会碰到非 UTF-8 的文件（二进制缓存、遗留编码文件）；这类文件不可能是
    # Python 源码 import，跳过而不是让门禁崩溃——与 check_syntax 跳过已删文件同理。
    try:
        tree = _parsed_tree(path)
    except (UnicodeDecodeError, OSError):
        return False
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            if any(a.name == module or a.name.startswith(module + ".") for a in node.names):
                return True
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module == module or node.module.startswith(module + "."):
                return True
            if node.module == parent and any(a.name in symbols for a in node.names):
                return True  # 父包 re-export 了被 port 接管的符号 = 越界
    return False


def test_retired_modules_stay_deleted():
    """已删除的旧实现不得重建、不得被任何代码重新 import（含包的子模块）。"""
    source_files = [
        p for p in _iter_py_files(APP.parent) if "test_import_boundary" not in p.name
    ]
    for port, (rel, module) in RETIRED_MODULES.items():
        assert not (APP.parent / rel).exists(), f"{port} 的旧实现被重建：{rel}"
        offenders = [
            p.relative_to(APP.parent).as_posix()
            for p in source_files
            if _imports_module(p, module)
        ]
        assert not offenders, f"{port} 旧模块被重新 import：{offenders}"


def test_l3_uses_port_not_domain_impl():
    """L3 不得越过 port 直接 import 被接管的具体实现。"""
    for port, (module, symbols) in L3_MUST_USE_PORT.items():
        offenders = [
            p.relative_to(APP).as_posix()
            for p in API.rglob("*.py")
            if "__pycache__" not in p.parts and _imports_module(p, module, symbols)
        ]
        assert not offenders, f"{port} 已切片，L3 仍直调实现 {module}：{offenders}"


def test_l3_uses_guard_port_not_raw_impl():
    """PORT_MUST_BE_USED：L3 不得直调 Guard 原始实现（须走 L2 Port adapter）。"""
    # 已知例外：chat_helpers 从 persona.service import 静态角色卡常量
    # （DEFAULT_ROLE_ID / ROLE_CARD_OPTIONS），不是数据访问；数据访问由下方
    # test_l3_persona_uses_port_not_data_access 按符号精确拦。
    allowed_static = {
        "PersonaPort": {
            "api/chat_helpers.py": frozenset({"DEFAULT_ROLE_ID", "ROLE_CARD_OPTIONS"}),
        }
    }
    for port, module in PORT_MUST_BE_USED.items():
        offenders = []
        for p in API.rglob("*.py"):
            if "__pycache__" in p.parts:
                continue
            rel = p.relative_to(APP).as_posix()
            allowed_symbols = allowed_static.get(port, {}).get(rel, frozenset())
            if allowed_symbols:
                # 逐 import 节点核：该文件属端口模块的 import 必须全在白名单内
                tree = _parsed_tree(p)
                bad = False
                for node in ast.walk(tree):
                    if isinstance(node, ast.ImportFrom) and node.module and (
                        node.module == module or node.module.startswith(module + ".")
                    ):
                        if not all(a.name in allowed_symbols for a in node.names):
                            bad = True
                if not bad:
                    continue
            if _imports_module(p, module):
                offenders.append(rel)
        # 注意：测试模块里 patch 用字符串路径不算 import；这里只查真实 import。
        assert not offenders, f"{port} 已切片，L3 仍直调实现 {module}：{offenders}"


def test_l3_persona_uses_port_not_data_access():
    """PersonaPort 切片：L3 不得直调 snapshot_from_row/apply_update（数据访问）。"""
    banned = {"snapshot_from_row", "apply_update", "DbPersonaAdapter"}
    # 已知例外：chat.py 流式分支在后台线程自建 SessionLocal，无法 DI port，
    # 在线程内实例化 adapter 是设计约束（见 chat.py:311）。
    allowed = {"api/chat.py"}
    offenders = []
    for path in API.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        tree = _parsed_tree(path)
        for node in ast.walk(tree):
            rel = path.relative_to(APP).as_posix()
            if rel in allowed:
                continue
            if isinstance(node, ast.ImportFrom) and node.module and (
                node.module.startswith("app.domain.persona") or node.module.startswith("app.infra.persona")
            ):
                if any(a.name in banned for a in node.names):
                    offenders.append(rel)
    assert not offenders, f"PersonaPort 已切片，L3 仍直调数据访问：{offenders}"


def test_l3_timeline_uses_port_not_data_access():
    """TimelinePort 切片：L3 不得直调 get_timeline/get_timeline_page。"""
    banned = {"get_timeline", "get_timeline_page"}
    offenders = []
    for path in API.rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        tree = _parsed_tree(path)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith("app.services.events"):
                if any(a.name in banned for a in node.names):
                    offenders.append(path.relative_to(APP).as_posix())
    assert not offenders, f"TimelinePort 已切片，L3 仍直调数据访问：{offenders}"


def test_ports_never_import_sqlalchemy_or_db_models():
    """L2 契约不得依赖 SQLAlchemy / db 模型（No port may import SQLAlchemy）。"""
    offenders = []
    for path in (APP / "ports").rglob("*.py"):
        if "__pycache__" in path.parts:
            continue
        tree = _parsed_tree(path)
        for node in ast.walk(tree):
            bad = None
            if isinstance(node, ast.Import):
                bad = [a.name for a in node.names if a.name.startswith(("sqlalchemy", "app.db"))]
            elif isinstance(node, ast.ImportFrom) and node.module:
                bad = [node.module] if node.module.startswith(("sqlalchemy", "app.db")) else None
            if bad:
                offenders.append(f"{path.relative_to(APP).as_posix()}: {bad}")
    assert not offenders, f"L2 契约反向依赖数据层：{offenders}"
