from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field, root_validator

from app.schemas.cart_component_metadata import (
    CartProductMetadataIn,
    CartProductMetadataOut,
)
from app.schemas.product import ProductPricingType, ProductSourceType, ProductType, ProductUnit


ProductBehavior = Literal["count", "variant_count", "length", "area"]


class CartProductAdd(BaseModel):
    product_id: UUID
    product_variant_id: Optional[UUID] = None
    quantity: Decimal = Field(..., gt=0)
    note: Optional[str] = Field(None, max_length=2000)
    metadata: Optional[CartProductMetadataIn] = None


class CartProductUpdate(BaseModel):
    quantity: Optional[Decimal] = Field(None, gt=0)
    note: Optional[str] = Field(None, max_length=2000)
    metadata: Optional[CartProductMetadataIn] = None
    is_active: Optional[bool] = None
    order_index: Optional[int] = Field(None, ge=0)


class CartProductOut(BaseModel):
    id: UUID
    cart_id: UUID
    product_id: UUID
    product_variant_id: Optional[UUID] = None
    product_type: ProductType = "component"
    source_type: Optional[ProductSourceType] = None
    source_id: Optional[UUID] = None
    source_variant_id: Optional[UUID] = None
    quantity: Decimal
    pricing_quantity: Decimal
    pricing_uom: str
    unit_price: Decimal
    price_currency: str
    note: Optional[str] = None
    metadata: Optional[CartProductMetadataOut] = None
    migrated_from_type: Optional[str] = None
    migrated_from_id: Optional[UUID] = None
    same_source_group_id: Optional[str] = None
    source_kind: Literal["inherited", "local"] = "local"
    inherited_source_lock_reason: Optional[str] = None
    provenance_lineage_node_id: Optional[UUID] = None
    is_active: bool
    order_index: int
    created_at: datetime
    updated_at: datetime
    product_name: str
    product_name_snapshot: Optional[str] = None
    variant_label: Optional[str] = None
    variant_label_snapshot: Optional[str] = None
    product_photo_url: Optional[str] = None
    product_photo_url_snapshot: Optional[str] = None
    pricing_type: ProductPricingType
    pricing_type_snapshot: Optional[ProductPricingType] = None
    unit: ProductUnit
    unit_snapshot: Optional[ProductUnit] = None
    inventory_item_id_snapshot: Optional[UUID] = None
    inventory_item_type_snapshot: Optional[str] = None
    inventory_variant_key_snapshot: Optional[str] = None
    qty_base_snapshot: Optional[Decimal] = None
    line_total_formula: Optional[str] = None
    line_total: Decimal


class CartProductListOut(BaseModel):
    items: list[CartProductOut] = Field(default_factory=list)
    total_price: Decimal = Decimal("0")


class DealerCartProductMetadataIn(BaseModel):
    behavior: ProductBehavior
    variant_key: Optional[str] = Field(None, max_length=50)
    length_mm: Optional[Decimal] = Field(None, gt=0)
    width_mm: Optional[Decimal] = Field(None, gt=0)
    height_mm: Optional[Decimal] = Field(None, gt=0)
    count: Optional[int] = Field(None, gt=0)

    @root_validator
    def validate_behavior_payload(cls, values: dict[str, Any]) -> dict[str, Any]:
        behavior = values.get("behavior")
        required_by_behavior = {
            "count": set(),
            "variant_count": {"variant_key"},
            "length": {"length_mm"},
            "area": {"width_mm", "height_mm", "count"},
        }
        forbidden_by_behavior = {
            "count": {"variant_key", "length_mm", "width_mm", "height_mm", "count"},
            "variant_count": {"length_mm", "width_mm", "height_mm", "count"},
            "length": {"variant_key", "width_mm", "height_mm", "count"},
            "area": {"variant_key", "length_mm"},
        }
        required_fields = required_by_behavior.get(behavior, set())
        missing = sorted(
            field_name for field_name in required_fields if values.get(field_name) in (None, "")
        )
        if missing:
            raise ValueError(f"behavior '{behavior}' requires: {', '.join(missing)}")
        forbidden = sorted(
            field_name
            for field_name in forbidden_by_behavior.get(behavior, set())
            if values.get(field_name) not in (None, "")
        )
        if forbidden:
            raise ValueError(f"behavior '{behavior}' cannot include: {', '.join(forbidden)}")
        return values

    class Config:
        extra = "forbid"


class DealerCartProductMetadataOut(DealerCartProductMetadataIn):
    class Config:
        extra = "forbid"


class DealerProductVariantOptionOut(BaseModel):
    variant_key: str
    label: str
    product_variant_id: Optional[UUID] = None
    price: Optional[Decimal] = None
    effective_price: Optional[Decimal] = None
    in_stock: Optional[bool] = None
    selection_priority: int = 0
    is_default: bool = False

    class Config:
        extra = "forbid"


class DealerCartProductAdd(BaseModel):
    product_id: UUID
    product_variant_id: Optional[UUID] = None
    quantity: Decimal = Field(..., gt=0)
    note: Optional[str] = Field(None, max_length=2000)
    metadata: DealerCartProductMetadataIn

    class Config:
        extra = "forbid"


class DealerCartProductUpdate(BaseModel):
    quantity: Optional[Decimal] = Field(None, gt=0)
    note: Optional[str] = Field(None, max_length=2000)
    metadata: Optional[DealerCartProductMetadataIn] = None
    is_active: Optional[bool] = None
    order_index: Optional[int] = Field(None, ge=0)

    class Config:
        extra = "forbid"


class DealerCartProductOut(BaseModel):
    id: UUID
    cart_id: UUID
    product_id: UUID
    product_variant_id: Optional[UUID] = None
    product_type: ProductType = "component"
    behavior: ProductBehavior
    variant_options: list[DealerProductVariantOptionOut] = Field(default_factory=list)
    display_unit: str
    form_defaults: dict[str, Any] = Field(default_factory=dict)
    quantity: Decimal
    unit_price: Decimal
    price_currency: str
    note: Optional[str] = None
    metadata: DealerCartProductMetadataOut
    same_source_group_id: Optional[str] = None
    source_kind: Literal["inherited", "local"] = "local"
    inherited_source_lock_reason: Optional[str] = None
    provenance_lineage_node_id: Optional[UUID] = None
    is_active: bool
    order_index: int
    created_at: datetime
    updated_at: datetime
    product_name: str
    variant_label: Optional[str] = None
    product_photo_url: Optional[str] = None
    pricing_type: ProductPricingType
    unit: ProductUnit
    line_total: Decimal

    class Config:
        extra = "forbid"


class DealerCartProductListOut(BaseModel):
    items: list[DealerCartProductOut] = Field(default_factory=list)
    total_price: Decimal = Decimal("0")

    class Config:
        extra = "forbid"
