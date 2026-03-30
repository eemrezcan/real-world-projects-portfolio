from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field, root_validator

from app.schemas.catalog import RemoteOut
from app.schemas.system import GlassTypeOut, OtherMaterialOut, ProfileOut


InheritanceMode = Literal["all", "none", "selected"]
PatchOp = Literal["add", "update", "delete"]


class SourceMeta(BaseModel):
    source_kind: Literal["local", "inherited"]
    source_subchild_id: Optional[UUID] = None
    editable: bool


class ProfileTemplateWrite(BaseModel):
    id: Optional[UUID] = None
    profile_id: UUID
    formula_cut_length: str = Field(..., min_length=1)
    formula_cut_count: str = Field(..., min_length=1)
    order_index: Optional[int] = None


class GlassTemplateWrite(BaseModel):
    id: Optional[UUID] = None
    glass_type_id: UUID
    formula_width: str = Field(..., min_length=1)
    formula_height: str = Field(..., min_length=1)
    formula_count: str = Field(..., min_length=1)
    order_index: Optional[int] = None


class MaterialTemplateWrite(BaseModel):
    id: Optional[UUID] = None
    material_id: UUID
    formula_quantity: str = Field(..., min_length=1)
    formula_cut_length: Optional[str] = None
    formula_price: Optional[str] = None
    order_index: Optional[int] = None


class RemoteTemplateWrite(BaseModel):
    id: Optional[UUID] = None
    remote_id: UUID
    order_index: Optional[int] = None


class VariableDefinitionV2(BaseModel):
    key: str = Field(..., min_length=1)
    label: str = Field(..., min_length=1)
    type: Literal["number"] = "number"
    unit: Optional[str] = None
    defaultValue: Optional[float] = None
    min: Optional[float] = None
    max: Optional[float] = None
    step: Optional[float] = None
    required: bool = False


class NamedFormulaDefinitionV2(BaseModel):
    key: str = Field(..., min_length=1)
    expression: str = Field(..., min_length=1)
    enabled: bool = True
    description: Optional[str] = None


class ValidationRuleV2(BaseModel):
    id: str = Field(..., min_length=1)
    scope: Literal["cart", "system_variant", "profile", "glass", "material"] = "system_variant"
    message: str = Field(..., min_length=1)
    severity: Literal["error", "warning"] = "error"
    expression: Optional[str] = None
    meta: Optional[Dict[str, Any]] = None


class VariantCalcConfigV2(BaseModel):
    variables: List[VariableDefinitionV2] = Field(default_factory=list)
    formulas: List[NamedFormulaDefinitionV2] = Field(default_factory=list)
    validation_rules: List[ValidationRuleV2] = Field(default_factory=list)


class CalcConfigSelectedIds(BaseModel):
    variables: List[str] = Field(default_factory=list)
    formulas: List[str] = Field(default_factory=list)
    validation_rules: List[str] = Field(default_factory=list)


class SubchildInheritanceSelectedIds(BaseModel):
    profile_templates: List[UUID] = Field(default_factory=list)
    glass_templates: List[UUID] = Field(default_factory=list)
    material_templates: List[UUID] = Field(default_factory=list)
    remote_templates: List[UUID] = Field(default_factory=list)
    calc_config: CalcConfigSelectedIds = Field(default_factory=CalcConfigSelectedIds)


class CalcConfigInheritanceModes(BaseModel):
    variables: InheritanceMode = "none"
    formulas: InheritanceMode = "none"
    validation_rules: InheritanceMode = "none"


class SubchildInheritanceV2(BaseModel):
    profile_templates: InheritanceMode = "none"
    glass_templates: InheritanceMode = "none"
    material_templates: InheritanceMode = "none"
    remote_templates: InheritanceMode = "none"
    calc_config: CalcConfigInheritanceModes = Field(default_factory=CalcConfigInheritanceModes)
    selected_ids: SubchildInheritanceSelectedIds = Field(default_factory=SubchildInheritanceSelectedIds)

    @root_validator
    def validate_selected_ids(cls, values):
        selected_ids: SubchildInheritanceSelectedIds = values.get("selected_ids") or SubchildInheritanceSelectedIds()
        calc_modes: CalcConfigInheritanceModes = values.get("calc_config") or CalcConfigInheritanceModes()

        for bucket in ("profile_templates", "glass_templates", "material_templates", "remote_templates"):
            mode = values.get(bucket, "none")
            ids = list(getattr(selected_ids, bucket, []) or [])
            if mode == "selected" and not ids:
                raise ValueError(f"selected_ids.{bucket} is required")
            if mode != "selected" and ids:
                raise ValueError(f"selected_ids.{bucket} must be empty")

        for key in ("variables", "formulas", "validation_rules"):
            mode = getattr(calc_modes, key, "none")
            ids = list(getattr(selected_ids.calc_config, key, []) or [])
            if mode == "selected" and not ids:
                raise ValueError(f"selected_ids.calc_config.{key} is required")
            if mode != "selected" and ids:
                raise ValueError(f"selected_ids.calc_config.{key} must be empty")
        return values


