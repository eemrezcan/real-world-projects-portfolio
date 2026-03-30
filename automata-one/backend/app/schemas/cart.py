#app/schemas/cart.py

from pydantic import BaseModel, Field, root_validator, validator
from uuid import UUID
from typing import Any, Dict, List, Optional, Literal
from datetime import date, datetime
from decimal import Decimal

from app.schemas.customer import CustomerOut
from app.schemas.catalog import (
    OtherMaterialOptimizasyonTuru,
    OtherMaterialSatisTuru,
    RemoteOut,
)  # 🆕 kumanda detayını göstermek için
from app.schemas.pdf import PdfContentSummaryOut
from app.schemas.cart_product import DealerCartProductOut, CartProductOut
from app.schemas.datetime_utils import parse_optional_frontend_datetime
from app.schemas.inventory import ProfileDeductionIn, MovementType


PROJECT_DRAFT_PRICING_NOTE = "Taslak fiyatidir. Kesin fiyat siparis onayinda olusturulur."
InclusionPreset = Literal["full", "profiles_only", "without_glass", "custom"]


def _default_inclusion_categories() -> dict[str, bool]:
    return {
        "profiles": True,
        "glass": True,
        "materials": True,
        "remotes": True,
    }


def _preset_inclusion_categories(preset: str) -> dict[str, bool]:
    presets = {
        "full": _default_inclusion_categories(),
        "profiles_only": {
            "profiles": True,
            "glass": False,
            "materials": False,
            "remotes": False,
        },
        "without_glass": {
            "profiles": True,
            "glass": False,
            "materials": True,
            "remotes": True,
        },
    }
    return dict(presets.get(str(preset or "full"), _default_inclusion_categories()))

# --- Ortak PDF bayrakları şeması ---
class PdfFlags(BaseModel):
    camCiktisi: bool = True
    profilAksesuarCiktisi: bool = True
    boyaCiktisi: bool = True
    siparisCiktisi: bool = True
    optimizasyonDetayliCiktisi: bool = True
    optimizasyonDetaysizCiktisi: bool = True


class InclusionCategories(BaseModel):
    profiles: bool = True
    glass: bool = True
    materials: bool = True
    remotes: bool = True

    class Config:
        extra = "forbid"


class InclusionConfig(BaseModel):
    categories: InclusionCategories = Field(default_factory=InclusionCategories)
    excluded_items: List[UUID] = Field(default_factory=list)
    preset: InclusionPreset = "full"

    @root_validator(pre=True)
    def normalize_preset_and_categories(cls, values):
        data = dict(values or {})
        preset = data.get("preset") or "full"
        raw_categories = data.get("categories")
        data["categories"] = raw_categories or _preset_inclusion_categories(preset)
        data["preset"] = preset
        data["excluded_items"] = data.get("excluded_items") or []
        return data

    @root_validator
    def canonicalize(cls, values):
        categories = values.get("categories")
        preset = values.get("preset") or "full"
        excluded_items = values.get("excluded_items") or []
        if categories is None:
            categories = InclusionCategories(**_preset_inclusion_categories(preset))
        category_dict = categories.dict()

        if excluded_items:
            preset = "custom"
        elif preset != "custom":
            if category_dict != _preset_inclusion_categories(preset):
                preset = "custom"
        else:
            for preset_name in ("full", "profiles_only", "without_glass"):
                if category_dict == _preset_inclusion_categories(preset_name):
                    preset = preset_name
                    break

        deduped: list[UUID] = []
        seen: set[UUID] = set()
        for item in values.get("excluded_items") or []:
            if item in seen:
                continue
            seen.add(item)
            deduped.append(item)

        values["categories"] = InclusionCategories(**category_dict)
        values["preset"] = preset
        values["excluded_items"] = deduped
        return values

    class Config:
        extra = "forbid"


class DealerInclusionConfigIn(BaseModel):
    categories: InclusionCategories = Field(default_factory=InclusionCategories)
    excluded_items: List[str] = Field(default_factory=list)
    preset: InclusionPreset = "full"

    @root_validator(pre=True)
    def normalize_preset_and_categories(cls, values):
        data = dict(values or {})
        preset = data.get("preset") or "full"
        raw_categories = data.get("categories")
        data["categories"] = raw_categories or _preset_inclusion_categories(preset)
        data["preset"] = preset
        data["excluded_items"] = data.get("excluded_items") or []
        return data

    @root_validator
    def canonicalize(cls, values):
        categories = values.get("categories")
        preset = values.get("preset") or "full"
        excluded_items = values.get("excluded_items") or []
        if categories is None:
            categories = InclusionCategories(**_preset_inclusion_categories(preset))
        category_dict = categories.dict()

        if excluded_items:
            preset = "custom"
        elif preset != "custom":
            if category_dict != _preset_inclusion_categories(preset):
                preset = "custom"
        else:
            for preset_name in ("full", "profiles_only", "without_glass"):
                if category_dict == _preset_inclusion_categories(preset_name):
                    preset = preset_name
                    break

        deduped: list[str] = []
        seen: set[str] = set()
        for item in values.get("excluded_items") or []:
            cleaned = str(item or "").strip()
            if not cleaned or cleaned in seen:
                continue
            seen.add(cleaned)
            deduped.append(cleaned)

        values["categories"] = InclusionCategories(**category_dict)
        values["preset"] = preset
        values["excluded_items"] = deduped
        return values

    class Config:
        extra = "forbid"


class DealerInclusionConfigOut(DealerInclusionConfigIn):
    class Config:
        extra = "forbid"

# ----------------------------------------
# Sub-models for cart system contents
# ----------------------------------------
class ProfileInCart(BaseModel):
    id: Optional[UUID] = None
    template_id: Optional[UUID] = None
    profile_id: UUID
    cut_length_mm: float
    cut_count: int
    total_weight_kg: Optional[float] = None
    order_index: Optional[int] = None
    # NEW
    is_painted: bool = False
    profile_color_id: Optional[UUID] = None
    profile_color_text: Optional[str] = None
    genel_fiyat: Optional[bool] = Field(None, description="DEPRECATED: Faz 2 geçiş alanı.")
    press_fiyat: Optional[float] = Field(None, description="DEPRECATED: Faz 2 geçiş alanı.")
    boyali_fiyat: Optional[float] = Field(None, description="DEPRECATED: Faz 2 geçiş alanı.")
    stok_guncel: Optional[bool] = None
    is_cart_active: Optional[bool] = None
    pdf: Optional[PdfFlags] = None


