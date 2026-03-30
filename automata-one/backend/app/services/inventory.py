from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional, Literal, Any
from uuid import UUID, uuid4

from fastapi.encoders import jsonable_encoder
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.core.exceptions import (
    FailedStockTxError,
    InProgressStockTxError,
    InsufficientStockError,
    PriceSyncRequiredError,
    CartRequirementsValidationError,
)
from app.models.app_user import AppUser
from app.models.glass_type import GlassType
from app.models.inventory import InventoryAuditSnapshot, InventoryItem, InventoryMovement, CartInventoryTx
from app.models.inventory_config import InventoryConfig
from app.models.other_material import OtherMaterial
from app.models.order_version import OrderVersion
from app.models.product import Product
from app.models.product_variant import ProductVariant
from app.models.profile import Profile
from app.models.profile_length import ProfileLength
from app.models.cart import (
    Cart,
    CartSystem,
    CartSystemGlass,
    CartSystemMaterial,
    CartSystemProfile,
    CartSystemRemote,
)
from app.models.cart_optimization import CartOptimization
from app.models.cart_profile_deduction import CartProfileDeduction
from app.models.cart_product import CartProduct
from app.services.material_strategies import get_strategy
from app.services.other_materials import (
    inventory_uom_for_other_material,
    list_active_other_material_variant_keys,
    normalize_other_material_optimization_type,
    normalize_other_material_variant_key,
    resolve_other_material_mode,
    resolve_other_material_mode_from_values,
)
from app.services.optimization_contract import (
    build_profile_engine_snapshot,
    resolve_other_material_engine_metadata,
)
from app.models.remote import Remote
from app.schemas.inventory import (
    InventoryItemProfileUpsertIn,
    ManualInventoryMovementIn,
    ProfileDeductionIn,
)
from app.schemas.cart import OptimizationDeductionIn
from app.services.cart_pricing import ensure_project_prices_synced
from app.services.cart_product_components import build_project_product_metadata_view


RequirementKey = tuple[str, str, UUID, Optional[str], str]
DeltaOperation = tuple[RequirementKey, InventoryItem, Decimal, Decimal, Decimal, Optional[str]]
SYSTEM_SOURCE_BUCKET = "system"
PRODUCT_SOURCE_BUCKET = "product"


def _to_decimal(value: object, default: str = "0") -> Decimal:
    if value is None:
        return Decimal(default)
    return Decimal(str(value))


def _as_uuid(value: object) -> Optional[UUID]:
    try:
        return UUID(str(value))
    except Exception:
        return None


def birim_to_uom(birim: Optional[str]) -> str:
    mapping = {"ADET": "ADET", "M": "M", "KG": "KG", "M2": "M2"}
    return mapping.get((birim or "ADET").upper(), "ADET")


def product_unit_to_uom(unit: Optional[str]) -> str:
    mapping = {"adet": "ADET", "m": "M", "kg": "KG", "m2": "M2"}
    return mapping.get(str(unit or "adet").strip().lower(), "ADET")


def _normalize_variant_key(value: object) -> str:
    return normalize_other_material_variant_key(value)


def _normalize_profile_variant_key(value: object) -> str:
    cleaned = str(value).strip()
    if not cleaned:
        return cleaned
    try:
        return _normalize_variant_key(cleaned)
    except Exception:
        return cleaned


def _normalize_requirement_source_bucket(value: object) -> str:
    if str(value or "").strip().lower() == PRODUCT_SOURCE_BUCKET:
        return PRODUCT_SOURCE_BUCKET
    return SYSTEM_SOURCE_BUCKET


def _movement_source_type_for_delta(
    *,
    source_bucket: str,
    qty_delta: Decimal,
) -> str:
    if qty_delta > 0:
        return "stock_return"
    if source_bucket == PRODUCT_SOURCE_BUCKET:
        return "direct_product_sale"
    return "system_optimization"


def ensure_catalog_inventory_items(
    db: Session,
    *,
    item_type: str,
    item_id: UUID,
    variant_keys: Optional[list[str]] = None,
    min_qty_base: Decimal = Decimal("0"),
    current_qty_base: Decimal = Decimal("0"),
) -> tuple[list[InventoryItem], list[str]]:
    supported_types = {"profile", "glass", "remote", "other_material", "product"}
    if item_type not in supported_types:
        raise ValueError(f"Unsupported item_type: {item_type}")

    normalized_min_qty_base = _to_decimal(min_qty_base)
    normalized_current_qty_base = _to_decimal(current_qty_base)
    if normalized_min_qty_base < Decimal("0"):
        raise ValueError("min_qty_base cannot be negative")
    if normalized_current_qty_base < Decimal("0"):
        raise ValueError("current_qty_base cannot be negative")

    def _normalize_variant_keys(raw_keys: Optional[list[str]]) -> Optional[list[str]]:
        if raw_keys is None:
            return None
        normalized: list[str] = []
        seen: set[str] = set()
        for raw_key in raw_keys:
            cleaned = str(raw_key).strip()
            if not cleaned:
                raise ValueError("variant_keys cannot contain empty values")
            if cleaned in seen:
                continue
            seen.add(cleaned)
            normalized.append(cleaned)
        return normalized

    normalized_variant_keys = _normalize_variant_keys(variant_keys)
    created_items: list[InventoryItem] = []
    skipped_keys: list[str] = []

    def _mark_skipped(variant_key: Optional[str]) -> None:
        skipped_keys.append("null" if variant_key is None else variant_key)

    def _try_create(
        *,
        _item_type: str,
        _item_id: UUID,
        _variant_key: Optional[str],
        _base_uom: str,
    ) -> Optional[InventoryItem]:
        existing = (
            db.query(InventoryItem)
            .filter(
                InventoryItem.item_type == _item_type,
                InventoryItem.item_id == _item_id,
                InventoryItem.variant_key == _variant_key,
            )
            .first()
        )
        if existing is not None:
            _mark_skipped(_variant_key)
            return None

        savepoint = db.begin_nested()
        try:
            item = InventoryItem(
                item_type=_item_type,
                item_id=_item_id,
                variant_key=_variant_key,
                base_uom=_base_uom,
                factor_to_base=Decimal("1"),
                current_qty_base=normalized_current_qty_base,
                min_qty_base=normalized_min_qty_base,
                is_active=True,
            )
            db.add(item)
            db.flush()
            savepoint.commit()
            return item
        except IntegrityError:
            savepoint.rollback()
            _mark_skipped(_variant_key)
            return None

    if item_type == "profile":
        profile_row = (
            db.query(Profile.id)
            .filter(
                Profile.id == item_id,
                Profile.is_deleted == False,  # noqa: E712
            )
            .first()
        )
        if profile_row is None:
            raise ValueError("Profile not found")

        length_rows = (
            db.query(ProfileLength.length_mm)
            .filter(
                ProfileLength.profile_id == item_id,
                ProfileLength.is_active == True,  # noqa: E712
            )
            .order_by(ProfileLength.length_mm.asc())
            .all()
        )
        available_variant_keys: list[str] = []
        available_variant_set: set[str] = set()
        for (length_mm,) in length_rows:
            normalized_key = _normalize_variant_key(length_mm)
            if normalized_key in available_variant_set:
                continue
            available_variant_set.add(normalized_key)
            available_variant_keys.append(normalized_key)

        if not available_variant_keys:
            raise ValueError("Profile has no active lengths")

        allowed_variant_keys = set(available_variant_keys)

        if normalized_variant_keys is None:
            target_variant_keys = available_variant_keys
        else:
            invalid_variant_keys = [key for key in normalized_variant_keys if key not in allowed_variant_keys]
            if invalid_variant_keys:
                raise ValueError(f"Invalid profile variant_keys: {', '.join(invalid_variant_keys)}")
            target_variant_keys = normalized_variant_keys

        for variant_key in target_variant_keys:
            created_item = _try_create(
                _item_type="profile",
                _item_id=item_id,
                _variant_key=variant_key,
                _base_uom="ADET",
            )
            if created_item is not None:
                created_items.append(created_item)

    elif item_type == "glass":
        glass_row = (
            db.query(GlassType.id)
            .filter(
                GlassType.id == item_id,
                GlassType.is_deleted == False,  # noqa: E712
            )
            .first()
        )
        if glass_row is None:
            raise ValueError("Glass type not found")

        created_item = _try_create(
            _item_type="glass",
            _item_id=item_id,
            _variant_key=None,
            _base_uom="M2",
        )
        if created_item is not None:
            created_items.append(created_item)

    elif item_type == "remote":
        remote_row = (
            db.query(Remote.id)
            .filter(
                Remote.id == item_id,
                Remote.is_deleted == False,  # noqa: E712
            )
            .first()
        )
        if remote_row is None:
            raise ValueError("Remote not found")

        created_item = _try_create(
            _item_type="remote",
            _item_id=item_id,
            _variant_key=None,
            _base_uom="ADET",
        )
        if created_item is not None:
            created_items.append(created_item)

    elif item_type == "other_material":
        material_row = (
            db.query(
                OtherMaterial.id,
                OtherMaterial.birim,
                OtherMaterial.varyantli,
                OtherMaterial.satis_turu,
                OtherMaterial.optimizasyon_turu,
            )
            .filter(
                OtherMaterial.id == item_id,
                OtherMaterial.is_deleted == False,  # noqa: E712
            )
            .first()
        )
        if material_row is None:
            raise ValueError("Other material not found")

        mode = resolve_other_material_mode(material_row)
        base_uom = inventory_uom_for_other_material(mode, birim=material_row.birim)

        if mode.uses_variant_stock:
            available_variant_keys = list_active_other_material_variant_keys(db, material_id=item_id)
            available_variant_set = set(available_variant_keys)
            if not available_variant_keys:
                raise ValueError("No active variants found for varyantli material")

            if normalized_variant_keys is None:
                target_variant_keys = available_variant_keys
            else:
                invalid_variant_keys = [key for key in normalized_variant_keys if key not in available_variant_set]
                if invalid_variant_keys:
                    raise ValueError(f"Invalid other_material variant_keys: {', '.join(invalid_variant_keys)}")
                target_variant_keys = normalized_variant_keys

            for variant_key in target_variant_keys:
                created_item = _try_create(
                    _item_type="other_material",
                    _item_id=item_id,
                    _variant_key=variant_key,
                    _base_uom=base_uom,
                )
                if created_item is not None:
                    created_items.append(created_item)
        else:
            created_item = _try_create(
                _item_type="other_material",
                _item_id=item_id,
                _variant_key=None,
                _base_uom=base_uom,
            )
            if created_item is not None:
                created_items.append(created_item)

    elif item_type == "product":
        if normalized_variant_keys not in (None, []):
            raise ValueError("variant_keys is not supported for product inventory cards")

        variant_row = (
            db.query(
                ProductVariant.id,
                ProductVariant.product_id,
                Product.unit,
            )
            .join(Product, Product.id == ProductVariant.product_id)
            .filter(
                ProductVariant.id == item_id,
                Product.is_deleted == False,  # noqa: E712
            )
            .first()
        )
        if variant_row is not None:
            created_item = _try_create(
                _item_type="product",
                _item_id=item_id,
                _variant_key=None,
                _base_uom=product_unit_to_uom(variant_row.unit),
            )
            if created_item is not None:
                created_items.append(created_item)
            return created_items, skipped_keys

        product_row = (
            db.query(Product.id, Product.unit, Product.sales_type)
            .filter(
                Product.id == item_id,
                Product.is_deleted == False,  # noqa: E712
            )
            .first()
        )
        if product_row is None:
            raise ValueError("Product or product variant not found")
        if str(product_row.sales_type) != "standart":
            raise ValueError("Variant products must use the product variant id for stock cards")

        created_item = _try_create(
            _item_type="product",
            _item_id=item_id,
            _variant_key=None,
            _base_uom=product_unit_to_uom(product_row.unit),
        )
        if created_item is not None:
            created_items.append(created_item)

    return created_items, skipped_keys


def _get_inventory_item_by_id(
    db: Session,
    *,
    inventory_item_id: UUID,
) -> Optional[InventoryItem]:
    return (
        db.query(InventoryItem)
        .filter(InventoryItem.id == inventory_item_id)
        .with_for_update()
        .first()
    )


def _validate_product_inventory_item(
    product: Product,
    item: InventoryItem,
    *,
    expected_product_item_id: UUID | None = None,
) -> None:
    item_type = str(item.item_type or "")
    source_type = str(getattr(product, "source_type", "") or "")
    source_id = getattr(product, "source_id", None)
    source_item_type_map = {
        "profile": "profile",
        "glass_type": "glass",
        "other_material": "other_material",
        "remote": "remote",
    }
    expected_source_item_type = source_item_type_map.get(source_type)

    if item_type == "product":
        if expected_product_item_id is not None and item.item_id != expected_product_item_id:
            raise ValueError("Product inventory card points to a different product/product variant")
        expected_uom = product_unit_to_uom(product.unit)
        actual_uom = str(item.base_uom or "")
        if actual_uom != expected_uom:
            raise ValueError(
                f"Product inventory item base_uom mismatch for product {product.id}: "
                f"expected {expected_uom}, got {actual_uom}"
            )
        return

    if expected_source_item_type is not None and source_id is not None:
        if item_type != expected_source_item_type or item.item_id != source_id:
            raise ValueError("Component product inventory card points to a different source item")
        return

    raise ValueError("Product inventory card must use product stock items")


