import uuid

from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PGUUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base


class OrderProductionStage(Base):
    __tablename__ = "order_production_stage"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    order_id = Column(PGUUID(as_uuid=True), ForeignKey("order.id", ondelete="CASCADE"), nullable=False)
    production_stage_id = Column(
        PGUUID(as_uuid=True),
        ForeignKey("production_stage.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status = Column(String(20), nullable=False, default="pending")
    planned_start_date = Column(TIMESTAMP(timezone=True), nullable=True)
    planned_end_date = Column(TIMESTAMP(timezone=True), nullable=True)
    actual_start_date = Column(TIMESTAMP(timezone=True), nullable=True)
    actual_end_date = Column(TIMESTAMP(timezone=True), nullable=True)
    notes = Column(Text, nullable=True)
    updated_by = Column(PGUUID(as_uuid=True), ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    order = relationship("Order", back_populates="production_stages")
    stage = relationship("ProductionStage", back_populates="order_links")

    __table_args__ = (
        UniqueConstraint("order_id", "production_stage_id", name="uq_order_stage"),
        CheckConstraint(
            "status IN ('pending','in_progress','completed','skipped')",
            name="ck_order_production_stage_status",
        ),
        Index("ix_order_production_order", "order_id"),
        Index("ix_order_production_status", "status"),
        Index("ix_order_production_stage", "production_stage_id"),
    )
