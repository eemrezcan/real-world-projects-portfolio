from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin
from app.core.security import get_current_user
from app.crud import system_variant as system_variant_crud
from app.db.session import get_db
from app.models.app_user import AppUser
from app.models.glass_type import GlassType
from app.models.other_material import OtherMaterial
from app.models.profile import Profile
from app.models.remote import Remote
from app.models.system import SystemLineageNode
from app.schemas.system import (
    CanonicalNodeUpdateRequest,
    LeafEffectiveReadRequest,
    LeafProvenanceReadModel,
    LeafProvenanceReadRequest,
    SellableSurfaceReadModel,
    SubchildSummaryReadModel,
)
from app.schemas.subchild_v2 import (
    CalcConfigSourceItemV2,
    LocalDefinitionsPatchV2,
    MaterialTemplateOutV2,
    MaterialTemplateWrite,
    ProfileTemplateOutV2,
    ProfileTemplateWrite,
    PutSubchildCalcConfigRequestV2,
    PutSubchildSortIndexRequestV2,
    PutSubchildTemplatesRequestV2,
    RemoteTemplateOutV2,
    RemoteTemplateWrite,
    SourceMeta,
    SubchildCalcConfigReadModelV2,
    SubchildCreateRequestV2,
    SubchildDeleteResultV2,
    SubchildDetailReadModelV2,
    SubchildInheritanceV2,
    SubchildTemplatesOutV2,
    SubchildTemplatesReadModelV2,
    SubchildTreeNodeV2,
    SubchildTreeResponseV2,
    SubchildUpdateRequestV2,
    VariantCalcConfigV2,
    GlassTemplateOutV2,
    GlassTemplateWrite,
)
from app.services.catalog_browse import CatalogBrowseContractError, CatalogBrowseService
from app.services.lineage_resolution import LineageContractError, LineageResolutionService
from app.services.terminal_candidate import TerminalCandidateService
from app.schemas.system import GlassTypeOut, OtherMaterialOut, ProfileOut
from app.schemas.catalog import RemoteOut


router = APIRouter(prefix="/api", tags=["Subchildren"])

_INTERNAL_TEMPLATE_BUCKETS = {
    "profile_templates": "profile_items",
    "glass_templates": "glass_items",
    "material_templates": "other_material_items",
    "remote_templates": "remote_items",
}
_INTERNAL_CALC_BUCKETS = {
    "variables": "calc_variables",
    "formulas": "calc_rules",
    "validation_rules": "derived_variables",
}


def _build_contract_error_response(
    *,
    status_code: int,
    code: str,
    message: str,
    details: dict[str, Any],
) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message, "details": details}},
    )


def _build_lineage_contract_error_response(exc: LineageContractError) -> JSONResponse:
    return _build_contract_error_response(
        status_code=exc.status_code,
        code=exc.code,
        message=exc.message,
        details=exc.details,
    )


def _build_catalog_contract_error_response(exc: CatalogBrowseContractError) -> JSONResponse:
    return _build_contract_error_response(
        status_code=exc.status_code,
        code=exc.code,
        message=exc.message,
        details=exc.details,
    )


def _coerce_uuid(value: object) -> Optional[UUID]:
    if value in (None, ""):
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def _new_definition_id(value: Optional[object] = None) -> str:
    parsed = _coerce_uuid(value)
    return str(parsed or uuid4())


def _definition_to_source_meta(*, item: dict[str, Any], current_subchild_id: UUID) -> SourceMeta:
    source_subchild_id = _coerce_uuid(item.get("source_subchild_id"))
    source_is_local = source_subchild_id == current_subchild_id
    return SourceMeta(
        source_kind="local" if source_is_local else "inherited",
        source_subchild_id=source_subchild_id,
        editable=source_is_local,
    )


def _profile_write_to_item(payload: dict[str, Any], order_index: int) -> dict[str, Any]:
    return {
        "definition_id": _new_definition_id(payload.get("id")),
        "profile_id": str(payload.get("profile_id")),
        "formula_cut_length": str(payload.get("formula_cut_length") or ""),
        "formula_cut_count": str(payload.get("formula_cut_count") or ""),
        "order_index": payload.get("order_index", order_index),
        "type": "profile_template",
    }


def _glass_write_to_item(payload: dict[str, Any], order_index: int) -> dict[str, Any]:
    return {
        "definition_id": _new_definition_id(payload.get("id")),
        "glass_type_id": str(payload.get("glass_type_id")),
        "formula_width": str(payload.get("formula_width") or ""),
        "formula_height": str(payload.get("formula_height") or ""),
        "formula_count": str(payload.get("formula_count") or ""),
        "order_index": payload.get("order_index", order_index),
        "type": "glass_template",
    }


def _material_write_to_item(payload: dict[str, Any], order_index: int) -> dict[str, Any]:
    return {
        "definition_id": _new_definition_id(payload.get("id")),
        "material_id": str(payload.get("material_id")),
        "formula_quantity": str(payload.get("formula_quantity") or ""),
        "formula_cut_length": payload.get("formula_cut_length"),
        "formula_price": payload.get("formula_price"),
        "order_index": payload.get("order_index", order_index),
        "type": "material_template",
    }


def _remote_write_to_item(payload: dict[str, Any], order_index: int) -> dict[str, Any]:
    return {
        "definition_id": _new_definition_id(payload.get("id")),
        "remote_id": str(payload.get("remote_id")),
        "order_index": payload.get("order_index", order_index),
        "type": "remote_template",
    }


def _calc_var_to_item(payload: dict[str, Any]) -> dict[str, Any]:
    out = dict(payload)
    out["definition_id"] = _new_definition_id(payload.get("definition_id"))
    out.setdefault("type", "number")
    return out


def _calc_formula_to_item(payload: dict[str, Any]) -> dict[str, Any]:
    out = dict(payload)
    out["definition_id"] = _new_definition_id(payload.get("definition_id"))
    out.setdefault("enabled", True)
    return out


def _calc_validation_to_item(payload: dict[str, Any]) -> dict[str, Any]:
    out = dict(payload)
    out["definition_id"] = _new_definition_id(payload.get("definition_id"))
    out.setdefault("scope", "system_variant")
    out.setdefault("severity", "error")
    return out


