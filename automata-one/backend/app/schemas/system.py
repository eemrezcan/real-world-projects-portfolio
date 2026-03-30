from pydantic import BaseModel, Field, root_validator, validator
from uuid import UUID
from datetime import datetime
from typing import Any, Dict, Optional, List, Literal

from app.schemas.catalog import (
    OtherMaterialOptimizasyonTuru,
    OtherMaterialSatisTuru,
    RemoteOut,
)
from app.schemas.calc_config import VariantCalcConfig


# --- Ortak PDF bayrakları şeması ---
class PdfFlags(BaseModel):
    camCiktisi: bool = True
    profilAksesuarCiktisi: bool = True
    boyaCiktisi: bool = True
    siparisCiktisi: bool = True
    optimizasyonDetayliCiktisi: bool = True
    optimizasyonDetaysizCiktisi: bool = True


# ——————————————————————
# System CRUD Schemas
# — System entity —
class SystemBase(BaseModel):
    name: str = Field(..., min_length=1)
    description: Optional[str] = None
    photo_url: Optional[str] = None

class SystemCreate(SystemBase):
    """Fields for creating a new System"""
    is_active: Optional[bool] = True  # ✅ is_active (opsiyonel, varsayılan true)
    # ✅ Yeni: başlangıç sırası (opsiyonel)
    sort_index: Optional[int] = 0

class SystemUpdate(BaseModel):
    """Fields for updating an existing System"""
    name: Optional[str] = None
    description: Optional[str] = None
    photo_url: Optional[str] = None
    # ✅ publish/unpublish için
    is_published: Optional[bool] = None
    # ✅ aktif/pasif etiketi
    is_active: Optional[bool] = None   # ✅ is_active
    # ✅ Yeni: sıralama güncelleme (opsiyonel)
    sort_index: Optional[int] = None

class SystemOut(SystemBase):
    id: UUID
    photo_url: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    # ✅ publish durumu
    is_published: bool
    # ✅ aktif/pasif durumu
    is_active: bool  # ✅ is_active
    # ✅ Yeni: sıralama bilgisi
    sort_index: int

    class Config:
        orm_mode = True

# ——————————————————————
# SystemVariant CRUD Schemas —
class SystemVariantBase(BaseModel):
    system_id: UUID
    name: str = Field(..., min_length=1)
    photo_url: Optional[str] = None
    pdf_foto_cikti: Optional[str] = None
    calc_config: Optional[VariantCalcConfig] = None

    class Config:
        orm_mode = True

class SystemVariantCreate(SystemVariantBase):
    """Fields for creating a System Variant"""
    is_active: Optional[bool] = True  # ✅ is_active (opsiyonel, varsayılan true)
    # ✅ Yeni: başlangıç sırası (opsiyonel)
    sort_index: Optional[int] = 0
    parent_system_variant_id: Optional[UUID] = None

class SystemVariantUpdate(BaseModel):
    """Fields for updating a System Variant"""
    name: Optional[str] = None
    photo_url: Optional[str] = None
    pdf_foto_cikti: Optional[str] = None
    calc_config: Optional[VariantCalcConfig] = None
    # ✅ publish/unpublish için
    is_published: Optional[bool] = None
    # ✅ aktif/pasif etiketi
    is_active: Optional[bool] = None   # ✅ is_active
    # ✅ Yeni: sıralama güncelleme (opsiyonel)
    sort_index: Optional[int] = None
    parent_system_variant_id: Optional[UUID] = None

    class Config:
        orm_mode = True

class SystemVariantOut(SystemVariantBase):
    id: UUID
    photo_url: Optional[str] = None
    pdf_foto_cikti: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    # ✅ publish durumu
    is_published: bool
    # ✅ aktif/pasif durumu
    is_active: bool  # ✅ is_active
    # ✅ Yeni: sıralama bilgisi
    sort_index: int

    system_name: str  # ilgili System kaydının name alanı

    class Config:
        orm_mode = True


class SystemPageOut(BaseModel):
    items: List[SystemOut]
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool

class SystemVariantPageOut(BaseModel):
    items: List[SystemVariantOut]
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool


