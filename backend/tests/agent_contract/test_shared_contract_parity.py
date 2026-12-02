"""shared/contracts must match the backend FastAPI schemas field-for-field.

If either side adds/removes a field, the agent and backend wire shapes diverge
silently. This is the single guard; it fails loudly rather than letting the
adapter parse a subset and drop the new field.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from app.ports.person_relations import (  # noqa: E402
    CLOSENESS_MAX,
    CLOSENESS_MIN,
    MAX_PHASE_EVENTS,
    MAX_TYPE_LABEL,
    ORIGIN_DEFAULT,
    SIDE_DEFAULT,
    UNEVALUATED,
)
from app.schemas.agent_digest import (  # noqa: E402
    AgentDigestOut,
    AgentDigestSection,
    EchoAgentCandidate,
    EchoAgentRequest,
    EchoAgentResponse,
    PersonAgentCreate,
    PersonAgentOut,
)

from shared.contracts.agent_api import (  # noqa: E402
    AgentDigest,
    AgentEchoCandidate,
    AgentEchoRequest,
    AgentEchoResponse,
    AgentPerson,
    AgentPersonCreate,
)


def _fields(model) -> set[str]:
    return set(model.model_fields)


def test_digest_shapes_match():
    assert _fields(AgentDigest) == _fields(AgentDigestOut)
    assert _fields(AgentDigest) >= {"status", "text", "chars"}


def test_digest_section_matches():
    assert _fields(AgentDigestSection) == {"name", "text"}


SIX_DIMENSION_FIELDS: frozenset[str] = frozenset({
    "kin_term",
    "origin",
    "type_label",
    "closeness",
    "closeness_overridden",
    "generation_delta",
    "rank",
    "side",
    "exchange",
    "phase_state",
    "phase_events",
    "valid_from",
    "valid_to",
})


def _constraint(field, attr: str):
    """从 pydantic FieldInfo.metadata 取 annotated_types 约束值。"""
    for item in field.metadata:
        value = getattr(item, attr, None)
        if value is not None:
            return value
    return None


def test_person_shapes_match():
    assert _fields(PersonAgentCreate) == _fields(AgentPersonCreate)
    assert _fields(PersonAgentOut) == _fields(AgentPerson)
    assert SIX_DIMENSION_FIELDS <= _fields(PersonAgentCreate)
    assert SIX_DIMENSION_FIELDS <= _fields(AgentPersonCreate)
    assert SIX_DIMENSION_FIELDS <= _fields(PersonAgentOut)
    assert SIX_DIMENSION_FIELDS <= _fields(AgentPerson)


def test_person_wire_limits_match_ports_single_source():
    """shared 侧刻意不 import backend/app；用本测试锁住四处硬编码常量与 ports 一致。"""
    for model in (PersonAgentCreate, AgentPersonCreate):
        fields = model.model_fields
        assert _constraint(fields["type_label"], "max_length") == MAX_TYPE_LABEL
        assert _constraint(fields["phase_events"], "max_length") == MAX_PHASE_EVENTS
        assert _constraint(fields["closeness"], "ge") == CLOSENESS_MIN
        assert _constraint(fields["closeness"], "le") == CLOSENESS_MAX
        assert fields["origin"].default == ORIGIN_DEFAULT
        assert fields["side"].default == SIDE_DEFAULT
    for model in (PersonAgentOut, AgentPerson):
        assert model.model_fields["effective_state"].default == UNEVALUATED


def test_echo_shapes_match():
    assert _fields(EchoAgentRequest) == _fields(AgentEchoRequest)
    assert _fields(EchoAgentCandidate) == _fields(AgentEchoCandidate)
    assert _fields(EchoAgentResponse) == _fields(AgentEchoResponse)
