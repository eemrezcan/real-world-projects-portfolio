"""phase5 create order delivery table

Revision ID: 8d9f3a1b2c40
Revises: 7a4e9b2c1d30
Create Date: 2026-03-06 01:10:00.000000

"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "8d9f3a1b2c40"
down_revision: Union[str, Sequence[str], None] = "7a4e9b2c1d30"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "order_delivery",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("planned_delivery_date", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("actual_delivery_date", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("delivery_address", sa.Text(), nullable=True),
        sa.Column("delivery_city", sa.String(length=100), nullable=True),
        sa.Column("vehicle_info", sa.String(length=200), nullable=True),
        sa.Column("delivery_notes", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(
            "status IN ('pending','scheduled','in_transit','delivered','cancelled')",
            name="ck_order_delivery_status",
        ),
        sa.ForeignKeyConstraint(["order_id"], ["order.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("order_id", name="uq_order_delivery_order"),
    )
    op.create_index("ix_order_delivery_date", "order_delivery", ["planned_delivery_date"])
    op.create_index("ix_order_delivery_status", "order_delivery", ["status"])

    op.drop_constraint("ck_inventory_movement_type", "inventory_movement", type_="check")
    op.create_check_constraint(
        "ck_inventory_movement_type",
        "inventory_movement",
        "movement_type IN ('IN','OUT','ADJUST','RESERVE','RELEASE')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_inventory_movement_type", "inventory_movement", type_="check")
    op.create_check_constraint(
        "ck_inventory_movement_type",
        "inventory_movement",
        "movement_type IN ('IN','OUT','ADJUST')",
    )

    op.drop_index("ix_order_delivery_status", table_name="order_delivery")
    op.drop_index("ix_order_delivery_date", table_name="order_delivery")
    op.drop_table("order_delivery")
