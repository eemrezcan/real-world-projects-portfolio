"""add profile color to project profiles

Revision ID: b1a0f5f2c0c3
Revises: 8b24f0e7a1c2
Create Date: 2026-02-02 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "b1a0f5f2c0c3"
down_revision: Union[str, Sequence[str], None] = "8b24f0e7a1c2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "project_system_profile",
        sa.Column("profile_color_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "project_system_profile",
        sa.Column("profile_color_text", sa.String(length=50), nullable=True),
    )
    op.add_column(
        "project_extra_profile",
        sa.Column("profile_color_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "project_extra_profile",
        sa.Column("profile_color_text", sa.String(length=50), nullable=True),
    )

    op.create_foreign_key(
        "fk_project_system_profile_profile_color_id",
        "project_system_profile",
        "color",
        ["profile_color_id"],
        ["id"],
    )
    op.create_foreign_key(
        "fk_project_extra_profile_profile_color_id",
        "project_extra_profile",
        "color",
        ["profile_color_id"],
        ["id"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "fk_project_extra_profile_profile_color_id",
        "project_extra_profile",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_project_system_profile_profile_color_id",
        "project_system_profile",
        type_="foreignkey",
    )
    op.drop_column("project_extra_profile", "profile_color_text")
    op.drop_column("project_extra_profile", "profile_color_id")
    op.drop_column("project_system_profile", "profile_color_text")
    op.drop_column("project_system_profile", "profile_color_id")
