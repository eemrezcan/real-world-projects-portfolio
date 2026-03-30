import uuid

from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP, UUID as PGUUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base


class ChangeOrder(Base):
    __tablename__ = "change_order"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_id = Column(PGUUID(as_uuid=True), ForeignKey("order.id", ondelete="CASCADE"), nullable=False)
    change_number = Column(Integer, nullable=False)

    status = Column(String(20), nullable=False, default="pending")
    from_version = Column(Integer, nullable=False)
    to_version = Column(Integer, nullable=True)

    change_summary = Column(JSONB, nullable=False)
    stock_impact = Column(JSONB, nullable=True)

    reason = Column(Text, nullable=False)
    requested_by = Column(PGUUID(as_uuid=True), ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    reviewed_by = Column(PGUUID(as_uuid=True), ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    review_note = Column(Text, nullable=True)
    requested_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    reviewed_at = Column(TIMESTAMP(timezone=True), nullable=True)

    order = relationship("Order", back_populates="change_orders")

    __table_args__ = (
        CheckConstraint("status IN ('pending','approved','rejected')", name="ck_change_order_status"),
        UniqueConstraint("order_id", "change_number", name="uq_change_order_number"),
        Index("ix_change_order_status", "status"),
        Index("ix_change_order_order", "order_id"),
        Index("ix_change_order_requested_at", "requested_at"),
    )
