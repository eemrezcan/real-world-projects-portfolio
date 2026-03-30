"""create_project_folder_and_link_project

Revision ID: 6ff45e29cf45
Revises: 99c010ed8d38
Create Date: 2026-03-03 21:09:53.403981

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '6ff45e29cf45'
down_revision: Union[str, Sequence[str], None] = '99c010ed8d38'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "project_folder",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "created_by",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("app_user.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            onupdate=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("created_by", "name", name="uq_project_folder_owner_name"),
    )
    op.add_column("project", sa.Column("folder_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key(
        "fk_project_folder_id",
        "project",
        "project_folder",
        ["folder_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_project_folder_id", "project", ["folder_id"])


def downgrade() -> None:
    op.drop_index("ix_project_folder_id", table_name="project")
    op.drop_constraint("fk_project_folder_id", "project", type_="foreignkey")
    op.drop_column("project", "folder_id")
    op.drop_table("project_folder")
