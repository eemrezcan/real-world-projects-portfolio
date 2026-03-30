"""phase01.02 project product invalidation state

Revision ID: 2e6a4b7c9d10
Revises: 1aa2bb3cc4dd
Create Date: 2026-03-21 14:30:00
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "2e6a4b7c9d10"
down_revision = "1aa2bb3cc4dd"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "project_product",
        sa.Column("resolution_state", sa.String(length=20), nullable=False, server_default="active"),
    )
    op.add_column(
        "project_product",
        sa.Column("invalidation_reason_code", sa.String(length=100), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("project_product", "invalidation_reason_code")
    op.drop_column("project_product", "resolution_state")
