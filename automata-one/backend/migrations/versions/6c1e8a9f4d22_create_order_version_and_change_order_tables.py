"""create order version and change order tables

Revision ID: 6c1e8a9f4d22
Revises: 5e6f7a8b9c02
Create Date: 2026-03-05 22:45:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "6c1e8a9f4d22"
down_revision: Union[str, Sequence[str], None] = "5e6f7a8b9c02"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "order_version",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("snapshot_data", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("items_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("pricing_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["order_id"], ["order.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["app_user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("order_id", "version_number", name="uq_order_version"),
    )
    op.create_index("ix_order_version_order", "order_version", ["order_id"])
    op.create_index("ix_order_version_created_at", "order_version", ["created_at"])

    op.create_table(
        "change_order",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("change_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("from_version", sa.Integer(), nullable=False),
        sa.Column("to_version", sa.Integer(), nullable=True),
        sa.Column("change_summary", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("stock_impact", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("requested_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("reviewed_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("review_note", sa.Text(), nullable=True),
        sa.Column("requested_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("reviewed_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.CheckConstraint("status IN ('pending','approved','rejected')", name="ck_change_order_status"),
        sa.ForeignKeyConstraint(["order_id"], ["order.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["requested_by"], ["app_user.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["reviewed_by"], ["app_user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("order_id", "change_number", name="uq_change_order_number"),
    )
    op.create_index("ix_change_order_status", "change_order", ["status"])
    op.create_index("ix_change_order_order", "change_order", ["order_id"])
    op.create_index("ix_change_order_requested_at", "change_order", ["requested_at"])


def downgrade() -> None:
    op.drop_index("ix_change_order_requested_at", table_name="change_order")
    op.drop_index("ix_change_order_order", table_name="change_order")
    op.drop_index("ix_change_order_status", table_name="change_order")
    op.drop_table("change_order")

    op.drop_index("ix_order_version_created_at", table_name="order_version")
    op.drop_index("ix_order_version_order", table_name="order_version")
    op.drop_table("order_version")
