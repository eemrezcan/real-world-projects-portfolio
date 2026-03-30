"""phase1 inventory global and config

Revision ID: 11e6b6f0c1d9
Revises: 8b0e12f3a4d5
Create Date: 2026-03-02 03:40:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "11e6b6f0c1d9"
down_revision: Union[str, Sequence[str], None] = "8b0e12f3a4d5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _merge_inventory_item_duplicates_by_type_item() -> None:
    op.execute(
        """
        WITH grouped AS (
            SELECT item_type, item_id, MIN(id::text)::uuid AS canonical_id, SUM(current_qty_base) AS total_qty
            FROM inventory_item
            GROUP BY item_type, item_id
        ),
        remap AS (
            SELECT ii.id AS old_id, g.canonical_id
            FROM inventory_item ii
            JOIN grouped g
              ON g.item_type = ii.item_type
             AND g.item_id = ii.item_id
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
            SELECT item_type, item_id, MIN(id::text)::uuid AS canonical_id, SUM(current_qty_base) AS total_qty
            FROM inventory_item
            GROUP BY item_type, item_id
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
            SELECT item_type, item_id, MIN(id::text)::uuid AS canonical_id
            FROM inventory_item
            GROUP BY item_type, item_id
        )
        DELETE FROM inventory_item i
         USING grouped g
         WHERE i.item_type = g.item_type
           AND i.item_id = g.item_id
           AND i.id <> g.canonical_id
        """
    )


def _merge_inventory_item_duplicates_by_tenant_type_item() -> None:
    op.execute(
        """
        WITH grouped AS (
            SELECT tenant_id, item_type, item_id, MIN(id::text)::uuid AS canonical_id, SUM(current_qty_base) AS total_qty
            FROM inventory_item
            GROUP BY tenant_id, item_type, item_id
        ),
        remap AS (
            SELECT ii.id AS old_id, g.canonical_id
            FROM inventory_item ii
            JOIN grouped g
              ON g.tenant_id = ii.tenant_id
             AND g.item_type = ii.item_type
             AND g.item_id = ii.item_id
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
            SELECT tenant_id, item_type, item_id, MIN(id::text)::uuid AS canonical_id, SUM(current_qty_base) AS total_qty
            FROM inventory_item
            GROUP BY tenant_id, item_type, item_id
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
            SELECT tenant_id, item_type, item_id, MIN(id::text)::uuid AS canonical_id
            FROM inventory_item
            GROUP BY tenant_id, item_type, item_id
        )
        DELETE FROM inventory_item i
         USING grouped g
         WHERE i.tenant_id = g.tenant_id
           AND i.item_type = g.item_type
           AND i.item_id = g.item_id
           AND i.id <> g.canonical_id
        """
    )


def upgrade() -> None:
    op.add_column("inventory_item", sa.Column("variant_key", sa.String(length=50), nullable=True))

    _merge_inventory_item_duplicates_by_type_item()

    op.drop_constraint("ck_inventory_item_base_uom", "inventory_item", type_="check")
    op.create_check_constraint(
        "ck_inventory_item_base_uom",
        "inventory_item",
        "base_uom IN ('KG','M','ADET','M2')",
    )

    op.drop_constraint("uq_inventory_item_tenant_type_item", "inventory_item", type_="unique")
    op.drop_index("ix_inventory_item_tenant_item_type", table_name="inventory_item")
    op.drop_index("ix_inventory_item_tenant_item_id", table_name="inventory_item")
    op.drop_column("inventory_item", "tenant_id")

    op.create_unique_constraint(
        "uq_inventory_item_type_item_variant",
        "inventory_item",
        ["item_type", "item_id", "variant_key"],
    )
    op.create_index("ix_inventory_item_type", "inventory_item", ["item_type"])
    op.create_index("ix_inventory_item_item_id", "inventory_item", ["item_id"])

    op.create_table(
        "inventory_config",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("singleton_key", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("stock_deduction_mode", sa.String(length=20), nullable=False, server_default=sa.text("'auto'")),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("stock_deduction_mode IN ('auto','manual')", name="ck_inventory_config_mode"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("singleton_key", name="uq_inventory_config_singleton_key"),
    )


def downgrade() -> None:
    op.drop_table("inventory_config")

    op.drop_index("ix_inventory_item_item_id", table_name="inventory_item")
    op.drop_index("ix_inventory_item_type", table_name="inventory_item")
    op.drop_constraint("uq_inventory_item_type_item_variant", "inventory_item", type_="unique")

    op.add_column("inventory_item", sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.execute(
        """
        UPDATE inventory_item
           SET tenant_id = (
               SELECT id
               FROM app_user
               ORDER BY created_at ASC
               LIMIT 1
           )
        """
    )

    _merge_inventory_item_duplicates_by_tenant_type_item()

    op.drop_column("inventory_item", "variant_key")

    op.execute("UPDATE inventory_item SET base_uom = 'M' WHERE base_uom = 'M2'")
    op.drop_constraint("ck_inventory_item_base_uom", "inventory_item", type_="check")
    op.create_check_constraint(
        "ck_inventory_item_base_uom",
        "inventory_item",
        "base_uom IN ('KG','M','ADET')",
    )

    op.create_foreign_key(
        "inventory_item_tenant_id_fkey",
        "inventory_item",
        "app_user",
        ["tenant_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.alter_column("inventory_item", "tenant_id", nullable=False)

    op.create_unique_constraint(
        "uq_inventory_item_tenant_type_item",
        "inventory_item",
        ["tenant_id", "item_type", "item_id"],
    )
    op.create_index("ix_inventory_item_tenant_item_type", "inventory_item", ["tenant_id", "item_type"])
    op.create_index("ix_inventory_item_tenant_item_id", "inventory_item", ["tenant_id", "item_id"])
