"""add_profile_prices_and_backfill_from_legacy_pricing

Revision ID: 329857f88663
Revises: ab3d8e5f0c12
Create Date: 2026-03-03 21:09:52.299841

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '329857f88663'
down_revision: Union[str, Sequence[str], None] = 'ab3d8e5f0c12'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("profile", sa.Column("press_price", sa.Numeric(), nullable=True))
    op.add_column("profile", sa.Column("painted_price", sa.Numeric(), nullable=True))

    bind = op.get_bind()
    bind.execute(
        sa.text(
            """
            UPDATE profile AS p
               SET press_price = o.profil_press_fiyat,
                   painted_price = o.profil_boyali_fiyat
              FROM profile_pricing_override AS o
             WHERE o.profile_id = p.id
            """
        )
    )
    bind.execute(
        sa.text(
            """
            WITH cfg AS (
                SELECT profil_press_fiyat AS press_price, profil_boyali_fiyat AS painted_price
                  FROM profile_pricing_config
                 ORDER BY created_at ASC
                 LIMIT 1
            )
            UPDATE profile AS p
               SET press_price = COALESCE(p.press_price, cfg.press_price),
                   painted_price = COALESCE(p.painted_price, cfg.painted_price)
              FROM cfg
             WHERE p.press_price IS NULL
                OR p.painted_price IS NULL
            """
        )
    )
    bind.execute(
        sa.text(
            """
            UPDATE profile
               SET press_price = COALESCE(press_price, 0),
                   painted_price = COALESCE(painted_price, 0)
             WHERE press_price IS NULL
                OR painted_price IS NULL
            """
        )
    )


def downgrade() -> None:
    op.drop_column("profile", "painted_price")
    op.drop_column("profile", "press_price")
