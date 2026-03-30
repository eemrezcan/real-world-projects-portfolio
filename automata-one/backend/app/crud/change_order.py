from __future__ import annotations

from decimal import Decimal
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID, uuid4

from fastapi.encoders import jsonable_encoder
from sqlalchemy import desc, func
from sqlalchemy.orm import Session, aliased

from app.crud import order as order_crud
from app.crud import order_version as order_version_crud
from app.crud import product as product_crud
from app.crud import cart as project_crud
from app.crud import order_pricing_snapshot as project_pricing_snapshot_crud
from app.crud import cart_product as project_product_crud
from app.models.app_user import AppUser
from app.models.change_order import ChangeOrder
from app.models.order import Order
from app.models.cart import (
    Cart,
    CartSystem,
    CartSystemGlass,
    CartSystemMaterial,
    CartSystemProfile,
    CartSystemRemote,
)
from app.models.cart_product import CartProduct
from app.schemas.order_version import ChangeSummaryIn
from app.schemas.cart import SystemRequirement
from app.schemas.cart_product import CartProductAdd, CartProductUpdate
from app.services import change_order as change_order_service
from app.services import inventory as inventory_service
from app.services import cart_system_mutations
from app.services.lineage_resolution import bind_project_system_lineage
from app.services.cart_component_products import (
    EXTRA_ITEM_TYPE_TO_SOURCE_TYPE,
    get_component_project_product_for_extra_item,
)


ITEM_CREATE_REQUIRED_FIELDS: dict[str, set[str]] = {
    "system": {"system_variant_id", "width_mm", "height_mm", "quantity"},
    "product": {"product_id", "quantity"},
    "system_profile": {"cart_system_id", "profile_id", "cut_length_mm", "cut_count"},
    "system_glass": {"cart_system_id", "glass_type_id", "width_mm", "height_mm", "count"},
    "system_material": {"cart_system_id", "material_id", "count"},
    "system_remote": {"cart_system_id", "remote_id", "count"},
    "extra_profile": {"profile_id", "cut_length_mm", "cut_count"},
    "extra_glass": {"glass_type_id", "width_mm", "height_mm", "count"},
    "extra_material": {"material_id", "count"},
    "extra_remote": {"remote_id", "count"},
}

ITEM_UUID_FIELDS: dict[str, set[str]] = {
    "system": {"system_variant_id"},
    "product": {"product_id", "product_variant_id"},
    "system_profile": {"cart_system_id", "profile_id", "profile_color_id"},
    "system_glass": {"cart_system_id", "glass_type_id", "glass_color_id_1", "glass_color_id_2"},
    "system_material": {"cart_system_id", "material_id"},
    "system_remote": {"cart_system_id", "remote_id"},
    "extra_profile": {"profile_id", "profile_color_id"},
    "extra_glass": {"glass_type_id", "glass_color_id_1", "glass_color_id_2"},
    "extra_material": {"material_id"},
    "extra_remote": {"remote_id"},
}

_EXTRA_ITEM_SOURCE_FIELD = {
    "extra_profile": "profile_id",
    "extra_glass": "glass_type_id",
    "extra_material": "material_id",
    "extra_remote": "remote_id",
}
_EXTRA_ITEM_QUANTITY_FIELD = {
    "extra_profile": "cut_count",
    "extra_glass": "count",
    "extra_material": "count",
    "extra_remote": "count",
}
_EXTRA_METADATA_FIELDS = {
    "extra_profile": {
        "cut_length_mm",
        "cut_count",
        "total_weight_kg",
        "profile_unit_weight",
        "is_painted",
        "profile_color_id",
        "profile_color_text",
    },
    "extra_glass": {
        "width_mm",
        "height_mm",
        "count",
        "area_m2",
        "glass_color_id_1",
        "glass_color_1",
        "glass_color_id_2",
        "glass_color_2",
    },
    "extra_material": {
        "count",
        "variant_key",
        "cut_length_mm",
    },
    "extra_remote": {
        "count",
    },
}
_PDF_FIELD_MAP = {
    "camCiktisi": "cam_ciktisi",
    "profilAksesuarCiktisi": "profil_aksesuar_ciktisi",
    "boyaCiktisi": "boya_ciktisi",
    "siparisCiktisi": "siparis_ciktisi",
    "optimizasyonDetayliCiktisi": "optimizasyon_detayli_ciktisi",
    "optimizasyonDetaysizCiktisi": "optimizasyon_detaysiz_ciktisi",
    "cam_ciktisi": "cam_ciktisi",
    "profil_aksesuar_ciktisi": "profil_aksesuar_ciktisi",
    "boya_ciktisi": "boya_ciktisi",
    "siparis_ciktisi": "siparis_ciktisi",
    "optimizasyon_detayli_ciktisi": "optimizasyon_detayli_ciktisi",
    "optimizasyon_detaysiz_ciktisi": "optimizasyon_detaysiz_ciktisi",
}


def _next_change_number(db: Session, *, order_id: UUID) -> int:
    max_number = db.query(func.max(ChangeOrder.change_number)).filter(ChangeOrder.order_id == order_id).scalar()
    return int(max_number or 0) + 1


def _to_uuid(value: Any, *, field_name: str) -> UUID:
    try:
        return UUID(str(value))
    except Exception:
        raise ValueError(f"Invalid UUID for {field_name}")


