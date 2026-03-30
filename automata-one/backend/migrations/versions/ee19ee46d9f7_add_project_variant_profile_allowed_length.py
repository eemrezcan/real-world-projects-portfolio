"""add project_variant_profile_allowed_length table

Revision ID: ee19ee46d9f7
Revises: d3eb2f87a955
Create Date: 2025-12-20 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "ee19ee46d9f7"
down_revision: Union[str, Sequence[str], None] = "d3eb2f87a955"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "project_variant_profile_allowed_length",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "project_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("project.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "system_variant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("system_variant.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "profile_length_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("profile_length.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            onupdate=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "project_id",
            "system_variant_id",
            "profile_length_id",
            name="uq_pvpal_project_variant_profile_length",
        ),
    )
    op.create_index(
        "ix_proj_var_profile_allowed_project_variant",
        "project_variant_profile_allowed_length",
        ["project_id", "system_variant_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_proj_var_profile_allowed_project_variant",
        table_name="project_variant_profile_allowed_length",
    )
    op.drop_table("project_variant_profile_allowed_length")
