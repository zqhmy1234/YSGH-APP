"""The remaining L2 protocols: ingest(deprecated)/consent/vault/lifecycle/export.
(timeline + persona 已独立为 ports/timeline.py / ports/persona.py；经 ports/__init__.py 导出。
 EvalPort 已于 2026-12-01 删除——零实现零消费方，不留死协议。)

They are declared here as one frozen contract file so the port count has a
single place to audit. Implementations appear only when the corresponding
domain task lands; calling an unimplemented port is an explicit
``PortUnavailable``, never a fake success.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable


class PortUnavailable(RuntimeError):
    pass


# TimelinePort 已独立到 ports/timeline.py（2026-11-25 切片 12），请从 ports/__init__.py 或新模块导入。


# --- ingest：未实现的幻想契约（2026-11-25 审计结论，保留占位但禁止使用）---- #
# 原契约 enqueue(user_id, items: list[dict]) -> IngestJob 全仓零调用方，且字段
# 与真实实现全对不上：
#   - 真实入队是 core/queue.py 的通用 RQ 原语（enqueue_high/low/unique/idempotent），
#     按 func+key 单条入队，不存在"批量 items"入口；
#   - 真实状态是 RQ 的 queued/started/finished/failed/deferred/scheduled，
#     契约里的 "partial" 不存在；
#   - 进度 DTO 各场景不同：classify 用 ClassifyJobOut(result/error)、profile 用
#     ProfileRebuildStatusOut（8 字段批次进度）、contents/wechat 无进度端点。
#     "IngestJob(total/done)" 不是任何一方的真源。
# 决策：不造假 Port 薄壳包住 core/queue.py（L0 基础设施原语，不需可替换性）。
# 以下符号仅为历史兼容保留，新代码禁止使用；真正要入队请直接用 app.core.queue。
@dataclass(frozen=True)
class IngestJob:
    job_id: str
    status: Literal["queued", "running", "partial", "done", "failed"]
    total: int = 0
    done: int = 0


@runtime_checkable
class IngestPort(Protocol):
    """DEPRECATED — 未实现，勿用。真实能力见 app.core.queue。"""
    def enqueue(self, user_id: str, items: list[dict]) -> IngestJob: ...

    def progress(self, job_id: str) -> IngestJob: ...


# --- consent contract (L2, slice 1) --------------------------------------- #
ConsentState = Literal["ok", "not_granted", "revoked"]

# 用途白名单单一真源：契约层持有，infra 与 schema 都从这里引用，
# 避免 schema → service 的反向依赖（L3 只认 L2）。
CONSENT_SCOPES: dict[str, str] = {
    "model_training": "用我的内容训练或微调模型",
    "family_share": "允许家庭成员查看我共享的内容",
    "support_access": "允许客服在工单中调阅我的记录",
    "personalization": "用我的内容做个性化推荐与画像",
    "research_analysis": "用于匿名统计分析或产品研究",
}
VALID_CONSENT_SCOPES = frozenset(CONSENT_SCOPES)


@dataclass(frozen=True)
class ConsentGrantView:
    """L3 可见的授权视图：不暴露 infra 的 ORM 行。"""
    scope: str
    label: str
    state: ConsentState
    granted: bool
    updated_at: Any = None


@runtime_checkable
class ConsentPort(Protocol):
    def get(self, user_id: str, scope: str) -> ConsentState: ...

    def is_granted(self, user_id: str, scope: str) -> bool: ...

    def set(self, user_id: str, scope: str, granted: bool) -> ConsentGrantView: ...

    def list(self, user_id: str) -> tuple[ConsentGrantView, ...]: ...


# --- vault contract (L2, slice 2) ----------------------------------------- #
# 原 §3.2 写的是账号级 lock(user_id)，与 B6 拍板的「一条条锁」不符——按真实
# 实现与 trust API 修正为内容级 5 方法；账号级锁不提供（不伪造可用）。
@dataclass(frozen=True)
class VaultItemView:
    content_id: str
    created_at: str
    note: str = ""
    granted_roles: tuple[str, ...] = ()


@runtime_checkable
class VaultPort(Protocol):
    def lock(self, user_id: str, content_id: str, *, note: str | None = None) -> dict: ...

    def unlock(
        self, user_id: str, content_id: str, key: str
    ) -> Literal["ok", "wrong_key", "not_locked", "unavailable"]: ...

    def token(self, user_id: str, content_id: str) -> str: ...

    def locked_ids(self, user_id: str) -> frozenset[str]: ...

    def list(self, user_id: str, *, limit: int = 100) -> tuple[VaultItemView, ...]: ...


# --- lifecycle contract (L2, slice 4) ------------------------------------- #
# 原 §3.2 契约 request_delete()->str / purge_status(request_id) 与实现错配：
# 真实实现按 user_id 操作，且 L3 需要 receipt.warnings 做 410/409/500 映射，
# 压成 str/bool 会丢失信息（审判同款契约谎言）。改为结构化 receipt。
@dataclass(frozen=True)
class LifecycleReceipt:
    status: Literal["done", "failed"]
    warnings: tuple[str, ...] = ()
    undo_until: Any = None
    restored: bool = False

    def ok(self) -> bool:
        return self.status == "done"


@runtime_checkable
class LifecyclePort(Protocol):
    def request_delete(self, user_id: str) -> LifecycleReceipt: ...

    def restore(self, user_id: str) -> LifecycleReceipt: ...

    def purge_status(self, user_id: str) -> Literal["scheduled", "purging", "done", "failed"]: ...


# --- export contract (L2, slice 3) ---------------------------------------- #
# 原 §3.2 的 ExportPage(status/cursor/items) 与实际全量导出负载结构不符：
# build_export_payload 返回 contents/events/profile/corrections/memory/persons
# 六段 + truncated/next_cursor。按真实能力修正为 ExportPayload DTO。
# build_export_zip 是纯函数（收 payload → bytes，无 DB/外部依赖），不属于端口，
# L3 直接调用即可。
@dataclass(frozen=True)
class ExportPayload:
    schema_version: str
    exported_at: str
    user_id_hashed: str
    contents: tuple[dict, ...] = ()
    events: tuple[dict, ...] = ()
    profile: dict = field(default_factory=dict)
    corrections: tuple[dict, ...] = ()
    memory: tuple[dict, ...] = ()
    persons: tuple[dict, ...] = ()
    truncated: bool = False
    next_cursor: str = ""

    def as_dict(self) -> dict:
        """转回 L3 既有 API shape（zip 纯函数与 JSON 响应都吃这个结构）。"""
        return {
            "schema_version": self.schema_version,
            "exported_at": self.exported_at,
            "user_id_hashed": self.user_id_hashed,
            "contents": list(self.contents),
            "events": list(self.events),
            "profile": self.profile,
            "corrections": list(self.corrections),
            "memory": list(self.memory),
            "persons": list(self.persons),
            "truncated": self.truncated,
            "next_cursor": self.next_cursor,
        }


# 导入负载的纯结构校验（无 DB/IO，L2 契约层；api 与 services 共用）。
# 2026-11-25 功能清单第 16 项：导入端点需先校验再调 port。
IMPORT_SCHEMA_VERSION = "1.0"
IMPORT_SECTIONS = ("contents", "events", "profile", "corrections", "memory", "persons")


def validate_import_payload(payload: Any) -> tuple[bool, str]:
    """只认本系统 schema_version=1.0 的六段导出负载。"""
    if not isinstance(payload, dict):
        return False, "payload 必须是 JSON 对象"
    if payload.get("schema_version") != IMPORT_SCHEMA_VERSION:
        return False, f"不支持的 schema_version（仅接受 {IMPORT_SCHEMA_VERSION}）"
    missing = [sec for sec in IMPORT_SECTIONS if sec not in payload]
    if missing:
        return False, f"导出段缺失：{missing}"
    for sec in IMPORT_SECTIONS:
        expected = dict if sec == "profile" else list
        if not isinstance(payload[sec], expected):
            return False, f"{sec} 段类型错误（应为 {expected.__name__}）"
    return True, ""


@runtime_checkable
class ExportPort(Protocol):
    def payload(
        self, user_id: str, *, cursor: str = "", include_media_links: bool = False
    ) -> ExportPayload: ...

    def import_payload(self, user_id: str, payload: dict) -> dict:
        """导入本系统导出的 payload（2026-11-25 功能清单第 16 项）；幂等、整批事务。"""
        ...


# PersonaPort 已独立到 ports/persona.py（2026-11-25 切片 11），请从 ports/__init__.py 或新模块导入。

# EvalPort 已删除（2026-12-01）：原契约 run(dataset)->pass/warn/fail/unavailable
# 全仓零实现、零调用方，只被 ports/__init__.py re-export。留着一个永远无法
# 满足的协议等于假契约，按「不留死协议」直接移除；真要做评测请另立有消费方的契约。
