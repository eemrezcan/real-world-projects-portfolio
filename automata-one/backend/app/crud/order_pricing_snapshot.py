from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Literal, Optional, Tuple
from uuid import UUID

from sqlalchemy.orm import Session, selectinload

from app.crud import cart_product as project_product_crud
from app.models.cart import (
    Cart,
    CartSystem,
    CartSystemGlass,
    CartSystemMaterial,
    CartSystemProfile,
    CartSystemRemote,
)
from app.models.order_pricing_snapshot import OrderPricingSnapshot
from app.models.cart_product import CartProduct
from app.models.system import SystemVariant
from app.schemas.order_pricing_snapshot import PricingSnapshotIn


TWO_PLACES = Decimal("0.01")
PRICING_TAX_RATE = Decimal("0.20")


def _to_decimal(value: object, default: str = "0") -> Decimal:
    if value is None:
        return Decimal(default)
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(default)


def _money(value: Decimal) -> Decimal:
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _sort_key(row) -> tuple[int, str, str]:
    return (
        int(getattr(row, "order_index", 0) or 0),
        str(getattr(row, "created_at", "") or ""),
        str(getattr(row, "id", "") or ""),
    )


def _serialize_decimal(value: Decimal) -> float:
    return float(value)


def _serialize_uuid(value: object) -> str | None:
    if value in (None, ""):
        return None
    return str(value)


def _profile_qty(row) -> tuple[Decimal, str]:
    weight = _to_decimal(getattr(row, "total_weight_kg", None), "0")
    if weight > 0:
        return weight, "kg"
    return _to_decimal(getattr(row, "cut_count", None), "0"), "adet"


def _glass_qty(row) -> tuple[Decimal, str]:
    area = _to_decimal(getattr(row, "area_m2", None), "0")
    count = _to_decimal(getattr(row, "count", None), "0")
    if area > 0 and count > 0:
        return area * count, "m2"
    return count, "adet"


def _line_total(*, qty: Decimal, unit_price: Decimal) -> Decimal:
    return _money(qty * unit_price)


def _source_unit_price(*, unit_price_try: Decimal, fx_rate_to_try: Decimal, price_currency: str) -> Decimal:
    if price_currency.upper() == "TRY" or fx_rate_to_try <= 0:
        return _money(unit_price_try)
    return _money(unit_price_try / fx_rate_to_try)


def _pricing_metadata(
    *,
    qty_uom: str,
    unit_price_try: Decimal,
    total_price: Decimal,
    price_currency: str,
    fx_rate_to_try: Decimal,
    formula: str,
) -> dict[str, float | str]:
    return {
        "pricing_uom": qty_uom,
        "source_currency": price_currency,
        "source_unit_price": _serialize_decimal(
            _source_unit_price(
                unit_price_try=unit_price_try,
                fx_rate_to_try=fx_rate_to_try,
                price_currency=price_currency,
            )
        ),
        "unit_price_try": _serialize_decimal(unit_price_try),
        "line_total_try": _serialize_decimal(total_price),
        "line_total_formula": formula,
    }


def _project_for_snapshot(db: Session, *, cart_id: UUID) -> Cart | None:
    return (
        db.query(Cart)
        .options(
            selectinload(Cart.systems)
            .selectinload(CartSystem.profiles)
            .selectinload(CartSystemProfile.profile),
            selectinload(Cart.systems)
            .selectinload(CartSystem.glasses)
            .selectinload(CartSystemGlass.glass_type),
            selectinload(Cart.systems)
            .selectinload(CartSystem.materials)
            .selectinload(CartSystemMaterial.material),
            selectinload(Cart.systems)
            .selectinload(CartSystem.remotes)
            .selectinload(CartSystemRemote.remote),
            selectinload(Cart.products).selectinload(CartProduct.product),
            selectinload(Cart.products).selectinload(CartProduct.product_variant),
        )
        .filter(Cart.id == cart_id)
        .first()
    )


