from __future__ import annotations

import uuid

from sqlalchemy import CheckConstraint, Column, Index, String, Text, ForeignKey
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PGUUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base


class Activity(Base):
    __tablename__ = "activity"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    entity_type = Column(String(20), nullable=False)
    entity_id = Column(PGUUID(as_uuid=True), nullable=False)
    kind = Column(String(20), nullable=False, default="user_note")
    content = Column(Text, nullable=False)
    visibility = Column(String(20), nullable=False, default="internal")
    created_by = Column(PGUUID(as_uuid=True), ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)

    creator = relationship("AppUser", foreign_keys=[created_by])

    __table_args__ = (
        CheckConstraint("entity_type IN ('cart','order')", name="ck_activity_entity_type"),
        CheckConstraint("kind IN ('user_note','system','pdf','status_change')", name="ck_activity_kind"),
        CheckConstraint("visibility IN ('internal','customer')", name="ck_activity_visibility"),
        Index("ix_activity_entity", "entity_type", "entity_id"),
        Index("ix_activity_created_at", "created_at"),
    )
