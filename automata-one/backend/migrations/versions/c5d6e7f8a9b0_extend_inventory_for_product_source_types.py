"""extend inventory for product source types

Revision ID: c5d6e7f8a9b0
Revises: a3b4c5d6e7f8
Create Date: 2026-03-08 22:05:00.000000
"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "c5d6e7f8a9b0"
down_revision = "a3b4c5d6e7f8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_inventory_item_type", "inventory_item", type_="check")
    op.create_check_constraint(
        "ck_inventory_item_type",
        "inventory_item",
        "item_type IN ('profile','glass','other_material','remote','product')",
    )

    op.add_column("inventory_movement", sa.Column("source_type", sa.String(length=40), nullable=True))
    op.create_check_constraint(
        "ck_inventory_movement_source_type",
        "inventory_movement",
        "source_type IS NULL OR source_type IN "
        "('system_optimization','direct_product_sale','manual_adjust','stock_return','initial_load')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_inventory_movement_source_type", "inventory_movement", type_="check")
    op.drop_column("inventory_movement", "source_type")

    op.drop_constraint("ck_inventory_item_type", "inventory_item", type_="check")
    op.create_check_constraint(
        "ck_inventory_item_type",
        "inventory_item",
        "item_type IN ('profile','glass','other_material','remote')",
    )