class GlassInCart(BaseModel):
    id: Optional[UUID] = None
    template_id: Optional[UUID] = None
    glass_type_id: UUID
    width_mm: float
    height_mm: float
    count: int
    area_m2: float
    unit_price: Optional[float] = None
    order_index: Optional[int] = None
    is_cart_active: Optional[bool] = None
    stok_guncel: Optional[bool] = None

    # 🔁 Çift cam rengi (her biri opsiyonel)
    glass_color_id_1: Optional[UUID] = None
    glass_color_1:    Optional[str]  = None  # serbest metin

    glass_color_id_2: Optional[UUID] = None
    glass_color_2:    Optional[str]  = None  # serbest metin

    pdf: Optional[PdfFlags] = None


class MaterialInCart(BaseModel):
    id: Optional[UUID] = None
    template_id: Optional[UUID] = None
    material_id: UUID
    count: int
    cut_length_mm: Optional[float] = None
    # ✅ YENİ ALANLAR:
    type: Optional[str] = None           # DB: String(50), nullable=True
    piece_length_mm: Optional[int] = None
    variant_key: Optional[str] = None
    optimization_result: Optional[Dict[str, Any]] = None
    unit_price: Optional[float] = None   # 💲 proje sistemindeki malzeme birim fiyat snapshot
    order_index: Optional[int] = None
    is_cart_active: Optional[bool] = None
    stok_guncel: Optional[bool] = None
    pdf: Optional[PdfFlags] = None

# 🆕 Kumanda (Remote) — System içinde
class RemoteInCart(BaseModel):
    id: Optional[UUID] = None
    template_id: Optional[UUID] = None
    remote_id: UUID
    count: int
    order_index: Optional[int] = None
    unit_price: Optional[float] = None  # proje anındaki birim fiyat snapshotu (opsiyonel)
    is_cart_active: Optional[bool] = None
    stok_guncel: Optional[bool] = None
    pdf: Optional[PdfFlags] = None

class CartPricesUpdate(BaseModel):
    use_cart_override: Optional[bool] = None
    press_price: Optional[float] = Field(None, ge=0)
    painted_price: Optional[float] = Field(None, ge=0)
# ----------------------------------------
# SystemRequirement and ExtraRequirement
# ----------------------------------------
class SystemRequirement(BaseModel):
    system_variant_id: UUID
    width_mm: float
    height_mm: float
    quantity: int
    variable_values: Optional[Dict[str, float]] = None
    inclusion_config: Optional[InclusionConfig] = None
    profiles: List[ProfileInCart] = Field(default_factory=list)
    glasses: List[GlassInCart] = Field(default_factory=list)
    materials: List[MaterialInCart] = Field(default_factory=list)
    remotes: List[RemoteInCart] = Field(default_factory=list)  # 🆕


class DealerSystemRequirementIn(BaseModel):
    system_variant_id: UUID
    width_mm: float
    height_mm: float
    quantity: int
    variable_values: Optional[Dict[str, float]] = None
    inclusion_config: Optional[DealerInclusionConfigIn] = None

    class Config:
        extra = "forbid"


class CartRowMutationWriteModel(BaseModel):
    row_id: str = Field(..., min_length=1)
    quantity: Optional[float] = Field(None, gt=0)
    variable_values: Optional[Dict[str, float]] = None
    inclusion_config: Optional[InclusionConfig] = None
    lineage_node_id: Optional[str] = None

    @root_validator
    def validate_mutation_fields(cls, values):
        mutable_fields = ("quantity", "variable_values", "inclusion_config", "lineage_node_id")
        if not any(values.get(field) is not None for field in mutable_fields):
            raise ValueError("At least one mutable cart field must be provided")
        return values

    class Config:
        extra = "forbid"


class DealerCartRowMutationWriteModel(BaseModel):
    row_id: str = Field(..., min_length=1)
    quantity: Optional[float] = Field(None, gt=0)
    variable_values: Optional[Dict[str, float]] = None
    inclusion_config: Optional[DealerInclusionConfigIn] = None
    lineage_node_id: Optional[str] = None

    @root_validator
    def validate_mutation_fields(cls, values):
        mutable_fields = ("quantity", "variable_values", "inclusion_config", "lineage_node_id")
        if not any(values.get(field) is not None for field in mutable_fields):
            raise ValueError("At least one mutable cart field must be provided")
        return values

    class Config:
        extra = "forbid"


class ExtraRequirement(BaseModel):
    material_id: UUID
    count: int
    variant_key: Optional[str] = None
    cut_length_mm: Optional[float] = None
    unit_price: Optional[float] = None   # 💲 proje geneli ekstra malzeme birim fiyat snapshot
    pdf: Optional[PdfFlags] = None

class ExtraProfileIn(BaseModel):
    profile_id: UUID
    cut_length_mm: float
    cut_count: int
    # NEW
    is_painted: Optional[bool] = False
    profile_color_id: Optional[UUID] = None
    profile_color_text: Optional[str] = None
    unit_price: Optional[float] = None
    pdf: Optional[PdfFlags] = None


class ExtraGlassIn(BaseModel):
    glass_type_id: UUID
    width_mm: float
    height_mm: float
    count: int
    unit_price: Optional[float] = None

    # 🔁 Çift cam rengi
    glass_color_id_1: Optional[UUID] = None
    glass_color_1:    Optional[str]  = None  # serbest metin

    glass_color_id_2: Optional[UUID] = None
    glass_color_2:    Optional[str]  = None  # serbest metin

    pdf: Optional[PdfFlags] = None


# 🆕 Proje geneli ekstra kumanda
class ExtraRemoteIn(BaseModel):
    remote_id: UUID
    count: int
    unit_price: Optional[float] = None
    pdf: Optional[PdfFlags] = None

# ----------------------------------------
# Main CartSystemsUpdate schema
# (önceki tek endpoint yapısı)
# ----------------------------------------
class CartSystemsUpdate(BaseModel):
    systems: List[SystemRequirement]
    extra_requirements: List[ExtraRequirement] = Field(default_factory=list)

    class Config:
        orm_mode = True

# ----------------------------------------
# Bölünmüş payload şemaları
# (yeni endpoint yapıları için)
# ----------------------------------------
class CartSystemRequirementIn(BaseModel):
    systems: List[SystemRequirement]


class DealerCartSystemRequirementIn(BaseModel):
    systems: List[DealerSystemRequirementIn]

    class Config:
        extra = "forbid"

# ----------------------------------------
# Cart Creation and Output
# ----------------------------------------
class CartMeta(BaseModel):
    customer_id: Optional[UUID] = None  # ✅ yeni proje oluştururken zorunlu değil
    folder_id: Optional[UUID] = None
    cart_name: str
    created_by: UUID

class CartCreate(BaseModel):
    """Payload for creating a new Cart (meta only)"""
    cart_name: str
    folder_id: Optional[UUID] = None
    # 🆕 NEW (opsiyonel, üst bilgi fiyat alanları)
    press_price: Optional[float] = None
    painted_price: Optional[float] = None

    # 🆕 NEW (frontend POST’ta gönderecek)
    is_teklif: Optional[bool] = True

    # 🔸 NOT: paint/glass/production status alanları backend’de default "durum belirtilmedi" olacak.

