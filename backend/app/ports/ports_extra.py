"""The remaining L2 protocols: timeline/ingest/consent/vault/lifecycle/export/persona/eval.

They are declared here as one frozen contract file so the 15-port count has a
single place to audit. Implementations appear only when the corresponding
domain task lands; calling an unimplemented port is an explicit
``PortUnavailable``, never a fake success.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable


class PortUnavailable(RuntimeError):
    pass


@dataclass(frozen=True)
class TimelinePage:
    status: Literal["ok", "empty", "unavailable"]
    items: tuple[dict, ...] = ()
    next_cursor: str = ""


@runtime_checkable
class TimelinePort(Protocol):
    def page(self, user_id: str, *, cursor: str = "", limit: int = 20) -> TimelinePage: ...


@dataclass(frozen=True)
class IngestJob:
    job_id: str
    status: Literal["queued", "running", "partial", "done", "failed"]
    total: int = 0
    done: int = 0


@runtime_checkable
class IngestPort(Protocol):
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


@runtime_checkable
class LifecyclePort(Protocol):
    def request_delete(self, user_id: str) -> str: ...

    def purge_status(self, request_id: str) -> Literal["scheduled", "purging", "done", "failed"]: ...


@dataclass(frozen=True)
class ExportPage:
    status: Literal["ok", "truncated", "failed"]
    cursor: str = ""
    items: tuple[dict, ...] = field(default_factory=tuple)


@runtime_checkable
class ExportPort(Protocol):
    def page(self, user_id: str, *, cursor: str = "") -> ExportPage: ...


@runtime_checkable
class PersonaPort(Protocol):
    def snapshot(self, user_id: str) -> dict[str, Any]: ...

    def set_active(self, user_id: str, role_id: str) -> int: ...


@runtime_checkable
class EvalPort(Protocol):
    def run(self, dataset: str) -> Literal["pass", "warn", "fail", "unavailable"]: ...
