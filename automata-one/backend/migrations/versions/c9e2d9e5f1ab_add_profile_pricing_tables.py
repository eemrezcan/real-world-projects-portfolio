"""add profile pricing tables

Revision ID: c9e2d9e5f1ab
Revises: b1a0f5f2c0c3
Create Date: 2026-02-21 00:00:00.000000

"""
from typing import Sequence, Union
import uuid

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "c9e2d9e5f1ab"
down_revision: Union[str, Sequence[str], None] = "b1a0f5f2c0c3"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "profile_pricing_config",
        sa.Column("id", sa.dialects.postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("singleton_key", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("genel_fiyat", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("profil_press_fiyat", sa.Numeric(), nullable=False, server_default="0"),
        sa.Column("profil_boyali_fiyat", sa.Numeric(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), onupdate=sa.func.now(), nullable=False),
        sa.UniqueConstraint("singleton_key", name="uq_profile_pricing_config_singleton_key"),
    )

    op.create_table(
        "profile_pricing_override",
        sa.Column("id", sa.dialects.postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "config_id",
            sa.dialects.postgresql.UUID(as_uuid=True),
            sa.ForeignKey("profile_pricing_config.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "profile_id",
            sa.dialects.postgresql.UUID(as_uuid=True),
            sa.ForeignKey("profile.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("profil_press_fiyat", sa.Numeric(), nullable=False, server_default="0"),
        sa.Column("profil_boyali_fiyat", sa.Numeric(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), onupdate=sa.func.now(), nullable=False),
        sa.UniqueConstraint("profile_id", name="uq_profile_pricing_override_profile"),
    )

    profile_pricing_config = sa.table(
        "profile_pricing_config",
        sa.column("id", sa.dialects.postgresql.UUID(as_uuid=True)),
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


def downgrade() -> None:
    op.drop_table("profile_pricing_override")
    op.drop_table("profile_pricing_config")