def _resolve_component_source_inventory_basis(
    db: Session,
    *,
    product: Product,
    quantity: object,
    metadata: dict[str, Any] | None,
) -> tuple[str, UUID, Optional[str], str, Decimal] | None:
    source_type = str(getattr(product, "source_type", "") or "")
    source_id = getattr(product, "source_id", None)
    if source_id is None:
        return None

    normalized_metadata = build_project_product_metadata_view(
        metadata,
        product=product,
    ) or {}
    raw_quantity = _to_decimal(quantity)

    if source_type == "profile":
        cut_count = _to_decimal(normalized_metadata.get("cut_count", raw_quantity))
        if cut_count <= Decimal("0"):
            return None
        variant_key = _normalize_profile_variant_key(normalized_metadata.get("cut_length_mm"))
        return "profile", source_id, (variant_key or None), "ADET", cut_count

    if source_type == "glass_type":
        set_count = _to_decimal(normalized_metadata.get("count", 1))
        qty = _calc_area_m2(
            normalized_metadata.get("area_m2"),
            normalized_metadata.get("width_mm"),
            normalized_metadata.get("height_mm"),
        ) * set_count * raw_quantity
        if qty <= Decimal("0"):
            return None
        return "glass", source_id, None, "M2", qty

    if source_type == "remote":
        qty = _to_decimal(normalized_metadata.get("count", raw_quantity))
        if qty <= Decimal("0"):
            return None
        return "remote", source_id, None, "ADET", qty

    if source_type == "other_material":
        material = (
            db.query(OtherMaterial)
            .filter(
                OtherMaterial.id == source_id,
                OtherMaterial.is_deleted == False,  # noqa: E712
            )
            .first()
        )
        if material is None:
            return None

        mode = resolve_other_material_mode(material)
        base_uom = inventory_uom_for_other_material(mode, birim=material.birim)
        raw_multiplier = _to_decimal(raw_quantity)
        if raw_multiplier <= Decimal("0"):
            return None

        if mode.uses_variant_stock:
            variant_key = _normalize_variant_key(normalized_metadata.get("variant_key"))
            if not variant_key:
                return None
            return "other_material", source_id, variant_key, base_uom, raw_multiplier

        if mode.satis_turu == "olcu":
            if (
                str(getattr(material, "birim", "") or "").strip().upper() == "M2"
                and normalized_metadata.get("width_mm") is not None
                and normalized_metadata.get("height_mm") is not None
            ):
                set_count = _to_decimal(normalized_metadata.get("count", 1))
                qty = _calc_area_m2(
                    normalized_metadata.get("area_m2"),
                    normalized_metadata.get("width_mm"),
                    normalized_metadata.get("height_mm"),
                ) * set_count * raw_multiplier
                if qty <= Decimal("0"):
                    return None
                return "other_material", source_id, None, "M2", qty
            strategy = get_strategy("metreli")
            requirement = strategy.calculate_requirement(
                count=int(raw_multiplier),
                cut_length_mm=_to_decimal(normalized_metadata.get("cut_length_mm")) if normalized_metadata.get("cut_length_mm") is not None else None,
                birim=str(material.birim or "ADET"),
                birim_agirlik=Decimal("0"),
                variants=None,
            )
            qty = _to_decimal(requirement.total_qty)
            resolved_uom = birim_to_uom(requirement.uom or base_uom)
            if qty <= Decimal("0"):
                return None
            return "other_material", source_id, None, resolved_uom, qty

        count = _to_decimal(normalized_metadata.get("count", raw_multiplier))
        if count <= Decimal("0"):
            return None
        return "other_material", source_id, None, base_uom, count

    return None


def _resolve_project_product_inventory_basis(
    db: Session,
    *,
    product: Product,
    quantity: object,
    metadata: dict[str, Any] | None,
    inventory_item: InventoryItem | None = None,
) -> tuple[str, UUID, Optional[str], str, Decimal] | None:
    if inventory_item is not None and str(inventory_item.item_type or "") == "product":
        qty = _to_decimal(quantity)
        if qty <= Decimal("0"):
            return None
        return "product", inventory_item.item_id, None, product_unit_to_uom(product.unit), qty

    component_basis = _resolve_component_source_inventory_basis(
        db,
        product=product,
        quantity=quantity,
        metadata=metadata,
    )
    if component_basis is not None:
        return component_basis

    qty = _to_decimal(quantity)
    if qty <= Decimal("0"):
        return None
    return "product", product.id, None, product_unit_to_uom(product.unit), qty


def _resolve_product_inventory_item(
    db: Session,
    *,
    product: Product,
    product_variant: Optional[ProductVariant],
    metadata: dict[str, Any] | None = None,
) -> Optional[InventoryItem]:
    if product_variant is not None and product_variant.inventory_item_id is not None:
        inventory_item = _get_inventory_item_by_id(
            db,
            inventory_item_id=product_variant.inventory_item_id,
        )
        if inventory_item is not None:
            return inventory_item

    target_item_id = product_variant.id if product_variant is not None else product.id
    direct_item = _find_inventory_item(
        db,
        item_type="product",
        item_id=target_item_id,
        variant_key=None,
    )
    if direct_item is not None:
        return direct_item

    source_type = str(getattr(product, "source_type", "") or "")
    source_id = getattr(product, "source_id", None)
    if source_type and source_id is not None:
        if source_type == "profile":
            component_basis = _resolve_component_source_inventory_basis(
                db,
                product=product,
                quantity=1,
                metadata=metadata,
            )
            preferred_variant_key = component_basis[2] if component_basis is not None else None
            if preferred_variant_key not in (None, ""):
                profile_item = _find_inventory_item(
                    db,
                    item_type="profile",
                    item_id=source_id,
                    variant_key=preferred_variant_key,
                )
                if profile_item is not None:
                    return profile_item
            profile_item = _find_inventory_item(
                db,
                item_type="profile",
                item_id=source_id,
                variant_key=None,
            )
            if profile_item is not None:
                return profile_item
            return None
        if source_type == "glass_type":
            return _find_inventory_item(
                db,
                item_type="glass",
                item_id=source_id,
                variant_key=None,
            )
        if source_type == "other_material":
            component_basis = _resolve_component_source_inventory_basis(
                db,
                product=product,
                quantity=1,
                metadata=metadata,
            )
            preferred_variant_key = component_basis[2] if component_basis is not None else None
            if preferred_variant_key not in (None, ""):
                material_item = _find_inventory_item(
                    db,
                    item_type="other_material",
                    item_id=source_id,
                    variant_key=preferred_variant_key,
                )
                if material_item is not None:
                    return material_item
            return _find_inventory_item(
                db,
                item_type="other_material",
                item_id=source_id,
                variant_key=None,
            )
        if source_type == "remote":
            return _find_inventory_item(
                db,
                item_type="remote",
                item_id=source_id,
                variant_key=None,
            )

    return None


def _resolve_project_product_inventory_item_from_snapshot(
    db: Session,
    *,
    row: CartProduct,
) -> Optional[InventoryItem]:
    inventory_item_id = getattr(row, "inventory_item_id_snapshot", None)
    if inventory_item_id is None:
        return None
    return _get_inventory_item_by_id(db, inventory_item_id=inventory_item_id)


def _resolve_project_product_requirement_from_snapshot(
    db: Session,
    *,
    row: CartProduct,
) -> Optional[tuple[str, UUID, Optional[str], str, Decimal]]:
    inventory_item = _resolve_project_product_inventory_item_from_snapshot(db, row=row)
    if inventory_item is None:
        return None

    qty_base = _to_decimal(getattr(row, "qty_base_snapshot", None))
    product = getattr(row, "product", None)
    if product is not None:
        current_basis = _resolve_project_product_inventory_basis(
            db,
            product=product,
            quantity=getattr(row, "quantity", None),
            metadata=getattr(row, "component_metadata", None),
            inventory_item=inventory_item,
        )
        if current_basis is not None:
            _item_type, _item_id, _variant_key, _base_uom, qty = current_basis
            if (
                str(inventory_item.item_type) != _item_type
                or inventory_item.item_id != _item_id
                or inventory_item.variant_key != _variant_key
                or str(inventory_item.base_uom) != _base_uom
            ):
                return None
            factor = _to_decimal(getattr(inventory_item, "factor_to_base", None), "1")
            qty_base = qty * factor
    elif qty_base <= Decimal("0"):
        quantity = _to_decimal(getattr(row, "quantity", None))
        factor = _to_decimal(getattr(inventory_item, "factor_to_base", None), "1")
        qty_base = quantity * factor
    if qty_base <= Decimal("0"):
        return None

    return (
        str(inventory_item.item_type),
        inventory_item.item_id,
        inventory_item.variant_key,
        str(inventory_item.base_uom),
        qty_base,
    )


def _resolve_project_product_requirement(
    db: Session,
    *,
    row: CartProduct,
) -> Optional[tuple[str, UUID, Optional[str], str, Decimal]]:
    snapshot_requirement = _resolve_project_product_requirement_from_snapshot(db, row=row)
    if snapshot_requirement is not None:
        return snapshot_requirement

    product = row.product
    if product is None:
        return None

    inventory_item = _resolve_product_inventory_item(
        db,
        product=product,
        product_variant=row.product_variant,
        metadata=getattr(row, "component_metadata", None),
    )
    if inventory_item is None:
        return None

    expected_item_id = row.product_variant.id if row.product_variant is not None else product.id
    _validate_product_inventory_item(
        product,
        inventory_item,
        expected_product_item_id=expected_item_id,
    )
    basis = _resolve_project_product_inventory_basis(
        db,
        product=product,
        quantity=getattr(row, "quantity", None),
        metadata=getattr(row, "component_metadata", None),
        inventory_item=inventory_item,
    )
    if basis is None:
        return None
    _basis_item_type, _basis_item_id, _basis_variant_key, _basis_base_uom, qty = basis
    qty_base = qty * _to_decimal(inventory_item.factor_to_base or 1)
    if qty_base <= Decimal("0"):
        return None

    return (
        str(inventory_item.item_type),
        inventory_item.item_id,
        inventory_item.variant_key,
        str(inventory_item.base_uom),
        qty_base,
    )


def _project_query_for_actor(db: Session, *, cart_id: UUID, actor: AppUser):
    q = db.query(Cart).filter(Cart.id == cart_id)
    if actor.role != "admin":
        q = q.filter(Cart.created_by == actor.id)
    return q


def _collect_profile_requirements(db: Session, *, cart_id: UUID) -> dict[tuple[UUID, str], Decimal]:
    acc: dict[tuple[UUID, str], Decimal] = defaultdict(lambda: Decimal("0"))

    rows = (
        db.query(
            CartProfileDeduction.profile_id,
            CartProfileDeduction.variant_key,
            CartProfileDeduction.qty,
        )
        .filter(CartProfileDeduction.cart_id == cart_id)
        .all()
    )

    # profile_deductions is optional on cart update/approval flow.
    # If no snapshot exists, continue with non-profile requirement deductions.
    if not rows:
        return acc

    for profile_id, variant_key, qty in rows:
        cleaned_variant_key = _normalize_profile_variant_key(variant_key)
        if not cleaned_variant_key:
            raise ValueError("Invalid cart profile deduction: variant_key cannot be empty")
        if int(qty or 0) <= 0:
            raise ValueError("Invalid cart profile deduction: qty must be positive")
        acc[(profile_id, cleaned_variant_key)] += Decimal(int(qty))

    return acc


def _validate_profile_deductions_for_reconcile(
    db: Session,
    *,
    cart_id: UUID,
    profile_deductions: Optional[list[ProfileDeductionIn]],
) -> dict[tuple[UUID, str], int]:
    allowed_profile_ids: set[UUID] = set()
    invalid_rows: list[dict[str, Any]] = []
    expected_rows = (
        db.query(
            CartSystemProfile.id,
            CartSystemProfile.profile_id,
            CartSystemProfile.cut_count,
            CartSystemProfile.is_cart_active,
        )
        .join(CartSystem, CartSystemProfile.cart_system_id == CartSystem.id)
        .filter(
            CartSystem.cart_id == cart_id,
        )
        .all()
    )
    for project_system_profile_id, profile_id, cut_count, is_cart_active in expected_rows:
        normalized_cut_count = int(cut_count or 0)
        if profile_id is not None:
            allowed_profile_ids.add(profile_id)
        if normalized_cut_count < 0:
            invalid_rows.append(
                {
                    "project_system_profile_id": str(project_system_profile_id),
                    "profile_id": str(profile_id),
                    "cut_count": normalized_cut_count,
                    "is_cart_active": bool(is_cart_active),
                }
            )

    if invalid_rows:
        raise CartRequirementsValidationError(
            code="INVALID_PROFILE_CUT_COUNT",
            message="systems.profiles.cut_count must be non-negative",
            invalid_rows=invalid_rows,
        )

    incoming_rows = profile_deductions or []
    dedupe_by_profile_variant: dict[tuple[UUID, str], int] = defaultdict(int)

    for row in incoming_rows:
        qty = int(row.qty)
        if qty <= 0:
            raise ValueError("profile_deductions.qty must be positive")
        variant_key = _normalize_profile_variant_key(row.variant_key)
        if not variant_key:
            raise ValueError("profile_deductions.variant_key cannot be empty")
        if row.profile_id not in allowed_profile_ids:
            raise ValueError(
                f"profile_deductions.profile_id does not belong to cart system profiles: {row.profile_id}"
            )

        dedupe_by_profile_variant[(row.profile_id, variant_key)] += qty

    profile_ids = sorted({profile_id for profile_id, _ in dedupe_by_profile_variant.keys()}, key=str)
    if profile_ids:
        valid_ids = {
            row[0]
            for row in db.query(Profile.id)
            .filter(Profile.id.in_(profile_ids), Profile.is_deleted == False)  # noqa: E712
            .all()
        }
        missing = [str(pid) for pid in profile_ids if pid not in valid_ids]
        if missing:
            raise ValueError(f"Profile not found: {', '.join(missing)}")

    return dict(dedupe_by_profile_variant)


