from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.crud import order as order_crud
from app.crud import cart_product as project_product_crud
from app.services.cart_component_products import get_component_project_product_for_extra_item
from app.models.order import Order
from app.models.order_discount import OrderDiscount
from app.models.cart import (
    CartSystem,
    CartSystemGlass,
    CartSystemMaterial,
    CartSystemProfile,
    CartSystemRemote,
)
from app.models.cart_product import CartProduct
from app.schemas.order_discount import OrderDiscountCreate


TWO_PLACES = Decimal("0.01")
FOUR_PLACES = Decimal("0.0001")
LINE_ITEM_TYPE_ALIASES = {
    "system_profile": "system_profile",
    "project_system_profile": "system_profile",
    "system_glass": "system_glass",
    "project_system_glass": "system_glass",
    "system_material": "system_material",
    "project_system_material": "system_material",
    "system_remote": "system_remote",
    "project_system_remote": "system_remote",
    "extra_profile": "extra_profile",
    "project_extra_profile": "extra_profile",
    "extra_glass": "extra_glass",
    "project_extra_glass": "extra_glass",
    "extra_material": "extra_material",
    "project_extra_material": "extra_material",
    "extra_remote": "extra_remote",
    "project_extra_remote": "extra_remote",
}


def _to_decimal(value: object, default: str = "0") -> Decimal:
    if value is None:
        return Decimal(default)
    try:
        return Decimal(str(value))
    except Exception:
        return Decimal(default)


def _money(value: Decimal) -> Decimal:
    return value.quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def _rate(value: Decimal) -> Decimal:
    return value.quantize(FOUR_PLACES, rounding=ROUND_HALF_UP)


def _to_uuid(value: Any, *, field_name: str) -> UUID:
    try:
        return UUID(str(value))
    except Exception:
        raise ValueError(f"Invalid UUID for {field_name}")


def _normalize_line_item_type(value: Any) -> str:
    raw = str(value or "").strip().lower()
    normalized = LINE_ITEM_TYPE_ALIASES.get(raw)
    if normalized is None:
        allowed = ", ".join(sorted(set(LINE_ITEM_TYPE_ALIASES.values())))
        raise ValueError(f"Invalid line_item_type. Allowed values: {allowed}")
    return normalized


def _resolve_glass_area_m2(row: Any) -> Decimal:
    area = _to_decimal(getattr(row, "area_m2", None), "0")
    if area > 0:
        return area
    width_mm = _to_decimal(getattr(row, "width_mm", None), "0")
    height_mm = _to_decimal(getattr(row, "height_mm", None), "0")
    if width_mm <= 0 or height_mm <= 0:
        return Decimal("0")
    return (width_mm * height_mm) / Decimal("1000000")


def _load_migrated_extra_project_product(
    db: Session,
    *,
    order: Order,
    line_item_type: str,
    line_item_id: UUID,
) -> CartProduct | None:
    return (
        db.query(CartProduct)
        .filter(
            CartProduct.cart_id == order.cart_id,
            CartProduct.id == line_item_id,
            CartProduct.migrated_from_type == line_item_type,
        )
        .first()
    )


def _load_line_item_row(
    db: Session,
    *,
    order: Order,
    line_item_type: str,
    line_item_id: UUID,
) -> Any | None:
    if line_item_type == "system_profile":
        return (
            db.query(CartSystemProfile)
            .join(CartSystem, CartSystemProfile.cart_system_id == CartSystem.id)
            .filter(
                CartSystem.cart_id == order.cart_id,
                CartSystemProfile.id == line_item_id,
            )
            .first()
        )
    if line_item_type == "system_glass":
        return (
            db.query(CartSystemGlass)
            .join(CartSystem, CartSystemGlass.cart_system_id == CartSystem.id)
            .filter(
                CartSystem.cart_id == order.cart_id,
                CartSystemGlass.id == line_item_id,
            )
            .first()
        )
    if line_item_type == "system_material":
        return (
            db.query(CartSystemMaterial)
            .join(CartSystem, CartSystemMaterial.cart_system_id == CartSystem.id)
            .filter(
                CartSystem.cart_id == order.cart_id,
                CartSystemMaterial.id == line_item_id,
            )
            .first()
        )
    if line_item_type == "system_remote":
        return (
            db.query(CartSystemRemote)
            .join(CartSystem, CartSystemRemote.cart_system_id == CartSystem.id)
            .filter(
                CartSystem.cart_id == order.cart_id,
                CartSystemRemote.id == line_item_id,
            )
            .first()
        )
    if line_item_type == "extra_profile":
        return get_component_project_product_for_extra_item(
            db,
            cart_id=order.cart_id,
            item_type=line_item_type,
            item_id=line_item_id,
        )
    if line_item_type == "extra_glass":
        return get_component_project_product_for_extra_item(
            db,
            cart_id=order.cart_id,
            item_type=line_item_type,
            item_id=line_item_id,
        )
    if line_item_type == "extra_material":
        return get_component_project_product_for_extra_item(
            db,
            cart_id=order.cart_id,
            item_type=line_item_type,
            item_id=line_item_id,
        )
    if line_item_type == "extra_remote":
        return get_component_project_product_for_extra_item(
            db,
            cart_id=order.cart_id,
            item_type=line_item_type,
            item_id=line_item_id,
        )
    return None


