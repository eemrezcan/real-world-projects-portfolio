from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field


DeliveryStatus = Literal["pending", "scheduled", "in_transit", "delivered", "cancelled"]
StockReturnItemType = Literal["profile", "glass", "other_material", "remote", "product"]


class OrderDeliveryUpdate(BaseModel):
    planned_delivery_date: Optional[datetime] = None
    actual_delivery_date: Optional[datetime] = None
    delivery_address: Optional[str] = None
    delivery_city: Optional[str] = None
    vehicle_info: Optional[str] = None
    delivery_notes: Optional[str] = None
    status: Optional[DeliveryStatus] = None


class OrderDeliveryStatusUpdate(BaseModel):
    status: DeliveryStatus


class OrderDeliveryOut(BaseModel):
    id: UUID
    order_id: UUID
    planned_delivery_date: Optional[datetime] = None
    actual_delivery_date: Optional[datetime] = None
    delivery_address: Optional[str] = None
    delivery_city: Optional[str] = None
    vehicle_info: Optional[str] = None
    delivery_notes: Optional[str] = None
    status: DeliveryStatus
    customer_address: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        orm_mode = True


class StockReturnItem(BaseModel):
    item_type: StockReturnItemType
    item_id: UUID
    variant_key: Optional[str] = None
    qty_base: Decimal = Field(..., gt=0)
    return_reason: str = Field(..., min_length=1)


class StockReturnRequest(BaseModel):
    items: list[StockReturnItem] = Field(..., min_items=1)
    general_notes: Optional[str] = None


class ProductStockReturnRequest(BaseModel):
    cart_product_id: UUID
    quantity: Decimal = Field(..., gt=0)
    return_reason: str = Field(..., min_length=1)
    general_notes: Optional[str] = None


class StockReturnOut(BaseModel):
    movement_count: int
    skipped_count: int
