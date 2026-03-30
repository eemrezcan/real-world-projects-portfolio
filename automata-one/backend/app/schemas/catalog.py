# app/schemas/catalog.py
from datetime import datetime
from decimal import Decimal
from typing import Any, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field, root_validator

from app.schemas.cart_product import DealerProductVariantOptionOut, ProductBehavior
from app.services.other_materials import resolve_other_material_mode_from_values

# ------- Profile
class ProfileBase(BaseModel):
    profil_kodu: str = Field(..., min_length=1)
    profil_isim: str = Field(..., min_length=1)
    profil_kesit_fotograf: Optional[str]
    birim_agirlik: float
    press_price: Optional[float] = None
    painted_price: Optional[float] = None

class ProfileCreate(ProfileBase):
    pass

class ProfileUpdate(BaseModel):
    profil_kodu: Optional[str] = Field(None, min_length=1)
    profil_isim: Optional[str] = Field(None, min_length=1)
    profil_kesit_fotograf: Optional[str] = None
    birim_agirlik: Optional[float] = None
    press_price: Optional[float] = Field(None, ge=0)
    painted_price: Optional[float] = Field(None, ge=0)

class ProfileOut(ProfileBase):
    id: UUID
    created_at: Optional[datetime]
    updated_at: Optional[datetime]
    is_active: bool  # ✅ eklendi

    class Config:
        orm_mode = True


class ProfileLengthsOut(BaseModel):
    profile_id: UUID
    lengths_mm: List[int]


class ProfileLengthsIn(BaseModel):
    lengths_mm: List[int]


class ProfileLengthVariantOut(BaseModel):
    id: UUID
    length_mm: int
    label: str


class ProfilePageOut(BaseModel):
    items: List[ProfileOut]
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool


class ProfileBulkPricingUpdateIn(BaseModel):
    profile_ids: Optional[List[UUID]] = None
    operation: Literal["set", "increase_percent", "increase_amount"]
    targets: List[Literal["press", "painted"]] = Field(default_factory=list)
    press_price: Optional[float] = Field(None, ge=0)
    painted_price: Optional[float] = Field(None, ge=0)
    value: Optional[float] = Field(None, ge=0)


class ProfileBulkPricingUpdateOut(BaseModel):
    updated_count: int
    skipped_count: int = 0

# ------- GlassType
class GlassTypeBase(BaseModel):
    cam_isim: str = Field(..., min_length=1)
    thickness_mm: float
    unit_price: Optional[float] = None
    # birim_agirlik alanı kaldırıldı
    # ↓↓↓ yeni: opsiyonel belirteç alanları
    belirtec_1: Optional[int] = None
    belirtec_2: Optional[int] = None

class GlassTypeCreate(GlassTypeBase):
    pass

# İsteğe bağlı: update senaryoları için kısmi güncelleme şeması
class GlassTypeUpdate(BaseModel):
    cam_isim: Optional[str] = Field(None, min_length=1)
    thickness_mm: Optional[float] = None
    unit_price: Optional[float] = Field(None, ge=0)
    belirtec_1: Optional[int] = None
    belirtec_2: Optional[int] = None

class GlassTypeOut(GlassTypeBase):
    id: UUID
    created_at: Optional[datetime]
    updated_at: Optional[datetime]
    belirtec_1: Optional[int] = None
    belirtec_2: Optional[int] = None
    is_active: bool  # ✅ eklendi

    class Config:
        orm_mode = True

class GlassTypePageOut(BaseModel):
    items: List[GlassTypeOut]
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool

# ------- OtherMaterial
OtherMaterialSatisTuru = Literal["adet", "olcu"]
OtherMaterialOptimizasyonTuru = Literal["bfd_material", "toplam_mm_min_adet"]


class OtherMaterialBase(BaseModel):
    diger_malzeme_isim: str = Field(..., min_length=1)
    birim: str = Field(..., min_length=1)
    birim_agirlik: float
    varyantli: bool
    satis_turu: OtherMaterialSatisTuru
    optimizasyon_turu: Optional[OtherMaterialOptimizasyonTuru] = None
    unit_price: Optional[float] = None

    @root_validator
    def validate_mode(cls, values):
        resolve_other_material_mode_from_values(
            varyantli=values.get("varyantli"),
            satis_turu=values.get("satis_turu"),
            optimizasyon_turu=values.get("optimizasyon_turu"),
            birim=values.get("birim"),
            strict=True,
        )
        return values

