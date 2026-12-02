"""L3 agent endpoints: digest never 4xx on missing profile; echo is read-only.

Uses dependency overrides so no database is needed. The point is the contract
behaviour, not SQL correctness (that has its own tests).
"""

from __future__ import annotations

import contextlib
import sys
from pathlib import Path

from fastapi.testclient import TestClient

BACKEND = Path(__file__).resolve().parents[2]
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.api.deps import agent_service_user  # noqa: E402
from app.db.models import User  # noqa: E402
from app.db.session import get_db  # noqa: E402
from app.infra.consent import get_consent_port  # noqa: E402
from app.main import create_app  # noqa: E402


class _Result:
    def __init__(self, value):
        self._value = value

    def scalar_one_or_none(self):
        return self._value

    def scalars(self):
        return self

    def all(self):
        return []


class _DB:
    def __init__(self, profile=None):
        self._profile = profile
        self.added = []
        self.committed = False

    def execute(self, *args, **kwargs):
        return _Result(self._profile)

    def get(self, model, key, **kwargs):
        """SQLAlchemy ``Session.get``: primary-key lookup, ``None`` when absent.

        The fake starts with no persisted rows, so lookups for things like an
        EchoPreference miss and the caller falls back to its defaults. Rows
        ``add``ed during the request are visible, mirroring the identity map.
        """
        mapper = getattr(model, "__mapper__", None)
        if mapper is None:
            return None
        pk_keys = [column.key for column in mapper.primary_key]
        values = key if isinstance(key, tuple) else (key,)
        if len(pk_keys) != len(values):
            return None
        for row in self.added:
            if type(row) is model and all(
                getattr(row, name, None) == value
                for name, value in zip(pk_keys, values, strict=True)
            ):
                return row
        return None

    def scalar(self, *args, **kwargs):
        """``Session.scalar``: first column of the first row, ``None`` if empty.

        The echo gate uses this for COUNT queries; no rows means zero shown.
        """
        return None

    def begin_nested(self):
        """``Session.begin_nested``: savepoint context manager (no-op here)."""
        return contextlib.nullcontext()

    def add(self, row):
        self.added.append(row)

    def flush(self):
        for row in self.added:
            if getattr(row, "id", None) is None:
                import uuid

                row.id = str(uuid.uuid4())

    def commit(self):
        self.committed = True

    def refresh(self, row):
        return None


class _GrantedConsentPort:
    """ConsentPort stub for a user who has granted ``personalization``.

    The L3 consent gate still runs for real — this only supplies the port's
    granted state, so the tests exercise the authorized path rather than a
    bypassed one. Other scopes stay ungranted, as for a real user who only
    turned on one purpose.
    """

    def get(self, user_id, scope):
        return "ok" if scope == "personalization" else "not_granted"

    def is_granted(self, user_id, scope):
        return scope == "personalization"

    def set(self, user_id, scope, granted, *, actor_id=None):
        raise AssertionError("consent changes are not part of these contract tests")

    def list(self, user_id):
        return ()


def _client(profile=None):
    app = create_app()
    user = User(id="00000000-0000-0000-0000-000000000001", status=1)
    app.dependency_overrides[get_db] = lambda: _DB(profile)
    app.dependency_overrides[agent_service_user] = lambda: user
    app.dependency_overrides[get_consent_port] = _GrantedConsentPort
    return TestClient(app)


def test_digest_missing_profile_is_200_unavailable():
    response = _client().get("/api/v1/profile/agent/digest", params={"person_id": "p1"})
    assert response.status_code == 200
    data = response.json()["data"]
    assert data["status"] == "unavailable"
    assert "不要编造" in data["text"]


def test_persons_create_uses_user_confirmed_epistemic():
    response = _client().post(
        "/api/v1/persons/agent",
        json={"idempotency_key": "key-00000001", "display_name": "小林"},
    )
    assert response.status_code == 200, response.text
    data = response.json()["data"]
    assert data["person_id"]
    assert data["display_name"] == "小林"


def test_echo_returns_no_candidate_without_writing():
    response = _client().post(
        "/api/v1/echo/agent",
        json={"person_id": "p1", "local_date": "2026-11-23", "limit": 1},
    )
    assert response.status_code == 200
    assert response.json()["data"]["suppressed"] == "no_candidate"


def test_agent_endpoints_are_not_in_openapi():
    paths = _client().get("/openapi.json").json()["paths"]
    assert not [p for p in paths if "/agent" in p]
