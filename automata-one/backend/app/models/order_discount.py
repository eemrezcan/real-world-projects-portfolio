import uuid

from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, Numeric, String, Text
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PGUUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base


class OrderDiscount(Base):
    __tablename__ = "order_discount"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_id = Column(PGUUID(as_uuid=True), ForeignKey("order.id", ondelete="CASCADE"), nullable=False)
    scope = Column(String(20), nullable=False, default="order")
    line_item_type = Column(String(30), nullable=True)
    line_item_id = Column(PGUUID(as_uuid=True), nullable=True)
    discount_type = Column(String(20), nullable=False)
    discount_value = Column(Numeric(12, 4), nullable=False)
    discount_amount = Column(Numeric(12, 2), nullable=False, default=0)
    reason = Column(Text, nullable=True)
    applied_by = Column(PGUUID(as_uuid=True), ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)

    order = relationship("Order", back_populates="discounts")
    applicator = relationship("AppUser", foreign_keys=[applied_by])

    __table_args__ = (
        CheckConstraint("scope IN ('order','line')", name="ck_order_discount_scope"),
        CheckConstraint("discount_type IN ('percent','amount')", name="ck_order_discount_type"),
        Index("ix_order_discount_order", "order_id"),
        Index("ix_order_discount_scope", "scope"),
    )