def _normalize_numeric_fields(fields: dict[str, Any]) -> None:
    for int_field in ("quantity", "count", "cut_count", "order_index", "piece_length_mm"):
        if int_field in fields and fields[int_field] is not None:
            fields[int_field] = int(fields[int_field])

    for bool_field in ("is_cart_active", "is_painted"):
        if bool_field in fields and fields[bool_field] is not None:
            fields[bool_field] = bool(fields[bool_field])

    for positive_field in ("quantity", "count", "cut_count"):
        if positive_field in fields and fields[positive_field] is not None and int(fields[positive_field]) < 0:
            raise ValueError(f"{positive_field} must be greater than or equal to 0")

    for dimension_field in ("width_mm", "height_mm", "cut_length_mm"):
        if dimension_field in fields and fields[dimension_field] is not None:
            numeric = float(fields[dimension_field])
            if numeric <= 0:
                raise ValueError(f"{dimension_field} must be positive")
            fields[dimension_field] = numeric

    for decimal_field in ("unit_price", "fx_rate_to_try", "area_m2", "total_weight_kg", "profile_unit_weight"):
        if decimal_field in fields and fields[decimal_field] is not None:
            fields[decimal_field] = Decimal(str(fields[decimal_field]))


def _normalize_item_fields(item_type: str, raw_fields: dict[str, Any]) -> dict[str, Any]:
    fields = dict(raw_fields)
    _normalize_numeric_fields(fields)

    for uuid_field in ITEM_UUID_FIELDS.get(item_type, set()):
        if uuid_field in fields and fields[uuid_field] is not None:
            fields[uuid_field] = _to_uuid(fields[uuid_field], field_name=uuid_field)

    if "variable_values" in fields and fields["variable_values"] is None:
        fields["variable_values"] = {}

    if item_type in {"system_glass", "extra_glass"}:
        width = fields.get("width_mm")
        height = fields.get("height_mm")
        if width is not None and height is not None and fields.get("area_m2") is None:
            fields["area_m2"] = (float(width) / 1000.0) * (float(height) / 1000.0)

    return fields


def _extract_pdf_metadata(fields: dict[str, Any]) -> dict[str, bool] | None:
    payload: dict[str, bool] = {}
    raw_pdf = fields.get("pdf")
    if isinstance(raw_pdf, dict):
        for key, value in raw_pdf.items():
            normalized_key = _PDF_FIELD_MAP.get(str(key))
            if normalized_key is not None and value is not None:
                payload[normalized_key] = bool(value)

    for key, normalized_key in _PDF_FIELD_MAP.items():
        if key in fields and fields[key] is not None:
            payload[normalized_key] = bool(fields[key])

    return payload or None