def _resolve_line_units(row: Any, *, line_item_type: str) -> int:
    if isinstance(row, CartProduct):
        metadata = getattr(row, "component_metadata", None) or {}
        if line_item_type == "extra_profile":
            return max(0, int(_to_decimal(metadata.get("cut_count"), "0")))
        if line_item_type in {"extra_glass", "extra_material", "extra_remote"}:
            fallback = getattr(row, "quantity", 0)
            return max(0, int(_to_decimal(metadata.get("count", fallback), "0")))
        return max(0, int(_to_decimal(getattr(row, "quantity", 0), "0")))
    if line_item_type in {"system_profile", "extra_profile"}:
        return max(0, int(_to_decimal(getattr(row, "cut_count", 0), "0")))
    return max(0, int(_to_decimal(getattr(row, "count", 0), "0")))


def _calculate_line_subtotal(row: Any, *, line_item_type: str) -> Decimal:
    unit_price = _money(_to_decimal(getattr(row, "unit_price", None), "0"))
    if unit_price <= 0:
        return Decimal("0.00")

    if isinstance(row, CartProduct):
        qty, _pricing_uom, _formula = project_product_crud.resolve_project_product_pricing_basis(
            product=getattr(row, "product", None),
            quantity=getattr(row, "quantity", None),
            metadata=getattr(row, "component_metadata", None),
        )
        return _money(unit_price * qty)

    if line_item_type in {"system_profile", "extra_profile"}:
        units = _resolve_line_units(row, line_item_type=line_item_type)
        return _money(unit_price * Decimal(units))
    if line_item_type in {"system_glass", "extra_glass"}:
        units = _resolve_line_units(row, line_item_type=line_item_type)
        area = _resolve_glass_area_m2(row)
        return _money(unit_price * Decimal(units) * area)

    units = _resolve_line_units(row, line_item_type=line_item_type)
    return _money(unit_price * Decimal(units))


def _compute_discount_amount(
    *,
    discount_type: str,
    discount_value: Decimal,
    base_amount: Decimal,
) -> Decimal:
    base = max(Decimal("0"), _money(base_amount))
    if discount_type == "percent":
        percent = min(Decimal("100"), max(Decimal("0"), discount_value))
        return _money(base * percent / Decimal("100"))
    return _money(min(base, max(Decimal("0"), discount_value)))


