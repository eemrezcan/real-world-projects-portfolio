"""merge price stale and inventory heads

Revision ID: f1e2d3c4b5a6
Revises: 5e6f7a8b9c0d, f0a1b2c3d4e5
Create Date: 2026-03-09 19:05:00.000000
"""

from typing import Sequence, Union


# revision identifiers, used by Alembic.
revision: str = "f1e2d3c4b5a6"
down_revision: Union[str, Sequence[str], None] = ("5e6f7a8b9c0d", "f0a1b2c3d4e5")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