def _build_internal_local_definitions_from_full(
    *,
    profile_templates: Optional[List[ProfileTemplateWrite]] = None,
    glass_templates: Optional[List[GlassTemplateWrite]] = None,
    material_templates: Optional[List[MaterialTemplateWrite]] = None,
    remote_templates: Optional[List[RemoteTemplateWrite]] = None,
    calc_config: Optional[VariantCalcConfigV2] = None,
) -> dict[str, list[dict[str, Any]]]:
    return {
        "profile_items": [
            _profile_write_to_item(item.dict(exclude_none=True), idx)
            for idx, item in enumerate(profile_templates or [])
        ],
        "glass_items": [
            _glass_write_to_item(item.dict(exclude_none=True), idx)
            for idx, item in enumerate(glass_templates or [])
        ],
        "other_material_items": [
            _material_write_to_item(item.dict(exclude_none=True), idx)
            for idx, item in enumerate(material_templates or [])
        ],
        "remote_items": [
            _remote_write_to_item(item.dict(exclude_none=True), idx)
            for idx, item in enumerate(remote_templates or [])
        ],
        "calc_variables": [
            _calc_var_to_item(item.dict(exclude_none=True))
            for item in list((calc_config.variables if calc_config is not None else []) or [])
        ],
        "calc_rules": [
            _calc_formula_to_item(item.dict(exclude_none=True))
            for item in list((calc_config.formulas if calc_config is not None else []) or [])
        ],
        "derived_variables": [
            _calc_validation_to_item(item.dict(exclude_none=True))
            for item in list((calc_config.validation_rules if calc_config is not None else []) or [])
        ],
    }


def _apply_template_patch(
    *,
    current_items: list[dict[str, Any]],
    patch_ops: list[dict[str, Any]],
    kind: str,
) -> list[dict[str, Any]]:
    ordered_items = [dict(item) for item in current_items]
    by_id = {
        str(_coerce_uuid(item.get("definition_id"))): item
        for item in ordered_items
        if _coerce_uuid(item.get("definition_id")) is not None
    }

    def _convert_add_value(raw_value: dict[str, Any], index: int) -> dict[str, Any]:
        if kind == "profile":
            return _profile_write_to_item(raw_value, index)
        if kind == "glass":
            return _glass_write_to_item(raw_value, index)
        if kind == "material":
            return _material_write_to_item(raw_value, index)
        return _remote_write_to_item(raw_value, index)

    for op in patch_ops:
        operation = str(op.get("op") or "").strip().lower()
        if operation == "add":
            raw_value = op.get("value") if isinstance(op.get("value"), dict) else {
                k: v for k, v in op.items() if k not in {"op"}
            }
            new_item = _convert_add_value(raw_value, len(ordered_items))
            ordered_items.append(new_item)
            by_id[str(_coerce_uuid(new_item.get("definition_id")))] = new_item
            continue

        if operation == "update":
            target_id = _coerce_uuid(op.get("id"))
            if target_id is None:
                continue
            target = by_id.get(str(target_id))
            if target is None:
                continue
            changes = op.get("changes") if isinstance(op.get("changes"), dict) else {}
            for key, value in changes.items():
                if key in {"id", "definition_id"}:
                    continue
                target[key] = value
            continue

        if operation == "delete":
            target_id = _coerce_uuid(op.get("id"))
            if target_id is None:
                continue
            by_id.pop(str(target_id), None)
            ordered_items = [
                item
                for item in ordered_items
                if _coerce_uuid(item.get("definition_id")) != target_id
            ]

    return ordered_items


def _apply_calc_patch_list(
    *,
    current_items: list[dict[str, Any]],
    patch_ops: list[dict[str, Any]],
    key_field: str,
    converter,
) -> list[dict[str, Any]]:
    out_items = [dict(item) for item in current_items]
    for op in patch_ops:
        operation = str(op.get("op") or "").strip().lower()
        if operation == "add":
            value = op.get("value") if isinstance(op.get("value"), dict) else {}
            out_items.append(converter(value))
            continue

        if operation == "update":
            key = op.get("key") if key_field == "key" else op.get("id")
            if key in (None, ""):
                continue
            changes = op.get("changes") if isinstance(op.get("changes"), dict) else {}
            for item in out_items:
                if str(item.get(key_field)) != str(key):
                    continue
                for change_key, change_value in changes.items():
                    if change_key == "definition_id":
                        continue
                    item[change_key] = change_value
                break
            continue

        if operation == "delete":
            key = op.get("key") if key_field == "key" else op.get("id")
            if key in (None, ""):
                continue
            out_items = [item for item in out_items if str(item.get(key_field)) != str(key)]
    return out_items


def _apply_local_definition_patches(
    *,
    current_internal: dict[str, list[dict[str, Any]]],
    patch: LocalDefinitionsPatchV2,
) -> dict[str, list[dict[str, Any]]]:
    output = {
        bucket: [dict(item) for item in list(current_internal.get(bucket, []) or [])]
        for bucket in (
            "profile_items",
            "glass_items",
            "other_material_items",
            "remote_items",
            "calc_variables",
            "calc_rules",
            "derived_variables",
        )
    }

    output["profile_items"] = _apply_template_patch(
        current_items=output["profile_items"],
        patch_ops=[dict(op) for op in patch.profile_templates],
        kind="profile",
    )
    output["glass_items"] = _apply_template_patch(
        current_items=output["glass_items"],
        patch_ops=[dict(op) for op in patch.glass_templates],
        kind="glass",
    )
    output["other_material_items"] = _apply_template_patch(
        current_items=output["other_material_items"],
        patch_ops=[dict(op) for op in patch.material_templates],
        kind="material",
    )
    output["remote_items"] = _apply_template_patch(
        current_items=output["remote_items"],
        patch_ops=[dict(op) for op in patch.remote_templates],
        kind="remote",
    )

    output["calc_variables"] = _apply_calc_patch_list(
        current_items=output["calc_variables"],
        patch_ops=[dict(op) for op in patch.calc_config.variables],
        key_field="key",
        converter=_calc_var_to_item,
    )
    output["calc_rules"] = _apply_calc_patch_list(
        current_items=output["calc_rules"],
        patch_ops=[dict(op) for op in patch.calc_config.formulas],
        key_field="key",
        converter=_calc_formula_to_item,
    )
    output["derived_variables"] = _apply_calc_patch_list(
        current_items=output["derived_variables"],
        patch_ops=[dict(op) for op in patch.calc_config.validation_rules],
        key_field="id",
        converter=_calc_validation_to_item,
    )
    return output


