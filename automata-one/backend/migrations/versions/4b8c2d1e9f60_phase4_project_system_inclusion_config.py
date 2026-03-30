"""phase4 project system inclusion config

Revision ID: 4b8c2d1e9f60
Revises: 3e7b9a1c2d45
Create Date: 2026-03-10 00:40:00.000000
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision = "4b8c2d1e9f60"
down_revision = "3e7b9a1c2d45"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "project_system",
        sa.Column("inclusion_config", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("project_system", "inclusion_config")