def _collect_profile_requirements_from_input(
    profile_deductions: Optional[list[ProfileDeductionIn]],
) -> dict[tuple[UUID, str], Decimal]:
    acc: dict[tuple[UUID, str], Decimal] = defaultdict(lambda: Decimal("0"))
    for row in profile_deductions or []:
        variant_key = _normalize_profile_variant_key(row.variant_key)
        if not variant_key:
            raise ValueError("Invalid cart profile deduction: variant_key cannot be empty")
        qty = int(row.qty or 0)
        if qty <= 0:
            raise ValueError("Invalid cart profile deduction: qty must be positive")
        acc[(row.profile_id, variant_key)] += Decimal(qty)
    return dict(acc)


def validate_and_replace_project_profile_deductions_for_reconcile(
    db: Session,
    *,
    cart_id: UUID,
    profile_deductions: Optional[list[ProfileDeductionIn]],
) -> int:
    dedupe_by_profile_variant = _validate_profile_deductions_for_reconcile(
        db,
        cart_id=cart_id,
        profile_deductions=profile_deductions,
    )

    db.query(CartProfileDeduction).filter(CartProfileDeduction.cart_id == cart_id).delete(
        synchronize_session=False
    )
    for (profile_id, variant_key), qty in sorted(
        dedupe_by_profile_variant.items(), key=lambda x: (str(x[0][0]), x[0][1])
    ):
        db.add(
            CartProfileDeduction(
                cart_id=cart_id,
                profile_id=profile_id,
                variant_key=variant_key,
                qty=qty,
            )
        )

    db.flush()
    return len(dedupe_by_profile_variant)


def _sync_profile_deductions_from_current_profile_optimization(
    db: Session,
    *,
    cart_id: UUID,
) -> int:
    row = (
        db.query(CartOptimization)
        .filter(
            CartOptimization.cart_id == cart_id,
            CartOptimization.optimization_type == "profile",
            CartOptimization.status == "current",
        )
        .first()
    )
    if row is None:
        return 0

    deductions = row.deductions or []
    if not isinstance(deductions, list):
        raise ValueError("Profile optimization deductions must be a list.")

    profile_deductions: list[ProfileDeductionIn] = []
    for raw in deductions:
        if not isinstance(raw, dict):
            raise ValueError("Invalid profile optimization deduction row.")

        item_type = str(raw.get("item_type") or "").strip().lower()
        if item_type != "profile":
            raise ValueError("For profile optimization, all deductions must have item_type='profile'.")

        try:
            profile_id = UUID(str(raw.get("item_id")))
        except Exception:
            raise ValueError("Invalid profile optimization deduction item_id.")

        variant_key = _normalize_profile_variant_key(raw.get("variant_key"))
        if not variant_key:
            raise ValueError("variant_key is required for profile optimization deductions.")

        qty = _to_decimal(raw.get("qty"))
        if qty <= 0:
            raise ValueError("qty must be positive for profile optimization deductions.")
        if qty != qty.to_integral_value():
            raise ValueError("qty must be an integer for profile optimization deductions.")

        profile_deductions.append(
            ProfileDeductionIn(
                profile_id=profile_id,
                variant_key=variant_key,
                qty=int(qty),
            )
        )

    return validate_and_replace_project_profile_deductions_for_reconcile(
        db,
        cart_id=cart_id,
        profile_deductions=profile_deductions,
    )


def _collect_other_material_requirements_from_deductions(
    deductions: object,
    *,
    optimizable_material_uom: dict[UUID, str],
    variant_key_error: str,
    qty_error: str,
) -> tuple[dict[tuple[UUID, str], Decimal], dict[tuple[UUID, str], str]]:
    if not isinstance(deductions, list):
        raise ValueError("Other material optimization deductions must be a list.")

    acc: dict[tuple[UUID, str], Decimal] = defaultdict(lambda: Decimal("0"))
    uom_by_key: dict[tuple[UUID, str], str] = {}
    for raw in deductions:
        if not isinstance(raw, dict):
            raise ValueError("Invalid other_material optimization deduction row.")

        item_type = str(raw.get("item_type") or "").strip().lower()
        if item_type != "other_material":
            raise ValueError("For other_material optimization, all deductions must have item_type='other_material'.")

        try:
            material_id = UUID(str(raw.get("item_id")))
        except Exception:
            raise ValueError("Invalid optimization deduction item_id for other_material.")

        if material_id not in optimizable_material_uom:
            raise ValueError("optimization deduction item_id is not an active optimizable system material")

        variant_key = _normalize_variant_key(raw.get("variant_key"))
        if not variant_key:
            raise ValueError(variant_key_error)

        qty = _to_decimal(raw.get("qty"))
        if qty <= 0:
            raise ValueError(qty_error)

        expected_uom = optimizable_material_uom[material_id]
        actual_uom = birim_to_uom(raw.get("uom"))
        if actual_uom != expected_uom:
            raise ValueError(
                f"Optimization deduction uom mismatch for material {material_id}: "
                f"expected {expected_uom}, got {actual_uom}."
            )

        key = (material_id, variant_key)
        uom_by_key[key] = expected_uom
        acc[key] += qty

    return {k: v for k, v in acc.items() if v > 0}, uom_by_key


def _collect_current_other_material_requirements_from_optimization(
    db: Session,
    *,
    cart_id: UUID,
    optimizable_material_uom: dict[UUID, str],
) -> tuple[dict[tuple[UUID, str], Decimal], dict[tuple[UUID, str], str]]:
    if not optimizable_material_uom:
        return {}, {}

    row = (
        db.query(CartOptimization)
        .filter(
            CartOptimization.cart_id == cart_id,
            CartOptimization.optimization_type == "other_material",
            CartOptimization.status == "current",
        )
        .first()
    )
    if row is None:
        raise ValueError("current other_material optimization was not found")

    return _collect_other_material_requirements_from_deductions(
        row.deductions or [],
        optimizable_material_uom=optimizable_material_uom,
        variant_key_error="variant_key is required for current other_material optimization deductions.",
        qty_error="qty must be positive for current other_material optimization deductions.",
    )


def _merge_reconcile_applied_map(
    *,
    old_map: dict[RequirementKey, Decimal],
    new_map: dict[RequirementKey, Decimal],
    operations: list[DeltaOperation],
) -> dict[RequirementKey, Decimal]:
    merged: dict[RequirementKey, Decimal] = dict(old_map)
    for key, _item, _, _, _, _ in operations:
        next_qty = new_map.get(key, Decimal("0"))
        if next_qty == Decimal("0"):
            merged.pop(key, None)
        else:
            merged[key] = next_qty
    return {k: v for k, v in merged.items() if v != Decimal("0")}


def _filter_requirements_map_to_existing_inventory_cards(
    db: Session,
    *,
    req_map: dict[RequirementKey, Decimal],
) -> dict[RequirementKey, Decimal]:
    if not req_map:
        return {}

    out: dict[RequirementKey, Decimal] = {}
    for source_bucket, item_type, item_id, variant_key, base_uom in req_map.keys():
        item = (
            db.query(InventoryItem.id)
            .filter(
                InventoryItem.item_type == item_type,
                InventoryItem.item_id == item_id,
                InventoryItem.variant_key == variant_key,
            )
            .first()
        )
        if item is None:
            continue
        out[(source_bucket, item_type, item_id, variant_key, base_uom)] = req_map[
            (source_bucket, item_type, item_id, variant_key, base_uom)
        ]
    return out


def _upsert_profile_optimization_from_reconcile(
    db: Session,
    *,
    cart_id: UUID,
    actor_id: UUID,
) -> None:
    rows = (
        db.query(
            CartProfileDeduction.profile_id,
            CartProfileDeduction.variant_key,
            CartProfileDeduction.qty,
        )
        .filter(CartProfileDeduction.cart_id == cart_id)
        .all()
    )
    deductions = [
        {
            "item_type": "profile",
            "item_id": str(profile_id),
            "variant_key": str(variant_key),
            "qty": int(qty),
            "uom": "ADET",
        }
        for profile_id, variant_key, qty in rows
    ]
    deductions.sort(key=lambda row: (row["item_id"], row["variant_key"]))

    row = (
        db.query(CartOptimization)
        .filter(
            CartOptimization.cart_id == cart_id,
            CartOptimization.optimization_type == "profile",
        )
        .first()
    )
    if row is None:
        row = CartOptimization(
            cart_id=cart_id,
            optimization_type="profile",
        )
        db.add(row)

    row.engine_used = None
    row.engine_snapshot = build_profile_engine_snapshot(
        source="reconcile_profile_deductions",
        deductions=deductions,
    )
    row.status = "current"
    row.results = None
    row.deductions = deductions
    row.optimized_at = datetime.now(timezone.utc)
    row.created_by = actor_id
    db.flush()


def _upsert_other_material_optimization_from_reconcile(
    db: Session,
    *,
    cart_id: UUID,
    actor_id: UUID,
    deductions: list[OptimizationDeductionIn],
    engine_key: Optional[str] = None,
) -> None:
    encoded_deductions = [row.dict() for row in deductions]
    encoded_deductions.sort(
        key=lambda row: (
            str(row.get("item_id") or ""),
            str(row.get("variant_key") or ""),
        )
    )

    material_engine_by_id: dict[UUID, Optional[str]] = {}
    sys_rows = (
        db.query(OtherMaterial.id, OtherMaterial.optimizasyon_turu)
        .join(CartSystemMaterial, CartSystemMaterial.material_id == OtherMaterial.id)
        .join(CartSystem, CartSystemMaterial.cart_system_id == CartSystem.id)
        .filter(
            CartSystem.cart_id == cart_id,
            CartSystemMaterial.is_cart_active == True,  # noqa: E712
        )
        .all()
    )
    product_rows = (
        db.query(OtherMaterial.id, OtherMaterial.optimizasyon_turu)
        .join(Product, Product.source_id == OtherMaterial.id)
        .join(CartProduct, CartProduct.product_id == Product.id)
        .filter(
            CartProduct.cart_id == cart_id,
            CartProduct.is_active == True,  # noqa: E712
            CartProduct.migrated_from_type == "extra_material",
            Product.source_type == "other_material",
        )
        .all()
    )

    for material_id, raw_engine_key in sys_rows:
        normalized_engine_key = normalize_other_material_optimization_type(
            raw_engine_key,
            allow_legacy_alias=True,
        )
        if normalized_engine_key is None:
            continue
        material_engine_by_id[material_id] = normalized_engine_key

    for material_id, raw_engine_key in product_rows:
        normalized_engine_key = normalize_other_material_optimization_type(
            raw_engine_key,
            allow_legacy_alias=True,
        )
        if normalized_engine_key is None:
            continue
        material_engine_by_id[material_id] = normalized_engine_key

    canonical_engine_key = None
    engine_snapshot = None
    if encoded_deductions:
        canonical_engine_key, engine_snapshot = resolve_other_material_engine_metadata(
            requested_engine_key=engine_key,
            material_engine_by_id=material_engine_by_id,
            deductions=encoded_deductions,
        )
    elif engine_key not in (None, ""):
        canonical_engine_key = normalize_other_material_optimization_type(
            engine_key,
            allow_legacy_alias=True,
        )

    row = (
        db.query(CartOptimization)
        .filter(
            CartOptimization.cart_id == cart_id,
            CartOptimization.optimization_type == "other_material",
        )
        .first()
    )
    if row is None:
        row = CartOptimization(
            cart_id=cart_id,
            optimization_type="other_material",
        )
        db.add(row)

    row.engine_used = canonical_engine_key
    row.engine_snapshot = engine_snapshot
    row.status = "current"
    row.results = None
    row.deductions = jsonable_encoder(encoded_deductions)
    row.optimized_at = datetime.now(timezone.utc)
    row.created_by = actor_id
    db.flush()


def persist_project_deduction_inputs(
    db: Session,
    *,
    cart_id: UUID,
    actor_id: UUID,
    profile_deductions: Optional[list[ProfileDeductionIn]] = None,
    other_material_deductions: Optional[list[OptimizationDeductionIn]] = None,
    other_material_engine_key: Optional[str] = None,
) -> None:
    if profile_deductions is not None:
        validate_and_replace_project_profile_deductions_for_reconcile(
            db,
            cart_id=cart_id,
            profile_deductions=profile_deductions,
        )
        _upsert_profile_optimization_from_reconcile(
            db,
            cart_id=cart_id,
            actor_id=actor_id,
        )

    if other_material_deductions is not None:
        _upsert_other_material_optimization_from_reconcile(
            db,
            cart_id=cart_id,
            actor_id=actor_id,
            deductions=other_material_deductions,
            engine_key=other_material_engine_key,
        )


def _calc_area_m2(area_m2: object, width_mm: object, height_mm: object) -> Decimal:
    if area_m2 is not None:
        return _to_decimal(area_m2)
    return (_to_decimal(width_mm) * _to_decimal(height_mm)) / Decimal("1000000")


def _collect_glass_requirements(db: Session, *, cart_id: UUID) -> dict[UUID, Decimal]:
    acc: dict[UUID, Decimal] = defaultdict(lambda: Decimal("0"))

    sys_rows = (
        db.query(
            CartSystemGlass.glass_type_id,
            CartSystemGlass.area_m2,
            CartSystemGlass.width_mm,
            CartSystemGlass.height_mm,
            CartSystemGlass.count,
        )
        .join(CartSystem, CartSystemGlass.cart_system_id == CartSystem.id)
        .filter(
            CartSystem.cart_id == cart_id,
            CartSystemGlass.is_cart_active == True,  # noqa: E712
        )
        .all()
    )

    for glass_type_id, area_m2, width_mm, height_mm, count in sys_rows:
        area = _calc_area_m2(area_m2, width_mm, height_mm)
        acc[glass_type_id] += area * Decimal(int(count or 0))

    return acc


