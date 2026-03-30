from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from sqlalchemy import and_, func
from sqlalchemy.orm import Session

from app.models.order import Order
from app.models.order_payment import OrderPayment
from app.models.cart_optimization import CartOptimization
from app.models.order_pricing_snapshot import OrderPricingSnapshot

TWO_PLACES = Decimal("0.01")
ITEM_TYPE_CANONICAL = {
    "profile": "profile",
    "system_profile": "profile",
    "extra_profile": "profile",
    "glass": "glass",
    "system_glass": "glass",
    "extra_glass": "glass",
    "other_material": "other_material",
    "system_material": "other_material",
    "extra_material": "other_material",
    "remote": "remote",
    "system_remote": "remote",
    "extra_remote": "remote",
    "product": "product",
}


def _to_decimal(value: object, default: str = "0") -> Decimal:
    if value is None:
        return Decimal(default)
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(default)


def _money(value: Decimal) -> Decimal:
    return value.quantize(TWO_PLACES)


def _normalize_item_type(value: object) -> str | None:
    raw = str(value or "").strip().lower()
    if not raw:
        return None
    return ITEM_TYPE_CANONICAL.get(raw)


def _canonicalize_snapshot_rows(rows: list[dict]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    valid_rows: list[dict[str, Any]] = []
    invalid_rows: list[dict[str, Any]] = []
    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            invalid_rows.append({"index": idx, "code": "ROW_NOT_OBJECT"})
            continue

        item_type = _normalize_item_type(row.get("item_type"))
        if item_type is None:
            invalid_rows.append({"index": idx, "code": "INVALID_ITEM_TYPE", "item_type": row.get("item_type")})
            continue

        qty = _to_decimal(row.get("qty") or row.get("count") or row.get("quantity"), "0")
        unit_price = _to_decimal(row.get("unit_price"), "0")
        line_total = _to_decimal(row.get("total_price"), "0")

        if line_total <= 0 and qty > 0 and unit_price >= 0:
            line_total = qty * unit_price
        if line_total < 0:
            invalid_rows.append({"index": idx, "code": "NEGATIVE_LINE_TOTAL"})
            continue
        if line_total == 0 and qty <= 0:
            invalid_rows.append({"index": idx, "code": "MISSING_QTY_AND_TOTAL"})
            continue

        valid_rows.append(
            {
                "index": idx,
                "item_type": item_type,
                "qty": qty,
                "unit_price": unit_price,
                "line_total": line_total,
            }
        )
    return valid_rows, invalid_rows


def _sum_canonical_rows(rows: list[dict[str, Any]], item_type: str) -> Decimal:
    total = Decimal("0")
    for row in rows:
        if row.get("item_type") == item_type:
            total += _to_decimal(row.get("line_total"), "0")
    return total


def get_order_cost_analysis(db: Session, *, order: Order) -> dict:
    snapshot = None
    if order.pricing_snapshot_id is not None:
        snapshot = (
            db.query(OrderPricingSnapshot)
            .filter(OrderPricingSnapshot.id == order.pricing_snapshot_id)
            .first()
        )
    rows = snapshot.rows if snapshot is not None and isinstance(snapshot.rows, list) else []
    canonical_rows, invalid_rows = _canonicalize_snapshot_rows(rows)

    profiles_total = _sum_canonical_rows(canonical_rows, "profile")
    glasses_total = _sum_canonical_rows(canonical_rows, "glass")
    materials_total = _sum_canonical_rows(canonical_rows, "other_material")
    remotes_total = _sum_canonical_rows(canonical_rows, "remote")
    products_total = _sum_canonical_rows(canonical_rows, "product")
    material_total = profiles_total + glasses_total + materials_total + remotes_total + products_total

    waste_profile_kg = Decimal("0")
    waste_profile_cost = Decimal("0")
    waste_material_cost = Decimal("0")
    invalid_optimization_rows = 0
    optim_rows = (
        db.query(CartOptimization)
        .filter(CartOptimization.cart_id == order.cart_id)
        .all()
    )
    for opt in optim_rows:
        results = opt.results
        if not isinstance(results, dict):
            invalid_optimization_rows += 1
            continue

        profile_waste_kg = _to_decimal(results.get("profile_waste_kg"), "0")
        profile_waste_cost = _to_decimal(results.get("profile_waste_cost"), "0")
        material_waste_cost = _to_decimal(results.get("material_waste_cost"), "0")
        if profile_waste_kg < 0 or profile_waste_cost < 0 or material_waste_cost < 0:
            invalid_optimization_rows += 1
            continue

        waste_profile_kg += profile_waste_kg
        waste_profile_cost += profile_waste_cost
        waste_material_cost += material_waste_cost

    waste_total = waste_profile_cost + waste_material_cost
    total_cost = material_total + waste_total
    sale_price = _to_decimal(order.grand_total)
    profit = sale_price - total_cost
    if sale_price > 0:
        profit_margin = (profit / sale_price) * Decimal("100")
    else:
        profit_margin = Decimal("0")

    return {
        "material_cost": {
            "profiles": _money(profiles_total),
            "glasses": _money(glasses_total),
            "other_materials": _money(materials_total),
            "remotes": _money(remotes_total),
            "products": _money(products_total),
            "total": _money(material_total),
        },
        "waste_cost": {
            "profile_waste_kg": _money(waste_profile_kg),
            "profile_waste_cost": _money(waste_profile_cost),
            "material_waste_cost": _money(waste_material_cost),
            "total": _money(waste_total),
        },
        "total_cost": _money(total_cost),
        "sale_price": _money(sale_price),
        "profit": _money(profit),
        "profit_margin_percent": _money(profit_margin),
        "data_quality": {
            "source": "pricing_snapshot" if snapshot is not None else "none",
            "snapshot_row_count": len(rows),
            "valid_snapshot_row_count": len(canonical_rows),
            "invalid_snapshot_row_count": len(invalid_rows),
            "optimization_row_count": len(optim_rows),
            "invalid_optimization_row_count": invalid_optimization_rows,
        },
    }


def check_overdue_payments(db: Session, *, tenant_id: UUID | None = None) -> list[dict]:
    now_ts = datetime.now(timezone.utc)
    query = (
        db.query(OrderPayment)
        .join(Order, Order.id == OrderPayment.order_id)
        .filter(
            and_(
                OrderPayment.is_paid == False,  # noqa: E712
                OrderPayment.due_date.isnot(None),
                OrderPayment.due_date < now_ts,
            )
        )
    )
    if tenant_id is not None:
        query = query.filter(Order.tenant_id == tenant_id)
    rows = query.all()
    return [
        {
            "payment_id": str(row.id),
            "order_id": str(row.order_id),
            "amount": _to_decimal(row.amount),
            "due_date": row.due_date,
        }
        for row in rows
    ]


def calculate_revenue_summary(
    db: Session,
    *,
    tenant_id: UUID | None,
    date_from: datetime,
    date_to: datetime,
) -> dict:
    query = db.query(Order).filter(Order.created_at >= date_from, Order.created_at <= date_to)
    if tenant_id is not None:
        query = query.filter(Order.tenant_id == tenant_id)

    orders = query.all()
    total_orders = len(orders)
    total_revenue = sum((_to_decimal(row.grand_total) for row in orders), Decimal("0"))
    total_collected = sum((_to_decimal(row.total_paid) for row in orders), Decimal("0"))
    outstanding = sum((_to_decimal(row.remaining_balance) for row in orders), Decimal("0"))
    average_order_value = (total_revenue / total_orders) if total_orders > 0 else Decimal("0")

    return {
        "total_orders": total_orders,
        "total_revenue": total_revenue.quantize(Decimal("0.01")),
        "total_collected": total_collected.quantize(Decimal("0.01")),
        "outstanding": outstanding.quantize(Decimal("0.01")),
        "average_order_value": average_order_value.quantize(Decimal("0.01")),
    }