def _build_visible_calc_indexes(
    db: Session,
    *,
    system_id: UUID,
    mother_subchild_id: Optional[UUID],
) -> dict[str, dict[str, UUID]]:
    if mother_subchild_id is None:
        return {"variables": {}, "formulas": {}, "validation_rules": {}}
    surface = system_variant_crud.build_subchild_definition_surface(
        db,
        subchild_id=mother_subchild_id,
    )
    if _coerce_uuid(surface.get("system_id")) != system_id:
        return {"variables": {}, "formulas": {}, "validation_rules": {}}

    indexes = {"variables": {}, "formulas": {}, "validation_rules": {}}
    for item in list(surface.get("effective_by_bucket", {}).get("calc_variables", []) or []):
        definition_id = _coerce_uuid(item.get("definition_id"))
        key = str(item.get("key") or "").strip()
        if definition_id is not None and key:
            indexes["variables"][key] = definition_id
    for item in list(surface.get("effective_by_bucket", {}).get("calc_rules", []) or []):
        definition_id = _coerce_uuid(item.get("definition_id"))
        key = str(item.get("key") or "").strip()
        if definition_id is not None and key:
            indexes["formulas"][key] = definition_id
    for item in list(surface.get("effective_by_bucket", {}).get("derived_variables", []) or []):
        definition_id = _coerce_uuid(item.get("definition_id"))
        key = str(item.get("id") or "").strip()
        if definition_id is not None and key:
            indexes["validation_rules"][key] = definition_id
    return indexes


def _to_internal_inheritance(
    *,
    inheritance: SubchildInheritanceV2,
    calc_key_index: dict[str, dict[str, UUID]],
) -> dict[str, Any]:
    selected_ids: dict[str, list[str]] = {
        "profile_items": [str(value) for value in inheritance.selected_ids.profile_templates],
        "glass_items": [str(value) for value in inheritance.selected_ids.glass_templates],
        "other_material_items": [str(value) for value in inheritance.selected_ids.material_templates],
        "remote_items": [str(value) for value in inheritance.selected_ids.remote_templates],
        "calc_variables": [],
        "calc_rules": [],
        "derived_variables": [],
    }

    for key, index_name, target_bucket in (
        ("variables", "variables", "calc_variables"),
        ("formulas", "formulas", "calc_rules"),
        ("validation_rules", "validation_rules", "derived_variables"),
    ):
        selected_keys = list(getattr(inheritance.selected_ids.calc_config, key) or [])
        for selected_key in selected_keys:
            definition_id = calc_key_index.get(index_name, {}).get(str(selected_key))
            if definition_id is None:
                raise LineageContractError(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    code="INVALID_REFERENCE_ID",
                    message="Selected definition does not belong to the visible source scope.",
                    details={"bucket": f"calc_config.{key}", "definition_key": str(selected_key)},
                )
            selected_ids[target_bucket].append(str(definition_id))

    return {
        "profile_items": inheritance.profile_templates,
        "glass_items": inheritance.glass_templates,
        "other_material_items": inheritance.material_templates,
        "remote_items": inheritance.remote_templates,
        "calc_variables": inheritance.calc_config.variables,
        "calc_rules": inheritance.calc_config.formulas,
        "derived_variables": inheritance.calc_config.validation_rules,
        "selected_ids": selected_ids,
    }


def _calc_key_maps_from_surface(
    *,
    db: Session,
    system_id: UUID,
    mother_subchild_id: Optional[UUID],
) -> dict[str, dict[UUID, str]]:
    index = _build_visible_calc_indexes(
        db,
        system_id=system_id,
        mother_subchild_id=mother_subchild_id,
    )
    return {
        "variables": {definition_id: key for key, definition_id in index["variables"].items()},
        "formulas": {definition_id: key for key, definition_id in index["formulas"].items()},
        "validation_rules": {definition_id: key for key, definition_id in index["validation_rules"].items()},
    }


def _from_internal_inheritance(
    *,
    db: Session,
    system_id: UUID,
    mother_subchild_id: Optional[UUID],
    internal: dict[str, Any],
) -> SubchildInheritanceV2:
    selected_ids = dict(internal.get("selected_ids") or {})
    calc_key_map = _calc_key_maps_from_surface(
        db=db,
        system_id=system_id,
        mother_subchild_id=mother_subchild_id,
    )

    def _map_ids(raw_ids: Iterable[object], key_map: dict[UUID, str]) -> list[str]:
        out: list[str] = []
        for raw_id in raw_ids:
            parsed = _coerce_uuid(raw_id)
            if parsed is None:
                continue
            out.append(key_map.get(parsed, str(parsed)))
        return out

    return SubchildInheritanceV2(
        profile_templates=str(internal.get("profile_items", "none")).lower(),
        glass_templates=str(internal.get("glass_items", "none")).lower(),
        material_templates=str(internal.get("other_material_items", "none")).lower(),
        remote_templates=str(internal.get("remote_items", "none")).lower(),
        calc_config={
            "variables": str(internal.get("calc_variables", "none")).lower(),
            "formulas": str(internal.get("calc_rules", "none")).lower(),
            "validation_rules": str(internal.get("derived_variables", "none")).lower(),
        },
        selected_ids={
            "profile_templates": list(selected_ids.get("profile_items", []) or []),
            "glass_templates": list(selected_ids.get("glass_items", []) or []),
            "material_templates": list(selected_ids.get("other_material_items", []) or []),
            "remote_templates": list(selected_ids.get("remote_items", []) or []),
            "calc_config": {
                "variables": _map_ids(
                    list(selected_ids.get("calc_variables", []) or []),
                    calc_key_map["variables"],
                ),
                "formulas": _map_ids(
                    list(selected_ids.get("calc_rules", []) or []),
                    calc_key_map["formulas"],
                ),
                "validation_rules": _map_ids(
                    list(selected_ids.get("derived_variables", []) or []),
                    calc_key_map["validation_rules"],
                ),
            },
        },
    )


def _local_patch_from_internal(internal: dict[str, list[dict[str, Any]]]) -> LocalDefinitionsPatchV2:
    def _as_add_ops(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{"op": "add", "value": dict(item)} for item in items]

    return LocalDefinitionsPatchV2(
        profile_templates=_as_add_ops(list(internal.get("profile_items", []) or [])),
        glass_templates=_as_add_ops(list(internal.get("glass_items", []) or [])),
        material_templates=_as_add_ops(list(internal.get("other_material_items", []) or [])),
        remote_templates=_as_add_ops(list(internal.get("remote_items", []) or [])),
        calc_config={
            "variables": [
                {"op": "add", "value": dict(item)}
                for item in list(internal.get("calc_variables", []) or [])
            ],
            "formulas": [
                {"op": "add", "value": dict(item)}
                for item in list(internal.get("calc_rules", []) or [])
            ],
            "validation_rules": [
                {"op": "add", "value": dict(item)}
                for item in list(internal.get("derived_variables", []) or [])
            ],
        },
    )


