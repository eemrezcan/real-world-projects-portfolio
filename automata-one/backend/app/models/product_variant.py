import uuid

from sqlalchemy import Boolean, Column, ForeignKey, Index, Integer, Numeric, String, text
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP, UUID as PGUUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import expression, func

from app.db.base import Base


class ProductVariant(Base):
    __tablename__ = "product_variant"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    product_id = Column(PGUUID(as_uuid=True), ForeignKey("product.id", ondelete="CASCADE"), nullable=False)
    label = Column(String(255), nullable=False)
    sku = Column(String(100), nullable=True, unique=True)
    price_override = Column(Numeric(12, 4), nullable=True)
    weight = Column(Numeric(10, 4), nullable=True)
    attributes = Column(JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb"))
    inventory_item_id = Column(
        PGUUID(as_uuid=True),
        ForeignKey("inventory_item.id", ondelete="SET NULL"),
        nullable=True,
    )
    is_marketplace_visible = Column(Boolean, nullable=False, server_default=expression.true())
    sort_index = Column(Integer, nullable=False, server_default="0")
    is_active = Column(Boolean, nullable=False, server_default=expression.true())
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    product = relationship("Product", back_populates="variants")
    inventory_item = relationship("InventoryItem", foreign_keys=[inventory_item_id])

    __table_args__ = (
        Index("ix_product_variant_product_id", "product_id"),
        Index("ix_product_variant_marketplace", "is_marketplace_visible"),
        Index("ix_product_variant_sort_index", "sort_index"),
    )
