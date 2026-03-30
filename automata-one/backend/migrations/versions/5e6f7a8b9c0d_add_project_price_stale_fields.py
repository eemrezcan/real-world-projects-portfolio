"""add project price stale fields

Revision ID: 5e6f7a8b9c0d
Revises: fc13152f24e0
Create Date: 2026-03-09 18:20:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "5e6f7a8b9c0d"
down_revision: Union[str, Sequence[str], None] = "fc13152f24e0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(inspector: sa.Inspector, table_name: str, column_name: str) -> bool:
    return any(col["name"] == column_name for col in inspector.get_columns(table_name))


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not _has_column(inspector, "project", "price_stale"):
        op.add_column(
            "project",
            sa.Column("price_stale", sa.Boolean(), nullable=False, server_default=sa.false()),
        )
    if not _has_column(inspector, "project", "price_last_synced_at"):
        op.add_column(
            "project",
            sa.Column("price_last_synced_at", sa.TIMESTAMP(timezone=True), nullable=True),
        )

    if _has_column(inspector, "project", "use_project_override"):
        op.execute("UPDATE project SET use_project_override = FALSE")

    op.execute("UPDATE project SET price_stale = FALSE WHERE price_stale IS NULL")

    op.alter_column(
        "project",
        "price_stale",
        existing_type=sa.Boolean(),
        nullable=False,
        server_default=sa.false(),
    )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if _has_column(inspector, "project", "price_last_synced_at"):
        op.drop_column("project", "price_last_synced_at")
    if _has_column(inspector, "project", "price_stale"):
        op.drop_column("project", "price_stale")
