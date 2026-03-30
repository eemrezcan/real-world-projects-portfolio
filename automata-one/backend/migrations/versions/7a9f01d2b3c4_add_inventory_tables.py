"""add inventory tables

Revision ID: 7a9f01d2b3c4
Revises: c9e2d9e5f1ab
Create Date: 2026-02-28 12:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "7a9f01d2b3c4"
down_revision: Union[str, Sequence[str], None] = "c9e2d9e5f1ab"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "inventory_item",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("item_type", sa.String(length=30), nullable=False),
        sa.Column("item_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("base_uom", sa.String(length=10), nullable=False),
        sa.Column("factor_to_base", sa.Numeric(), nullable=False, server_default=sa.text("1")),
        sa.Column("current_qty_base", sa.Numeric(), nullable=False, server_default=sa.text("0")),
        sa.Column("min_qty_base", sa.Numeric(), nullable=False, server_default=sa.text("0")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["tenant_id"], ["app_user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "item_type", "item_id", name="uq_inventory_item_tenant_type_item"),
        sa.CheckConstraint("item_type IN ('profile','glass','other_material','remote')", name="ck_inventory_item_type"),
        sa.CheckConstraint("base_uom IN ('KG','M','ADET')", name="ck_inventory_item_base_uom"),
        sa.CheckConstraint("factor_to_base > 0", name="ck_inventory_item_factor_to_base_positive"),
    )
    op.create_index("ix_inventory_item_tenant_item_type", "inventory_item", ["tenant_id", "item_type"])
    op.create_index("ix_inventory_item_tenant_item_id", "inventory_item", ["tenant_id", "item_id"])

    op.create_table(
        "project_inventory_tx",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("project_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("mode", sa.String(length=30), nullable=False),
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("summary_json", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error_code", sa.String(length=100), nullable=True),
        sa.Column("error_detail", sa.Text(), nullable=True),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["tenant_id"], ["app_user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by"], ["app_user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "project_id", name="uq_project_inventory_tx_tenant_project"),
        sa.CheckConstraint("status IN ('PENDING','POSTED','FAILED')", name="ck_project_inventory_tx_status"),
        sa.CheckConstraint(
            "mode IN ('cancel','allow_negative','skip_deduction')",
            name="ck_project_inventory_tx_mode",
        ),
    )
    op.create_index("ix_project_inventory_tx_tenant_status", "project_inventory_tx", ["tenant_id", "status"])

    op.create_table(
        "inventory_movement",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("inventory_item_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("movement_type", sa.String(length=20), nullable=False),
        sa.Column("reason", sa.String(length=40), nullable=False),
        sa.Column("qty_delta_base", sa.Numeric(), nullable=False),
        sa.Column("balance_before_base", sa.Numeric(), nullable=False),
        sa.Column("balance_after_base", sa.Numeric(), nullable=False),
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("project_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("idempotency_key", sa.String(length=120), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["tenant_id"], ["app_user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["inventory_item_id"], ["inventory_item.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by"], ["app_user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_inventory_movement_tenant_idempotency"),
        sa.CheckConstraint("movement_type IN ('IN','OUT','ADJUST')", name="ck_inventory_movement_type"),
    )
    op.create_index("ix_inventory_movement_tenant_created_at", "inventory_movement", ["tenant_id", "created_at"])
    op.create_index("ix_inventory_movement_item_created_at", "inventory_movement", ["inventory_item_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_inventory_movement_item_created_at", table_name="inventory_movement")
    op.drop_index("ix_inventory_movement_tenant_created_at", table_name="inventory_movement")
    op.drop_table("inventory_movement")

    op.drop_index("ix_project_inventory_tx_tenant_status", table_name="project_inventory_tx")
    op.drop_table("project_inventory_tx")

    op.drop_index("ix_inventory_item_tenant_item_id", table_name="inventory_item")
    op.drop_index("ix_inventory_item_tenant_item_type", table_name="inventory_item")
    op.drop_table("inventory_item")
