import uuid
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PGUUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base


class PriceList(Base):
    __tablename__ = "price_list"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(String(100), nullable=False)
    description = Column(Text, nullable=True)
    currency = Column(String(5), nullable=False, default="TRY")
    price_type = Column(String(20), nullable=False, default="multiplier")
    default_multiplier = Column(Numeric(8, 4), nullable=False, default=Decimal("1.0000"))
    is_active = Column(Boolean, nullable=False, default=True)
    is_default = Column(Boolean, nullable=False, default=False)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    items = relationship("PriceListItem", back_populates="price_list", cascade="all, delete-orphan")
    customer_groups = relationship("CustomerGroup", back_populates="price_list")
    dealers = relationship("AppUser", back_populates="price_list")

    __table_args__ = (
        CheckConstraint("price_type IN ('multiplier','fixed')", name="ck_price_list_price_type"),
        Index("ix_price_list_active", "is_active"),
        Index(
            "ux_price_list_single_default",
            "is_default",
            unique=True,
            postgresql_where=text("is_default = true"),
        ),
    )


class PriceListItem(Base):
    __tablename__ = "price_list_item"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    price_list_id = Column(PGUUID(as_uuid=True), ForeignKey("price_list.id", ondelete="CASCADE"), nullable=False)
    item_type = Column(String(30), nullable=False)
    item_id = Column(PGUUID(as_uuid=True), nullable=False)
    multiplier = Column(Numeric(8, 4), nullable=True)
    fixed_price = Column(Numeric(12, 2), nullable=True)
    fixed_press_price = Column(Numeric(12, 2), nullable=True)
    fixed_painted_price = Column(Numeric(12, 2), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    price_list = relationship("PriceList", back_populates="items")

    __table_args__ = (
        CheckConstraint(
            "item_type IN ('profile','glass','other_material','remote','product')",
            name="ck_price_list_item_type",
        ),
        UniqueConstraint("price_list_id", "item_type", "item_id", name="uq_price_list_item"),
        Index("ix_price_list_item_list", "price_list_id"),
    )
