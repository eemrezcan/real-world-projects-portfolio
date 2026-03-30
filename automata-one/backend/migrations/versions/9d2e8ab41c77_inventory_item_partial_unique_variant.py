"""inventory item partial unique indexes for nullable variant key

Revision ID: 9d2e8ab41c77
Revises: 6f5b2df8c9aa
Create Date: 2026-03-03 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "9d2e8ab41c77"
down_revision: Union[str, Sequence[str], None] = "6f5b2df8c9aa"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _merge_inventory_item_duplicates_by_identity() -> None:
    op.execute(
        """
        WITH grouped AS (
            SELECT
                item_type,
                item_id,
                COALESCE(variant_key, '__NULL__') AS variant_key_norm,
                MIN(id::text)::uuid AS canonical_id,
                SUM(current_qty_base) AS total_qty
            FROM inventory_item
            GROUP BY item_type, item_id, COALESCE(variant_key, '__NULL__')
        ),
        remap AS (
            SELECT ii.id AS old_id, g.canonical_id
            FROM inventory_item ii
            JOIN grouped g
              ON g.item_type = ii.item_type
             AND g.item_id = ii.item_id
             AND g.variant_key_norm = COALESCE(ii.variant_key, '__NULL__')
            WHERE ii.id <> g.canonical_id
        )
        UPDATE inventory_movement m
           SET inventory_item_id = remap.canonical_id
          FROM remap
         WHERE m.inventory_item_id = remap.old_id
        """
    )

    op.execute(
        """
        WITH grouped AS (
            SELECT
                item_type,
                item_id,
                COALESCE(variant_key, '__NULL__') AS variant_key_norm,
                MIN(id::text)::uuid AS canonical_id,
                SUM(current_qty_base) AS total_qty
            FROM inventory_item
            GROUP BY item_type, item_id, COALESCE(variant_key, '__NULL__')
        )
        UPDATE inventory_item i
           SET current_qty_base = grouped.total_qty
          FROM grouped
         WHERE i.id = grouped.canonical_id
        """
    )

    op.execute(
        """
        WITH grouped AS (
            SELECT
                item_type,
                item_id,
                COALESCE(variant_key, '__NULL__') AS variant_key_norm,
                MIN(id::text)::uuid AS canonical_id
            FROM inventory_item
            GROUP BY item_type, item_id, COALESCE(variant_key, '__NULL__')
        )
        DELETE FROM inventory_item i
         USING grouped g
         WHERE i.item_type = g.item_type
           AND i.item_id = g.item_id
           AND g.variant_key_norm = COALESCE(i.variant_key, '__NULL__')
           AND i.id <> g.canonical_id
        """
    )


def upgrade() -> None:
    _merge_inventory_item_duplicates_by_identity()

    op.drop_constraint("uq_inventory_item_type_item_variant", "inventory_item", type_="unique")

    op.create_index(
        "uq_inventory_item_type_item_variant_not_null",
        "inventory_item",
        ["item_type", "item_id", "variant_key"],
        unique=True,
        postgresql_where=sa.text("variant_key IS NOT NULL"),
    )
    op.create_index(
        "uq_inventory_item_type_item_null_variant",
        "inventory_item",
        ["item_type", "item_id"],
        unique=True,
        postgresql_where=sa.text("variant_key IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_inventory_item_type_item_null_variant", table_name="inventory_item")
    op.drop_index("uq_inventory_item_type_item_variant_not_null", table_name="inventory_item")

    op.create_unique_constraint(
        "uq_inventory_item_type_item_variant",
        "inventory_item",
        ["item_type", "item_id", "variant_key"],
    )
