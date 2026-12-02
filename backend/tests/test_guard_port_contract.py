"""GuardPort L2 contract test + 3 negative probes (design §3.4 rule 4).

契约修正：原 check_input/check_output → 4 态 GuardVerdict(handoff) 是幻想。
真实实现是 output_guard 的 screen_generated/rule_screen，返回 verdict dict。
现在 GuardVerdict 是单一真源（实现直接产出），__getitem__ 兼容既有 dict 消费。
"""
from __future__ import annotations

from app.infra.guard import OutputGuardAdapter
from app.ports.guard import GuardPort, GuardVerdict


def test_contract_shape():
    assert isinstance(OutputGuardAdapter(), GuardPort)
    v = GuardVerdict(passed=True, action="allow", detector="test")
    assert v["pass"] is True and v["detector"] == "test"
    assert v.as_dict()["pass"] is True


def test_screen_returns_verdict_type():
    v = OutputGuardAdapter().screen_generated("今天天气很好", deep=False)
    assert isinstance(v, GuardVerdict)
    assert v.passed is True


# ---- 3 negative probes -------------------------------------------------- #
def test_negative_empty_text_passes_cheaply():
    """空文本直接放行（detector=empty，不调 LLM）。"""
    v = OutputGuardAdapter().screen_generated("   ", deep=True)
    assert v.passed is True and v.detector == "empty"


def test_negative_rule_hit_rejects(monkeypatch):
    """规则层命中 reject → passed False（fail-safe 不误放行）。"""
    import app.infra.sensitive_words as sw

    monkeypatch.setattr(
        sw, "check_sensitive", lambda text: {"action": "reject", "matched": ["x"], "categories": ["x"]}
    )
    v = OutputGuardAdapter().rule_screen("任意文本")
    assert v.passed is False and v.action == "reject" and v.detector == "rule"


def test_negative_contract_has_no_imaginary_methods():
    """原契约的 check_input/check_output/handoff 必须已从契约消失。"""
    assert not hasattr(GuardPort, "check_input")
    assert not hasattr(GuardPort, "check_output")
    from app.ports.guard import GuardAction

    assert "handoff" not in GuardAction.__args__
    # 两条判定路的 action 取值域并集——rule_screen 放行时产出 "pass"（非 "allow"）
    assert {"allow", "pass", "mask", "reject"} <= set(GuardAction.__args__)


def test_negative_rule_pass_action_fits_contract(monkeypatch):
    """回归钉子：check_sensitive 的 'pass' 能装进 GuardVerdict 不炸。"""
    import app.infra.sensitive_words as sw

    monkeypatch.setattr(sw, "check_sensitive", lambda text: {"action": "pass"})
    v = OutputGuardAdapter().rule_screen("无害文本")
    assert v.passed is True and v.action == "pass"