def _build_deterministic_distribution(
    *,
    discount_amount: Decimal,
    units: int,
) -> dict[str, Any] | None:
    if units <= 0:
        return None
    cents = int((discount_amount * Decimal("100")).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    base_cents = cents // units
    remainder_units = cents % units
    higher_cents = base_cents + 1 if remainder_units > 0 else base_cents
    return {
        "units": units,
        "base_unit_discount": str(_money(Decimal(base_cents) / Decimal("100"))),
        "higher_unit_discount": str(_money(Decimal(higher_cents) / Decimal("100"))),
        "higher_unit_count": remainder_units,
        "lower_unit_count": units - remainder_units,
    }


def _resolve_line_target_and_amount(
    db: Session,
    *,
    order: Order,
    line_item_type_raw: Any,
    line_item_id_raw: Any,
) -> tuple[str, UUID, Decimal, Any]:
    line_item_type = _normalize_line_item_type(line_item_type_raw)
    line_item_id = _to_uuid(line_item_id_raw, field_name="line_item_id")
    row = _load_line_item_row(
        db,
        order=order,
        line_item_type=line_item_type,
        line_item_id=line_item_id,
    )
    if row is None:
        raise ValueError("line_item_id does not belong to order cart")
    line_subtotal = _calculate_line_subtotal(row, line_item_type=line_item_type)
    return line_item_type, line_item_id, line_subtotal, row


def get_order_discount_by_id(
    db: Session,
    *,
    order_id: UUID,
    discount_id: UUID,
) -> OrderDiscount | None:
    return (
        db.query(OrderDiscount)
        .filter(
            OrderDiscount.id == discount_id,
            OrderDiscount.order_id == order_id,
        )
        .first()
    )


def get_order_discounts(db: Session, *, order_id: UUID) -> list[OrderDiscount]:
    return (
        db.query(OrderDiscount)
        .filter(OrderDiscount.order_id == order_id)
        .order_by(OrderDiscount.created_at.desc(), OrderDiscount.id.desc())
        .all()
    )


def _sync_line_discount_amounts(
    db: Session,
    *,
    order: Order,
    discounts: list[OrderDiscount],
) -> tuple[Decimal, int]:
    line_total = Decimal("0")
    line_count = 0
    for row in discounts:
        if row.scope != "line":
            continue
        if row.line_item_type is None or row.line_item_id is None:
            row.discount_amount = Decimal("0")
            db.add(row)
            continue

        try:
            line_item_type, line_item_id, line_subtotal, _ = _resolve_line_target_and_amount(
                db,
                order=order,
                line_item_type_raw=row.line_item_type,
                line_item_id_raw=row.line_item_id,
            )
        except ValueError:
            row.discount_amount = Decimal("0")
            db.add(row)
            continue

        amount = _compute_discount_amount(
            discount_type=str(row.discount_type),
            discount_value=_to_decimal(row.discount_value, "0"),
            base_amount=line_subtotal,
        )
        row.line_item_type = line_item_type
        row.line_item_id = line_item_id
        row.discount_amount = amount
        db.add(row)
        line_total += amount
        line_count += 1

    return _money(line_total), line_count


def recalculate_order_totals(
    db: Session,
    *,
    order: Order,
    performed_by: UUID,
) -> Order:
    discounts = get_order_discounts(db, order_id=order.id)

    subtotal = _money(_to_decimal(order.subtotal, "0"))
    tax_rate = _rate(_to_decimal(order.tax_rate, "0.20"))

    percent_total = Decimal("0")
    amount_total = Decimal("0")
    for row in discounts:
        if row.scope != "order":
            continue
        if row.discount_type == "percent":
            percent_total += _to_decimal(row.discount_value, "0")
        else:
            amount_total += _to_decimal(row.discount_value, "0")

    percent_total = min(Decimal("100"), max(Decimal("0"), percent_total))
    discount_percent_amount = _money(subtotal * percent_total / Decimal("100"))
    order_scope_discount_total = min(subtotal, max(Decimal("0"), discount_percent_amount + amount_total))

    line_scope_discount_total, line_discount_count = _sync_line_discount_amounts(
        db,
        order=order,
        discounts=discounts,
    )

    combined_discount_total = order_scope_discount_total + line_scope_discount_total
    discount_total = min(subtotal, max(Decimal("0"), combined_discount_total))
    taxable = max(Decimal("0"), subtotal - discount_total)
    tax_amount = _money(taxable * tax_rate)
    grand_total = _money(taxable + tax_amount)

    order.discount_total = _money(discount_total)
    order.tax_amount = tax_amount
    order.grand_total = grand_total
    db.add(order)
    db.flush()

    order_crud.add_order_history(
        db,
        order_id=order.id,
        action="order_totals_recalculated",
        old_value=None,
        new_value=str(order.grand_total),
        details={
            "discount_count": len(discounts),
            "line_discount_count": line_discount_count,
            "percent_total": str(percent_total),
            "order_scope_discount_total": str(_money(order_scope_discount_total)),
            "line_scope_discount_total": str(_money(line_scope_discount_total)),
            "discount_total": str(order.discount_total),
            "tax_amount": str(order.tax_amount),
            "grand_total": str(order.grand_total),
        },
        performed_by=performed_by,
    )
    return order


def add_order_discount(
    db: Session,
    *,
    order: Order,
    data: OrderDiscountCreate,
    applied_by: UUID,
) -> OrderDiscount:
    if order.status == "cancelled":
        raise ValueError("Cancelled order is read-only")

    scope = (data.scope or "").strip().lower()
    discount_type = (data.discount_type or "").strip().lower()
    if scope not in {"order", "line"}:
        raise ValueError("Invalid scope")
    if discount_type not in {"percent", "amount"}:
        raise ValueError("Invalid discount_type")

    discount_value = _to_decimal(data.discount_value, "0")
    if discount_value < 0:
        raise ValueError("discount_value must be >= 0")
    if discount_type == "percent" and discount_value > 100:
        raise ValueError("percent discount must be between 0 and 100")

    subtotal = _money(_to_decimal(order.subtotal, "0"))
    line_item_type: str | None = None
    line_item_id: UUID | None = None
    line_subtotal = subtotal
    line_distribution: dict[str, Any] | None = None

    if scope == "line":
        if data.line_item_type is None or data.line_item_id is None:
            raise ValueError("line_item_type and line_item_id are required for scope=line")
        line_item_type, line_item_id, line_subtotal, line_row = _resolve_line_target_and_amount(
            db,
            order=order,
            line_item_type_raw=data.line_item_type,
            line_item_id_raw=data.line_item_id,
        )
        amount_preview = _compute_discount_amount(
            discount_type=discount_type,
            discount_value=discount_value,
            base_amount=line_subtotal,
        )
        line_distribution = _build_deterministic_distribution(
            discount_amount=amount_preview,
            units=_resolve_line_units(line_row, line_item_type=line_item_type),
        )

    discount_amount = _compute_discount_amount(
        discount_type=discount_type,
        discount_value=discount_value,
        base_amount=line_subtotal,
    )

    row = OrderDiscount(
        order_id=order.id,
        scope=scope,
        line_item_type=line_item_type,
        line_item_id=line_item_id,
        discount_type=discount_type,
        discount_value=discount_value,
        discount_amount=_money(discount_amount),
        reason=(data.reason.strip() if isinstance(data.reason, str) and data.reason.strip() else None),
        applied_by=applied_by,
    )
    db.add(row)
    db.flush()

    order_crud.add_order_history(
        db,
        order_id=order.id,
        action="discount_added",
        old_value=None,
        new_value=str(row.discount_amount),
        details={
            "discount_id": str(row.id),
            "scope": row.scope,
            "line_item_type": row.line_item_type,
            "line_item_id": (str(row.line_item_id) if row.line_item_id else None),
            "line_subtotal": (str(_money(line_subtotal)) if scope == "line" else None),
            "line_distribution": line_distribution,
            "discount_type": row.discount_type,
            "discount_value": str(row.discount_value),
            "discount_amount": str(row.discount_amount),
            "reason": row.reason,
        },
        performed_by=applied_by,
    )

    recalculate_order_totals(db, order=order, performed_by=applied_by)
    return row


def remove_order_discount(
    db: Session,
    *,
    order: Order,
    discount_id: UUID,
    performed_by: UUID,
) -> None:
    if order.status == "cancelled":
        raise ValueError("Cancelled order is read-only")

    row = get_order_discount_by_id(db, order_id=order.id, discount_id=discount_id)
    if row is None:
        raise ValueError("Order discount not found")

    order_crud.add_order_history(
        db,
        order_id=order.id,
        action="discount_removed",
        old_value=str(row.discount_amount),
        new_value=None,
        details={
            "discount_id": str(row.id),
            "scope": row.scope,
            "line_item_type": row.line_item_type,
            "line_item_id": (str(row.line_item_id) if row.line_item_id else None),
            "discount_type": row.discount_type,
            "discount_value": str(row.discount_value),
            "discount_amount": str(row.discount_amount),
        },
        performed_by=performed_by,
    )

    db.delete(row)
    db.flush()
    recalculate_order_totals(db, order=order, performed_by=performed_by)
