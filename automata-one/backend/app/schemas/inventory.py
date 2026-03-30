from __future__ import annotations

from datetime import datetime
from typing import Any, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field


ItemType = Literal["profile", "glass", "other_material", "remote", "product"]
BaseUom = Literal["KG", "M", "ADET", "M2"]
StockResolution = Literal["cancel", "allow_negative", "skip_deduction"]
MovementType = Literal["IN", "OUT", "ADJUST", "RESERVE", "RELEASE"]
MovementGroup = Literal["incoming", "outgoing", "neutral"]
TxStatus = Literal["PENDING", "POSTED", "FAILED"]
MovementSourceType = Literal[
    "system_optimization",
    "direct_product_sale",
    "manual_adjust",
    "stock_return",
    "initial_load",
]


class InventoryItemProfileUpsertIn(BaseModel):
    variant_key: Optional[str] = Field(None, max_length=50)
    base_uom: Optional[BaseUom] = None
    factor_to_base: Optional[float] = Field(None, gt=0)
    min_qty_base: Optional[float] = None
    is_active: Optional[bool] = None


class ManualInventoryMovementIn(BaseModel):
    item_type: ItemType
    item_id: UUID
    variant_key: Optional[str] = Field(None, max_length=50)
    movement_type: MovementType
    reason: str = Field(..., min_length=1, max_length=40)
    qty_delta_base: float
    idempotency_key: str = Field(..., min_length=1, max_length=120)
    note: Optional[str] = None
    cart_id: Optional[UUID] = None


class ManualInventoryItemCreateIn(BaseModel):
    item_type: ItemType
    item_id: UUID
    variant_keys: Optional[list[str]] = None
    min_qty_base: float = Field(0, ge=0)
    current_qty_base: float = Field(0, ge=0)


class ProfileDeductionIn(BaseModel):
    profile_id: UUID
    variant_key: str = Field(..., min_length=1, max_length=50)
    qty: int = Field(..., gt=0)


class InventoryItemOut(BaseModel):
    id: UUID
    item_type: ItemType
    item_id: UUID
    variant_key: Optional[str]
    base_uom: BaseUom
    factor_to_base: float
    current_qty_base: float
    min_qty_base: float
    stock_status: Literal["negative", "out_of_stock", "low_stock", "ok"]
    gap_to_min: float
    is_active: bool
    item: Optional[dict[str, Any]] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        orm_mode = True


class TenantCompactOut(BaseModel):
    id: UUID
    username: Optional[str] = None
    name: Optional[str] = None
    email: Optional[str] = None
    role: Optional[str] = None
    city: Optional[str] = None

    class Config:
        orm_mode = True


class InventoryMovementOut(BaseModel):
    id: UUID
    tenant_id: UUID
    tenant: Optional[TenantCompactOut] = None
    inventory_item_id: UUID
    inventory_item_type: Optional[ItemType] = None
    inventory_item_variant_key: Optional[str] = None
    inventory_item: Optional[InventoryItemOut] = None
    movement_type: MovementType
    movement_group: Optional[MovementGroup] = None
    reason: str
    source_type: Optional[MovementSourceType] = None
    qty_delta_base: float
    balance_before_base: float
    balance_after_base: float
    batch_id: Optional[UUID]
    cart_id: Optional[UUID]
    idempotency_key: Optional[str]
    note: Optional[str]
    created_by: Optional[UUID]
    created_at: datetime

    class Config:
        orm_mode = True


class CartInventoryTxOut(BaseModel):
    id: UUID
    tenant_id: UUID
    cart_id: UUID
    status: TxStatus
    mode: StockResolution
    batch_id: Optional[UUID]
    summary_json: Optional[dict]
    error_code: Optional[str]
    error_detail: Optional[str]
    created_by: Optional[UUID]
    created_at: datetime
    updated_at: datetime

    class Config:
        orm_mode = True


class InventoryItemPageOut(BaseModel):
    items: list[InventoryItemOut]
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool


class InventoryMovementPageOut(BaseModel):
    items: list[InventoryMovementOut]
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool


class ManualInventoryItemCreateOut(BaseModel):
    created: list[InventoryItemOut]
    skipped: list[str]
    initial_movements: int


class InventoryConfigOut(BaseModel):
    stock_deduction_mode: Literal["auto", "manual"]

    class Config:
        orm_mode = True


class InventoryConfigUpdate(BaseModel):
    stock_deduction_mode: Literal["auto", "manual"]


class ManualCartDeductIn(BaseModel):
    stock_resolution: Literal["cancel", "allow_negative"] = "cancel"
