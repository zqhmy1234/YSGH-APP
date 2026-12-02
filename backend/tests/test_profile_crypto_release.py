"""BACKEND-B3-PROFILE-CRYPTO 放行收尾：enforced 默认 + 旧明文列下线。

放行依据见 migrations/versions/t32b4c5d6e7f8_drop_profile_sensitive_plaintext_topic.py
文件头的复验文档路径、备份路径与用户放行日期；本文件只钉住放行后的代码事实。
"""

from __future__ import annotations

from io import StringIO
from pathlib import Path
from uuid import uuid4

from alembic.config import Config
from alembic.operations import Operations
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from app.db.models.profile import ProfileSensitive
from app.ports.search import SearchQuery
from app.services.profile_sensitive_crypto import decrypt_topic, topic_digest
from sqlalchemy import UniqueConstraint, inspect

_RELEASE_REVISION = "t32b4c5d6e7f8"


def test_search_query_defaults_to_enforced_and_keeps_observation_escape_hatch():
    """观察期已放行：默认走敏感召回；显式 observation 仍可一键回退。"""
    assert SearchQuery(q="老伴离世").sensitivity_mode == "enforced"
    assert SearchQuery(q="老伴离世", sensitivity_mode="observation").sensitivity_mode == "observation"


def test_profile_sensitive_has_no_plaintext_topic_column_but_keeps_property():
    """物理列已删，topic 仍是加解密 property；topic_hash 唯一约束是去重兜底。"""
    mapper = inspect(ProfileSensitive)
    columns = set(mapper.columns.keys())
    assert "topic" not in columns
    assert "topic_enc" in columns and "topic_hash" in columns
    assert isinstance(ProfileSensitive.topic, property)

    constraint_names = {
        constraint.name for constraint in mapper.local_table.constraints if isinstance(constraint, UniqueConstraint)
    }
    assert "profile_sensitive_user_id_topic_hash_key" in constraint_names
    assert "profile_sensitive_user_id_topic_key" not in constraint_names


def test_topic_property_roundtrip_reads_ciphertext_not_plaintext_column(profile_crypto_keys):
    """setter 写 topic_enc/topic_hash，getter 从 topic_enc 解密，往返不依赖物理列。"""
    row = ProfileSensitive(user_id=str(uuid4()), topic_enc="", topic_hash="", disposition="forbid")
    row.topic = "  老伴离世  "
    assert row.topic == "老伴离世"
    assert row.topic_enc.startswith("v1:") and "老伴离世" not in row.topic_enc
    assert row.topic_hash == topic_digest("老伴离世")
    assert not hasattr(row, "legacy_topic")

    first_hash = row.topic_hash
    row.topic = "前女友"
    assert row.topic == "前女友" == decrypt_topic(row.topic_enc)
    assert row.topic_hash == topic_digest("前女友") != first_hash


def _release_migration_offline_sql() -> str:
    """用 Alembic 离线模式生成本 revision 的 DDL，不连任何数据库。"""
    backend_dir = Path(__file__).resolve().parents[1]
    config = Config(str(backend_dir / "alembic.ini"))
    config.set_main_option("script_location", str(backend_dir / "migrations"))
    revision = ScriptDirectory.from_config(config).get_revision(_RELEASE_REVISION)
    assert revision is not None, f"missing migration {_RELEASE_REVISION}"

    buffer = StringIO()
    context = MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": buffer})
    with Operations.context(context):
        revision.module.upgrade()
    return buffer.getvalue()


def test_release_migration_offline_sql_drops_plaintext_column_and_its_constraint():
    """离线 SQL 必须同时删两样对象；topic_hash 约束只保留、不 drop。"""
    sql = _release_migration_offline_sql()
    assert "DROP CONSTRAINT profile_sensitive_user_id_topic_key" in sql, sql
    assert "DROP COLUMN topic" in sql, sql
    assert "DROP CONSTRAINT profile_sensitive_user_id_topic_hash_key" not in sql, sql
