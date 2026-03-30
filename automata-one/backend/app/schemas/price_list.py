from datetime import datetime
from decimal import Decimal
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field


PriceType = Literal["multiplier", "fixed"]
PriceListItemType = Literal["profile", "glass", "other_material", "remote", "product"]


class PriceListCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = None
    currency: str = Field(default="TRY", min_length=3, max_length=5)
    price_type: PriceType = "multiplier"
    default_multiplier: Decimal = Decimal("1.0000")
    is_active: bool = True
    is_default: bool = False


class PriceListUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    description: Optional[str] = None
    currency: Optional[str] = Field(None, min_length=3, max_length=5)
    price_type: Optional[PriceType] = None
    default_multiplier: Optional[Decimal] = None
    is_active: Optional[bool] = None
    is_default: Optional[bool] = None


class PriceListOut(BaseModel):
    id: UUID
    name: str
    description: Optional[str] = None
    currency: str
    price_type: PriceType
    default_multiplier: Decimal
    is_active: bool
    is_default: bool
    item_count: int = 0
    created_at: datetime
    updated_at: datetime

    class Config:
        orm_mode = True


class PriceListItemUpsertIn(BaseModel):
    item_type: PriceListItemType
    item_id: UUID
    multiplier: Optional[Decimal] = None
    fixed_price: Optional[Decimal] = Field(None, ge=0)
    fixed_press_price: Optional[Decimal] = Field(None, ge=0)
    fixed_painted_price: Optional[Decimal] = Field(None, ge=0)


class PriceListItemOut(BaseModel):
    id: UUID
    item_type: PriceListItemType
    item_id: UUID
    item_name: str
    item_code: Optional[str] = None
    multiplier: Optional[Decimal] = None
    fixed_price: Optional[Decimal] = None
    fixed_press_price: Optional[Decimal] = None
    fixed_painted_price: Optional[Decimal] = None
    base_price: Decimal
    effective_price: Decimal
    created_at: datetime
    updated_at: datetime

    class Config:
        orm_mode = True


class PriceListDetailOut(BaseModel):
    id: UUID
    name: str
    description: Optional[str] = None
    currency: str
    price_type: PriceType
    default_multiplier: Decimal
    is_active: bool
    is_default: bool
    items: list[PriceListItemOut]
    item_count: int
    created_at: datetime
    updated_at: datetime


class PriceListItemBulkIn(BaseModel):
    items: list[PriceListItemUpsertIn] = Field(default_factory=list)


class AssignDealerPriceListIn(BaseModel):
    price_list_id: Optional[UUID] = None


class AssignGroupPriceListIn(BaseModel):
    price_list_id: Optional[UUID] = None


class PriceListPageOut(BaseModel):
    items: list[PriceListOut]
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool


class PriceListRepriceIn(BaseModel):
    dealer_id: Optional[UUID] = None
    customer_group_id: Optional[UUID] = None
    apply_changes: bool = False


class PriceListRepriceOut(BaseModel):
    scope: str
    scope_id: UUID
    dry_run: bool
    project_count: int
    scanned_rows: int
    changed_rows: int
    changed_by_type: dict[str, int]
