import uuid

from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID, TIMESTAMP
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base


class CartOptimization(Base):
    __tablename__ = "cart_optimization"
    __table_args__ = (
        UniqueConstraint("cart_id", "optimization_type", name="uq_project_optimization_project_type"),
        CheckConstraint("optimization_type IN ('profile','other_material','remote')", name="ck_project_optimization_type"),
        CheckConstraint("status IN ('current','stale','none')", name="ck_project_optimization_status"),
        Index("ix_project_optimization_project_id", "cart_id"),
    )

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    cart_id = Column(PGUUID(as_uuid=True), ForeignKey("cart.id", ondelete="CASCADE"), nullable=False)
    optimization_type = Column(String(30), nullable=False)
    engine_used = Column(String(50), nullable=True)
    engine_snapshot = Column(JSONB, nullable=True)
    status = Column(String(20), nullable=False, server_default="current")
    results = Column(JSONB, nullable=True)
    deductions = Column(JSONB, nullable=True)
    optimized_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    created_by = Column(PGUUID(as_uuid=True), ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)

    cart = relationship("Cart")
