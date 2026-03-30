"""enforce non-negative cut_count for project_system_profile

Revision ID: 4d12f7c4b9ae
Revises: 3682020b6a1a
Create Date: 2026-03-04 15:33:00.000000

"""

from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "4d12f7c4b9ae"
down_revision: Union[str, Sequence[str], None] = "3682020b6a1a"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("UPDATE project_system_profile SET cut_count = 0 WHERE cut_count < 0")
    op.create_check_constraint(
        "ck_project_system_profile_cut_count_non_negative",
        "project_system_profile",
        "cut_count >= 0",
    )


def downgrade() -> None:
    op.drop_constraint(
        "ck_project_system_profile_cut_count_non_negative",
        "project_system_profile",
        type_="check",
    )
