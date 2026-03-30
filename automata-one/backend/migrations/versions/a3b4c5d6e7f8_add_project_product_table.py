"""add project product table

Revision ID: a3b4c5d6e7f8
Revises: 9c4d5e6f7a81
Create Date: 2026-03-08 15:10:00.000000

"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "a3b4c5d6e7f8"
down_revision: Union[str, Sequence[str], None] = "9c4d5e6f7a81"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "project_product",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("project_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("product_variant_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("quantity", sa.Numeric(12, 4), nullable=False),
        sa.Column("unit_price", sa.Numeric(12, 4), nullable=False),
        sa.Column("price_currency", sa.String(length=5), server_default="TRY", nullable=False),
        sa.Column("fx_rate_to_try", sa.Numeric(18, 8), server_default="1", nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("order_index", sa.Integer(), server_default="0", nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["product_id"], ["product.id"]),
        sa.ForeignKeyConstraint(["product_variant_id"], ["product_variant.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_project_product_project_id", "project_product", ["project_id"])
    op.create_index("ix_project_product_product_id", "project_product", ["product_id"])
    op.create_index("ix_project_product_variant_id", "project_product", ["product_variant_id"])
    op.create_index("ix_project_product_order_index", "project_product", ["order_index"])


def downgrade() -> None:
    op.drop_index("ix_project_product_order_index", table_name="project_product")
    op.drop_index("ix_project_product_variant_id", table_name="project_product")
    op.drop_index("ix_project_product_product_id", table_name="project_product")
    op.drop_index("ix_project_product_project_id", table_name="project_product")
    op.drop_table("project_product")