def _calc_config_from_effective(effective_by_bucket: dict[str, list[dict[str, Any]]]) -> VariantCalcConfigV2:
    variables = []
    for item in list(effective_by_bucket.get("calc_variables", []) or []):
        key = str(item.get("key") or "").strip()
        label = str(item.get("label") or key or "").strip()
        if not key or not label:
            continue
        variables.append(
            {
                "key": key,
                "label": label,
                "type": str(item.get("type") or "number"),
                "unit": item.get("unit"),
                "defaultValue": item.get("defaultValue"),
                "min": item.get("min"),
                "max": item.get("max"),
                "step": item.get("step"),
                "required": bool(item.get("required", False)),
            }
        )
    formulas = []
    for item in list(effective_by_bucket.get("calc_rules", []) or []):
        key = str(item.get("key") or "").strip()
        expression = str(item.get("expression") or "").strip()
        if not key or not expression:
            continue
        formulas.append(
            {
                "key": key,
                "expression": expression,
                "enabled": bool(item.get("enabled", True)),
                "description": item.get("description"),
            }
        )
    validation_rules = []
    for item in list(effective_by_bucket.get("derived_variables", []) or []):
        rule_id = str(item.get("id") or "").strip()
        message = str(item.get("message") or "").strip()
        if not rule_id or not message:
            continue
        validation_rules.append(
            {
                "id": rule_id,
                "scope": str(item.get("scope") or "system_variant"),
                "message": message,
                "severity": str(item.get("severity") or "error"),
                "expression": item.get("expression"),
                "meta": item.get("meta"),
            }
        )
    return VariantCalcConfigV2(
        variables=variables,
        formulas=formulas,
        validation_rules=validation_rules,
    )


def _serialize_calc_config_payload(calc_config: VariantCalcConfigV2) -> dict[str, Any]:
    return {
        "variables": [item.dict(exclude_none=True) for item in calc_config.variables],
        "formulas": [item.dict(exclude_none=True) for item in calc_config.formulas],
        "validation_rules": [item.dict(exclude_none=True) for item in calc_config.validation_rules],
    }


def _build_templates_from_effective(
    db: Session,
    *,
    subchild_id: UUID,
    effective_by_bucket: dict[str, list[dict[str, Any]]],
) -> SubchildTemplatesOutV2:
    profile_items = list(effective_by_bucket.get("profile_items", []) or [])
    glass_items = list(effective_by_bucket.get("glass_items", []) or [])
    material_items = list(effective_by_bucket.get("other_material_items", []) or [])
    remote_items = list(effective_by_bucket.get("remote_items", []) or [])

    profile_ids = {_coerce_uuid(item.get("profile_id")) for item in profile_items}
    glass_ids = {_coerce_uuid(item.get("glass_type_id")) for item in glass_items}
    material_ids = {_coerce_uuid(item.get("material_id")) for item in material_items}
    remote_ids = {_coerce_uuid(item.get("remote_id")) for item in remote_items}

    profiles = {
        row.id: ProfileOut.from_orm(row)
        for row in (
            db.query(Profile).filter(Profile.id.in_([pid for pid in profile_ids if pid is not None])).all()
            if profile_ids else []
        )
    }
    glasses = {
        row.id: GlassTypeOut.from_orm(row)
        for row in (
            db.query(GlassType).filter(GlassType.id.in_([gid for gid in glass_ids if gid is not None])).all()
            if glass_ids else []
        )
    }
    materials = {
        row.id: OtherMaterialOut.from_orm(row)
        for row in (
            db.query(OtherMaterial).filter(OtherMaterial.id.in_([mid for mid in material_ids if mid is not None])).all()
            if material_ids else []
        )
    }
    remotes = {
        row.id: RemoteOut.from_orm(row)
        for row in (
            db.query(Remote).filter(Remote.id.in_([rid for rid in remote_ids if rid is not None])).all()
            if remote_ids else []
        )
    }

    profile_templates: list[ProfileTemplateOutV2] = []
    for item in profile_items:
        definition_id = _coerce_uuid(item.get("definition_id"))
        profile_id = _coerce_uuid(item.get("profile_id"))
        if definition_id is None or profile_id is None or profile_id not in profiles:
            continue
        profile_templates.append(
            ProfileTemplateOutV2(
                id=definition_id,
                profile_id=profile_id,
                formula_cut_length=str(item.get("formula_cut_length") or ""),
                formula_cut_count=str(item.get("formula_cut_count") or ""),
                order_index=item.get("order_index"),
                profile=profiles[profile_id],
                source=_definition_to_source_meta(item=item, current_subchild_id=subchild_id),
            )
        )

    glass_templates: list[GlassTemplateOutV2] = []
    for item in glass_items:
        definition_id = _coerce_uuid(item.get("definition_id"))
        glass_id = _coerce_uuid(item.get("glass_type_id"))
        if definition_id is None or glass_id is None or glass_id not in glasses:
            continue
        glass_templates.append(
            GlassTemplateOutV2(
                id=definition_id,
                glass_type_id=glass_id,
                formula_width=str(item.get("formula_width") or ""),
                formula_height=str(item.get("formula_height") or ""),
                formula_count=str(item.get("formula_count") or ""),
                order_index=item.get("order_index"),
                glass_type=glasses[glass_id],
                source=_definition_to_source_meta(item=item, current_subchild_id=subchild_id),
            )
        )

    material_templates: list[MaterialTemplateOutV2] = []
    for item in material_items:
        definition_id = _coerce_uuid(item.get("definition_id"))
        material_id = _coerce_uuid(item.get("material_id"))
        if definition_id is None or material_id is None or material_id not in materials:
            continue
        material_templates.append(
            MaterialTemplateOutV2(
                id=definition_id,
                material_id=material_id,
                formula_quantity=str(item.get("formula_quantity") or ""),
                formula_cut_length=item.get("formula_cut_length"),
                formula_price=item.get("formula_price"),
                order_index=item.get("order_index"),
                material=materials[material_id],
                source=_definition_to_source_meta(item=item, current_subchild_id=subchild_id),
            )
        )

    remote_templates: list[RemoteTemplateOutV2] = []
    for item in remote_items:
        definition_id = _coerce_uuid(item.get("definition_id"))
        remote_id = _coerce_uuid(item.get("remote_id"))
        if definition_id is None or remote_id is None or remote_id not in remotes:
            continue
        remote_templates.append(
            RemoteTemplateOutV2(
                id=definition_id,
                remote_id=remote_id,
                order_index=item.get("order_index"),
                remote=remotes[remote_id],
                source=_definition_to_source_meta(item=item, current_subchild_id=subchild_id),
            )
        )

    return SubchildTemplatesOutV2(
        profile_templates=profile_templates,
        glass_templates=glass_templates,
        material_templates=material_templates,
        remote_templates=remote_templates,
    )


