import uuid

from sqlalchemy import Column, ForeignKey, Index, Integer, String
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID, TIMESTAMP
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base


class OrderPricingSnapshot(Base):
    __tablename__ = "order_pricing_snapshot"
    __table_args__ = (
        Index("ix_order_pricing_snapshot_cart_id", "cart_id"),
    )

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    cart_id = Column(PGUUID(as_uuid=True), ForeignKey("cart.id", ondelete="CASCADE"), nullable=False)
    mode = Column(String(20), nullable=False)
    rows = Column(JSONB, nullable=False)
    totals = Column(JSONB, nullable=False)
    recompute_state = Column(String(32), nullable=True)
    invalidation_reason_code = Column(String(100), nullable=True)
    source_lineage_revision = Column(Integer, nullable=True)
    created_by = Column(PGUUID(as_uuid=True), ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)

    cart = relationship("Cart")
