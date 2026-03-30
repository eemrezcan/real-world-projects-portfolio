"""create production stage tables

Revision ID: 3c4d5e6f7a80
Revises: 2b7c3d9e5f81
Create Date: 2026-03-05 20:20:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "3c4d5e6f7a80"
down_revision: Union[str, Sequence[str], None] = "2b7c3d9e5f81"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "production_stage",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("color_hex", sa.String(length=7), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_production_stage_sort", "production_stage", ["sort_order"])
    op.create_index("ix_production_stage_active", "production_stage", ["is_active"])

    op.create_table(
        "order_production_stage",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("production_stage_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default=sa.text("'pending'")),
        sa.Column("planned_start_date", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("planned_end_date", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("actual_start_date", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("actual_end_date", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("updated_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(
            "status IN ('pending','in_progress','completed','skipped')",
            name="ck_order_production_stage_status",
        ),
        sa.ForeignKeyConstraint(["order_id"], ["order.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["production_stage_id"], ["production_stage.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["updated_by"], ["app_user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("order_id", "production_stage_id", name="uq_order_stage"),
    )
    op.create_index("ix_order_production_order", "order_production_stage", ["order_id"])
    op.create_index("ix_order_production_status", "order_production_stage", ["status"])
    op.create_index("ix_order_production_stage", "order_production_stage", ["production_stage_id"])

    op.add_column("order", sa.Column("planned_production_start", sa.TIMESTAMP(timezone=True), nullable=True))
    op.add_column("order", sa.Column("planned_production_end", sa.TIMESTAMP(timezone=True), nullable=True))
    op.add_column("order", sa.Column("actual_production_start", sa.TIMESTAMP(timezone=True), nullable=True))
    op.add_column("order", sa.Column("actual_production_end", sa.TIMESTAMP(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("order", "actual_production_end")
    op.drop_column("order", "actual_production_start")
    op.drop_column("order", "planned_production_end")
    op.drop_column("order", "planned_production_start")

    op.drop_index("ix_order_production_stage", table_name="order_production_stage")
    op.drop_index("ix_order_production_status", table_name="order_production_stage")
    op.drop_index("ix_order_production_order", table_name="order_production_stage")
    op.drop_table("order_production_stage")

    op.drop_index("ix_production_stage_active", table_name="production_stage")
    op.drop_index("ix_production_stage_sort", table_name="production_stage")
    op.drop_table("production_stage")