def _build_subchild_detail_v2(db: Session, *, subchild_id: UUID) -> SubchildDetailReadModelV2:
    try:
        surface = system_variant_crud.build_subchild_definition_surface(
            db,
            subchild_id=subchild_id,
        )
    except system_variant_crud.SubchildDefinitionConflictError as exc:
        raise LineageContractError(
            status_code=status.HTTP_409_CONFLICT,
            code=exc.code,
            message=exc.message,
            details=exc.details,
        ) from exc
    effective_by_bucket = dict(surface.get("effective_by_bucket") or {})
    templates = _build_templates_from_effective(
        db,
        subchild_id=subchild_id,
        effective_by_bucket=effective_by_bucket,
    )
    calc_config = _calc_config_from_effective(effective_by_bucket)
    system_id = _coerce_uuid(surface.get("system_id"))
    if system_id is None:
        raise ValueError("SYSTEM_NOT_FOUND")
    mother_subchild_id = _coerce_uuid(surface.get("mother_subchild_id"))
    inheritance = _from_internal_inheritance(
        db=db,
        system_id=system_id,
        mother_subchild_id=mother_subchild_id,
        internal=dict(surface.get("inheritance") or {}),
    )
    local_definitions = _local_patch_from_internal(
        dict(surface.get("local_definitions") or {}),
    )
    depth = int(surface.get("depth") or 0)
    child_count = int(surface.get("child_count") or 0)
    return SubchildDetailReadModelV2(
        subchild_id=subchild_id,
        system_id=system_id,
        mother_subchild_id=mother_subchild_id,
        name=str(surface.get("name") or ""),
        sort_index=int(surface.get("sort_index") or 0),
        depth=depth,
        is_terminal=child_count == 0,
        is_sellable=bool(surface.get("is_sellable", False)),
        child_count=child_count,
        depth_policy={
            "soft_limit": 6,
            "hard_limit": 9,
            "warning": depth >= 6,
            "blocked": depth >= 9,
        },
        templates=templates,
        calc_config=calc_config,
        inheritance=inheritance,
        local_definitions=local_definitions,
    )


def _build_subchild_templates_v2(db: Session, *, subchild_id: UUID) -> SubchildTemplatesReadModelV2:
    detail = _build_subchild_detail_v2(db, subchild_id=subchild_id)
    return SubchildTemplatesReadModelV2(
        subchild_id=detail.subchild_id,
        system_id=detail.system_id,
        mother_subchild_id=detail.mother_subchild_id,
        name=detail.name,
        sort_index=detail.sort_index,
        profile_templates=detail.templates.profile_templates,
        glass_templates=detail.templates.glass_templates,
        material_templates=detail.templates.material_templates,
        remote_templates=detail.templates.remote_templates,
    )


def _build_subchild_calc_config_v2(db: Session, *, subchild_id: UUID) -> SubchildCalcConfigReadModelV2:
    detail = _build_subchild_detail_v2(db, subchild_id=subchild_id)
    try:
        surface = system_variant_crud.build_subchild_definition_surface(db, subchild_id=subchild_id)
    except system_variant_crud.SubchildDefinitionConflictError as exc:
        raise LineageContractError(
            status_code=status.HTTP_409_CONFLICT,
            code=exc.code,
            message=exc.message,
            details=exc.details,
        ) from exc
    effective = dict(surface.get("effective_by_bucket") or {})

    depth_by_subchild: dict[UUID, int] = {
        subchild_id: detail.depth,
    }
    inherited_from: list[UUID] = []
    for bucket in ("calc_variables", "calc_rules", "derived_variables"):
        for item in list(effective.get(bucket, []) or []):
            source_subchild_id = _coerce_uuid(item.get("source_subchild_id"))
            if source_subchild_id is None or source_subchild_id == subchild_id:
                continue
            if source_subchild_id not in inherited_from:
                inherited_from.append(source_subchild_id)
            if source_subchild_id in depth_by_subchild:
                continue
            source_node = system_variant_crud.get_subchild_node(db, subchild_id=source_subchild_id)
            depth_by_subchild[source_subchild_id] = int(getattr(source_node, "depth", 0) or 0)

    source_index = {
        "variables": [],
        "formulas": [],
        "validation_rules": [],
    }

    for bucket, key_field, output_key in (
        ("calc_variables", "key", "variables"),
        ("calc_rules", "key", "formulas"),
        ("derived_variables", "id", "validation_rules"),
    ):
        for item in list(effective.get(bucket, []) or []):
            source_subchild_id = _coerce_uuid(item.get("source_subchild_id"))
            if source_subchild_id is None:
                source_subchild_id = subchild_id
            key_value = str(item.get(key_field) or "").strip()
            if not key_value:
                continue
            source_index[output_key].append(
                CalcConfigSourceItemV2(
                    key=key_value,
                    source=SourceMeta(
                        source_kind="local" if source_subchild_id == subchild_id else "inherited",
                        source_subchild_id=source_subchild_id,
                        editable=source_subchild_id == subchild_id,
                    ),
                    source_depth=int(depth_by_subchild.get(source_subchild_id, 0)),
                )
            )

    payload = _serialize_calc_config_payload(detail.calc_config)
    payload_digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return SubchildCalcConfigReadModelV2(
        subchild_id=detail.subchild_id,
        system_id=detail.system_id,
        mother_subchild_id=detail.mother_subchild_id,
        sort_index=detail.sort_index,
        depth=detail.depth,
        is_terminal=detail.is_terminal,
        is_sellable=detail.is_sellable,
        calc_config=detail.calc_config,
        source_index=source_index,
        provenance={
            "inherited_from": inherited_from,
            "local_source": detail.subchild_id,
            "payload_digest": payload_digest,
            "computed_at": datetime.now(tz=timezone.utc),
        },
    )


