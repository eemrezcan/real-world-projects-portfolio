import uuid

from sqlalchemy import Column, ForeignKey, Index, String
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP, UUID as PGUUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base


class OrderHistory(Base):
    __tablename__ = "order_history"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_id = Column(PGUUID(as_uuid=True), ForeignKey("order.id", ondelete="CASCADE"), nullable=False)
    action = Column(String(50), nullable=False)
    old_value = Column(String(200), nullable=True)
    new_value = Column(String(200), nullable=True)
    details = Column(JSONB, nullable=True)
    performed_by = Column(PGUUID(as_uuid=True), ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    performed_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)

    order = relationship("Order", back_populates="history")

    __table_args__ = (
        Index("ix_order_history_order", "order_id"),
        Index("ix_order_history_action", "action"),
        Index("ix_order_history_performed_at", "performed_at"),
    )
