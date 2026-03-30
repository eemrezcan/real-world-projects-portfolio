# app/models/cart_variant_profile_allowed_length_setting.py

import uuid

from sqlalchemy import Column, ForeignKey, UniqueConstraint, Index, CheckConstraint, String
from sqlalchemy.dialects.postgresql import UUID, TIMESTAMP
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base


class CartVariantProfileAllowedLengthSetting(Base):
    __tablename__ = "cart_variant_profile_allowed_length_setting"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    cart_id = Column(UUID(as_uuid=True), ForeignKey("cart.id", ondelete="CASCADE"), nullable=False)
    system_variant_id = Column(
        UUID(as_uuid=True),
        ForeignKey("system_variant.id", ondelete="CASCADE"),
        nullable=False,
    )
    profile_id = Column(UUID(as_uuid=True), ForeignKey("profile.id", ondelete="CASCADE"), nullable=False)
    mode = Column(String(10), nullable=False)  # INHERIT | SUBSET | NONE
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    cart = relationship("Cart")
    variant = relationship("SystemVariant")
    profile = relationship("Profile")

    __table_args__ = (
        UniqueConstraint(
            "cart_id",
            "system_variant_id",
            "profile_id",
            name="uq_pvpal_setting_project_variant_profile",
        ),
        CheckConstraint(
            "mode IN ('INHERIT','SUBSET','NONE')",
            name="ck_pvpal_setting_mode",
        ),
        Index("ix_pvpal_setting_project_id", "cart_id"),
        Index("ix_pvpal_setting_project_variant_id", "cart_id", "system_variant_id"),
    )

