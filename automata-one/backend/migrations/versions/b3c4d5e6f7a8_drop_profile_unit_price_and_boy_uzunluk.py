"""drop profile unit_price and boy_uzunluk

Revision ID: b3c4d5e6f7a8
Revises: a9d8c7b6e5f4
Create Date: 2026-03-26 11:25:00.000000
"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "b3c4d5e6f7a8"
down_revision = "a9d8c7b6e5f4"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_column("profile", "unit_price")
    op.drop_column("profile", "boy_uzunluk")


def downgrade() -> None:
    op.add_column("profile", sa.Column("boy_uzunluk", sa.Numeric(), nullable=True))
    op.add_column("profile", sa.Column("unit_price", sa.Numeric(), nullable=True))