def _normalize_extra_item_metadata(
    *,
    item_type: str,
    fields: dict[str, Any],
    existing_metadata: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    metadata = dict(existing_metadata or {})
    for field_name in _EXTRA_METADATA_FIELDS[item_type]:
        if field_name in fields:
            metadata[field_name] = fields[field_name]
    pdf_metadata = _extract_pdf_metadata(fields)
    if pdf_metadata is not None:
        metadata["pdf"] = pdf_metadata
    return metadata or None


def _extra_item_snapshot_overrides(
    *,
    item_type: str,
    metadata: dict[str, Any] | None,
) -> dict[str, str]:
    normalized = dict(metadata or {})
    if item_type == "extra_profile":
        total_weight = Decimal(str(normalized.get("total_weight_kg") or 0))
        if total_weight > 0:
            return {"pricing_type_snapshot": "olculu", "unit_snapshot": "kg"}
        return {"pricing_type_snapshot": "adetli", "unit_snapshot": "adet"}
    if item_type == "extra_glass":
        area_m2 = Decimal(str(normalized.get("area_m2") or 0))
        count = Decimal(str(normalized.get("count") or 0))
        if area_m2 > 0 and count > 0:
            return {"pricing_type_snapshot": "olculu", "unit_snapshot": "m2"}
        return {"pricing_type_snapshot": "adetli", "unit_snapshot": "adet"}
    return {}


def _build_component_extra_project_product(
    db: Session,
    *,
    cart_id: UUID,
    item_type: str,
    item_id: UUID,
    fields: dict[str, Any],
) -> CartProduct:
    normalized = _normalize_item_fields(item_type, fields)
    source_field = _EXTRA_ITEM_SOURCE_FIELD[item_type]
    source_type = EXTRA_ITEM_TYPE_TO_SOURCE_TYPE[item_type]
    source_id = normalized.get(source_field)
    if source_id is None:
        raise ValueError(f"{source_field} is required")

    cart = db.query(Cart).filter(Cart.id == cart_id).first()
    if cart is None:
        raise ValueError("Cart not found")

    product = product_crud.publish_component_product(
        db,
        source_type=source_type,
        source_id=source_id,
    )
    component_metadata = project_product_crud.normalize_project_product_metadata(
        _normalize_extra_item_metadata(item_type=item_type, fields=normalized),
        product=product,
        source_type=source_type,
    )
    quantity_field = _EXTRA_ITEM_QUANTITY_FIELD[item_type]
    quantity = Decimal(str(normalized.get(quantity_field) or 0))

    unit_price = normalized.get("unit_price")
    price_currency = normalized.get("price_currency")
    fx_rate_to_try = normalized.get("fx_rate_to_try")
    if unit_price is None or price_currency in (None, "") or fx_rate_to_try is None:
        resolved_price, resolved_currency, resolved_fx_rate = project_product_crud.resolve_project_product_price_snapshot(
            db,
            cart=cart,
            product=product,
            variant=None,
        )
        if unit_price is None:
            unit_price = resolved_price
        if price_currency in (None, ""):
            price_currency = resolved_currency
        if fx_rate_to_try is None:
            fx_rate_to_try = resolved_fx_rate

    snapshot_fields = project_product_crud.build_project_product_snapshot_fields(product=product, variant=None)
    snapshot_fields.update(
        _extra_item_snapshot_overrides(item_type=item_type, metadata=component_metadata)
    )
    row = CartProduct(
        id=item_id,
        cart_id=cart_id,
        product_id=product.id,
        product_variant_id=None,
        quantity=quantity,
        unit_price=Decimal(str(unit_price or 0)),
        price_currency=str(price_currency or "TRY"),
        fx_rate_to_try=Decimal(str(fx_rate_to_try or 1)),
        note=project_product_crud.normalize_project_product_note(normalized.get("note")),
        component_metadata=component_metadata,
        migrated_from_type=item_type,
        migrated_from_id=item_id,
        is_active=bool(normalized.get("is_cart_active", True)),
        order_index=int(
            normalized.get("order_index")
            if normalized.get("order_index") is not None
            else project_product_crud.get_next_project_product_order_index(db, cart_id=cart_id)
        ),
        **snapshot_fields,
    )
    for field_name, value in project_product_crud.build_project_product_inventory_snapshot_fields(
        db,
        product=product,
        variant=None,
        quantity=row.quantity,
        metadata=component_metadata,
    ).items():
        setattr(row, field_name, value)
    project_product_crud.sync_project_product_lineage_projection_row(
        db,
        row=row,
        product=product,
    )
    return row


def _apply_component_extra_item_update(
    db: Session,
    *,
    cart_id: UUID,
    item_type: str,
    item_id: UUID,
    fields: dict[str, Any],
) -> bool:
    row = get_component_project_product_for_extra_item(
        db,
        cart_id=cart_id,
        item_type=item_type,
        item_id=item_id,
        with_for_update=True,
    )
    if row is None:
        return False

    normalized = _normalize_item_fields(item_type, fields)
    source_field = _EXTRA_ITEM_SOURCE_FIELD[item_type]
    source_type = EXTRA_ITEM_TYPE_TO_SOURCE_TYPE[item_type]
    product = row.product
    source_id = normalized.get(source_field)
    if source_id is not None and getattr(product, "source_id", None) != source_id:
        product = product_crud.publish_component_product(
            db,
            source_type=source_type,
            source_id=source_id,
        )
        row.product_id = product.id
        row.product = product
        row.product_variant_id = None
        for field_name, value in project_product_crud.build_project_product_snapshot_fields(product=product, variant=None).items():
            setattr(row, field_name, value)

    component_metadata = project_product_crud.normalize_project_product_metadata(
        _normalize_extra_item_metadata(
            item_type=item_type,
            fields=normalized,
            existing_metadata=getattr(row, "component_metadata", None),
        ),
        product=product,
        source_type=source_type,
    )
    row.component_metadata = component_metadata

    quantity_field = _EXTRA_ITEM_QUANTITY_FIELD[item_type]
    if quantity_field in normalized:
        row.quantity = Decimal(str(normalized.get(quantity_field) or 0))
    if "unit_price" in normalized:
        row.unit_price = Decimal(str(normalized["unit_price"] or 0))
    if "price_currency" in normalized and normalized["price_currency"] not in (None, ""):
        row.price_currency = str(normalized["price_currency"])
    if "fx_rate_to_try" in normalized:
        row.fx_rate_to_try = Decimal(str(normalized["fx_rate_to_try"] or 1))
    if "order_index" in normalized:
        row.order_index = int(normalized["order_index"])
    if "is_cart_active" in normalized:
        row.is_active = bool(normalized["is_cart_active"])
    if "note" in normalized:
        row.note = project_product_crud.normalize_project_product_note(normalized.get("note"))

    snapshot_overrides = _extra_item_snapshot_overrides(item_type=item_type, metadata=component_metadata)
    for field_name, value in snapshot_overrides.items():
        setattr(row, field_name, value)

    if product is None:
        raise ValueError("Cart product references missing product")
    project_product_crud.sync_project_product_inventory_snapshot_row(
        db,
        row=row,
        product=product,
        variant=None,
        preserve_existing_binding=False,
    )
    project_product_crud.sync_project_product_lineage_projection_row(
        db,
        row=row,
        product=product,
        preserve_existing_when_unresolved=(
            str(getattr(row, "resolution_state", "active") or "active") == "auto_removed"
            or not bool(getattr(row, "is_active", True))
        ),
    )
    db.add(row)
    return True


def _assert_project_system_scope(
    db: Session,
    *,
    cart_id: UUID,
    cart_system_id: UUID,
) -> None:
    exists = (
        db.query(CartSystem.id)
        .filter(
            CartSystem.id == cart_system_id,
            CartSystem.cart_id == cart_id,
        )
        .first()
    )
    if exists is None:
        raise ValueError("cart_system_id does not belong to order cart")


def _load_item_row(
    db: Session,
    *,
    cart_id: UUID,
    item_type: str,
    item_id: UUID,
):
    if item_type == "system":
        return (
            db.query(CartSystem)
            .filter(
                CartSystem.id == item_id,
                CartSystem.cart_id == cart_id,
            )
            .with_for_update()
            .first()
        )
    if item_type == "product":
        return (
            db.query(CartProduct)
            .filter(
                CartProduct.id == item_id,
                CartProduct.cart_id == cart_id,
            )
            .with_for_update()
            .first()
        )
    if item_type == "system_profile":
        return (
            db.query(CartSystemProfile)
            .join(CartSystem, CartSystemProfile.cart_system_id == CartSystem.id)
            .filter(
                CartSystem.cart_id == cart_id,
                CartSystemProfile.id == item_id,
            )
            .with_for_update()
            .first()
        )
    if item_type == "system_glass":
        return (
            db.query(CartSystemGlass)
            .join(CartSystem, CartSystemGlass.cart_system_id == CartSystem.id)
            .filter(
                CartSystem.cart_id == cart_id,
                CartSystemGlass.id == item_id,
            )
            .with_for_update()
            .first()
        )
    if item_type == "system_material":
        return (
            db.query(CartSystemMaterial)
            .join(CartSystem, CartSystemMaterial.cart_system_id == CartSystem.id)
            .filter(
                CartSystem.cart_id == cart_id,
                CartSystemMaterial.id == item_id,
            )
            .with_for_update()
            .first()
        )
    if item_type == "system_remote":
        return (
            db.query(CartSystemRemote)
            .join(CartSystem, CartSystemRemote.cart_system_id == CartSystem.id)
            .filter(
                CartSystem.cart_id == cart_id,
                CartSystemRemote.id == item_id,
            )
            .with_for_update()
            .first()
        )
    if item_type in EXTRA_ITEM_TYPE_TO_SOURCE_TYPE:
        return get_component_project_product_for_extra_item(
            db,
            cart_id=cart_id,
            item_type=item_type,
            item_id=item_id,
            with_for_update=True,
        )
    raise ValueError(f"Unsupported item_type: {item_type}")


def _apply_item_update(
    db: Session,
    *,
    cart_id: UUID,
    item_type: str,
    item_id: UUID,
    fields: dict[str, Any],
) -> bool:
    if item_type in EXTRA_ITEM_TYPE_TO_SOURCE_TYPE:
        return _apply_component_extra_item_update(
            db,
            cart_id=cart_id,
            item_type=item_type,
            item_id=item_id,
            fields=fields,
        )

    row = _load_item_row(db, cart_id=cart_id, item_type=item_type, item_id=item_id)
    if row is None:
        return False

    if item_type == "product" and ("product_id" in fields or "product_variant_id" in fields):
        raise ValueError("Cart product identity fields cannot be updated; remove/add the row instead")

    normalized = _normalize_item_fields(item_type, fields)
    for key, value in normalized.items():
        setattr(row, key, value)

    if item_type == "product":
        product = row.product
        variant = row.product_variant if row.product_variant_id is not None else None
        if product is None:
            raise ValueError("Cart product references missing product")
        if row.product_variant_id is not None and variant is None:
            raise ValueError("Cart product references missing product variant")
        project_product_crud.sync_project_product_inventory_snapshot_row(
            db,
            row=row,
            product=product,
            variant=variant,
            preserve_existing_binding=True,
        )
        project_product_crud.sync_project_product_lineage_projection_row(
            db,
            row=row,
            product=product,
            preserve_existing_when_unresolved=(
                str(getattr(row, "resolution_state", "active") or "active") == "auto_removed"
                or not bool(getattr(row, "is_active", True))
            ),
        )

    if item_type in {"system_glass", "extra_glass"} and ("width_mm" in normalized or "height_mm" in normalized):
        width = float(getattr(row, "width_mm") or 0)
        height = float(getattr(row, "height_mm") or 0)
        if width > 0 and height > 0:
            setattr(row, "area_m2", (width / 1000.0) * (height / 1000.0))

    db.add(row)
    return True


def _build_item_row_for_create(
    db: Session,
    *,
    cart_id: UUID,
    item_type: str,
    item_id: UUID,
    fields: dict[str, Any],
):
    normalized = _normalize_item_fields(item_type, fields)
    missing = sorted(ITEM_CREATE_REQUIRED_FIELDS[item_type] - set(normalized.keys()))
    if missing:
        raise ValueError(f"Missing required fields for {item_type}: {', '.join(missing)}")

    if item_type == "system":
        row = CartSystem(id=item_id, cart_id=cart_id, **normalized)
        bind_project_system_lineage(
            db,
            project_system=row,
            source_kind=getattr(row, "source_kind", None) or "local",
        )
        return row
    if item_type == "product":
        product, variant = project_product_crud.resolve_project_product_selection(
            db,
            product_id=normalized["product_id"],
            product_variant_id=normalized.get("product_variant_id"),
            require_catalog_visibility=True,
        )
        cart = db.query(Cart).filter(Cart.id == cart_id).first()
        if cart is None:
            raise ValueError("Cart not found")
        order_index = normalized.get("order_index")
        if order_index is None:
            order_index = project_product_crud.get_next_project_product_order_index(db, cart_id=cart_id)
        unit_price, price_currency, fx_rate_to_try = project_product_crud.resolve_project_product_price_snapshot(
            db,
            cart=cart,
            product=product,
            variant=variant,
        )
        row = CartProduct(
            id=item_id,
            cart_id=cart_id,
            product_id=product.id,
            product_variant_id=getattr(variant, "id", None),
            quantity=normalized["quantity"],
            unit_price=unit_price,
            price_currency=price_currency,
            fx_rate_to_try=fx_rate_to_try,
            note=project_product_crud.normalize_project_product_note(normalized.get("note")),
            **project_product_crud.build_project_product_snapshot_fields(
                product=product,
                variant=variant,
            ),
            **project_product_crud.build_project_product_inventory_snapshot_fields(
                db,
                product=product,
                variant=variant,
                quantity=normalized["quantity"],
            ),
            is_active=bool(normalized.get("is_active", True)),
            order_index=int(order_index),
        )
        project_product_crud.sync_project_product_lineage_projection_row(
            db,
            row=row,
            product=product,
        )
        return row

    if item_type in {"system_profile", "system_glass", "system_material", "system_remote"}:
        cart_system_id = normalized.get("cart_system_id")
        if cart_system_id is None:
            raise ValueError("cart_system_id is required")
        _assert_project_system_scope(db, cart_id=cart_id, cart_system_id=cart_system_id)

    if item_type == "system_profile":
        return CartSystemProfile(id=item_id, **normalized)
    if item_type == "system_glass":
        return CartSystemGlass(id=item_id, **normalized)
    if item_type == "system_material":
        return CartSystemMaterial(id=item_id, **normalized)
    if item_type == "system_remote":
        return CartSystemRemote(id=item_id, **normalized)
    if item_type in EXTRA_ITEM_TYPE_TO_SOURCE_TYPE:
        return _build_component_extra_project_product(
            db,
            cart_id=cart_id,
            item_type=item_type,
            item_id=item_id,
            fields=normalized,
        )

    raise ValueError(f"Unsupported item_type: {item_type}")


def _apply_item_create(
    db: Session,
    *,
    cart_id: UUID,
    item_type: str,
    item_id: UUID,
    fields: dict[str, Any],
) -> bool:
    existing = _load_item_row(db, cart_id=cart_id, item_type=item_type, item_id=item_id)
    if existing is not None:
        normalized = _normalize_item_fields(item_type, fields)
        for key, value in normalized.items():
            setattr(existing, key, value)
        if item_type == "system":
            bind_project_system_lineage(
                db,
                project_system=existing,
                source_kind=getattr(existing, "source_kind", None) or "local",
            )
        if item_type == "product":
            product = existing.product
            variant = existing.product_variant if existing.product_variant_id is not None else None
            if product is None:
                raise ValueError("Cart product references missing product")
            if existing.product_variant_id is not None and variant is None:
                raise ValueError("Cart product references missing product variant")
            project_product_crud.sync_project_product_inventory_snapshot_row(
                db,
                row=existing,
                product=product,
                variant=variant,
                preserve_existing_binding=True,
            )
            project_product_crud.sync_project_product_lineage_projection_row(
                db,
                row=existing,
                product=product,
                preserve_existing_when_unresolved=(
                    str(getattr(existing, "resolution_state", "active") or "active") == "auto_removed"
                    or not bool(getattr(existing, "is_active", True))
                ),
            )
        db.add(existing)
        return False

    row = _build_item_row_for_create(
        db,
        cart_id=cart_id,
        item_type=item_type,
        item_id=item_id,
        fields=fields,
    )
    db.add(row)
    return True


def _apply_item_delete(
    db: Session,
    *,
    cart_id: UUID,
    item_type: str,
    item_id: UUID,
) -> bool:
    row = _load_item_row(db, cart_id=cart_id, item_type=item_type, item_id=item_id)
    if row is None:
        return False
    db.delete(row)
    return True


def _apply_change_order_item_mutations(
    db: Session,
    *,
    order: Order,
    item_ops: dict[str, Any],
    performed_by: UUID,
) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "created": 0,
        "updated": 0,
        "deleted": 0,
        "skipped": 0,
        "ignored": item_ops.get("ignored") or [],
    }
    if item_ops.get("meta"):
        summary["meta"] = item_ops.get("meta") or {}

    for op in item_ops.get("updates") or []:
        item_type = str(op.get("item_type"))
        item_id = _to_uuid(op.get("id"), field_name=f"{item_type}.id")
        applied = _apply_item_update(
            db,
            cart_id=order.cart_id,
            item_type=item_type,
            item_id=item_id,
            fields=op.get("fields") or {},
        )
        if applied:
            summary["updated"] += 1
        else:
            summary["skipped"] += 1

    for op in item_ops.get("creates") or []:
        item_type = str(op.get("item_type"))
        item_id_raw = op.get("id")
        item_id = _to_uuid(item_id_raw, field_name=f"{item_type}.id") if item_id_raw else uuid4()
        created = _apply_item_create(
            db,
            cart_id=order.cart_id,
            item_type=item_type,
            item_id=item_id,
            fields=op.get("fields") or {},
        )
        if created:
            summary["created"] += 1
        else:
            summary["updated"] += 1

    for op in item_ops.get("deletes") or []:
        item_type = str(op.get("item_type"))
        item_id = _to_uuid(op.get("id"), field_name=f"{item_type}.id")
        deleted = _apply_item_delete(
            db,
            cart_id=order.cart_id,
            item_type=item_type,
            item_id=item_id,
        )
        if deleted:
            summary["deleted"] += 1
        else:
            summary["skipped"] += 1

    if summary["created"] or summary["updated"] or summary["deleted"] or summary["ignored"]:
        order_crud.add_order_history(
            db,
            order_id=order.id,
            action="change_items_applied",
            old_value=None,
            new_value=None,
            details=summary,
            performed_by=performed_by,
    )
    return summary


