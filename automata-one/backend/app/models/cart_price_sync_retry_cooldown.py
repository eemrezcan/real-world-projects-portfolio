import uuid

from sqlalchemy import Column, ForeignKey, Index, UniqueConstraint
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PGUUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base


class CartPriceSyncRetryCooldown(Base):
    __tablename__ = "cart_price_sync_retry_cooldown"
    __table_args__ = (
        UniqueConstraint("cart_id", "actor_id", name="uq_project_price_sync_retry_cooldown_project_actor"),
        Index("ix_project_price_sync_retry_cooldown_requested_at", "requested_at"),
    )

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    cart_id = Column(PGUUID(as_uuid=True), ForeignKey("cart.id", ondelete="CASCADE"), nullable=False)
    actor_id = Column(PGUUID(as_uuid=True), ForeignKey("app_user.id", ondelete="SET NULL"), nullable=False)
    requested_at = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(
        TIMESTAMP(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )

    cart = relationship("Cart")
    actor = relationship("AppUser")