class CartUpdate(BaseModel):
    """Projeyi güncellemek için opsiyonel alanlar."""
    # ✅ Artık serbest metin proje kodu (prefix dahil) gönderilecek
    cart_code: Optional[str] = Field(
        None,
        min_length=1,
        max_length=50,
        description="Kullanıcının serbestçe verdiği tam proje kodu (prefix dahil)."
    )

    customer_id: Optional[UUID]
    folder_id: Optional[UUID]
    cart_name: Optional[str]
    profile_color_id: Optional[UUID] = Field(None, description="Yeni profil rengi ID")
    glass_color_id: Optional[UUID] = Field(None, description="Yeni cam rengi ID")
    created_at: Optional[datetime] = None
    press_price: Optional[float] = None
    painted_price: Optional[float] = None

    # PUT ile değişecek alanlar
    is_teklif: Optional[bool] = None
    paint_status: Optional[str] = None
    glass_status: Optional[str] = None
    production_status: Optional[str] = None
    priority: Optional[Literal["normal", "urgent", "critical"]] = None
    due_date: Optional[datetime] = None
    profile: Optional["ProfileStockReconcileBlockIn"] = None
    other_material: Optional["OtherMaterialStockReconcileBlockIn"] = None
    profile_deductions: Optional[List["ProfileStockReconcileDeductionIn"]] = None
    other_material_deductions: Optional[List["OtherMaterialStockReconcileDeductionIn"]] = None
    # NOT: approval_date’i burada expose etmiyoruz (backend set edecek)

    @root_validator(pre=True)
    def adapt_update_deduction_payload(cls, values):
        data = dict(values or {})
        if data.get("profile") is None and data.get("profile_deductions") is not None:
            data["profile"] = {"deductions": data.get("profile_deductions") or []}
        if data.get("other_material") is None and data.get("other_material_deductions") is not None:
            block = {
                "deductions": data.get("other_material_deductions") or [],
            }
            legacy_engine_key = data.get("engine_key") or data.get("engine_used")
            if legacy_engine_key not in (None, ""):
                block["engine_key"] = legacy_engine_key
            data["other_material"] = block
        return data

    def has_profile_deduction_input(self) -> bool:
        return self.profile is not None

    def has_other_material_deduction_input(self) -> bool:
        return self.other_material is not None

    def to_profile_deductions(self) -> Optional[List[ProfileDeductionIn]]:
        if self.profile is None:
            return None
        return [row.to_profile_deduction() for row in self.profile.deductions]

    def to_other_material_deductions(self) -> Optional[List["OptimizationDeductionIn"]]:
        if self.other_material is None:
            return None
        return [row.to_optimization_deduction() for row in self.other_material.deductions]

    @validator("due_date", pre=True)
    def parse_due_date(cls, value):
        return parse_optional_frontend_datetime(
            value,
            field_name="due_date",
            end_of_day_for_date_only=True,
        )

    class Config:
        orm_mode = True
        extra = "forbid"
        schema_extra = {
            "example": {
                "is_teklif": False,
                "profile_deductions": [
                    {
                        "item_type": "profile",
                        "item_id": "d1fef52a-6e9b-4de4-b712-b129bd8d2a3d",
                        "variant_key": "6000",
                        "qty": 2,
                        "uom": "ADET",
                    }
                ],
                "other_material": {
                    "engine_key": "bfd_material",
                    "deductions": [
                        {
                            "item_type": "other_material",
                            "item_id": "fa460595-7882-4576-baca-cc2212bc89f1",
                            "variant_key": "6000",
                            "qty": 334,
                            "uom": "ADET",
                        }
                    ],
                },
            }
        }


class CartCodeNumberUpdate(BaseModel):
    number: int = Field(..., ge=0, description="Proje kodunun SAYI kısmı (sadece rakam).")


class CartOut(CartMeta):
    id: UUID
    cart_code: str = Field(
        ..., description="Otomatik üretilen proje kodu, format: {PREFIX}{SEPARATOR}{sayi}"
    )
    created_at: datetime
    updated_at: Optional[datetime] = None
    press_price: Optional[float] = None
    painted_price: Optional[float] = None
    use_cart_override: bool = False
    price_stale: bool = False
    price_last_synced_at: Optional[datetime] = None
    customer_name: Optional[str] = None  # ✅ customer_id olmayabilir
    company_name: Optional[str] = None   # ✅ müşteri firma ismi de opsiyonel
    folder_name: Optional[str] = None
    is_teklif: bool = False
    paint_status: str = "durum belirtilmedi"
    glass_status: str = "durum belirtilmedi"
    production_status: str = "durum belirtilmedi"
    approval_date: Optional[datetime] = None
    is_draft_pricing: bool = False
    pricing_note: Optional[str] = None
    pricing_snapshot_created_at: Optional[datetime] = None
    pricing_is_stale: bool = False
    pricing_stale_since: Optional[datetime] = None

    @root_validator(pre=True)
    def attach_pricing_flags(cls, values):
        data = dict(values or {})
        if "is_teklif" not in data and "cart_status" in data:
            data["is_teklif"] = str(data.get("cart_status") or "open") != "approved"
        is_teklif = bool(data.get("is_teklif", False))
        if is_teklif:
            data["is_draft_pricing"] = True
            data["pricing_note"] = data.get("pricing_note") or PROJECT_DRAFT_PRICING_NOTE
        else:
            data["is_draft_pricing"] = bool(data.get("is_draft_pricing", False))
            if not data["is_draft_pricing"] and "pricing_note" not in data:
                data["pricing_note"] = None
        if data.get("price_stale") and not data.get("pricing_note"):
            data["pricing_note"] = "Fiyatlar guncel degil; senkronizasyon gerekli."
        if data.get("pricing_is_stale") and not data.get("pricing_note"):
            data["pricing_note"] = "Fiyat snapshot'i guncel degil; yeniden fiyatlandirma onerilir."
        return data

    class Config:
        orm_mode = True


class CartDetailOut(CartOut):
    products: List[CartProductOut] = Field(default_factory=list)
    products_total: Decimal = Decimal("0")


class DealerSystemLabelsOut(BaseModel):
    system: str
    variant: str

    class Config:
        extra = "forbid"


class DealerSystemCompositionSummaryOut(BaseModel):
    profiles_total: int = 0
    profiles_active: int = 0
    glasses_total: int = 0
    glasses_active: int = 0
    materials_total: int = 0
    materials_active: int = 0
    remotes_total: int = 0
    remotes_active: int = 0

    class Config:
        extra = "forbid"