def _apply_change_order_project_actions(
    db: Session,
    *,
    order: Order,
    project_actions: list[dict[str, Any]],
    performed_by: UUID,
) -> dict[str, Any]:
    summary: dict[str, Any] = {
        "applied": 0,
        "skipped": 0,
        "actions": [],
    }

    for op in project_actions:
        action = str(op.get("action") or "").strip().lower()
        payload = dict(op.get("payload") or {})

        if action == "add_product":
            row = project_product_crud.add_product_to_project(
                db,
                order.cart_id,
                CartProductAdd.parse_obj(payload),
                commit=False,
                enforce_draft=False,
            )
            summary["applied"] += 1
            summary["actions"].append({"action": action, "cart_product_id": str(row.id)})
            continue

        if action == "update_product":
            cart_product_id = _to_uuid(
                payload.get("cart_product_id"),
                field_name="cart_product_id",
            )
            row = project_product_crud.update_project_product(
                db,
                order.cart_id,
                cart_product_id,
                CartProductUpdate.parse_obj(payload.get("changes") or {}),
                commit=False,
                enforce_draft=False,
            )
            if row is None:
                summary["skipped"] += 1
                summary["actions"].append({"action": action, "cart_product_id": str(cart_product_id), "status": "missing"})
            else:
                summary["applied"] += 1
                summary["actions"].append({"action": action, "cart_product_id": str(cart_product_id)})
            continue

        if action == "delete_product":
            cart_product_id = _to_uuid(
                payload.get("cart_product_id"),
                field_name="cart_product_id",
            )
            deleted = project_product_crud.remove_product_from_project(
                db,
                order.cart_id,
                cart_product_id,
                commit=False,
                enforce_draft=False,
            )
            if deleted:
                summary["applied"] += 1
                summary["actions"].append({"action": action, "cart_product_id": str(cart_product_id)})
            else:
                summary["skipped"] += 1
                summary["actions"].append({"action": action, "cart_product_id": str(cart_product_id), "status": "missing"})
            continue

        if action == "add_systems":
            systems = [SystemRequirement.parse_obj(row) for row in (payload.get("systems") or [])]
            if not systems:
                raise ValueError("add_systems action requires at least one system payload")
            project_crud.add_only_systems_to_project(
                db,
                order.cart_id,
                systems,
                commit=False,
                enforce_editable=False,
            )
            summary["applied"] += len(systems)
            summary["actions"].append({"action": action, "count": len(systems)})
            continue

        if action == "update_system":
            cart_system_id = _to_uuid(
                payload.get("cart_system_id"),
                field_name="cart_system_id",
            )
            updated = project_crud.update_project_system(
                db,
                order.cart_id,
                cart_system_id,
                SystemRequirement.parse_obj(payload.get("system") or {}),
                commit=False,
            )
            if updated is None:
                summary["skipped"] += 1
                summary["actions"].append({"action": action, "cart_system_id": str(cart_system_id), "status": "missing"})
            else:
                summary["applied"] += 1
                summary["actions"].append({"action": action, "cart_system_id": str(cart_system_id)})
            continue

        if action == "delete_system":
            cart_system_id = _to_uuid(
                payload.get("cart_system_id"),
                field_name="cart_system_id",
            )
            deleted = project_crud.delete_project_system(
                db,
                order.cart_id,
                cart_system_id,
                commit=False,
            )
            if deleted:
                summary["applied"] += 1
                summary["actions"].append({"action": action, "cart_system_id": str(cart_system_id)})
            else:
                summary["skipped"] += 1
                summary["actions"].append({"action": action, "cart_system_id": str(cart_system_id), "status": "missing"})
            continue

        if action == "update_system_inclusion":
            cart_system_id = _to_uuid(
                payload.get("cart_system_id"),
                field_name="cart_system_id",
            )
            updated = project_crud.update_project_system_inclusion(
                db,
                cart_id=order.cart_id,
                cart_system_id=cart_system_id,
                inclusion_config=payload.get("inclusion_config"),
                commit=False,
            )
            if updated is None:
                summary["skipped"] += 1
                summary["actions"].append({"action": action, "cart_system_id": str(cart_system_id), "status": "missing"})
            else:
                summary["applied"] += 1
                summary["actions"].append({"action": action, "cart_system_id": str(cart_system_id)})
            continue

        if action == "set_requirement_active":
            applied = project_crud.set_project_requirement_active(
                db,
                cart_id=order.cart_id,
                item_type=str(payload.get("item_type") or ""),
                item_id=_to_uuid(payload.get("id"), field_name="id"),
                active=bool(payload.get("is_cart_active")),
                commit=False,
            )
            if applied:
                summary["applied"] += 1
                summary["actions"].append(
                    {
                        "action": action,
                        "item_type": str(payload.get("item_type") or ""),
                        "id": str(payload.get("id")),
                    }
                )
            else:
                summary["skipped"] += 1
                summary["actions"].append(
                    {
                        "action": action,
                        "item_type": str(payload.get("item_type") or ""),
                        "id": str(payload.get("id")),
                        "status": "missing",
                    }
                )
            continue

        if action == "bulk_update_requirement_items":
            updated, errors = project_crud.bulk_update_project_requirement_items(
                db,
                cart_id=order.cart_id,
                items=list(payload.get("items") or []),
                commit=False,
            )
            if errors:
                raise ValueError(f"bulk_update_requirement_items failed: {errors}")
            summary["applied"] += int(updated or 0)
            summary["actions"].append({"action": action, "updated": int(updated or 0)})
            continue

        raise ValueError(f"Unsupported cart action: {action}")

    if summary["applied"] or summary["skipped"]:
        order_crud.add_order_history(
            db,
            order_id=order.id,
            action="change_items_applied",
            old_value=None,
            new_value=None,
            details={"project_actions": summary},
            performed_by=performed_by,
        )
    return summary


