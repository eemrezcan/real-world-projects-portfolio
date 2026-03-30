# app/models/system_variant_profile_allowed_length.py

import uuid
from sqlalchemy import Column, ForeignKey, UniqueConstraint, Index, Boolean
from sqlalchemy.dialects.postgresql import UUID, TIMESTAMP
from sqlalchemy.sql import func
from sqlalchemy.orm import relationship

from app.db.base import Base


class SystemVariantProfileAllowedLength(Base):
    __tablename__ = "system_variant_profile_allowed_length"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    system_variant_id = Column(UUID(as_uuid=True), ForeignKey("system_variant.id", ondelete="CASCADE"), nullable=False)
    profile_length_id = Column(UUID(as_uuid=True), ForeignKey("profile_length.id", ondelete="CASCADE"), nullable=False)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    variant = relationship("SystemVariant")
    profile_length = relationship("ProfileLength")

    __table_args__ = (
        UniqueConstraint(
            "system_variant_id",
            "profile_length_id",
            name="uq_sv_profile_allowed_system_variant_id_profile_length_id",
        ),
        Index("ix_sv_profile_allowed_system_variant_id", "system_variant_id"),
    )

