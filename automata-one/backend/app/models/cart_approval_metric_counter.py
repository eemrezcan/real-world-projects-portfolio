import uuid

from sqlalchemy import Column, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PGUUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base


class CartApprovalMetricCounter(Base):
    __tablename__ = "cart_approval_metric_counter"
    __table_args__ = (
        UniqueConstraint("metric_name", "outcome", name="uq_project_approval_metric_counter_name_outcome"),
        Index("ix_project_approval_metric_counter_updated_at", "updated_at"),
    )

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    metric_name = Column(String(80), nullable=False)
    outcome = Column(String(80), nullable=False)
    count = Column(Integer, nullable=False, server_default="0")
    last_cart_id = Column(PGUUID(as_uuid=True), ForeignKey("cart.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        TIMESTAMP(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    last_cart = relationship("Cart")
