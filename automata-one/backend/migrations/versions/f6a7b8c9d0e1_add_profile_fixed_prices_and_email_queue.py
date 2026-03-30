"""add profile fixed prices and email queue

Revision ID: f6a7b8c9d0e1
Revises: e5f6a7b8c9d0
Create Date: 2026-03-06 14:20:00.000000

"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "f6a7b8c9d0e1"
down_revision: Union[str, Sequence[str], None] = "e5f6a7b8c9d0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("price_list_item", sa.Column("fixed_press_price", sa.Numeric(12, 2), nullable=True))
    op.add_column("price_list_item", sa.Column("fixed_painted_price", sa.Numeric(12, 2), nullable=True))

    op.create_table(
        "notification_email_job",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("notification_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("recipient_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("recipient_email", sa.String(length=200), nullable=False),
        sa.Column("subject", sa.String(length=255), nullable=False),
        sa.Column("body_html", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("attempt_count", sa.Integer(), nullable=False),
        sa.Column("max_attempts", sa.Integer(), nullable=False),
        sa.Column("next_attempt_at", sa.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("last_attempt_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("sent_at", sa.TIMESTAMP(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "status IN ('pending','processing','failed','sent','dead_letter')",
            name="ck_notification_email_job_status",
        ),
        sa.CheckConstraint("attempt_count >= 0", name="ck_notification_email_job_attempt_count_non_negative"),
        sa.CheckConstraint("max_attempts >= 1", name="ck_notification_email_job_max_attempts_positive"),
        sa.ForeignKeyConstraint(["notification_id"], ["notification.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["recipient_id"], ["app_user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("notification_id"),
    )
    op.create_index("ix_notification_email_job_status_next", "notification_email_job", ["status", "next_attempt_at"])
    op.create_index("ix_notification_email_job_created", "notification_email_job", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_notification_email_job_created", table_name="notification_email_job")
    op.drop_index("ix_notification_email_job_status_next", table_name="notification_email_job")
    op.drop_table("notification_email_job")

    op.drop_column("price_list_item", "fixed_painted_price")
    op.drop_column("price_list_item", "fixed_press_price")