def _apply_change_order_stock_impact(
    db: Session,
    *,
    order: Order,
    stock_impact: dict[str, Any] | None,
    performed_by: UUID,
) -> dict[str, Any] | None:
    config = change_order_service.extract_stock_impact_config(stock_impact)
    if not config["enabled"]:
        return None

    actor = db.query(AppUser).filter(AppUser.id == performed_by).first()
    if actor is None:
        raise ValueError("Reviewer user not found")

    cart = (
        db.query(Cart)
        .filter(Cart.id == order.cart_id)
        .with_for_update()
        .first()
    )
    if cart is None:
        raise ValueError("Cart not found")

    tx = inventory_service.reconcile_project_inventory_no_commit(
        db,
        cart=cart,
        actor=actor,
        stock_resolution=config["mode"],
        reason=config["reason"],
        note=config["note"],
    )
    movement_count = int((tx.summary_json or {}).get("movement_count") or 0)
    details = {
        "mode": config["mode"],
        "reason": config["reason"],
        "movement_count": movement_count,
        "batch_id": str(tx.batch_id) if tx.batch_id else None,
    }
    order_crud.add_order_history(
        db,
        order_id=order.id,
        action="change_stock_impact_applied",
        old_value=None,
        new_value=str(movement_count),
        details=details,
        performed_by=performed_by,
    )
    return details


