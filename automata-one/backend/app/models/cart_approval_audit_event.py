import uuid

from sqlalchemy import Column, ForeignKey, Index, String
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TIMESTAMP, UUID as PGUUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base


class CartApprovalAuditEvent(Base):
    __tablename__ = "cart_approval_audit_event"
    __table_args__ = (
        Index("ix_project_approval_audit_event_project_id", "cart_id"),
        Index("ix_project_approval_audit_event_action", "action"),
        Index("ix_project_approval_audit_event_created_at", "created_at"),
    )

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    cart_id = Column(PGUUID(as_uuid=True), ForeignKey("cart.id", ondelete="CASCADE"), nullable=False)
    actor_id = Column(PGUUID(as_uuid=True), ForeignKey("app_user.id", ondelete="SET NULL"), nullable=True)
    action = Column(String(80), nullable=False)
    outcome = Column(String(80), nullable=False)
    details = Column(JSONB, nullable=True)
    reason_codes = Column(ARRAY(String(100)), nullable=False, default=list, server_default="{}")
    source = Column(String(32), nullable=False, server_default="approval")
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)

    cart = relationship("Cart")
    actor = relationship("AppUser")
