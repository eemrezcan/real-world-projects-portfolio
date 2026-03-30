"""create_optimization_and_pricing_snapshot_tables

Revision ID: 3682020b6a1a
Revises: 6ff45e29cf45
Create Date: 2026-03-03 21:09:53.674016

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '3682020b6a1a'
down_revision: Union[str, Sequence[str], None] = '6ff45e29cf45'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "project_optimization",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "project_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("project.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("optimization_type", sa.String(length=30), nullable=False),
        sa.Column("engine_used", sa.String(length=50), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="current"),
        sa.Column("results", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("deductions", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("optimized_at", sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column(
            "created_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("app_user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.UniqueConstraint("project_id", "optimization_type", name="uq_project_optimization_project_type"),
        sa.CheckConstraint(
            "optimization_type IN ('profile','other_material')",
            name="ck_project_optimization_type",
        ),
        sa.CheckConstraint(
            "status IN ('current','stale','none')",
            name="ck_project_optimization_status",
        ),
    )
    op.create_index("ix_project_optimization_project_id", "project_optimization", ["project_id"])

    op.create_table(
        "bulk_optimization",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("optimization_type", sa.String(length=30), nullable=False),
        sa.Column("engine_used", sa.String(length=50), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False, server_default="current"),
        sa.Column("results", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("deductions", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("project_ids", postgresql.ARRAY(postgresql.UUID(as_uuid=True)), nullable=False),
        sa.Column(
            "folder_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("project_folder.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("applied_to_stock", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("optimized_at", sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column(
            "created_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("app_user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.CheckConstraint(
            "optimization_type IN ('profile','other_material')",
            name="ck_bulk_optimization_type",
        ),
    )
    op.create_index("ix_bulk_optimization_folder_id", "bulk_optimization", ["folder_id"])

    op.create_table(
        "project_pricing_snapshot",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "project_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("project.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("mode", sa.String(length=20), nullable=False),
        sa.Column("rows", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("totals", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("app_user.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index(
        "ix_project_pricing_snapshot_project_id",
        "project_pricing_snapshot",
        ["project_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_project_pricing_snapshot_project_id", table_name="project_pricing_snapshot")
    op.drop_table("project_pricing_snapshot")

    op.drop_index("ix_bulk_optimization_folder_id", table_name="bulk_optimization")
    op.drop_table("bulk_optimization")

    op.drop_index("ix_project_optimization_project_id", table_name="project_optimization")
    op.drop_table("project_optimization")
