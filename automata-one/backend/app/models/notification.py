from __future__ import annotations

import uuid

from sqlalchemy import Boolean, Column, ForeignKey, Index, String, Text
from sqlalchemy.dialects.postgresql import ARRAY, TIMESTAMP, UUID as PGUUID
from sqlalchemy.sql import func

from app.db.base import Base


class Notification(Base):
    __tablename__ = "notification"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    recipient_id = Column(PGUUID(as_uuid=True), ForeignKey("app_user.id", ondelete="CASCADE"), nullable=False)
    notification_type = Column(String(50), nullable=False)

    title = Column(String(200), nullable=False)
    body = Column(Text, nullable=False)
    body_html = Column(Text, nullable=True)

    reference_type = Column(String(30), nullable=True)
    reference_id = Column(PGUUID(as_uuid=True), nullable=True)

    is_read = Column(Boolean, nullable=False, default=False)
    read_at = Column(TIMESTAMP(timezone=True), nullable=True)

    channels = Column(ARRAY(String), nullable=False, default=["in_app"])
    email_sent = Column(Boolean, nullable=False, default=False)
    email_sent_at = Column(TIMESTAMP(timezone=True), nullable=True)

    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        Index("ix_notification_recipient", "recipient_id"),
        Index("ix_notification_type", "notification_type"),
        Index("ix_notification_read", "recipient_id", "is_read"),
        Index("ix_notification_created", "created_at"),
        Index("ix_notification_reference", "reference_type", "reference_id"),
    )
