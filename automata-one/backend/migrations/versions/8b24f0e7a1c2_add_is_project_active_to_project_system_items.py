"""add is_project_active to project system items

Revision ID: 8b24f0e7a1c2
Revises: 3f2c8e7a9b10
Create Date: 2026-02-01 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "8b24f0e7a1c2"
down_revision: Union[str, Sequence[str], None] = "3f2c8e7a9b10"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "project_system_profile",
        sa.Column("is_project_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )
    op.add_column(
        "project_system_glass",
        sa.Column("is_project_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )
    op.add_column(
        "project_system_material",
        sa.Column("is_project_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )
    op.add_column(
        "project_system_remote",
        sa.Column("is_project_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )

    op.execute(
        "UPDATE project_system_profile SET is_project_active = TRUE WHERE is_project_active IS NULL;"
    )
    op.execute(
        "UPDATE project_system_glass SET is_project_active = TRUE WHERE is_project_active IS NULL;"
    )
    op.execute(
        "UPDATE project_system_material SET is_project_active = TRUE WHERE is_project_active IS NULL;"
    )
    op.execute(
        "UPDATE project_system_remote SET is_project_active = TRUE WHERE is_project_active IS NULL;"
    )


def downgrade() -> None:
    op.drop_column("project_system_remote", "is_project_active")
    op.drop_column("project_system_material", "is_project_active")
    op.drop_column("project_system_glass", "is_project_active")
    op.drop_column("project_system_profile", "is_project_active")
