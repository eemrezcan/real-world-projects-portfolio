from __future__ import annotations

from typing import Any
from decimal import Decimal
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm import Session, selectinload

from app.models.other_material import OtherMaterial
from app.models.other_material_variant import OtherMaterialVariant
from app.models.profile import Profile
from app.models.profile_length import ProfileLength
from app.models.product import Product
from app.models.product_variant import ProductVariant
from app.models.cart import Cart
from app.models.cart import CartSystem
from app.models.cart import CartSystemGlass
from app.models.cart import CartSystemMaterial
from app.models.cart import CartSystemProfile
from app.models.cart import CartSystemRemote
from app.models.cart_product import CartProduct
from app.schemas.cart_product import (
    DealerProductVariantOptionOut,
    DealerCartProductAdd,
    DealerCartProductListOut,
    DealerCartProductMetadataOut,
    DealerCartProductOut,
    DealerCartProductUpdate,
    ProductBehavior,
    CartProductAdd,
    CartProductListOut,
    CartProductOut,
    CartProductUpdate,
)
from app.services import dealer_product_contract
from app.services.cart_product_components import (
    build_project_product_behavior_snapshot,
    is_component_source_product,
    normalize_project_product_metadata as normalize_component_metadata,
    resolve_project_product_pricing_quantity,
)
from app.services.other_materials import normalize_other_material_variant_key, resolve_other_material_mode
from app.services.pricing import resolve_item_price_with_fx


APPROVED_PROJECT_MUTATION_ERROR = "Siparis onaylanmis. Degisiklik talebi gonderiniz."
_PROJECT_PRODUCT_INHERITED_LOCK_REASON = "template_inherited"
_COMPONENT_SOURCE_BINDINGS = {
    "profile": (CartSystemProfile, CartSystemProfile.profile_id),
    "glass_type": (CartSystemGlass, CartSystemGlass.glass_type_id),
    "other_material": (CartSystemMaterial, CartSystemMaterial.material_id),
    "remote": (CartSystemRemote, CartSystemRemote.remote_id),
}

