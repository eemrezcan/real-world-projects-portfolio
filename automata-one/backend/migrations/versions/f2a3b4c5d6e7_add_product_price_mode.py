"""add product price_mode and source binding uniqueness by mode

Revision ID: f2a3b4c5d6e7
Revises: e9f0a1b2c3d4
Create Date: 2026-03-26 22:30:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "f2a3b4c5d6e7"
down_revision = "e9f0a1b2c3d4"
branch_labels = None
depends_on = None


def _has_column(inspector: sa.Inspector, table_name: str, column_name: str) -> bool:
    return any(col.get("name") == column_name for col in inspector.get_columns(table_name))


def _has_index(inspector: sa.Inspector, table_name: str, index_name: str) -> bool:
    return any(index.get("name") == index_name for index in inspector.get_indexes(table_name))


def _has_unique(inspector: sa.Inspector, table_name: str, unique_name: str) -> bool:
    return any(constraint.get("name") == unique_name for constraint in inspector.get_unique_constraints(table_name))


def _has_check(inspector: sa.Inspector, table_name: str, check_name: str) -> bool:
    return any(constraint.get("name") == check_name for constraint in inspector.get_check_constraints(table_name))


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not _has_column(inspector, "product", "price_mode"):
        op.add_column(
            "product",
            sa.Column("price_mode", sa.String(length=20), nullable=False, server_default="default"),
        )

    op.execute("UPDATE product SET price_mode = 'default' WHERE price_mode IS NULL")
    op.execute(
        "UPDATE product SET price_mode = 'press' "
        "WHERE source_type = 'profile' AND source_variant_id IS NOT NULL AND price_mode = 'default'"
    )

    inspector = sa.inspect(bind)
    if _has_unique(inspector, "product", "uq_product_source_variant_tuple"):
        op.drop_constraint("uq_product_source_variant_tuple", "product", type_="unique")

    inspector = sa.inspect(bind)
    if _has_index(inspector, "product", "ix_product_source_binding"):
        op.drop_index("ix_product_source_binding", table_name="product")

    inspector = sa.inspect(bind)
    if _has_index(inspector, "product", "uq_product_source_without_variant"):
        op.drop_index("uq_product_source_without_variant", table_name="product")

    inspector = sa.inspect(bind)
    if not _has_check(inspector, "product", "ck_product_price_mode"):
        op.create_check_constraint(
            "ck_product_price_mode",
            "product",
            "price_mode IN ('default','press','painted')",
        )

    op.create_unique_constraint(
        "uq_product_source_variant_tuple",
        "product",
        ["source_type", "source_id", "source_variant_id", "price_mode"],
    )
    op.create_index(
        "ix_product_source_binding",
        "product",
        ["source_type", "source_id", "source_variant_id", "price_mode"],
        unique=False,
    )
    op.create_index(
        "uq_product_source_without_variant",
        "product",
        ["source_type", "source_id", "price_mode"],
        unique=True,
        postgresql_where=sa.text("source_variant_id IS NULL"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    op.execute("UPDATE product SET price_mode = 'default' WHERE price_mode IS NULL")
    # When rolling back, collapse potential per-mode duplicates to preserve old unique key.
    op.execute(
        """
        DELETE FROM product p
        USING (
          SELECT id
          FROM (
            SELECT id,
                   ROW_NUMBER() OVER (
                     PARTITION BY source_type, source_id, source_variant_id
                     ORDER BY created_at ASC, id ASC
                   ) AS rn
            FROM product
            WHERE is_deleted = false
          ) ranked
          WHERE ranked.rn > 1
        ) d
        WHERE p.id = d.id
        """
    )

    inspector = sa.inspect(bind)
    if _has_index(inspector, "product", "uq_product_source_without_variant"):
        op.drop_index("uq_product_source_without_variant", table_name="product")

    inspector = sa.inspect(bind)
    if _has_index(inspector, "product", "ix_product_source_binding"):
        op.drop_index("ix_product_source_binding", table_name="product")

    inspector = sa.inspect(bind)
    if _has_unique(inspector, "product", "uq_product_source_variant_tuple"):
        op.drop_constraint("uq_product_source_variant_tuple", "product", type_="unique")

    inspector = sa.inspect(bind)
    if _has_check(inspector, "product", "ck_product_price_mode"):
        op.drop_constraint("ck_product_price_mode", "product", type_="check")

    op.create_unique_constraint(
        "uq_product_source_variant_tuple",
        "product",
        ["source_type", "source_id", "source_variant_id"],
    )
    op.create_index(
        "ix_product_source_binding",
        "product",
        ["source_type", "source_id", "source_variant_id"],
        unique=False,
    )
    op.create_index(
        "uq_product_source_without_variant",
        "product",
        ["source_type", "source_id"],
        unique=True,
        postgresql_where=sa.text("source_variant_id IS NULL"),
    )

    inspector = sa.inspect(bind)
    if _has_column(inspector, "product", "price_mode"):
        op.drop_column("product", "price_mode")
