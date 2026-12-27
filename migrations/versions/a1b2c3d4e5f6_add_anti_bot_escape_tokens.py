"""Add anti_bot_escape_token table for persistent admin and one-time CLI escape login.

Revision ID: a1b2c3d4e5f6
Revises: 9e0f12345678
Create Date: 2026-12-28 03:05:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "a1b2c3d4e5f6"
down_revision: str | Sequence[str] | None = "9e0f12345678"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "anti_bot_escape_token",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=32), nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("token_value", sa.String(length=128), nullable=True),
        sa.Column("target_user_id", sa.Uuid(), nullable=True),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "kind IN ('persistent_admin', 'one_time_emergency')",
            name="anti_bot_escape_token_valid_kind",
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"],
            ["app_user.id"],
            name=op.f("fk_anti_bot_escape_token_created_by_user_id_app_user"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["target_user_id"],
            ["app_user.id"],
            name=op.f("fk_anti_bot_escape_token_target_user_id_app_user"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_anti_bot_escape_token")),
        sa.UniqueConstraint(
            "token_hash", name=op.f("uq_anti_bot_escape_token_token_hash")
        ),
    )
    op.create_index(
        "ix_anti_bot_escape_kind_active",
        "anti_bot_escape_token",
        ["kind", "revoked_at", "consumed_at", "expires_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_anti_bot_escape_kind_active", table_name="anti_bot_escape_token")
    op.drop_table("anti_bot_escape_token")