def create_change_order(
    db: Session,
    *,
    order: Order,
    reason: str,
    proposed_changes: ChangeSummaryIn,
    requested_by: UUID,
) -> ChangeOrder:
    reason_text = (reason or "").strip()
    if not reason_text:
        raise ValueError("Reason is required")

    normalized = change_order_service.normalize_proposed_changes(proposed_changes)
    change_summary = {
        "order_updates": normalized.get("order_updates") or {},
        "item_changes": normalized.get("item_changes") or {},
        "project_actions": normalized.get("project_actions") or [],
    }
    stock_impact = normalized.get("stock_impact")

    row = ChangeOrder(
        order_id=order.id,
        change_number=_next_change_number(db, order_id=order.id),
        status="pending",
        from_version=max(int(order.current_version or 1) - 1, 1),
        to_version=None,
        change_summary=change_summary,
        stock_impact=stock_impact,
        reason=reason_text,
        requested_by=requested_by,
    )
    db.add(row)
    db.flush()

    order_crud.add_order_history(
        db,
        order_id=order.id,
        action="change_requested",
        old_value=None,
        new_value=str(row.change_number),
        details={
            "change_id": str(row.id),
            "change_number": row.change_number,
            "reason": reason_text,
        },
        performed_by=requested_by,
    )
    try:
        requester = db.query(AppUser).filter(AppUser.id == requested_by).first()
        if requester is not None and requester.role == "dealer":
            from app.services import notification as notification_service

            notification_service.send_order_notification(
                db,
                order=order,
                notification_type="change_order_by_dealer",
            )
    except Exception:
        pass
    return row


