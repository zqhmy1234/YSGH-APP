"""C-11 follow-up: encrypt user_context_invariants.taboos into taboos_enc and drop plaintext column.

Reuses the existing profile_sensitive AES-GCM field encryption (PROFILE_FIELD_ENCRYPTION_KEY).
Empty tables or rows with empty taboos migrate without requiring runtime encryption keys;
any non-empty plaintext taboos are encrypted in place before dropping the plaintext column.

Revision ID: c11b3c4d5e6f
Revises: c11a2b3c4d5e
"""
from __future__ import annotations

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "c11b3c4d5e6f"
down_revision: str | Sequence[str] | None = "c11a2b3c4d5e"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "user_context_invariants",
        sa.Column(
            "taboos_enc",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )

    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT user_id, taboos FROM user_context_invariants "
            "WHERE jsonb_typeof(taboos) = 'array' AND jsonb_array_length(taboos) > 0"
        )
    ).mappings().all()
    if rows:
        from app.services.profile_sensitive_crypto import encrypt_topic

        for row in rows:
            encrypted: list[str] = []
            for raw in row["taboos"] or ():
                cleaned = str(raw or "").strip()
                if not cleaned:
                    continue
                cipher, _ = encrypt_topic(cleaned)
                encrypted.append(cipher)
            bind.execute(
                sa.text(
                    "UPDATE user_context_invariants "
                    "SET taboos_enc = CAST(:val AS jsonb) WHERE user_id = :uid"
                ),
                {"val": json.dumps(encrypted, ensure_ascii=False), "uid": row["user_id"]},
            )

    op.drop_column("user_context_invariants", "taboos")


def downgrade() -> None:
    op.add_column(
        "user_context_invariants",
        sa.Column(
            "taboos",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )

    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT user_id, taboos_enc FROM user_context_invariants "
            "WHERE jsonb_typeof(taboos_enc) = 'array' AND jsonb_array_length(taboos_enc) > 0"
        )
    ).mappings().all()
    if rows:
        from app.services.profile_sensitive_crypto import decrypt_topic

        for row in rows:
            plain = [
                decrypt_topic(item)
                for item in (row["taboos_enc"] or ())
                if isinstance(item, str) and item
            ]
            bind.execute(
                sa.text(
                    "UPDATE user_context_invariants "
                    "SET taboos = CAST(:val AS jsonb) WHERE user_id = :uid"
                ),
                {"val": json.dumps(plain, ensure_ascii=False), "uid": row["user_id"]},
            )

    op.drop_column("user_context_invariants", "taboos_enc")