class TemplatePatchBase(BaseModel):
    op: PatchOp


class TemplatePatch(ProfileTemplateWrite, TemplatePatchBase):
    changes: Optional[Dict[str, Any]] = None


class CalcVarPatch(BaseModel):
    op: PatchOp
    key: Optional[str] = None
    value: Optional[VariableDefinitionV2] = None
    changes: Optional[Dict[str, Any]] = None


class CalcFormulaPatch(BaseModel):
    op: PatchOp
    key: Optional[str] = None
    value: Optional[NamedFormulaDefinitionV2] = None
    changes: Optional[Dict[str, Any]] = None


class CalcValidationPatch(BaseModel):
    op: PatchOp
    id: Optional[str] = None
    value: Optional[ValidationRuleV2] = None
    changes: Optional[Dict[str, Any]] = None


class LocalDefinitionsCalcConfigPatch(BaseModel):
    variables: List[CalcVarPatch] = Field(default_factory=list)
    formulas: List[CalcFormulaPatch] = Field(default_factory=list)
    validation_rules: List[CalcValidationPatch] = Field(default_factory=list)


class LocalDefinitionsPatchV2(BaseModel):
    profile_templates: List[Dict[str, Any]] = Field(default_factory=list)
    glass_templates: List[Dict[str, Any]] = Field(default_factory=list)
    material_templates: List[Dict[str, Any]] = Field(default_factory=list)
    remote_templates: List[Dict[str, Any]] = Field(default_factory=list)
    calc_config: LocalDefinitionsCalcConfigPatch = Field(default_factory=LocalDefinitionsCalcConfigPatch)


class SubchildCreateRequestV2(BaseModel):
    name: str = Field(..., min_length=1)
    is_sellable: bool
    sort_index: Optional[int] = Field(default=None, ge=1)
    profile_templates: List[ProfileTemplateWrite] = Field(default_factory=list)
    glass_templates: List[GlassTemplateWrite] = Field(default_factory=list)
    material_templates: List[MaterialTemplateWrite] = Field(default_factory=list)
    remote_templates: List[RemoteTemplateWrite] = Field(default_factory=list)
    calc_config: VariantCalcConfigV2 = Field(default_factory=VariantCalcConfigV2)
    inheritance: SubchildInheritanceV2 = Field(default_factory=SubchildInheritanceV2)
    local_definitions: LocalDefinitionsPatchV2 = Field(default_factory=LocalDefinitionsPatchV2)


class SubchildUpdateRequestV2(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1)
    is_sellable: Optional[bool] = None
    sort_index: Optional[int] = Field(default=None, ge=1)
    profile_templates: Optional[List[ProfileTemplateWrite]] = None
    glass_templates: Optional[List[GlassTemplateWrite]] = None
    material_templates: Optional[List[MaterialTemplateWrite]] = None
    remote_templates: Optional[List[RemoteTemplateWrite]] = None
    calc_config: Optional[VariantCalcConfigV2] = None
    inheritance: Optional[SubchildInheritanceV2] = None
    local_definitions: Optional[LocalDefinitionsPatchV2] = None
    expected_depth: Optional[int] = Field(default=None, ge=0)


class ProfileTemplateOutV2(BaseModel):
    id: UUID
    profile_id: UUID
    formula_cut_length: str
    formula_cut_count: str
    order_index: Optional[int] = None
    profile: ProfileOut
    source: SourceMeta


class GlassTemplateOutV2(BaseModel):
    id: UUID
    glass_type_id: UUID
    formula_width: str
    formula_height: str
    formula_count: str
    order_index: Optional[int] = None
    glass_type: GlassTypeOut
    source: SourceMeta