def build_generated_pricing_snapshot_payload(
    db: Session,
    *,
    cart_id: UUID,
    mode: Literal["press", "painted", "default"] = "default",
) -> PricingSnapshotIn:
    cart = _project_for_snapshot(db, cart_id=cart_id)
    if cart is None:
        raise ValueError("Cart not found")

    rows: list[dict] = []
    systems_total = Decimal("0")
    products_total = Decimal("0")
    extras_total = Decimal("0")
    system_variant_ids = {system.system_variant_id for system in cart.systems if getattr(system, "system_variant_id", None)}
    system_variant_map = {
        row.id: row
        for row in db.query(SystemVariant).filter(SystemVariant.id.in_(system_variant_ids) if system_variant_ids else False).all()
    }
    for system in sorted(cart.systems, key=_sort_key):
        variant_row = system_variant_map.get(system.system_variant_id)
        system_id = getattr(variant_row, "system_id", None)
        for profile in sorted(system.profiles, key=_sort_key):
            if not bool(getattr(profile, "is_cart_active", True)):
                continue
            qty, qty_uom = _profile_qty(profile)
            unit_price = _to_decimal(getattr(profile, "unit_price", None), "0")
            total_price = _line_total(qty=qty, unit_price=unit_price)
            price_currency = str(getattr(profile, "price_currency", None) or "TRY")
            fx_rate_to_try = _to_decimal(getattr(profile, "fx_rate_to_try", None), "1")
            systems_total += total_price
            rows.append(
                {
                    "type": "system",
                    "item_type": "system_profile",
                    "item_id": _serialize_uuid(profile.id),
                    "cart_system_id": _serialize_uuid(system.id),
                    "system_variant_id": _serialize_uuid(system.system_variant_id),
                    "system_id": _serialize_uuid(system_id),
                    "profile_id": _serialize_uuid(profile.profile_id),
                    "profile_code": getattr(getattr(profile, "profile", None), "profil_kodu", None),
                    "item_name": getattr(getattr(profile, "profile", None), "profil_isim", None),
                    "qty": _serialize_decimal(qty),
                    "qty_uom": qty_uom,
                    "unit_price": _serialize_decimal(unit_price),
                    "total_price": _serialize_decimal(total_price),
                    "price_currency": price_currency,
                    "fx_rate_to_try": _serialize_decimal(fx_rate_to_try),
                    "is_painted": bool(getattr(profile, "is_painted", False)),
                    **_pricing_metadata(
                        qty_uom=qty_uom,
                        unit_price_try=unit_price,
                        total_price=total_price,
                        price_currency=price_currency,
                        fx_rate_to_try=fx_rate_to_try,
                        formula="qty * unit_price_try",
                    ),
                }
            )

        for glass in sorted(system.glasses, key=_sort_key):
            if not bool(getattr(glass, "is_cart_active", True)):
                continue
            qty, qty_uom = _glass_qty(glass)
            unit_price = _to_decimal(getattr(glass, "unit_price", None), "0")
            total_price = _line_total(qty=qty, unit_price=unit_price)
            price_currency = str(getattr(glass, "price_currency", None) or "TRY")
            fx_rate_to_try = _to_decimal(getattr(glass, "fx_rate_to_try", None), "1")
            systems_total += total_price
            rows.append(
                {
                    "type": "system",
                    "item_type": "system_glass",
                    "item_id": _serialize_uuid(glass.id),
                    "cart_system_id": _serialize_uuid(system.id),
                    "system_variant_id": _serialize_uuid(system.system_variant_id),
                    "system_id": _serialize_uuid(system_id),
                    "glass_type_id": _serialize_uuid(glass.glass_type_id),
                    "item_name": getattr(getattr(glass, "glass_type", None), "cam_isim", None),
                    "qty": _serialize_decimal(qty),
                    "qty_uom": qty_uom,
                    "unit_price": _serialize_decimal(unit_price),
                    "total_price": _serialize_decimal(total_price),
                    "price_currency": price_currency,
                    "fx_rate_to_try": _serialize_decimal(fx_rate_to_try),
                    **_pricing_metadata(
                        qty_uom=qty_uom,
                        unit_price_try=unit_price,
                        total_price=total_price,
                        price_currency=price_currency,
                        fx_rate_to_try=fx_rate_to_try,
                        formula="qty * unit_price_try",
                    ),
                }
            )

        for material in sorted(system.materials, key=_sort_key):
            if not bool(getattr(material, "is_cart_active", True)):
                continue
            qty = _to_decimal(getattr(material, "count", None), "0")
            unit_price = _to_decimal(getattr(material, "unit_price", None), "0")
            total_price = _line_total(qty=qty, unit_price=unit_price)
            price_currency = str(getattr(material, "price_currency", None) or "TRY")
            fx_rate_to_try = _to_decimal(getattr(material, "fx_rate_to_try", None), "1")
            systems_total += total_price
            rows.append(
                {
                    "type": "system",
                    "item_type": "system_material",
                    "item_id": _serialize_uuid(material.id),
                    "cart_system_id": _serialize_uuid(system.id),
                    "system_variant_id": _serialize_uuid(system.system_variant_id),
                    "system_id": _serialize_uuid(system_id),
                    "material_id": _serialize_uuid(material.material_id),
                    "variant_key": getattr(material, "variant_key", None),
                    "item_name": getattr(getattr(material, "material", None), "diger_malzeme_isim", None),
                    "qty": _serialize_decimal(qty),
                    "qty_uom": "adet",
                    "unit_price": _serialize_decimal(unit_price),
                    "total_price": _serialize_decimal(total_price),
                    "price_currency": price_currency,
                    "fx_rate_to_try": _serialize_decimal(fx_rate_to_try),
                    **_pricing_metadata(
                        qty_uom="adet",
                        unit_price_try=unit_price,
                        total_price=total_price,
                        price_currency=price_currency,
                        fx_rate_to_try=fx_rate_to_try,
                        formula="qty * unit_price_try",
                    ),
                }
            )

        for remote in sorted(system.remotes, key=_sort_key):
            if not bool(getattr(remote, "is_cart_active", True)):
                continue
            qty = _to_decimal(getattr(remote, "count", None), "0")
            unit_price = _to_decimal(getattr(remote, "unit_price", None), "0")
            total_price = _line_total(qty=qty, unit_price=unit_price)
            price_currency = str(getattr(remote, "price_currency", None) or "TRY")
            fx_rate_to_try = _to_decimal(getattr(remote, "fx_rate_to_try", None), "1")
            systems_total += total_price
            rows.append(
                {
                    "type": "system",
                    "item_type": "system_remote",
                    "item_id": _serialize_uuid(remote.id),
                    "cart_system_id": _serialize_uuid(system.id),
                    "system_variant_id": _serialize_uuid(system.system_variant_id),
                    "system_id": _serialize_uuid(system_id),
                    "remote_id": _serialize_uuid(remote.remote_id),
                    "item_name": getattr(getattr(remote, "remote", None), "kumanda_isim", None),
                    "qty": _serialize_decimal(qty),
                    "qty_uom": "adet",
                    "unit_price": _serialize_decimal(unit_price),
                    "total_price": _serialize_decimal(total_price),
                    "price_currency": price_currency,
                    "fx_rate_to_try": _serialize_decimal(fx_rate_to_try),
                    **_pricing_metadata(
                        qty_uom="adet",
                        unit_price_try=unit_price,
                        total_price=total_price,
                        price_currency=price_currency,
                        fx_rate_to_try=fx_rate_to_try,
                        formula="qty * unit_price_try",
                    ),
                }
            )

    for product in sorted(cart.products, key=_sort_key):
        if not bool(getattr(product, "is_active", True)):
            continue
        metadata = getattr(product, "component_metadata", None)
        qty, qty_uom, line_total_formula = project_product_crud.resolve_project_product_pricing_basis(
            product=getattr(product, "product", None),
            quantity=getattr(product, "quantity", None),
            metadata=metadata,
        )
        unit_price = _to_decimal(getattr(product, "unit_price", None), "0")
        total_price = _line_total(qty=qty, unit_price=unit_price)
        price_currency = str(getattr(product, "price_currency", None) or "TRY")
        fx_rate_to_try = _to_decimal(getattr(product, "fx_rate_to_try", None), "1")
        item_name = getattr(product, "product_name_snapshot", None) or getattr(getattr(product, "product", None), "name", None)
        variant_label = getattr(product, "variant_label_snapshot", None) or getattr(
            getattr(product, "product_variant", None),
            "label",
            None,
        )
        fallback_qty_uom = getattr(product, "unit_snapshot", None) or getattr(getattr(product, "product", None), "unit", "adet")
        pricing_type = getattr(product, "pricing_type_snapshot", None) or getattr(
            getattr(product, "product", None),
            "pricing_type",
            "adetli",
        )
        product_photo_url = getattr(product, "product_photo_url_snapshot", None) or getattr(
            getattr(product, "product", None),
            "photo_url",
            None,
        )
        source_type = str(getattr(getattr(product, "product", None), "source_type", "") or "")
        source_item_type_map = {
            "profile": "extra_profile",
            "glass_type": "extra_glass",
            "other_material": "extra_material",
            "remote": "extra_remote",
        }
        source_item_type = source_item_type_map.get(source_type)
        row_type = "product"
        item_type = "product"
        if source_item_type is not None:
            row_type = "extra"
            item_type = source_item_type
            extras_total += total_price
        else:
            products_total += total_price
        rows.append(
            {
                "type": row_type,
                "item_type": item_type,
                "item_id": _serialize_uuid(product.id),
                "cart_product_id": _serialize_uuid(product.id),
                "product_id": _serialize_uuid(product.product_id),
                "product_variant_id": _serialize_uuid(product.product_variant_id),
                "item_name": item_name,
                "product_name_snapshot": item_name,
                "variant_label": variant_label,
                "variant_label_snapshot": variant_label,
                "qty": _serialize_decimal(qty),
                "quantity": _serialize_decimal(_to_decimal(getattr(product, "quantity", None), "0")),
                "qty_uom": qty_uom or fallback_qty_uom,
                "pricing_uom": qty_uom or fallback_qty_uom,
                "unit_price": _serialize_decimal(unit_price),
                "total_price": _serialize_decimal(total_price),
                "price_currency": price_currency,
                "source_currency": price_currency,
                "source_unit_price": _serialize_decimal(
                    _source_unit_price(
                        unit_price_try=unit_price,
                        fx_rate_to_try=fx_rate_to_try,
                        price_currency=price_currency,
                    )
                ),
                "unit_price_try": _serialize_decimal(unit_price),
                "line_total_try": _serialize_decimal(total_price),
                "fx_rate_to_try": _serialize_decimal(fx_rate_to_try),
                "pricing_type": pricing_type,
                "pricing_type_snapshot": pricing_type,
                "product_type": getattr(getattr(product, "product", None), "product_type", None),
                "source_type": getattr(getattr(product, "product", None), "source_type", None),
                "source_id": _serialize_uuid(getattr(getattr(product, "product", None), "source_id", None)),
                "metadata": metadata,
                "migrated_from_type": getattr(product, "migrated_from_type", None),
                "migrated_from_id": _serialize_uuid(getattr(product, "migrated_from_id", None)),
                "product_photo_url": product_photo_url,
                "product_photo_url_snapshot": product_photo_url,
                "unit_snapshot": fallback_qty_uom,
                "inventory_item_id_snapshot": _serialize_uuid(getattr(product, "inventory_item_id_snapshot", None)),
                "inventory_item_type_snapshot": getattr(product, "inventory_item_type_snapshot", None),
                "inventory_variant_key_snapshot": getattr(product, "inventory_variant_key_snapshot", None),
                "qty_base_snapshot": (
                    _serialize_decimal(_to_decimal(getattr(product, "qty_base_snapshot", None), "0"))
                    if getattr(product, "qty_base_snapshot", None) is not None
                    else None
                ),
                "line_total_formula": line_total_formula,
                "note": getattr(product, "note", None),
            }
        )

    subtotal = _money(systems_total + products_total + extras_total)
    tax_amount = _money(subtotal * PRICING_TAX_RATE)
    grand_total = _money(subtotal + tax_amount)
    totals = {
        "systems_total": _serialize_decimal(_money(systems_total)),
        "products_total": _serialize_decimal(_money(products_total)),
        "extras_total": _serialize_decimal(_money(extras_total)),
        "subtotal": _serialize_decimal(subtotal),
        "tax_rate": _serialize_decimal(PRICING_TAX_RATE),
        "tax_amount": _serialize_decimal(tax_amount),
        "grand_total": _serialize_decimal(grand_total),
        "toplam": _serialize_decimal(subtotal),
        "kdv": _serialize_decimal(tax_amount),
        "genelToplam": _serialize_decimal(grand_total),
    }
    return PricingSnapshotIn(
        mode=mode,
        rows=rows,
        totals=totals,
    )


