"""Align global_setting FK and add managed_domain registrar_expires_at index.

Revision ID: 8d9e0f123456
Revises: 7c8d9e0f1234
Create Date: 2026-12-26 07:10:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "8d9e0f123456"
down_revision: str | Sequence[str] | None = "7c8d9e0f1234"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # 补建历史迁移 f2a3b4c5d6e7 遗漏的 global_setting.updated_by_user_id 外键，与 ORM 模型对齐。
    with op.batch_alter_table("global_setting") as batch_op:
        batch_op.create_foreign_key(
            op.f("fk_global_setting_updated_by_user_id_app_user"),
            "app_user",
            ["updated_by_user_id"],
            ["id"],
            ondelete="SET NULL",
        )
    # 域名列表筛选、到期排序与仪表盘统计均查询 registrar_expires_at，补齐对应索引。
    op.create_index(
        "ix_managed_domain_registrar_expires_at",
        "managed_domain",
        ["registrar_expires_at"],
    )


def downgrade() -> None:
    op.drop_index("ix_managed_domain_registrar_expires_at", table_name="managed_domain")
    with op.batch_alter_table("global_setting") as batch_op:
        batch_op.drop_constraint(
            op.f("fk_global_setting_updated_by_user_id_app_user"),
            type_="foreignkey",
        )
