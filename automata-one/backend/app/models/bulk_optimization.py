import uuid

from sqlalchemy import Boolean, CheckConstraint, Column, ForeignKey, Index, String
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID as PGUUID, TIMESTAMP
from sqlalchemy.orm import relationship
from sqlalchemy.sql import expression, func

from app.db.base import Base


class BulkOptimization(Base):
    __tablename__ = "bulk_optimization"
    __table_args__ = (
        CheckConstraint("optimization_scope IN ('mixed')", name="ck_bulk_optimization_scope"),
        Index("ix_bulk_optimization_folder_id", "folder_id"),
    )

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    optimization_scope = Column(String(30), nullable=False)
    engine_used = Column(String(50), nullable=True)
    engine_snapshot = Column(JSONB, nullable=True)
    cart_content_pins = Column(JSONB, nullable=True)
    status = Column(String(20), nullable=False, server_default="current")
    results = Column(JSONB, nullable=True)
    deductions = Column(JSONB, nullable=True)
    cart_ids = Column(ARRAY(PGUUID(as_uuid=True)), nullable=False)
    folder_id = Column(PGUUID(as_uuid=True), ForeignKey("cart_folder.id", ondelete="SET NULL"), nullable=True)
    applied_to_stock = Column(Boolean, nullable=False, server_default=expression.false())
    optimized_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    created_by = Column(PGUUID(as_uuid=True), ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)

    folder = relationship("CartFolder")