def create_pricing_snapshot(
    db: Session,
    *,
    cart_id: UUID,
    actor_id: UUID,
    payload: PricingSnapshotIn,
    commit: bool = True,
) -> OrderPricingSnapshot:
    row = OrderPricingSnapshot(
        cart_id=cart_id,
        mode=payload.mode,
        rows=payload.rows,
        totals=payload.totals,
        created_by=actor_id,
    )
    db.add(row)
    db.flush()
    if commit:
        db.commit()
        db.refresh(row)
    return row


def create_generated_pricing_snapshot(
    db: Session,
    *,
    cart_id: UUID,
    actor_id: UUID,
    mode: Literal["press", "painted", "default"] = "default",
    commit: bool = False,
) -> OrderPricingSnapshot:
    payload = build_generated_pricing_snapshot_payload(
        db,
        cart_id=cart_id,
        mode=mode,
    )
    return create_pricing_snapshot(
        db,
        cart_id=cart_id,
        actor_id=actor_id,
        payload=payload,
        commit=commit,
    )


def get_latest_pricing_snapshot(
    db: Session,
    *,
    cart_id: UUID,
    mode: Optional[Literal["press", "painted", "default"]] = None,
) -> Optional[OrderPricingSnapshot]:
    q = db.query(OrderPricingSnapshot).filter(OrderPricingSnapshot.cart_id == cart_id)
    if mode is not None:
        q = q.filter(OrderPricingSnapshot.mode == mode)
    return q.order_by(OrderPricingSnapshot.created_at.desc(), OrderPricingSnapshot.id.desc()).first()


def get_pricing_snapshot_history_page(
    db: Session,
    *,
    cart_id: UUID,
    mode: Optional[Literal["press", "painted", "default"]] = None,
    page: int = 1,
    limit: int = 50,
) -> Tuple[list[OrderPricingSnapshot], int]:
    q = db.query(OrderPricingSnapshot).filter(OrderPricingSnapshot.cart_id == cart_id)
    if mode is not None:
        q = q.filter(OrderPricingSnapshot.mode == mode)

    total = q.count()
    items = (
        q.order_by(OrderPricingSnapshot.created_at.desc(), OrderPricingSnapshot.id.desc())
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )
    return items, total
