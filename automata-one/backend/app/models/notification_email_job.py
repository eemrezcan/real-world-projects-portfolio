from __future__ import annotations

import uuid

from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PGUUID
from sqlalchemy.sql import func

from app.db.base import Base


class NotificationEmailJob(Base):
    __tablename__ = "notification_email_job"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    notification_id = Column(
        PGUUID(as_uuid=True),
        ForeignKey("notification.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    recipient_id = Column(PGUUID(as_uuid=True), ForeignKey("app_user.id", ondelete="CASCADE"), nullable=False)
    recipient_email = Column(String(200), nullable=False)
    subject = Column(String(255), nullable=False)
    body_html = Column(Text, nullable=False)

    status = Column(String(20), nullable=False, default="pending")
    attempt_count = Column(Integer, nullable=False, default=0)
    max_attempts = Column(Integer, nullable=False, default=5)
    next_attempt_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    last_attempt_at = Column(TIMESTAMP(timezone=True), nullable=True)
    sent_at = Column(TIMESTAMP(timezone=True), nullable=True)
    last_error = Column(Text, nullable=True)

    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    __table_args__ = (
        CheckConstraint(
            "status IN ('pending','processing','failed','sent','dead_letter')",
            name="ck_notification_email_job_status",
        ),
        CheckConstraint("attempt_count >= 0", name="ck_notification_email_job_attempt_count_non_negative"),
        CheckConstraint("max_attempts >= 1", name="ck_notification_email_job_max_attempts_positive"),
        Index("ix_notification_email_job_status_next", "status", "next_attempt_at"),
        Index("ix_notification_email_job_created", "created_at"),
    )
