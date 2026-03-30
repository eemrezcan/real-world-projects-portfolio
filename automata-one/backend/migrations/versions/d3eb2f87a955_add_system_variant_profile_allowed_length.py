"""add system_variant_profile_allowed_length table

Revision ID: d3eb2f87a955
Revises: 24a8ac02b744
Create Date: 2025-12-20 00:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "d3eb2f87a955"
down_revision: Union[str, Sequence[str], None] = "24a8ac02b744"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "system_variant_profile_allowed_length",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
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
            "system_variant_id",
            "profile_length_id",
            name="uq_sv_profile_allowed_system_variant_id_profile_length_id",
        ),
    )
    op.create_index(
        "ix_sv_profile_allowed_system_variant_id",
        "system_variant_profile_allowed_length",
        ["system_variant_id"],
    )


def downgrade() -> None:
    op.drop_index(
        "ix_sv_profile_allowed_system_variant_id",
        table_name="system_variant_profile_allowed_length",
    )
    op.drop_table("system_variant_profile_allowed_length")

