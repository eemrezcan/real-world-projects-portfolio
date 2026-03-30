from __future__ import annotations

import uuid

from sqlalchemy import Boolean, CheckConstraint, Column, ForeignKey, Index, Numeric, String, Text
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PGUUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base


class OrderPayment(Base):
    __tablename__ = "order_payment"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_id = Column(PGUUID(as_uuid=True), ForeignKey("order.id", ondelete="CASCADE"), nullable=False)

    amount = Column(Numeric(12, 2), nullable=False)
    payment_method = Column(String(30), nullable=False)
    payment_date = Column(TIMESTAMP(timezone=True), nullable=False)
    due_date = Column(TIMESTAMP(timezone=True), nullable=True)
    is_paid = Column(Boolean, nullable=False, default=True)

    reference_no = Column(String(100), nullable=True)
    notes = Column(Text, nullable=True)

    recorded_by = Column(PGUUID(as_uuid=True), ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    order = relationship("Order", back_populates="payments")
    recorder = relationship("AppUser", foreign_keys=[recorded_by])

    __table_args__ = (
        CheckConstraint("amount >= 0", name="ck_order_payment_amount_non_negative"),
        CheckConstraint(
            "payment_method IN ('cash','bank_transfer','credit_card','check','other')",
            name="ck_order_payment_method",
        ),
        Index("ix_order_payment_order", "order_id"),
        Index("ix_order_payment_due_date", "due_date"),
        Index("ix_order_payment_is_paid", "is_paid"),
    )
