"""create_other_material_variant

Revision ID: 99c010ed8d38
Revises: ae2dd43b8717
Create Date: 2026-03-03 21:09:53.131759

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = '99c010ed8d38'
down_revision: Union[str, Sequence[str], None] = 'ae2dd43b8717'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "other_material_variant",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "material_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("other_material.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("length_mm", sa.Integer(), nullable=False),
        sa.Column("label", sa.String(length=50), nullable=True),
        sa.Column("unit_price_override", sa.Numeric(), nullable=True),
        sa.Column("birim_agirlik", sa.Numeric(), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column(
            "updated_at",
            sa.TIMESTAMP(timezone=True),
            server_default=sa.func.now(),
            onupdate=sa.func.now(),
            nullable=False,
        ),
        sa.UniqueConstraint("material_id", "length_mm", name="uq_other_material_variant_material_length"),
        sa.CheckConstraint("length_mm > 0", name="ck_other_material_variant_length_positive"),
    )
    op.create_index(
        "ix_other_material_variant_material_id",
        "other_material_variant",
        ["material_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_other_material_variant_material_id", table_name="other_material_variant")
    op.drop_table("other_material_variant")