class CatalogSystemNode(BaseModel):
    system_id: UUID
    name: str = Field(..., min_length=1)
    has_children: bool


class CatalogSystemsResponse(BaseModel):
    systems: List[CatalogSystemNode] = Field(default_factory=list)
    next_cursor: Optional[str] = None

    class Config:
        extra = "forbid"


class CatalogParentRef(BaseModel):
    parent_type: Literal["system", "subchild"]
    parent_id: UUID


class CatalogSubchildNode(BaseModel):
    subchild_id: UUID
    name: str = Field(..., min_length=1)
    is_terminal: bool
    has_children: bool


class CatalogSubchildrenResponse(BaseModel):
    parent: CatalogParentRef
    subchildren: List[CatalogSubchildNode] = Field(default_factory=list)

    class Config:
        extra = "forbid"


class EffectiveLineItemDefinition(BaseModel):
    item_key: str = Field(..., min_length=1)
    label: str = Field(..., min_length=1)
    unit: str = Field(..., min_length=1)
    formula_expression: str = Field(..., min_length=1)
    input_schema: Dict[str, object] = Field(default_factory=dict)

    class Config:
        extra = "forbid"


class EffectiveFormulaDefinition(BaseModel):
    formula_key: str = Field(..., min_length=1)
    expression: str = Field(..., min_length=1)
    depends_on: List[str] = Field(default_factory=list)

    class Config:
        extra = "forbid"


class EffectiveSystemReadModel(BaseModel):
    effective_system_id: str = Field(..., min_length=1)
    display_name: str = Field(..., min_length=1)
    line_item_definitions: List[EffectiveLineItemDefinition] = Field(default_factory=list)
    formula_definitions: List[EffectiveFormulaDefinition] = Field(default_factory=list)

    class Config:
        extra = "forbid"


class TerminalSubchildRef(BaseModel):
    subchild_id: str = Field(..., min_length=1)
    name: str = Field(..., min_length=1)
    path: List[str] = Field(default_factory=list)

    class Config:
        extra = "forbid"


class TerminalCandidateResponse(BaseModel):
    candidate_token: str = Field(..., min_length=1)
    candidate_expires_at: str = Field(..., min_length=1)
    catalog_snapshot_id: str = Field(..., min_length=1)
    terminal_subchild: TerminalSubchildRef
    effective_system: EffectiveSystemReadModel

    class Config:
        extra = "forbid"


PHASE00_SYSTEM_CONTRACT_BLOCK_TRACE = (
    {
        "block": "Request model",
        "artifact": "BrowseRequestSemantics",
        "phase": "phase01.01",
    },
    {
        "block": "Read model",
        "artifact": "CatalogSystemsResponse",
        "phase": "phase01.01",
    },
    {
        "block": "Read model",
        "artifact": "CatalogSubchildrenResponse",
        "phase": "phase01.01",
    },
    {
        "block": "Read model",
        "artifact": "TerminalCandidateResponse",
        "phase": "phase02.01",
    },
    {
        "block": "Error model",
        "artifact": "CatalogContractErrorEnvelope",
        "phase": "phase01.01",
    },
    {
        "block": "Source-of-truth policy",
        "artifact": "CatalogAuthorityBoundary",
        "phase": "phase01.02",
    },
    {
        "block": "Reuse matrix",
        "artifact": "CatalogRouteReuseDecision",
        "phase": "phase01.02",
    },
    {
        "block": "Validation checklist",
        "artifact": "TerminalOnlySellableGate",
        "phase": "phase01.02",
    },
)


InheritanceMode = Literal["all", "none", "selected"]
SUBCHILD_INHERITANCE_BUCKETS = (
    "profile_items",
    "glass_items",
    "other_material_items",
    "remote_items",
    "calc_rules",
    "calc_variables",
    "derived_variables",
)