def _collect_remote_requirements(db: Session, *, cart_id: UUID) -> dict[UUID, Decimal]:
    acc: dict[UUID, Decimal] = defaultdict(lambda: Decimal("0"))

    sys_rows = (
        db.query(CartSystemRemote.remote_id, CartSystemRemote.count)
        .join(CartSystem, CartSystemRemote.cart_system_id == CartSystem.id)
        .filter(
            CartSystem.cart_id == cart_id,
            CartSystemRemote.is_cart_active == True,  # noqa: E712
        )
        .all()
    )
    for remote_id, count in sys_rows:
        acc[remote_id] += Decimal(int(count or 0))

    return acc


def _collect_material_requirements(
    db: Session,
    *,
    cart_id: UUID,
    other_material_deductions: Optional[list[dict]] = None,
    require_current_other_material_optimization: bool = True,
) -> tuple[dict[tuple[UUID, Optional[str]], Decimal], dict[tuple[UUID, Optional[str]], str]]:
    acc: dict[tuple[UUID, Optional[str]], Decimal] = defaultdict(lambda: Decimal("0"))
    uom_by_key: dict[tuple[UUID, Optional[str]], str] = {}
    optimizable_material_uom: dict[UUID, str] = {}

    sys_rows = (
        db.query(
            CartSystemMaterial.material_id,
            OtherMaterial.birim,
            OtherMaterial.varyantli,
            OtherMaterial.satis_turu,
            OtherMaterial.optimizasyon_turu,
            CartSystemMaterial.variant_key,
            CartSystemMaterial.cut_length_mm,
            CartSystemMaterial.count,
        )
        .join(CartSystem, CartSystemMaterial.cart_system_id == CartSystem.id)
        .join(OtherMaterial, OtherMaterial.id == CartSystemMaterial.material_id)
        .filter(
            CartSystem.cart_id == cart_id,
            CartSystemMaterial.is_cart_active == True,  # noqa: E712
        )
        .all()
    )

    for material_id, birim, varyantli, satis_turu, optimizasyon_turu, variant_key, cut_length_mm, count in sys_rows:
        mode = resolve_other_material_mode_from_values(
            varyantli=varyantli,
            satis_turu=satis_turu,
            optimizasyon_turu=optimizasyon_turu,
            birim=birim,
        )
        base_uom = inventory_uom_for_other_material(mode, birim=birim)
        if mode.uses_other_material_optimization:
            optimizable_material_uom[material_id] = base_uom
            continue

        if mode.uses_variant_stock:
            normalized_variant_key = _normalize_variant_key(variant_key)
            if not normalized_variant_key:
                raise ValueError("variant_key is required for varyantli materials")
            key = (material_id, normalized_variant_key)
            uom_by_key[key] = base_uom
            acc[key] += Decimal(int(count or 0))
            continue

        strategy = get_strategy("metreli" if mode.satis_turu == "olcu" else "adetli")
        requirement = strategy.calculate_requirement(
            count=int(count or 0),
            cut_length_mm=_to_decimal(cut_length_mm) if cut_length_mm is not None else None,
            birim=str(birim or "ADET"),
            birim_agirlik=Decimal("0"),
            variants=None,
        )
        key = (material_id, None)
        resolved_uom = birim_to_uom(requirement.uom or base_uom)
        uom_by_key[key] = resolved_uom
        acc[key] += _to_decimal(requirement.total_qty)

    if optimizable_material_uom:
        if other_material_deductions is not None:
            optimized_requirements, optimized_uom_by_key = _collect_other_material_requirements_from_deductions(
                other_material_deductions,
                optimizable_material_uom=optimizable_material_uom,
                variant_key_error="variant_key is required for bulk other_material optimization deductions.",
                qty_error="qty must be positive for bulk other_material optimization deductions.",
            )
        elif require_current_other_material_optimization:
            optimized_requirements, optimized_uom_by_key = _collect_current_other_material_requirements_from_optimization(
                db,
                cart_id=cart_id,
                optimizable_material_uom=optimizable_material_uom,
            )
        else:
            optimized_requirements, optimized_uom_by_key = {}, {}
        for key, qty in optimized_requirements.items():
            acc[key] += qty
        uom_by_key.update(optimized_uom_by_key)

    return acc, uom_by_key


def _collect_current_project_requirements_map(
    db: Session,
    *,
    cart_id: UUID,
    profile_deductions: Optional[list[ProfileDeductionIn]] = None,
    other_material_deductions: Optional[list[dict]] = None,
    require_current_other_material_optimization: bool = True,
) -> dict[RequirementKey, Decimal]:
    req_map: dict[RequirementKey, Decimal] = defaultdict(lambda: Decimal("0"))

    profile_requirements = (
        _collect_profile_requirements_from_input(profile_deductions)
        if profile_deductions is not None
        else _collect_profile_requirements(db, cart_id=cart_id)
    )
    for (profile_id, variant_key), qty in profile_requirements.items():
        req_map[(SYSTEM_SOURCE_BUCKET, "profile", profile_id, variant_key, "ADET")] += qty

    for glass_type_id, qty in _collect_glass_requirements(db, cart_id=cart_id).items():
        req_map[(SYSTEM_SOURCE_BUCKET, "glass", glass_type_id, None, "M2")] += qty

    for remote_id, qty in _collect_remote_requirements(db, cart_id=cart_id).items():
        req_map[(SYSTEM_SOURCE_BUCKET, "remote", remote_id, None, "ADET")] += qty

    material_reqs, material_uom_map = _collect_material_requirements(
        db,
        cart_id=cart_id,
        other_material_deductions=other_material_deductions,
        require_current_other_material_optimization=require_current_other_material_optimization,
    )
    for (material_id, variant_key), qty in material_reqs.items():
        base_uom = material_uom_map.get((material_id, variant_key), "ADET")
        req_map[(SYSTEM_SOURCE_BUCKET, "other_material", material_id, variant_key, base_uom)] += qty

    product_rows = (
        db.query(CartProduct)
        .options(
            joinedload(CartProduct.product),
            joinedload(CartProduct.product_variant),
        )
        .filter(
            CartProduct.cart_id == cart_id,
            CartProduct.is_active == True,  # noqa: E712
        )
        .order_by(CartProduct.order_index.asc(), CartProduct.created_at.asc())
        .all()
    )
    for row in product_rows:
        requirement = _resolve_project_product_requirement(db, row=row)
        if requirement is None:
            continue
        item_type, item_id, variant_key, base_uom, qty = requirement
        req_map[(PRODUCT_SOURCE_BUCKET, item_type, item_id, variant_key, base_uom)] += qty

    return {k: v for k, v in req_map.items() if v != Decimal("0")}


