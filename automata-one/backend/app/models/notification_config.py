from __future__ import annotations

import uuid

from sqlalchemy import Boolean, Column, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PGUUID
from sqlalchemy.sql import func

from app.db.base import Base


class NotificationConfig(Base):
    __tablename__ = "notification_config"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    notification_type = Column(String(50), nullable=False, unique=True)

    is_enabled = Column(Boolean, nullable=False, default=True)
    send_email = Column(Boolean, nullable=False, default=True)
    send_in_app = Column(Boolean, nullable=False, default=True)

    recipients = Column(String(50), nullable=False, default="all")
    is_locked = Column(Boolean, nullable=False, default=False)

    title_template = Column(String(200), nullable=True)
    body_template = Column(Text, nullable=True)

    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("notification_type", name="uq_notification_config_type"),
    )