class DealerSystemPriceSummaryOut(BaseModel):
    currency: str = "TRY"
    line_total: Decimal = Decimal("0")

    class Config:
        extra = "forbid"


class DealerSystemReadinessFlagsOut(BaseModel):
    stock_is_fresh: bool = False
    price_is_stale: bool = False
    pricing_is_stale: bool = False

    class Config:
        extra = "forbid"


class DealerInclusionSelectableItemOut(BaseModel):
    label: str
    total_count: int = 0
    included_count: int = 0
    selection_tokens: List[str] = Field(default_factory=list)
    excluded_tokens: List[str] = Field(default_factory=list)

    class Config:
        extra = "forbid"


class DealerSystemInclusionSelectableItemsOut(BaseModel):
    profiles: List[DealerInclusionSelectableItemOut] = Field(default_factory=list)
    glass: List[DealerInclusionSelectableItemOut] = Field(default_factory=list)
    materials: List[DealerInclusionSelectableItemOut] = Field(default_factory=list)
    remotes: List[DealerInclusionSelectableItemOut] = Field(default_factory=list)

    class Config:
        extra = "forbid"


class DealerSystemInclusionOptionsOut(BaseModel):
    available_presets: List[InclusionPreset] = Field(
        default_factory=lambda: ["full", "profiles_only", "without_glass", "custom"]
    )
    categories: InclusionCategories = Field(default_factory=InclusionCategories)
    selectable_items: DealerSystemInclusionSelectableItemsOut = Field(
        default_factory=DealerSystemInclusionSelectableItemsOut
    )

    class Config:
        extra = "forbid"


class DealerSystemSummaryOut(BaseModel):
    cart_system_id: UUID
    system_variant_id: UUID
    labels: DealerSystemLabelsOut
    width_mm: float
    height_mm: float
    quantity: int
    variable_values: Dict[str, float] = Field(default_factory=dict)
    inclusion_config: Optional[DealerInclusionConfigOut] = None
    inclusion_options: DealerSystemInclusionOptionsOut = Field(
        default_factory=DealerSystemInclusionOptionsOut
    )
    composition_summary: DealerSystemCompositionSummaryOut
    price_summary: DealerSystemPriceSummaryOut
    readiness_flags: DealerSystemReadinessFlagsOut

    class Config:
        extra = "forbid"


class DealerCartDetailOut(CartOut):
    systems: List[DealerSystemSummaryOut] = Field(default_factory=list)
    products: List[DealerCartProductOut] = Field(default_factory=list)
    products_total: Decimal = Decimal("0")

    class Config:
        extra = "forbid"


class DealerOrderCartDetailOut(CartDetailOut):
    customer: Optional[CustomerOut] = None
    profile_color: Optional["ColorOut"] = None
    glass_color: Optional["ColorOut"] = None
    systems: List["SystemInCartOut"] = Field(default_factory=list)
    extra_requirements: List["ExtraMaterialDetailed"] = Field(default_factory=list)
    extra_profiles: List["ExtraProfileDetailed"] = Field(default_factory=list)
    extra_glasses: List["ExtraGlassDetailed"] = Field(default_factory=list)
    extra_remotes: List["ExtraRemoteDetailed"] = Field(default_factory=list)
    stok_guncel: bool = False
    stok_son_guncelleme_tarihi: Optional[datetime] = None




class CartPageOut(BaseModel):
    items: List[CartOut]
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool
    
class CartListParams(BaseModel):
    """
    GET /api/projects/ listeleme filtresi için query param şeması.
    Tüm alanlar opsiyoneldir; verileni uygularız.
    """
    paint_status: Optional[str] = Field(
        None, description='Proje boya durumu (exact match).'
    )
    glass_status: Optional[str] = Field(
        None, description='Proje cam durumu (exact match).'
    )
    production_status: Optional[str] = Field(
        None, description='Proje üretim durumu (exact match).'
    )
    customer_id: Optional[UUID] = Field(
        None, description='Belirli bir müşteriye ait projeler.'
    )
    proje_sorted: Optional[bool] = Field(
    None,
    description="True: projeler 'olduğu gibi' sıralanır; False: mevcut mantıktaki ters sıralama; None: backend varsayılanı"
    )
    teklifler_sorted: Optional[bool] = Field(
        None,
        description="True: teklifler 'olduğu gibi' sıralanır; False: mevcut mantıktaki ters sıralama; None: backend varsayılanı"
    )

    # Opsiyonel: sayfalama; mevcut CartPageOut ile uyumlu
    page: int = Field(1, ge=1, description="Sayfa numarası")
    limit: int = Field(20, ge=1, le=200, description="Sayfa başına kayıt")

    class Config:
        orm_mode = True

# ----------------------------------------
# Detailed Response Models for GET /requirements-detailed
# ----------------------------------------
class ProfileOut(BaseModel):
    id: UUID
    profil_kodu: str
    profil_isim: str
    profil_kesit_fotograf: Optional[str]
    birim_agirlik: float
    press_price: Optional[float] = None
    painted_price: Optional[float] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        orm_mode = True

class GlassTypeOut(BaseModel):
    id: UUID
    cam_isim: str
    thickness_mm: float
    created_at: datetime
    updated_at: datetime

    class Config:
        orm_mode = True

class OtherMaterialOut(BaseModel):
    id: UUID
    diger_malzeme_isim: str
    birim: str
    birim_agirlik: float
    varyantli: bool
    satis_turu: OtherMaterialSatisTuru
    optimizasyon_turu: Optional[OtherMaterialOptimizasyonTuru] = None
    unit_price: Optional[float] = None   # katalogdaki (default) birim fiyat
    created_at: datetime
    updated_at: datetime

    class Config:
        orm_mode = True

# ----------------------------------------
# Detailed “extra” modeller
# ----------------------------------------
class ExtraProfileDetailed(BaseModel):
    id: UUID                              # 🆕 id eklendi
    profile_id: UUID
    cut_length_mm: float
    cut_count: int
    is_painted: bool
    profile_color_id: Optional[UUID] = None
    profile_color_text: Optional[str] = None
    profile_color_obj: Optional['ColorOut'] = None
    unit_price: Optional[float] = None
    stok_guncel: Optional[bool] = None
    profile: ProfileOut
    pdf: PdfFlags

    class Config:
        orm_mode = True