def create_auto_approved_change_order(
    db: Session,
    *,
    order: Order,
    reason: str,
    change_summary: dict[str, Any] | None,
    requested_by: UUID | None,
    reviewed_by: UUID,
    review_note: str | None = None,
) -> ChangeOrder:
    if order.status == "cancelled":
        raise ValueError("Cancelled order is read-only")

    reason_text = (reason or "").strip()
    if not reason_text:
        raise ValueError("Reason is required")

    normalized_summary = jsonable_encoder(change_summary or {})
    stored_summary = {
        "order_updates": dict(normalized_summary.get("order_updates") or {}),
        "item_changes": dict(normalized_summary.get("item_changes") or {}),
        "project_actions": list(normalized_summary.get("project_actions") or []),
    }
    extra_audit = normalized_summary.get("audit")
    if isinstance(extra_audit, dict) and extra_audit:
        stored_summary["audit"] = extra_audit

    review_note_text = review_note.strip() if isinstance(review_note, str) else review_note
    version_number = max(int(order.current_version or 1) - 1, 1)
    row = ChangeOrder(
        order_id=order.id,
        change_number=_next_change_number(db, order_id=order.id),
        status="approved",
        from_version=version_number,
        to_version=version_number,
        change_summary=stored_summary,
        stock_impact=None,
        reason=reason_text,
        requested_by=requested_by,
        reviewed_by=reviewed_by,
        review_note=review_note_text,
        reviewed_at=datetime.now(UTC),
    )
    db.add(row)
    db.flush()

    order_crud.add_order_history(
        db,
        order_id=order.id,
        action="change_approved",
        old_value="auto_approved",
        new_value="approved",
        details={
            "change_id": str(row.id),
            "change_number": row.change_number,
            "from_version": row.from_version,
            "to_version": row.to_version,
            "review_note": review_note_text,
            "reason": reason_text,
            "auto_approved": True,
            "project_actions": stored_summary.get("project_actions") or [],
            "item_changes": stored_summary.get("item_changes") or {},
        },
        performed_by=reviewed_by,
    )
    return row


