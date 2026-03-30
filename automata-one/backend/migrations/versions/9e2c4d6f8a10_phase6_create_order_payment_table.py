"""phase6 create order payment table

Revision ID: 9e2c4d6f8a10
Revises: 8d9f3a1b2c40
Create Date: 2026-03-06 02:05:00.000000

"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "9e2c4d6f8a10"
down_revision: Union[str, Sequence[str], None] = "8d9f3a1b2c40"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "order_payment",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("payment_method", sa.String(length=30), nullable=False),
        sa.Column("payment_date", sa.TIMESTAMP(timezone=True), nullable=False),
        sa.Column("due_date", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("is_paid", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("reference_no", sa.String(length=100), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("recorded_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("amount >= 0", name="ck_order_payment_amount_non_negative"),
        sa.CheckConstraint(
            "payment_method IN ('cash','bank_transfer','credit_card','check','other')",
            name="ck_order_payment_method",
        ),
        sa.ForeignKeyConstraint(["order_id"], ["order.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["recorded_by"], ["app_user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_order_payment_order", "order_payment", ["order_id"])
    op.create_index("ix_order_payment_due_date", "order_payment", ["due_date"])
    op.create_index("ix_order_payment_is_paid", "order_payment", ["is_paid"])

    op.add_column("order", sa.Column("payment_status", sa.String(length=20), nullable=False, server_default="unpaid"))
    op.add_column("order", sa.Column("total_paid", sa.Numeric(12, 2), nullable=False, server_default="0"))
    op.add_column("order", sa.Column("remaining_balance", sa.Numeric(12, 2), nullable=False, server_default="0"))
    op.add_column("order", sa.Column("payment_due_date", sa.TIMESTAMP(timezone=True), nullable=True))
    op.create_check_constraint(
        "ck_order_payment_status",
        "order",
        "payment_status IN ('unpaid','partial','paid','overdue')",
    )
    op.execute("UPDATE \"order\" SET remaining_balance = COALESCE(grand_total, 0)")


def downgrade() -> None:
    op.drop_constraint("ck_order_payment_status", "order", type_="check")
    op.drop_column("order", "payment_due_date")
    op.drop_column("order", "remaining_balance")
    op.drop_column("order", "total_paid")
    op.drop_column("order", "payment_status")

    op.drop_index("ix_order_payment_is_paid", table_name="order_payment")
    op.drop_index("ix_order_payment_due_date", table_name="order_payment")
    op.drop_index("ix_order_payment_order", table_name="order_payment")
    op.drop_table("order_payment")
