"""seed notification configs

Revision ID: b2c3d4e5f6a7
Revises: a1b2c3d4e5f6
Create Date: 2026-03-06 03:05:00.000000

"""

from __future__ import annotations

from typing import Sequence, Union
from uuid import uuid4

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "b2c3d4e5f6a7"
down_revision: Union[str, Sequence[str], None] = "a1b2c3d4e5f6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


DEFAULT_CONFIGS = [
    ("order_created", False, "all"),
    ("order_confirmed", False, "owner_only"),
    ("order_status_changed", False, "owner_only"),
    ("order_cancelled", False, "all"),
    ("change_order_by_dealer", True, "admin_only"),
    ("change_order_approved", False, "owner_only"),
    ("change_order_rejected", False, "owner_only"),
    ("production_started", False, "owner_only"),
    ("production_stage_completed", False, "owner_only"),
    ("production_completed", False, "owner_only"),
    ("production_delayed", False, "all"),
    ("delivery_scheduled", False, "owner_only"),
    ("delivery_in_transit", False, "owner_only"),
    ("delivery_completed", False, "owner_only"),
    ("payment_received", False, "owner_only"),
    ("payment_overdue", False, "all"),
    ("price_update", False, "dealer_only"),
    ("custom_message", False, "all"),
    ("stock_low", False, "admin_only"),
]


def upgrade() -> None:
    table = sa.table(
        "notification_config",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("notification_type", sa.String()),
        sa.column("is_enabled", sa.Boolean()),
        sa.column("send_email", sa.Boolean()),
        sa.column("send_in_app", sa.Boolean()),
        sa.column("recipients", sa.String()),
        sa.column("is_locked", sa.Boolean()),
    )

    conn = op.get_bind()
    existing = {
        row[0]
        for row in conn.execute(sa.text("SELECT notification_type FROM notification_config")).fetchall()
    }

    rows = []
    for notification_type, is_locked, recipients in DEFAULT_CONFIGS:
        if notification_type in existing:
            continue
        rows.append(
            {
                "id": uuid4(),
                "notification_type": notification_type,
                "is_enabled": True,
                "send_email": True,
                "send_in_app": True,
                "recipients": recipients,
                "is_locked": is_locked,
            }
        )
    if rows:
        op.bulk_insert(table, rows)


def downgrade() -> None:
    for notification_type, _, _ in DEFAULT_CONFIGS:
        op.execute(
            sa.text("DELETE FROM notification_config WHERE notification_type = :notification_type").bindparams(
                notification_type=notification_type
            )
        )
