"""Expand notification_outbox outcome check constraint for SMTP and lease expiry.

Revision ID: 9e0f12345678
Revises: 8d9e0f123456
Create Date: 2026-12-28 02:50:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "9e0f12345678"
down_revision: str | Sequence[str] | None = "8d9e0f123456"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_OLD_OUTCOMES = (
    "outcome IS NULL OR outcome IN ("
    "'success', 'redirect_rejected', 'rate_limited', 'http_error', "
    "'network_error', 'tls_error', 'proxy_error', 'configuration_error', 'suppressed'"
    ")"
)
_NEW_OUTCOMES = (
    "outcome IS NULL OR outcome IN ("
    "'success', 'redirect_rejected', 'rate_limited', 'http_error', "
    "'network_error', 'tls_error', 'proxy_error', 'configuration_error', 'suppressed', "
    "'auth_error', 'recipient_rejected', 'smtp_error', 'lease_expired_exhausted'"
    ")"
)


def upgrade() -> None:
    # 放行 SMTP 投递失败分类与租约耗尽结果码，避免通知 Worker 写入终态时触发 CHECK 约束违例。
    with op.batch_alter_table("notification_outbox") as batch_op:
        batch_op.drop_constraint(
            op.f("ck_notification_outbox_notification_outbox_valid_outcome"),
            type_="check",
        )
        batch_op.create_check_constraint(
            "notification_outbox_valid_outcome",
            _NEW_OUTCOMES,
        )


def downgrade() -> None:
    with op.batch_alter_table("notification_outbox") as batch_op:
        batch_op.drop_constraint(
            op.f("ck_notification_outbox_notification_outbox_valid_outcome"),
            type_="check",
        )
        batch_op.create_check_constraint(
            "notification_outbox_valid_outcome",
            _OLD_OUTCOMES,
        )
