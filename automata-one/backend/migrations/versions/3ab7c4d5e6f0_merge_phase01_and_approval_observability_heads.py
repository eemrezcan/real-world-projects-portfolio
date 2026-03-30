"""merge phase01 and approval observability heads

Revision ID: 3ab7c4d5e6f0
Revises: 1d4f8b7c2a30, 2e6a4b7c9d10
Create Date: 2026-03-21 13:30:00.000000
"""

from typing import Sequence, Union


# revision identifiers, used by Alembic.
revision: str = "3ab7c4d5e6f0"
down_revision: Union[str, Sequence[str], None] = ("1d4f8b7c2a30", "2e6a4b7c9d10")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
