"""drop_profile_pricing_tables

Revision ID: 7f91fed6f2ff
Revises: 329857f88663
Create Date: 2026-03-03 21:09:52.577717

"""
from typing import Sequence, Union
import uuid

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '7f91fed6f2ff'
down_revision: Union[str, Sequence[str], None] = '329857f88663'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_table("profile_pricing_override")
    op.drop_table("profile_pricing_config")


def downgrade() -> None:
    op.create_table(
        "profile_pricing_config",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("singleton_key", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("genel_fiyat", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("profil_press_fiyat", sa.Numeric(), nullable=False, server_default="0"),
        sa.Column("profil_boyali_fiyat", sa.Numeric(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            onupdate=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("singleton_key", name="uq_profile_pricing_config_singleton_key"),
    )
    op.create_table(
        "profile_pricing_override",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "config_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("profile_pricing_config.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "profile_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("profile.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("profil_press_fiyat", sa.Numeric(), nullable=False, server_default="0"),
        sa.Column("profil_boyali_fiyat", sa.Numeric(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            onupdate=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("profile_id", name="uq_profile_pricing_override_profile"),
    )
    profile_pricing_config = sa.table(
        "profile_pricing_config",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("singleton_key", sa.Boolean()),
        sa.column("genel_fiyat", sa.Boolean()),
        sa.column("profil_press_fiyat", sa.Numeric()),
        sa.column("profil_boyali_fiyat", sa.Numeric()),
    )
    op.bulk_insert(
        profile_pricing_config,
        [
            {
                "id": uuid.uuid4(),
                "singleton_key": True,
                "genel_fiyat": True,
                "profil_press_fiyat": 0,
                "profil_boyali_fiyat": 0,
            }
        ],
    )
