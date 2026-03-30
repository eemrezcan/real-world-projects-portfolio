"""add product and product variant tables

Revision ID: 9c4d5e6f7a81
Revises: 8f2b7c4d1a90
Create Date: 2026-03-08 13:40:00.000000

"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "9c4d5e6f7a81"
down_revision: Union[str, Sequence[str], None] = "8f2b7c4d1a90"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "product",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("photo_url", sa.String(length=500), nullable=True),
        sa.Column("pricing_type", sa.String(length=20), server_default="adetli", nullable=False),
        sa.Column("sales_type", sa.String(length=20), server_default="standart", nullable=False),
        sa.Column("base_price", sa.Numeric(12, 4), server_default="0", nullable=False),
        sa.Column("unit", sa.String(length=10), server_default="adet", nullable=False),
        sa.Column("is_marketplace_visible", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("source_material_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("category", sa.String(length=100), nullable=True),
        sa.Column("sort_index", sa.Integer(), server_default="0", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("is_deleted", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("pricing_type IN ('adetli','olculu')", name="ck_product_pricing_type"),
        sa.CheckConstraint("sales_type IN ('standart','varyantli')", name="ck_product_sales_type"),
        sa.CheckConstraint("unit IN ('adet','m2','m','kg')", name="ck_product_unit"),
        sa.ForeignKeyConstraint(["source_material_id"], ["other_material.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_product_name", "product", ["name"])
    op.create_index("ix_product_category", "product", ["category"])
    op.create_index("ix_product_marketplace", "product", ["is_marketplace_visible"])
    op.create_index("ix_product_active", "product", ["is_active"])
    op.create_index("ix_product_sort_index", "product", ["sort_index"])

    op.create_table(
        "product_variant",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("label", sa.String(length=255), nullable=False),
        sa.Column("sku", sa.String(length=100), nullable=True),
        sa.Column("price_override", sa.Numeric(12, 4), nullable=True),
        sa.Column("weight", sa.Numeric(10, 4), nullable=True),
        sa.Column("attributes", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("inventory_item_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("is_marketplace_visible", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("sort_index", sa.Integer(), server_default="0", nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["inventory_item_id"], ["inventory_item.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["product_id"], ["product.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("sku", name="uq_product_variant_sku"),
    )
    op.create_index("ix_product_variant_product_id", "product_variant", ["product_id"])
    op.create_index("ix_product_variant_marketplace", "product_variant", ["is_marketplace_visible"])
    op.create_index("ix_product_variant_sort_index", "product_variant", ["sort_index"])


def downgrade() -> None:
    op.drop_index("ix_product_variant_sort_index", table_name="product_variant")
    op.drop_index("ix_product_variant_marketplace", table_name="product_variant")
    op.drop_index("ix_product_variant_product_id", table_name="product_variant")
    op.drop_table("product_variant")

    op.drop_index("ix_product_sort_index", table_name="product")
    op.drop_index("ix_product_active", table_name="product")
    op.drop_index("ix_product_marketplace", table_name="product")
    op.drop_index("ix_product_category", table_name="product")
    op.drop_index("ix_product_name", table_name="product")
    op.drop_table("product")
