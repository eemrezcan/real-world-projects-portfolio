from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field


PaymentMethod = Literal["cash", "bank_transfer", "credit_card", "check", "other"]
PaymentStatus = Literal["unpaid", "partial", "paid", "overdue"]


class OrderPaymentCreate(BaseModel):
    amount: Decimal = Field(..., ge=0)
    payment_method: PaymentMethod
    payment_date: datetime
    due_date: Optional[datetime] = None
    is_paid: bool = True
    reference_no: Optional[str] = None
    notes: Optional[str] = None


class OrderPaymentUpdate(BaseModel):
    amount: Optional[Decimal] = Field(None, ge=0)
    payment_method: Optional[PaymentMethod] = None
    payment_date: Optional[datetime] = None
    due_date: Optional[datetime] = None
    is_paid: Optional[bool] = None
    reference_no: Optional[str] = None
    notes: Optional[str] = None


class OrderPaymentOut(BaseModel):
    id: UUID
    order_id: UUID
    amount: Decimal
    payment_method: PaymentMethod
    payment_date: datetime
    due_date: Optional[datetime] = None
    is_paid: bool
    reference_no: Optional[str] = None
    notes: Optional[str] = None
    recorded_by: Optional[UUID] = None
    recorder_name: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        orm_mode = True


class OrderPaymentSummary(BaseModel):
    grand_total: Decimal
    total_paid: Decimal
    remaining_balance: Decimal
    payment_status: PaymentStatus
    payment_count: int
    next_due_date: Optional[datetime] = None
    overdue_amount: Decimal


class OrderCostAnalysis(BaseModel):
    material_cost: dict
    waste_cost: dict
    total_cost: Decimal
    sale_price: Decimal
    profit: Decimal
    profit_margin_percent: Decimal
    data_quality: Optional[dict] = None
