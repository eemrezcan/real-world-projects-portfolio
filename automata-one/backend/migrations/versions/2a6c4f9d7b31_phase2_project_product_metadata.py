"""phase2 project product metadata

Revision ID: 2a6c4f9d7b31
Revises: 1f4b54d8a2c1
Create Date: 2026-03-10 00:40:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "2a6c4f9d7b31"
down_revision: Union[str, Sequence[str], None] = "1f4b54d8a2c1"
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

    if not _has_column(inspector, "project_product", "metadata"):
        op.add_column("project_product", sa.Column("metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=True))
    if not _has_column(inspector, "project_product", "migrated_from_type"):
        op.add_column("project_product", sa.Column("migrated_from_type", sa.String(length=30), nullable=True))
    if not _has_column(inspector, "project_product", "migrated_from_id"):
        op.add_column("project_product", sa.Column("migrated_from_id", postgresql.UUID(as_uuid=True), nullable=True))

    if not _has_check(inspector, "project_product", "ck_project_product_migrated_from_type"):
        op.create_check_constraint(
            "ck_project_product_migrated_from_type",
            "project_product",
            "migrated_from_type IS NULL OR migrated_from_type IN ('extra_profile','extra_glass','extra_material','extra_remote')",
        )
    if not _has_unique(inspector, "project_product", "uq_project_product_migrated_from"):
        op.create_unique_constraint(
            "uq_project_product_migrated_from",
            "project_product",
            ["migrated_from_type", "migrated_from_id"],
        )
    if not _has_index(inspector, "project_product", "ix_project_product_migrated_from"):
        op.create_index(
            "ix_project_product_migrated_from",
            "project_product",
            ["migrated_from_type", "migrated_from_id"],
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if _has_index(inspector, "project_product", "ix_project_product_migrated_from"):
        op.drop_index("ix_project_product_migrated_from", table_name="project_product")
    if _has_unique(inspector, "project_product", "uq_project_product_migrated_from"):
        op.drop_constraint("uq_project_product_migrated_from", "project_product", type_="unique")
    if _has_check(inspector, "project_product", "ck_project_product_migrated_from_type"):
        op.drop_constraint("ck_project_product_migrated_from_type", "project_product", type_="check")

    if _has_column(inspector, "project_product", "migrated_from_id"):
        op.drop_column("project_product", "migrated_from_id")
    if _has_column(inspector, "project_product", "migrated_from_type"):
        op.drop_column("project_product", "migrated_from_type")
    if _has_column(inspector, "project_product", "metadata"):
        op.drop_column("project_product", "metadata")
