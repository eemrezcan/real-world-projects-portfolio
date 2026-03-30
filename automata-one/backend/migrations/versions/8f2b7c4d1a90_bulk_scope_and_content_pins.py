"""bulk scope rename and content pins

Revision ID: 8f2b7c4d1a90
Revises: 7b1c9d2e4f60
Create Date: 2026-03-07 21:10:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "8f2b7c4d1a90"
down_revision: Union[str, Sequence[str], None] = "7b1c9d2e4f60"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(inspector: sa.Inspector, table_name: str, column_name: str) -> bool:
    return any(col["name"] == column_name for col in inspector.get_columns(table_name))


def _has_check_constraint(inspector: sa.Inspector, table_name: str, constraint_name: str) -> bool:
    return any(row.get("name") == constraint_name for row in inspector.get_check_constraints(table_name))


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if _has_check_constraint(inspector, "bulk_optimization", "ck_bulk_optimization_type"):
        op.drop_constraint("ck_bulk_optimization_type", "bulk_optimization", type_="check")

    inspector = sa.inspect(bind)
    if _has_column(inspector, "bulk_optimization", "optimization_type") and not _has_column(
        inspector, "bulk_optimization", "optimization_scope"
    ):
        op.alter_column(
            "bulk_optimization",
            "optimization_type",
            new_column_name="optimization_scope",
            existing_type=sa.String(length=30),
        )

    inspector = sa.inspect(bind)
    if not _has_column(inspector, "bulk_optimization", "project_content_pins"):
        op.add_column(
            "bulk_optimization",
            sa.Column("project_content_pins", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        )

    inspector = sa.inspect(bind)
    if not _has_check_constraint(inspector, "bulk_optimization", "ck_bulk_optimization_scope"):
        op.create_check_constraint(
            "ck_bulk_optimization_scope",
            "bulk_optimization",
            "optimization_scope IN ('mixed')",
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if _has_check_constraint(inspector, "bulk_optimization", "ck_bulk_optimization_scope"):
        op.drop_constraint("ck_bulk_optimization_scope", "bulk_optimization", type_="check")

    inspector = sa.inspect(bind)
    if _has_column(inspector, "bulk_optimization", "project_content_pins"):
        op.drop_column("bulk_optimization", "project_content_pins")

    inspector = sa.inspect(bind)
    if _has_column(inspector, "bulk_optimization", "optimization_scope") and not _has_column(
        inspector, "bulk_optimization", "optimization_type"
    ):
        op.alter_column(
            "bulk_optimization",
            "optimization_scope",
            new_column_name="optimization_type",
            existing_type=sa.String(length=30),
        )

    inspector = sa.inspect(bind)
    if not _has_check_constraint(inspector, "bulk_optimization", "ck_bulk_optimization_type"):
        op.create_check_constraint(
            "ck_bulk_optimization_type",
            "bulk_optimization",
            "optimization_type IN ('mixed')",
        )