class InheritanceSelectionModel(BaseModel):
    profile_items: InheritanceMode
    glass_items: InheritanceMode
    other_material_items: InheritanceMode
    remote_items: InheritanceMode
    calc_rules: InheritanceMode
    calc_variables: InheritanceMode
    derived_variables: InheritanceMode
    selected_ids: Dict[str, List[UUID]] = Field(default_factory=dict)

    @root_validator
    def validate_selected_ids(cls, values):
        selected_ids = values.get("selected_ids") or {}
        unsupported_buckets = sorted(set(selected_ids.keys()) - set(SUBCHILD_INHERITANCE_BUCKETS))
        if unsupported_buckets:
            raise ValueError(
                f"selected_ids contains unsupported buckets: {', '.join(unsupported_buckets)}"
            )

        for bucket in SUBCHILD_INHERITANCE_BUCKETS:
            mode = values.get(bucket)
            ids = selected_ids.get(bucket, [])
            if mode != "selected" and ids:
                raise ValueError(f"selected_ids.{bucket} must be empty")
        return values

    class Config:
        extra = "forbid"


class LocalDefinitionInput(BaseModel):
    definition_id: Optional[UUID] = None
    label: Optional[str] = None
    expression: Optional[str] = None
    type: Optional[str] = None

    class Config:
        extra = "forbid"


class LocalDefinitionsModel(BaseModel):
    profile_items: List[LocalDefinitionInput] = Field(default_factory=list)
    glass_items: List[LocalDefinitionInput] = Field(default_factory=list)
    other_material_items: List[LocalDefinitionInput] = Field(default_factory=list)
    remote_items: List[LocalDefinitionInput] = Field(default_factory=list)
    calc_rules: List[LocalDefinitionInput] = Field(default_factory=list)
    calc_variables: List[LocalDefinitionInput] = Field(default_factory=list)
    derived_variables: List[LocalDefinitionInput] = Field(default_factory=list)

    class Config:
        extra = "forbid"


class SubchildCreateRequest(BaseModel):
    name: str = Field(..., min_length=1)
    is_sellable: bool
    sort_index: Optional[int] = Field(default=None, ge=1)
    inheritance: InheritanceSelectionModel
    local_definitions: LocalDefinitionsModel = Field(default_factory=LocalDefinitionsModel)

    class Config:
        extra = "forbid"


class SubchildUpdateRequest(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1)
    is_sellable: Optional[bool] = None
    sort_index: Optional[int] = Field(default=None, ge=1)
    inheritance: Optional[InheritanceSelectionModel] = None
    local_definitions: Optional[LocalDefinitionsModel] = None
    expected_depth: Optional[int] = Field(default=None, ge=0)

    class Config:
        extra = "forbid"


class SubchildSummaryReadModel(BaseModel):
    subchild_id: UUID
    name: str
    mother_subchild_id: Optional[UUID] = None
    sort_index: int = Field(default=0, ge=0)
    depth: int = Field(..., ge=0)
    is_terminal: bool
    is_sellable: bool
    child_count: int = Field(..., ge=0)
    depth_warning: bool
    depth_blocked: bool

    class Config:
        orm_mode = True
        extra = "forbid"


class AccordionItemReadModel(BaseModel):
    definition_id: UUID
    label: Optional[str] = None
    expression: Optional[str] = None
    editable: bool = False

    class Config:
        extra = "forbid"


class SubchildDetailReadModel(BaseModel):
    subchild_id: UUID
    system_id: UUID
    mother_subchild_id: Optional[UUID] = None
    name: str
    depth: int = Field(..., ge=0)
    is_sellable: bool
    depth_policy: Dict[str, Any]
    inheritance_summary: Dict[str, Any]
    accordion_surface: Dict[str, Any]
    effective_surface: Dict[str, Any]

    class Config:
        extra = "forbid"


class SellableSurfaceReadModel(BaseModel):
    subchild_id: UUID
    is_sellable: bool
    depth: int = Field(..., ge=0)
    sellable_surface: Dict[str, Any]
    composition: Dict[str, Any]

    @validator("is_sellable")
    def enforce_sellable_true(cls, value: bool) -> bool:
        if value is not True:
            raise ValueError("sellable surface requires is_sellable=true")
        return value

    class Config:
        extra = "forbid"


class SubChildCreateRequest(BaseModel):
    display_name: str = Field(..., min_length=1, max_length=120)
    reason_variant_code: str = Field(..., min_length=1, max_length=64)
    template_lineage_node_id: Optional[UUID] = None
    expected_parent_revision: int = Field(..., ge=0)
    client_mutation_id: str = Field(..., min_length=8, max_length=128)

    class Config:
        extra = "forbid"


