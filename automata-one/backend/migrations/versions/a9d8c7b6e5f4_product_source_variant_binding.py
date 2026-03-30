"""product source variant binding

Revision ID: a9d8c7b6e5f4
Revises: 92b1c4d5e6f7
Create Date: 2026-03-26 00:30:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy import inspect


# revision identifiers, used by Alembic.
revision = "a9d8c7b6e5f4"
down_revision = "92b1c4d5e6f7"
branch_labels = None
depends_on = None


def _has_column(inspector, table: str, column: str) -> bool:
    return any(col.get("name") == column for col in inspector.get_columns(table))


def _has_index(inspector, table: str, index_name: str) -> bool:
    return any(index.get("name") == index_name for index in inspector.get_indexes(table))


def _has_check(inspector, table: str, check_name: str) -> bool:
    return any(constraint.get("name") == check_name for constraint in inspector.get_check_constraints(table))


def _has_unique(inspector, table: str, unique_name: str) -> bool:
    return any(constraint.get("name") == unique_name for constraint in inspector.get_unique_constraints(table))


def _has_fk(inspector, table: str, fk_name: str) -> bool:
    return any(fk.get("name") == fk_name for fk in inspector.get_foreign_keys(table))


def upgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)

    if not _has_column(inspector, "product", "source_variant_id"):
        op.add_column("product", sa.Column("source_variant_id", postgresql.UUID(as_uuid=True), nullable=True))
        inspector = inspect(bind)

    if not _has_fk(inspector, "product", "fk_product_source_variant_id"):
        op.create_foreign_key(
            "fk_product_source_variant_id",
            "product",
            "other_material_variant",
            ["source_variant_id"],
            ["id"],
            ondelete="SET NULL",
        )
        inspector = inspect(bind)

    if _has_unique(inspector, "product", "uq_product_source"):
        op.drop_constraint("uq_product_source", "product", type_="unique")
        inspector = inspect(bind)

    if _has_index(inspector, "product", "ix_product_source_type_id"):
        op.drop_index("ix_product_source_type_id", table_name="product")
        inspector = inspect(bind)

    if not _has_check(inspector, "product", "ck_product_source_variant_type"):
        op.create_check_constraint(
            "ck_product_source_variant_type",
            "product",
            "source_variant_id IS NULL OR source_type = 'other_material'",
        )
        inspector = inspect(bind)

    if not _has_unique(inspector, "product", "uq_product_source_variant_tuple"):
        op.create_unique_constraint(
            "uq_product_source_variant_tuple",
            "product",
            ["source_type", "source_id", "source_variant_id"],
        )
        inspector = inspect(bind)

    if not _has_index(inspector, "product", "ix_product_source_binding"):
        op.create_index(
            "ix_product_source_binding",
            "product",
            ["source_type", "source_id", "source_variant_id"],
            unique=False,
        )
        inspector = inspect(bind)

    if not _has_index(inspector, "product", "uq_product_source_without_variant"):
        op.create_index(
            "uq_product_source_without_variant",
            "product",
            ["source_type", "source_id"],
            unique=True,
            postgresql_where=sa.text("source_variant_id IS NULL"),
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = inspect(bind)

    if _has_index(inspector, "product", "uq_product_source_without_variant"):
        op.drop_index("uq_product_source_without_variant", table_name="product")
        inspector = inspect(bind)

    if _has_index(inspector, "product", "ix_product_source_binding"):
        op.drop_index("ix_product_source_binding", table_name="product")
        inspector = inspect(bind)

    if _has_unique(inspector, "product", "uq_product_source_variant_tuple"):
        op.drop_constraint("uq_product_source_variant_tuple", "product", type_="unique")
        inspector = inspect(bind)

    if _has_check(inspector, "product", "ck_product_source_variant_type"):
        op.drop_constraint("ck_product_source_variant_type", "product", type_="check")
        inspector = inspect(bind)

    if _has_fk(inspector, "product", "fk_product_source_variant_id"):
        op.drop_constraint("fk_product_source_variant_id", "product", type_="foreignkey")
        inspector = inspect(bind)

    if _has_column(inspector, "product", "source_variant_id"):
        op.drop_column("product", "source_variant_id")
        inspector = inspect(bind)

    if not _has_unique(inspector, "product", "uq_product_source"):
        op.create_unique_constraint("uq_product_source", "product", ["source_type", "source_id"])
        inspector = inspect(bind)

    if not _has_index(inspector, "product", "ix_product_source_type_id"):
        op.create_index("ix_product_source_type_id", "product", ["source_type", "source_id"], unique=False)