class MaterialTemplateOutV2(BaseModel):
    id: UUID
    material_id: UUID
    formula_quantity: str
    formula_cut_length: Optional[str] = None
    formula_price: Optional[str] = None
    order_index: Optional[int] = None
    material: OtherMaterialOut
    source: SourceMeta


class RemoteTemplateOutV2(BaseModel):
    id: UUID
    remote_id: UUID
    order_index: Optional[int] = None
    remote: RemoteOut
    source: SourceMeta


class SubchildTemplatesOutV2(BaseModel):
    profile_templates: List[ProfileTemplateOutV2] = Field(default_factory=list)
    glass_templates: List[GlassTemplateOutV2] = Field(default_factory=list)
    material_templates: List[MaterialTemplateOutV2] = Field(default_factory=list)
    remote_templates: List[RemoteTemplateOutV2] = Field(default_factory=list)


class SubchildDetailReadModelV2(BaseModel):
    subchild_id: UUID
    system_id: UUID
    mother_subchild_id: Optional[UUID] = None
    name: str
    sort_index: int = Field(default=0, ge=0)
    depth: int = Field(..., ge=0)
    is_terminal: bool
    is_sellable: bool
    child_count: int = Field(..., ge=0)
    depth_policy: Dict[str, Any]
    templates: SubchildTemplatesOutV2
    calc_config: VariantCalcConfigV2
    inheritance: SubchildInheritanceV2
    local_definitions: LocalDefinitionsPatchV2


class SubchildTemplatesReadModelV2(BaseModel):
    subchild_id: UUID
    system_id: UUID
    mother_subchild_id: Optional[UUID] = None
    name: str
    sort_index: int = Field(default=0, ge=0)
    profile_templates: List[ProfileTemplateOutV2] = Field(default_factory=list)
    glass_templates: List[GlassTemplateOutV2] = Field(default_factory=list)
    material_templates: List[MaterialTemplateOutV2] = Field(default_factory=list)
    remote_templates: List[RemoteTemplateOutV2] = Field(default_factory=list)


class CalcConfigSourceItemV2(BaseModel):
    key: str
    source: SourceMeta
    source_depth: int


class CalcConfigProvenanceV2(BaseModel):
    inherited_from: List[UUID] = Field(default_factory=list)
    local_source: UUID
    payload_digest: str
    computed_at: datetime


class SubchildCalcConfigReadModelV2(BaseModel):
    subchild_id: UUID
    system_id: UUID
    mother_subchild_id: Optional[UUID] = None
    sort_index: int = Field(default=0, ge=0)
    depth: int = Field(..., ge=0)
    is_terminal: bool
    is_sellable: bool
    calc_config: VariantCalcConfigV2
    source_index: Dict[str, List[CalcConfigSourceItemV2]] = Field(default_factory=dict)
    provenance: CalcConfigProvenanceV2


class PutSubchildTemplatesRequestV2(BaseModel):
    profile_templates: List[ProfileTemplateWrite] = Field(default_factory=list)
    glass_templates: List[GlassTemplateWrite] = Field(default_factory=list)
    material_templates: List[MaterialTemplateWrite] = Field(default_factory=list)
    remote_templates: List[RemoteTemplateWrite] = Field(default_factory=list)
    inheritance: Optional[SubchildInheritanceV2] = None
    local_definitions: Optional[LocalDefinitionsPatchV2] = None


class PutSubchildCalcConfigRequestV2(BaseModel):
    calc_config: VariantCalcConfigV2
    inheritance: Optional[SubchildInheritanceV2] = None
    local_definitions: Optional[LocalDefinitionsPatchV2] = None


class PutSubchildSortIndexRequestV2(BaseModel):
    sort_index: int = Field(..., ge=1)


class SubchildDeleteResultV2(BaseModel):
    subchild_id: UUID
    archived: bool
    revision: int = Field(..., ge=0)
    impacted_descendants: List[UUID] = Field(default_factory=list)


class SubchildTreeNodeV2(BaseModel):
    subchild_id: UUID
    mother_subchild_id: Optional[UUID] = None
    name: str
    sort_index: int = Field(default=0, ge=0)
    depth: int = Field(..., ge=0)
    child_count: int = Field(..., ge=0)
    is_terminal: bool
    is_sellable: bool


class SubchildTreeResponseV2(BaseModel):
    system_id: UUID
    nodes: List[SubchildTreeNodeV2] = Field(default_factory=list)
