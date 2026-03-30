"""phase4 create pricing and discount tables

Revision ID: 7a4e9b2c1d30
Revises: 6c1e8a9f4d22
Create Date: 2026-03-06 00:15:00.000000

"""

from __future__ import annotations

from typing import Sequence, Union
from uuid import uuid4

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "7a4e9b2c1d30"
down_revision: Union[str, Sequence[str], None] = "6c1e8a9f4d22"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "price_list",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("currency", sa.String(length=5), nullable=False, server_default=sa.text("'TRY'")),
        sa.Column("price_type", sa.String(length=20), nullable=False, server_default=sa.text("'multiplier'")),
        sa.Column("default_multiplier", sa.Numeric(8, 4), nullable=False, server_default=sa.text("1.0000")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("price_type IN ('multiplier','fixed')", name="ck_price_list_price_type"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_price_list_active", "price_list", ["is_active"])
    op.create_index(
        "ux_price_list_single_default",
        "price_list",
        ["is_default"],
        unique=True,
        postgresql_where=sa.text("is_default = true"),
    )

    op.create_table(
        "customer_group",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("price_list_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["price_list_id"], ["price_list.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name", name="uq_customer_group_name"),
    )
    op.create_index("ix_customer_group_active", "customer_group", ["is_active"])
    op.create_index("ix_customer_group_sort", "customer_group", ["sort_order"])

    op.create_table(
        "price_list_item",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("price_list_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("item_type", sa.String(length=30), nullable=False),
        sa.Column("item_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("multiplier", sa.Numeric(8, 4), nullable=True),
        sa.Column("fixed_price", sa.Numeric(12, 2), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint(
            "item_type IN ('profile','glass','other_material','remote')",
            name="ck_price_list_item_type",
        ),
        sa.ForeignKeyConstraint(["price_list_id"], ["price_list.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("price_list_id", "item_type", "item_id", name="uq_price_list_item"),
    )
    op.create_index("ix_price_list_item_list", "price_list_item", ["price_list_id"])

    op.create_table(
        "order_discount",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("scope", sa.String(length=20), nullable=False),
        sa.Column("line_item_type", sa.String(length=30), nullable=True),
        sa.Column("line_item_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("discount_type", sa.String(length=20), nullable=False),
        sa.Column("discount_value", sa.Numeric(12, 4), nullable=False),
        sa.Column("discount_amount", sa.Numeric(12, 2), nullable=False, server_default=sa.text("0")),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("applied_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("scope IN ('order','line')", name="ck_order_discount_scope"),
        sa.CheckConstraint("discount_type IN ('percent','amount')", name="ck_order_discount_type"),
        sa.ForeignKeyConstraint(["order_id"], ["order.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["applied_by"], ["app_user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_order_discount_order", "order_discount", ["order_id"])
    op.create_index("ix_order_discount_scope", "order_discount", ["scope"])

    op.add_column("customer", sa.Column("customer_group_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key(
        "fk_customer_customer_group_id",
        "customer",
        "customer_group",
        ["customer_group_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_customer_group_id", "customer", ["customer_group_id"])

    op.add_column("app_user", sa.Column("price_list_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key(
        "fk_app_user_price_list_id",
        "app_user",
        "price_list",
        ["price_list_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.add_column("glass_type", sa.Column("unit_price", sa.Numeric(), nullable=True))

    price_list = sa.table(
        "price_list",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("name", sa.String()),
        sa.column("description", sa.Text()),
        sa.column("currency", sa.String()),
        sa.column("price_type", sa.String()),
        sa.column("default_multiplier", sa.Numeric()),
        sa.column("is_active", sa.Boolean()),
        sa.column("is_default", sa.Boolean()),
    )
    op.bulk_insert(
        price_list,
        [
            {
                "id": uuid4(),
                "name": "Default Price List",
                "description": "Auto-seeded default price list for phase 4",
                "currency": "TRY",
                "price_type": "multiplier",
                "default_multiplier": 1.0000,
                "is_active": True,
                "is_default": True,
            }
        ],
    )


def downgrade() -> None:
    op.drop_column("glass_type", "unit_price")

    op.drop_constraint("fk_app_user_price_list_id", "app_user", type_="foreignkey")
    op.drop_column("app_user", "price_list_id")

    op.drop_index("ix_customer_group_id", table_name="customer")
    op.drop_constraint("fk_customer_customer_group_id", "customer", type_="foreignkey")
    op.drop_column("customer", "customer_group_id")

    op.drop_index("ix_order_discount_scope", table_name="order_discount")
    op.drop_index("ix_order_discount_order", table_name="order_discount")
    op.drop_table("order_discount")

    op.drop_index("ix_price_list_item_list", table_name="price_list_item")
    op.drop_table("price_list_item")

    op.drop_index("ix_customer_group_sort", table_name="customer_group")
    op.drop_index("ix_customer_group_active", table_name="customer_group")
    op.drop_table("customer_group")

    op.drop_index("ux_price_list_single_default", table_name="price_list")
    op.drop_index("ix_price_list_active", table_name="price_list")
    op.drop_table("price_list")
