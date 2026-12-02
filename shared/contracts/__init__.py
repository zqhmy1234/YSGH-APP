"""Frozen DTOs shared by backend and agent over HTTP.

These models are intentionally dependency-light (pydantic only). They describe
the wire shape of the six agent-facing backend endpoints and the five provider
ports. Neither side may import the other's implementation modules.

Plan reference: docs/harness/目标Harness设计_v2.md §2, §4.
"""

from .agent_api import (
    AgentContentCreate,
    AgentContentDelete,
    AgentDigest,
    AgentDigestStatus,
    AgentEchoCandidate,
    AgentEchoRequest,
    AgentEchoResponse,
    AgentEventHit,
    AgentEventHitsQuery,
    AgentEventHitsResponse,
    AgentPerson,
    AgentPersonCreate,
    AgentPersonList,
    AgentSearchHit,
    AgentSearchQuery,
    AgentSearchResponse,
    AgentSearchTrace,
)
from .envelope import AgentEnvelope, AgentError

__all__ = [
    "AgentContentCreate",
    "AgentContentDelete",
    "AgentDigest",
    "AgentDigestStatus",
    "AgentEchoCandidate",
    "AgentEchoRequest",
    "AgentEchoResponse",
    "AgentEnvelope",
    "AgentError",
    "AgentEventHit",
    "AgentEventHitsQuery",
    "AgentEventHitsResponse",
    "AgentPerson",
    "AgentPersonCreate",
    "AgentPersonList",
    "AgentSearchHit",
    "AgentSearchQuery",
    "AgentSearchResponse",
    "AgentSearchTrace",
]
