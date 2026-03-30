from __future__ import annotations

import uuid

from sqlalchemy import Boolean, CheckConstraint, Column, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, TIMESTAMP, UUID as PGUUID
from sqlalchemy.orm import relationship, synonym
from sqlalchemy.sql import expression, func

from app.db.base import Base


class CartProduct(Base):
    __tablename__ = "cart_product"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    cart_id = Column("cart_id", PGUUID(as_uuid=True), ForeignKey("cart.id", ondelete="CASCADE"), nullable=False)
    product_id = Column(PGUUID(as_uuid=True), ForeignKey("product.id"), nullable=False)
    product_variant_id = Column(
        PGUUID(as_uuid=True),
        ForeignKey("product_variant.id", ondelete="SET NULL"),
        nullable=True,
    )

    quantity = Column(Numeric(12, 4), nullable=False)
    unit_price = Column(Numeric(12, 4), nullable=False)
    price_currency = Column(String(5), nullable=False, server_default="TRY")
    fx_rate_to_try = Column(Numeric(18, 8), nullable=False, server_default="1")
    note = Column(Text, nullable=True)
    component_metadata = Column("metadata", JSONB, nullable=True)
    migrated_from_type = Column(String(30), nullable=True)
    migrated_from_id = Column(PGUUID(as_uuid=True), nullable=True)
    product_name_snapshot = Column(String(255), nullable=True)
    variant_label_snapshot = Column(String(255), nullable=True)
    product_photo_url_snapshot = Column(String(500), nullable=True)
    pricing_type_snapshot = Column(String(20), nullable=True)
    unit_snapshot = Column(String(10), nullable=True)
    inventory_item_id_snapshot = Column(PGUUID(as_uuid=True), nullable=True)
    inventory_item_type_snapshot = Column(String(30), nullable=True)
    inventory_variant_key_snapshot = Column(String(50), nullable=True)
    qty_base_snapshot = Column(Numeric(18, 4), nullable=True)
    resolution_state = Column(String(20), nullable=False, server_default="active")
    invalidation_reason_code = Column(String(100), nullable=True)
    same_source_group_id = Column(String(128), nullable=True)
    inherited_source_lock_reason = Column(String(64), nullable=True)
    provenance_lineage_node_id = Column(PGUUID(as_uuid=True), ForeignKey("system_lineage_node.id"), nullable=True)

    is_active = Column(Boolean, nullable=False, server_default=expression.true())
    order_index = Column(Integer, nullable=False, server_default="0")
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    cart = relationship("Cart", back_populates="products")
    product = relationship("Product")
    product_variant = relationship("ProductVariant")
    provenance_lineage_node = relationship("SystemLineageNode", foreign_keys=[provenance_lineage_node_id])

    __table_args__ = (
        CheckConstraint(
            "migrated_from_type IS NULL OR migrated_from_type IN ('extra_profile','extra_glass','extra_material','extra_remote')",
            name="ck_cart_product_migrated_from_type",
        ),
        UniqueConstraint("migrated_from_type", "migrated_from_id", name="uq_cart_product_migrated_from"),
        Index("ix_cart_product_cart_id", "cart_id"),
        Index("ix_cart_product_product_id", "product_id"),
        Index("ix_cart_product_variant_id", "product_variant_id"),
        Index("ix_cart_product_order_index", "order_index"),
        Index("ix_cart_product_migrated_from", "migrated_from_type", "migrated_from_id"),
        Index("ix_cart_product_same_source_group_id", "same_source_group_id"),
        Index("ix_cart_product_provenance_lineage_node_id", "provenance_lineage_node_id"),
    )