def list_change_orders_page(
    db: Session,
    *,
    order_id: UUID,
    page: int = 1,
    limit: int = 50,
) -> tuple[list[ChangeOrder], int]:
    requester = aliased(AppUser)
    reviewer = aliased(AppUser)

    query = (
        db.query(
            ChangeOrder,
            requester.name.label("requester_name"),
            reviewer.name.label("reviewer_name"),
        )
        .outerjoin(requester, requester.id == ChangeOrder.requested_by)
        .outerjoin(reviewer, reviewer.id == ChangeOrder.reviewed_by)
        .filter(ChangeOrder.order_id == order_id)
    )

    total = query.order_by(None).count()
    rows = (
        query.order_by(desc(ChangeOrder.requested_at), desc(ChangeOrder.change_number), desc(ChangeOrder.id))
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )

    items: list[ChangeOrder] = []
    for row, requester_name, reviewer_name in rows:
        setattr(row, "requester_name", requester_name)
        setattr(row, "reviewer_name", reviewer_name)
        items.append(row)
    return items, total


def get_change_order_by_id(
    db: Session,
    *,
    order_id: UUID,
    change_id: UUID,
) -> ChangeOrder | None:
    requester = aliased(AppUser)
    reviewer = aliased(AppUser)
    row = (
        db.query(
            ChangeOrder,
            requester.name.label("requester_name"),
            reviewer.name.label("reviewer_name"),
        )
        .outerjoin(requester, requester.id == ChangeOrder.requested_by)
        .outerjoin(reviewer, reviewer.id == ChangeOrder.reviewed_by)
        .filter(
            ChangeOrder.id == change_id,
            ChangeOrder.order_id == order_id,
        )
        .first()
    )
    if row is None:
        return None
    change_order, requester_name, reviewer_name = row
    setattr(change_order, "requester_name", requester_name)
    setattr(change_order, "reviewer_name", reviewer_name)
    return change_order


def review_change_order(
    db: Session,
    *,
    order: Order,
    change_order: ChangeOrder,
    action: str,
    reviewed_by: UUID,
    review_note: str | None = None,
) -> ChangeOrder:
    if change_order.status != "pending":
        raise ValueError("Only pending change orders can be reviewed")
    if action not in {"approve", "reject"}:
        raise ValueError("action must be approve or reject")
    if order.status == "cancelled":
        raise ValueError("Cancelled order is read-only")

    note = review_note.strip() if isinstance(review_note, str) else review_note

    if action == "reject":
        change_order.status = "rejected"
        change_order.reviewed_by = reviewed_by
        change_order.reviewed_at = datetime.now(UTC)
        change_order.review_note = note
        db.add(change_order)
        db.flush()

        order_crud.add_order_history(
            db,
            order_id=order.id,
            action="change_rejected",
            old_value="pending",
            new_value="rejected",
            details={
                "change_id": str(change_order.id),
                "change_number": change_order.change_number,
                "review_note": note,
            },
            performed_by=reviewed_by,
        )
        try:
            from app.services import notification as notification_service

            notification_service.send_order_notification(
                db,
                order=order,
                notification_type="change_order_rejected",
            )
        except Exception:
            pass
        return change_order

    updates = change_order_service.extract_order_updates(change_order.change_summary or {})
    project_actions = change_order_service.extract_project_action_operations(change_order.change_summary or {})
    item_ops = change_order_service.extract_item_change_operations(change_order.change_summary or {})

    pre_version = order_version_crud.create_order_version(
        db,
        order=order,
        reason="change_approve_before",
        created_by=reviewed_by,
    )

    if updates:
        change_order_service.apply_order_updates(
            db,
            order=order,
            order_updates=updates,
            performed_by=reviewed_by,
        )

    project_action_summary = _apply_change_order_project_actions(
        db,
        order=order,
        project_actions=project_actions,
        performed_by=reviewed_by,
    )
    item_summary = _apply_change_order_item_mutations(
        db,
        order=order,
        item_ops=item_ops,
        performed_by=reviewed_by,
    )
    if int(project_action_summary.get("applied", 0) or 0) > 0 or int(item_summary.get("applied", 0) or 0) > 0:
        cart_system_mutations.apply_project_content_mutation_side_effects(
            db,
            cart_id=order.cart_id,
            actor=SimpleNamespace(id=reviewed_by, role="admin"),
        )
    stock_summary = _apply_change_order_stock_impact(
        db,
        order=order,
        stock_impact=change_order.stock_impact,
        performed_by=reviewed_by,
    )
    snapshot = project_pricing_snapshot_crud.create_generated_pricing_snapshot(
        db,
        cart_id=order.cart_id,
        actor_id=reviewed_by,
        mode="default",
        commit=False,
    )
    order_crud.sync_order_financials_from_snapshot(
        db,
        order=order,
        snapshot=snapshot,
    )

    post_version = order_version_crud.create_order_version(
        db,
        order=order,
        reason="change_approve_after",
        created_by=reviewed_by,
    )

    change_order.status = "approved"
    change_order.from_version = pre_version.version_number
    change_order.to_version = post_version.version_number
    change_order.reviewed_by = reviewed_by
    change_order.reviewed_at = datetime.now(UTC)
    change_order.review_note = note
    db.add(change_order)
    db.flush()

    order_crud.add_order_history(
        db,
        order_id=order.id,
        action="change_approved",
        old_value="pending",
        new_value="approved",
        details={
            "change_id": str(change_order.id),
            "change_number": change_order.change_number,
            "from_version": change_order.from_version,
            "to_version": change_order.to_version,
            "review_note": note,
            "project_actions": project_action_summary,
            "item_changes": item_summary,
            "stock_impact": stock_summary,
        },
        performed_by=reviewed_by,
    )
    try:
        from app.services import notification as notification_service

        notification_service.send_order_notification(
            db,
            order=order,
            notification_type="change_order_approved",
        )
    except Exception:
        pass
    return change_order
