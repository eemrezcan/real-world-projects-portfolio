from __future__ import annotations

from decimal import Decimal
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field, root_validator, validator

from app.schemas.product import ProductSourceType


PROJECT_PRODUCT_METADATA_SCHEMA_VERSION = 1


class CartProductMetadataPdf(BaseModel):
    cam_ciktisi: bool = True
    profil_aksesuar_ciktisi: bool = True
    boya_ciktisi: bool = True
    siparis_ciktisi: bool = True
    optimizasyon_detayli_ciktisi: bool = True
    optimizasyon_detaysiz_ciktisi: bool = True

    class Config:
        extra = "forbid"


CartProductBehavior = Literal["count", "variant_count", "length", "area"]


class CartProductBehaviorSnapshot(BaseModel):
    behavior: CartProductBehavior
    variant_key: Optional[str] = Field(None, max_length=50)
    length_mm: Optional[Decimal] = Field(None, ge=0)
    width_mm: Optional[Decimal] = Field(None, ge=0)
    height_mm: Optional[Decimal] = Field(None, ge=0)
    count: Optional[int] = Field(None, ge=0)

    @root_validator
    def validate_behavior_payload(cls, values: dict[str, object]) -> dict[str, object]:
        behavior = values.get("behavior")
        required_by_behavior = {
            "count": set(),
            "variant_count": {"variant_key"},
            "length": {"length_mm"},
            "area": {"width_mm", "height_mm"},
        }
        forbidden_by_behavior = {
            "count": {"variant_key", "length_mm", "width_mm", "height_mm"},
            "variant_count": {"length_mm", "width_mm", "height_mm", "count"},
            "length": {"variant_key", "width_mm", "height_mm", "count"},
            "area": {"variant_key", "length_mm"},
        }
        missing = sorted(
            field_name
            for field_name in required_by_behavior.get(behavior, set())
            if values.get(field_name) in (None, "")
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


class CartProductMetadataIn(BaseModel):
    schema_version: Optional[int] = Field(
        None,
        description="Metadata schema surumu. Blok 2 itibariyla 1 olmalidir.",
    )
    source_type: Optional[ProductSourceType] = Field(
        None,
        description="Opsiyonel guard. Gonderilirse product.source_type ile eslesmelidir.",
    )
    count: Optional[int] = Field(None, ge=0)
    cut_count: Optional[int] = Field(None, ge=0)
    cut_length_mm: Optional[Decimal] = Field(None, ge=0)
    total_weight_kg: Optional[Decimal] = Field(None, ge=0)
    profile_unit_weight: Optional[Decimal] = Field(None, ge=0)
    width_mm: Optional[Decimal] = Field(None, ge=0)
    height_mm: Optional[Decimal] = Field(None, ge=0)
    area_m2: Optional[Decimal] = Field(None, ge=0)
    variant_key: Optional[str] = Field(None, max_length=50)
    is_painted: Optional[bool] = None
    profile_color_id: Optional[UUID] = None
    profile_color_text: Optional[str] = Field(None, max_length=50)
    glass_color_id_1: Optional[UUID] = None
    glass_color_1: Optional[str] = Field(None, max_length=50)
    glass_color_id_2: Optional[UUID] = None
    glass_color_2: Optional[str] = Field(None, max_length=50)
    behavior_snapshot: Optional[CartProductBehaviorSnapshot] = None
    pdf: Optional[CartProductMetadataPdf] = None

    @validator("schema_version")
    def validate_schema_version(cls, value: int | None) -> int | None:
        if value not in (None, PROJECT_PRODUCT_METADATA_SCHEMA_VERSION):
            raise ValueError(f"schema_version must be {PROJECT_PRODUCT_METADATA_SCHEMA_VERSION}")
        return value

    class Config:
        extra = "forbid"


class CartProductMetadataOut(CartProductMetadataIn):
    schema_version: int = PROJECT_PRODUCT_METADATA_SCHEMA_VERSION
    source_type: ProductSourceType

