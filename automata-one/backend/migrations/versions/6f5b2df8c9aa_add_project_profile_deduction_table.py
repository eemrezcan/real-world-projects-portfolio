"""add project profile deduction table

Revision ID: 6f5b2df8c9aa
Revises: 11e6b6f0c1d9
Create Date: 2026-03-02 23:55:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "6f5b2df8c9aa"
down_revision: Union[str, Sequence[str], None] = "11e6b6f0c1d9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "project_profile_deduction",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("project_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("profile_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("variant_key", sa.String(length=50), nullable=False),
        sa.Column("qty", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["profile_id"], ["profile.id"]),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "project_id",
            "profile_id",
            "variant_key",
            name="uq_project_profile_deduction_project_profile_variant",
        ),
        sa.CheckConstraint("qty > 0", name="ck_project_profile_deduction_qty_positive"),
        sa.CheckConstraint("btrim(variant_key) <> ''", name="ck_project_profile_deduction_variant_key_non_empty"),
    )
    op.create_index(
        "ix_project_profile_deduction_project_id",
        "project_profile_deduction",
        ["project_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_project_profile_deduction_project_id", table_name="project_profile_deduction")
    op.drop_table("project_profile_deduction")
