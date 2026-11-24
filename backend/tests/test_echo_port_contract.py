"""EchoPort L2 contract test + 3 negative probes (design §3.4 rule 4).

The §3.2 EchoCandidate/EchoResult DTOs were design fiction — the real API
returns a 7-field dict (EchoTodayOut) or None. Contract follows reality.
Safety: peek() never writes EchoHistory or consumes the daily quota.
"""
from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from app.api.rules.echo import get_today_echo, peek_today_echo
from app.infra.echo_port import DbEchoAdapter, get_echo_port
from app.ports.echo import EchoPort

pytestmark = pytest.mark.integration


def _last_year_content(db, user_id: str):
    from app.db.models import Content

    c = Content(
        id=str(uuid.uuid4()), user_id=user_id, content_type="text", text="去年的今天",
        taken_at=datetime.now(UTC) - timedelta(days=365),
        sensitive_status="正常", status="done",
    )
    db.add(c)
    db.commit()
    return c


def test_adapter_implements_contract(db_user):
    db, _ = db_user
    assert isinstance(get_echo_port(db), EchoPort)


def test_preference_roundtrip(db_user):
    db, user = db_user
    port = DbEchoAdapter(db)
    pref = port.get_preference(str(user.id))
    assert "enabled" in pref and "max_per_day" in pref
    updated = port.set_preference(str(user.id), {"max_per_day": 0})
    assert updated["max_per_day"] == 0
    assert port.get_preference(str(user.id))["max_per_day"] == 0


# ---- 3 negative probes -------------------------------------------------- #
def test_negative_disabled_returns_none(db_user):
    """负向探针1：max_per_day=0（关闭）→ today/peek 都返回 None。"""
    db, user = db_user
    uid = str(user.id)
    _last_year_content(db, uid)
    port = DbEchoAdapter(db)
    port.set_preference(uid, {"max_per_day": 0})
    assert get_today_echo(db, uid) is None
    assert peek_today_echo(db, uid) is None


def test_negative_peek_has_no_side_effect(db_user):
    """负向探针2：peek 不写 EchoHistory、不消耗当天名额。"""
    from app.db.models import EchoHistory
    from sqlalchemy import func, select

    db, user = db_user
    uid = str(user.id)
    _last_year_content(db, uid)
    port = DbEchoAdapter(db)
    n_before = db.scalar(select(func.count()).select_from(EchoHistory).where(EchoHistory.user_id == uid))
    result = peek_today_echo(db, uid)
    n_after = db.scalar(select(func.count()).select_from(EchoHistory).where(EchoHistory.user_id == uid))
    assert n_after == n_before, "peek 写了展示记录"
    if result is not None:
        # peek 后 today 仍应能选出候选（名额没被消耗）
        assert get_today_echo(db, uid) is not None


def test_negative_role_not_implemented():
    """负向探针3：B8 角色可见未实现——契约与规则均不提供 role 判定（不假装）。"""
    from app.ports.echo import EchoPort

    assert not hasattr(EchoPort, "today"), "today 是 L3 判定编排，不应在 Port 契约"
    assert not hasattr(EchoPort, "peek"), "peek 是 L3 判定编排，不应在 Port 契约"
    import inspect

    assert "role" not in inspect.signature(get_today_echo).parameters
    assert "role" not in inspect.signature(peek_today_echo).parameters