class SubChildUpdateRequest(BaseModel):
    display_name: Optional[str] = Field(None, min_length=1, max_length=120)
    reason_variant_code: Optional[str] = Field(None, min_length=1, max_length=64)
    expected_revision: int = Field(..., ge=0)
    client_mutation_id: str = Field(..., min_length=8, max_length=128)

    @root_validator
    def require_mutable_field(cls, values):
        if not values.get("display_name") and not values.get("reason_variant_code"):
            raise ValueError("at least one mutable field is required")
        return values

    class Config:
        extra = "forbid"


class SubChildSelectionRequest(BaseModel):
    focused_lineage_node_id: UUID
    selected_leaf_descendant_lineage_node_id: Optional[UUID] = None
    selected_descendant_lineage_node_ids: List[UUID] = Field(default_factory=list)
    selection_scope: Literal["direct_children", "all_descendants"]
    expected_root_revision: int = Field(..., ge=0)
    client_mutation_id: str = Field(..., min_length=8, max_length=128)

    class Config:
        extra = "forbid"


class SubChildImpactPreviewRequest(BaseModel):
    action: Literal["delete_sub_child", "publish_draft", "activate_draft"]
    target_lineage_node_id: Optional[UUID] = None
    include_descendants: bool = True
    expected_revision: int = Field(..., ge=0)

    @root_validator
    def require_target_for_delete(cls, values):
        if values.get("action") == "delete_sub_child" and not values.get("target_lineage_node_id"):
            raise ValueError("target_lineage_node_id is required for delete_sub_child")
        return values

    class Config:
        extra = "forbid"


class SubChildNodeReadModel(BaseModel):
    lineage_node_id: UUID
    legacy_system_variant_id: Optional[UUID] = None
    parent_lineage_node_id: Optional[UUID] = None
    display_name: str
    reason_variant_code: str
    source_kind: Literal["inherited", "local"]
    resolution_state: Literal["active", "auto_removed"]
    is_leaf: bool
    is_mutable: bool
    is_selectable: bool
    same_source_group_id: str
    descendant_count: int

    class Config:
        orm_mode = True


class SameSourceGroupReadModel(BaseModel):
    same_source_group_id: str
    source_kind: Literal["inherited", "local"]
    group_label: str
    is_group_mutable: bool
    group_lock_reason: Optional[str] = None
    nodes: List[SubChildNodeReadModel] = Field(default_factory=list)

    class Config:
        orm_mode = True


class SubChildLineageReadModel(BaseModel):
    cart_id: UUID
    root_lineage_node_id: UUID
    cart_revision: int = Field(..., ge=0)
    snapshot_version_id: Optional[str] = None
    effective_cart_selection_target_lineage_node_id: UUID
    ancestor_context_lineage_node_ids: List[UUID] = Field(default_factory=list)
    same_source_groups: List[SameSourceGroupReadModel] = Field(default_factory=list)
    mutability_policy_version: str
    transition_surface: Optional[Literal["legacy_wrapper"]] = None
    deprecated_params: List[str] = Field(default_factory=list)
    successor_endpoints: List[str] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)

    class Config:
        orm_mode = True


class ImpactedNodeReadModel(BaseModel):
    lineage_node_id: UUID
    display_name: str
    impact_reason_code: str
    impact_scope: Literal["direct", "descendant", "publish", "active"]

    class Config:
        orm_mode = True


class SubChildImpactPreviewReadModel(BaseModel):
    action: Literal["delete_sub_child", "publish_draft", "activate_draft"]
    target_lineage_node_id: Optional[UUID] = None
    impact_hash: str
    requires_confirmation: bool
    confirmation_token: Optional[str] = None
    confirmation_expires_at: Optional[datetime] = None
    transition_surface: Optional[Literal["approval_transition_only"]] = None
    impacted_nodes: List[ImpactedNodeReadModel] = Field(default_factory=list)
    blocking_errors: List[str] = Field(default_factory=list)

    class Config:
        orm_mode = True


