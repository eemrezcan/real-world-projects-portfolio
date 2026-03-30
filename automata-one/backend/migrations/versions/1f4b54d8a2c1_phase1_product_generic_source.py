"""phase1 product generic source

Revision ID: 1f4b54d8a2c1
Revises: a7c8d9e0f1a2
Create Date: 2026-03-09 23:30:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "1f4b54d8a2c1"
down_revision: Union[str, Sequence[str], None] = "a7c8d9e0f1a2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(inspector: sa.Inspector, table_name: str, column_name: str) -> bool:
    return any(col["name"] == column_name for col in inspector.get_columns(table_name))


def _has_check(inspector: sa.Inspector, table_name: str, check_name: str) -> bool:
    return any(check["name"] == check_name for check in inspector.get_check_constraints(table_name))


def _has_index(inspector: sa.Inspector, table_name: str, index_name: str) -> bool:
    return any(index["name"] == index_name for index in inspector.get_indexes(table_name))


def _has_unique(inspector: sa.Inspector, table_name: str, constraint_name: str) -> bool:
    return any(constraint["name"] == constraint_name for constraint in inspector.get_unique_constraints(table_name))


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not _has_column(inspector, "product", "product_type"):
        op.add_column(
            "product",
            sa.Column("product_type", sa.String(length=30), nullable=False, server_default="component"),
        )
    if not _has_column(inspector, "product", "source_type"):
        op.add_column("product", sa.Column("source_type", sa.String(length=30), nullable=True))
    if not _has_column(inspector, "product", "source_id"):
        op.add_column("product", sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=True))

    op.execute(
        """
        UPDATE product
        SET
            product_type = COALESCE(NULLIF(product_type, ''), 'component'),
            source_type = CASE
                WHEN source_type IS NOT NULL THEN source_type
                WHEN source_material_id IS NOT NULL THEN 'other_material'
                ELSE NULL
            END,
            source_id = CASE
                WHEN source_id IS NOT NULL THEN source_id
                WHEN source_material_id IS NOT NULL THEN source_material_id
                ELSE NULL
            END
        """
    )

    op.alter_column(
        "product",
        "base_price",
        existing_type=sa.Numeric(precision=12, scale=4),
        nullable=True,
        server_default=None,
    )

    if not _has_check(inspector, "product", "ck_product_product_type"):
        op.create_check_constraint(
            "ck_product_product_type",
            "product",
            "product_type IN ('component','system')",
        )
    if not _has_check(inspector, "product", "ck_product_source_type"):
        op.create_check_constraint(
            "ck_product_source_type",
            "product",
            "source_type IS NULL OR source_type IN ('profile','glass_type','other_material','remote')",
        )
    if not _has_unique(inspector, "product", "uq_product_source"):
        op.create_unique_constraint("uq_product_source", "product", ["source_type", "source_id"])
    if not _has_index(inspector, "product", "ix_product_source_type_id"):
        op.create_index("ix_product_source_type_id", "product", ["source_type", "source_id"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    op.execute(
        """
        UPDATE product
        SET base_price = COALESCE(base_price, 0)
        """
    )

    op.alter_column(
        "product",
        "base_price",
        existing_type=sa.Numeric(precision=12, scale=4),
        nullable=False,
        server_default="0",
    )

    if _has_index(inspector, "product", "ix_product_source_type_id"):
        op.drop_index("ix_product_source_type_id", table_name="product")
    if _has_unique(inspector, "product", "uq_product_source"):
        op.drop_constraint("uq_product_source", "product", type_="unique")
    if _has_check(inspector, "product", "ck_product_source_type"):
        op.drop_constraint("ck_product_source_type", "product", type_="check")
    if _has_check(inspector, "product", "ck_product_product_type"):
        op.drop_constraint("ck_product_product_type", "product", type_="check")

    if _has_column(inspector, "product", "source_id"):
        op.drop_column("product", "source_id")
    if _has_column(inspector, "product", "source_type"):
        op.drop_column("product", "source_type")
    if _has_column(inspector, "product", "product_type"):
        op.drop_column("product", "product_type")
