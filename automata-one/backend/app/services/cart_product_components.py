from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi.encoders import jsonable_encoder
from pydantic import BaseModel, ValidationError

from app.models.product import Product
from app.schemas.cart_component_metadata import (
    PROJECT_PRODUCT_METADATA_SCHEMA_VERSION,
    CartProductBehaviorSnapshot,
    CartProductMetadataIn,
    CartProductMetadataOut,
)


COMPONENT_SOURCE_TYPES = {"profile", "glass_type", "other_material", "remote"}
_METADATA_ALLOWED_FIELDS_BY_SOURCE = {
    "profile": {
        "schema_version",
        "source_type",
        "behavior_snapshot",
        "cut_length_mm",
        "cut_count",
        "total_weight_kg",
        "profile_unit_weight",
        "is_painted",
        "profile_color_id",
        "profile_color_text",
        "pdf",
    },
    "glass_type": {
        "schema_version",
        "source_type",
        "behavior_snapshot",
        "width_mm",
        "height_mm",
        "count",
        "area_m2",
        "glass_color_id_1",
        "glass_color_1",
        "glass_color_id_2",
        "glass_color_2",
        "pdf",
    },
    "other_material": {
        "schema_version",
        "source_type",
        "behavior_snapshot",
        "count",
        "variant_key",
        "cut_length_mm",
        "width_mm",
        "height_mm",
        "area_m2",
        "pdf",
    },
    "remote": {
        "schema_version",
        "source_type",
        "behavior_snapshot",
        "count",
        "pdf",
    },
}


def _to_decimal(value: object, default: str = "0") -> Decimal:
    if value is None:
        return Decimal(default)
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(default)


def _metadata_error_message(exc: ValidationError) -> str:
    issue = exc.errors()[0]
    location = ".".join(str(part) for part in issue.get("loc") or [])
    message = str(issue.get("msg") or "invalid metadata")
    if location:
        return f"metadata.{location} {message}"
    return f"metadata {message}"


