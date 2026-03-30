"""add profile_length table

Revision ID: 24a8ac02b744
Revises: 1c0f74f5215b
Create Date: 2025-12-20 00:00:00.000000

"""

from typing import Sequence, Union

import uuid

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "24a8ac02b744"
down_revision: Union[str, Sequence[str], None] = "1c0f74f5215b"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "profile_length",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "profile_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("profile.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("length_mm", sa.Integer(), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            onupdate=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("profile_id", "length_mm", name="uq_profile_length_profile_id_length_mm"),
    )
    op.create_index("ix_profile_length_profile_id", "profile_length", ["profile_id"])

    bind = op.get_bind()
    rows = bind.execute(sa.text("SELECT id, boy_uzunluk FROM profile WHERE boy_uzunluk IS NOT NULL")).fetchall()
    to_insert = []
    for profile_id, boy_uzunluk in rows:
        try:
            length_mm = int(boy_uzunluk)
        except Exception:
            continue
        if length_mm <= 0:
            continue
        to_insert.append(
            {
                "id": uuid.uuid4(),
                "profile_id": profile_id,
                "length_mm": length_mm,
                "is_active": True,
            }
        )
    if to_insert:
        profile_length = sa.table(
            "profile_length",
            sa.column("id", postgresql.UUID(as_uuid=True)),
            sa.column("profile_id", postgresql.UUID(as_uuid=True)),
            sa.column("length_mm", sa.Integer()),
            sa.column("is_active", sa.Boolean()),
        )
        op.bulk_insert(profile_length, to_insert)


def downgrade() -> None:
    op.drop_index("ix_profile_length_profile_id", table_name="profile_length")
    op.drop_table("profile_length")

