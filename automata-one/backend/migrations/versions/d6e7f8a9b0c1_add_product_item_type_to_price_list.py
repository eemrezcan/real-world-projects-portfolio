"""add product item type to price list

Revision ID: d6e7f8a9b0c1
Revises: c5d6e7f8a9b0
Create Date: 2026-03-08 23:20:00.000000
"""

from alembic import op


# revision identifiers, used by Alembic.
revision = "d6e7f8a9b0c1"
down_revision = "c5d6e7f8a9b0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_price_list_item_type", "price_list_item", type_="check")
    op.create_check_constraint(
        "ck_price_list_item_type",
        "price_list_item",
        "item_type IN ('profile','glass','other_material','remote','product')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_price_list_item_type", "price_list_item", type_="check")
    op.create_check_constraint(
        "ck_price_list_item_type",
        "price_list_item",
        "item_type IN ('profile','glass','other_material','remote')",
    )