class ExtraGlassDetailed(BaseModel):
    id: UUID                              # 🆕 id eklendi
    project_extra_glass_id: UUID  # alias
    glass_type_id: UUID
    width_mm: float
    height_mm: float
    count: int
    unit_price: Optional[float] = None
    glass_type: GlassTypeOut

    # 🔁 Çift cam rengi
    glass_color_id_1: Optional[UUID] = None
    glass_color_1:    Optional[str]  = None
    glass_color_obj_1: Optional['ColorOut'] = None

    glass_color_id_2: Optional[UUID] = None
    glass_color_2:    Optional[str]  = None
    glass_color_obj_2: Optional['ColorOut'] = None

    # 🔎 GlassType üzerinden gelen read-only belirteçler
    belirtec_1_value: Optional[int] = None
    belirtec_2_value: Optional[int] = None

    stok_guncel: Optional[bool] = None
    pdf: PdfFlags

    class Config:
        orm_mode = True



class ExtraMaterialDetailed(BaseModel):    # 🆕 yeni
    id: UUID
    material_id: UUID
    count: int
    variant_key: Optional[str] = None
    cut_length_mm: Optional[float] = None
    unit_price: Optional[float] = None
    stok_guncel: Optional[bool] = None
    material: OtherMaterialOut
    pdf: PdfFlags

    class Config:
        orm_mode = True


# 🆕 Extra Remote (detay)
class ExtraRemoteDetailed(BaseModel):
    id: UUID                              # 🆕 id eklendi
    remote_id: UUID
    count: int
    unit_price: Optional[float] = None
    stok_guncel: Optional[bool] = None
    remote: RemoteOut
    pdf: PdfFlags

    class Config:
        orm_mode = True


#-------------------------------------------
class SystemBasicOut(BaseModel):
    id: UUID
    name: str
    description: Optional[str]
    photo_url: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        orm_mode = True

class ProfileInCartOut(ProfileInCart):
    profile: ProfileOut
    variant_allowed_lengths_mm: List[int] = Field(default_factory=list)
    project_allowed_lengths_mm: Optional[List[int]] = None
    effective_allowed_lengths_mm: List[int] = Field(default_factory=list)
    profile_color_obj: Optional['ColorOut'] = None
    pdf: PdfFlags


    class Config:
        orm_mode = True

class GlassInCartOut(GlassInCart):
    # ✅ CartSystemGlass satırının id’si
    id: UUID
    glass_type: GlassTypeOut

    # 🔁 Renklere karşılık obje döndür (varsa)
    glass_color_obj_1: Optional['ColorOut'] = None
    glass_color_obj_2: Optional['ColorOut'] = None

    # 🔎 GlassType üzerinden gelen read-only belirteçler
    belirtec_1_value: Optional[int] = None
    belirtec_2_value: Optional[int] = None

    class Config:
        orm_mode = True





class MaterialInCartOut(MaterialInCart):
    material: OtherMaterialOut
    pdf: PdfFlags

    class Config:
        orm_mode = True

# 🆕 Remote in System (detaylı)
class RemoteInCartOut(RemoteInCart):
    remote: RemoteOut
    pdf: PdfFlags

    class Config:
        orm_mode = True

class SystemInCartOut(BaseModel):
    cart_system_id: UUID
    system_variant_id: UUID
    name: str
    system: SystemBasicOut
    width_mm: float
    height_mm: float
    quantity: int
    variable_values: Dict[str, float]
    inclusion_config: Optional[InclusionConfig] = None
    profiles: List[ProfileInCartOut]
    glasses: List[GlassInCartOut]
    materials: List[MaterialInCartOut]
    remotes: List[RemoteInCartOut]  # 🆕
    stok_guncel: Optional[bool] = None

    class Config:
        orm_mode = True

class SystemMaterialVariantOptionOut(BaseModel):
    variant_key: str
    length_mm: int
    label: Optional[str] = None
    computed_price: Optional[float] = None


class CartSystemMaterialVariantRowOut(BaseModel):
    cart_system_id: UUID
    system_variant_id: UUID
    project_system_material_id: UUID
    material_id: UUID
    count: int
    cut_length_mm: Optional[float] = None
    piece_length_mm: Optional[int] = None
    variant_key: Optional[str] = None
    varyantli: bool
    satis_turu: OtherMaterialSatisTuru
    optimizasyon_turu: Optional[OtherMaterialOptimizasyonTuru] = None
    variants: List[SystemMaterialVariantOptionOut] = Field(default_factory=list)


class ColorOut(BaseModel):
    id: UUID
    name: str
    type: str
    unit_cost: float

    class Config:
        orm_mode = True

class CartColorUpdate(BaseModel):
    profile_color_id: Optional[UUID] = None
    glass_color_id: Optional[UUID] = None


class CartRequirementActiveUpdate(BaseModel):
    item_type: Literal["system_profile", "system_glass", "system_material", "system_remote"]
    id: UUID
    is_cart_active: bool


class CartRequirementItemUpdate(BaseModel):
    item_type: Literal["system_profile", "system_glass", "system_material", "system_remote"]
    id: UUID

    # --- profile fields ---
    cut_length_mm: Optional[float] = None
    cut_count: Optional[int] = None
    total_weight_kg: Optional[float] = None
    is_painted: Optional[bool] = None
    profile_color_id: Optional[UUID] = None
    profile_color_text: Optional[str] = None
    unit_price: Optional[float] = None
    order_index: Optional[int] = None

    # --- glass fields ---
    width_mm: Optional[float] = None
    height_mm: Optional[float] = None
    count: Optional[int] = None
    glass_color_id_1: Optional[UUID] = None
    glass_color_1: Optional[str] = None
    glass_color_id_2: Optional[UUID] = None
    glass_color_2: Optional[str] = None

    # --- material fields ---
    type: Optional[str] = None
    piece_length_mm: Optional[int] = None
    variant_key: Optional[str] = None
    optimization_result: Optional[Dict[str, Any]] = None

    # --- common ---
    is_cart_active: Optional[bool] = None


class CartRequirementItemsUpdate(BaseModel):
    items: List[CartRequirementItemUpdate]


class CartSystemInclusionUpdateIn(BaseModel):
    inclusion_config: Optional[InclusionConfig] = None

    class Config:
        extra = "forbid"


class DealerCartSystemInclusionUpdateIn(BaseModel):
    inclusion_config: Optional[DealerInclusionConfigIn] = None

    class Config:
        extra = "forbid"


class CartSystemInclusionUpdateOut(BaseModel):
    status: Literal["ok"] = "ok"
    cart_system_id: UUID
    inclusion_config: Optional[InclusionConfig] = None

    class Config:
        extra = "forbid"

