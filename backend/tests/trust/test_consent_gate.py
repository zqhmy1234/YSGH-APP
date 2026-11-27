"""用途授权统一 gate 测试（功能清单第 16 项 · 五项全上线）。"""

from __future__ import annotations

from app.domain.trust.consent_gate import SCOPE_STATUS, all_for_user, evaluate
from app.ports.ports_extra import CONSENT_SCOPES


class FakePort:
    def __init__(self, granted: set[str]):
        self.granted = granted
    def is_granted(self, user_id, scope):
        return scope in self.granted
    def get(self, user_id, scope):
        return "ok" if scope in self.granted else "not_granted"


def test_all_five_scopes_are_declared_and_have_status():
    """五项 scope 全部声明、全部有明确接通状态（不留沉默空白）。"""
    assert set(CONSENT_SCOPES) == set(SCOPE_STATUS)
    assert len(CONSENT_SCOPES) == 5


def test_personalization_is_enforced():
    port = FakePort({"personalization"})
    d = evaluate(port, "u1", "personalization")
    assert d.enforced is True and d.granted is True and d.reason == ""


def test_ungranted_enforced_scope_returns_reason():
    port = FakePort(set())
    d = evaluate(port, "u1", "personalization")
    assert d.enforced is True and d.granted is False
    assert d.reason == "consent_not_granted"


def test_preliminary_scopes_report_honest_not_enforced():
    """无消费方的 scope 诚实报 enforced=False，不假装在管。"""
    port = FakePort({"model_training", "family_share"})
    for scope in ("model_training", "family_share", "support_access", "research_analysis"):
        d = evaluate(port, "u1", scope)
        assert d.enforced is False
        assert d.reason == ""


def test_unknown_scope_is_rejected():
    d = evaluate(FakePort(set()), "u1", "not_a_scope")
    assert d.reason == "unknown_scope" and d.granted is False


def test_all_for_user_covers_all_five():
    decisions = all_for_user(FakePort({"personalization"}), "u1")
    assert len(decisions) == 5
    assert {d.scope for d in decisions} == set(CONSENT_SCOPES)
