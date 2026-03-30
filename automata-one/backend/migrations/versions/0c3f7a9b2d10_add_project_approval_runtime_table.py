"""add project approval runtime table

Revision ID: 0c3f7a9b2d10
Revises: d7e8f9a0b1c2
Create Date: 2026-03-20 19:15:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "0c3f7a9b2d10"
down_revision: Union[str, Sequence[str], None] = "d7e8f9a0b1c2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "project_approval_runtime",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("project_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("sync_state", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("approval_state", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("processing_lock_token", sa.String(length=64), nullable=True),
        sa.Column("processing_locked_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("last_worker_mode", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id"),
    )
    op.create_index(
        "ix_project_approval_runtime_updated_at",
        "project_approval_runtime",
        ["updated_at"],
        unique=False,
    )
    op.create_index(
        "ix_project_approval_runtime_processing_locked_at",
        "project_approval_runtime",
        ["processing_locked_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_project_approval_runtime_processing_locked_at", table_name="project_approval_runtime")
    op.drop_index("ix_project_approval_runtime_updated_at", table_name="project_approval_runtime")
    op.drop_table("project_approval_runtime")
