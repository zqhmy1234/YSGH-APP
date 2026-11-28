"""Backend L2 ports (17 total, plan §3.2 + A1 收编).

Ports are Protocol-only; DTOs live in ``shared/contracts`` or in the domain's
frozen dataclasses. Implementations live in ``app.infra`` and are injected at
the L3 boundary. No port may import SQLAlchemy, Qdrant, httpx or Redis.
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
    EvalPort,
    ExportPort,
    IngestPort,
    LifecyclePort,
    VaultPort,
)
from .profile import ProfileDigestPort
from .search import SearchPort
from .storage import StoragePort
from .timeline import TimelinePort

# The 17 protocols (the read-model DTOs are not counted as ports).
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
    "ProfileDigestPort",
    "GuardPort",
    "CrisisPort",
    "PersonPort",
    "PersonaPort",
    "EvalPort",
    "StoragePort",
    "FileIntakePort",
)

__all__ = [
    "ConsentPort",
    "CrisisPort",
    "EchoPort",
    "EvalPort",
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
    "ProfileDigestPort",
    "SearchPort",
    "StoragePort",
    "TimelinePort",
    "VaultPort",
    "PORTS",
]