class SubChildWriteResultModel(BaseModel):
    lineage_node_id: UUID
    parent_lineage_node_id: Optional[UUID] = None
    revision: int = Field(..., ge=0)
    source_kind: Literal["inherited", "local"]
    resolution_state: Literal["active", "auto_removed"]
    effective_cart_selection_target_lineage_node_id: UUID
    ancestor_context_lineage_node_ids: List[UUID] = Field(default_factory=list)

    class Config:
        orm_mode = True


class CanonicalOverrides(BaseModel):
    formulas: List[Dict[str, Any]] = Field(default_factory=list)
    materials: List[Dict[str, Any]] = Field(default_factory=list)
    relations: List[Dict[str, Any]] = Field(default_factory=list)

    class Config:
        extra = "forbid"


class CanonicalNodeCreateRequest(BaseModel):
    system_variant_id: UUID
    parent_lineage_node_id: Optional[UUID]
    display_name: str = Field(..., min_length=1, max_length=120)
    source_kind: str
    local_overrides: CanonicalOverrides
    expected_parent_revision: int = Field(..., ge=1)
    elevation_reason: Optional[str] = Field(None, min_length=3, max_length=256)

    @validator("source_kind")
    def validate_source_kind(cls, value: str) -> str:
        normalized = str(value).strip().lower()
        if normalized not in {"inherited", "local"}:
            raise ValueError("ENUM_SOURCE_KIND_UNSUPPORTED")
        return normalized

    class Config:
        extra = "forbid"


class CanonicalNodeUpdateRequest(BaseModel):
    lineage_revision: int = Field(..., ge=1)
    display_name: Optional[str] = Field(None, min_length=1, max_length=120)
    local_overrides_patch: Optional[List[Dict[str, Any]]] = None
    archive_state: Optional[Literal["active", "archived"]] = None

    @root_validator
    def require_mutable_field(cls, values):
        if (
            values.get("display_name") is None
            and values.get("local_overrides_patch") is None
            and values.get("archive_state") is None
        ):
            raise ValueError("at least one mutable field is required")
        return values

    class Config:
        extra = "forbid"


class LeafEffectiveReadRequest(BaseModel):
    system_variant_id: UUID
    expected_lineage_revision: int = Field(..., ge=1)
    include: List[Literal["formulas", "materials", "relations", "pricing_inputs"]]
    strict_depth_guard: bool = True

    class Config:
        extra = "forbid"


class LeafProvenanceReadRequest(BaseModel):
    system_variant_id: UUID
    expected_lineage_revision: int = Field(..., ge=1)
    include_archived_layers: bool = False

    class Config:
        extra = "forbid"


class LineageNodeRead(BaseModel):
    lineage_node_id: UUID
    parent_lineage_node_id: Optional[UUID]
    depth: int = Field(..., ge=0, le=9)
    source_kind: Literal["inherited", "local"]
    archive_state: Literal["active", "archived"]


class LineageTreeReadModel(BaseModel):
    system_variant_id: UUID
    lineage_root_identity: str
    lineage_revision: int = Field(..., ge=1)
    nodes: List[LineageNodeRead]


class LeafIdentityRead(BaseModel):
    lineage_node_id: UUID
    depth: int = Field(..., ge=0, le=9)
    lineage_path: List[UUID]


class ProvenanceContribution(BaseModel):
    field: str
    origin: Literal["base", "inherited", "override"]


class ProvenanceLayer(BaseModel):
    lineage_node_id: UUID
    depth: int = Field(..., ge=0, le=9)
    source_kind: Literal["inherited", "local"]
    contributions: List[ProvenanceContribution]


class LeafEffectiveReadModel(BaseModel):
    system_variant_id: UUID
    lineage_root_identity: str
    lineage_revision: int = Field(..., ge=1)
    resolved_leaf: LeafIdentityRead
    effective: Dict[str, Any]
    effective_payload_digest: str


class LeafProvenanceReadModel(BaseModel):
    system_variant_id: UUID
    lineage_revision: int = Field(..., ge=1)
    leaf_lineage_node_id: UUID
    layers: List[ProvenanceLayer]
    effective_summary: Dict[str, Any]
    field_origin_index: Dict[str, Dict[str, Any]] = Field(default_factory=dict)


