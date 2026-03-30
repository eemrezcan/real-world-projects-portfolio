from __future__ import annotations

import uuid
from decimal import Decimal

from sqlalchemy import Boolean, CheckConstraint, Column, Index, Numeric, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import TIMESTAMP, UUID as PGUUID
from sqlalchemy.sql import func

from app.db.base import Base


class CurrencyRate(Base):
    __tablename__ = "currency_rate"

    id = Column(PGUUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    base_currency = Column(String(5), nullable=False)
    quote_currency = Column(String(5), nullable=False)
    rate = Column(Numeric(18, 8), nullable=False, default=Decimal("1.00000000"))
    source = Column(String(50), nullable=False, default="manual")
    is_active = Column(Boolean, nullable=False, default=True)
    fetched_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    created_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), nullable=False)
    updated_at = Column(TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint("base_currency", "quote_currency", name="uq_currency_rate_pair"),
        CheckConstraint("rate > 0", name="ck_currency_rate_positive"),
        Index("ix_currency_rate_pair_active", "base_currency", "quote_currency", "is_active"),
    )
