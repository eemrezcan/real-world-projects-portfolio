from __future__ import annotations

import uuid

from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, String, Text
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PGUUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base


class OrderNote(Base):
    __tablename__ = "order_note"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_id = Column(PGUUID(as_uuid=True), ForeignKey("order.id", ondelete="CASCADE"), nullable=False)

    visibility = Column(String(20), nullable=False, default="internal")
    content = Column(Text, nullable=False)

    created_by = Column(PGUUID(as_uuid=True), ForeignKey("app_user.id", ondelete="CASCADE"), nullable=False)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=True)

    order = relationship("Order", back_populates="order_notes")
    creator = relationship("AppUser", foreign_keys=[created_by])

    __table_args__ = (
        CheckConstraint("visibility IN ('internal','customer')", name="ck_order_note_visibility"),
        Index("ix_order_note_order", "order_id"),
        Index("ix_order_note_visibility", "visibility"),
        Index("ix_order_note_created", "created_at"),
    )
