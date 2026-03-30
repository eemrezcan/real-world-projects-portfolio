import uuid

from sqlalchemy import CheckConstraint, Column, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import UUID as PGUUID, TIMESTAMP
from sqlalchemy.sql import func

from app.db.base import Base


class CartProfileDeduction(Base):
    __tablename__ = "cart_profile_deduction"

    __table_args__ = (
        UniqueConstraint(
            "cart_id",
            "profile_id",
            "variant_key",
            name="uq_project_profile_deduction_project_profile_variant",
        ),
        CheckConstraint("qty > 0", name="ck_project_profile_deduction_qty_positive"),
        CheckConstraint("btrim(variant_key) <> ''", name="ck_project_profile_deduction_variant_key_non_empty"),
        Index("ix_project_profile_deduction_project_id", "cart_id"),
    )

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    cart_id = Column(PGUUID(as_uuid=True), ForeignKey("cart.id", ondelete="CASCADE"), nullable=False)
    profile_id = Column(PGUUID(as_uuid=True), ForeignKey("profile.id"), nullable=False)
    variant_key = Column(String(50), nullable=False)
    qty = Column(Integer, nullable=False)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)
