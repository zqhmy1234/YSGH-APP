"""MemoryPort: read model + two-phase write, three-state failures.

``MemorySnapshot`` is the only shape the agent may see; it never exposes ORM
rows. ``unavailable`` means storage is down; ``insufficient_data`` means the
user has no memories yet. They are never both an empty list.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol, runtime_checkable

MemoryStatus = Literal["ok", "insufficient_data", "unavailable"]
WriteState = Literal["draft", "committed", "rejected", "conflict", "unavailable"]


@dataclass(frozen=True)
class NarrativeEpisode:
    entry_id: str
    text: str
    evidence: tuple[str, ...] = ()
    valid_from: str = ""
    story_arc: str = ""


@dataclass(frozen=True)
class Correction:
    target_type: str
    target_id: str
    field: str
    value: str


@dataclass(frozen=True)
class MemorySnapshot:
    # ``user_id`` is the account boundary. The old V3 ``person_id`` name was
    # ambiguous (it sometimes meant the account, sometimes a family member) and
    # is deliberately not part of the canonical port.
    user_id: str
    status: MemoryStatus
    narrative: tuple[NarrativeEpisode, ...] = ()
    corrections: tuple[Correction, ...] = ()
    digest: dict | None = None
    asset_index: tuple[dict, ...] = ()
    note: str = field(default="")


@dataclass(frozen=True)
class WriteReceipt:
    state: WriteState
    entry_id: str = ""
    reason: str = ""
    idempotent: bool = False


@runtime_checkable
class MemoryPort(Protocol):
    """Canonical memory contract (corrected 2026-11-25).

    §3.2's ``propose/commit/purge`` two-phase protocol never existed in code —
    the real write path is a single idempotent dual-write (old authoritative +
    optional shadow), and purge is an account-lifecycle concern owned by
    LifecyclePort. This contract follows the implemented capability instead of
    inventing a protocol to match a drawing.
    """

    def read(self, user_id: str) -> MemorySnapshot: ...

    def write(
        self,
        user_id: str,
        *,
        text: str,
        evidence: tuple[dict, ...],
        idempotency_key: str,
        summary: str = "",
        kind: str = "episode",
    ) -> WriteReceipt: ...
