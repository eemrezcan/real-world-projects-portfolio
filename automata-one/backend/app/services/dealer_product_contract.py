from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.inventory import InventoryItem
from app.models.other_material import OtherMaterial
from app.models.other_material_variant import OtherMaterialVariant
from app.models.product import Product
from app.models.product_variant import ProductVariant
from app.models.profile import Profile
from app.models.profile_length import ProfileLength
from app.models.cart import Cart
from app.models.cart_product import CartProduct
from app.schemas.cart_product import (
    DealerProductVariantOptionOut,
    DealerCartProductMetadataOut,
    DealerCartProductOut,
    ProductBehavior,
)
from app.services.other_materials import normalize_other_material_variant_key, resolve_other_material_mode
from app.services.pricing import resolve_item_price_with_fx
from app.services.cart_product_components import (
    build_project_product_behavior_snapshot,
    is_component_source_product,
    normalize_project_product_metadata,
    resolve_project_product_pricing_quantity,
)


@dataclass(frozen=True)
class DealerProductContract:
    behavior: ProductBehavior
    variant_options: list[DealerProductVariantOptionOut]
    display_unit: str
    form_defaults: dict[str, Any]


def _to_decimal(value: object, default: str = "0") -> Decimal:
    if value is None:
        return Decimal(default)
    return Decimal(str(value))