def _metadata_payload_to_dict(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if isinstance(value, BaseModel):
        data = value.dict(exclude_unset=True, exclude_none=True)
        return data or None
    if not isinstance(value, dict):
        raise ValueError("metadata must be an object")
    return dict(value) or None


def _normalize_variant_key(value: object) -> str | None:
    if value in (None, ""):
        return None
    try:
        numeric = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        cleaned = str(value).strip()
        return cleaned or None
    if numeric == numeric.to_integral_value():
        return str(int(numeric))
    normalized = format(numeric.normalize(), "f")
    return normalized.rstrip("0").rstrip(".") or "0"


def _derive_behavior_from_legacy_payload(
    *,
    source_type: str,
    payload: dict[str, Any],
) -> str:
    if source_type == "profile":
        return "variant_count"
    if source_type == "glass_type":
        return "area"
    if source_type == "remote":
        return "count"
    if payload.get("variant_key") not in (None, ""):
        return "variant_count"
    if payload.get("cut_length_mm") is not None:
        return "length"
    if payload.get("width_mm") is not None and payload.get("height_mm") is not None:
        return "area"
    return "count"


def _derive_behavior_snapshot(
    *,
    source_type: str,
    payload: dict[str, Any],
) -> CartProductBehaviorSnapshot:
    explicit_snapshot = payload.get("behavior_snapshot")
    if explicit_snapshot is not None:
        snapshot = (
            explicit_snapshot
            if isinstance(explicit_snapshot, CartProductBehaviorSnapshot)
            else CartProductBehaviorSnapshot.parse_obj(explicit_snapshot)
        )
    else:
        behavior = _derive_behavior_from_legacy_payload(source_type=source_type, payload=payload)
        snapshot_payload: dict[str, Any] = {"behavior": behavior}
        if behavior == "variant_count":
            snapshot_payload["variant_key"] = _normalize_variant_key(
                payload.get("variant_key", payload.get("cut_length_mm"))
            )
        elif behavior == "length":
            snapshot_payload["length_mm"] = payload.get("cut_length_mm")
        elif behavior == "area":
            snapshot_payload["width_mm"] = payload.get("width_mm")
            snapshot_payload["height_mm"] = payload.get("height_mm")
            snapshot_payload["count"] = payload.get("count")
        elif payload.get("count") is not None:
            snapshot_payload["count"] = payload.get("count")
        snapshot = CartProductBehaviorSnapshot.parse_obj(snapshot_payload)

    if source_type == "profile" and snapshot.behavior != "variant_count":
        raise ValueError("metadata.behavior_snapshot.behavior must be 'variant_count' for profile products")
    if source_type == "glass_type" and snapshot.behavior != "area":
        raise ValueError("metadata.behavior_snapshot.behavior must be 'area' for glass products")
    if source_type == "remote" and snapshot.behavior != "count":
        raise ValueError("metadata.behavior_snapshot.behavior must be 'count' for remote products")
    if source_type == "other_material" and snapshot.behavior not in {"count", "variant_count", "length", "area"}:
        raise ValueError("metadata.behavior_snapshot.behavior is not supported for other_material products")
    return snapshot


def _legacy_fields_from_behavior_snapshot(
    *,
    source_type: str,
    payload: dict[str, Any],
    snapshot: CartProductBehaviorSnapshot,
) -> dict[str, Any]:
    legacy: dict[str, Any] = {}

    if source_type == "profile":
        variant_key = _normalize_variant_key(snapshot.variant_key)
        if variant_key is not None:
            try:
                legacy["cut_length_mm"] = Decimal(variant_key)
            except (InvalidOperation, TypeError, ValueError) as exc:
                raise ValueError(
                    "metadata.behavior_snapshot.variant_key must be numeric for profile products"
                ) from exc
        for field_name in (
            "cut_count",
            "total_weight_kg",
            "profile_unit_weight",
            "is_painted",
            "profile_color_id",
            "profile_color_text",
        ):
            if payload.get(field_name) is not None:
                legacy[field_name] = payload.get(field_name)
        return legacy

    if source_type == "glass_type":
        if snapshot.width_mm is not None:
            legacy["width_mm"] = snapshot.width_mm
        if snapshot.height_mm is not None:
            legacy["height_mm"] = snapshot.height_mm
        if snapshot.count is not None:
            legacy["count"] = snapshot.count
        explicit_area_m2 = payload.get("area_m2")
        if explicit_area_m2 is not None:
            legacy["area_m2"] = explicit_area_m2
        elif snapshot.width_mm is not None and snapshot.height_mm is not None:
            legacy["area_m2"] = (
                (Decimal(str(snapshot.width_mm)) / Decimal("1000"))
                * (Decimal(str(snapshot.height_mm)) / Decimal("1000"))
            )
        for field_name in ("glass_color_id_1", "glass_color_1", "glass_color_id_2", "glass_color_2"):
            if payload.get(field_name) is not None:
                legacy[field_name] = payload.get(field_name)
        return legacy

    if source_type == "other_material":
        if snapshot.behavior == "count":
            if snapshot.count is not None:
                legacy["count"] = snapshot.count
        elif snapshot.behavior == "variant_count":
            if snapshot.variant_key is not None:
                legacy["variant_key"] = snapshot.variant_key
        elif snapshot.behavior == "length":
            if snapshot.length_mm is not None:
                legacy["cut_length_mm"] = snapshot.length_mm
        elif snapshot.behavior == "area":
            if snapshot.width_mm is not None:
                legacy["width_mm"] = snapshot.width_mm
            if snapshot.height_mm is not None:
                legacy["height_mm"] = snapshot.height_mm
            if snapshot.count is not None:
                legacy["count"] = snapshot.count
            explicit_area_m2 = payload.get("area_m2")
            if explicit_area_m2 is not None:
                legacy["area_m2"] = explicit_area_m2
            elif snapshot.width_mm is not None and snapshot.height_mm is not None:
                legacy["area_m2"] = (
                    (Decimal(str(snapshot.width_mm)) / Decimal("1000"))
                    * (Decimal(str(snapshot.height_mm)) / Decimal("1000"))
                )
        return legacy

    if source_type == "remote":
        if snapshot.count is not None:
            legacy["count"] = snapshot.count
        return legacy

    return legacy


def build_project_product_metadata_view(
    value: Any,
    *,
    product: Product | None = None,
    source_type: str | None = None,
) -> dict[str, Any] | None:
    payload = _metadata_payload_to_dict(value)
    if payload is None:
        return None

    expected_source_type = str(source_type or getattr(product, "source_type", "") or "").strip()
    if expected_source_type not in COMPONENT_SOURCE_TYPES:
        raise ValueError("metadata is only supported for component source products")

    try:
        parsed = CartProductMetadataIn.parse_obj(payload)
    except ValidationError as exc:
        raise ValueError(_metadata_error_message(exc))

    normalized = parsed.dict(exclude_none=True)
    incoming_source_type = normalized.get("source_type")
    if incoming_source_type not in (None, expected_source_type):
        raise ValueError(f"metadata.source_type must be '{expected_source_type}'")

    behavior_snapshot = _derive_behavior_snapshot(
        source_type=expected_source_type,
        payload=normalized,
    )
    normalized.update(
        _legacy_fields_from_behavior_snapshot(
            source_type=expected_source_type,
            payload=normalized,
            snapshot=behavior_snapshot,
        )
    )
    normalized["behavior_snapshot"] = behavior_snapshot.dict(exclude_none=True)
    normalized["schema_version"] = PROJECT_PRODUCT_METADATA_SCHEMA_VERSION
    normalized["source_type"] = expected_source_type
    _validate_allowed_metadata_fields(source_type=expected_source_type, payload=normalized)

    try:
        canonical = CartProductMetadataOut.parse_obj(normalized)
    except ValidationError as exc:
        raise ValueError(_metadata_error_message(exc))
    return canonical.dict(exclude_none=True)


def build_project_product_behavior_snapshot(
    value: Any,
    *,
    product: Product | None = None,
    source_type: str | None = None,
) -> dict[str, Any] | None:
    normalized = build_project_product_metadata_view(
        value,
        product=product,
        source_type=source_type,
    )
    if normalized is None:
        return None
    snapshot = normalized.get("behavior_snapshot")
    if not isinstance(snapshot, dict):
        return None
    return dict(snapshot)


def _validate_allowed_metadata_fields(
    *,
    source_type: str,
    payload: dict[str, Any],
) -> None:
    allowed_fields = _METADATA_ALLOWED_FIELDS_BY_SOURCE.get(source_type)
    if allowed_fields is None:
        raise ValueError(f"Unsupported source_type '{source_type}' for cart product metadata")
    unexpected_fields = sorted(key for key in payload if key not in allowed_fields)
    if unexpected_fields:
        joined = ", ".join(unexpected_fields)
        raise ValueError(f"metadata fields not supported for source_type '{source_type}': {joined}")


def normalize_project_product_metadata(
    value: Any,
    *,
    product: Product | None = None,
    source_type: str | None = None,
) -> dict[str, Any] | None:
    normalized = build_project_product_metadata_view(
        value,
        product=product,
        source_type=source_type,
    )
    if normalized is None:
        return None
    return jsonable_encoder(normalized, exclude_none=True)


def is_component_source_product(product: Product | None) -> bool:
    if product is None:
        return False
    return (
        str(getattr(product, "product_type", "component") or "component") == "component"
        and str(getattr(product, "source_type", "") or "") in COMPONENT_SOURCE_TYPES
        and getattr(product, "source_id", None) is not None
    )


def calculate_profile_total_weight_kg(
    *,
    explicit_total_weight_kg: object,
    unit_weight: object,
    cut_length_mm: object,
    cut_count: object,
) -> Decimal:
    explicit_total = _to_decimal(explicit_total_weight_kg, "0")
    if explicit_total > 0:
        return explicit_total

    base_unit_weight = _to_decimal(unit_weight, "0")
    base_cut_length_mm = _to_decimal(cut_length_mm, "0")
    base_cut_count = _to_decimal(cut_count, "0")
    if base_unit_weight <= 0 or base_cut_length_mm <= 0 or base_cut_count <= 0:
        return Decimal("0")
    return base_unit_weight * (base_cut_length_mm / Decimal("1000")) * base_cut_count


def calculate_glass_total_area_m2(
    *,
    explicit_area_m2: object,
    width_mm: object,
    height_mm: object,
    count: object,
) -> Decimal:
    area = _to_decimal(explicit_area_m2, "0")
    piece_count = _to_decimal(count, "0")
    if area > 0 and piece_count > 0:
        return area * piece_count

    base_width_mm = _to_decimal(width_mm, "0")
    base_height_mm = _to_decimal(height_mm, "0")
    if base_width_mm <= 0 or base_height_mm <= 0 or piece_count <= 0:
        return Decimal("0")
    return (base_width_mm / Decimal("1000")) * (base_height_mm / Decimal("1000")) * piece_count


def resolve_project_product_pricing_quantity(
    *,
    product: Product | None,
    quantity: object,
    metadata: dict[str, Any] | None,
) -> tuple[Decimal, str, str]:
    raw_quantity = _to_decimal(quantity, "0")

    if not is_component_source_product(product):
        return raw_quantity, str(getattr(product, "unit", None) or "adet"), "quantity"

    normalized_metadata = build_project_product_metadata_view(
        metadata,
        product=product,
    ) or {}

    source_type = str(getattr(product, "source_type", "") or "")
    if source_type == "profile":
        qty = calculate_profile_total_weight_kg(
            explicit_total_weight_kg=normalized_metadata.get("total_weight_kg"),
            unit_weight=normalized_metadata.get("profile_unit_weight"),
            cut_length_mm=normalized_metadata.get("cut_length_mm"),
            cut_count=normalized_metadata.get("cut_count", raw_quantity),
        )
        if qty > 0:
            return qty, "kg", "profile_total_weight_kg * unit_price_try"

    if source_type == "glass_type":
        per_set_qty = calculate_glass_total_area_m2(
            explicit_area_m2=normalized_metadata.get("area_m2"),
            width_mm=normalized_metadata.get("width_mm"),
            height_mm=normalized_metadata.get("height_mm"),
            count=normalized_metadata.get("count", 1),
        )
        qty = per_set_qty * raw_quantity
        if qty > 0:
            return qty, "m2", "glass_total_area_m2 * unit_price_try"

    if source_type == "other_material":
        if normalized_metadata.get("width_mm") is not None and normalized_metadata.get("height_mm") is not None:
            per_set_qty = calculate_glass_total_area_m2(
                explicit_area_m2=normalized_metadata.get("area_m2"),
                width_mm=normalized_metadata.get("width_mm"),
                height_mm=normalized_metadata.get("height_mm"),
                count=normalized_metadata.get("count", 1),
            )
            qty = per_set_qty * raw_quantity
            if qty > 0:
                return qty, "m2", "other_material_area_m2 * unit_price_try"
        if normalized_metadata.get("cut_length_mm") is not None:
            qty = (_to_decimal(normalized_metadata.get("cut_length_mm")) / Decimal("1000")) * raw_quantity
            if qty > 0:
                return qty, "m", "other_material_length_m * unit_price_try"

    return raw_quantity, str(getattr(product, "unit", None) or "adet"), "quantity * unit_price_try"
