"""T02 零 DB 单测：persons 表 13 个新列的元数据（类型/nullable/default）与老列不受影响。

只读 SQLAlchemy ``__table__.columns``，不连数据库、不建表、不跑迁移。
列定义真源：增量架构 §1.1；迁移策略：§1.4。
"""

from __future__ import annotations

import importlib

import pytest
from app.db.models.person import Person
from sqlalchemy import Boolean, Date, SmallInteger, String
from sqlalchemy.dialects.postgresql import JSONB

# 架构 §1.1 的 13 列
NEW_COLUMNS: tuple[str, ...] = (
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
    "kin_term",
    "valid_from",
    "valid_to",
)
OLD_COLUMNS: tuple[str, ...] = (
    "id",
    "user_id",
    "display_name",
    "name_norm",
    "relation",
    "birth_date",
    "notes",
    "source",
    "confidence",
    "epistemic",
    "created_at",
    "updated_at",
    "deleted_at",
)


def _column(name: str):
    """从 Person 表元数据取列；缺列时断言失败信息直接指向列名。"""
    assert name in Person.__table__.columns, f"persons 表缺少列 {name}"
    return Person.__table__.columns[name]


def test_all_13_new_columns_exist():
    assert len(NEW_COLUMNS) == 13
    assert set(NEW_COLUMNS) <= set(Person.__table__.columns.keys())


@pytest.mark.parametrize(
    ("name", "expected_type", "length", "nullable"),
    [
        ("origin", String, 24, False),
        ("type_label", JSONB, None, True),
        ("closeness", SmallInteger, None, True),
        ("closeness_overridden", Boolean, None, False),
        ("generation_delta", SmallInteger, None, False),
        ("rank", String, 16, True),
        ("side", String, 16, False),
        ("exchange", JSONB, None, True),
        ("phase_state", JSONB, None, True),
        ("phase_events", JSONB, None, False),
        ("kin_term", String, 80, True),
        ("valid_from", Date, None, True),
        ("valid_to", Date, None, True),
    ],
)
def test_column_type_and_nullability(name, expected_type, length, nullable):
    col = _column(name)
    assert isinstance(col.type, expected_type), f"{name} 类型应为 {expected_type.__name__}"
    if length is not None:
        assert col.type.length == length, f"{name} 长度应为 {length}"
    assert col.nullable is nullable, f"{name} nullable 应为 {nullable}"


def test_origin_default_is_other_unknown():
    col = _column("origin")
    assert col.default.arg == "other_unknown"
    assert str(col.server_default.arg) == "'other_unknown'"


def test_side_default_is_na():
    col = _column("side")
    assert col.default.arg == "na"
    assert str(col.server_default.arg) == "'na'"


def test_closeness_overridden_default_is_false():
    col = _column("closeness_overridden")
    assert col.default.arg is False
    assert str(col.server_default.arg) == "false"


def test_generation_delta_default_is_zero():
    col = _column("generation_delta")
    assert col.default.arg == 0
    assert str(col.server_default.arg) == "0"


def test_json_array_columns_default_to_empty_list():
    for name in ("type_label", "phase_events"):
        col = _column(name)
        assert col.default.is_callable, f"{name} 应由可调用工厂提供 Python 侧默认值"
        # SQLAlchemy 会把 list 工厂包成接收 ctx 的可调用（见 CallableColumnDefault）。
        assert col.default.arg(None) == [], f"{name} 的 Python 侧默认值应为空列表"
        assert str(col.server_default.arg) == "'[]'::jsonb", f"{name} 服务端默认值应为 []"


def test_nullable_columns_have_no_defaults():
    # type_label 虽可空但按 §1.1 带 '[]' 默认，故不在本表内。
    for name in ("closeness", "rank", "exchange", "phase_state", "kin_term", "valid_from", "valid_to"):
        col = _column(name)
        assert col.default is None, f"{name} 不应有 Python 侧默认值"
        assert col.server_default is None, f"{name} 不应有服务端默认值"


def test_relation_column_and_old_columns_unchanged():
    relation = _column("relation")
    assert isinstance(relation.type, String)
    assert relation.type.length == 32
    assert relation.default.arg == "other"
    assert str(relation.server_default.arg) == "'other'"
    for name in OLD_COLUMNS:
        assert name in Person.__table__.columns, f"老列被改动：{name}"


def test_migration_revision_chain_and_column_list_match_orm():
    module = importlib.import_module("migrations.versions.9b8c7d6e5f40_person_six_dimensions")
    assert module.revision == "9b8c7d6e5f40"
    assert module.down_revision == "t35f1e2d3c4b5"
    assert set(module.NEW_COLUMNS) == set(NEW_COLUMNS), "迁移列清单与 ORM 新增列漂移"
