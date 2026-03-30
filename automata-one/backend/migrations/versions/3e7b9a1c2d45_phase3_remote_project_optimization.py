"""phase3 remote project optimization

Revision ID: 3e7b9a1c2d45
Revises: 2a6c4f9d7b31
Create Date: 2026-03-09 23:45:00.000000
"""

from alembic import op


# revision identifiers, used by Alembic.
revision = "3e7b9a1c2d45"
down_revision = "2a6c4f9d7b31"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_project_optimization_type", "project_optimization", type_="check")
    op.create_check_constraint(
        "ck_project_optimization_type",
        "project_optimization",
        "optimization_type IN ('profile','other_material','remote')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_project_optimization_type", "project_optimization", type_="check")
    op.create_check_constraint(
        "ck_project_optimization_type",
        "project_optimization",
        "optimization_type IN ('profile','other_material')",
    )
