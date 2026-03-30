import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PGUUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import expression, func

from app.db.base import Base


class Product(Base):
    __tablename__ = "product"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    photo_url = Column(String(500), nullable=True)

    pricing_type = Column(String(20), nullable=False, server_default="adetli")
    sales_type = Column(String(20), nullable=False, server_default="standart")
    base_price = Column(Numeric(12, 4), nullable=True)
    unit = Column(String(10), nullable=False, server_default="adet")
    product_type = Column(String(30), nullable=False, server_default="component")
    source_type = Column(String(30), nullable=True)
    source_id = Column(PGUUID(as_uuid=True), nullable=True)
    source_variant_id = Column(PGUUID(as_uuid=True), nullable=True)
    price_mode = Column(String(20), nullable=False, server_default="default")

    is_marketplace_visible = Column(Boolean, nullable=False, server_default=expression.true())
    category = Column(String(100), nullable=True)
    sort_index = Column(Integer, nullable=False, server_default="0")

    is_active = Column(Boolean, nullable=False, server_default=expression.true())
    is_deleted = Column(Boolean, nullable=False, server_default=expression.false())
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    variants = relationship(
        "ProductVariant",
        back_populates="product",
        cascade="all, delete-orphan",
        order_by=lambda: (ProductVariant.sort_index.asc(), ProductVariant.created_at.asc()),
    )

    __table_args__ = (
        CheckConstraint("pricing_type IN ('adetli','olculu')", name="ck_product_pricing_type"),
        CheckConstraint("sales_type IN ('standart','varyantli')", name="ck_product_sales_type"),
        CheckConstraint("unit IN ('adet','m2','m','kg')", name="ck_product_unit"),
        CheckConstraint("product_type IN ('component','system')", name="ck_product_product_type"),
        CheckConstraint("price_mode IN ('default','press','painted')", name="ck_product_price_mode"),
        CheckConstraint(
            "source_type IS NULL OR source_type IN ('profile','glass_type','other_material','remote')",
            name="ck_product_source_type",
        ),
        CheckConstraint(
            "source_variant_id IS NULL OR source_type IN ('profile','other_material')",
            name="ck_product_source_variant_type",
        ),
        UniqueConstraint("source_type", "source_id", "source_variant_id", "price_mode", name="uq_product_source_variant_tuple"),
        Index("ix_product_name", "name"),
        Index("ix_product_category", "category"),
        Index("ix_product_marketplace", "is_marketplace_visible"),
        Index("ix_product_active", "is_active"),
        Index("ix_product_sort_index", "sort_index"),
        Index("ix_product_source_binding", "source_type", "source_id", "source_variant_id", "price_mode"),
        Index(
            "uq_product_source_without_variant",
            "source_type",
            "source_id",
            "price_mode",
            unique=True,
            postgresql_where=text("source_variant_id IS NULL"),
        ),
    )


from app.models.product_variant import ProductVariant  # noqa: E402