def _normalize_note(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _display_name(row: CartProduct) -> str:
    if row.product_name_snapshot not in (None, ""):
        return str(row.product_name_snapshot)
    return str(getattr(row.product, "name", "") or "")


def _display_variant_label(row: CartProduct) -> str | None:
    if row.variant_label_snapshot not in (None, ""):
        return str(row.variant_label_snapshot)
    value = getattr(row.product_variant, "label", None)
    return str(value) if value not in (None, "") else None


def _display_product_photo_url(row: CartProduct) -> str | None:
    if row.product_photo_url_snapshot not in (None, ""):
        return str(row.product_photo_url_snapshot)
    value = getattr(row.product, "photo_url", None)
    return str(value) if value not in (None, "") else None


def _display_pricing_type(row: CartProduct) -> str:
    if row.pricing_type_snapshot not in (None, ""):
        return str(row.pricing_type_snapshot)
    return str(getattr(row.product, "pricing_type", None) or "adetli")


def _display_unit_snapshot(row: CartProduct) -> str:
    if row.unit_snapshot not in (None, ""):
        return str(row.unit_snapshot)
    return str(getattr(row.product, "unit", None) or "adet")


def _normalized_text(value: object) -> str | None:
    if value in (None, ""):
        return None
    normalized = str(value).strip()
    return normalized or None


def _project_product_source_kind(row: CartProduct) -> str:
    explicit_lock_reason = _normalized_text(getattr(row, "inherited_source_lock_reason", None))
    same_source_group_id = _normalized_text(getattr(row, "same_source_group_id", None))
    if explicit_lock_reason is not None:
        return "inherited"
    if getattr(row, "provenance_lineage_node_id", None) is not None:
        return "inherited"
    if same_source_group_id is not None and same_source_group_id.startswith("grp:inherited:"):
        return "inherited"
    return "local"


def _get_profile_source_or_raise(db: Session, *, profile_id: UUID) -> Profile:
    row = (
        db.query(Profile)
        .filter(
            Profile.id == profile_id,
            Profile.is_deleted == False,  # noqa: E712
        )
        .first()
    )
    if row is None:
        raise ValueError("Profile source not found")
    return row


def _get_other_material_source_or_raise(db: Session, *, material_id: UUID) -> OtherMaterial:
    row = (
        db.query(OtherMaterial)
        .filter(
            OtherMaterial.id == material_id,
            OtherMaterial.is_deleted == False,  # noqa: E712
        )
        .first()
    )
    if row is None:
        raise ValueError("Other material source not found")
    return row


def resolve_dealer_product_behavior(
    db: Session,
    *,
    product: Product,
) -> ProductBehavior:
    if not is_component_source_product(product):
        return "count"

    source_type = str(getattr(product, "source_type", "") or "")
    if source_type == "profile":
        return "variant_count"
    if source_type == "glass_type":
        return "area"
    if source_type == "remote":
        return "count"
    if source_type == "other_material":
        material = _get_other_material_source_or_raise(db, material_id=product.source_id)
        mode = resolve_other_material_mode(material)
        if mode.uses_variant_stock:
            return "variant_count"
        if mode.satis_turu == "olcu":
            return (
                "area"
                if str(getattr(material, "birim", "") or "").strip().upper() == "M2"
                else "length"
            )
        return "count"
    return "count"


def _resolve_product_unit_price(
    db: Session,
    *,
    product: Product,
    cart: Cart | None,
    product_variant_id: UUID | None = None,
) -> Decimal:
    resolved = resolve_item_price_with_fx(
        db,
        item_type="product",
        item_id=product.id,
        customer_id=(getattr(cart, "customer_id", None) if cart is not None else None),
        dealer_id=(getattr(cart, "created_by", None) if cart is not None else None),
        cart=cart,
        fallback_zero=True,
        variant_id=product_variant_id,
    )
    return Decimal(str(resolved.unit_price_try or 0))


def _inventory_stock_by_id(db: Session, inventory_item_ids: list[UUID]) -> dict[UUID, bool | None]:
    if not inventory_item_ids:
        return {}
    rows = (
        db.query(InventoryItem.id, InventoryItem.current_qty_base)
        .filter(InventoryItem.id.in_(inventory_item_ids), InventoryItem.is_active == True)  # noqa: E712
        .all()
    )
    return {
        inventory_item_id: (_to_decimal(current_qty_base) > Decimal("0"))
        for inventory_item_id, current_qty_base in rows
    }


def _inventory_stock_by_variant_key(
    db: Session,
    *,
    item_type: str,
    item_id: UUID,
    variant_keys: list[str],
) -> dict[str, bool | None]:
    if not variant_keys:
        return {}
    rows = (
        db.query(InventoryItem.variant_key, InventoryItem.current_qty_base)
        .filter(
            InventoryItem.item_type == item_type,
            InventoryItem.item_id == item_id,
            InventoryItem.variant_key.in_(variant_keys),
            InventoryItem.is_active == True,  # noqa: E712
        )
        .all()
    )
    return {
        str(variant_key): (_to_decimal(current_qty_base) > Decimal("0"))
        for variant_key, current_qty_base in rows
        if variant_key not in (None, "")
    }


def _format_length_label(length_mm: object) -> str:
    normalized = normalize_other_material_variant_key(length_mm)
    return f"{normalized} mm"


def _build_variant_product_options(
    db: Session,
    *,
    product: Product,
    cart: Cart | None,
) -> list[DealerProductVariantOptionOut]:
    variants = [variant for variant in (getattr(product, "variants", []) or []) if bool(getattr(variant, "is_active", True))]
    stock_map = _inventory_stock_by_id(
        db,
        [variant.inventory_item_id for variant in variants if getattr(variant, "inventory_item_id", None) is not None],
    )
    fallback_stock_ids = [variant.id for variant in variants if getattr(variant, "inventory_item_id", None) is None]
    fallback_stock_rows = (
        db.query(InventoryItem.item_id, InventoryItem.current_qty_base)
        .filter(
            InventoryItem.item_type == "product",
            InventoryItem.item_id.in_(fallback_stock_ids) if fallback_stock_ids else False,
            InventoryItem.is_active == True,  # noqa: E712
        )
        .all()
        if fallback_stock_ids
        else []
    )
    fallback_stock_map = {
        item_id: (_to_decimal(current_qty_base) > Decimal("0"))
        for item_id, current_qty_base in fallback_stock_rows
    }

    out: list[DealerProductVariantOptionOut] = []
    for index, variant in enumerate(variants):
        effective_price = _resolve_product_unit_price(
            db,
            product=product,
            cart=cart,
            product_variant_id=variant.id,
        )
        in_stock = stock_map.get(getattr(variant, "inventory_item_id", None))
        if in_stock is None:
            in_stock = fallback_stock_map.get(variant.id)
        out.append(
            DealerProductVariantOptionOut(
                variant_key=str(variant.id),
                label=str(getattr(variant, "label", "") or ""),
                product_variant_id=variant.id,
                price=effective_price,
                effective_price=effective_price,
                in_stock=in_stock,
                selection_priority=index,
                is_default=(index == 0),
            )
        )
    return out


def _build_profile_variant_options(
    db: Session,
    *,
    product: Product,
    cart: Cart | None,
) -> list[DealerProductVariantOptionOut]:
    profile = _get_profile_source_or_raise(db, profile_id=product.source_id)
    rows = (
        db.query(ProfileLength.length_mm)
        .filter(
            ProfileLength.profile_id == profile.id,
            ProfileLength.is_active == True,  # noqa: E712
        )
        .order_by(ProfileLength.length_mm.asc())
        .all()
    )
    lengths = [length_mm for (length_mm,) in rows]
    if not lengths:
        return []

    normalized_keys: list[str] = []
    seen: set[str] = set()
    for length_mm in lengths:
        variant_key = normalize_other_material_variant_key(length_mm)
        if not variant_key or variant_key in seen:
            continue
        seen.add(variant_key)
        normalized_keys.append(variant_key)

    stock_map = _inventory_stock_by_variant_key(
        db,
        item_type="profile",
        item_id=profile.id,
        variant_keys=normalized_keys,
    )
    product_unit_price = _resolve_product_unit_price(db, product=product, cart=cart)
    profile_unit_weight = Decimal(str(getattr(profile, "birim_agirlik", 0) or 0))

    out: list[DealerProductVariantOptionOut] = []
    for index, variant_key in enumerate(normalized_keys):
        pricing_quantity, _, _ = resolve_project_product_pricing_quantity(
            product=product,
            quantity=Decimal("1"),
            metadata={
                "source_type": "profile",
                "cut_length_mm": Decimal(variant_key),
                "cut_count": 1,
                "profile_unit_weight": profile_unit_weight,
            },
        )
        effective_price = pricing_quantity * product_unit_price
        out.append(
            DealerProductVariantOptionOut(
                variant_key=variant_key,
                label=_format_length_label(variant_key),
                price=effective_price,
                effective_price=effective_price,
                in_stock=stock_map.get(variant_key),
                selection_priority=index,
                is_default=(index == 0),
            )
        )
    return out


def _build_other_material_variant_options(
    db: Session,
    *,
    product: Product,
    cart: Cart | None,
) -> list[DealerProductVariantOptionOut]:
    material = _get_other_material_source_or_raise(db, material_id=product.source_id)
    mode = resolve_other_material_mode(material)
    if not mode.uses_variant_stock:
        return []

    rows = (
        db.query(OtherMaterialVariant)
        .filter(
            OtherMaterialVariant.material_id == material.id,
            OtherMaterialVariant.is_active == True,  # noqa: E712
        )
        .order_by(OtherMaterialVariant.length_mm.asc(), OtherMaterialVariant.id.asc())
        .all()
    )
    variant_keys = [
        normalize_other_material_variant_key(row.length_mm)
        for row in rows
        if normalize_other_material_variant_key(row.length_mm)
    ]
    stock_map = _inventory_stock_by_variant_key(
        db,
        item_type="other_material",
        item_id=material.id,
        variant_keys=variant_keys,
    )
    default_unit_price = _resolve_product_unit_price(db, product=product, cart=cart)

    out: list[DealerProductVariantOptionOut] = []
    for index, row in enumerate(rows):
        variant_key = normalize_other_material_variant_key(row.length_mm)
        if not variant_key:
            continue
        effective_price = (
            Decimal(str(row.unit_price_override))
            if getattr(row, "unit_price_override", None) is not None
            else default_unit_price
        )
        out.append(
            DealerProductVariantOptionOut(
                variant_key=variant_key,
                label=str(getattr(row, "label", None) or _format_length_label(row.length_mm)),
                price=effective_price,
                effective_price=effective_price,
                in_stock=stock_map.get(variant_key),
                selection_priority=index,
                is_default=(index == 0),
            )
        )
    return out


def build_dealer_product_variant_options(
    db: Session,
    *,
    product: Product,
    cart: Cart | None = None,
) -> list[DealerProductVariantOptionOut]:
    if str(getattr(product, "sales_type", "") or "") == "varyantli":
        return _build_variant_product_options(db, product=product, cart=cart)
    if not is_component_source_product(product):
        return []

    source_type = str(getattr(product, "source_type", "") or "")
    if source_type == "profile":
        return _build_profile_variant_options(db, product=product, cart=cart)
    if source_type == "other_material":
        return _build_other_material_variant_options(db, product=product, cart=cart)
    return []


def build_dealer_product_display_unit(
    db: Session,
    *,
    product: Product,
) -> str:
    behavior = resolve_dealer_product_behavior(db, product=product)
    if not is_component_source_product(product):
        return str(getattr(product, "unit", None) or "adet")
    if behavior in {"count", "variant_count"}:
        return "adet"
    if behavior == "length":
        return "m"
    return "m2"


def build_dealer_product_form_defaults(
    db: Session,
    *,
    product: Product,
    cart: Cart | None = None,
) -> dict[str, Any]:
    behavior = resolve_dealer_product_behavior(db, product=product)
    variant_options = build_dealer_product_variant_options(db, product=product, cart=cart)
    defaults: dict[str, Any] = {"quantity": 1}
    if str(getattr(product, "sales_type", "") or "") == "varyantli" and variant_options:
        defaults["product_variant_id"] = variant_options[0].product_variant_id
    elif behavior == "variant_count" and variant_options:
        defaults["variant_key"] = variant_options[0].variant_key
    if behavior == "area":
        defaults["count"] = 1
    return defaults


def build_dealer_product_contract(
    db: Session,
    *,
    product: Product,
    cart: Cart | None = None,
) -> DealerProductContract:
    return DealerProductContract(
        behavior=resolve_dealer_product_behavior(db, product=product),
        variant_options=build_dealer_product_variant_options(db, product=product, cart=cart),
        display_unit=build_dealer_product_display_unit(db, product=product),
        form_defaults=build_dealer_product_form_defaults(db, product=product, cart=cart),
    )


def build_dealer_project_product_metadata_out(
    db: Session,
    *,
    row: CartProduct,
) -> DealerCartProductMetadataOut:
    metadata = normalize_project_product_metadata(
        getattr(row, "component_metadata", None),
        product=row.product,
    ) or {}
    behavior_snapshot = build_project_product_behavior_snapshot(
        metadata,
        product=row.product,
    ) or {}
    behavior = resolve_dealer_product_behavior(db, product=row.product)
    payload: dict[str, Any] = {"behavior": behavior}

    if behavior == "variant_count":
        source_type = str(getattr(row.product, "source_type", "") or "")
        variant_key = (
            normalize_other_material_variant_key(behavior_snapshot.get("variant_key", metadata.get("cut_length_mm")))
            if source_type == "profile"
            else normalize_other_material_variant_key(behavior_snapshot.get("variant_key", metadata.get("variant_key")))
        )
        if variant_key:
            payload["variant_key"] = variant_key
    elif behavior == "length":
        length_mm = behavior_snapshot.get("length_mm", metadata.get("cut_length_mm"))
        if length_mm is not None:
            payload["length_mm"] = Decimal(str(length_mm))
    elif behavior == "area":
        width_mm = behavior_snapshot.get("width_mm", metadata.get("width_mm"))
        height_mm = behavior_snapshot.get("height_mm", metadata.get("height_mm"))
        if width_mm is not None:
            payload["width_mm"] = Decimal(str(width_mm))
        if height_mm is not None:
            payload["height_mm"] = Decimal(str(height_mm))
        count_value = behavior_snapshot.get("count", metadata.get("count"))
        if count_value is None and Decimal(str(row.quantity or 0)) > 0:
            count_value = int(Decimal(str(row.quantity)))
        if count_value is not None:
            payload["count"] = int(count_value)

    return DealerCartProductMetadataOut.parse_obj(payload)


def serialize_dealer_project_product(db: Session, row: CartProduct) -> DealerCartProductOut:
    metadata = normalize_project_product_metadata(
        getattr(row, "component_metadata", None),
        product=row.product,
    )
    cart = getattr(row, "cart", None)
    contract = build_dealer_product_contract(db, product=row.product, cart=cart)
    pricing_quantity, _, _ = resolve_project_product_pricing_quantity(
        product=row.product,
        quantity=Decimal(str(row.quantity)),
        metadata=metadata,
    )
    line_total = pricing_quantity * Decimal(str(row.unit_price))
    return DealerCartProductOut(
        id=row.id,
        cart_id=row.cart_id,
        product_id=row.product_id,
        product_variant_id=row.product_variant_id,
        product_type=str(getattr(row.product, "product_type", None) or "component"),
        behavior=contract.behavior,
        variant_options=contract.variant_options,
        display_unit=contract.display_unit,
        form_defaults=contract.form_defaults,
        quantity=Decimal(str(row.quantity)),
        unit_price=Decimal(str(row.unit_price)),
        price_currency=str(row.price_currency or "TRY"),
        note=_normalize_note(getattr(row, "note", None)),
        metadata=build_dealer_project_product_metadata_out(db, row=row),
        same_source_group_id=_normalized_text(getattr(row, "same_source_group_id", None)),
        source_kind=_project_product_source_kind(row),
        inherited_source_lock_reason=_normalized_text(getattr(row, "inherited_source_lock_reason", None)),
        provenance_lineage_node_id=getattr(row, "provenance_lineage_node_id", None),
        is_active=bool(row.is_active),
        order_index=int(row.order_index or 0),
        created_at=row.created_at,
        updated_at=row.updated_at,
        product_name=_display_name(row),
        variant_label=_display_variant_label(row),
        product_photo_url=_display_product_photo_url(row),
        pricing_type=_display_pricing_type(row),
        unit=_display_unit_snapshot(row),
        line_total=line_total,
    )
