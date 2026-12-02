"""PersonaPort L2 contract test + 3 negative probes.

原契约 snapshot()->dict / set_active()->int 是幻想——真实是完整三道选择题+
角色卡的 update 路径。修契约对齐 PersonaSnapshot + update(patch)，
关系段落渲染上移 L3 api/rules/persona.py。
"""
from __future__ import annotations

import pytest
from app.api.rules.persona import relationship_note
from app.domain.persona import PersonaUpdate, RelationshipChoices
from app.infra.persona import DbPersonaAdapter
from app.ports.persona import PersonaPort


def test_contract_shape():
    assert isinstance(DbPersonaAdapter(None), PersonaPort)
    patch = PersonaUpdate(role_id="gentle-friend", initiative=1, density=2, advice_bias=0)
    assert patch.role_id == "gentle-friend"


# ---- 3 negative probes -------------------------------------------------- #
def test_negative_default_snapshot(db_user):
    """无记录 → 默认快照（source=default, version=0），不 404。"""
    db, user = db_user
    snap = DbPersonaAdapter(db).snapshot(str(user.id))
    assert snap.source == "default" and snap.version == 0
    assert snap.role_id == "gentle-friend"


def test_negative_update_bumps_version(db_user):
    """写一次 version+1，读回一致；extra 字段被 schema 拒。"""
    from pydantic import ValidationError

    db, user = db_user
    uid = str(user.id)
    port = DbPersonaAdapter(db)
    patch = PersonaUpdate(role_id="gentle-friend", initiative=2, density=0, advice_bias=1)
    snap = port.update(uid, patch)
    assert snap.version == 1 and snap.source == "user"
    assert port.snapshot(uid).choices == RelationshipChoices(initiative=2, density=0, advice_bias=1)
    with pytest.raises(ValidationError):
        PersonaUpdate(bogus_field=1)


def test_negative_role_and_rules():
    """契约无 set_active；关系段落由 L3 规则产出（非端口方法）。"""
    assert not hasattr(PersonaPort, "set_active")
    note = relationship_note(RelationshipChoices(initiative=1, density=1, advice_bias=1))
    assert note.startswith("这一次，") and len(note) > 20


@pytest.mark.parametrize("field", ["initiative", "density", "advice_bias"])
def test_negative_each_question_rendered_verbatim(field):
    """三道题各自选中的整句必须原样进关系段落（不是 0/1/2 数字）。"""
    from app.domain.persona import RELATIONSHIP_QUESTIONS

    idx = {"initiative": 0, "density": 1, "advice_bias": 2}[field]
    for position in (0, 1, 2):
        kwargs = {"initiative": 1, "density": 1, "advice_bias": 1}
        kwargs[field] = position
        note = relationship_note(RelationshipChoices(**kwargs))
        chosen = RELATIONSHIP_QUESTIONS[idx]["options"][position]
        assert chosen in note, f"{field}={position} 的整句未进段落"
        assert str(position) not in note.split("这一次，")[1][:20]  # 段首不出现裸数字
