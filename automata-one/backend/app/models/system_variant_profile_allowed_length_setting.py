# app/models/system_variant_profile_allowed_length_setting.py

import uuid

from sqlalchemy import Column, ForeignKey, UniqueConstraint, Index, CheckConstraint, String
from sqlalchemy.dialects.postgresql import UUID, TIMESTAMP
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base


class SystemVariantProfileAllowedLengthSetting(Base):
    __tablename__ = "system_variant_profile_allowed_length_setting"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    system_variant_id = Column(
        UUID(as_uuid=True),
        ForeignKey("system_variant.id", ondelete="CASCADE"),
        nullable=False,
    )
    profile_id = Column(
        UUID(as_uuid=True),
        ForeignKey("profile.id", ondelete="CASCADE"),
        nullable=False,
    )
    mode = Column(String(10), nullable=False)  # ALL | SUBSET | NONE
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    variant = relationship("SystemVariant")
    profile = relationship("Profile")

    __table_args__ = (
        UniqueConstraint(
            "system_variant_id",
            "profile_id",
            name="uq_svpal_setting_system_variant_id_profile_id",
        ),
        CheckConstraint(
            "mode IN ('ALL','SUBSET','NONE')",
            name="ck_svpal_setting_mode",
        ),
        Index("ix_svpal_setting_system_variant_id", "system_variant_id"),
        Index("ix_svpal_setting_profile_id", "profile_id"),
    )