class CanonicalNodeWriteResultModel(BaseModel):
    lineage_node_id: UUID
    system_variant_id: UUID
    lineage_revision: int = Field(..., ge=1)
    depth: int = Field(..., ge=0, le=9)
    warnings: List[str] = Field(default_factory=list)

# ——————————————————————
# Combined System & Variant & Glass create schema
class GlassConfig(BaseModel):
    glass_type_id: UUID
    formula_width: str = Field(..., min_length=1)
    formula_height: str = Field(..., min_length=1)
    formula_count: str = Field(..., min_length=1)

class VariantConfig(BaseModel):
    name: str = Field(..., min_length=1)
    photo_url: Optional[str] = None
    pdf_foto_cikti: Optional[str] = None
    is_active: Optional[bool] = True  # ✅ is_active (opsiyonel)
    # ✅ Yeni: başlangıç sırası (opsiyonel)
    sort_index: Optional[int] = 0
    parent_system_variant_id: Optional[UUID] = None

class SystemFullCreate(BaseModel):
    name: str = Field(..., min_length=1)
    description: Optional[str] = None
    photo_url: Optional[str] = None
    is_active: Optional[bool] = True  # ✅ is_active (opsiyonel)
    # ✅ Yeni: system başlangıç sırası (opsiyonel)
    sort_index: Optional[int] = 0
    variant: VariantConfig
    glass_configs: Optional[List[GlassConfig]] = []

# ——————————————————————
# Katalog Nesneleri: Profil, Cam, Malzeme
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
    unit_price: Optional[float] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        orm_mode = True

class SystemBasicOut(BaseModel):
    id: UUID
    name: str
    description: Optional[str]
    photo_url: Optional[str] = None
    created_at: datetime
    updated_at: datetime
    is_active: bool  # ✅ is_active (detay view’larda gösterim için)
    # (İsteğe bağlı) sort_index burada gerekmez; gerekirse eklenebilir.

    class Config:
        orm_mode = True


# ——————————————————————
# — Template CRUD Schemas — SystemProfileTemplate —
class SystemProfileTemplateBase(BaseModel):
    system_variant_id: UUID
    profile_id: UUID
    formula_cut_length: str = Field(..., min_length=1)
    formula_cut_count: str = Field(..., min_length=1)
    # NEW
    is_painted: bool = False

class SystemProfileTemplateCreate(SystemProfileTemplateBase):
    order_index: Optional[int] = None
    pdf: Optional[PdfFlags] = None

class SystemProfileTemplateUpdate(BaseModel):
    formula_cut_length: str = Field(..., min_length=1)
    formula_cut_count: str = Field(..., min_length=1)
    order_index: Optional[int] = None
    # NEW
    is_painted: Optional[bool] = None
    pdf: Optional[PdfFlags] = None

class SystemProfileTemplateOut(SystemProfileTemplateBase):
    id: UUID
    order_index: Optional[int]
    created_at: datetime
    # NEW (base’de zaten var ama burada “bool” olarak garanti edelim)
    is_painted: bool
    pdf: PdfFlags

    class Config:
        orm_mode = True


# — SystemGlassTemplate —
class SystemGlassTemplateBase(BaseModel):
    system_variant_id: UUID
    glass_type_id: UUID
    formula_width: str = Field(..., min_length=1)
    formula_height: str = Field(..., min_length=1)
    formula_count: str = Field(..., min_length=1)

class SystemGlassTemplateCreate(SystemGlassTemplateBase):
    order_index: Optional[int] = None
    pdf: Optional[PdfFlags] = None

class SystemGlassTemplateUpdate(BaseModel):
    formula_width: str = Field(..., min_length=1)
    formula_height: str = Field(..., min_length=1)
    formula_count: str = Field(..., min_length=1)
    order_index: Optional[int] = None
    pdf: Optional[PdfFlags] = None


class SystemGlassTemplateOut(BaseModel):
    id: UUID
    created_at: datetime
    pdf: PdfFlags

    class Config:
        orm_mode = True


