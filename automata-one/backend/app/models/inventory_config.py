from __future__ import annotations

import uuid

from sqlalchemy import Boolean, CheckConstraint, Column, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID
from sqlalchemy.sql import expression, func

from app.db.base import Base


class InventoryConfig(Base):
    __tablename__ = "inventory_config"

    id = Column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    singleton_key = Column(Boolean, nullable=False, server_default=expression.true())
    stock_deduction_mode = Column(String(20), nullable=False, server_default="auto")
    created_at = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now())
    updated_at = Column(TIMESTAMP(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now())

    __table_args__ = (
        CheckConstraint("stock_deduction_mode IN ('auto','manual')", name="ck_inventory_config_mode"),
        UniqueConstraint("singleton_key", name="uq_inventory_config_singleton_key"),
    )
