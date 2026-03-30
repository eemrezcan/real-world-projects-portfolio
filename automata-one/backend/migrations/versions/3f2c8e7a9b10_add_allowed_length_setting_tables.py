"""add allowed length setting tables

Revision ID: 3f2c8e7a9b10
Revises: ee19ee46d9f7
Create Date: 2025-12-21 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "3f2c8e7a9b10"
down_revision: Union[str, Sequence[str], None] = "ee19ee46d9f7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "system_variant_profile_allowed_length_setting",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "system_variant_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("system_variant.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "profile_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("profile.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("mode", sa.String(length=10), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            onupdate=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint(
            "system_variant_id",
            "profile_id",
            name="uq_svpal_setting_system_variant_id_profile_id",
        ),
        sa.CheckConstraint(
            "mode IN ('ALL','SUBSET','NONE')",
            name="ck_svpal_setting_mode",
        ),
    )
    op.create_index(
        "ix_svpal_setting_system_variant_id",
        "system_variant_profile_allowed_length_setting",
        ["system_variant_id"],
    )
    op.create_index(
        "ix_svpal_setting_profile_id",
        "system_variant_profile_allowed_length_setting",
        ["profile_id"],
    )

    op.create_table(
        "project_variant_profile_allowed_length_setting",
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
            "profile_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("profile.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("mode", sa.String(length=10), nullable=False),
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
            "profile_id",
            name="uq_pvpal_setting_project_variant_profile",
        ),
        sa.CheckConstraint(
            "mode IN ('INHERIT','SUBSET','NONE')",
            name="ck_pvpal_setting_mode",
        ),
    )
    op.create_index(
        "ix_pvpal_setting_project_id",
        "project_variant_profile_allowed_length_setting",
        ["project_id"],
    )
    op.create_index(
        "ix_pvpal_setting_project_variant_id",
        "project_variant_profile_allowed_length_setting",
        ["project_id", "system_variant_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_pvpal_setting_project_variant_id",
        table_name="project_variant_profile_allowed_length_setting",
    )
    op.drop_index(
        "ix_pvpal_setting_project_id",
        table_name="project_variant_profile_allowed_length_setting",
    )
    op.drop_table("project_variant_profile_allowed_length_setting")

    op.drop_index(
        "ix_svpal_setting_profile_id",
        table_name="system_variant_profile_allowed_length_setting",
    )
    op.drop_index(
        "ix_svpal_setting_system_variant_id",
        table_name="system_variant_profile_allowed_length_setting",
    )
    op.drop_table("system_variant_profile_allowed_length_setting")

