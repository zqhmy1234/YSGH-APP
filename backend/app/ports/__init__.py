"""Backend L2 ports (15 total, plan §3.2 + A1 收编).

Ports are Protocol-only; DTOs live in ``shared/contracts`` or in the domain's
frozen dataclasses. Implementations live in ``app.infra`` and are injected at
the L3 boundary. No port may import SQLAlchemy, Qdrant, httpx or Redis.

2026-12-01 边界修复：删除两个死协议——ProfileDigestPort（无任何实现，L3 仍直调
build_agent_digest）与 EvalPort（零实现零消费方）。端口清单是棘轮，数量随真实
契约走，不保留"永不可能满足"的假契约。
"""

from .crisis import CrisisPort
from .echo import EchoPort
from .file_intake import FileIntakePort, IntakeReceipt
from .guard import GuardPort
from .memory import MemoryPort, MemorySnapshot
from .person import PersonPort
from .persona import PersonaPort
from .ports_extra import (
    ConsentPort,
    ExportPort,
    IngestPort,
    LifecyclePort,
    VaultPort,
)
from .search import SearchPort
from .storage import StoragePort
from .timeline import TimelinePort

# The 15 protocols (the read-model DTOs are not counted as ports).
PORTS = (
    "SearchPort",
    "TimelinePort",
    "IngestPort",
    "EchoPort",
    "MemoryPort",
    "ConsentPort",
    "VaultPort",
    "LifecyclePort",
    "ExportPort",
    "GuardPort",
    "CrisisPort",
    "PersonPort",
    "PersonaPort",
    "StoragePort",
    "FileIntakePort",
)

__all__ = [
    "ConsentPort",
    "CrisisPort",
    "EchoPort",
    "ExportPort",
    "FileIntakePort",
    "GuardPort",
    "IngestPort",
    "IntakeReceipt",
    "LifecyclePort",
    "MemoryPort",
    "MemorySnapshot",
    "PersonPort",
    "PersonaPort",
    "SearchPort",
    "StoragePort",
    "TimelinePort",
    "VaultPort",
    "PORTS",
]