# — SystemMaterialTemplate —
class SystemMaterialTemplateBase(BaseModel):
    system_variant_id: UUID
    material_id: UUID
    formula_quantity: str = Field(..., min_length=1)
    formula_cut_length: Optional[str] = None
    formula_price: Optional[str] = None
    unit_price: Optional[float] = None   # şablon bazında fiyat override

    # ✅ YENİ
    type: Optional[str] = Field(default=None, max_length=50)
    piece_length_mm: Optional[int] = None

class SystemMaterialTemplateCreate(SystemMaterialTemplateBase):
    order_index: Optional[int] = None
    pdf: Optional[PdfFlags] = None

class SystemMaterialTemplateUpdate(BaseModel):
    formula_quantity: str = Field(..., min_length=1)
    formula_cut_length: Optional[str] = None
    formula_price: Optional[str] = None
    unit_price: Optional[float] = None
    type: Optional[str] = Field(default=None, max_length=50)
    piece_length_mm: Optional[int] = None
    order_index: Optional[int] = None
    pdf: Optional[PdfFlags] = None


class SystemMaterialTemplateOut(SystemMaterialTemplateBase):
    id: UUID
    created_at: datetime
    pdf: PdfFlags

    class Config:
        orm_mode = True


# — SystemRemoteTemplate —

class SystemRemoteTemplateOut(BaseModel):
    id: UUID
    system_variant_id: UUID
    remote_id: UUID
    order_index: Optional[int] = None
    created_at: datetime
    pdf: PdfFlags

    class Config:
        orm_mode = True


class SystemRemoteTemplateCreate(BaseModel):
    system_variant_id: UUID
    remote_id: UUID
    order_index: Optional[int] = None
    pdf: Optional[PdfFlags] = None

class SystemRemoteTemplateUpdate(BaseModel):
    remote_id: Optional[UUID] = None
    order_index: Optional[int] = None
    pdf: Optional[PdfFlags] = None



class RemoteTemplateOut(BaseModel):
    id: UUID
    system_variant_id: UUID
    remote_id: UUID
    order_index: Optional[int] = None
    created_at: Optional[datetime]

    # ilişki
    remote: RemoteOut

    pdf: PdfFlags

    class Config:
        orm_mode = True

# ——————————————————————
# ——————————————————————
# Toplu GET için “view” Şemaları
class ProfileTemplateOut(BaseModel):
    id: UUID
    profile_id: UUID
    formula_cut_length: str
    formula_cut_count: str
    order_index: Optional[int] = None
    efektif_unit_price: Optional[float] = None
    # NEW
    is_painted: bool
    allowed_lengths_mm: List[int] = Field(default_factory=list)
    allowed_lengths_mode: Optional[Literal["ALL", "SUBSET", "NONE"]] = None
    profile: ProfileOut
    pdf: PdfFlags

    class Config:
        orm_mode = True



class GlassTemplateOut(BaseModel):
    id: UUID
    glass_type_id: UUID
    formula_width: str
    formula_height: str
    formula_count: str
    order_index: Optional[int] = None
    glass_type: GlassTypeOut
    pdf: PdfFlags

    class Config:
        orm_mode = True


class MaterialTemplateOut(BaseModel):
    id: UUID
    material_id: UUID
    formula_quantity: str
    formula_cut_length: Optional[str] = None
    formula_price: Optional[str] = None
    unit_price: Optional[float] = None   # şablon üzerindeki fiyat (varsa)
    type: Optional[str] = None
    piece_length_mm: Optional[int] = None
    order_index: Optional[int] = None
    material: OtherMaterialOut
    pdf: PdfFlags

    class Config:
        orm_mode = True



class SystemTemplatesOut(BaseModel):
    profileTemplates: List[ProfileTemplateOut]
    glassTemplates: List[GlassTemplateOut]
    materialTemplates: List[MaterialTemplateOut]
    remoteTemplates: List[RemoteTemplateOut]

    class Config:
        orm_mode = True

