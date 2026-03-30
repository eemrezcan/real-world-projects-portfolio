# app/models/profile_length.py

import uuid
from sqlalchemy import Column, Integer, Boolean, ForeignKey, UniqueConstraint, Index
from sqlalchemy.dialects.postgresql import UUID, TIMESTAMP
from sqlalchemy.sql import func, expression
from sqlalchemy.orm import relationship

from app.db.base import Base


class ProfileLength(Base):
    __tablename__ = "profile_length"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    profile_id = Column(UUID(as_uuid=True), ForeignKey("profile.id", ondelete="CASCADE"), nullable=False)
    length_mm = Column(Integer, nullable=False)
    is_active = Column(Boolean, nullable=False, server_default=expression.true())
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    profile = relationship("Profile", back_populates="lengths")

    __table_args__ = (
        UniqueConstraint("profile_id", "length_mm", name="uq_profile_length_profile_id_length_mm"),
        Index("ix_profile_length_profile_id", "profile_id"),
    )
