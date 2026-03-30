import uuid

from sqlalchemy import Boolean, CheckConstraint, Column, ForeignKey, Index, Integer, Numeric, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID as PGUUID, TIMESTAMP
from sqlalchemy.orm import relationship
from sqlalchemy.sql import expression, func

from app.db.base import Base


class OtherMaterialVariant(Base):
    __tablename__ = "other_material_variant"
    __table_args__ = (
        UniqueConstraint("material_id", "length_mm", name="uq_other_material_variant_material_length"),
        CheckConstraint("length_mm > 0", name="ck_other_material_variant_length_positive"),
        Index("ix_other_material_variant_material_id", "material_id"),
    )

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    material_id = Column(PGUUID(as_uuid=True), ForeignKey("other_material.id", ondelete="CASCADE"), nullable=False)
    length_mm = Column(Integer, nullable=False)
    label = Column(String(50), nullable=True)
    unit_price_override = Column(Numeric, nullable=True)
    is_active = Column(Boolean, nullable=False, server_default=expression.true())
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    material = relationship("OtherMaterial")