class _CompatModel:
    def __init__(self, data: dict[str, Any]):
        self._data = data
        for key, value in data.items():
            setattr(self, key, value)

    def dict(self) -> dict[str, Any]:
        return dict(self._data)


class _CompatCreatePayload:
    def __init__(
        self,
        *,
        name: str,
        is_sellable: bool,
        sort_index: Optional[int],
        inheritance: dict[str, Any],
        local_definitions: dict[str, Any],
    ):
        self.name = name
        self.is_sellable = is_sellable
        self.sort_index = sort_index
        self.inheritance = _CompatModel(inheritance)
        self.local_definitions = _CompatModel(local_definitions)


class _CompatUpdatePayload:
    def __init__(
        self,
        *,
        name: Optional[str],
        is_sellable: Optional[bool],
        sort_index: Optional[int],
        inheritance: Optional[dict[str, Any]],
        local_definitions: Optional[dict[str, Any]],
        expected_depth: Optional[int],
    ):
        self.name = name
        self.is_sellable = is_sellable
        self.sort_index = sort_index
        self.inheritance = _CompatModel(inheritance) if inheritance is not None else None
        self.local_definitions = _CompatModel(local_definitions) if local_definitions is not None else None
        self.expected_depth = expected_depth


def _resolve_internal_create_payload(
    *,
    db: Session,
    system_id: UUID,
    mother_subchild_id: Optional[UUID],
    request: SubchildCreateRequestV2,
) -> tuple[dict[str, Any], dict[str, Any]]:
    internal_local_definitions = _build_internal_local_definitions_from_full(
        profile_templates=request.profile_templates,
        glass_templates=request.glass_templates,
        material_templates=request.material_templates,
        remote_templates=request.remote_templates,
        calc_config=request.calc_config,
    )
    internal_local_definitions = _apply_local_definition_patches(
        current_internal=internal_local_definitions,
        patch=request.local_definitions,
    )
    calc_key_index = _build_visible_calc_indexes(
        db,
        system_id=system_id,
        mother_subchild_id=mother_subchild_id,
    )
    internal_inheritance = _to_internal_inheritance(
        inheritance=request.inheritance,
        calc_key_index=calc_key_index,
    )
    return internal_inheritance, internal_local_definitions


def _resolve_internal_update_payload(
    *,
    db: Session,
    subchild_id: UUID,
    request: SubchildUpdateRequestV2,
) -> tuple[Optional[dict[str, Any]], Optional[dict[str, Any]]]:
    surface = system_variant_crud.build_subchild_definition_surface(db, subchild_id=subchild_id)
    current_internal = {
        bucket: [dict(item) for item in list(surface.get("local_definitions", {}).get(bucket, []) or [])]
        for bucket in (
            "profile_items",
            "glass_items",
            "other_material_items",
            "remote_items",
            "calc_variables",
            "calc_rules",
            "derived_variables",
        )
    }
    current_inheritance = dict(surface.get("inheritance") or {})
    system_id = _coerce_uuid(surface.get("system_id"))
    mother_subchild_id = _coerce_uuid(surface.get("mother_subchild_id"))
    if system_id is None:
        raise ValueError("SYSTEM_NOT_FOUND")

    full_applied = False
    if request.profile_templates is not None:
        full_applied = True
        current_internal["profile_items"] = [
            _profile_write_to_item(item.dict(exclude_none=True), idx)
            for idx, item in enumerate(request.profile_templates)
        ]
    if request.glass_templates is not None:
        full_applied = True
        current_internal["glass_items"] = [
            _glass_write_to_item(item.dict(exclude_none=True), idx)
            for idx, item in enumerate(request.glass_templates)
        ]
    if request.material_templates is not None:
        full_applied = True
        current_internal["other_material_items"] = [
            _material_write_to_item(item.dict(exclude_none=True), idx)
            for idx, item in enumerate(request.material_templates)
        ]
    if request.remote_templates is not None:
        full_applied = True
        current_internal["remote_items"] = [
            _remote_write_to_item(item.dict(exclude_none=True), idx)
            for idx, item in enumerate(request.remote_templates)
        ]
    if request.calc_config is not None:
        full_applied = True
        current_internal["calc_variables"] = [
            _calc_var_to_item(item.dict(exclude_none=True))
            for item in request.calc_config.variables
        ]
        current_internal["calc_rules"] = [
            _calc_formula_to_item(item.dict(exclude_none=True))
            for item in request.calc_config.formulas
        ]
        current_internal["derived_variables"] = [
            _calc_validation_to_item(item.dict(exclude_none=True))
            for item in request.calc_config.validation_rules
        ]

    if request.local_definitions is not None:
        current_internal = _apply_local_definition_patches(
            current_internal=current_internal,
            patch=request.local_definitions,
        )

    next_inheritance = current_inheritance
    if request.inheritance is not None:
        calc_key_index = _build_visible_calc_indexes(
            db,
            system_id=system_id,
            mother_subchild_id=mother_subchild_id,
        )
        next_inheritance = _to_internal_inheritance(
            inheritance=request.inheritance,
            calc_key_index=calc_key_index,
        )

    if not full_applied and request.local_definitions is None and request.inheritance is None:
        return None, None
    return next_inheritance, current_internal


@router.get(
    "/systems/{system_id}/subchildren",
    response_model=list[SubchildSummaryReadModel],
)
def list_system_subchildren(
    system_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    try:
        return CatalogBrowseService(db).list_system_subchildren_summary(
            system_id=system_id,
            actor=current_user,
        )
    except CatalogBrowseContractError as exc:
        return _build_catalog_contract_error_response(exc)


@router.get(
    "/subchildren/{subchild_id}/subchildren",
    response_model=list[SubchildSummaryReadModel],
)
def list_subchild_children(
    subchild_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    try:
        return CatalogBrowseService(db).list_subchild_children_summary(
            subchild_id=subchild_id,
            actor=current_user,
        )
    except CatalogBrowseContractError as exc:
        return _build_catalog_contract_error_response(exc)


@router.get(
    "/systems/{system_id}/subchildren/tree",
    response_model=SubchildTreeResponseV2,
)
def get_subchild_tree(
    system_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    browse = CatalogBrowseService(db)
    try:
        roots = browse.list_system_subchildren_summary(system_id=system_id, actor=current_user)
        queue = list(roots)
        nodes: list[SubchildTreeNodeV2] = []
        while queue:
            current = queue.pop(0)
            nodes.append(
                SubchildTreeNodeV2(
                    subchild_id=current.subchild_id,
                    mother_subchild_id=current.mother_subchild_id,
                    name=current.name,
                    sort_index=current.sort_index,
                    depth=current.depth,
                    child_count=current.child_count,
                    is_terminal=current.is_terminal,
                    is_sellable=current.is_sellable,
                )
            )
            if current.child_count <= 0:
                continue
            children = browse.list_subchild_children_summary(
                subchild_id=current.subchild_id,
                actor=current_user,
            )
            queue.extend(children)
        return SubchildTreeResponseV2(system_id=system_id, nodes=nodes)
    except CatalogBrowseContractError as exc:
        return _build_catalog_contract_error_response(exc)


@router.post(
    "/systems/{system_id}/subchildren",
    response_model=SubchildDetailReadModelV2,
    status_code=status.HTTP_201_CREATED,
)
def create_root_subchild(
    system_id: UUID,
    payload: SubchildCreateRequestV2,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    service = LineageResolutionService(db)
    try:
        internal_inheritance, internal_local_definitions = _resolve_internal_create_payload(
            db=db,
            system_id=system_id,
            mother_subchild_id=None,
            request=payload,
        )
        created = service.create_subchild(
            system_id=system_id,
            mother_subchild_id=None,
            payload=_CompatCreatePayload(
                name=payload.name,
                is_sellable=payload.is_sellable,
                sort_index=payload.sort_index,
                inheritance=internal_inheritance,
                local_definitions=internal_local_definitions,
            ),
            actor=current_user,
            idempotency_key=idempotency_key,
        )
        subchild_id = _coerce_uuid(getattr(created, "subchild_id", None))
        if subchild_id is None:
            raise HTTPException(status_code=500, detail="subchild_id missing after create")
        return _build_subchild_detail_v2(db, subchild_id=subchild_id)
    except LineageContractError as exc:
        return _build_lineage_contract_error_response(exc)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post(
    "/subchildren/{mother_subchild_id}/subchildren",
    response_model=SubchildDetailReadModelV2,
    status_code=status.HTTP_201_CREATED,
)
def create_child_subchild(
    mother_subchild_id: UUID,
    payload: SubchildCreateRequestV2,
    idempotency_key: str | None = Header(None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    service = LineageResolutionService(db)
    try:
        mother_surface = system_variant_crud.build_subchild_definition_surface(
            db,
            subchild_id=mother_subchild_id,
        )
        system_id = _coerce_uuid(mother_surface.get("system_id"))
        if system_id is None:
            raise LineageContractError(
                status_code=409,
                code="SUBCHILD_CONTEXT_INVALID",
                message="Subchild context could not be resolved.",
                details={"subchild_id": str(mother_subchild_id)},
            )
        internal_inheritance, internal_local_definitions = _resolve_internal_create_payload(
            db=db,
            system_id=system_id,
            mother_subchild_id=mother_subchild_id,
            request=payload,
        )
        created = service.create_subchild(
            system_id=None,
            mother_subchild_id=mother_subchild_id,
            payload=_CompatCreatePayload(
                name=payload.name,
                is_sellable=payload.is_sellable,
                sort_index=payload.sort_index,
                inheritance=internal_inheritance,
                local_definitions=internal_local_definitions,
            ),
            actor=current_user,
            idempotency_key=idempotency_key,
        )
        subchild_id = _coerce_uuid(getattr(created, "subchild_id", None))
        if subchild_id is None:
            raise HTTPException(status_code=500, detail="subchild_id missing after create")
        return _build_subchild_detail_v2(db, subchild_id=subchild_id)
    except LineageContractError as exc:
        return _build_lineage_contract_error_response(exc)


@router.get(
    "/subchildren/{subchild_id}",
    response_model=SubchildDetailReadModelV2,
)
def get_subchild_detail(
    subchild_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    del current_user
    try:
        return _build_subchild_detail_v2(db, subchild_id=subchild_id)
    except LineageContractError as exc:
        return _build_lineage_contract_error_response(exc)
    except ValueError:
        raise HTTPException(status_code=404, detail="Subchild not found")


@router.patch(
    "/subchildren/{subchild_id}",
    response_model=SubchildDetailReadModelV2,
)
def patch_subchild(
    subchild_id: UUID,
    payload: SubchildUpdateRequestV2,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    service = LineageResolutionService(db)
    try:
        inheritance_payload, local_definitions_payload = _resolve_internal_update_payload(
            db=db,
            subchild_id=subchild_id,
            request=payload,
        )
        service.update_subchild(
            subchild_id=subchild_id,
            payload=_CompatUpdatePayload(
                name=payload.name,
                is_sellable=payload.is_sellable,
                sort_index=payload.sort_index,
                inheritance=inheritance_payload,
                local_definitions=local_definitions_payload,
                expected_depth=payload.expected_depth,
            ),
            actor=current_user,
        )
        return _build_subchild_detail_v2(db, subchild_id=subchild_id)
    except LineageContractError as exc:
        return _build_lineage_contract_error_response(exc)


@router.delete(
    "/subchildren/{subchild_id}",
    response_model=SubchildDeleteResultV2,
    dependencies=[Depends(get_current_admin)],
)
def delete_subchild(
    subchild_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    child_count = system_variant_crud.count_children(db, subchild_id=subchild_id)
    if child_count > 0:
        return _build_contract_error_response(
            status_code=409,
            code="SUBCHILD_HAS_CHILDREN",
            message="Only terminal subchildren can be deleted.",
            details={"subchild_id": str(subchild_id), "child_count": child_count},
        )
    service = LineageResolutionService(db)
    node = system_variant_crud.get_subchild_node(db, subchild_id=subchild_id)
    if node is None:
        raise HTTPException(status_code=404, detail="Subchild not found")
    current_revision = max(
        int(getattr(node, "revision", 0) or 0),
        int(getattr(getattr(node, "legacy_system_variant", None), "lineage_revision", 0) or 0),
        1,
    )
    try:
        result = service.update_lineage_node(
            lineage_node_id=subchild_id,
            payload=CanonicalNodeUpdateRequest(
                lineage_revision=current_revision,
                archive_state="archived",
            ),
            actor=current_user,
        )
    except LineageContractError as exc:
        return _build_lineage_contract_error_response(exc)
    return SubchildDeleteResultV2(
        subchild_id=subchild_id,
        archived=True,
        revision=int(getattr(result, "lineage_revision", current_revision)),
        impacted_descendants=[],
    )


@router.get(
    "/subchildren/{subchild_id}/templates",
    response_model=SubchildTemplatesReadModelV2,
)
def get_subchild_templates(
    subchild_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    del current_user
    try:
        return _build_subchild_templates_v2(db, subchild_id=subchild_id)
    except LineageContractError as exc:
        return _build_lineage_contract_error_response(exc)
    except ValueError:
        raise HTTPException(status_code=404, detail="Subchild not found")


@router.put(
    "/subchildren/{subchild_id}/templates",
    response_model=SubchildTemplatesReadModelV2,
)
def put_subchild_templates(
    subchild_id: UUID,
    payload: PutSubchildTemplatesRequestV2,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    update_payload = SubchildUpdateRequestV2(
        profile_templates=payload.profile_templates,
        glass_templates=payload.glass_templates,
        material_templates=payload.material_templates,
        remote_templates=payload.remote_templates,
        inheritance=payload.inheritance,
        local_definitions=payload.local_definitions,
    )
    patched = patch_subchild(
        subchild_id=subchild_id,
        payload=update_payload,
        db=db,
        current_user=current_user,
    )
    if isinstance(patched, JSONResponse):
        return patched
    return SubchildTemplatesReadModelV2(
        subchild_id=patched.subchild_id,
        system_id=patched.system_id,
        mother_subchild_id=patched.mother_subchild_id,
        name=patched.name,
        sort_index=patched.sort_index,
        profile_templates=patched.templates.profile_templates,
        glass_templates=patched.templates.glass_templates,
        material_templates=patched.templates.material_templates,
        remote_templates=patched.templates.remote_templates,
    )


@router.put(
    "/subchildren/{subchild_id}/sort-index",
    response_model=SubchildDetailReadModelV2,
)
def put_subchild_sort_index(
    subchild_id: UUID,
    payload: PutSubchildSortIndexRequestV2,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    update_payload = SubchildUpdateRequestV2(
        sort_index=payload.sort_index,
    )
    return patch_subchild(
        subchild_id=subchild_id,
        payload=update_payload,
        db=db,
        current_user=current_user,
    )


@router.get(
    "/subchildren/{subchild_id}/calc-config",
    response_model=SubchildCalcConfigReadModelV2,
)
def get_subchild_calc_config(
    subchild_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    del current_user
    try:
        return _build_subchild_calc_config_v2(db, subchild_id=subchild_id)
    except LineageContractError as exc:
        return _build_lineage_contract_error_response(exc)
    except ValueError:
        raise HTTPException(status_code=404, detail="Subchild not found")


@router.put(
    "/subchildren/{subchild_id}/calc-config",
    response_model=SubchildCalcConfigReadModelV2,
)
def put_subchild_calc_config(
    subchild_id: UUID,
    payload: PutSubchildCalcConfigRequestV2,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    update_payload = SubchildUpdateRequestV2(
        calc_config=payload.calc_config,
        inheritance=payload.inheritance,
        local_definitions=payload.local_definitions,
    )
    patched = patch_subchild(
        subchild_id=subchild_id,
        payload=update_payload,
        db=db,
        current_user=current_user,
    )
    if isinstance(patched, JSONResponse):
        return patched
    return _build_subchild_calc_config_v2(db, subchild_id=subchild_id)


@router.get(
    "/subchildren/{subchild_id}/effective",
    response_model=Dict[str, Any],
)
def get_subchild_effective(
    subchild_id: UUID,
    include: List[str] = Query(default=["formulas", "materials", "relations", "pricing_inputs"]),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    del current_user
    node = system_variant_crud.get_subchild_node(db, subchild_id=subchild_id)
    if node is None:
        raise HTTPException(status_code=404, detail="Subchild not found")
    system_variant_id = _coerce_uuid(getattr(node, "legacy_system_variant_id", None))
    if system_variant_id is None:
        raise HTTPException(status_code=409, detail="Subchild context invalid")
    current_revision = int(getattr(getattr(node, "legacy_system_variant", None), "lineage_revision", 0) or 0)
    current_revision = max(current_revision, 1)
    service = LineageResolutionService(db)
    try:
        result = service.resolve_effective_leaf(
            lineage_node_id=subchild_id,
            payload=LeafEffectiveReadRequest(
                system_variant_id=system_variant_id,
                expected_lineage_revision=current_revision,
                include=include,
                strict_depth_guard=True,
            ),
            actor=current_user,
        )
        data = result.dict()
        if isinstance(data.get("resolved_leaf"), dict):
            data["resolved_leaf"].pop("lineage_path", None)
        return data
    except LineageContractError as exc:
        return _build_lineage_contract_error_response(exc)


@router.get(
    "/subchildren/{subchild_id}/provenance",
    response_model=LeafProvenanceReadModel,
)
def get_subchild_provenance(
    subchild_id: UUID,
    include_archived_layers: bool = Query(False),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    del current_user
    node = system_variant_crud.get_subchild_node(db, subchild_id=subchild_id)
    if node is None:
        raise HTTPException(status_code=404, detail="Subchild not found")
    system_variant_id = _coerce_uuid(getattr(node, "legacy_system_variant_id", None))
    if system_variant_id is None:
        raise HTTPException(status_code=409, detail="Subchild context invalid")
    current_revision = int(getattr(getattr(node, "legacy_system_variant", None), "lineage_revision", 0) or 0)
    current_revision = max(current_revision, 1)
    service = LineageResolutionService(db)
    try:
        return service.read_leaf_provenance(
            lineage_node_id=subchild_id,
            payload=LeafProvenanceReadRequest(
                system_variant_id=system_variant_id,
                expected_lineage_revision=current_revision,
                include_archived_layers=include_archived_layers,
            ),
            actor=current_user,
        )
    except LineageContractError as exc:
        return _build_lineage_contract_error_response(exc)


@router.get(
    "/subchildren/{subchild_id}/sellable-surface",
    response_model=SellableSurfaceReadModel,
)
def get_sellable_surface(
    subchild_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    service = TerminalCandidateService(db)
    try:
        return service.build_sellable_surface(
            subchild_id=subchild_id,
            actor=current_user,
        )
    except CatalogBrowseContractError as exc:
        return _build_catalog_contract_error_response(exc)
    except LineageContractError as exc:
        return _build_lineage_contract_error_response(exc)
