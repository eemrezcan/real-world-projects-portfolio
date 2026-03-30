"""create activity table

Revision ID: a7c8d9e0f1a2
Revises: f1e2d3c4b5a6
Create Date: 2026-03-09 19:40:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "a7c8d9e0f1a2"
down_revision: Union[str, Sequence[str], None] = "f1e2d3c4b5a6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "activity",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("entity_type", sa.String(length=20), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("kind", sa.String(length=20), nullable=False, server_default="user_note"),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("visibility", sa.String(length=20), nullable=False, server_default="internal"),
        sa.Column("created_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["created_by"], ["app_user.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("entity_type IN ('project','order')", name="ck_activity_entity_type"),
        sa.CheckConstraint("kind IN ('user_note','system','pdf','status_change')", name="ck_activity_kind"),
        sa.CheckConstraint("visibility IN ('internal','customer')", name="ck_activity_visibility"),
    )
    op.create_index("ix_activity_entity", "activity", ["entity_type", "entity_id"], unique=False)
    op.create_index("ix_activity_created_at", "activity", ["created_at"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_activity_created_at", table_name="activity")
    op.drop_index("ix_activity_entity", table_name="activity")
    op.drop_table("activity")
