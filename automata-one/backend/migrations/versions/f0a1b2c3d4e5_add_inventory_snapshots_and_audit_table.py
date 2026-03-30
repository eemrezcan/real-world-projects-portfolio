"""add inventory snapshots and audit table

Revision ID: f0a1b2c3d4e5
Revises: e7f8a9b0c1d2
Create Date: 2026-03-08 23:59:00.000000
"""

from __future__ import annotations

from decimal import Decimal

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision = "f0a1b2c3d4e5"
down_revision = "e7f8a9b0c1d2"
branch_labels = None
depends_on = None


def _backfill_project_product_inventory_snapshots() -> None:
    connection = op.get_bind()

    project_product = sa.table(
        "project_product",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("product_id", postgresql.UUID(as_uuid=True)),
        sa.column("product_variant_id", postgresql.UUID(as_uuid=True)),
        sa.column("quantity", sa.Numeric()),
        sa.column("inventory_item_id_snapshot", postgresql.UUID(as_uuid=True)),
        sa.column("inventory_item_type_snapshot", sa.String(length=30)),
        sa.column("inventory_variant_key_snapshot", sa.String(length=50)),
        sa.column("qty_base_snapshot", sa.Numeric(18, 4)),
    )
    product = sa.table(
        "product",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("source_material_id", postgresql.UUID(as_uuid=True)),
    )
    product_variant = sa.table(
        "product_variant",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("inventory_item_id", postgresql.UUID(as_uuid=True)),
    )
    inventory_item = sa.table(
        "inventory_item",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("item_type", sa.String(length=30)),
        sa.column("item_id", postgresql.UUID(as_uuid=True)),
        sa.column("variant_key", sa.String(length=50)),
        sa.column("factor_to_base", sa.Numeric()),
    )

    rows = connection.execute(
        sa.select(
            project_product.c.id,
            project_product.c.product_id,
            project_product.c.product_variant_id,
            project_product.c.quantity,
            product.c.source_material_id,
            product_variant.c.inventory_item_id.label("variant_inventory_item_id"),
        )
        .select_from(
            project_product.join(product, project_product.c.product_id == product.c.id).outerjoin(
                product_variant,
                project_product.c.product_variant_id == product_variant.c.id,
            )
        )
    ).mappings()

    for row in rows:
        inventory_row = None
        variant_inventory_item_id = row.get("variant_inventory_item_id")
        if variant_inventory_item_id is not None:
            inventory_row = connection.execute(
                sa.select(
                    inventory_item.c.id,
                    inventory_item.c.item_type,
                    inventory_item.c.item_id,
                    inventory_item.c.variant_key,
                    inventory_item.c.factor_to_base,
                ).where(inventory_item.c.id == variant_inventory_item_id)
            ).mappings().first()

        if inventory_row is None:
            target_item_id = row.get("product_variant_id") or row.get("product_id")
            inventory_row = connection.execute(
                sa.select(
                    inventory_item.c.id,
                    inventory_item.c.item_type,
                    inventory_item.c.item_id,
                    inventory_item.c.variant_key,
                    inventory_item.c.factor_to_base,
                ).where(
                    inventory_item.c.item_type == "product",
                    inventory_item.c.item_id == target_item_id,
                    inventory_item.c.variant_key.is_(None),
                )
            ).mappings().first()

        if inventory_row is None and row.get("source_material_id") is not None:
            inventory_row = connection.execute(
                sa.select(
                    inventory_item.c.id,
                    inventory_item.c.item_type,
                    inventory_item.c.item_id,
                    inventory_item.c.variant_key,
                    inventory_item.c.factor_to_base,
                ).where(
                    inventory_item.c.item_type == "other_material",
                    inventory_item.c.item_id == row.get("source_material_id"),
                    inventory_item.c.variant_key.is_(None),
                )
            ).mappings().first()

        values = {
            "inventory_item_id_snapshot": None,
            "inventory_item_type_snapshot": None,
            "inventory_variant_key_snapshot": None,
            "qty_base_snapshot": None,
        }
        if inventory_row is not None:
            qty = Decimal(str(row.get("quantity") or 0))
            factor = Decimal(str(inventory_row.get("factor_to_base") or 1))
            values = {
                "inventory_item_id_snapshot": inventory_row.get("id"),
                "inventory_item_type_snapshot": inventory_row.get("item_type"),
                "inventory_variant_key_snapshot": inventory_row.get("variant_key"),
                "qty_base_snapshot": qty * factor,
            }

        connection.execute(
            project_product.update()
            .where(project_product.c.id == row["id"])
            .values(**values)
        )


def upgrade() -> None:
    op.add_column("project_product", sa.Column("inventory_item_id_snapshot", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("project_product", sa.Column("inventory_item_type_snapshot", sa.String(length=30), nullable=True))
    op.add_column("project_product", sa.Column("inventory_variant_key_snapshot", sa.String(length=50), nullable=True))
    op.add_column("project_product", sa.Column("qty_base_snapshot", sa.Numeric(18, 4), nullable=True))

    op.create_table(
        "inventory_audit_snapshot",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("project_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("batch_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("source_scope", sa.String(length=40), nullable=False),
        sa.Column("expected_rows", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("applied_rows", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("discrepancy_rows", postgresql.JSONB(astext_type=sa.Text()), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["created_by"], ["app_user.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_inventory_audit_snapshot_project_created", "inventory_audit_snapshot", ["project_id", "created_at"], unique=False)
    op.create_index("ix_inventory_audit_snapshot_batch", "inventory_audit_snapshot", ["batch_id"], unique=False)
    op.create_index("ix_inventory_audit_snapshot_source_scope", "inventory_audit_snapshot", ["source_scope"], unique=False)

    _backfill_project_product_inventory_snapshots()


def downgrade() -> None:
    op.drop_index("ix_inventory_audit_snapshot_source_scope", table_name="inventory_audit_snapshot")
    op.drop_index("ix_inventory_audit_snapshot_batch", table_name="inventory_audit_snapshot")
    op.drop_index("ix_inventory_audit_snapshot_project_created", table_name="inventory_audit_snapshot")
    op.drop_table("inventory_audit_snapshot")

    op.drop_column("project_product", "qty_base_snapshot")
    op.drop_column("project_product", "inventory_variant_key_snapshot")
    op.drop_column("project_product", "inventory_item_type_snapshot")
    op.drop_column("project_product", "inventory_item_id_snapshot")