class SystemVariantDetailOut(BaseModel):
    id: UUID
    name: str
    photo_url: Optional[str] = None
    pdf_foto_cikti: Optional[str] = None
    calc_config: VariantCalcConfig
    created_at: datetime
    updated_at: datetime
    is_active: bool  # ✅ is_active (detay)
    system: SystemBasicOut
    profile_templates: List[ProfileTemplateOut]
    glass_templates: List[GlassTemplateOut]
    material_templates: List[MaterialTemplateOut]
    remote_templates: List[RemoteTemplateOut]

    class Config:
        orm_mode = True

# ——————————————————————
# ——————————————————————
# New: Bulk-create a SystemVariant with its templates
class ProfileTemplateIn(BaseModel):
    profile_id: UUID
    formula_cut_length: str = Field(..., min_length=1)
    formula_cut_count: str = Field(..., min_length=1)
    order_index: Optional[int] = None
    # NEW
    is_painted: Optional[bool] = False
    allowed_lengths_mm: Optional[List[int]] = None
    # +++
    pdf: Optional[PdfFlags] = None



class GlassTemplateIn(BaseModel):
    glass_type_id: UUID
    formula_width: str = Field(..., min_length=1)
    formula_height: str = Field(..., min_length=1)
    formula_count: str = Field(..., min_length=1)
    order_index: Optional[int] = None
    # +++
    pdf: Optional[PdfFlags] = None

class MaterialTemplateIn(BaseModel):
    material_id: UUID
    formula_quantity: str = Field(..., min_length=1)
    formula_cut_length: Optional[str] = None
    formula_price: Optional[str] = None
    unit_price: Optional[float] = None
    type: Optional[str] = Field(default=None, max_length=50)
    piece_length_mm: Optional[int] = None
    order_index: Optional[int] = None
    # +++
    pdf: Optional[PdfFlags] = None


class RemoteTemplateIn(BaseModel):
    remote_id: UUID
    order_index: Optional[int] = None
    # +++
    pdf: Optional[PdfFlags] = None



class SystemVariantCreateWithTemplates(BaseModel):
    system_id: UUID = Field(..., alias="systemId")
    name: str = Field(..., min_length=1)
    pdf_foto_cikti: Optional[str] = None
    calc_config: Optional[VariantCalcConfig] = None
    is_active: Optional[bool] = True  # ✅ is_active (opsiyonel)
    # ✅ Yeni: varyant başlangıç sırası (opsiyonel)
    sort_index: Optional[int] = 0
    parent_system_variant_id: Optional[UUID] = None
    profile_templates: List[ProfileTemplateIn] = Field(default_factory=list)
    glass_templates: List[GlassTemplateIn] = Field(default_factory=list)
    material_templates: List[MaterialTemplateIn] = Field(default_factory=list)
    remote_templates: List[RemoteTemplateIn] = Field(default_factory=list)

    class Config:
        allow_population_by_field_name = True
        orm_mode = True

# ——————————————————————
# New: Update a SystemVariant + templates
class SystemVariantUpdateWithTemplates(BaseModel):
    name: Optional[str] = None
    pdf_foto_cikti: Optional[str] = None
    calc_config: Optional[VariantCalcConfig] = None
    is_active: Optional[bool] = None  # ✅ is_active
    # ✅ Yeni: varyant sırası (opsiyonel)
    sort_index: Optional[int] = None
    parent_system_variant_id: Optional[UUID] = None
    profile_templates: List[ProfileTemplateIn] = Field(default_factory=list)
    glass_templates: List[GlassTemplateIn] = Field(default_factory=list)
    material_templates: List[MaterialTemplateIn] = Field(default_factory=list)
    remote_templates: List[RemoteTemplateIn] = Field(default_factory=list)

    class Config:
        orm_mode = True

class SystemVariantReassignIn(BaseModel):
    system_id: UUID


# ——————————————————————
# (Opsiyonel) Toplu sıralama (reorder) inputları
class ReorderItem(BaseModel):
    id: UUID
    sort_index: int

class SystemReorderIn(BaseModel):
    items: List[ReorderItem]

class SystemVariantReorderIn(BaseModel):
    # İsteğe bağlı güvenlik/validasyon için system_id gönderebilirsin; route tarafında doğrularız.
    system_id: Optional[UUID] = None
    items: List[ReorderItem]
