from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field


class CurrencyRateUpsertIn(BaseModel):
    base_currency: str = Field(..., min_length=3, max_length=5)
    quote_currency: str = Field(..., min_length=3, max_length=5)
    rate: Decimal = Field(..., gt=0)
    source: Optional[str] = Field(default="manual", max_length=50)
    is_active: bool = True
    fetched_at: Optional[datetime] = None


class CurrencyRateOut(BaseModel):
    id: UUID
    base_currency: str
    quote_currency: str
    rate: Decimal
    source: str
    is_active: bool
    fetched_at: datetime
    created_at: datetime
    updated_at: datetime

    class Config:
        orm_mode = True


class CurrencyRatePageOut(BaseModel):
    items: list[CurrencyRateOut]
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool
