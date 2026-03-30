from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session, selectinload

from app.core.config import settings
from app.models.cart import CartSystem
from app.models.system_glass_template import SystemGlassTemplate
from app.models.system_material_template import SystemMaterialTemplate
from app.models.system_profile_template import SystemProfileTemplate
from app.models.system_remote_template import SystemRemoteTemplate
from app.schemas.cart import (
    DealerInclusionConfigIn,
    DealerInclusionConfigOut,
    DealerInclusionSelectableItemOut,
    DealerCartSystemInclusionUpdateIn,
    DealerSystemInclusionOptionsOut,
    DealerSystemInclusionSelectableItemsOut,
    DealerSystemRequirementIn,
    InclusionCategories,
    InclusionConfig,
    SystemRequirement,
)


_DEFAULT_INCLUSION_CATEGORIES = InclusionCategories().dict()


def _raise_excluded_token_invalid(tokens: list[str]) -> None:
    raise HTTPException(
        status_code=422,
        detail={
            "error_code": "LINEAGE_INVARIANT_VIOLATION",
            "message": "Invalid excluded token set.",
            "details": {
                "reason_code": "EXCLUDED_TOKEN_INVALID",
                "tokens": list(tokens),
            },
            "retryable": False,
        },
    )


@dataclass(frozen=True)
class DealerInclusionTemplateGroup:
    label: str
    template_ids: tuple[UUID, ...]
    selection_tokens: tuple[str, ...]


@dataclass(frozen=True)
class DealerInclusionUniverse:
    groups_by_category: dict[str, list[DealerInclusionTemplateGroup]]
    token_to_template_id: dict[str, UUID]
    template_id_to_token: dict[UUID, str]