class CartRequirementsDetailedOut(BaseModel):
    id: UUID
    customer: Optional[CustomerOut] = None  # ✅ müşteri olmayabilir
    profile_color: Optional[ColorOut] = None
    glass_color: Optional[ColorOut] = None
    systems: List[SystemInCartOut]
    products: List[CartProductOut] = Field(default_factory=list)
    products_total: Decimal = Decimal("0")
    # ⬇️ Değişiklik: MaterialInCartOut yerine ExtraMaterialDetailed
    extra_requirements: List[ExtraMaterialDetailed] = Field(default_factory=list)
    extra_profiles: List[ExtraProfileDetailed] = Field(default_factory=list)
    extra_glasses:  List[ExtraGlassDetailed] = Field(default_factory=list)
    extra_remotes:  List[ExtraRemoteDetailed] = Field(default_factory=list)
    press_price: Optional[float] = None
    painted_price: Optional[float] = None
    use_cart_override: bool = False
    price_stale: bool = False
    price_last_synced_at: Optional[datetime] = None
    stok_guncel: bool = False
    stok_son_guncelleme_tarihi: Optional[datetime] = None

    class Config:
        orm_mode = True


class CartPriceSyncOut(BaseModel):
    cart_id: UUID
    updated_rows: int = 0
    pricing_snapshot_id: Optional[UUID] = None
    price_stale: bool = False
    price_last_synced_at: Optional[datetime] = None


class CartRequirementsDetailedPageOut(CartRequirementsDetailedOut):
    items: List[SystemInCartOut] = Field(default_factory=list)
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool


class ProfileStockReconcileDeductionIn(BaseModel):
    item_type: Literal["profile"] = "profile"
    item_id: UUID
    variant_key: str = Field(..., min_length=1, max_length=50)
    qty: int = Field(..., gt=0)
    uom: Literal["ADET"] = "ADET"

    @root_validator(pre=True)
    def adapt_legacy_profile_deduction_shape(cls, values):
        data = dict(values or {})
        if data.get("item_id") is None and data.get("profile_id") is not None:
            data["item_id"] = data["profile_id"]
        if data.get("item_type") in (None, ""):
            data["item_type"] = "profile"
        if data.get("uom") in (None, ""):
            data["uom"] = "ADET"
        return data

    def to_profile_deduction(self) -> ProfileDeductionIn:
        return ProfileDeductionIn(
            profile_id=self.item_id,
            variant_key=self.variant_key,
            qty=self.qty,
        )


class OtherMaterialStockReconcileDeductionIn(BaseModel):
    item_type: Literal["other_material"] = "other_material"
    item_id: UUID
    variant_key: Optional[str] = Field(None, max_length=50)
    qty: float = Field(..., gt=0)
    uom: Optional[str] = Field(None, min_length=1, max_length=20)

    @root_validator(pre=True)
    def adapt_reconcile_other_material_shape(cls, values):
        data = dict(values or {})
        if data.get("item_type") in (None, ""):
            data["item_type"] = "other_material"
        return data

    def to_optimization_deduction(self) -> "OptimizationDeductionIn":
        return OptimizationDeductionIn(
            item_type=self.item_type,
            item_id=self.item_id,
            variant_key=self.variant_key,
            qty=self.qty,
            uom=self.uom,
        )


class ProfileStockReconcileBlockIn(BaseModel):
    deductions: List[ProfileStockReconcileDeductionIn] = Field(default_factory=list)


class OtherMaterialStockReconcileBlockIn(BaseModel):
    engine_key: Optional[str] = Field(None, min_length=1, max_length=50)
    deductions: List[OtherMaterialStockReconcileDeductionIn] = Field(default_factory=list)

    @root_validator(pre=True)
    def adapt_engine_aliases(cls, values):
        data = dict(values or {})
        if data.get("engine_key") in (None, "") and data.get("engine_used") not in (None, ""):
            data["engine_key"] = data["engine_used"]
        return data


class CartStockReconcileIn(BaseModel):
    stock_resolution: Literal["cancel", "allow_negative"] = "cancel"
    profile: Optional[ProfileStockReconcileBlockIn] = None
    other_material: Optional[OtherMaterialStockReconcileBlockIn] = None
    profile_deductions: Optional[List[ProfileStockReconcileDeductionIn]] = None
    other_material_deductions: Optional[List[OtherMaterialStockReconcileDeductionIn]] = None

    @root_validator(pre=True)
    def adapt_legacy_reconcile_payload(cls, values):
        data = dict(values or {})
        if data.get("profile") is None and data.get("profile_deductions") is not None:
            data["profile"] = {"deductions": data.get("profile_deductions") or []}
        if data.get("other_material") is None and data.get("other_material_deductions") is not None:
            block = {
                "deductions": data.get("other_material_deductions") or [],
            }
            legacy_engine_key = data.get("engine_key") or data.get("engine_used")
            if legacy_engine_key not in (None, ""):
                block["engine_key"] = legacy_engine_key
            data["other_material"] = block
        return data

    def to_profile_deductions(self) -> Optional[List[ProfileDeductionIn]]:
        if self.profile is None:
            return None
        return [row.to_profile_deduction() for row in self.profile.deductions]

    def to_other_material_deductions(self) -> Optional[List["OptimizationDeductionIn"]]:
        if self.other_material is None:
            return None
        return [row.to_optimization_deduction() for row in self.other_material.deductions]

    class Config:
        extra = "forbid"
        schema_extra = {
            "example": {
                "stock_resolution": "cancel",
                "profile": {
                    "deductions": [
                        {
                            "item_type": "profile",
                            "item_id": "d1fef52a-6e9b-4de4-b712-b129bd8d2a3d",
                            "variant_key": "6000",
                            "qty": 2,
                            "uom": "ADET",
                        },
                        {
                            "item_type": "profile",
                            "item_id": "ead74d88-a1f2-4f92-87e9-4a6069b675bc",
                            "variant_key": "6000",
                            "qty": 4,
                            "uom": "ADET",
                        },
                    ]
                },
                "other_material": {
                    "engine_key": "bfd_material",
                    "deductions": [
                        {
                            "item_type": "other_material",
                            "item_id": "fa460595-7882-4576-baca-cc2212bc89f1",
                            "variant_key": "6000",
                            "qty": 334,
                            "uom": "ADET",
                        }
                    ],
                },
            }
        }


class CartStockReconcileOut(BaseModel):
    cart_id: UUID
    batch_id: Optional[UUID] = None
    movement_count: int = 0
    stock_last_synced_at: Optional[datetime] = None


class CartStockMovementOut(BaseModel):
    id: UUID
    inventory_item_id: UUID
    movement_type: MovementType
    reason: str
    qty_delta_base: float
    balance_before_base: float
    balance_after_base: float
    batch_id: Optional[UUID] = None
    cart_id: Optional[UUID] = None
    created_by: Optional[UUID] = None
    created_at: datetime

    class Config:
        orm_mode = True


class CartStockMovementPageOut(BaseModel):
    items: List[CartStockMovementOut]
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool


