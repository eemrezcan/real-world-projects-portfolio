"""add approval observability tables

Revision ID: 1d4f8b7c2a30
Revises: 0c3f7a9b2d10
Create Date: 2026-03-20 20:10:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "1d4f8b7c2a30"
down_revision: Union[str, Sequence[str], None] = "0c3f7a9b2d10"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "project_approval_audit_event",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("project_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("actor_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("action", sa.String(length=80), nullable=False),
        sa.Column("outcome", sa.String(length=80), nullable=False),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("source", sa.String(length=32), server_default="approval", nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["actor_id"], ["app_user.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_project_approval_audit_event_project_id",
        "project_approval_audit_event",
        ["project_id"],
        unique=False,
    )
    op.create_index(
        "ix_project_approval_audit_event_action",
        "project_approval_audit_event",
        ["action"],
        unique=False,
    )
    op.create_index(
        "ix_project_approval_audit_event_created_at",
        "project_approval_audit_event",
        ["created_at"],
        unique=False,
    )

    op.create_table(
        "project_approval_metric_counter",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("metric_name", sa.String(length=80), nullable=False),
        sa.Column("outcome", sa.String(length=80), nullable=False),
        sa.Column("count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_project_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["last_project_id"], ["project.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("metric_name", "outcome", name="uq_project_approval_metric_counter_name_outcome"),
    )
    op.create_index(
        "ix_project_approval_metric_counter_updated_at",
        "project_approval_metric_counter",
        ["updated_at"],
        unique=False,
    )

    op.create_table(
        "project_price_sync_retry_cooldown",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("project_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("actor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("requested_at", sa.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["actor_id"], ["app_user.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "actor_id", name="uq_project_price_sync_retry_cooldown_project_actor"),
    )
    op.create_index(
        "ix_project_price_sync_retry_cooldown_requested_at",
        "project_price_sync_retry_cooldown",
        ["requested_at"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_project_price_sync_retry_cooldown_requested_at", table_name="project_price_sync_retry_cooldown")
    op.drop_table("project_price_sync_retry_cooldown")
    op.drop_index("ix_project_approval_metric_counter_updated_at", table_name="project_approval_metric_counter")
    op.drop_table("project_approval_metric_counter")
    op.drop_index("ix_project_approval_audit_event_created_at", table_name="project_approval_audit_event")
    op.drop_index("ix_project_approval_audit_event_action", table_name="project_approval_audit_event")
    op.drop_index("ix_project_approval_audit_event_project_id", table_name="project_approval_audit_event")
    op.drop_table("project_approval_audit_event")
