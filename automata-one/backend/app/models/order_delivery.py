from __future__ import annotations

import uuid

from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PGUUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base


class OrderDelivery(Base):
    __tablename__ = "order_delivery"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_id = Column(
        PGUUID(as_uuid=True),
        ForeignKey("order.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )

    planned_delivery_date = Column(TIMESTAMP(timezone=True), nullable=True)
    actual_delivery_date = Column(TIMESTAMP(timezone=True), nullable=True)

    delivery_address = Column(Text, nullable=True)
    delivery_city = Column(String(100), nullable=True)
    vehicle_info = Column(String(200), nullable=True)
    delivery_notes = Column(Text, nullable=True)

    status = Column(String(20), nullable=False, default="pending")

    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    order = relationship("Order", back_populates="delivery", uselist=False)

    @property
    def customer_address(self) -> str | None:
        if self.order is None or self.order.customer is None:
            return None
        if self.order.customer.address:
            return self.order.customer.address
        return self.order.customer.city

    __table_args__ = (
        UniqueConstraint("order_id", name="uq_order_delivery_order"),
        CheckConstraint(
            "status IN ('pending','scheduled','in_transit','delivered','cancelled')",
            name="ck_order_delivery_status",
        ),
        Index("ix_order_delivery_date", "planned_delivery_date"),
        Index("ix_order_delivery_status", "status"),
    )