def _normalize_note(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None


def _project_product_options():
    return (
        selectinload(CartProduct.cart),
        selectinload(CartProduct.product),
        selectinload(CartProduct.product_variant),
    )


def normalize_project_product_note(value: str | None) -> str | None:
    return _normalize_note(value)


def normalize_project_product_metadata(
    value: dict[str, Any] | Any | None,
    *,
    product: Product | None = None,
    source_type: str | None = None,
) -> dict[str, Any] | None:
    return normalize_component_metadata(value, product=product, source_type=source_type)


def _get_project_or_raise(db: Session, cart_id: UUID) -> Cart:
    row = db.query(Cart).filter(Cart.id == cart_id).first()
    if row is None:
        raise ValueError("Cart not found")
    return row


def _ensure_project_is_draft(cart: Cart) -> None:
    if not bool(getattr(cart, "is_teklif", True)):
        raise ValueError(APPROVED_PROJECT_MUTATION_ERROR)


def _get_product_row(db: Session, product_id: UUID) -> Product | None:
    return (
        db.query(Product)
        .options(selectinload(Product.variants))
        .filter(
            Product.id == product_id,
            Product.is_deleted == False,  # noqa: E712
        )
        .first()
    )


def _get_catalog_product_or_raise(
    db: Session,
    product_id: UUID,
    *,
    require_catalog_visibility: bool,
) -> Product:
    row = _get_product_row(db, product_id)
    if row is None:
        raise ValueError("Product not found")
    if require_catalog_visibility and (not bool(row.is_active) or not bool(row.is_marketplace_visible)):
        raise ValueError("Product is not available in catalog")
    return row


def _get_catalog_variant_or_raise(
    db: Session,
    *,
    product_id: UUID,
    product_variant_id: UUID,
    require_catalog_visibility: bool,
) -> ProductVariant:
    row = (
        db.query(ProductVariant)
        .filter(
            ProductVariant.id == product_variant_id,
            ProductVariant.product_id == product_id,
        )
        .first()
    )
    if row is None:
        raise ValueError("Product variant not found")
    if require_catalog_visibility and (not bool(row.is_active) or not bool(row.is_marketplace_visible)):
        raise ValueError("Product variant is not available in catalog")
    return row


def resolve_project_product_catalog_base_price(product: Product, variant: ProductVariant | None) -> Decimal:
    if variant is not None and variant.price_override is not None:
        return Decimal(str(variant.price_override))
    return Decimal(str(product.base_price or 0))


def resolve_project_product_price_snapshot(
    db: Session,
    *,
    cart: Cart,
    product: Product,
    variant: ProductVariant | None,
) -> tuple[Decimal, str, Decimal]:
    resolved = resolve_item_price_with_fx(
        db,
        item_type="product",
        item_id=product.id,
        customer_id=cart.customer_id,
        dealer_id=cart.created_by,
        cart=cart,
        fallback_zero=True,
        variant_id=(variant.id if variant is not None else None),
    )
    return (
        Decimal(str(resolved.unit_price_try)),
        str(resolved.price_currency or "TRY"),
        Decimal(str(resolved.fx_rate_to_try or 1)),
    )


def resolve_project_product_unit_price(
    db: Session,
    *,
    cart: Cart,
    product: Product,
    variant: ProductVariant | None,
) -> Decimal:
    unit_price, _, _ = resolve_project_product_price_snapshot(
        db,
        cart=cart,
        product=product,
        variant=variant,
    )
    return unit_price


def build_project_product_snapshot_fields(
    *,
    product: Product,
    variant: ProductVariant | None,
) -> dict[str, str | None]:
    return {
        "product_name_snapshot": getattr(product, "name", None),
        "variant_label_snapshot": getattr(variant, "label", None),
        "product_photo_url_snapshot": getattr(product, "photo_url", None),
        "pricing_type_snapshot": getattr(product, "pricing_type", None) or "adetli",
        "unit_snapshot": getattr(product, "unit", None) or "adet",
    }


def resolve_project_product_pricing_basis(
    *,
    product: Product | None,
    quantity: Decimal | int | float | str,
    metadata: dict[str, Any] | None,
) -> tuple[Decimal, str, str]:
    return resolve_project_product_pricing_quantity(
        product=product,
        quantity=quantity,
        metadata=metadata,
    )


def _to_decimal(value: object, default: str = "0") -> Decimal:
    if value is None:
        return Decimal(default)
    return Decimal(str(value))


def _coerce_positive_integral(value: Decimal, *, field_name: str) -> int:
    if value <= Decimal("0"):
        raise ValueError(f"{field_name} must be positive")
    if value != value.to_integral_value():
        raise ValueError(f"{field_name} must be a whole number")
    return int(value)


def _format_length_label(length_mm: object) -> str:
    normalized = normalize_other_material_variant_key(length_mm)
    return f"{normalized} mm"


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
    return dealer_product_contract.resolve_dealer_product_behavior(db, product=product)


def build_dealer_product_variant_options(
    db: Session,
    *,
    product: Product,
) -> list[DealerProductVariantOptionOut]:
    return dealer_product_contract.build_dealer_product_variant_options(
        db,
        product=product,
        cart=None,
    )


def build_dealer_product_display_unit(
    db: Session,
    *,
    product: Product,
) -> str:
    return dealer_product_contract.build_dealer_product_display_unit(db, product=product)


def build_dealer_product_form_defaults(
    db: Session,
    *,
    product: Product,
) -> dict[str, Any]:
    return dealer_product_contract.build_dealer_product_form_defaults(
        db,
        product=product,
        cart=None,
    )


def _build_dealer_project_product_metadata_payload(
    db: Session,
    *,
    product: Product,
    quantity: Decimal,
    metadata: dict[str, Any] | None,
) -> DealerCartProductMetadataOut:
    behavior = resolve_dealer_product_behavior(db, product=product)
    normalized_metadata = metadata or {}
    behavior_snapshot = build_project_product_behavior_snapshot(
        normalized_metadata,
        product=product,
    ) or {}
    payload: dict[str, Any] = {"behavior": behavior}

    if behavior == "variant_count":
        source_type = str(getattr(product, "source_type", "") or "")
        variant_key = (
            normalize_other_material_variant_key(
                behavior_snapshot.get("variant_key", normalized_metadata.get("cut_length_mm"))
            )
            if source_type == "profile"
            else normalize_other_material_variant_key(
                behavior_snapshot.get("variant_key", normalized_metadata.get("variant_key"))
            )
        )
        if variant_key:
            payload["variant_key"] = variant_key
    elif behavior == "length":
        length_mm = behavior_snapshot.get("length_mm", normalized_metadata.get("cut_length_mm"))
        if length_mm is not None:
            payload["length_mm"] = Decimal(str(length_mm))
    elif behavior == "area":
        width_mm = behavior_snapshot.get("width_mm", normalized_metadata.get("width_mm"))
        height_mm = behavior_snapshot.get("height_mm", normalized_metadata.get("height_mm"))
        if width_mm is not None:
            payload["width_mm"] = Decimal(str(width_mm))
        if height_mm is not None:
            payload["height_mm"] = Decimal(str(height_mm))
        count_value = behavior_snapshot.get("count", normalized_metadata.get("count"))
        if count_value is None and quantity > 0:
            count_value = int(quantity)
        if count_value is not None:
            payload["count"] = int(count_value)

    return DealerCartProductMetadataOut.parse_obj(payload)


def normalize_dealer_project_product_metadata(
    db: Session,
    *,
    product: Product,
    quantity: Decimal,
    metadata,
) -> dict[str, Any] | None:
    expected_behavior = resolve_dealer_product_behavior(db, product=product)
    if metadata.behavior != expected_behavior:
        raise ValueError(f"metadata.behavior must be '{expected_behavior}'")

    if not is_component_source_product(product):
        return None

    source_type = str(getattr(product, "source_type", "") or "")
    _coerce_positive_integral(quantity, field_name="quantity")

    if source_type == "profile":
        profile = _get_profile_source_or_raise(db, profile_id=product.source_id)
        variant_key = normalize_other_material_variant_key(metadata.variant_key)
        if not variant_key:
            raise ValueError("metadata.variant_key must be a valid profile length")
        allowed_variant_keys = {
            option.variant_key
            for option in build_dealer_product_variant_options(db, product=product)
        }
        if allowed_variant_keys and variant_key not in allowed_variant_keys:
            raise ValueError("metadata.variant_key must belong to the selected profile length options")
        try:
            cut_length_mm = Decimal(str(variant_key))
        except Exception as exc:
            raise ValueError("metadata.variant_key must be numeric for profile products") from exc
        profile_unit_weight = Decimal(str(getattr(profile, "birim_agirlik", 0) or 0))
        base_payload = {
            "source_type": "profile",
            "behavior_snapshot": {
                "behavior": "variant_count",
                "variant_key": variant_key,
            },
            "profile_unit_weight": profile_unit_weight,
        }
        return normalize_project_product_metadata(base_payload, product=product)

    if source_type == "glass_type":
        base_payload = {
            "source_type": "glass_type",
            "behavior_snapshot": {
                "behavior": "area",
                "width_mm": metadata.width_mm,
                "height_mm": metadata.height_mm,
                "count": metadata.count,
            },
        }
        return normalize_project_product_metadata(base_payload, product=product)

    if source_type == "other_material":
        material = _get_other_material_source_or_raise(db, material_id=product.source_id)
        mode = resolve_other_material_mode(material)
        if mode.uses_variant_stock:
            variant_key = normalize_other_material_variant_key(metadata.variant_key)
            allowed_variant_keys = {
                option.variant_key
                for option in build_dealer_product_variant_options(db, product=product)
            }
            if allowed_variant_keys and variant_key not in allowed_variant_keys:
                raise ValueError("metadata.variant_key must belong to the selected material variant options")
            base_payload = {
                "source_type": "other_material",
                "behavior_snapshot": {
                    "behavior": "variant_count",
                    "variant_key": variant_key,
                },
            }
            return normalize_project_product_metadata(base_payload, product=product)
        if expected_behavior == "length":
            base_payload = {
                "source_type": "other_material",
                "behavior_snapshot": {
                    "behavior": "length",
                    "length_mm": metadata.length_mm,
                },
            }
            return normalize_project_product_metadata(base_payload, product=product)
        if expected_behavior == "area":
            base_payload = {
                "source_type": "other_material",
                "behavior_snapshot": {
                    "behavior": "area",
                    "width_mm": metadata.width_mm,
                    "height_mm": metadata.height_mm,
                    "count": metadata.count,
                },
            }
            return normalize_project_product_metadata(base_payload, product=product)
        return None

    if source_type == "remote":
        return None

    raise ValueError("Unsupported component product behavior source")


def sanitize_existing_dealer_component_metadata(
    *,
    product: Product,
    metadata: dict[str, Any] | None,
) -> dict[str, Any] | None:
    normalized_metadata = normalize_project_product_metadata(metadata, product=product)
    if not is_component_source_product(product) or normalized_metadata is None:
        return normalized_metadata
    if str(getattr(product, "source_type", "") or "") != "profile":
        return normalized_metadata
    sanitized = dict(normalized_metadata)
    sanitized.pop("total_weight_kg", None)
    sanitized.pop("cut_count", None)
    return normalize_project_product_metadata(sanitized, product=product)


def project_product_migrated_key(row: CartProduct | None) -> tuple[str, UUID] | None:
    if row is None:
        return None
    migrated_from_type = getattr(row, "migrated_from_type", None)
    migrated_from_id = getattr(row, "migrated_from_id", None)
    if migrated_from_type in (None, "") or migrated_from_id is None:
        return None
    return str(migrated_from_type), migrated_from_id


def build_project_product_inventory_snapshot_fields(
    db: Session,
    *,
    product: Product,
    variant: ProductVariant | None,
    quantity: Decimal | int | float | str,
    metadata: dict[str, Any] | None = None,
) -> dict[str, Decimal | str | UUID | None]:
    from app.services import inventory as inventory_service

    inventory_item = inventory_service._resolve_product_inventory_item(
        db,
        product=product,
        product_variant=variant,
        metadata=metadata,
    )
    if inventory_item is None:
        return {
            "inventory_item_id_snapshot": None,
            "inventory_item_type_snapshot": None,
            "inventory_variant_key_snapshot": None,
            "qty_base_snapshot": None,
        }

    expected_item_id = getattr(variant, "id", None) or product.id
    inventory_service._validate_product_inventory_item(
        product,
        inventory_item,
        expected_product_item_id=expected_item_id,
    )
    inventory_basis = inventory_service._resolve_project_product_inventory_basis(
        db,
        product=product,
        quantity=quantity,
        metadata=metadata,
        inventory_item=inventory_item,
    )
    if inventory_basis is None:
        return {
            "inventory_item_id_snapshot": None,
            "inventory_item_type_snapshot": None,
            "inventory_variant_key_snapshot": None,
            "qty_base_snapshot": None,
        }
    _item_type, _item_id, _variant_key, _base_uom, inventory_qty = inventory_basis
    qty_base = Decimal(str(inventory_qty)) * Decimal(str(inventory_item.factor_to_base or 1))
    return {
        "inventory_item_id_snapshot": inventory_item.id,
        "inventory_item_type_snapshot": str(inventory_item.item_type),
        "inventory_variant_key_snapshot": inventory_item.variant_key,
        "qty_base_snapshot": qty_base,
    }


def _backfill_project_product_snapshot_fields(
    row: CartProduct,
    *,
    product: Product,
    variant: ProductVariant | None,
) -> bool:
    changed = False
    for field_name, value in build_project_product_snapshot_fields(product=product, variant=variant).items():
        if getattr(row, field_name) in (None, "") and value not in (None, ""):
            setattr(row, field_name, value)
            changed = True
    return changed


def sync_project_product_inventory_snapshot_row(
    db: Session,
    *,
    row: CartProduct,
    product: Product,
    variant: ProductVariant | None,
    preserve_existing_binding: bool,
) -> bool:
    changed = False
    snapshot_fields = build_project_product_inventory_snapshot_fields(
        db,
        product=product,
        variant=variant,
        quantity=Decimal(str(row.quantity or 0)),
        metadata=getattr(row, "component_metadata", None),
    )
    binding_fields = (
        "inventory_item_id_snapshot",
        "inventory_item_type_snapshot",
        "inventory_variant_key_snapshot",
    )
    qty_field = "qty_base_snapshot"

    if not preserve_existing_binding:
        for field_name in binding_fields:
            value = snapshot_fields[field_name]
            if getattr(row, field_name) != value:
                setattr(row, field_name, value)
                changed = True
    else:
        if getattr(row, qty_field) != snapshot_fields[qty_field]:
            setattr(row, qty_field, snapshot_fields[qty_field])
            changed = True
        for field_name in binding_fields:
            if getattr(row, field_name) in (None, "") and snapshot_fields[field_name] not in (None, ""):
                setattr(row, field_name, snapshot_fields[field_name])
                changed = True
        return changed

    if getattr(row, qty_field) != snapshot_fields[qty_field]:
        setattr(row, qty_field, snapshot_fields[qty_field])
        changed = True
    return changed


def resolve_project_product_selection(
    db: Session,
    *,
    product_id: UUID,
    product_variant_id: UUID | None,
    require_catalog_visibility: bool = True,
) -> tuple[Product, ProductVariant | None]:
    product = _get_catalog_product_or_raise(
        db,
        product_id,
        require_catalog_visibility=require_catalog_visibility,
    )
    variant = None

    if product.sales_type == "varyantli":
        if product_variant_id is None:
            raise ValueError("Variant products require product_variant_id")
        variant = _get_catalog_variant_or_raise(
            db,
            product_id=product.id,
            product_variant_id=product_variant_id,
            require_catalog_visibility=require_catalog_visibility,
        )
    elif product_variant_id is not None:
        raise ValueError("Standard products cannot accept product_variant_id")

    return product, variant


def _next_order_index(db: Session, cart_id: UUID) -> int:
    max_value = (
        db.query(func.max(CartProduct.order_index))
        .filter(CartProduct.cart_id == cart_id)
        .scalar()
    )
    if max_value is None:
        return 0
    return int(max_value) + 1


def get_next_project_product_order_index(db: Session, *, cart_id: UUID) -> int:
    return _next_order_index(db, cart_id)


def _project_product_query(db: Session):
    return db.query(CartProduct).options(*_project_product_options())


def _get_project_product_row(
    db: Session,
    *,
    cart_id: UUID,
    cart_product_id: UUID,
) -> CartProduct | None:
    return (
        _project_product_query(db)
        .filter(
            CartProduct.id == cart_product_id,
            CartProduct.cart_id == cart_id,
        )
        .first()
    )


def _display_name(row: CartProduct) -> str:
    if row.product_name_snapshot not in (None, ""):
        return str(row.product_name_snapshot)
    product = row.product
    return str(getattr(product, "name", "") or "")


def _display_variant_label(row: CartProduct) -> str | None:
    if row.variant_label_snapshot not in (None, ""):
        return str(row.variant_label_snapshot)
    variant = row.product_variant
    value = getattr(variant, "label", None)
    return str(value) if value not in (None, "") else None


def _display_product_photo_url(row: CartProduct) -> str | None:
    if row.product_photo_url_snapshot not in (None, ""):
        return str(row.product_photo_url_snapshot)
    product = row.product
    value = getattr(product, "photo_url", None)
    return str(value) if value not in (None, "") else None


def _display_pricing_type(row: CartProduct) -> str:
    if row.pricing_type_snapshot not in (None, ""):
        return str(row.pricing_type_snapshot)
    product = row.product
    return str(getattr(product, "pricing_type", None) or "adetli")


def _display_unit(row: CartProduct) -> str:
    if row.unit_snapshot not in (None, ""):
        return str(row.unit_snapshot)
    product = row.product
    return str(getattr(product, "unit", None) or "adet")


def _normalized_text(value: object) -> str | None:
    if value in (None, ""):
        return None
    normalized = str(value).strip()
    return normalized or None


def _normalize_uuid(value: object) -> UUID | None:
    if value in (None, ""):
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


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


def _resolve_project_product_lineage_projection(
    db: Session,
    *,
    row: CartProduct,
    product: Product | None,
) -> tuple[str | None, str | None, UUID | None] | None:
    if product is None:
        return None

    source_type = str(getattr(product, "source_type", "") or "").strip()
    source_id = getattr(product, "source_id", None)
    binding = _COMPONENT_SOURCE_BINDINGS.get(source_type)
    if binding is None or source_id is None:
        return None

    project_item_model, project_item_source_attr = binding
    query = (
        db.query(
            CartSystem.same_source_group_id,
            CartSystem.effective_cart_selection_target_lineage_node_id,
            CartSystem.lineage_node_id,
            CartSystem.source_kind,
        )
        .join(project_item_model, project_item_model.cart_system_id == CartSystem.id)
        .filter(
            CartSystem.cart_id == row.cart_id,
            project_item_source_attr == source_id,
            CartSystem.resolution_state != "auto_removed",
        )
    )
    if hasattr(project_item_model, "is_cart_active"):
        query = query.filter(project_item_model.is_cart_active == True)  # noqa: E712

    distinct_candidates: set[tuple[str | None, str, UUID | None]] = set()
    for same_source_group_id, effective_target_lineage_node_id, lineage_node_id, source_kind in query.all():
        normalized_group_id = _normalized_text(same_source_group_id)
        normalized_source_kind = "inherited" if str(source_kind or "").strip().lower() == "inherited" else "local"
        normalized_provenance_lineage_node_id = (
            _normalize_uuid(effective_target_lineage_node_id)
            or _normalize_uuid(lineage_node_id)
        )
        distinct_candidates.add(
            (
                normalized_group_id,
                normalized_source_kind,
                normalized_provenance_lineage_node_id,
            )
        )

    if len(distinct_candidates) != 1:
        return None

    same_source_group_id, source_kind, provenance_lineage_node_id = distinct_candidates.pop()
    inherited_source_lock_reason = (
        _PROJECT_PRODUCT_INHERITED_LOCK_REASON
        if source_kind == "inherited"
        else None
    )
    if source_kind != "inherited":
        provenance_lineage_node_id = None
    return same_source_group_id, inherited_source_lock_reason, provenance_lineage_node_id


def sync_project_product_lineage_projection_row(
    db: Session,
    *,
    row: CartProduct,
    product: Product | None = None,
    preserve_existing_when_unresolved: bool = False,
) -> bool:
    resolved_projection = _resolve_project_product_lineage_projection(
        db,
        row=row,
        product=product or getattr(row, "product", None),
    )
    if resolved_projection is None and preserve_existing_when_unresolved:
        return False

    expected_same_source_group_id: str | None = None
    expected_lock_reason: str | None = None
    expected_provenance_lineage_node_id: UUID | None = None
    if resolved_projection is not None:
        (
            expected_same_source_group_id,
            expected_lock_reason,
            expected_provenance_lineage_node_id,
        ) = resolved_projection

    changed = False
    if _normalized_text(getattr(row, "same_source_group_id", None)) != expected_same_source_group_id:
        row.same_source_group_id = expected_same_source_group_id
        changed = True
    if _normalized_text(getattr(row, "inherited_source_lock_reason", None)) != expected_lock_reason:
        row.inherited_source_lock_reason = expected_lock_reason
        changed = True
    if _normalize_uuid(getattr(row, "provenance_lineage_node_id", None)) != expected_provenance_lineage_node_id:
        row.provenance_lineage_node_id = expected_provenance_lineage_node_id
        changed = True
    return changed


def _raise_lineage_mutation_forbidden(
    *,
    cart_product_id: UUID,
    lock_reason: str,
) -> None:
    raise HTTPException(
        status_code=409,
        detail={
            "error_code": "LINEAGE_MUTATION_FORBIDDEN",
            "message": "Inherited cart product rows are immutable.",
            "details": {
                "cart_product_id": str(cart_product_id),
                "lock_reason": lock_reason,
            },
            "retryable": False,
        },
    )


def _raise_same_source_group_locked(
    *,
    cart_product_id: UUID,
    same_source_group_id: str,
    lock_reason: str,
) -> None:
    raise HTTPException(
        status_code=409,
        detail={
            "error_code": "SAME_SOURCE_GROUP_LOCKED",
            "message": "The selected same-source group is currently immutable.",
            "details": {
                "cart_product_id": str(cart_product_id),
                "same_source_group_id": same_source_group_id,
                "lock_reason": lock_reason,
            },
            "retryable": False,
        },
    )


def ensure_same_source_product_mutation_allowed(
    row: CartProduct,
) -> None:
    source_kind = _project_product_source_kind(row)
    same_source_group_id = _normalized_text(getattr(row, "same_source_group_id", None))
    lock_reason = _normalized_text(getattr(row, "inherited_source_lock_reason", None))
    if source_kind != "inherited":
        return
    if same_source_group_id is not None:
        _raise_same_source_group_locked(
            cart_product_id=row.id,
            same_source_group_id=same_source_group_id,
            lock_reason=lock_reason or "inherited_same_source",
        )
    _raise_lineage_mutation_forbidden(
        cart_product_id=row.id,
        lock_reason=lock_reason or "inherited_source",
    )


def serialize_project_product(row: CartProduct) -> CartProductOut:
    product = row.product
    metadata = normalize_project_product_metadata(
        getattr(row, "component_metadata", None),
        product=product,
    )
    pricing_quantity, pricing_uom, line_total_formula = resolve_project_product_pricing_basis(
        product=product,
        quantity=Decimal(str(row.quantity)),
        metadata=metadata,
    )
    line_total = pricing_quantity * Decimal(str(row.unit_price))
    return CartProductOut(
        id=row.id,
        cart_id=row.cart_id,
        product_id=row.product_id,
        product_variant_id=row.product_variant_id,
        product_type=str(getattr(product, "product_type", None) or "component"),
        source_type=getattr(product, "source_type", None),
        source_id=getattr(product, "source_id", None),
        source_variant_id=getattr(product, "source_variant_id", None),
        quantity=Decimal(str(row.quantity)),
        pricing_quantity=pricing_quantity,
        pricing_uom=pricing_uom,
        unit_price=Decimal(str(row.unit_price)),
        price_currency=row.price_currency or "TRY",
        note=row.note,
        metadata=metadata,
        migrated_from_type=getattr(row, "migrated_from_type", None),
        migrated_from_id=getattr(row, "migrated_from_id", None),
        same_source_group_id=_normalized_text(getattr(row, "same_source_group_id", None)),
        source_kind=_project_product_source_kind(row),
        inherited_source_lock_reason=_normalized_text(getattr(row, "inherited_source_lock_reason", None)),
        provenance_lineage_node_id=getattr(row, "provenance_lineage_node_id", None),
        is_active=bool(row.is_active),
        order_index=int(row.order_index or 0),
        created_at=row.created_at,
        updated_at=row.updated_at,
        product_name=_display_name(row),
        product_name_snapshot=row.product_name_snapshot,
        variant_label=_display_variant_label(row),
        variant_label_snapshot=row.variant_label_snapshot,
        product_photo_url=_display_product_photo_url(row),
        product_photo_url_snapshot=row.product_photo_url_snapshot,
        pricing_type=_display_pricing_type(row),
        pricing_type_snapshot=row.pricing_type_snapshot,
        unit=_display_unit(row),
        unit_snapshot=row.unit_snapshot,
        inventory_item_id_snapshot=row.inventory_item_id_snapshot,
        inventory_item_type_snapshot=row.inventory_item_type_snapshot,
        inventory_variant_key_snapshot=row.inventory_variant_key_snapshot,
        qty_base_snapshot=(
            Decimal(str(row.qty_base_snapshot))
            if row.qty_base_snapshot is not None
            else None
        ),
        line_total_formula=line_total_formula,
        line_total=line_total,
    )


def serialize_dealer_project_product_metadata(
    db: Session,
    *,
    row: CartProduct,
) -> DealerCartProductMetadataOut:
    return dealer_product_contract.build_dealer_project_product_metadata_out(db, row=row)


def serialize_dealer_project_product(db: Session, row: CartProduct) -> DealerCartProductOut:
    return dealer_product_contract.serialize_dealer_project_product(db, row)


def get_project_products(db: Session, cart_id: UUID) -> CartProductListOut:
    rows = (
        _project_product_query(db)
        .filter(CartProduct.cart_id == cart_id)
        .order_by(CartProduct.order_index.asc(), CartProduct.created_at.asc())
        .all()
    )
    items = [serialize_project_product(row) for row in rows]
    total_price = sum((item.line_total for item in items if item.is_active), Decimal("0"))
    return CartProductListOut(items=items, total_price=total_price)


def get_dealer_project_products(db: Session, cart_id: UUID) -> DealerCartProductListOut:
    rows = (
        _project_product_query(db)
        .filter(CartProduct.cart_id == cart_id)
        .order_by(CartProduct.order_index.asc(), CartProduct.created_at.asc())
        .all()
    )
    items = [serialize_dealer_project_product(db, row) for row in rows]
    total_price = sum((item.line_total for item in items if item.is_active), Decimal("0"))
    return DealerCartProductListOut(items=items, total_price=total_price)


def refresh_project_product_price_snapshots(
    db: Session,
    *,
    cart_id: UUID,
    include_inactive: bool = False,
    refresh_inventory_binding: bool = True,
) -> int:
    cart = _get_project_or_raise(db, cart_id)
    query = (
        _project_product_query(db)
        .filter(CartProduct.cart_id == cart_id)
        .order_by(CartProduct.created_at.asc(), CartProduct.id.asc())
    )
    if not include_inactive:
        query = query.filter(CartProduct.is_active == True)  # noqa: E712

    rows = query.all()
    updated = 0
    for row in rows:
        product = row.product
        variant = row.product_variant if row.product_variant_id is not None else None
        if product is None:
            raise ValueError("Cart product references missing product")
        if row.product_variant_id is not None and variant is None:
            raise ValueError("Cart product references missing product variant")
        unit_price, price_currency, fx_rate_to_try = resolve_project_product_price_snapshot(
            db,
            cart=cart,
            product=product,
            variant=variant,
        )
        row.unit_price = unit_price
        row.price_currency = price_currency
        row.fx_rate_to_try = fx_rate_to_try
        _backfill_project_product_snapshot_fields(
            row,
            product=product,
            variant=variant,
        )
        sync_project_product_inventory_snapshot_row(
            db,
            row=row,
            product=product,
            variant=variant,
            preserve_existing_binding=not refresh_inventory_binding,
        )
        sync_project_product_lineage_projection_row(
            db,
            row=row,
            product=product,
            preserve_existing_when_unresolved=not bool(getattr(row, "is_active", True)),
        )
        db.add(row)
        updated += 1
    db.flush()
    return updated


def add_product_to_project(
    db: Session,
    cart_id: UUID,
    data: CartProductAdd | DealerCartProductAdd,
    *,
    commit: bool = True,
    enforce_draft: bool = True,
) -> CartProduct:
    cart = _get_project_or_raise(db, cart_id)
    if enforce_draft:
        _ensure_project_is_draft(cart)

    product, variant = resolve_project_product_selection(
        db,
        product_id=data.product_id,
        product_variant_id=data.product_variant_id,
        require_catalog_visibility=True,
    )
    if isinstance(data, DealerCartProductAdd):
        component_metadata = normalize_dealer_project_product_metadata(
            db,
            product=product,
            quantity=Decimal(str(data.quantity)),
            metadata=data.metadata,
        )
    else:
        component_metadata = normalize_project_product_metadata(data.metadata, product=product)

    row = CartProduct(
        cart_id=cart_id,
        product_id=product.id,
        product_variant_id=getattr(variant, "id", None),
        quantity=data.quantity,
        unit_price=Decimal("0"),
        price_currency="TRY",
        fx_rate_to_try=Decimal("1"),
        note=_normalize_note(data.note),
        component_metadata=component_metadata,
        **build_project_product_snapshot_fields(product=product, variant=variant),
        is_active=True,
        order_index=_next_order_index(db, cart_id),
    )
    unit_price, price_currency, fx_rate_to_try = resolve_project_product_price_snapshot(
        db,
        cart=cart,
        product=product,
        variant=variant,
    )
    row.unit_price = unit_price
    row.price_currency = price_currency
    row.fx_rate_to_try = fx_rate_to_try
    for field_name, value in build_project_product_inventory_snapshot_fields(
        db,
        product=product,
        variant=variant,
        quantity=Decimal(str(data.quantity)),
        metadata=component_metadata,
    ).items():
        setattr(row, field_name, value)
    sync_project_product_lineage_projection_row(
        db,
        row=row,
        product=product,
    )
    db.add(row)
    if commit:
        db.commit()
    else:
        db.flush()
    return _get_project_product_row(db, cart_id=cart_id, cart_product_id=row.id) or row


def update_project_product(
    db: Session,
    cart_id: UUID,
    cart_product_id: UUID,
    data: CartProductUpdate | DealerCartProductUpdate,
    *,
    commit: bool = True,
    enforce_draft: bool = True,
) -> CartProduct | None:
    cart = _get_project_or_raise(db, cart_id)
    if enforce_draft:
        _ensure_project_is_draft(cart)

    row = _get_project_product_row(db, cart_id=cart_id, cart_product_id=cart_product_id)
    if row is None:
        return None
    ensure_same_source_product_mutation_allowed(row)

    payload = data.dict(exclude_unset=True)
    if "quantity" in payload:
        row.quantity = payload["quantity"]
        if isinstance(data, DealerCartProductUpdate) and "metadata" not in payload:
            row.component_metadata = sanitize_existing_dealer_component_metadata(
                product=row.product,
                metadata=getattr(row, "component_metadata", None),
            )
    if "note" in payload:
        row.note = _normalize_note(payload["note"])
    if "metadata" in payload:
        if isinstance(data, DealerCartProductUpdate):
            if data.metadata is None:
                raise ValueError("metadata cannot be null")
            row.component_metadata = normalize_dealer_project_product_metadata(
                db,
                product=row.product,
                quantity=Decimal(str(row.quantity)),
                metadata=data.metadata,
            )
        else:
            row.component_metadata = normalize_project_product_metadata(payload["metadata"], product=row.product)
    if "is_active" in payload:
        row.is_active = bool(payload["is_active"])
    if "order_index" in payload:
        row.order_index = int(payload["order_index"])

    product = row.product
    variant = row.product_variant if row.product_variant_id is not None else None
    if product is None:
        raise ValueError("Cart product references missing product")
    if row.product_variant_id is not None and variant is None:
        raise ValueError("Cart product references missing product variant")
    sync_project_product_inventory_snapshot_row(
        db,
        row=row,
        product=product,
        variant=variant,
        preserve_existing_binding=False,
    )
    sync_project_product_lineage_projection_row(
        db,
        row=row,
        product=product,
        preserve_existing_when_unresolved=(
            str(getattr(row, "resolution_state", "active") or "active") == "auto_removed"
            or not bool(getattr(row, "is_active", True))
        ),
    )

    db.add(row)
    if commit:
        db.commit()
    else:
        db.flush()
    return _get_project_product_row(db, cart_id=cart_id, cart_product_id=cart_product_id)


def remove_product_from_project(
    db: Session,
    cart_id: UUID,
    cart_product_id: UUID,
    *,
    commit: bool = True,
    enforce_draft: bool = True,
) -> bool:
    cart = _get_project_or_raise(db, cart_id)
    if enforce_draft:
        _ensure_project_is_draft(cart)

    deleted = (
        _get_project_product_row(db, cart_id=cart_id, cart_product_id=cart_product_id)
    )
    if deleted is None:
        return False
    ensure_same_source_product_mutation_allowed(deleted)
    db.delete(deleted)
    if commit:
        db.commit()
    else:
        db.flush()
    return True
