"""phase02 02 project computed systems

Revision ID: 92b1c4d5e6f7
Revises: 8e7c6b5a4d31
Create Date: 2026-03-24 20:05:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "92b1c4d5e6f7"
down_revision: Union[str, Sequence[str], None] = "8e7c6b5a4d31"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(inspector: sa.Inspector, table_name: str) -> bool:
    return table_name in inspector.get_table_names()


def _has_index(inspector: sa.Inspector, table_name: str, index_name: str) -> bool:
    return any(index.get("name") == index_name for index in inspector.get_indexes(table_name))


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not _has_table(inspector, "project_computed_system"):
        op.create_table(
            "project_computed_system",
            sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("project_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("terminal_subchild_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("catalog_snapshot_id", sa.String(length=96), nullable=True),
            sa.Column("candidate_token_hash", sa.String(length=64), nullable=False),
            sa.Column("candidate_fingerprint", sa.String(length=80), nullable=False),
            sa.Column("computed_payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
            sa.Column("client_context", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
            sa.Column("submitted_by", postgresql.UUID(as_uuid=True), nullable=True),
            sa.Column("created_at", sa.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
            sa.ForeignKeyConstraint(["project_id"], ["project.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["submitted_by"], ["app_user.id"], ondelete="SET NULL"),
            sa.PrimaryKeyConstraint("id"),
        )

    inspector = sa.inspect(bind)
    if _has_table(inspector, "project_computed_system"):
        if not _has_index(inspector, "project_computed_system", "ix_project_computed_system_project_id"):
            op.create_index(
                "ix_project_computed_system_project_id",
                "project_computed_system",
                ["project_id"],
                unique=False,
            )
        if not _has_index(inspector, "project_computed_system", "ix_project_computed_system_terminal_subchild_id"):
            op.create_index(
                "ix_project_computed_system_terminal_subchild_id",
                "project_computed_system",
                ["terminal_subchild_id"],
                unique=False,
            )
        if not _has_index(inspector, "project_computed_system", "ix_project_computed_system_submitted_by"):
            op.create_index(
                "ix_project_computed_system_submitted_by",
                "project_computed_system",
                ["submitted_by"],
                unique=False,
            )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if _has_table(inspector, "project_computed_system"):
        if _has_index(inspector, "project_computed_system", "ix_project_computed_system_submitted_by"):
            op.drop_index("ix_project_computed_system_submitted_by", table_name="project_computed_system")
        if _has_index(inspector, "project_computed_system", "ix_project_computed_system_terminal_subchild_id"):
            op.drop_index("ix_project_computed_system_terminal_subchild_id", table_name="project_computed_system")
        if _has_index(inspector, "project_computed_system", "ix_project_computed_system_project_id"):
            op.drop_index("ix_project_computed_system_project_id", table_name="project_computed_system")
        op.drop_table("project_computed_system")