class OptimizationDeductionIn(BaseModel):
    item_type: str = Field(..., min_length=1, max_length=50)
    item_id: UUID
    variant_key: Optional[str] = Field(None, max_length=50)
    qty: float = Field(..., gt=0)
    uom: Optional[str] = Field(None, min_length=1, max_length=20)


OtherMaterialEngineKey = Literal["bfd_material", "toplam_mm_min_adet"]


class ProfileOptimizationSaveIn(BaseModel):
    deductions: List[OptimizationDeductionIn] = Field(default_factory=list)


class OtherMaterialOptimizationSaveIn(BaseModel):
    engine_key: Optional[OtherMaterialEngineKey] = None
    deductions: List[OptimizationDeductionIn] = Field(default_factory=list)


class RemotePlanItem(BaseModel):
    remote_id: UUID
    remote_name: str = Field(..., min_length=1, max_length=100)
    capacity: int = Field(..., gt=0)
    count: int = Field(..., gt=0)
    unit_price: Decimal = Field(..., ge=0)


class RemoteOptimizationSaveIn(BaseModel):
    plan: List[RemotePlanItem] = Field(..., min_items=1)
    total_system_count: int = Field(..., ge=0)
    total_remotes: int = Field(..., ge=0)
    total_price: Decimal = Field(..., ge=0)


class OptimizationSaveIn(BaseModel):
    profile: Optional[ProfileOptimizationSaveIn] = None
    other_material: Optional[OtherMaterialOptimizationSaveIn] = None
    remote: Optional[RemoteOptimizationSaveIn] = None

    @root_validator(pre=True)
    def adapt_legacy_payload(cls, values):
        data = dict(values or {})
        optimization_type = data.get("optimization_type")
        if optimization_type not in {"profile", "other_material", "remote"}:
            return data

        deductions = data.get("deductions") or []
        if optimization_type == "profile":
            return {
                "profile": {
                    "deductions": deductions,
                }
            }

        if optimization_type == "other_material":
            return {
                "other_material": {
                    "engine_key": data.get("engine_key") or data.get("engine_used"),
                    "deductions": deductions,
                }
            }

        return {
            "remote": {
                "plan": data.get("plan") or [],
                "total_system_count": data.get("total_system_count"),
                "total_remotes": data.get("total_remotes"),
                "total_price": data.get("total_price"),
            }
        }

    @root_validator
    def ensure_at_least_one_block(cls, values):
        if (
            values.get("profile") is None
            and values.get("other_material") is None
            and values.get("remote") is None
        ):
            raise ValueError("At least one optimization block must be provided")
        return values


class OptimizationDetailOut(BaseModel):
    status: Literal["current", "stale", "none"] = "none"
    engine_key: Optional[OtherMaterialEngineKey] = None
    engine_used: Optional[str] = None
    engine_snapshot: Optional[Dict[str, Any]] = None
    optimized_at: Optional[datetime] = None
    deductions: Optional[List[Dict[str, Any]]] = None
    results: Optional[Dict[str, Any]] = None
    plan: Optional[List[RemotePlanItem]] = None
    total_system_count: Optional[int] = None
    total_remotes: Optional[int] = None
    total_price: Optional[Decimal] = None


class OptimizationStatusOut(BaseModel):
    profile: Optional[OptimizationDetailOut] = None
    other_material: Optional[OptimizationDetailOut] = None
    remote: Optional[OptimizationDetailOut] = None
    overall_status: Literal["current", "stale", "none"] = "none"
    pdf_allowed: bool = False


class OptimizationStatusPatchIn(BaseModel):
    status: Literal["stale"] = "stale"


class PdfReadinessOut(BaseModel):
    can_generate: bool
    allowed: Optional[bool] = None
    reasons: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)
    content_summary: PdfContentSummaryOut = Field(default_factory=PdfContentSummaryOut)

    @root_validator(pre=True)
    def sync_allowed_alias(cls, values):
        data = dict(values or {})
        if "can_generate" not in data and "allowed" in data:
            data["can_generate"] = bool(data.get("allowed"))
        if "allowed" not in data and "can_generate" in data:
            data["allowed"] = bool(data.get("can_generate"))
        return data


class CartProfileAllowedLengthsItem(BaseModel):
    system_variant_id: UUID
    profile_id: UUID
    allowed_lengths_mm: List[int] = Field(default_factory=list)
    mode: Optional[Literal["SUBSET", "NONE"]] = None


class CartProfileAllowedLengthsOut(BaseModel):
    cart_id: UUID
    items: List[CartProfileAllowedLengthsItem] = Field(default_factory=list)


class CartProfileAllowedLengthsIn(BaseModel):
    items: List[CartProfileAllowedLengthsItem] = Field(default_factory=list)


class CartCodeUpdate(BaseModel):
    cart_code: str = Field(
        ..., 
        min_length=6, 
        max_length=50,
        description="Yeni proje kodu, örn: TALU-12345"
    )

# --- Profile color update payloads (PUT) ---

class SingleProfileColorUpdate(BaseModel):
    """
    Tek bir profil kaydının (system/extra) rengini güncellemek için.
    Alanlar opsiyonel; None verilirse o taraf temizlenir.
    """
    profile_color_id: Optional[UUID] = None
    profile_color_text: Optional[str] = None


class SystemProfileColorBulkByProfileIn(BaseModel):
    profile_id: UUID
    profile_color_id: Optional[UUID] = None
    profile_color_text: Optional[str] = None


class ExtraProfileColorItem(BaseModel):
    extra_profile_id: UUID
    profile_color_id: Optional[UUID] = None
    profile_color_text: Optional[str] = None


class ExtraProfileColorBulkUpdate(BaseModel):
    items: List[ExtraProfileColorItem]

# --- Glass color update payloads (PUT) ---

class SingleGlassColorUpdate(BaseModel):
    """
    Tek bir cam kaydının (system/extra) çift renklerini güncellemek için.
    Her iki alan da opsiyonel; None verilirse o taraf temizlenir.
    """
    glass_color_id_1: Optional[UUID] = None
    glass_color_1:    Optional[str]  = None

    glass_color_id_2: Optional[UUID] = None
    glass_color_2:    Optional[str]  = None


class SystemGlassColorItem(BaseModel):
    """
    Toplu güncellemede tek bir system glass (CartSystemGlass) satırı.
    """
    project_system_glass_id: UUID
    glass_color_id_1: Optional[UUID] = None
    glass_color_1:    Optional[str]  = None
    glass_color_id_2: Optional[UUID] = None
    glass_color_2:    Optional[str]  = None


class SystemGlassColorBulkUpdate(BaseModel):
    """
    System camları için toplu renk güncelleme.
    """
    items: List[SystemGlassColorItem]