class OtherMaterialVariantIn(BaseModel):
    length_mm: int = Field(..., gt=0)
    label: Optional[str] = Field(None, max_length=50)
    unit_price_override: Optional[float] = Field(None, ge=0)


class OtherMaterialCreate(OtherMaterialBase):
    variants: Optional[List[OtherMaterialVariantIn]] = None

class OtherMaterialVariantOut(BaseModel):
    id: UUID
    material_id: UUID
    length_mm: int
    label: Optional[str] = None
    unit_price_override: Optional[float] = None
    computed_price: Optional[float] = None
    is_active: bool
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None

    class Config:
        orm_mode = True


class OtherMaterialOut(OtherMaterialBase):
    id: UUID
    created_at: Optional[datetime]
    updated_at: Optional[datetime]
    is_active: bool  # ✅ eklendi
    variants: List[OtherMaterialVariantOut] = Field(default_factory=list)

    class Config:
        orm_mode = True


class OtherMaterialPageOut(BaseModel):
    items: List[OtherMaterialOut]
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool

# ------- Remote (Kumanda)

class RemoteBase(BaseModel):
    kumanda_isim: str = Field(..., min_length=1)
    price: float
    kapasite: int

class RemoteCreate(RemoteBase):
    pass

class RemoteOut(RemoteBase):
    id: UUID
    created_at: Optional[datetime]
    updated_at: Optional[datetime]
    is_active: bool  # ✅ eklendi

    class Config:
        orm_mode = True

class RemotePageOut(BaseModel):
    items: List[RemoteOut]
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool


class CatalogSystemVariantOut(BaseModel):
    id: UUID
    name: str
    photo_url: Optional[str] = None


class CatalogSystemOut(BaseModel):
    id: UUID
    name: str
    description: Optional[str] = None
    photo_url: Optional[str] = None
    variants: List[CatalogSystemVariantOut] = Field(default_factory=list)


class CatalogSystemListOut(BaseModel):
    items: List[CatalogSystemOut]
    total: int
    page: int
    page_size: int


class CatalogProductVariantOut(BaseModel):
    id: UUID
    label: str
    price: Decimal
    attributes: dict = Field(default_factory=dict)
    in_stock: Optional[bool] = None


class CatalogProductOut(BaseModel):
    id: UUID
    display_name: str
    description: Optional[str] = None
    photo_url: Optional[str] = None
    source_type: str
    source_id: UUID
    source_variant_id: Optional[UUID] = None
    resolved_price: Decimal
    display_unit: str
    in_stock: Optional[bool] = None
    variants: List[CatalogProductVariantOut] = Field(default_factory=list)


class CatalogProductListOut(BaseModel):
    items: List[CatalogProductOut]
    total: int
    page: int
    page_size: int


class DealerCatalogProductOut(BaseModel):
    id: UUID
    display_name: str
    description: Optional[str] = None
    photo_url: Optional[str] = None
    source_type: str
    source_id: UUID
    source_variant_id: Optional[UUID] = None
    resolved_price: Decimal
    in_stock: Optional[bool] = None
    behavior: ProductBehavior
    variant_options: List[DealerProductVariantOptionOut] = Field(default_factory=list)
    display_unit: str
    form_defaults: dict[str, Any] = Field(default_factory=dict)

    class Config:
        extra = "forbid"


class DealerCatalogProductListOut(BaseModel):
    items: List[DealerCatalogProductOut]
    total: int
    page: int
    page_size: int

    class Config:
        extra = "forbid"


class CatalogCombinedOut(BaseModel):
    systems: List[CatalogSystemOut] = Field(default_factory=list)
    products: List[CatalogProductOut] = Field(default_factory=list)
    total_systems: int = 0
    total_products: int = 0


class DealerCatalogCombinedOut(BaseModel):
    systems: List[CatalogSystemOut] = Field(default_factory=list)
    products: List[DealerCatalogProductOut] = Field(default_factory=list)
    total_systems: int = 0
    total_products: int = 0

    class Config:
        extra = "forbid"
