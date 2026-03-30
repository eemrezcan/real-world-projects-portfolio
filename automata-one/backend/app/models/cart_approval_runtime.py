import uuid

from sqlalchemy import Boolean, Column, ForeignKey, Index, String
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP, UUID as PGUUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base


class CartApprovalRuntime(Base):
    __tablename__ = "cart_approval_runtime"
    __table_args__ = (
        Index("ix_project_approval_runtime_updated_at", "updated_at"),
        Index("ix_project_approval_runtime_processing_locked_at", "processing_locked_at"),
        Index("ix_project_approval_runtime_freshness_token", "freshness_token"),
        Index("ix_project_approval_runtime_impact_confirmation_token", "impact_confirmation_token"),
    )

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    cart_id = Column(PGUUID(as_uuid=True), ForeignKey("cart.id", ondelete="CASCADE"), nullable=False, unique=True)
    lineage_node_id = Column(PGUUID(as_uuid=True), ForeignKey("system_lineage_node.id", ondelete="SET NULL"), nullable=True)
    freshness_token = Column(String(96), nullable=True)
    impact_confirmation_token = Column(String(96), nullable=True)
    token_consumed = Column(Boolean, nullable=False, server_default="false")
    expires_at = Column(TIMESTAMP(timezone=True), nullable=True)
    sync_state = Column(JSONB, nullable=True)
    approval_state = Column(JSONB, nullable=True)
    processing_lock_token = Column(String(64), nullable=True)
    processing_locked_at = Column(TIMESTAMP(timezone=True), nullable=True)
    last_worker_mode = Column(String(32), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        TIMESTAMP(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    cart = relationship("Cart")
    lineage_node = relationship("SystemLineageNode")
