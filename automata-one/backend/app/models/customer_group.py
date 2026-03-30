import uuid

from sqlalchemy import Boolean, Column, ForeignKey, Index, Integer, String, Text
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PGUUID
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func

from app.db.base import Base


class CustomerGroup(Base):
    __tablename__ = "customer_group"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name = Column(String(100), nullable=False, unique=True)
    description = Column(Text, nullable=True)
    sort_order = Column(Integer, nullable=False, default=0)
    is_active = Column(Boolean, nullable=False, default=True)
    price_list_id = Column(PGUUID(as_uuid=True), ForeignKey("price_list.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    price_list = relationship("PriceList", foreign_keys=[price_list_id], back_populates="customer_groups")
    customers = relationship("Customer", back_populates="customer_group")


Index("ix_customer_group_active", CustomerGroup.is_active)
Index("ix_customer_group_sort", CustomerGroup.sort_order)
