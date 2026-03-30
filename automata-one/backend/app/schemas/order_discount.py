from datetime import datetime
from decimal import Decimal
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field


class OrderDiscountCreate(BaseModel):
    scope: str = Field(..., min_length=1)
    line_item_type: Optional[str] = None
    line_item_id: Optional[UUID] = None
    discount_type: str = Field(..., min_length=1)
    discount_value: Decimal = Field(..., ge=0)
    reason: Optional[str] = None


class OrderDiscountOut(BaseModel):
    id: UUID
    order_id: UUID
    scope: str
    line_item_type: Optional[str] = None
    line_item_id: Optional[UUID] = None
    discount_type: str
    discount_value: Decimal
    discount_amount: Decimal
    reason: Optional[str] = None
    applied_by: Optional[UUID] = None
    created_at: datetime

    class Config:
        orm_mode = True


class OrderDiscountListOut(BaseModel):
    items: list[OrderDiscountOut]
    total: int
