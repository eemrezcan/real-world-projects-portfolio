from datetime import datetime
from decimal import Decimal
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field, root_validator


ProductPricingType = Literal["adetli", "olculu"]
ProductSalesType = Literal["standart", "varyantli"]
ProductUnit = Literal["adet", "m2", "m", "kg"]
ProductType = Literal["component", "system"]
ProductSourceType = Literal["profile", "glass_type", "other_material", "remote"]
ProductPriceMode = Literal["default", "press", "painted"]


_LEGACY_SOURCE_MATERIAL_DETAIL = (
    "source_material_id kaldirildi. other_material kaynaklari icin "
    "source_type='other_material' ve source_id kullanin"
)


def _reject_legacy_source_material(values: dict | None) -> dict:
    data = dict(values or {})
    if "source_material_id" in data:
        raise ValueError(_LEGACY_SOURCE_MATERIAL_DETAIL)
    return data


class ProductVariantCreate(BaseModel):
    label: str = Field(..., min_length=1, max_length=255)
    sku: Optional[str] = Field(None, min_length=1, max_length=100)
    price_override: Optional[Decimal] = Field(None, ge=0)
    weight: Optional[Decimal] = Field(None, ge=0)
    attributes: dict = Field(default_factory=dict)
    inventory_item_id: Optional[UUID] = None
    create_stock_card: bool = False
    is_marketplace_visible: bool = True
    sort_index: int = 0


class ProductVariantUpdate(BaseModel):
    label: Optional[str] = Field(None, min_length=1, max_length=255)
    sku: Optional[str] = Field(None, min_length=1, max_length=100)
    price_override: Optional[Decimal] = Field(None, ge=0)
    weight: Optional[Decimal] = Field(None, ge=0)
    attributes: Optional[dict] = None
    inventory_item_id: Optional[UUID] = None
    create_stock_card: Optional[bool] = None
    is_marketplace_visible: Optional[bool] = None
    sort_index: Optional[int] = None
    is_active: Optional[bool] = None


class ProductVariantOut(BaseModel):
    id: UUID
    product_id: UUID
    label: str
    sku: Optional[str] = None
    price_override: Optional[Decimal] = None
    weight: Optional[Decimal] = None
    attributes: dict = Field(default_factory=dict)
    inventory_item_id: Optional[UUID] = None
    is_marketplace_visible: bool
    sort_index: int
    is_active: bool
    created_at: datetime
    updated_at: datetime

    class Config:
        orm_mode = True


class ProductCreate(BaseModel):
    description: Optional[str] = None
    photo_url: Optional[str] = Field(None, max_length=500)
    source_type: ProductSourceType
    source_id: UUID
    source_variant_id: Optional[UUID] = None
    price_mode: ProductPriceMode = "default"
    is_marketplace_visible: bool = True
    sort_index: int = 0

    @root_validator(pre=True)
    def reject_legacy_source_material(cls, values):
        return _reject_legacy_source_material(values)

    @root_validator
    def validate_source_variant_binding(cls, values):
        source_type = values.get("source_type")
        source_variant_id = values.get("source_variant_id")
        price_mode = values.get("price_mode") or "default"
        if source_type == "profile":
            if source_variant_id is None:
                raise ValueError("source_variant_id is required for source_type='profile'")
            if price_mode not in {"press", "painted"}:
                raise ValueError("price_mode must be 'press' or 'painted' for source_type='profile'")
        if source_type not in {"profile", "other_material"} and source_variant_id is not None:
            raise ValueError("source_variant_id can only be used with source_type='profile' or 'other_material'")
        if source_type != "profile" and price_mode != "default":
            raise ValueError("price_mode can only be 'press' or 'painted' for source_type='profile'")
        return values


class ProductUpdate(BaseModel):
    description: Optional[str] = None
    photo_url: Optional[str] = Field(None, max_length=500)
    is_marketplace_visible: Optional[bool] = None
    sort_index: Optional[int] = None
    is_active: Optional[bool] = None

    @root_validator(pre=True)
    def reject_legacy_source_material(cls, values):
        return _reject_legacy_source_material(values)


class ProductOut(BaseModel):
    id: UUID
    description: Optional[str] = None
    photo_url: Optional[str] = None
    source_type: ProductSourceType
    source_id: UUID
    source_variant_id: Optional[UUID] = None
    price_mode: ProductPriceMode = "default"
    final_unit_price: Optional[Decimal] = None
    is_marketplace_visible: bool
    sort_index: int
    is_active: bool
    is_deleted: bool
    variants: list[ProductVariantOut] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime

    class Config:
        orm_mode = True


class ProductPageOut(BaseModel):
    items: list[ProductOut]
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool


class PublishRequest(BaseModel):
    description: Optional[str] = None
    photo_url: Optional[str] = Field(None, max_length=500)
    source_variant_id: Optional[UUID] = None
    price_mode: Optional[ProductPriceMode] = None
    mode: Optional[Literal["single_variant", "all_variants", "base"]] = None


class ProductSettingsUpdate(BaseModel):
    description: Optional[str] = None
    photo_url: Optional[str] = Field(None, max_length=500)
    is_marketplace_visible: Optional[bool] = None
