"""create order tables

Revision ID: 1a9f2d6c4b70
Revises: 0ad7abb3f8ca
Create Date: 2026-03-05 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "1a9f2d6c4b70"
down_revision: Union[str, Sequence[str], None] = "0ad7abb3f8ca"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "order",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_code", sa.String(length=50), nullable=False),
        sa.Column("project_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("customer_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("status", sa.String(length=30), nullable=False, server_default=sa.text("'new'")),
        sa.Column("priority", sa.String(length=20), nullable=False, server_default=sa.text("'normal'")),
        sa.Column("due_date", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("approval_date", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("cancellation_date", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("cancellation_reason", sa.Text(), nullable=True),
        sa.Column("pricing_snapshot_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("subtotal", sa.Numeric(12, 2), nullable=False, server_default=sa.text("0")),
        sa.Column("discount_total", sa.Numeric(12, 2), nullable=False, server_default=sa.text("0")),
        sa.Column("tax_rate", sa.Numeric(5, 4), nullable=False, server_default=sa.text("0.20")),
        sa.Column("tax_amount", sa.Numeric(12, 2), nullable=False, server_default=sa.text("0")),
        sa.Column("grand_total", sa.Numeric(12, 2), nullable=False, server_default=sa.text("0")),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("current_version", sa.Integer(), nullable=False, server_default=sa.text("1")),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(
            "status IN ('new','confirmed','in_production','produced','ready_for_delivery','in_delivery','delivered','cancelled')",
            name="ck_order_status",
        ),
        sa.CheckConstraint("priority IN ('normal','urgent','critical')", name="ck_order_priority"),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["tenant_id"], ["app_user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["customer_id"], ["customer.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["pricing_snapshot_id"], ["project_pricing_snapshot.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by"], ["app_user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", name="uq_order_project"),
        sa.UniqueConstraint("tenant_id", "order_code", name="uq_order_code_tenant"),
    )

    op.create_index("ix_order_status", "order", ["status"])
    op.create_index("ix_order_tenant", "order", ["tenant_id"])
    op.create_index("ix_order_priority", "order", ["priority"])
    op.create_index("ix_order_due_date", "order", ["due_date"])
    op.create_index("ix_order_customer", "order", ["customer_id"])

    op.create_table(
        "order_code_rule",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("prefix", sa.String(length=32), nullable=False, server_default=sa.text("'SIP'")),
        sa.Column("separator", sa.String(length=5), nullable=False, server_default=sa.text("'-'")),
        sa.Column("start_number", sa.BigInteger(), nullable=False, server_default=sa.text("1")),
        sa.Column("current_number", sa.BigInteger(), nullable=False, server_default=sa.text("0")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("start_number >= 0", name="ck_order_code_rule_start_nonneg"),
        sa.CheckConstraint("current_number >= 0", name="ck_order_code_rule_current_nonneg"),
        sa.ForeignKeyConstraint(["owner_id"], ["app_user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", name="uq_order_code_rule_owner"),
    )
    op.create_index("ix_order_code_rule_owner", "order_code_rule", ["owner_id"])

    op.create_table(
        "order_code_ledger",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("number", sa.BigInteger(), nullable=False),
        sa.Column("used_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["owner_id"], ["app_user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "number", name="uq_order_code_ledger_owner_number"),
    )
    op.create_index("ix_order_code_ledger_owner", "order_code_ledger", ["owner_id"])

    op.create_table(
        "order_history",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("action", sa.String(length=50), nullable=False),
        sa.Column("old_value", sa.String(length=200), nullable=True),
        sa.Column("new_value", sa.String(length=200), nullable=True),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("performed_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("performed_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["order_id"], ["order.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["performed_by"], ["app_user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_order_history_order", "order_history", ["order_id"])
    op.create_index("ix_order_history_action", "order_history", ["action"])
    op.create_index("ix_order_history_performed_at", "order_history", ["performed_at"])


def downgrade() -> None:
    op.drop_index("ix_order_history_performed_at", table_name="order_history")
    op.drop_index("ix_order_history_action", table_name="order_history")
    op.drop_index("ix_order_history_order", table_name="order_history")
    op.drop_table("order_history")

    op.drop_index("ix_order_code_ledger_owner", table_name="order_code_ledger")
    op.drop_table("order_code_ledger")

    op.drop_index("ix_order_code_rule_owner", table_name="order_code_rule")
    op.drop_table("order_code_rule")

    op.drop_index("ix_order_customer", table_name="order")
    op.drop_index("ix_order_due_date", table_name="order")
    op.drop_index("ix_order_priority", table_name="order")
    op.drop_index("ix_order_tenant", table_name="order")
    op.drop_index("ix_order_status", table_name="order")
    op.drop_table("order")