def _requirements_map_to_snapshot_entries(
    req_map: dict[RequirementKey, Decimal]
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for source_bucket, item_type, item_id, variant_key, base_uom in sorted(
        req_map.keys(),
        key=lambda x: (x[0], x[1], str(x[2]), x[3] or ""),
    ):
        qty = req_map[(source_bucket, item_type, item_id, variant_key, base_uom)]
        if qty == Decimal("0"):
            continue
        entries.append(
            {
                "source_bucket": source_bucket,
                "item_type": item_type,
                "item_id": str(item_id),
                "variant_key": variant_key,
                "base_uom": base_uom,
                "qty_base": str(qty),
            }
        )
    return entries


def _snapshot_entries_to_requirements_map(entries: object) -> dict[RequirementKey, Decimal]:
    if not isinstance(entries, list):
        return {}
    parsed: dict[RequirementKey, Decimal] = defaultdict(lambda: Decimal("0"))
    for raw in entries:
        if not isinstance(raw, dict):
            continue
        try:
            source_bucket = _normalize_requirement_source_bucket(raw.get("source_bucket"))
            item_type = str(raw.get("item_type") or "").strip()
            item_id = UUID(str(raw.get("item_id")))
            variant_key_raw = raw.get("variant_key")
            variant_key = None if variant_key_raw in (None, "") else str(variant_key_raw)
            if item_type == "profile" and variant_key is not None:
                variant_key = _normalize_profile_variant_key(variant_key)
            base_uom = str(raw.get("base_uom") or "").strip()
            qty = _to_decimal(raw.get("qty_base"))
        except Exception:
            continue
        if not item_type or not base_uom or qty == Decimal("0"):
            continue
        parsed[(source_bucket, item_type, item_id, variant_key, base_uom)] += qty
    return dict(parsed)


def _load_applied_snapshot(summary_json: Optional[dict]) -> dict[RequirementKey, Decimal]:
    if not isinstance(summary_json, dict):
        return {}
    return _snapshot_entries_to_requirements_map(summary_json.get("applied_snapshot"))


def _audit_rows_from_requirements_map(
    req_map: dict[RequirementKey, Decimal],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for source_bucket, item_type, item_id, variant_key, base_uom in sorted(
        req_map.keys(),
        key=lambda x: (x[0], x[1], str(x[2]), x[3] or ""),
    ):
        qty = req_map[(source_bucket, item_type, item_id, variant_key, base_uom)]
        if qty <= 0:
            continue
        rows.append(
            {
                "source_bucket": source_bucket,
                "item_type": item_type,
                "item_id": str(item_id),
                "variant_key": variant_key,
                "base_uom": base_uom,
                "qty_base": str(qty),
            }
        )
    return rows


def _audit_rows_to_keyed_qty(rows: object) -> dict[RequirementKey, Decimal]:
    return _snapshot_entries_to_requirements_map(rows)


def _compute_audit_discrepancy_rows(
    *,
    expected_map: dict[RequirementKey, Decimal],
    applied_map: dict[RequirementKey, Decimal],
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    keys = set(expected_map.keys()) | set(applied_map.keys())
    for source_bucket, item_type, item_id, variant_key, base_uom in sorted(
        keys,
        key=lambda x: (x[0], x[1], str(x[2]), x[3] or ""),
    ):
        expected_qty = expected_map.get((source_bucket, item_type, item_id, variant_key, base_uom), Decimal("0"))
        applied_qty = applied_map.get((source_bucket, item_type, item_id, variant_key, base_uom), Decimal("0"))
        discrepancy = expected_qty - applied_qty
        if discrepancy == Decimal("0"):
            continue
        rows.append(
            {
                "source_bucket": source_bucket,
                "item_type": item_type,
                "item_id": str(item_id),
                "variant_key": variant_key,
                "base_uom": base_uom,
                "expected_qty": str(expected_qty),
                "actual_qty": str(applied_qty),
                "discrepancy_qty": str(discrepancy),
            }
        )
    return rows


def _record_inventory_audit_snapshot(
    db: Session,
    *,
    cart_id: UUID,
    batch_id: UUID | None,
    source_scope: str,
    created_by: UUID | None,
    expected_rows: list[dict[str, Any]],
    applied_rows: list[dict[str, Any]],
    discrepancy_rows: list[dict[str, Any]],
) -> InventoryAuditSnapshot:
    row = InventoryAuditSnapshot(
        cart_id=cart_id,
        batch_id=batch_id,
        source_scope=source_scope,
        expected_rows=jsonable_encoder(expected_rows),
        applied_rows=jsonable_encoder(applied_rows),
        discrepancy_rows=jsonable_encoder(discrepancy_rows),
        created_by=created_by,
    )
    db.add(row)
    db.flush()
    return row


def _compute_inventory_delta(
    old_map: dict[RequirementKey, Decimal],
    new_map: dict[RequirementKey, Decimal],
) -> dict[RequirementKey, Decimal]:
    keys = set(old_map.keys()) | set(new_map.keys())
    out: dict[RequirementKey, Decimal] = {}
    for key in keys:
        delta = old_map.get(key, Decimal("0")) - new_map.get(key, Decimal("0"))
        if delta != Decimal("0"):
            out[key] = delta
    return out


def _set_project_stock_sync_meta(
    cart: Cart,
    *,
    batch_id: Optional[UUID],
    actor_id: Optional[UUID],
) -> None:
    # Use timezone-aware UTC timestamp to avoid offset drift in timestamptz columns.
    cart.stock_last_synced_at = datetime.now(timezone.utc)
    cart.stock_last_sync_batch_id = batch_id
    cart.stock_last_sync_by = actor_id


def _prepare_delta_operations(
    db: Session,
    *,
    delta_map: dict[RequirementKey, Decimal],
    stock_resolution: Literal["cancel", "allow_negative"],
) -> tuple[list[DeltaOperation], list[dict]]:
    operations: list[DeltaOperation] = []
    shortages: list[dict] = []

    for source_bucket, item_type, item_id, variant_key, base_uom in sorted(
        delta_map.keys(),
        key=lambda x: (x[0], x[1], str(x[2]), x[3] or ""),
    ):
        key = (source_bucket, item_type, item_id, variant_key, base_uom)
        qty_delta = delta_map[key]
        if qty_delta == Decimal("0"):
            continue
        item = _find_inventory_item(
            db,
            item_type=item_type,
            item_id=item_id,
            variant_key=variant_key,
        )
        if item is None:
            continue
        if str(item.base_uom) != base_uom:
            raise ValueError(f"Inventory item base_uom mismatch for {item_type}:{item_id}")
        before = _to_decimal(item.current_qty_base)
        after = before + qty_delta
        source_type = _movement_source_type_for_delta(
            source_bucket=source_bucket,
            qty_delta=qty_delta,
        )

        if stock_resolution == "cancel" and qty_delta < 0 and after < 0:
            required_qty = -qty_delta
            shortages.append(
                {
                    "item_type": item_type,
                    "item_id": str(item_id),
                    "variant_key": variant_key,
                    "base_uom": base_uom,
                    "source_type": source_type,
                    "required_qty_base": float(required_qty),
                    "available_qty_base": float(before),
                    "missing_qty_base": float(required_qty - before),
                }
            )

        operations.append((key, item, qty_delta, before, after, source_type))

    return operations, shortages


def _apply_delta_movements(
    db: Session,
    *,
    tenant_id: UUID,
    cart_id: UUID,
    actor_id: Optional[UUID],
    operations: list[DeltaOperation],
    batch_id: UUID,
    reason: str,
    movement_type: str = "ADJUST",
    note: Optional[str] = None,
) -> int:
    movement_count = 0
    for _key, item, qty_delta, before, after, source_type in operations:
        item.current_qty_base = after
        movement = InventoryMovement(
            tenant_id=tenant_id,
            inventory_item_id=item.id,
            movement_type=movement_type,
            reason=reason,
            source_type=source_type,
            qty_delta_base=qty_delta,
            balance_before_base=before,
            balance_after_base=after,
            batch_id=batch_id,
            cart_id=cart_id,
            idempotency_key=None,
            note=note or f"Cart stock delta reconcile {cart_id}",
            created_by=actor_id,
        )
        db.add(movement)
        movement_count += 1
    return movement_count


def _acquire_or_create_project_tx(
    db: Session,
    *,
    tenant_id: UUID,
    cart_id: UUID,
    mode: str,
    created_by: Optional[UUID],
) -> tuple[CartInventoryTx, bool]:
    tx = (
        db.query(CartInventoryTx)
        .filter(
            CartInventoryTx.tenant_id == tenant_id,
            CartInventoryTx.cart_id == cart_id,
        )
        .with_for_update()
        .first()
    )
    if tx is not None:
        return tx, False

    savepoint = db.begin_nested()
    created_new = False
    try:
        tx = CartInventoryTx(
            tenant_id=tenant_id,
            cart_id=cart_id,
            status="PENDING",
            mode=mode,
            batch_id=uuid4(),
            created_by=created_by,
        )
        db.add(tx)
        db.flush()
        savepoint.commit()
        created_new = True
    except IntegrityError:
        savepoint.rollback()

    tx = (
        db.query(CartInventoryTx)
        .filter(
            CartInventoryTx.tenant_id == tenant_id,
            CartInventoryTx.cart_id == cart_id,
        )
        .with_for_update()
        .first()
    )
    if tx is None:
        raise RuntimeError("Failed to acquire cart inventory transaction")
    return tx, created_new


def _acquire_or_create_item(
    db: Session,
    *,
    item_type: str,
    item_id: UUID,
    variant_key: Optional[str],
    base_uom: str,
) -> InventoryItem:
    item = (
        db.query(InventoryItem)
        .filter(
            InventoryItem.item_type == item_type,
            InventoryItem.item_id == item_id,
            InventoryItem.variant_key == variant_key,
        )
        .with_for_update()
        .first()
    )
    if item is not None:
        return item

    savepoint = db.begin_nested()
    try:
        item = InventoryItem(
            item_type=item_type,
            item_id=item_id,
            variant_key=variant_key,
            base_uom=base_uom,
            factor_to_base=Decimal("1"),
            current_qty_base=Decimal("0"),
            min_qty_base=Decimal("0"),
            is_active=True,
        )
        db.add(item)
        db.flush()
        savepoint.commit()
    except IntegrityError:
        savepoint.rollback()

    item = (
        db.query(InventoryItem)
        .filter(
            InventoryItem.item_type == item_type,
            InventoryItem.item_id == item_id,
            InventoryItem.variant_key == variant_key,
        )
        .with_for_update()
        .first()
    )
    if item is None:
        raise RuntimeError("Failed to acquire inventory item")
    return item


def _find_inventory_item(
    db: Session,
    *,
    item_type: str,
    item_id: UUID,
    variant_key: Optional[str],
) -> Optional[InventoryItem]:
    return (
        db.query(InventoryItem)
        .filter(
            InventoryItem.item_type == item_type,
            InventoryItem.item_id == item_id,
            InventoryItem.variant_key == variant_key,
        )
        .with_for_update()
        .first()
    )


def _get_deduction_mode(db: Session) -> str:
    cfg = (
        db.query(InventoryConfig)
        .filter(InventoryConfig.singleton_key == True)  # noqa: E712
        .first()
    )
    if cfg is None:
        return "auto"
    return str(cfg.stock_deduction_mode)


def _process_project_tx(
    db: Session,
    *,
    cart: Cart,
    actor: AppUser,
    stock_resolution: str,
    approve_project: bool,
    allow_resume_from_skip: bool,
    reject_if_already_deducted: bool,
    profile_deductions: Optional[list[ProfileDeductionIn]] = None,
    other_material_deductions: Optional[list[OptimizationDeductionIn]] = None,
    other_material_engine_key: Optional[str] = None,
) -> tuple[CartInventoryTx, list[dict] | None]:
    tenant_id = cart.created_by
    tx, tx_created = _acquire_or_create_project_tx(
        db,
        tenant_id=tenant_id,
        cart_id=cart.id,
        mode=stock_resolution,
        created_by=actor.id,
    )

    if tx.status == "POSTED":
        if approve_project:
            # Cart may have been reverted to teklif earlier; re-open tx so approval can
            # deduct stock again and flip is_teklif back to False.
            tx.status = "PENDING"
            tx.mode = stock_resolution
            tx.error_code = None
            tx.error_detail = None
            tx.batch_id = uuid4()
        elif allow_resume_from_skip and tx.mode == "skip_deduction":
            tx.status = "PENDING"
            tx.mode = stock_resolution
            tx.error_code = None
            tx.error_detail = None
            tx.batch_id = uuid4()
        else:
            if reject_if_already_deducted and tx.mode != "skip_deduction":
                raise ValueError("Inventory already deducted for this cart")
            return tx, None
    elif tx.status == "PENDING" and not tx_created:
        raise InProgressStockTxError("Inventory transaction is in progress")
    elif tx.status == "FAILED":
        same_mode_retry = tx.mode == stock_resolution
        retryable_same_mode = same_mode_retry and tx.error_code == "INSUFFICIENT_STOCK"
        if same_mode_retry and not retryable_same_mode:
            raise FailedStockTxError("Previous inventory transaction failed for this mode")

        tx.status = "PENDING"
        tx.mode = stock_resolution
        tx.error_code = None
        tx.error_detail = None
        tx.batch_id = uuid4()
    elif tx.status != "PENDING":
        raise RuntimeError(f"Unsupported inventory tx status: {tx.status}")

    if stock_resolution == "skip_deduction":
        if profile_deductions is not None or other_material_deductions is not None:
            persist_project_deduction_inputs(
                db,
                cart_id=cart.id,
                actor_id=actor.id,
                profile_deductions=profile_deductions,
                other_material_deductions=other_material_deductions,
                other_material_engine_key=other_material_engine_key,
            )
        if approve_project:
            cart.is_teklif = False
            if cart.approval_date is None:
                cart.approval_date = datetime.now(timezone.utc)

        tx.status = "POSTED"
        tx.error_code = None
        tx.error_detail = None
        tx.summary_json = {
            "mode": stock_resolution,
            "movement_count": 0,
            "applied_snapshot": [],
        }
        return tx, None

    applied_snapshot = None
    if profile_deductions is not None or other_material_deductions is not None:
        persist_project_deduction_inputs(
            db,
            cart_id=cart.id,
            actor_id=actor.id,
            profile_deductions=profile_deductions,
            other_material_deductions=other_material_deductions,
            other_material_engine_key=other_material_engine_key,
        )

    old_map = _filter_requirements_map_to_existing_inventory_cards(
        db,
        req_map=_load_applied_snapshot(tx.summary_json),
    )
    raw_other_material_deductions = (
        [row.dict() for row in other_material_deductions]
        if other_material_deductions is not None
        else None
    )
    new_map = _collect_current_project_requirements_map(
        db,
        cart_id=cart.id,
        profile_deductions=profile_deductions,
        other_material_deductions=raw_other_material_deductions,
        require_current_other_material_optimization=raw_other_material_deductions is None,
    )
    delta_map = _compute_inventory_delta(old_map, new_map)
    delta_operations, shortages = _prepare_delta_operations(
        db,
        delta_map=delta_map,
        stock_resolution=stock_resolution,
    )

    if stock_resolution == "cancel" and shortages:
        tx.status = "FAILED"
        tx.error_code = "INSUFFICIENT_STOCK"
        tx.error_detail = json.dumps(shortages, ensure_ascii=False)
        tx.summary_json = {
            "shortage_count": len(shortages),
            "mode": stock_resolution,
        }
        _record_inventory_audit_snapshot(
            db,
            cart_id=cart.id,
            batch_id=tx.batch_id,
            source_scope="order_reserve_failed",
            created_by=actor.id,
            expected_rows=_audit_rows_from_requirements_map(new_map),
            applied_rows=_audit_rows_from_requirements_map(old_map),
            discrepancy_rows=_compute_audit_discrepancy_rows(
                expected_map=new_map,
                applied_map=old_map,
            ),
        )
        return tx, shortages

    movement_count = _apply_delta_movements(
        db,
        tenant_id=tenant_id,
        cart_id=cart.id,
        actor_id=actor.id,
        operations=delta_operations,
        batch_id=tx.batch_id,
        reason="order_reserve",
        movement_type="RESERVE",
        note=f"Order reserve from cart approval {cart.id}",
    )
    applied_snapshot = _requirements_map_to_snapshot_entries(
        _merge_reconcile_applied_map(
            old_map=old_map,
            new_map=new_map,
            operations=delta_operations,
        )
    )

    if approve_project:
        cart.is_teklif = False
        if cart.approval_date is None:
            cart.approval_date = datetime.now(timezone.utc)

    tx.status = "POSTED"
    tx.error_code = None
    tx.error_detail = None
    tx.summary_json = {
        "mode": stock_resolution,
        "movement_count": movement_count,
        "applied_snapshot": applied_snapshot or [],
    }
    _record_inventory_audit_snapshot(
        db,
        cart_id=cart.id,
        batch_id=tx.batch_id,
        source_scope="order_reserve",
        created_by=actor.id,
        expected_rows=_audit_rows_from_requirements_map(new_map),
        applied_rows=applied_snapshot or [],
        discrepancy_rows=_compute_audit_discrepancy_rows(
            expected_map=new_map,
            applied_map=_audit_rows_to_keyed_qty(applied_snapshot or []),
        ),
    )
    _set_project_stock_sync_meta(cart, batch_id=tx.batch_id, actor_id=actor.id)
    return tx, None


def approve_project_with_inventory(
    db: Session,
    *,
    cart_id: UUID,
    actor: AppUser,
    stock_resolution: str,
    priority: str = "normal",
    due_date: Optional[datetime] = None,
    profile_deductions: Optional[list[ProfileDeductionIn]] = None,
    other_material_deductions: Optional[list[OptimizationDeductionIn]] = None,
    other_material_engine_key: Optional[str] = None,
    source_cart_revision: int | None = None,
    client_request_id: str | None = None,
) -> tuple[Cart, CartInventoryTx]:
    if stock_resolution not in {"cancel", "allow_negative"}:
        raise ValueError("stock_resolution must be one of: cancel, allow_negative")

    shortages_to_raise: list[dict] | None = None
    out_project: Cart | None = None
    out_tx: CartInventoryTx | None = None

    try:
        cart = _project_query_for_actor(db, cart_id=cart_id, actor=actor).with_for_update().first()
        if cart is None:
            raise ValueError("Cart not found")

        mode = _get_deduction_mode(db)
        effective_resolution = stock_resolution if mode == "auto" else "skip_deduction"

        if bool(cart.is_teklif) is False:
            tx, _ = _acquire_or_create_project_tx(
                db,
                tenant_id=cart.created_by,
                cart_id=cart.id,
                mode=effective_resolution,
                created_by=actor.id,
            )
            if tx.status != "POSTED":
                tx.status = "POSTED"
                tx.error_code = None
                tx.error_detail = None
                tx.summary_json = tx.summary_json or {"message": "Cart already approved", "movement_count": 0}
            from app.services.order import create_order_on_project_approval
            from app.crud import order as order_crud
            from app.crud.order_pricing_snapshot import create_generated_pricing_snapshot

            snapshot = create_generated_pricing_snapshot(
                db,
                cart_id=cart.id,
                actor_id=actor.id,
                mode="default",
                commit=False,
            )
            order = create_order_on_project_approval(
                db,
                cart=cart,
                tenant_id=cart.created_by,
                performed_by=actor.id,
                priority=priority,
                due_date=due_date,
                source_cart_revision=source_cart_revision,
                client_request_id=client_request_id,
            )
            if order is not None:
                order_crud.sync_order_financials_from_snapshot(
                    db,
                    order=order,
                    snapshot=snapshot,
                )
                from app.crud import order_version as order_version_crud

                order_version_crud.ensure_baseline_order_version(
                    db,
                    order=order,
                    created_by=actor.id,
                    source_cart_revision=source_cart_revision,
                    client_request_id=client_request_id,
                )
            out_project = cart
            out_tx = tx
            db.commit()
            return out_project, out_tx

        ensure_project_prices_synced(cart)

        tx, shortages_to_raise = _process_project_tx(
            db,
            cart=cart,
            actor=actor,
            stock_resolution=effective_resolution,
            approve_project=True,
            allow_resume_from_skip=False,
            reject_if_already_deducted=False,
            profile_deductions=profile_deductions,
            other_material_deductions=other_material_deductions,
            other_material_engine_key=other_material_engine_key,
        )
        if shortages_to_raise:
            db.commit()
            raise InsufficientStockError(shortages_to_raise)

        from app.crud import order as order_crud
        from app.crud import order_version as order_version_crud
        from app.crud.order_pricing_snapshot import create_generated_pricing_snapshot
        from app.services.order import create_order_on_project_approval

        snapshot = create_generated_pricing_snapshot(
            db,
            cart_id=cart.id,
            actor_id=actor.id,
            mode="default",
            commit=False,
        )
        order = create_order_on_project_approval(
            db,
            cart=cart,
            tenant_id=cart.created_by,
            performed_by=actor.id,
            priority=priority,
            due_date=due_date,
            source_cart_revision=source_cart_revision,
            client_request_id=client_request_id,
        )
        order_crud.sync_order_financials_from_snapshot(
            db,
            order=order,
            snapshot=snapshot,
        )
        order_version_crud.ensure_baseline_order_version(
            db,
            order=order,
            created_by=actor.id,
            source_cart_revision=source_cart_revision,
            client_request_id=client_request_id,
        )

        out_project = cart
        out_tx = tx
        db.commit()
    except (InProgressStockTxError, FailedStockTxError, CartRequirementsValidationError, ValueError, PriceSyncRequiredError):
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise

    if out_project is None or out_tx is None:
        raise RuntimeError("Inventory approval flow did not return expected objects")

    return out_project, out_tx


def deduct_project_inventory(
    db: Session,
    *,
    cart_id: UUID,
    actor: AppUser,
    stock_resolution: str,
) -> CartInventoryTx:
    shortages_to_raise: list[dict] | None = None
    out_tx: CartInventoryTx | None = None

    try:
        cart = db.query(Cart).filter(Cart.id == cart_id).with_for_update().first()
        if cart is None:
            raise ValueError("Cart not found")
        if bool(cart.is_teklif):
            raise ValueError("Cart must be approved before manual stock deduction")

        tx, shortages_to_raise = _process_project_tx(
            db,
            cart=cart,
            actor=actor,
            stock_resolution=stock_resolution,
            approve_project=False,
            allow_resume_from_skip=True,
            reject_if_already_deducted=True,
        )

        out_tx = tx
        db.commit()
    except (InProgressStockTxError, FailedStockTxError, CartRequirementsValidationError, ValueError):
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise

    if shortages_to_raise:
        raise InsufficientStockError(shortages_to_raise)

    if out_tx is None:
        raise RuntimeError("Inventory deduction flow did not return expected transaction")

    return out_tx


def revert_project_to_teklif_with_inventory(
    db: Session,
    *,
    cart_id: UUID,
    actor: AppUser,
) -> tuple[Cart, CartInventoryTx]:
    out_project: Cart | None = None
    out_tx: CartInventoryTx | None = None

    try:
        cart = _project_query_for_actor(db, cart_id=cart_id, actor=actor).with_for_update().first()
        if cart is None:
            raise ValueError("Cart not found")

        tx, _ = _acquire_or_create_project_tx(
            db,
            tenant_id=cart.created_by,
            cart_id=cart.id,
            mode="cancel",
            created_by=actor.id,
        )

        old_map = _filter_requirements_map_to_existing_inventory_cards(
            db,
            req_map=_load_applied_snapshot(tx.summary_json),
        )
        new_map: dict[RequirementKey, Decimal] = {}
        delta_map = _compute_inventory_delta(old_map, new_map)

        tx.status = "PENDING"
        tx.mode = "cancel"
        tx.error_code = None
        tx.error_detail = None
        tx.batch_id = uuid4()

        operations, _ = _prepare_delta_operations(
            db,
            delta_map=delta_map,
            stock_resolution="allow_negative",
        )
        movement_count = _apply_delta_movements(
            db,
            tenant_id=cart.created_by,
            cart_id=cart.id,
            actor_id=actor.id,
            operations=operations,
            batch_id=tx.batch_id,
            reason="order_cancelled",
            movement_type="RELEASE",
            note="Order reservation released due to cart revert",
        )

        cart.is_teklif = True
        cart.approval_date = None

        from app.models.order import Order

        linked_order = (
            db.query(Order)
            .filter(Order.cart_id == cart.id)
            .with_for_update()
            .first()
        )
        if linked_order is not None and linked_order.status != "cancelled":
            linked_order.status = "cancelled"
            linked_order.cancellation_date = datetime.now(timezone.utc)
            linked_order.cancellation_reason = "Proje teklife geri donduruldu"

        tx.status = "POSTED"
        tx.summary_json = {
            "mode": "cancel",
            "reason": "ORDER_CANCEL",
            "movement_count": movement_count,
            "applied_snapshot": [],
        }
        _set_project_stock_sync_meta(cart, batch_id=tx.batch_id, actor_id=actor.id)

        out_project = cart
        out_tx = tx
        db.commit()
    except ValueError:
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise

    if out_project is None or out_tx is None:
        raise RuntimeError("Cart cancel flow did not return expected objects")
    return out_project, out_tx


def _snapshot_to_expected_return_map(
    db: Session,
    *,
    snapshot: object,
) -> dict[tuple[str, UUID, Optional[str]], Decimal]:
    if not isinstance(snapshot, dict):
        return {}

    acc: dict[tuple[str, UUID, Optional[str]], Decimal] = defaultdict(lambda: Decimal("0"))

    def _as_uuid(value: object) -> Optional[UUID]:
        try:
            return UUID(str(value))
        except Exception:
            return None

    def _add(item_type: str, item_id: Optional[UUID], variant_key: Optional[str], qty: Decimal) -> None:
        if item_id is None or qty <= 0:
            return
        acc[(item_type, item_id, variant_key)] += qty

    product_cache: dict[UUID, Optional[Product]] = {}
    variant_cache: dict[UUID, Optional[ProductVariant]] = {}

    def _get_product(product_id: UUID) -> Optional[Product]:
        if product_id not in product_cache:
            product_cache[product_id] = db.query(Product).filter(Product.id == product_id).first()
        return product_cache[product_id]

    def _get_variant(variant_id: UUID) -> Optional[ProductVariant]:
        if variant_id not in variant_cache:
            variant_cache[variant_id] = db.query(ProductVariant).filter(ProductVariant.id == variant_id).first()
        return variant_cache[variant_id]

    def _add_product_requirement(row: dict) -> None:
        inventory_item_id = _as_uuid(row.get("inventory_item_id_snapshot"))
        qty_base_snapshot = _to_decimal(row.get("qty_base_snapshot"))
        if inventory_item_id is not None and qty_base_snapshot > 0:
            inventory_item = _get_inventory_item_by_id(
                db,
                inventory_item_id=inventory_item_id,
            )
            if inventory_item is not None:
                _add(
                    str(inventory_item.item_type),
                    inventory_item.item_id,
                    inventory_item.variant_key,
                    qty_base_snapshot,
                )
                return

        product_id = _as_uuid(row.get("product_id"))
        if product_id is None:
            return
        product = _get_product(product_id)
        if product is None:
            return

        variant_id = _as_uuid(row.get("product_variant_id"))
        variant = _get_variant(variant_id) if variant_id is not None else None
        if variant is not None and variant.product_id != product.id:
            return

        inventory_item = _resolve_product_inventory_item(
            db,
            product=product,
            product_variant=variant,
        )
        if inventory_item is None:
            return

        try:
            _validate_product_inventory_item(
                product,
                inventory_item,
                expected_product_item_id=variant.id if variant is not None else product.id,
            )
        except ValueError:
            return

        qty_base = _to_decimal(row.get("quantity")) * _to_decimal(inventory_item.factor_to_base or 1)
        _add(
            str(inventory_item.item_type),
            inventory_item.item_id,
            inventory_item.variant_key,
            qty_base,
        )

    profile_deductions = snapshot.get("profile_deductions")
    if isinstance(profile_deductions, list) and profile_deductions:
        for row in profile_deductions:
            if not isinstance(row, dict):
                continue
            profile_id = _as_uuid(row.get("profile_id"))
            variant_raw = row.get("variant_key")
            variant_key = None if variant_raw in (None, "") else _normalize_profile_variant_key(variant_raw)
            _add("profile", profile_id, variant_key, _to_decimal(row.get("qty")))
    else:
        systems = snapshot.get("systems")
        if isinstance(systems, list):
            for system in systems:
                if not isinstance(system, dict):
                    continue
                profiles = system.get("profiles")
                if not isinstance(profiles, list):
                    continue
                for row in profiles:
                    if not isinstance(row, dict):
                        continue
                    profile_id = _as_uuid(row.get("profile_id"))
                    _add("profile", profile_id, None, _to_decimal(row.get("cut_count")))

        extra_profiles = snapshot.get("extra_profiles")
        if isinstance(extra_profiles, list):
            for row in extra_profiles:
                if not isinstance(row, dict):
                    continue
                profile_id = _as_uuid(row.get("profile_id"))
                _add("profile", profile_id, None, _to_decimal(row.get("cut_count")))

    def _glass_qty(row: dict) -> Decimal:
        area = _to_decimal(row.get("area_m2"))
        if area <= 0:
            width = _to_decimal(row.get("width_mm"))
            height = _to_decimal(row.get("height_mm"))
            if width > 0 and height > 0:
                area = (width * height) / Decimal("1000000")
        count = _to_decimal(row.get("count"))
        return area * count

    systems = snapshot.get("systems")
    if isinstance(systems, list):
        for system in systems:
            if not isinstance(system, dict):
                continue

            glasses = system.get("glasses")
            if isinstance(glasses, list):
                for row in glasses:
                    if not isinstance(row, dict):
                        continue
                    glass_id = _as_uuid(row.get("glass_type_id"))
                    _add("glass", glass_id, None, _glass_qty(row))

            materials = system.get("materials")
            if isinstance(materials, list):
                for row in materials:
                    if not isinstance(row, dict):
                        continue
                    material_id = _as_uuid(row.get("material_id"))
                    variant_raw = row.get("variant_key")
                    variant_key = None if variant_raw in (None, "") else str(variant_raw).strip()
                    _add("other_material", material_id, variant_key, _to_decimal(row.get("count")))

            remotes = system.get("remotes")
            if isinstance(remotes, list):
                for row in remotes:
                    if not isinstance(row, dict):
                        continue
                    remote_id = _as_uuid(row.get("remote_id"))
                    _add("remote", remote_id, None, _to_decimal(row.get("count")))

    extra_glasses = snapshot.get("extra_glasses")
    if isinstance(extra_glasses, list):
        for row in extra_glasses:
            if not isinstance(row, dict):
                continue
            glass_id = _as_uuid(row.get("glass_type_id"))
            _add("glass", glass_id, None, _glass_qty(row))

    extra_materials = snapshot.get("extra_materials")
    if isinstance(extra_materials, list):
        for row in extra_materials:
            if not isinstance(row, dict):
                continue
            material_id = _as_uuid(row.get("material_id"))
            variant_raw = row.get("variant_key")
            variant_key = None if variant_raw in (None, "") else str(variant_raw).strip()
            _add("other_material", material_id, variant_key, _to_decimal(row.get("count")))

    extra_remotes = snapshot.get("extra_remotes")
    if isinstance(extra_remotes, list):
        for row in extra_remotes:
            if not isinstance(row, dict):
                continue
            remote_id = _as_uuid(row.get("remote_id"))
            _add("remote", remote_id, None, _to_decimal(row.get("count")))

    products = snapshot.get("products")
    if isinstance(products, list):
        for row in products:
            if not isinstance(row, dict):
                continue
            _add_product_requirement(row)

    return {key: qty for key, qty in acc.items() if qty > 0}


def _project_requirements_to_expected_return_map(
    req_map: dict[RequirementKey, Decimal],
) -> dict[tuple[str, UUID, Optional[str]], Decimal]:
    out: dict[tuple[str, UUID, Optional[str]], Decimal] = defaultdict(lambda: Decimal("0"))
    for _source_bucket, item_type, item_id, variant_key, _base_uom in req_map.keys():
        qty = req_map[(_source_bucket, item_type, item_id, variant_key, _base_uom)]
        if qty <= 0:
            continue
        out[(item_type, item_id, variant_key)] += qty
    return {key: qty for key, qty in out.items() if qty > 0}


def _load_expected_return_map(
    db: Session,
    *,
    order,
) -> tuple[dict[tuple[str, UUID, Optional[str]], Decimal], str]:
    latest_version = (
        db.query(OrderVersion)
        .filter(OrderVersion.order_id == order.id)
        .order_by(OrderVersion.version_number.desc(), OrderVersion.created_at.desc())
        .first()
    )
    if latest_version is not None:
        version_map = _snapshot_to_expected_return_map(
            db,
            snapshot=latest_version.items_snapshot or {},
        )
        if version_map:
            return version_map, f"order_version:{latest_version.version_number}"

    req_map = _collect_current_project_requirements_map(db, cart_id=order.cart_id)
    return _project_requirements_to_expected_return_map(req_map), "project_current"


def _load_already_returned_map(
    db: Session,
    *,
    order,
) -> dict[tuple[str, UUID, Optional[str]], Decimal]:
    rows = (
        db.query(
            InventoryItem.item_type,
            InventoryItem.item_id,
            InventoryItem.variant_key,
            InventoryMovement.qty_delta_base,
        )
        .join(InventoryItem, InventoryMovement.inventory_item_id == InventoryItem.id)
        .filter(
            InventoryMovement.cart_id == order.cart_id,
            InventoryMovement.reason == "order_return",
            InventoryMovement.movement_type == "IN",
        )
        .all()
    )
    out: dict[tuple[str, UUID, Optional[str]], Decimal] = defaultdict(lambda: Decimal("0"))
    for item_type, item_id, variant_key, qty_delta_base in rows:
        qty = _to_decimal(qty_delta_base)
        if qty <= 0:
            continue
        out[(str(item_type), item_id, variant_key)] += qty
    return dict(out)


def _resolve_qty_for_key(
    source_map: dict[tuple[str, UUID, Optional[str]], Decimal],
    *,
    item_type: str,
    item_id: UUID,
    variant_key: Optional[str],
) -> Decimal:
    direct = source_map.get((item_type, item_id, variant_key), Decimal("0"))
    if direct > 0:
        return direct
    if variant_key is None:
        total = Decimal("0")
        for (map_item_type, map_item_id, _map_variant), qty in source_map.items():
            if map_item_type == item_type and map_item_id == item_id:
                total += qty
        return total
    return source_map.get((item_type, item_id, None), Decimal("0"))


def _latest_product_snapshot_row_for_order(
    db: Session,
    *,
    order,
    cart_product_id: UUID,
) -> dict[str, Any] | None:
    latest_version = (
        db.query(OrderVersion)
        .filter(OrderVersion.order_id == order.id)
        .order_by(OrderVersion.version_number.desc(), OrderVersion.created_at.desc())
        .first()
    )
    if latest_version is not None:
        products = (latest_version.items_snapshot or {}).get("products")
        if isinstance(products, list):
            for row in products:
                if not isinstance(row, dict):
                    continue
                try:
                    if UUID(str(row.get("id"))) == cart_product_id:
                        return row
                except Exception:
                    continue

    current_row = (
        db.query(CartProduct)
        .filter(
            CartProduct.id == cart_product_id,
            CartProduct.cart_id == order.cart_id,
        )
        .first()
    )
    if current_row is None:
        return None

    from app.crud import cart_product as project_product_crud

    return jsonable_encoder(project_product_crud.serialize_project_product(current_row).dict())


def build_product_stock_return_item(
    db: Session,
    *,
    order,
    cart_product_id: UUID,
    quantity: Decimal | int | float | str,
    return_reason: str,
) -> dict[str, Any]:
    snapshot_row = _latest_product_snapshot_row_for_order(
        db,
        order=order,
        cart_product_id=cart_product_id,
    )
    if snapshot_row is None:
        raise ValueError("Cart product snapshot not found for this order")

    inventory_item_id = _as_uuid(snapshot_row.get("inventory_item_id_snapshot"))
    if inventory_item_id is None:
        raise ValueError("Cart product inventory snapshot is missing")

    inventory_item = _get_inventory_item_by_id(db, inventory_item_id=inventory_item_id)
    if inventory_item is None:
        raise ValueError("Cart product inventory card no longer exists")

    line_qty = _to_decimal(snapshot_row.get("quantity"))
    qty_base_total = _to_decimal(snapshot_row.get("qty_base_snapshot"))
    requested_qty = _to_decimal(quantity)
    if requested_qty <= 0:
        raise ValueError("quantity must be positive")
    if line_qty <= 0 or qty_base_total <= 0:
        raise ValueError("Cart product snapshot quantity is invalid")

    qty_base = requested_qty * (qty_base_total / line_qty)
    if qty_base <= 0:
        raise ValueError("Resolved qty_base must be positive")

    return {
        "item_type": str(inventory_item.item_type),
        "item_id": inventory_item.item_id,
        "variant_key": inventory_item.variant_key,
        "qty_base": qty_base,
        "return_reason": return_reason,
        "cart_product_id": cart_product_id,
        "requested_quantity": requested_qty,
        "inventory_item_id": inventory_item.id,
        "base_uom": str(inventory_item.base_uom or ""),
    }


def restore_stock_on_return(
    db: Session,
    *,
    order,
    returned_items: list[dict],
    reason: str,
    performed_by: UUID,
    general_notes: str | None = None,
) -> tuple[list[InventoryMovement], int]:
    reason_text = (reason or "").strip() or "order_return"
    if not returned_items:
        raise ValueError("returned_items must not be empty")

    allowed_types = {"profile", "glass", "other_material", "remote", "product"}
    expected_map, expected_source = _load_expected_return_map(db, order=order)
    already_returned_map = _load_already_returned_map(db, order=order)

    request_acc: dict[tuple[str, UUID, Optional[str]], Decimal] = defaultdict(lambda: Decimal("0"))
    normalized_rows: list[dict[str, Any]] = []
    validation_errors: list[dict[str, Any]] = []

    for idx, row in enumerate(returned_items):
        item_type = str(row.get("item_type") or "").strip().lower()
        if item_type not in allowed_types:
            validation_errors.append(
                {
                    "index": idx,
                    "code": "UNSUPPORTED_ITEM_TYPE",
                    "message": f"Unsupported item_type: {item_type}",
                }
            )
            continue

        try:
            item_id = UUID(str(row.get("item_id")))
        except Exception:
            validation_errors.append(
                {
                    "index": idx,
                    "code": "INVALID_ITEM_ID",
                    "message": "Invalid item_id",
                }
            )
            continue

        variant_key_raw = row.get("variant_key")
        variant_key: str | None = None if variant_key_raw in (None, "") else str(variant_key_raw).strip()
        if item_type == "profile" and variant_key is not None:
            variant_key = _normalize_profile_variant_key(variant_key)

        qty_base = _to_decimal(row.get("qty_base"))
        if qty_base <= 0:
            validation_errors.append(
                {
                    "index": idx,
                    "code": "INVALID_QTY",
                    "message": "qty_base must be positive",
                }
            )
            continue

        expected_qty = _resolve_qty_for_key(
            expected_map,
            item_type=item_type,
            item_id=item_id,
            variant_key=variant_key,
        )
        already_returned = _resolve_qty_for_key(
            already_returned_map,
            item_type=item_type,
            item_id=item_id,
            variant_key=variant_key,
        )
        request_key = (item_type, item_id, variant_key)
        request_acc[request_key] += qty_base

        if expected_qty <= 0:
            validation_errors.append(
                {
                    "index": idx,
                    "code": "ITEM_NOT_IN_SNAPSHOT",
                    "item_type": item_type,
                    "item_id": str(item_id),
                    "variant_key": variant_key,
                    "snapshot_source": expected_source,
                }
            )
            continue

        if already_returned + request_acc[request_key] > expected_qty:
            remaining = max(Decimal("0"), expected_qty - already_returned)
            validation_errors.append(
                {
                    "index": idx,
                    "code": "EXCEEDS_RETURNABLE_QTY",
                    "item_type": item_type,
                    "item_id": str(item_id),
                    "variant_key": variant_key,
                    "expected_qty_base": str(expected_qty),
                    "already_returned_qty_base": str(already_returned),
                    "requested_qty_base": str(request_acc[request_key]),
                    "remaining_qty_base": str(remaining),
                    "snapshot_source": expected_source,
                }
            )
            continue

        normalized_rows.append(
            {
                "item_type": item_type,
                "item_id": item_id,
                "variant_key": variant_key,
                "qty_base": qty_base,
                "return_reason": str(row.get("return_reason") or "").strip(),
            }
        )

    if validation_errors:
        raise ValueError(
            f"Invalid returned_items: {json.dumps({'errors': validation_errors}, ensure_ascii=False)}"
        )

    movements: list[InventoryMovement] = []
    skipped_count = 0
    batch_id = uuid4()

    for row in normalized_rows:
        item_type = row["item_type"]
        item_id = row["item_id"]
        variant_key = row["variant_key"]
        qty_base = row["qty_base"]

        inventory_item = _find_inventory_item(
            db,
            item_type=item_type,
            item_id=item_id,
            variant_key=variant_key,
        )
        if inventory_item is None:
            skipped_count += 1
            continue

        before = _to_decimal(inventory_item.current_qty_base)
        after = before + qty_base
        inventory_item.current_qty_base = after

        note_parts: list[str] = [reason_text]
        return_reason = str(row.get("return_reason") or "").strip()
        if return_reason:
            note_parts.append(f"item_reason={return_reason}")
        if general_notes:
            note_parts.append(f"notes={general_notes.strip()}")

        movement = InventoryMovement(
            tenant_id=order.tenant_id,
            inventory_item_id=inventory_item.id,
            movement_type="IN",
            reason="order_return",
            source_type="stock_return",
            qty_delta_base=qty_base,
            balance_before_base=before,
            balance_after_base=after,
            batch_id=batch_id,
            cart_id=order.cart_id,
            idempotency_key=None,
            note=" | ".join(part for part in note_parts if part),
            created_by=performed_by,
        )
        db.add(movement)
        movements.append(movement)

    db.flush()

    expected_return_rows: list[dict[str, Any]] = []
    applied_return_rows: list[dict[str, Any]] = []
    discrepancy_return_rows: list[dict[str, Any]] = []

    applied_by_key: dict[tuple[str, UUID, Optional[str]], Decimal] = defaultdict(lambda: Decimal("0"))
    for movement in movements:
        inventory_item = _get_inventory_item_by_id(db, inventory_item_id=movement.inventory_item_id)
        if inventory_item is None:
            continue
        key = (str(inventory_item.item_type), inventory_item.item_id, inventory_item.variant_key)
        applied_by_key[key] += _to_decimal(movement.qty_delta_base)

    expected_by_key: dict[tuple[str, UUID, Optional[str]], dict[str, Any]] = {}
    for row in normalized_rows:
        inventory_item = _find_inventory_item(
            db,
            item_type=row["item_type"],
            item_id=row["item_id"],
            variant_key=row["variant_key"],
        )
        base_uom = str(getattr(inventory_item, "base_uom", "") or "")
        key = (row["item_type"], row["item_id"], row["variant_key"])
        entry = expected_by_key.setdefault(
            key,
            {
                "source_bucket": PRODUCT_SOURCE_BUCKET if row["item_type"] == "product" else SYSTEM_SOURCE_BUCKET,
                "item_type": row["item_type"],
                "item_id": str(row["item_id"]),
                "variant_key": row["variant_key"],
                "base_uom": base_uom,
                "qty_base": Decimal("0"),
            },
        )
        entry["qty_base"] += _to_decimal(row["qty_base"])

    for entry in expected_by_key.values():
        expected_return_rows.append(
            {
                **entry,
                "qty_base": str(entry["qty_base"]),
            }
        )
        applied_qty = applied_by_key.get(
            (entry["item_type"], UUID(entry["item_id"]), entry["variant_key"]),
            Decimal("0"),
        )
        if applied_qty > 0:
            applied_return_rows.append(
                {
                    **entry,
                    "qty_base": str(applied_qty),
                }
            )
        discrepancy_qty = entry["qty_base"] - applied_qty
        if discrepancy_qty > 0:
            discrepancy_return_rows.append(
                {
                    "source_bucket": entry["source_bucket"],
                    "item_type": entry["item_type"],
                    "item_id": entry["item_id"],
                    "variant_key": entry["variant_key"],
                    "base_uom": entry["base_uom"],
                    "expected_qty": str(entry["qty_base"]),
                    "actual_qty": str(applied_qty),
                    "discrepancy_qty": str(discrepancy_qty),
                }
            )

    _record_inventory_audit_snapshot(
        db,
        cart_id=order.cart_id,
        batch_id=batch_id,
        source_scope="order_return",
        created_by=performed_by,
        expected_rows=expected_return_rows,
        applied_rows=applied_return_rows,
        discrepancy_rows=discrepancy_return_rows,
    )

    from app.crud import order as order_crud

    order_crud.add_order_history(
        db,
        order_id=order.id,
        action="stock_returned",
        old_value=None,
        new_value=str(len(movements)),
        details={
            "movement_count": len(movements),
            "skipped_count": skipped_count,
            "reason": reason_text,
            "snapshot_source": expected_source,
        },
        performed_by=performed_by,
    )
    return movements, skipped_count


def reconcile_project_inventory_no_commit(
    db: Session,
    *,
    cart: Cart,
    actor: AppUser,
    stock_resolution: Literal["cancel", "allow_negative"] = "cancel",
    profile_deductions: Optional[list[ProfileDeductionIn]] = None,
    other_material_deductions: Optional[list[OptimizationDeductionIn]] = None,
    other_material_engine_key: Optional[str] = None,
    persist_optimization_state: bool = True,
    reason: str = "PROJECT_UPDATE",
    note: Optional[str] = None,
    snapshot_source: str = "project_current",
) -> CartInventoryTx:
    if stock_resolution not in {"cancel", "allow_negative"}:
        raise ValueError("stock_resolution must be one of: cancel, allow_negative")
    if bool(cart.is_teklif):
        raise ValueError("Reconcile is allowed only for approved projects (is_teklif=false)")

    tx, _ = _acquire_or_create_project_tx(
        db,
        tenant_id=cart.created_by,
        cart_id=cart.id,
        mode=stock_resolution,
        created_by=actor.id,
    )
    tx.status = "PENDING"
    tx.mode = stock_resolution
    tx.error_code = None
    tx.error_detail = None
    tx.batch_id = uuid4()

    old_map = _filter_requirements_map_to_existing_inventory_cards(
        db,
        req_map=_load_applied_snapshot(tx.summary_json),
    )
    profile_override = None
    if profile_deductions is not None:
        if persist_optimization_state:
            validate_and_replace_project_profile_deductions_for_reconcile(
                db,
                cart_id=cart.id,
                profile_deductions=profile_deductions,
            )
            _upsert_profile_optimization_from_reconcile(
                db,
                cart_id=cart.id,
                actor_id=actor.id,
            )
        else:
            _validate_profile_deductions_for_reconcile(
                db,
                cart_id=cart.id,
                profile_deductions=profile_deductions,
            )
            profile_override = profile_deductions
    elif persist_optimization_state:
        _sync_profile_deductions_from_current_profile_optimization(
            db,
            cart_id=cart.id,
        )

    raw_other_material_deductions = (
        [row.dict() for row in other_material_deductions]
        if other_material_deductions is not None
        else None
    )
    new_map = _collect_current_project_requirements_map(
        db,
        cart_id=cart.id,
        profile_deductions=profile_override,
        other_material_deductions=raw_other_material_deductions,
        require_current_other_material_optimization=raw_other_material_deductions is None,
    )
    if other_material_deductions is not None and persist_optimization_state:
        _upsert_other_material_optimization_from_reconcile(
            db,
            cart_id=cart.id,
            actor_id=actor.id,
            deductions=other_material_deductions,
            engine_key=other_material_engine_key,
        )
    delta_map = _compute_inventory_delta(old_map, new_map)

    operations, shortages = _prepare_delta_operations(
        db,
        delta_map=delta_map,
        stock_resolution=stock_resolution,
    )
    if stock_resolution == "cancel" and shortages:
        tx.status = "FAILED"
        tx.error_code = "INSUFFICIENT_STOCK"
        tx.error_detail = json.dumps(shortages, ensure_ascii=False)
        tx.summary_json = {
            "mode": stock_resolution,
            "reason": reason,
            "snapshot_source": snapshot_source,
            "shortage_count": len(shortages),
            "applied_snapshot": _requirements_map_to_snapshot_entries(old_map),
        }
        _record_inventory_audit_snapshot(
            db,
            cart_id=cart.id,
            batch_id=tx.batch_id,
            source_scope=reason,
            created_by=actor.id,
            expected_rows=_audit_rows_from_requirements_map(new_map),
            applied_rows=_audit_rows_from_requirements_map(old_map),
            discrepancy_rows=_compute_audit_discrepancy_rows(
                expected_map=new_map,
                applied_map=old_map,
            ),
        )
        raise ValueError("Insufficient stock for change order stock impact")

    movement_count = _apply_delta_movements(
        db,
        tenant_id=cart.created_by,
        cart_id=cart.id,
        actor_id=actor.id,
        operations=operations,
        batch_id=tx.batch_id,
        reason=reason,
        note=note or "Change order stock impact reconcile",
    )
    applied_map = _merge_reconcile_applied_map(
        old_map=old_map,
        new_map=new_map,
        operations=operations,
    )
    tx.status = "POSTED"
    tx.summary_json = {
        "mode": stock_resolution,
        "reason": reason,
        "snapshot_source": snapshot_source,
        "movement_count": movement_count,
        "applied_snapshot": _requirements_map_to_snapshot_entries(applied_map),
    }
    _record_inventory_audit_snapshot(
        db,
        cart_id=cart.id,
        batch_id=tx.batch_id,
        source_scope=reason,
        created_by=actor.id,
        expected_rows=_audit_rows_from_requirements_map(new_map),
        applied_rows=_audit_rows_from_requirements_map(applied_map),
        discrepancy_rows=_compute_audit_discrepancy_rows(
            expected_map=new_map,
            applied_map=applied_map,
        ),
    )
    _set_project_stock_sync_meta(cart, batch_id=tx.batch_id, actor_id=actor.id)
    db.flush()
    return tx


def reconcile_project_inventory(
    db: Session,
    *,
    cart_id: UUID,
    actor: AppUser,
    stock_resolution: Literal["cancel", "allow_negative"] = "cancel",
    profile_deductions: Optional[list[ProfileDeductionIn]] = None,
    other_material_deductions: Optional[list[OptimizationDeductionIn]] = None,
    other_material_engine_key: Optional[str] = None,
    persist_optimization_state: bool = True,
    snapshot_source: str = "project_current",
) -> tuple[Cart, CartInventoryTx]:
    if stock_resolution not in {"cancel", "allow_negative"}:
        raise ValueError("stock_resolution must be one of: cancel, allow_negative")

    out_project: Cart | None = None
    out_tx: CartInventoryTx | None = None
    shortages_to_raise: list[dict] | None = None

    try:
        cart = _project_query_for_actor(db, cart_id=cart_id, actor=actor).with_for_update().first()
        if cart is None:
            raise ValueError("Cart not found")
        if bool(cart.is_teklif):
            raise ValueError("Reconcile is allowed only for approved projects (is_teklif=false)")

        tx, _ = _acquire_or_create_project_tx(
            db,
            tenant_id=cart.created_by,
            cart_id=cart.id,
            mode=stock_resolution,
            created_by=actor.id,
        )
        tx.status = "PENDING"
        tx.mode = stock_resolution
        tx.error_code = None
        tx.error_detail = None
        tx.batch_id = uuid4()

        old_map = _filter_requirements_map_to_existing_inventory_cards(
            db,
            req_map=_load_applied_snapshot(tx.summary_json),
        )
        profile_override = None
        if profile_deductions is not None:
            if persist_optimization_state:
                validate_and_replace_project_profile_deductions_for_reconcile(
                    db,
                    cart_id=cart.id,
                    profile_deductions=profile_deductions,
                )
                _upsert_profile_optimization_from_reconcile(
                    db,
                    cart_id=cart.id,
                    actor_id=actor.id,
                )
            else:
                _validate_profile_deductions_for_reconcile(
                    db,
                    cart_id=cart.id,
                    profile_deductions=profile_deductions,
                )
                profile_override = profile_deductions
        elif persist_optimization_state:
            _sync_profile_deductions_from_current_profile_optimization(
                db,
                cart_id=cart.id,
            )
        raw_other_material_deductions = (
            [row.dict() for row in other_material_deductions]
            if other_material_deductions is not None
            else None
        )
        new_map = _collect_current_project_requirements_map(
            db,
            cart_id=cart.id,
            profile_deductions=profile_override,
            other_material_deductions=raw_other_material_deductions,
            require_current_other_material_optimization=raw_other_material_deductions is None,
        )
        if other_material_deductions is not None and persist_optimization_state:
            _upsert_other_material_optimization_from_reconcile(
                db,
                cart_id=cart.id,
                actor_id=actor.id,
                deductions=other_material_deductions,
                engine_key=other_material_engine_key,
            )
        delta_map = _compute_inventory_delta(old_map, new_map)

        operations, shortages = _prepare_delta_operations(
            db,
            delta_map=delta_map,
            stock_resolution=stock_resolution,
        )
        if stock_resolution == "cancel" and shortages:
            tx.status = "FAILED"
            tx.error_code = "INSUFFICIENT_STOCK"
            tx.error_detail = json.dumps(shortages, ensure_ascii=False)
            tx.summary_json = {
                "mode": stock_resolution,
                "reason": "PROJECT_UPDATE",
                "snapshot_source": snapshot_source,
                "shortage_count": len(shortages),
                "applied_snapshot": _requirements_map_to_snapshot_entries(old_map),
            }
            _record_inventory_audit_snapshot(
                db,
                cart_id=cart.id,
                batch_id=tx.batch_id,
                source_scope="PROJECT_UPDATE_FAILED",
                created_by=actor.id,
                expected_rows=_audit_rows_from_requirements_map(new_map),
                applied_rows=_audit_rows_from_requirements_map(old_map),
                discrepancy_rows=_compute_audit_discrepancy_rows(
                    expected_map=new_map,
                    applied_map=old_map,
                ),
            )
            out_project = cart
            out_tx = tx
            db.commit()
            shortages_to_raise = shortages
        else:
            movement_count = _apply_delta_movements(
                db,
                tenant_id=cart.created_by,
                cart_id=cart.id,
                actor_id=actor.id,
                operations=operations,
                batch_id=tx.batch_id,
                reason="PROJECT_UPDATE",
                note="Proje güncellemesi",
            )
            tx.status = "POSTED"
            applied_map = _merge_reconcile_applied_map(
                old_map=old_map,
                new_map=new_map,
                operations=operations,
            )
            tx.summary_json = {
                "mode": stock_resolution,
                "reason": "PROJECT_UPDATE",
                "snapshot_source": snapshot_source,
                "movement_count": movement_count,
                "applied_snapshot": _requirements_map_to_snapshot_entries(applied_map),
            }
            _record_inventory_audit_snapshot(
                db,
                cart_id=cart.id,
                batch_id=tx.batch_id,
                source_scope="PROJECT_UPDATE",
                created_by=actor.id,
                expected_rows=_audit_rows_from_requirements_map(new_map),
                applied_rows=_audit_rows_from_requirements_map(applied_map),
                discrepancy_rows=_compute_audit_discrepancy_rows(
                    expected_map=new_map,
                    applied_map=applied_map,
                ),
            )
            _set_project_stock_sync_meta(cart, batch_id=tx.batch_id, actor_id=actor.id)
            out_project = cart
            out_tx = tx
            db.commit()
    except (InProgressStockTxError, FailedStockTxError, CartRequirementsValidationError, ValueError):
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise

    if shortages_to_raise:
        raise InsufficientStockError(shortages_to_raise)

    if out_project is None or out_tx is None:
        raise RuntimeError("Cart reconcile flow did not return expected objects")
    return out_project, out_tx


def upsert_profile_item_config(
    db: Session,
    *,
    profile_id: UUID,
    payload: InventoryItemProfileUpsertIn,
) -> InventoryItem:
    variant_key = payload.variant_key
    if not variant_key:
        profile_row = (
            db.query(ProfileLength.length_mm)
            .filter(
                ProfileLength.profile_id == profile_id,
                ProfileLength.is_active == True,  # noqa: E712
            )
            .order_by(ProfileLength.length_mm.asc())
            .first()
        )
        if profile_row is None:
            exists = (
                db.query(Profile.id)
                .filter(
                    Profile.id == profile_id,
                    Profile.is_deleted == False,  # noqa: E712
                )
                .first()
            )
            if exists is None:
                raise ValueError("Profile not found")
            raise ValueError("Profile has no active lengths")
        variant_key = _normalize_variant_key(profile_row[0])

    if payload.base_uom is not None and payload.base_uom != "ADET":
        raise ValueError("Profile inventory base_uom must be ADET")

    try:
        item = (
            db.query(InventoryItem)
            .filter(
                InventoryItem.item_type == "profile",
                InventoryItem.item_id == profile_id,
                InventoryItem.variant_key == variant_key,
            )
            .with_for_update()
            .first()
        )

        if item is None:
            savepoint = db.begin_nested()
            try:
                item = InventoryItem(
                    item_type="profile",
                    item_id=profile_id,
                    variant_key=variant_key,
                    base_uom="ADET",
                    factor_to_base=_to_decimal(payload.factor_to_base) if payload.factor_to_base is not None else Decimal("1"),
                    current_qty_base=Decimal("0"),
                    min_qty_base=_to_decimal(payload.min_qty_base),
                    is_active=True if payload.is_active is None else bool(payload.is_active),
                )
                db.add(item)
                db.flush()
                savepoint.commit()
            except IntegrityError:
                savepoint.rollback()
                item = (
                    db.query(InventoryItem)
                    .filter(
                        InventoryItem.item_type == "profile",
                        InventoryItem.item_id == profile_id,
                        InventoryItem.variant_key == variant_key,
                    )
                    .with_for_update()
                    .first()
                )

        if item is None:
            raise RuntimeError("Failed to create or lock inventory item")

        if payload.factor_to_base is not None:
            item.factor_to_base = _to_decimal(payload.factor_to_base)
        if payload.min_qty_base is not None:
            item.min_qty_base = _to_decimal(payload.min_qty_base)
        if payload.is_active is not None:
            item.is_active = bool(payload.is_active)
        db.commit()
    except Exception:
        db.rollback()
        raise

    db.refresh(item)
    return item


def apply_manual_movement(
    db: Session,
    *,
    actor: AppUser,
    payload: ManualInventoryMovementIn,
) -> InventoryMovement:
    variant_key = payload.variant_key
    if payload.item_type == "profile":
        if not variant_key:
            raise ValueError("variant_key is required for profile movements")
        variant_key = str(variant_key)
    else:
        variant_key = None

    try:
        existing = (
            db.query(InventoryMovement)
            .filter(
                InventoryMovement.tenant_id == actor.id,
                InventoryMovement.idempotency_key == payload.idempotency_key,
            )
            .first()
        )
        if existing is not None:
            return existing

        item = _find_inventory_item(
            db,
            item_type=payload.item_type,
            item_id=payload.item_id,
            variant_key=variant_key,
        )
        if item is None:
            raise ValueError(
                f"Stok kartı bulunamadı: {payload.item_type}/{payload.item_id}"
                f"{f'/{variant_key}' if variant_key else ''}. "
                "Önce stok kartı oluşturmanız gerekiyor."
            )

        before = _to_decimal(item.current_qty_base)
        delta = _to_decimal(payload.qty_delta_base)
        after = before + delta
        item.current_qty_base = after

        movement = InventoryMovement(
            tenant_id=actor.id,
            inventory_item_id=item.id,
            movement_type=payload.movement_type,
            reason=payload.reason,
            source_type="manual_adjust",
            qty_delta_base=delta,
            balance_before_base=before,
            balance_after_base=after,
            batch_id=None,
            cart_id=payload.cart_id,
            idempotency_key=payload.idempotency_key,
            note=payload.note,
            created_by=actor.id,
        )
        db.add(movement)
        db.commit()
    except Exception:
        db.rollback()
        raise

    db.refresh(movement)
    return movement
