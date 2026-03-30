"""drop legacy order tables

Revision ID: 8b0e12f3a4d5
Revises: 7a9f01d2b3c4
Create Date: 2026-02-28 12:10:00.000000

"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "8b0e12f3a4d5"
down_revision: Union[str, Sequence[str], None] = "7a9f01d2b3c4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("DROP TABLE IF EXISTS order_item_extra_material")
    op.execute("DROP TABLE IF EXISTS order_item_material")
    op.execute("DROP TABLE IF EXISTS order_item_glass")
    op.execute("DROP TABLE IF EXISTS order_item_profile")
    op.execute("DROP TABLE IF EXISTS order_item")
    op.execute("DROP TABLE IF EXISTS sales_order")


def downgrade() -> None:
    raise NotImplementedError("Legacy order tables were intentionally removed")
