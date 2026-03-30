"""add use_project_override to project

Revision ID: 2f4d8a7c1b39
Revises: 9d2e8ab41c77
Create Date: 2026-03-03 12:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "2f4d8a7c1b39"
down_revision: Union[str, Sequence[str], None] = "9d2e8ab41c77"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "project",
        sa.Column(
            "use_project_override",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )


def downgrade() -> None:
    op.drop_column("project", "use_project_override")