def _selection_token(*, category: str, template_id: UUID) -> str:
    raw = f"{category}:{template_id}"
    digest = hmac.new(
        str(getattr(settings, "SECRET_KEY", "") or "").encode("utf-8"),
        raw.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()[:24]
    return f"inc_{digest}"


def _template_label(*, category: str, row: Any) -> str:
    if category == "profiles":
        return str(getattr(getattr(row, "profile", None), "profil_isim", "") or "Profil")
    if category == "glass":
        return str(getattr(getattr(row, "glass_type", None), "cam_isim", "") or "Cam")
    if category == "materials":
        base_label = str(
            getattr(getattr(row, "material", None), "diger_malzeme_isim", "") or "Malzeme"
        )
        variant_key = str(getattr(row, "piece_length_mm", "") or "").strip()
        if variant_key:
            return f"{base_label} ({variant_key} mm)"
        return base_label
    if category == "remotes":
        return str(getattr(getattr(row, "remote", None), "kumanda_isim", "") or "Kumanda")
    return "Kalem"


def _build_category_groups(*, category: str, rows: list[Any]) -> list[DealerInclusionTemplateGroup]:
    grouped: dict[str, list[Any]] = {}
    for row in rows:
        label = _template_label(category=category, row=row)
        grouped.setdefault(label, []).append(row)

    out: list[DealerInclusionTemplateGroup] = []
    for label, group_rows in sorted(grouped.items(), key=lambda row: row[0].lower()):
        ordered_rows = sorted(
            group_rows,
            key=lambda row: (
                int(getattr(row, "order_index", 0) or 0),
                str(getattr(row, "id", "")),
            ),
        )
        template_ids = tuple(UUID(str(row.id)) for row in ordered_rows)
        selection_tokens = tuple(
            _selection_token(category=category, template_id=template_id)
            for template_id in template_ids
        )
        out.append(
            DealerInclusionTemplateGroup(
                label=label,
                template_ids=template_ids,
                selection_tokens=selection_tokens,
            )
        )
    return out


def build_dealer_inclusion_universe(
    db: Session,
    *,
    system_variant_id: UUID,
) -> DealerInclusionUniverse:
    profile_rows = (
        db.query(SystemProfileTemplate)
        .options(selectinload(SystemProfileTemplate.profile))
        .filter(SystemProfileTemplate.system_variant_id == system_variant_id)
        .all()
    )
    glass_rows = (
        db.query(SystemGlassTemplate)
        .options(selectinload(SystemGlassTemplate.glass_type))
        .filter(SystemGlassTemplate.system_variant_id == system_variant_id)
        .all()
    )
    material_rows = (
        db.query(SystemMaterialTemplate)
        .options(selectinload(SystemMaterialTemplate.material))
        .filter(SystemMaterialTemplate.system_variant_id == system_variant_id)
        .all()
    )
    remote_rows = (
        db.query(SystemRemoteTemplate)
        .options(selectinload(SystemRemoteTemplate.remote))
        .filter(SystemRemoteTemplate.system_variant_id == system_variant_id)
        .all()
    )

    groups_by_category = {
        "profiles": _build_category_groups(category="profiles", rows=profile_rows),
        "glass": _build_category_groups(category="glass", rows=glass_rows),
        "materials": _build_category_groups(category="materials", rows=material_rows),
        "remotes": _build_category_groups(category="remotes", rows=remote_rows),
    }
    token_to_template_id: dict[str, UUID] = {}
    template_id_to_token: dict[UUID, str] = {}
    for groups in groups_by_category.values():
        for group in groups:
            for template_id, token in zip(group.template_ids, group.selection_tokens):
                token_to_template_id[token] = template_id
                template_id_to_token[template_id] = token
    return DealerInclusionUniverse(
        groups_by_category=groups_by_category,
        token_to_template_id=token_to_template_id,
        template_id_to_token=template_id_to_token,
    )


def _normalized_internal_inclusion_config(value: Any) -> InclusionConfig | None:
    if value in (None, "", {}):
        return None
    if isinstance(value, InclusionConfig):
        return value
    return InclusionConfig.parse_obj(value)


def build_dealer_inclusion_config_out(
    db: Session,
    *,
    system_variant_id: UUID,
    inclusion_config: Any,
) -> DealerInclusionConfigOut | None:
    normalized = _normalized_internal_inclusion_config(inclusion_config)
    if normalized is None:
        return None

    universe = build_dealer_inclusion_universe(db, system_variant_id=system_variant_id)
    excluded_tokens: list[str] = []
    for raw_item in normalized.excluded_items:
        token = universe.template_id_to_token.get(UUID(str(raw_item)))
        if token is not None:
            excluded_tokens.append(token)

    return DealerInclusionConfigOut(
        categories=normalized.categories,
        preset=normalized.preset,
        excluded_items=excluded_tokens,
    )


def build_dealer_inclusion_options_out(
    db: Session,
    *,
    system_variant_id: UUID,
    inclusion_config: Any,
) -> DealerSystemInclusionOptionsOut:
    normalized = _normalized_internal_inclusion_config(inclusion_config)
    categories = (
        normalized.categories.dict()
        if normalized is not None
        else dict(_DEFAULT_INCLUSION_CATEGORIES)
    )
    excluded_items = {
        str(item)
        for item in (
            normalized.excluded_items if normalized is not None else []
        )
    }
    universe = build_dealer_inclusion_universe(db, system_variant_id=system_variant_id)

    def _serialize_category(category: str) -> list[DealerInclusionSelectableItemOut]:
        out: list[DealerInclusionSelectableItemOut] = []
        for group in universe.groups_by_category.get(category, []):
            excluded_tokens = [
                token
                for template_id, token in zip(group.template_ids, group.selection_tokens)
                if str(template_id) in excluded_items
            ]
            included_count = (
                0
                if not categories.get(category, True)
                else len(group.template_ids) - len(excluded_tokens)
            )
            out.append(
                DealerInclusionSelectableItemOut(
                    label=group.label,
                    total_count=len(group.template_ids),
                    included_count=max(included_count, 0),
                    selection_tokens=list(group.selection_tokens),
                    excluded_tokens=excluded_tokens,
                )
            )
        return out

    return DealerSystemInclusionOptionsOut(
        categories=InclusionCategories.parse_obj(categories),
        selectable_items=DealerSystemInclusionSelectableItemsOut(
            profiles=_serialize_category("profiles"),
            glass=_serialize_category("glass"),
            materials=_serialize_category("materials"),
            remotes=_serialize_category("remotes"),
        ),
    )


def resolve_dealer_inclusion_config_for_write(
    db: Session,
    *,
    system_variant_id: UUID,
    inclusion_config: DealerInclusionConfigIn | dict[str, Any] | None,
) -> InclusionConfig | None:
    if inclusion_config in (None, "", {}):
        return None
    payload = (
        inclusion_config
        if isinstance(inclusion_config, DealerInclusionConfigIn)
        else DealerInclusionConfigIn.parse_obj(inclusion_config)
    )
    universe = build_dealer_inclusion_universe(db, system_variant_id=system_variant_id)

    resolved_template_ids: list[UUID] = []
    seen: set[UUID] = set()
    invalid_items: list[str] = []
    for raw_item in payload.excluded_items:
        cleaned = str(raw_item or "").strip()
        if not cleaned:
            continue
        template_id = universe.token_to_template_id.get(cleaned)
        if template_id is None:
            try:
                candidate = UUID(cleaned)
            except ValueError:
                invalid_items.append(cleaned)
                continue
            if candidate not in universe.template_id_to_token:
                invalid_items.append(cleaned)
                continue
            template_id = candidate
        if template_id in seen:
            continue
        seen.add(template_id)
        resolved_template_ids.append(template_id)

    if invalid_items:
        _raise_excluded_token_invalid(sorted(dict.fromkeys(invalid_items)))

    return InclusionConfig(
        categories=payload.categories,
        preset=payload.preset,
        excluded_items=resolved_template_ids,
    )


def resolve_dealer_inclusion_config_for_project_system_write(
    db: Session,
    *,
    cart_system_id: UUID,
    inclusion_config: DealerInclusionConfigIn | dict[str, Any] | None,
) -> InclusionConfig | None:
    project_system = (
        db.query(CartSystem.system_variant_id)
        .filter(CartSystem.id == cart_system_id)
        .first()
    )
    if project_system is None:
        raise ValueError("Cart system not found")
    return resolve_dealer_inclusion_config_for_write(
        db,
        system_variant_id=project_system.system_variant_id,
        inclusion_config=inclusion_config,
    )


def materialize_dealer_system_requirement_for_write(
    db: Session,
    *,
    payload: DealerSystemRequirementIn,
) -> SystemRequirement:
    data = payload.dict(exclude_unset=True)
    data["inclusion_config"] = resolve_dealer_inclusion_config_for_write(
        db,
        system_variant_id=payload.system_variant_id,
        inclusion_config=payload.inclusion_config,
    )
    return SystemRequirement.parse_obj(data)


def materialize_dealer_system_inclusion_update_for_write(
    db: Session,
    *,
    cart_system_id: UUID,
    payload: DealerCartSystemInclusionUpdateIn,
) -> InclusionConfig | None:
    return resolve_dealer_inclusion_config_for_project_system_write(
        db,
        cart_system_id=cart_system_id,
        inclusion_config=payload.inclusion_config,
    )