class ExtraGlassColorItem(BaseModel):
    """
    Toplu guncellemede tek bir legacy extra glass satiri.
    """
    extra_glass_id: UUID
    glass_color_id_1: Optional[UUID] = None
    glass_color_1:    Optional[str]  = None
    glass_color_id_2: Optional[UUID] = None
    glass_color_2:    Optional[str]  = None


class ExtraGlassColorBulkUpdate(BaseModel):
    """
    Extra camlar için toplu renk güncelleme.
    """
    items: List[ExtraGlassColorItem]



class SystemGlassBulkByTypeIn(BaseModel):
    system_variant_id: UUID
    glass_type_id: UUID
    # ⬇️ İKİ RENK — alan GÖNDERİLİRSE işlem yap, gönderilmezse DOKUNMA
    glass_color_id_1: Optional[UUID] = None
    glass_color_id_2: Optional[UUID] = None


# ... mevcut import ve içerikler ...

# 🔹 PROJE GENELİ: tüm camları aynı renge çek
class CartGlassColorAllIn(BaseModel):
    glass_color_id_1: Optional[UUID] = None
    glass_color_id_2: Optional[UUID] = None

# 🔹 PROJE GENELİ: belirli cam tipine göre tüm camların rengini çek
class CartGlassColorByTypeIn(BaseModel):
    glass_type_id: UUID
    glass_color_id_1: Optional[UUID] = None
    glass_color_id_2: Optional[UUID] = None

# --- Pydantic forward refs fix ---
# --- Pydantic forward refs fix ---
try:
    CartUpdate.update_forward_refs(
        ProfileStockReconcileBlockIn=ProfileStockReconcileBlockIn,
        OtherMaterialStockReconcileBlockIn=OtherMaterialStockReconcileBlockIn,
        ProfileStockReconcileDeductionIn=ProfileStockReconcileDeductionIn,
        OtherMaterialStockReconcileDeductionIn=OtherMaterialStockReconcileDeductionIn,
        OptimizationDeductionIn=OptimizationDeductionIn,
    )
    ProfileInCartOut.update_forward_refs(ColorOut=ColorOut)
    GlassInCartOut.update_forward_refs(ColorOut=ColorOut)
    ExtraGlassDetailed.update_forward_refs(ColorOut=ColorOut)
    ExtraProfileDetailed.update_forward_refs(ColorOut=ColorOut)
    DealerOrderCartDetailOut.update_forward_refs(
        ColorOut=ColorOut,
        SystemInCartOut=SystemInCartOut,
        ExtraMaterialDetailed=ExtraMaterialDetailed,
        ExtraProfileDetailed=ExtraProfileDetailed,
        ExtraGlassDetailed=ExtraGlassDetailed,
        ExtraRemoteDetailed=ExtraRemoteDetailed,
    )
except NameError:
    pass


# --- Canonical cart API input/output contracts (v2) ---
class CartCreateIn(BaseModel):
    cart_name: str
    customer_id: Optional[UUID] = None
    folder_id: Optional[UUID] = None


class CartUpdateIn(BaseModel):
    cart_name: Optional[str] = None
    customer_id: Optional[UUID] = None
    folder_id: Optional[UUID] = None
    cart_status: Optional[Literal["open", "approved", "cancelled"]] = None


class CartApproveOut(BaseModel):
    order_id: UUID
    order_code: str
    cart_id: UUID
    approved_at: Optional[datetime] = None


class CartSystemProfileRowOut(BaseModel):
    id: UUID
    cart_system_id: UUID
    profile_id: UUID
    cut_length_mm: float
    cut_count: int
    total_weight_kg: Optional[float] = None


class CartSystemGlassRowOut(BaseModel):
    id: UUID
    cart_system_id: UUID
    glass_type_id: UUID
    width_mm: float
    height_mm: float
    count: int
    area_m2: Optional[float] = None


class CartSystemMaterialRowOut(BaseModel):
    id: UUID
    cart_system_id: UUID
    material_id: UUID
    variant_key: Optional[str] = None
    cut_length_mm: Optional[float] = None
    count: int


class CartSystemRemoteRowOut(BaseModel):
    id: UUID
    cart_system_id: UUID
    remote_id: UUID
    count: int


class CartSystemRowsOut(BaseModel):
    profiles: List[CartSystemProfileRowOut] = Field(default_factory=list)
    glasses: List[CartSystemGlassRowOut] = Field(default_factory=list)
    materials: List[CartSystemMaterialRowOut] = Field(default_factory=list)
    remotes: List[CartSystemRemoteRowOut] = Field(default_factory=list)


class CartSystemProfileRowIn(BaseModel):
    profile_id: UUID
    cut_length_mm: float
    cut_count: int
    total_weight_kg: Optional[float] = None


class CartSystemGlassRowIn(BaseModel):
    glass_type_id: UUID
    width_mm: float
    height_mm: float
    count: int
    area_m2: Optional[float] = None


class CartSystemMaterialRowIn(BaseModel):
    material_id: UUID
    variant_key: Optional[str] = None
    cut_length_mm: Optional[float] = None
    count: int


class CartSystemRemoteRowIn(BaseModel):
    remote_id: UUID
    count: int


class CartSystemRowsIn(BaseModel):
    profiles: List[CartSystemProfileRowIn] = Field(default_factory=list)
    glasses: List[CartSystemGlassRowIn] = Field(default_factory=list)
    materials: List[CartSystemMaterialRowIn] = Field(default_factory=list)
    remotes: List[CartSystemRemoteRowIn] = Field(default_factory=list)


class CartSystemOut(BaseModel):
    id: UUID
    cart_id: UUID
    subchild_id: UUID
    sort_index: int = 0
    created_at: datetime
    updated_at: datetime
    rows: CartSystemRowsOut


class CartSystemCreateIn(BaseModel):
    subchild_id: UUID
    sort_index: Optional[int] = 0
    rows: CartSystemRowsIn = Field(default_factory=CartSystemRowsIn)


class CartSystemUpdateIn(BaseModel):
    sort_index: Optional[int] = None
    rows: Optional[CartSystemRowsIn] = None


class CartProductCreateIn(BaseModel):
    product_id: UUID
    product_variant_id: Optional[UUID] = None
    quantity: Decimal = Decimal("1")
    note: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None
    order_index: Optional[int] = 0


class CartProductUpdateIn(BaseModel):
    product_variant_id: Optional[UUID] = None
    quantity: Optional[Decimal] = None
    note: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None
    order_index: Optional[int] = None
    is_active: Optional[bool] = None


class CartProductOut(BaseModel):
    id: UUID
    cart_id: UUID
    product_id: UUID
    product_variant_id: Optional[UUID] = None
    quantity: Decimal
    is_active: bool = True
    order_index: int = 0
    note: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None
    created_at: datetime
    updated_at: datetime


class CartProductListOut(BaseModel):
    items: List[CartProductOut] = Field(default_factory=list)
