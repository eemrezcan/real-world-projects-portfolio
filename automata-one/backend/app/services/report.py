from __future__ import annotations

import copy
import os
from collections import defaultdict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from statistics import median
from uuid import UUID

from sqlalchemy import and_, asc, case, desc, func
from sqlalchemy.orm import Session

from app.models.app_user import AppUser
from app.models.customer import Customer
from app.models.glass_type import GlassType
from app.models.inventory import InventoryAuditSnapshot, InventoryItem, InventoryMovement
from app.models.other_material import OtherMaterial
from app.models.order import Order
from app.models.order_delivery import OrderDelivery
from app.models.order_payment import OrderPayment
from app.models.order_production_stage import OrderProductionStage
from app.models.production_stage import ProductionStage
from app.models.profile import Profile
from app.models.product import Product
from app.models.cart import (
    Cart,
    CartSystem,
    CartSystemGlass,
    CartSystemMaterial,
    CartSystemProfile,
    CartSystemRemote,
)
from app.models.cart_optimization import CartOptimization
from app.models.order_pricing_snapshot import OrderPricingSnapshot
from app.models.cart_profile_deduction import CartProfileDeduction
from app.models.cart_product import CartProduct
from app.models.remote import Remote
from app.models.system import System, SystemVariant


ORDER_STATUSES = [
    "new",
    "confirmed",
    "in_production",
    "produced",
    "ready_for_delivery",
    "in_delivery",
    "delivered",
    "cancelled",
]
PRIORITIES = ["normal", "urgent", "critical"]
OPEN_STATUSES = {"new", "approved", "confirmed", "in_production", "produced", "ready_for_delivery", "in_delivery"}
DONE_STAGE_STATUSES = {"completed", "skipped"}
REPORT_CACHE_TTL_SECONDS = 120
_REPORT_CACHE: dict[str, tuple[datetime, dict]] = {}
TWO_PLACES = Decimal("0.01")
OUTBOUND_MOVEMENT_TYPES = {"OUT", "RESERVE"}
EXPECTED_STOCK_SOURCE_TYPES = {"system_optimization", "direct_product_sale"}
KNOWN_SNAPSHOT_ITEM_TYPES = {
    "profile": "system",
    "glass": "system",
    "other_material": "system",
    "remote": "system",
    "system_profile": "system",
    "system_glass": "system",
    "system_material": "system",
    "system_remote": "system",
    "extra_profile": "extra",
    "extra_glass": "extra",
    "extra_material": "extra",
    "extra_remote": "extra",
    "product": "product",
}


def _to_decimal(value: object, default: str = "0") -> Decimal:
    if value is None:
        return Decimal(default)
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(default)


def _money(value: object) -> Decimal:
    return _to_decimal(value).quantize(TWO_PLACES)


def _to_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _order_scope_query(db: Session, *, tenant_id: UUID | None = None):
    query = db.query(Order)
    if tenant_id is not None:
        query = query.filter(Order.tenant_id == tenant_id)
    return query


def _report_cache_key(name: str, **params: object) -> str:
    parts: list[str] = [name]
    for key in sorted(params.keys()):
        value = params[key]
        if isinstance(value, datetime):
            parts.append(f"{key}={_to_utc(value).isoformat() if _to_utc(value) else ''}")
        else:
            parts.append(f"{key}={value}")
    return "|".join(parts)


def _report_cache_enabled() -> bool:
    return not bool(os.getenv("DATABASE_URL_TEST"))


def _get_cached_report(cache_key: str) -> dict | None:
    if not _report_cache_enabled():
        return None
    now_ts = datetime.now(timezone.utc)
    cached = _REPORT_CACHE.get(cache_key)
    if cached is None:
        return None
    cached_at, payload = cached
    if (now_ts - cached_at).total_seconds() > REPORT_CACHE_TTL_SECONDS:
        _REPORT_CACHE.pop(cache_key, None)
        return None
    return copy.deepcopy(payload)


def _set_cached_report(cache_key: str, payload: dict) -> None:
    if not _report_cache_enabled():
        return None
    _REPORT_CACHE[cache_key] = (datetime.now(timezone.utc), copy.deepcopy(payload))


def _period_payload(date_from: datetime | None, date_to: datetime | None) -> dict[str, datetime | None]:
    return {
        "date_from": _to_utc(date_from),
        "date_to": _to_utc(date_to),
    }


def _apply_sales_date_filters(query, *, date_from: datetime | None, date_to: datetime | None):
    effective_ts = func.coalesce(Order.approval_date, Order.created_at)
    if date_from is not None:
        query = query.filter(effective_ts >= date_from)
    if date_to is not None:
        query = query.filter(effective_ts <= date_to)
    return query


def _sales_order_query(
    db: Session,
    *,
    tenant_id: UUID | None = None,
    dealer_id: UUID | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
):
    query = db.query(Order).filter(Order.status != "cancelled")
    if tenant_id is not None:
        query = query.filter(Order.tenant_id == tenant_id)
    elif dealer_id is not None:
        query = query.filter(Order.tenant_id == dealer_id)
    return _apply_sales_date_filters(query, date_from=date_from, date_to=date_to)


def _normalize_snapshot_item_type(value: object) -> str:
    return str(value or "").strip().lower()


def _snapshot_bucket(row: dict) -> str | None:
    bucket = str(row.get("type") or "").strip().lower()
    if bucket in {"system", "product", "extra"}:
        return bucket
    item_type = _normalize_snapshot_item_type(row.get("item_type"))
    return KNOWN_SNAPSHOT_ITEM_TYPES.get(item_type)


def _snapshot_row_total(row: dict) -> Decimal:
    total = _to_decimal(row.get("total_price"), "0")
    if total > 0:
        return total
    qty = _to_decimal(row.get("qty") or row.get("count") or row.get("quantity"), "0")
    unit_price = _to_decimal(row.get("unit_price"), "0")
    return qty * unit_price


def _snapshot_row_qty(row: dict) -> Decimal:
    return _to_decimal(row.get("qty") or row.get("count") or row.get("quantity"), "0")


def _load_pricing_snapshots_for_orders(
    db: Session,
    *,
    orders: list[Order],
) -> dict[UUID, OrderPricingSnapshot]:
    snapshot_ids = [row.pricing_snapshot_id for row in orders if row.pricing_snapshot_id is not None]
    if not snapshot_ids:
        return {}
    rows = db.query(OrderPricingSnapshot).filter(OrderPricingSnapshot.id.in_(snapshot_ids)).all()
    return {row.id: row for row in rows}


def _order_snapshot_rows(
    order: Order,
    *,
    snapshot_map: dict[UUID, OrderPricingSnapshot],
) -> list[dict]:
    snapshot_id = getattr(order, "pricing_snapshot_id", None)
    if snapshot_id is None:
        return []
    snapshot = snapshot_map.get(snapshot_id)
    if snapshot is None or not isinstance(snapshot.rows, list):
        return []
    return [row for row in snapshot.rows if isinstance(row, dict)]


def _build_snapshot_project_system_lookup(
    db: Session,
    *,
    rows: list[dict],
) -> dict[tuple[str, UUID], UUID]:
    lookup_keys: dict[str, set[UUID]] = defaultdict(set)
    supported_item_types = {
        "system_profile": CartSystemProfile,
        "system_glass": CartSystemGlass,
        "system_material": CartSystemMaterial,
        "system_remote": CartSystemRemote,
    }
    for row in rows:
        if _snapshot_bucket(row) != "system":
            continue
        if _as_uuid(row.get("cart_system_id")) is not None:
            continue
        item_type = _normalize_snapshot_item_type(row.get("item_type"))
        item_id = _as_uuid(row.get("item_id"))
        if item_type in supported_item_types and item_id is not None:
            lookup_keys[item_type].add(item_id)

    lookup: dict[tuple[str, UUID], UUID] = {}
    for item_type, model in supported_item_types.items():
        ids = lookup_keys.get(item_type) or set()
        if not ids:
            continue
        rows_data = (
            db.query(model.id, model.cart_system_id)
            .filter(model.id.in_(ids))
            .all()
        )
        for item_id, cart_system_id in rows_data:
            lookup[(item_type, item_id)] = cart_system_id
    return lookup


def _snapshot_project_system_id(
    row: dict,
    *,
    lookup: dict[tuple[str, UUID], UUID],
) -> UUID | None:
    direct = _as_uuid(row.get("cart_system_id"))
    if direct is not None:
        return direct
    item_type = _normalize_snapshot_item_type(row.get("item_type"))
    item_id = _as_uuid(row.get("item_id"))
    if item_id is None:
        return None
    return lookup.get((item_type, item_id))


def _as_uuid(value: object) -> UUID | None:
    if value in (None, ""):
        return None
    try:
        return UUID(str(value))
    except (TypeError, ValueError):
        return None


def _sales_mix_from_rows(rows: list[dict]) -> dict[str, object]:
    system_revenue = Decimal("0")
    product_revenue = Decimal("0")
    other_revenue = Decimal("0")
    has_systems = False
    has_products = False
    for row in rows:
        bucket = _snapshot_bucket(row)
        total = _snapshot_row_total(row)
        if bucket == "system":
            has_systems = True
            system_revenue += total
        elif bucket == "product":
            has_products = True
            product_revenue += total
        elif bucket == "extra":
            other_revenue += total
    return {
        "system_revenue": system_revenue,
        "product_revenue": product_revenue,
        "other_revenue": other_revenue,
        "has_systems": has_systems,
        "has_products": has_products,
    }


def _item_metadata_by_identity(
    db: Session,
    *,
    item_refs: set[tuple[str, UUID, str | None]],
) -> dict[tuple[str, UUID, str | None], dict[str, str]]:
    if not item_refs:
        return {}

    profile_ids = {item_id for item_type, item_id, _ in item_refs if item_type == "profile"}
    glass_ids = {item_id for item_type, item_id, _ in item_refs if item_type == "glass"}
    material_ids = {item_id for item_type, item_id, _ in item_refs if item_type == "other_material"}
    remote_ids = {item_id for item_type, item_id, _ in item_refs if item_type == "remote"}
    product_ids = {item_id for item_type, item_id, _ in item_refs if item_type == "product"}

    profile_map = {
        row.id: {"name": row.profil_isim, "unit": "KG"}
        for row in db.query(Profile).filter(Profile.id.in_(profile_ids) if profile_ids else False).all()
    }
    glass_map = {
        row.id: {"name": row.cam_isim, "unit": "M2"}
        for row in db.query(GlassType).filter(GlassType.id.in_(glass_ids) if glass_ids else False).all()
    }
    material_map = {
        row.id: {"name": row.diger_malzeme_isim, "unit": str(row.birim or "ADET")}
        for row in db.query(OtherMaterial).filter(OtherMaterial.id.in_(material_ids) if material_ids else False).all()
    }
    remote_map = {
        row.id: {"name": row.kumanda_isim, "unit": "ADET"}
        for row in db.query(Remote).filter(Remote.id.in_(remote_ids) if remote_ids else False).all()
    }
    product_map = {
        row.id: {"name": row.name, "unit": str(row.unit or "adet")}
        for row in db.query(Product).filter(Product.id.in_(product_ids) if product_ids else False).all()
    }

    out: dict[tuple[str, UUID, str | None], dict[str, str]] = {}
    for item_type, item_id, variant_key in item_refs:
        if item_type == "profile":
            meta = profile_map.get(item_id, {"name": str(item_id), "unit": "KG"})
        elif item_type == "glass":
            meta = glass_map.get(item_id, {"name": str(item_id), "unit": "M2"})
        elif item_type == "other_material":
            meta = material_map.get(item_id, {"name": str(item_id), "unit": "ADET"})
        elif item_type == "remote":
            meta = remote_map.get(item_id, {"name": str(item_id), "unit": "ADET"})
        else:
            meta = product_map.get(item_id, {"name": str(item_id), "unit": "adet"})

        name = meta["name"]
        if variant_key:
            name = f"{name} ({variant_key})"
        out[(item_type, item_id, variant_key)] = {
            "item_name": name,
            "unit": meta.get("unit") or "",
        }
    return out


def _dealer_name_map(db: Session, *, dealer_ids: set[UUID]) -> dict[UUID, str]:
    if not dealer_ids:
        return {}
    rows = (
        db.query(AppUser.id, AppUser.name)
        .filter(AppUser.id.in_(dealer_ids))
        .all()
    )
    return {dealer_id: (name or "") for dealer_id, name in rows}


def _inventory_item_metadata_map(
    db: Session,
    *,
    inventory_items: list[InventoryItem],
) -> dict[UUID, dict[str, str]]:
    if not inventory_items:
        return {}

    profile_ids = {row.item_id for row in inventory_items if str(row.item_type) == "profile"}
    glass_ids = {row.item_id for row in inventory_items if str(row.item_type) == "glass"}
    material_ids = {row.item_id for row in inventory_items if str(row.item_type) == "other_material"}
    remote_ids = {row.item_id for row in inventory_items if str(row.item_type) == "remote"}
    product_ids = {row.item_id for row in inventory_items if str(row.item_type) == "product"}

    profile_map = {
        row.id: {"name": row.profil_isim, "unit": "KG"}
        for row in db.query(Profile).filter(Profile.id.in_(profile_ids) if profile_ids else False).all()
    }
    glass_map = {
        row.id: {"name": row.cam_isim, "unit": "M2"}
        for row in db.query(GlassType).filter(GlassType.id.in_(glass_ids) if glass_ids else False).all()
    }
    material_map = {
        row.id: {"name": row.diger_malzeme_isim, "unit": str(row.birim or "ADET")}
        for row in db.query(OtherMaterial).filter(OtherMaterial.id.in_(material_ids) if material_ids else False).all()
    }
    remote_map = {
        row.id: {"name": row.kumanda_isim, "unit": "ADET"}
        for row in db.query(Remote).filter(Remote.id.in_(remote_ids) if remote_ids else False).all()
    }
    product_map = {
        row.id: {"name": row.name, "unit": str(row.unit or "adet")}
        for row in db.query(Product).filter(Product.id.in_(product_ids) if product_ids else False).all()
    }

    out: dict[UUID, dict[str, str]] = {}
    for item in inventory_items:
        item_type = str(item.item_type)
        lookup: dict[UUID, dict[str, str]]
        if item_type == "profile":
            lookup = profile_map
        elif item_type == "glass":
            lookup = glass_map
        elif item_type == "other_material":
            lookup = material_map
        elif item_type == "remote":
            lookup = remote_map
        else:
            lookup = product_map
        meta = lookup.get(item.item_id, {"name": str(item.item_id), "unit": str(item.base_uom or "")})
        base_name = meta["name"]
        variant_key = getattr(item, "variant_key", None)
        if variant_key:
            base_name = f"{base_name} ({variant_key})"
        out[item.id] = {
            "item_name": base_name,
            "unit": meta.get("unit") or str(item.base_uom or ""),
        }
    return out


def _order_progress_map(db: Session, *, order_ids: list[UUID]) -> dict[UUID, float]:
    if not order_ids:
        return {}
    out: dict[UUID, float] = {}
    cache_rows = (
        db.query(Order.id.label("order_id"), Order.production_progress.label("progress"))
        .filter(Order.id.in_(order_ids))
        .all()
    )
    for row in cache_rows:
        if row.progress is None:
            continue
        out[row.order_id] = round(float(row.progress), 2)

    unresolved = [order_id for order_id in order_ids if order_id not in out]
    if not unresolved:
        return out

    done_count_expr = func.sum(case((OrderProductionStage.status.in_(tuple(DONE_STAGE_STATUSES)), 1), else_=0))
    total_expr = func.count(OrderProductionStage.id)
    rows = (
        db.query(
            OrderProductionStage.order_id.label("order_id"),
            (done_count_expr * 100.0 / func.nullif(total_expr, 0)).label("progress"),
        )
        .filter(OrderProductionStage.order_id.in_(unresolved))
        .group_by(OrderProductionStage.order_id)
        .all()
    )
    for row in rows:
        if row.progress is None:
            continue
        out[row.order_id] = round(float(row.progress), 2)
    return out


def _today_range_utc() -> tuple[datetime, datetime]:
    now_ts = datetime.now(timezone.utc)
    start = now_ts.replace(hour=0, minute=0, second=0, microsecond=0)
    end = start.replace(hour=23, minute=59, second=59, microsecond=999999)
    return start, end


def get_order_dashboard(db: Session, *, tenant_id: UUID | None = None) -> dict:
    now_ts = datetime.now(timezone.utc)
    start_today, end_today = _today_range_utc()
    base_query = _order_scope_query(db, tenant_id=tenant_id)

    summary_row = base_query.with_entities(
        func.count(Order.id).label("total_orders"),
        func.coalesce(
            func.sum(case((Order.status.in_(tuple(OPEN_STATUSES)), 1), else_=0)),
            0,
        ).label("open_orders"),
        func.coalesce(func.sum(case((Order.status == "in_production", 1), else_=0)), 0).label("in_production"),
        func.coalesce(
            func.sum(case((Order.status == "ready_for_delivery", 1), else_=0)),
            0,
        ).label("ready_for_delivery"),
        func.coalesce(func.sum(case((Order.status == "cancelled", 1), else_=0)), 0).label("cancelled_orders"),
        func.coalesce(
            func.sum(
                case(
                    (
                        and_(
                            Order.due_date.isnot(None),
                            Order.due_date < now_ts,
                            Order.status.in_(tuple(OPEN_STATUSES)),
                        ),
                        1,
                    ),
                    else_=0,
                )
            ),
            0,
        ).label("overdue_orders"),
    ).one()

    delivery_query = (
        db.query(OrderDelivery)
        .join(Order, Order.id == OrderDelivery.order_id)
        .filter(
            and_(
                OrderDelivery.planned_delivery_date.isnot(None),
                OrderDelivery.planned_delivery_date >= start_today,
                OrderDelivery.planned_delivery_date <= end_today,
            )
        )
    )
    if tenant_id is not None:
        delivery_query = delivery_query.filter(Order.tenant_id == tenant_id)
    today_deliveries = delivery_query.count()

    finance_row = base_query.with_entities(
        func.coalesce(func.sum(Order.grand_total), 0).label("total_revenue"),
        func.coalesce(func.sum(Order.total_paid), 0).label("total_collected"),
        func.coalesce(func.sum(Order.remaining_balance), 0).label("outstanding"),
    ).one()
    total_revenue = _to_decimal(finance_row.total_revenue, "0")
    total_collected = _to_decimal(finance_row.total_collected, "0")
    outstanding = _to_decimal(finance_row.outstanding, "0")

    overdue_payment_query = (
        db.query(func.coalesce(func.sum(OrderPayment.amount), 0))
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
        overdue_payment_query = overdue_payment_query.filter(Order.tenant_id == tenant_id)
    overdue_payments = _to_decimal(overdue_payment_query.scalar(), "0")

    priority_breakdown = {priority: 0 for priority in PRIORITIES}
    for value, count in (
        base_query.with_entities(Order.priority, func.count(Order.id))
        .group_by(Order.priority)
        .all()
    ):
        key = str(value)
        priority_breakdown[key] = int(count or 0)

    status_breakdown = {status: 0 for status in ORDER_STATUSES}
    for value, count in (
        base_query.with_entities(Order.status, func.count(Order.id))
        .group_by(Order.status)
        .all()
    ):
        key = str(value)
        status_breakdown[key] = int(count or 0)

    recent_orders = []
    recent_rows = base_query.order_by(desc(Order.created_at)).limit(5).all()
    for row in recent_rows:
        recent_orders.append(
            {
                "order_id": str(row.id),
                "order_code": row.order_code,
                "customer_name": getattr(row.customer, "name", None),
                "status": row.status,
                "priority": row.priority,
                "grand_total": _to_decimal(row.grand_total),
                "created_at": _to_utc(row.created_at),
            }
        )

    overdue_list = []
    overdue_rows = (
        base_query.filter(
            and_(
                Order.due_date.isnot(None),
                Order.due_date < now_ts,
                Order.status.in_(tuple(OPEN_STATUSES)),
            )
        )
        .order_by(asc(Order.due_date))
        .limit(20)
        .all()
    )
    for row in overdue_rows:
        due = _to_utc(row.due_date) or now_ts
        overdue_list.append(
            {
                "order_id": str(row.id),
                "order_code": row.order_code,
                "due_date": due,
                "days_overdue": max((now_ts - due).days, 0),
                "priority": row.priority,
                "status": row.status,
            }
        )

    in_progress_rows = (
        db.query(OrderProductionStage, ProductionStage, Order)
        .join(Order, Order.id == OrderProductionStage.order_id)
        .join(ProductionStage, ProductionStage.id == OrderProductionStage.production_stage_id)
        .filter(OrderProductionStage.status == "in_progress")
        .order_by(asc(ProductionStage.sort_order))
        .all()
    )
    if tenant_id is not None:
        in_progress_rows = [row for row in in_progress_rows if row[2].tenant_id == tenant_id]
    order_ids = list({row[2].id for row in in_progress_rows})
    progress_map = _order_progress_map(db, order_ids=order_ids)
    today_production = []
    seen: set[UUID] = set()
    for _, stage, order in in_progress_rows:
        if order.id in seen:
            continue
        seen.add(order.id)
        today_production.append(
            {
                "order_id": str(order.id),
                "order_code": order.order_code,
                "current_stage": stage.name,
                "progress": progress_map.get(order.id, 0.0),
            }
        )

    return {
        "summary": {
            "total_orders": int(summary_row.total_orders or 0),
            "open_orders": int(summary_row.open_orders or 0),
            "in_production": int(summary_row.in_production or 0),
            "ready_for_delivery": int(summary_row.ready_for_delivery or 0),
            "overdue_orders": int(summary_row.overdue_orders or 0),
            "today_deliveries": today_deliveries,
            "cancelled_orders": int(summary_row.cancelled_orders or 0),
        },
        "financial_summary": {
            "total_revenue": total_revenue.quantize(Decimal("0.01")),
            "total_collected": total_collected.quantize(Decimal("0.01")),
            "outstanding": outstanding.quantize(Decimal("0.01")),
            "overdue_payments": overdue_payments.quantize(Decimal("0.01")),
        },
        "priority_breakdown": priority_breakdown,
        "status_breakdown": status_breakdown,
        "recent_orders": recent_orders,
        "overdue_list": overdue_list,
        "today_production": today_production,
    }


def get_order_volume_report(
    db: Session,
    *,
    tenant_id: UUID | None,
    period: str,
    date_from: datetime,
    date_to: datetime,
) -> dict:
    period_norm = str(period or "").strip().lower()
    if period_norm not in {"daily", "weekly", "monthly"}:
        raise ValueError("period must be one of: daily, weekly, monthly")
    if date_from > date_to:
        raise ValueError("date_from cannot be greater than date_to")

    trunc_key = {
        "daily": "day",
        "weekly": "week",
        "monthly": "month",
    }[period_norm]
    bucket_expr = func.date_trunc(trunc_key, func.timezone("UTC", Order.created_at)).label("bucket")
    cancelled_count_expr = func.sum(case((Order.status == "cancelled", 1), else_=0))

    base_query = _order_scope_query(db, tenant_id=tenant_id).filter(
        Order.created_at >= date_from,
        Order.created_at <= date_to,
    )

    rows = (
        base_query.with_entities(
            bucket_expr,
            func.count(Order.id).label("order_count"),
            func.coalesce(func.sum(Order.grand_total), 0).label("total_revenue"),
            func.coalesce(cancelled_count_expr, 0).label("cancelled_count"),
        )
        .group_by(bucket_expr)
        .order_by(bucket_expr.asc())
        .all()
    )

    data_rows: list[dict] = []
    for row in rows:
        bucket = _to_utc(row.bucket) or datetime.now(timezone.utc)
        if period_norm == "daily":
            period_label = bucket.strftime("%Y-%m-%d")
        elif period_norm == "weekly":
            iso = bucket.isocalendar()
            period_label = f"{iso.year}-W{iso.week:02d}"
        else:
            period_label = bucket.strftime("%Y-%m")

        order_count = int(row.order_count or 0)
        total_revenue = _to_decimal(row.total_revenue, "0")
        cancelled_count = int(row.cancelled_count or 0)
        avg = (total_revenue / order_count) if order_count > 0 else Decimal("0")
        cancellation_rate = (Decimal(cancelled_count) * Decimal("100") / Decimal(order_count)) if order_count > 0 else Decimal("0")
        data_rows.append(
            {
                "period_label": period_label,
                "order_count": order_count,
                "total_revenue": total_revenue.quantize(Decimal("0.01")),
                "average_order_value": avg.quantize(Decimal("0.01")),
                "cancelled_count": cancelled_count,
                "cancellation_rate": round(float(cancellation_rate), 2),
            }
        )

    totals_row = base_query.with_entities(
        func.count(Order.id).label("total_orders"),
        func.coalesce(func.sum(Order.grand_total), 0).label("total_revenue"),
        func.coalesce(cancelled_count_expr, 0).label("total_cancelled"),
    ).one()
    total_orders = int(totals_row.total_orders or 0)
    total_revenue = _to_decimal(totals_row.total_revenue, "0")
    total_cancelled = int(totals_row.total_cancelled or 0)
    overall_avg = (total_revenue / total_orders) if total_orders > 0 else Decimal("0")
    overall_cancel_rate = (Decimal(total_cancelled) * Decimal("100") / Decimal(total_orders)) if total_orders > 0 else Decimal("0")

    return {
        "period": period_norm,
        "data": data_rows,
        "totals": {
            "total_orders": total_orders,
            "total_revenue": total_revenue.quantize(Decimal("0.01")),
            "average_order_value": overall_avg.quantize(Decimal("0.01")),
            "overall_cancellation_rate": round(float(overall_cancel_rate), 2),
        },
    }


def get_customer_order_history(
    db: Session,
    *,
    customer_id: UUID,
    tenant_id: UUID | None,
) -> dict:
    customer = db.query(Customer).filter(Customer.id == customer_id).first()
    if customer is None:
        raise ValueError("Customer not found")
    if tenant_id is not None and customer.dealer_id != tenant_id:
        raise ValueError("Customer not found")

    query = db.query(Order).filter(Order.customer_id == customer_id)
    if tenant_id is not None:
        query = query.filter(Order.tenant_id == tenant_id)
    orders = query.order_by(desc(Order.created_at)).all()

    total_orders = len(orders)
    total_revenue = sum((_to_decimal(row.grand_total) for row in orders), Decimal("0"))
    avg_order_value = (total_revenue / total_orders) if total_orders > 0 else Decimal("0")

    created_dates = sorted((_to_utc(row.created_at) for row in orders if row.created_at is not None))
    first_order = created_dates[0] if created_dates else None
    last_order = created_dates[-1] if created_dates else None

    frequency_days = Decimal("0")
    if len(created_dates) >= 2:
        day_deltas = []
        for idx in range(1, len(created_dates)):
            day_deltas.append((created_dates[idx] - created_dates[idx - 1]).total_seconds() / 86400.0)
        if day_deltas:
            frequency_days = Decimal(str(sum(day_deltas) / len(day_deltas)))

    status_breakdown = {status: 0 for status in ORDER_STATUSES}
    orders_payload = []
    for row in orders:
        status_breakdown[str(row.status)] = status_breakdown.get(str(row.status), 0) + 1
        orders_payload.append(
            {
                "order_id": str(row.id),
                "order_code": row.order_code,
                "status": row.status,
                "priority": row.priority,
                "due_date": _to_utc(row.due_date),
                "grand_total": _to_decimal(row.grand_total).quantize(Decimal("0.01")),
                "payment_status": row.payment_status,
                "created_at": _to_utc(row.created_at),
            }
        )

    return {
        "customer": {
            "id": str(customer.id),
            "name": customer.name,
            "company_name": customer.company_name,
        },
        "summary": {
            "total_orders": total_orders,
            "total_revenue": total_revenue.quantize(Decimal("0.01")),
            "average_order_value": avg_order_value.quantize(Decimal("0.01")),
            "first_order_date": first_order,
            "last_order_date": last_order,
            "order_frequency_days": frequency_days.quantize(Decimal("0.01")),
        },
        "orders": orders_payload,
        "status_breakdown": status_breakdown,
    }


def _delivery_stats(rows: list[Order]) -> dict:
    values: list[float] = []
    on_time_total = 0
    on_time_ok = 0
    for row in rows:
        approval = _to_utc(row.approval_date)
        delivery = _to_utc(getattr(row, "actual_delivery_date", None))
        if approval is None or delivery is None:
            continue
        days = (delivery - approval).total_seconds() / 86400.0
        if days >= 0:
            values.append(days)
        due = _to_utc(row.due_date)
        if due is not None:
            on_time_total += 1
            if delivery <= due:
                on_time_ok += 1

    if not values:
        return {
            "average_days": 0.0,
            "median_days": 0.0,
            "min_days": 0.0,
            "max_days": 0.0,
            "on_time_percent": 0.0,
        }
    on_time_percent = (on_time_ok * 100.0 / on_time_total) if on_time_total > 0 else 0.0
    return {
        "average_days": round(sum(values) / len(values), 2),
        "median_days": round(float(median(values)), 2),
        "min_days": round(min(values), 2),
        "max_days": round(max(values), 2),
        "on_time_percent": round(on_time_percent, 2),
    }


def get_delivery_time_analysis(
    db: Session,
    *,
    tenant_id: UUID | None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    group_by: str = "overall",
) -> dict:
    rows = (
        db.query(Order, OrderDelivery.actual_delivery_date.label("actual_delivery_date"))
        .join(OrderDelivery, OrderDelivery.order_id == Order.id)
        .filter(
            OrderDelivery.actual_delivery_date.isnot(None),
            Order.approval_date.isnot(None),
        )
        .all()
    )
    orders: list[Order] = []
    for order, actual_delivery in rows:
        setattr(order, "actual_delivery_date", actual_delivery)
        if tenant_id is not None and order.tenant_id != tenant_id:
            continue
        actual = _to_utc(actual_delivery)
        if date_from is not None and actual is not None and actual < _to_utc(date_from):
            continue
        if date_to is not None and actual is not None and actual > _to_utc(date_to):
            continue
        orders.append(order)

    overall = _delivery_stats(orders)
    breakdown: list[dict] = []

    group_by_norm = str(group_by or "overall").strip().lower()
    if group_by_norm == "dealer":
        grouped: dict[UUID, list[Order]] = defaultdict(list)
        for row in orders:
            grouped[row.tenant_id].append(row)
        for dealer_id, dealer_orders in grouped.items():
            dealer = db.query(AppUser).filter(AppUser.id == dealer_id).first()
            stats = _delivery_stats(dealer_orders)
            breakdown.append(
                {
                    "dealer_id": str(dealer_id),
                    "dealer_name": getattr(dealer, "name", None),
                    "order_count": len(dealer_orders),
                    **stats,
                }
            )
        breakdown.sort(key=lambda row: row.get("dealer_name") or "")
    elif group_by_norm == "system_type":
        cart_ids = {row.cart_id for row in orders}
        rows = (
            db.query(CartSystem.cart_id, System.name, SystemVariant.name, CartSystem.quantity)
            .join(SystemVariant, SystemVariant.id == CartSystem.system_variant_id)
            .join(System, System.id == SystemVariant.system_id)
            .filter(CartSystem.cart_id.in_(cart_ids) if cart_ids else False)
            .all()
        )

        # Deterministic single-group assignment per order.
        # If a cart has multiple systems, pick the one with highest quantity.
        # Ties are resolved by system_name/variant_name to keep stable ordering.
        project_label_map: dict[UUID, tuple[str, str]] = {}
        candidate_map: dict[UUID, list[tuple[int, str, str]]] = defaultdict(list)
        for cart_id, system_name, variant_name, quantity in rows:
            candidate_map[cart_id].append(
                (
                    int(quantity or 0),
                    str(system_name),
                    str(variant_name),
                )
            )
        for cart_id, candidates in candidate_map.items():
            candidates.sort(key=lambda row: (-row[0], row[1], row[2]))
            _, system_name, variant_name = candidates[0]
            project_label_map[cart_id] = (system_name, variant_name)

        grouped: dict[tuple[str, str], list[Order]] = defaultdict(list)
        for row in orders:
            label = project_label_map.get(row.cart_id, ("Unknown", "Unknown"))
            grouped[label].append(row)

        for system_name, variant_name in sorted(grouped.keys(), key=lambda item: (item[0], item[1])):
            label_orders = grouped[(system_name, variant_name)]
            stats = _delivery_stats(label_orders)
            breakdown.append(
                {
                    "system_name": system_name,
                    "variant_name": variant_name,
                    "order_count": len(label_orders),
                    **stats,
                }
            )

    return {
        "overall": overall,
        "breakdown": breakdown,
    }


def get_dealer_performance_report(
    db: Session,
    *,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
) -> dict:
    cache_key = _report_cache_key("dealer_performance", date_from=date_from, date_to=date_to)
    cached = _get_cached_report(cache_key)
    if cached is not None:
        return cached

    now_ts = datetime.now(timezone.utc)
    dealer_rows = (
        db.query(AppUser.id.label("dealer_id"), AppUser.name.label("dealer_name"))
        .filter(AppUser.role == "dealer", AppUser.is_deleted == False)  # noqa: E712
        .all()
    )
    if not dealer_rows:
        return {"dealers": [], "ranking": {"by_revenue": [], "by_order_count": [], "by_on_time": []}}

    dealer_ids = [row.dealer_id for row in dealer_rows]
    order_filters = [Order.tenant_id.in_(dealer_ids)]
    if date_from is not None:
        order_filters.append(Order.created_at >= date_from)
    if date_to is not None:
        order_filters.append(Order.created_at <= date_to)
    order_filter_expr = and_(*order_filters)

    order_agg_rows = (
        db.query(
            Order.tenant_id.label("dealer_id"),
            func.count(Order.id).label("total_orders"),
            func.coalesce(func.sum(Order.grand_total), 0).label("total_revenue"),
            func.coalesce(func.sum(case((Order.status == "cancelled", 1), else_=0)), 0).label("cancelled_count"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            and_(
                                Order.due_date.isnot(None),
                                Order.due_date < now_ts,
                                Order.status.in_(tuple(OPEN_STATUSES)),
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("overdue_orders"),
            func.coalesce(func.sum(case((Order.payment_status == "paid", 1), else_=0)), 0).label("paid_orders"),
        )
        .filter(order_filter_expr)
        .group_by(Order.tenant_id)
        .all()
    )
    order_agg_map = {row.dealer_id: row for row in order_agg_rows}

    day_diff_expr = (
        func.extract("epoch", OrderDelivery.actual_delivery_date - Order.approval_date) / 86400.0
    )
    delivery_agg_rows = (
        db.query(
            Order.tenant_id.label("dealer_id"),
            func.avg(
                case(
                    (OrderDelivery.actual_delivery_date >= Order.approval_date, day_diff_expr),
                    else_=None,
                )
            ).label("avg_delivery_days"),
            func.coalesce(
                func.sum(case((Order.due_date.isnot(None), 1), else_=0)),
                0,
            ).label("on_time_total"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            and_(
                                Order.due_date.isnot(None),
                                OrderDelivery.actual_delivery_date <= Order.due_date,
                            ),
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("on_time_ok"),
        )
        .join(OrderDelivery, OrderDelivery.order_id == Order.id)
        .filter(
            order_filter_expr,
            Order.approval_date.isnot(None),
            OrderDelivery.actual_delivery_date.isnot(None),
        )
        .group_by(Order.tenant_id)
        .all()
    )
    delivery_agg_map = {row.dealer_id: row for row in delivery_agg_rows}

    orders = db.query(Order).filter(order_filter_expr).all()
    snapshot_map = _load_pricing_snapshots_for_orders(db, orders=orders)
    revenue_split_by_dealer: dict[UUID, dict[str, Decimal]] = defaultdict(
        lambda: {
            "system_revenue": Decimal("0"),
            "product_revenue": Decimal("0"),
        }
    )
    order_mix_by_dealer: dict[UUID, dict[str, int]] = defaultdict(
        lambda: {
            "system_only_orders": 0,
            "product_only_orders": 0,
            "mixed_orders": 0,
        }
    )
    for order in orders:
        mix = _sales_mix_from_rows(_order_snapshot_rows(order, snapshot_map=snapshot_map))
        revenue_split_by_dealer[order.tenant_id]["system_revenue"] += _to_decimal(mix["system_revenue"])
        revenue_split_by_dealer[order.tenant_id]["product_revenue"] += _to_decimal(mix["product_revenue"])

        has_systems = bool(mix["has_systems"])
        has_products = bool(mix["has_products"])
        if has_systems and has_products:
            order_mix_by_dealer[order.tenant_id]["mixed_orders"] += 1
        elif has_systems:
            order_mix_by_dealer[order.tenant_id]["system_only_orders"] += 1
        elif has_products:
            order_mix_by_dealer[order.tenant_id]["product_only_orders"] += 1

    rows: list[dict] = []
    for dealer in dealer_rows:
        order_agg = order_agg_map.get(dealer.dealer_id)
        delivery_agg = delivery_agg_map.get(dealer.dealer_id)
        revenue_split = revenue_split_by_dealer.get(dealer.dealer_id, {})
        order_mix = order_mix_by_dealer.get(dealer.dealer_id, {})

        total_orders = int(getattr(order_agg, "total_orders", 0) or 0)
        total_revenue = _to_decimal(getattr(order_agg, "total_revenue", 0), "0")
        average_order_value = (total_revenue / total_orders) if total_orders > 0 else Decimal("0")
        cancelled_count = int(getattr(order_agg, "cancelled_count", 0) or 0)
        overdue_orders = int(getattr(order_agg, "overdue_orders", 0) or 0)
        paid_orders = int(getattr(order_agg, "paid_orders", 0) or 0)
        system_revenue = _to_decimal(revenue_split.get("system_revenue"), "0")
        product_revenue = _to_decimal(revenue_split.get("product_revenue"), "0")
        system_revenue_ratio = (
            (system_revenue * Decimal("100") / total_revenue)
            if total_revenue > 0
            else Decimal("0")
        )
        sales_focus = "mixed"
        if system_revenue > product_revenue:
            sales_focus = "system_weighted"
        elif product_revenue > system_revenue:
            sales_focus = "product_weighted"

        cancellation_rate = (Decimal(cancelled_count) * Decimal("100") / Decimal(total_orders)) if total_orders > 0 else Decimal("0")
        payment_completion_rate = (Decimal(paid_orders) * Decimal("100") / Decimal(total_orders)) if total_orders > 0 else Decimal("0")

        avg_delivery_days = float(getattr(delivery_agg, "avg_delivery_days", 0) or 0)
        on_time_total = int(getattr(delivery_agg, "on_time_total", 0) or 0)
        on_time_ok = int(getattr(delivery_agg, "on_time_ok", 0) or 0)
        on_time_percent = (on_time_ok * 100.0 / on_time_total) if on_time_total > 0 else 0.0

        rows.append(
            {
                "dealer_id": str(dealer.dealer_id),
                "dealer_name": dealer.dealer_name,
                "total_orders": total_orders,
                "system_only_orders": int(order_mix.get("system_only_orders", 0) or 0),
                "product_only_orders": int(order_mix.get("product_only_orders", 0) or 0),
                "mixed_orders": int(order_mix.get("mixed_orders", 0) or 0),
                "system_revenue": _money(system_revenue),
                "product_revenue": _money(product_revenue),
                "system_revenue_ratio": _money(system_revenue_ratio),
                "sales_focus": sales_focus,
                "total_revenue": _money(total_revenue),
                "average_order_value": _money(average_order_value),
                "average_delivery_days": round(avg_delivery_days, 2),
                "on_time_percent": round(on_time_percent, 2),
                "cancellation_rate": round(float(cancellation_rate), 2),
                "overdue_orders": overdue_orders,
                "payment_completion_rate": round(float(payment_completion_rate), 2),
            }
        )

    ranking = {
        "by_revenue": [row["dealer_id"] for row in sorted(rows, key=lambda x: x["total_revenue"], reverse=True)],
        "by_order_count": [row["dealer_id"] for row in sorted(rows, key=lambda x: x["total_orders"], reverse=True)],
        "by_on_time": [row["dealer_id"] for row in sorted(rows, key=lambda x: x["on_time_percent"], reverse=True)],
    }
    payload = {"dealers": rows, "ranking": ranking}
    _set_cached_report(cache_key, payload)
    return payload


def get_product_sales_analysis(
    db: Session,
    *,
    tenant_id: UUID | None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
) -> dict:
    cache_key = _report_cache_key(
        "product_sales_analysis",
        tenant_id=tenant_id,
        date_from=date_from,
        date_to=date_to,
    )
    cached = _get_cached_report(cache_key)
    if cached is not None:
        return cached

    orders = _sales_order_query(
        db,
        tenant_id=tenant_id,
        date_from=date_from,
        date_to=date_to,
    ).all()
    cart_ids = {row.cart_id for row in orders}
    total_revenue = sum((_to_decimal(row.grand_total) for row in orders), Decimal("0"))
    snapshot_map = _load_pricing_snapshots_for_orders(db, orders=orders)
    dealer_names = _dealer_name_map(db, dealer_ids={row.tenant_id for row in orders})
    all_snapshot_rows = [snapshot_row for order in orders for snapshot_row in _order_snapshot_rows(order, snapshot_map=snapshot_map)]
    project_system_lookup = _build_snapshot_project_system_lookup(db, rows=all_snapshot_rows)

    system_revenue_by_project_system: dict[UUID, Decimal] = defaultdict(Decimal)
    product_group: dict[tuple[str, str, str], dict] = {}
    system_rows = (
        db.query(CartSystem, SystemVariant, System)
        .join(SystemVariant, SystemVariant.id == CartSystem.system_variant_id)
        .join(System, System.id == SystemVariant.system_id)
        .filter(CartSystem.cart_id.in_(cart_ids) if cart_ids else False)
        .all()
    )
    for order in orders:
        rows = _order_snapshot_rows(order, snapshot_map=snapshot_map)
        for row in rows:
            bucket = _snapshot_bucket(row)
            total = _snapshot_row_total(row)
            if bucket == "system":
                cart_system_id = _snapshot_project_system_id(
                    row,
                    lookup=project_system_lookup,
                )
                if cart_system_id is not None:
                    system_revenue_by_project_system[cart_system_id] += total
            elif bucket == "product":
                product_id = str(row.get("product_id") or row.get("item_id") or row.get("item_name") or "")
                variant_label = str(row.get("variant_label") or "")
                unit = str(row.get("qty_uom") or "adet")
                key = (product_id, variant_label, unit)
                if key not in product_group:
                    product_group[key] = {
                        "product_name": row.get("item_name") or "Unknown Product",
                        "variant_label": row.get("variant_label"),
                        "total_sold": Decimal("0"),
                        "unit": unit,
                        "total_revenue": Decimal("0"),
                        "dealer_revenue": defaultdict(Decimal),
                    }
                entry = product_group[key]
                qty = _snapshot_row_qty(row)
                entry["total_sold"] += qty
                entry["total_revenue"] += total
                entry["dealer_revenue"][order.tenant_id] += total

    system_group: dict[tuple[str, str], dict] = {}
    for project_system, variant, system in system_rows:
        key = (system.name, variant.name)
        if key not in system_group:
            system_group[key] = {
                "system_name": system.name,
                "variant_name": variant.name,
                "order_ids": set(),
                "total_quantity": 0,
                "total_revenue": Decimal("0"),
            }
        entry = system_group[key]
        entry["total_quantity"] += int(project_system.quantity or 0)
        order = next((row for row in orders if row.cart_id == project_system.cart_id), None)
        if order is not None:
            entry["order_ids"].add(order.id)
            entry["total_revenue"] += system_revenue_by_project_system.get(project_system.id, Decimal("0"))

    by_system_type = []
    for _, entry in sorted(system_group.items(), key=lambda x: (x[1]["system_name"], x[1]["variant_name"])):
        revenue = entry["total_revenue"]
        share = (revenue * Decimal("100") / total_revenue) if total_revenue > 0 else Decimal("0")
        by_system_type.append(
            {
                "system_name": entry["system_name"],
                "variant_name": entry["variant_name"],
                "order_count": len(entry["order_ids"]),
                "total_quantity": entry["total_quantity"],
                "total_revenue": _money(revenue),
                "revenue_share_percent": round(float(share), 2),
            }
        )

    profile_rows = (
        db.query(
            CartProfileDeduction.profile_id,
            func.coalesce(func.sum(CartProfileDeduction.qty), 0).label("qty_total"),
            Profile.profil_kodu,
            Profile.profil_isim,
            Profile.birim_agirlik,
        )
        .join(Profile, Profile.id == CartProfileDeduction.profile_id)
        .filter(CartProfileDeduction.cart_id.in_(cart_ids) if cart_ids else False)
        .group_by(
            CartProfileDeduction.profile_id,
            Profile.profil_kodu,
            Profile.profil_isim,
            Profile.birim_agirlik,
        )
        .all()
    )
    by_profile = []
    profile_revenue_map: dict[UUID, Decimal] = {}
    for profile_id, qty_total, profile_code, profile_name, birim_agirlik in profile_rows:
        total_kg = _to_decimal(qty_total) * _to_decimal(birim_agirlik, "0")
        profile_revenue_map[profile_id] = Decimal("0")
        by_profile.append(
            {
                "profile_id": str(profile_id),
                "profile_code": profile_code,
                "profile_name": profile_name,
                "total_kg": _money(total_kg),
                "total_revenue": Decimal("0.00"),
            }
        )

    revenue_distribution = {
        "profiles": Decimal("0.00"),
        "glasses": Decimal("0.00"),
        "other_materials": Decimal("0.00"),
        "remotes": Decimal("0.00"),
        "products": Decimal("0.00"),
    }
    profile_id_by_code = {
        str(row["profile_code"]): UUID(str(row["profile_id"]))
        for row in by_profile
        if row.get("profile_code") and row.get("profile_id")
    }
    for order in orders:
        rows = _order_snapshot_rows(order, snapshot_map=snapshot_map)
        for row in rows:
            item_type = str(row.get("item_type") or "").lower()
            total = _snapshot_row_total(row)
            if "profile" in item_type:
                revenue_distribution["profiles"] += total
                profile_id_raw = row.get("profile_id") or row.get("item_id")
                profile_id = _as_uuid(profile_id_raw)
                if profile_id is None:
                    profile_code_raw = row.get("profile_code") or row.get("profil_kodu")
                    if profile_code_raw is not None:
                        profile_id = profile_id_by_code.get(str(profile_code_raw))
                if profile_id is not None and profile_id in profile_revenue_map:
                    profile_revenue_map[profile_id] += total
            elif "glass" in item_type:
                revenue_distribution["glasses"] += total
            elif "remote" in item_type:
                revenue_distribution["remotes"] += total
            elif _snapshot_bucket(row) == "product":
                revenue_distribution["products"] += total
            else:
                revenue_distribution["other_materials"] += total

    for row in by_profile:
        pid = _as_uuid(row["profile_id"])
        if pid is None:
            continue
        row["total_revenue"] = _money(profile_revenue_map.get(pid, Decimal("0")))

    for key in list(revenue_distribution.keys()):
        revenue_distribution[key] = _money(revenue_distribution[key])

    by_direct_products = []
    for entry in sorted(product_group.values(), key=lambda item: (item["total_revenue"], item["product_name"]), reverse=True):
        total_sold = _to_decimal(entry["total_sold"], "0")
        total_revenue_value = _to_decimal(entry["total_revenue"], "0")
        avg_price = (total_revenue_value / total_sold) if total_sold > 0 else Decimal("0")
        dealer_revenue = entry["dealer_revenue"]
        top_dealer_id = max(dealer_revenue.keys(), key=lambda dealer_id: dealer_revenue[dealer_id]) if dealer_revenue else None
        by_direct_products.append(
            {
                "product_name": entry["product_name"],
                "variant_label": entry["variant_label"],
                "total_sold": _money(total_sold),
                "unit": entry["unit"],
                "total_revenue": _money(total_revenue_value),
                "avg_price": _money(avg_price),
                "top_dealer": dealer_names.get(top_dealer_id) if top_dealer_id is not None else None,
            }
        )

    payload = {
        "by_system_type": by_system_type,
        "by_profile": by_profile,
        "top_products": by_direct_products[:10],
        "by_direct_products": by_direct_products,
        "revenue_distribution": revenue_distribution,
        "sales_summary": {
            "total_revenue": _money(total_revenue),
            "system_revenue": _money(sum((row["total_revenue"] for row in by_system_type), Decimal("0"))),
            "product_revenue": revenue_distribution["products"],
            "other_revenue": _money(
                revenue_distribution["profiles"]
                + revenue_distribution["glasses"]
                + revenue_distribution["other_materials"]
                + revenue_distribution["remotes"]
                - sum((row["total_revenue"] for row in by_system_type), Decimal("0"))
            ),
        },
    }
    _set_cached_report(cache_key, payload)
    return payload


def get_sales_overview(
    db: Session,
    *,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    dealer_id: UUID | None = None,
) -> dict:
    cache_key = _report_cache_key("sales_overview", date_from=date_from, date_to=date_to, dealer_id=dealer_id)
    cached = _get_cached_report(cache_key)
    if cached is not None:
        return cached

    orders = _sales_order_query(
        db,
        dealer_id=dealer_id,
        date_from=date_from,
        date_to=date_to,
    ).all()
    snapshot_map = _load_pricing_snapshots_for_orders(db, orders=orders)
    system_revenue = Decimal("0")
    product_revenue = Decimal("0")
    other_revenue = Decimal("0")
    system_count = 0
    product_count = 0
    for order in orders:
        rows = _order_snapshot_rows(order, snapshot_map=snapshot_map)
        for row in rows:
            bucket = _snapshot_bucket(row)
            total = _snapshot_row_total(row)
            if bucket == "system":
                system_revenue += total
                system_count += 1
            elif bucket == "product":
                product_revenue += total
                product_count += 1
            elif bucket == "extra":
                other_revenue += total

    payload = {
        "total_revenue": _money(sum((_to_decimal(order.grand_total) for order in orders), Decimal("0"))),
        "system_revenue": _money(system_revenue),
        "product_revenue": _money(product_revenue),
        "other_revenue": _money(other_revenue),
        "system_count": system_count,
        "product_count": product_count,
        "order_count": len(orders),
        "period": _period_payload(date_from, date_to),
    }
    _set_cached_report(cache_key, payload)
    return payload


def get_sales_by_systems(
    db: Session,
    *,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    dealer_id: UUID | None = None,
    system_id: UUID | None = None,
) -> dict:
    cache_key = _report_cache_key(
        "sales_by_systems",
        date_from=date_from,
        date_to=date_to,
        dealer_id=dealer_id,
        system_id=system_id,
    )
    cached = _get_cached_report(cache_key)
    if cached is not None:
        return cached

    orders = _sales_order_query(
        db,
        dealer_id=dealer_id,
        date_from=date_from,
        date_to=date_to,
    ).all()
    order_by_project_id = {row.cart_id: row for row in orders}
    snapshot_map = _load_pricing_snapshots_for_orders(db, orders=orders)
    all_snapshot_rows = [snapshot_row for order in orders for snapshot_row in _order_snapshot_rows(order, snapshot_map=snapshot_map)]
    project_system_lookup = _build_snapshot_project_system_lookup(db, rows=all_snapshot_rows)

    system_revenue_by_project_system: dict[UUID, Decimal] = defaultdict(Decimal)
    for order in orders:
        for row in _order_snapshot_rows(order, snapshot_map=snapshot_map):
            if _snapshot_bucket(row) != "system":
                continue
            cart_system_id = _snapshot_project_system_id(
                row,
                lookup=project_system_lookup,
            )
            if cart_system_id is None:
                continue
            system_revenue_by_project_system[cart_system_id] += _snapshot_row_total(row)

    query = (
        db.query(CartSystem, SystemVariant, System)
        .join(SystemVariant, SystemVariant.id == CartSystem.system_variant_id)
        .join(System, System.id == SystemVariant.system_id)
        .filter(CartSystem.cart_id.in_(order_by_project_id.keys()) if order_by_project_id else False)
    )
    if system_id is not None:
        query = query.filter(System.id == system_id)
    rows = query.all()
    dealer_names = _dealer_name_map(db, dealer_ids={row.tenant_id for row in orders})

    grouped: dict[tuple[str, str], dict] = {}
    for project_system, variant, system in rows:
        order = order_by_project_id.get(project_system.cart_id)
        if order is None:
            continue
        key = (system.name, variant.name)
        if key not in grouped:
            grouped[key] = {
                "system_name": system.name,
                "variant_name": variant.name,
                "total_sold": 0,
                "total_revenue": Decimal("0"),
                "dealer_revenue": defaultdict(Decimal),
            }
        entry = grouped[key]
        quantity = int(project_system.quantity or 0)
        revenue = system_revenue_by_project_system.get(project_system.id, Decimal("0"))
        entry["total_sold"] += quantity
        entry["total_revenue"] += revenue
        entry["dealer_revenue"][order.tenant_id] += revenue

    items = []
    for entry in sorted(grouped.values(), key=lambda item: (item["system_name"], item["variant_name"])):
        total_sold = int(entry["total_sold"] or 0)
        total_revenue_value = _to_decimal(entry["total_revenue"], "0")
        avg_price = (total_revenue_value / Decimal(total_sold)) if total_sold > 0 else Decimal("0")
        dealer_revenue = entry["dealer_revenue"]
        top_dealer_id = max(dealer_revenue.keys(), key=lambda dealer_id: dealer_revenue[dealer_id]) if dealer_revenue else None
        items.append(
            {
                "system_name": entry["system_name"],
                "variant_name": entry["variant_name"],
                "total_sold": total_sold,
                "total_revenue": _money(total_revenue_value),
                "avg_price": _money(avg_price),
                "top_dealer": dealer_names.get(top_dealer_id) if top_dealer_id is not None else None,
            }
        )

    payload = {
        "items": items,
        "total": len(items),
        "period": _period_payload(date_from, date_to),
    }
    _set_cached_report(cache_key, payload)
    return payload


def get_sales_by_products(
    db: Session,
    *,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    dealer_id: UUID | None = None,
    category: str | None = None,
) -> dict:
    cache_key = _report_cache_key(
        "sales_by_products",
        date_from=date_from,
        date_to=date_to,
        dealer_id=dealer_id,
        category=category,
    )
    cached = _get_cached_report(cache_key)
    if cached is not None:
        return cached

    orders = _sales_order_query(
        db,
        dealer_id=dealer_id,
        date_from=date_from,
        date_to=date_to,
    ).all()
    snapshot_map = _load_pricing_snapshots_for_orders(db, orders=orders)
    dealer_names = _dealer_name_map(db, dealer_ids={row.tenant_id for row in orders})

    product_ids: set[UUID] = set()
    for order in orders:
        for row in _order_snapshot_rows(order, snapshot_map=snapshot_map):
            if _snapshot_bucket(row) == "product":
                product_id = _as_uuid(row.get("product_id"))
                if product_id is not None:
                    product_ids.add(product_id)
    product_meta = {
        row.id: row
        for row in db.query(Product).filter(Product.id.in_(product_ids) if product_ids else False).all()
    }

    grouped: dict[tuple[str, str, str], dict] = {}
    normalized_category = str(category or "").strip().lower()
    for order in orders:
        for row in _order_snapshot_rows(order, snapshot_map=snapshot_map):
            if _snapshot_bucket(row) != "product":
                continue
            product_id = _as_uuid(row.get("product_id"))
            product = product_meta.get(product_id) if product_id is not None else None
            if normalized_category and str(getattr(product, "category", "") or "").strip().lower() != normalized_category:
                continue
            product_name = row.get("item_name") or getattr(product, "name", "Unknown Product")
            variant_label = row.get("variant_label")
            unit = str(row.get("qty_uom") or getattr(product, "unit", "adet"))
            key = (str(product_id or product_name), str(variant_label or ""), unit)
            if key not in grouped:
                grouped[key] = {
                    "product_name": product_name,
                    "variant_label": variant_label,
                    "unit": unit,
                    "total_sold": Decimal("0"),
                    "total_revenue": Decimal("0"),
                    "dealer_revenue": defaultdict(Decimal),
                }
            entry = grouped[key]
            qty = _snapshot_row_qty(row)
            revenue = _snapshot_row_total(row)
            entry["total_sold"] += qty
            entry["total_revenue"] += revenue
            entry["dealer_revenue"][order.tenant_id] += revenue

    items = []
    for entry in sorted(grouped.values(), key=lambda item: (item["product_name"], item["variant_label"] or "")):
        total_sold = _to_decimal(entry["total_sold"], "0")
        total_revenue_value = _to_decimal(entry["total_revenue"], "0")
        avg_price = (total_revenue_value / total_sold) if total_sold > 0 else Decimal("0")
        dealer_revenue = entry["dealer_revenue"]
        top_dealer_id = max(dealer_revenue.keys(), key=lambda dealer_id: dealer_revenue[dealer_id]) if dealer_revenue else None
        items.append(
            {
                "product_name": entry["product_name"],
                "variant_label": entry["variant_label"],
                "total_sold": _money(total_sold),
                "unit": entry["unit"],
                "total_revenue": _money(total_revenue_value),
                "avg_price": _money(avg_price),
                "top_dealer": dealer_names.get(top_dealer_id) if top_dealer_id is not None else None,
            }
        )

    payload = {
        "items": items,
        "total": len(items),
        "period": _period_payload(date_from, date_to),
    }
    _set_cached_report(cache_key, payload)
    return payload


def get_stock_consumption_report(
    db: Session,
    *,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    source_type: str | None = None,
    item_type: str | None = None,
) -> dict:
    cache_key = _report_cache_key(
        "stock_consumption",
        date_from=date_from,
        date_to=date_to,
        source_type=source_type,
        item_type=item_type,
    )
    cached = _get_cached_report(cache_key)
    if cached is not None:
        return cached

    query = (
        db.query(InventoryMovement, InventoryItem)
        .join(InventoryItem, InventoryItem.id == InventoryMovement.inventory_item_id)
    )
    if date_from is not None:
        query = query.filter(InventoryMovement.created_at >= date_from)
    if date_to is not None:
        query = query.filter(InventoryMovement.created_at <= date_to)
    if source_type is not None:
        query = query.filter(InventoryMovement.source_type == source_type)
    if item_type is not None:
        query = query.filter(InventoryItem.item_type == item_type)
    rows = query.all()

    inventory_items = [inventory_item for _, inventory_item in rows]
    meta_map = _inventory_item_metadata_map(db, inventory_items=inventory_items)
    grouped: dict[UUID, dict] = {}
    for movement, inventory_item in rows:
        qty_delta = _to_decimal(movement.qty_delta_base, "0")
        if qty_delta >= 0:
            continue
        if movement.movement_type not in OUTBOUND_MOVEMENT_TYPES and (
            movement.movement_type != "ADJUST" or qty_delta >= 0
        ):
            continue
        consumed = abs(qty_delta)
        if inventory_item.id not in grouped:
            meta = meta_map.get(inventory_item.id, {})
            grouped[inventory_item.id] = {
                "item_name": meta.get("item_name") or str(inventory_item.item_id),
                "item_type": str(inventory_item.item_type),
                "unit": meta.get("unit") or str(inventory_item.base_uom),
                "total_consumed": Decimal("0"),
                "by_system_optimization": Decimal("0"),
                "by_direct_product_sale": Decimal("0"),
                "by_manual_adjust": Decimal("0"),
            }
        entry = grouped[inventory_item.id]
        entry["total_consumed"] += consumed
        source = str(movement.source_type or "")
        if source == "system_optimization":
            entry["by_system_optimization"] += consumed
        elif source == "direct_product_sale":
            entry["by_direct_product_sale"] += consumed
        elif source == "manual_adjust":
            entry["by_manual_adjust"] += consumed

    items = []
    for entry in sorted(grouped.values(), key=lambda item: (item["item_type"], item["item_name"])):
        items.append(
            {
                **entry,
                "total_consumed": _money(entry["total_consumed"]),
                "by_system_optimization": _money(entry["by_system_optimization"]),
                "by_direct_product_sale": _money(entry["by_direct_product_sale"]),
                "by_manual_adjust": _money(entry["by_manual_adjust"]),
            }
        )
    payload = {
        "items": items,
        "total": len(items),
        "period": _period_payload(date_from, date_to),
    }
    _set_cached_report(cache_key, payload)
    return payload


def get_waste_report(
    db: Session,
    *,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
) -> dict:
    cache_key = _report_cache_key("waste_report", date_from=date_from, date_to=date_to)
    cached = _get_cached_report(cache_key)
    if cached is not None:
        return cached

    query = (
        db.query(CartOptimization, Cart)
        .join(Cart, Cart.id == CartOptimization.cart_id)
        .filter(CartOptimization.optimization_type.in_(("profile", "other_material")))
    )
    if date_from is not None:
        query = query.filter(CartOptimization.optimized_at >= date_from)
    if date_to is not None:
        query = query.filter(CartOptimization.optimized_at <= date_to)
    rows = query.all()

    items = []
    total_waste_value = Decimal("0")
    unallocated_material_waste_value = Decimal("0")
    for optimization, cart in rows:
        results = optimization.results if isinstance(optimization.results, dict) else {}
        total_waste_value += _to_decimal(results.get("profile_waste_cost"), "0")
        total_waste_value += _to_decimal(results.get("material_waste_cost"), "0")
        unallocated_material_waste_value += _to_decimal(results.get("material_waste_cost"), "0")

        if str(optimization.optimization_type) != "profile":
            continue

        output_qty = sum((_to_decimal((row or {}).get("qty"), "0") for row in (optimization.deductions or [])), Decimal("0"))
        waste_qty = _to_decimal(results.get("profile_waste_kg"), "0")
        if waste_qty <= 0 and output_qty <= 0:
            continue
        optimization_input = output_qty + waste_qty
        waste_percentage = (
            (waste_qty * Decimal("100") / optimization_input)
            if optimization_input > 0
            else Decimal("0")
        )
        items.append(
            {
                "material_name": f"{cart.cart_code} / Profile Waste",
                "optimization_input": _money(optimization_input),
                "optimization_output": _money(output_qty),
                "waste_qty": _money(waste_qty),
                "waste_percentage": _money(waste_percentage),
                "source": "system_optimization",
            }
        )

    items.sort(key=lambda item: item["waste_qty"], reverse=True)
    payload = {
        "items": items,
        "total": len(items),
        "total_waste_value": _money(total_waste_value),
        "unallocated_material_waste_value": _money(unallocated_material_waste_value),
        "period": _period_payload(date_from, date_to),
    }
    _set_cached_report(cache_key, payload)
    return payload


def get_dealer_behavior_report(
    db: Session,
    *,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
) -> dict:
    cache_key = _report_cache_key("dealer_behavior", date_from=date_from, date_to=date_to)
    cached = _get_cached_report(cache_key)
    if cached is not None:
        return cached

    orders = _sales_order_query(db, date_from=date_from, date_to=date_to).all()
    snapshot_map = _load_pricing_snapshots_for_orders(db, orders=orders)
    dealer_rows = (
        db.query(AppUser.id, AppUser.name)
        .filter(AppUser.role == "dealer", AppUser.is_deleted == False)  # noqa: E712
        .all()
    )
    grouped: dict[UUID, dict] = {
        dealer_id: {
            "dealer_name": dealer_name,
            "dealer_id": dealer_id,
            "total_orders": 0,
            "system_only_orders": 0,
            "product_only_orders": 0,
            "mixed_orders": 0,
            "system_revenue": Decimal("0"),
            "product_revenue": Decimal("0"),
            "total_revenue": Decimal("0"),
        }
        for dealer_id, dealer_name in dealer_rows
    }

    for order in orders:
        rows = _order_snapshot_rows(order, snapshot_map=snapshot_map)
        mix = _sales_mix_from_rows(rows)
        entry = grouped.setdefault(
            order.tenant_id,
            {
                "dealer_name": "",
                "dealer_id": order.tenant_id,
                "total_orders": 0,
                "system_only_orders": 0,
                "product_only_orders": 0,
                "mixed_orders": 0,
                "system_revenue": Decimal("0"),
                "product_revenue": Decimal("0"),
                "total_revenue": Decimal("0"),
            },
        )
        entry["total_orders"] += 1
        entry["system_revenue"] += _to_decimal(mix["system_revenue"], "0")
        entry["product_revenue"] += _to_decimal(mix["product_revenue"], "0")
        entry["total_revenue"] += _to_decimal(order.grand_total, "0")

        has_systems = bool(mix["has_systems"])
        has_products = bool(mix["has_products"])
        if has_systems and has_products:
            entry["mixed_orders"] += 1
        elif has_systems:
            entry["system_only_orders"] += 1
        elif has_products:
            entry["product_only_orders"] += 1

    items = []
    for entry in sorted(grouped.values(), key=lambda item: item["dealer_name"] or ""):
        total_orders = int(entry["total_orders"] or 0)
        total_revenue_value = _to_decimal(entry["total_revenue"], "0")
        avg_order_value = (total_revenue_value / Decimal(total_orders)) if total_orders > 0 else Decimal("0")
        system_revenue_value = _to_decimal(entry["system_revenue"], "0")
        system_revenue_ratio = (
            (system_revenue_value * Decimal("100") / total_revenue_value)
            if total_revenue_value > 0
            else Decimal("0")
        )
        items.append(
            {
                "dealer_name": entry["dealer_name"],
                "dealer_id": entry["dealer_id"],
                "total_orders": total_orders,
                "system_only_orders": int(entry["system_only_orders"] or 0),
                "product_only_orders": int(entry["product_only_orders"] or 0),
                "mixed_orders": int(entry["mixed_orders"] or 0),
                "system_revenue": _money(system_revenue_value),
                "product_revenue": _money(entry["product_revenue"]),
                "total_revenue": _money(total_revenue_value),
                "avg_order_value": _money(avg_order_value),
                "system_revenue_ratio": _money(system_revenue_ratio),
            }
        )

    payload = {
        "items": items,
        "total": len(items),
        "period": _period_payload(date_from, date_to),
    }
    _set_cached_report(cache_key, payload)
    return payload


def get_stock_discrepancy_report(
    db: Session,
    *,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
) -> dict:
    cache_key = _report_cache_key("stock_discrepancy", date_from=date_from, date_to=date_to)
    cached = _get_cached_report(cache_key)
    if cached is not None:
        return cached

    audit_rows = (
        db.query(InventoryAuditSnapshot)
        .filter(
            InventoryAuditSnapshot.created_at >= date_from if date_from is not None else True,
            InventoryAuditSnapshot.created_at <= date_to if date_to is not None else True,
        )
        .all()
    )
    grouped_audit: dict[tuple[str, UUID, str | None], dict[str, Any]] = {}
    for audit in audit_rows:
        raw_rows = audit.discrepancy_rows if isinstance(audit.discrepancy_rows, list) else []
        for raw in raw_rows:
            if not isinstance(raw, dict):
                continue
            item_type = str(raw.get("item_type") or "").strip()
            item_id = _as_uuid(raw.get("item_id"))
            variant_key = str(raw.get("variant_key")).strip() if raw.get("variant_key") not in (None, "") else None
            if not item_type or item_id is None:
                continue
            expected_qty = _to_decimal(raw.get("expected_qty") or raw.get("qty_base"), "0")
            actual_qty = _to_decimal(raw.get("actual_qty"), "0")
            discrepancy = _to_decimal(raw.get("discrepancy_qty"), "0")
            if discrepancy == 0:
                discrepancy = expected_qty - actual_qty
            if discrepancy == 0:
                continue
            key = (item_type, item_id, variant_key)
            entry = grouped_audit.setdefault(
                key,
                {
                    "expected_qty": Decimal("0"),
                    "actual_qty": Decimal("0"),
                    "discrepancy": Decimal("0"),
                    "discrepancy_source": "audit_snapshot",
                    "possible_cause": "inventory_binding_gap",
                },
            )
            entry["expected_qty"] += expected_qty
            entry["actual_qty"] += actual_qty
            entry["discrepancy"] += discrepancy

    if grouped_audit:
        item_meta = _item_metadata_by_identity(db, item_refs=set(grouped_audit.keys()))
        items = []
        for key in sorted(grouped_audit.keys(), key=lambda value: item_meta.get(value, {}).get("item_name") or str(value[1])):
            entry = grouped_audit[key]
            meta = item_meta.get(key, {"item_name": str(key[1]), "unit": ""})
            items.append(
                {
                    "item_name": meta["item_name"],
                    "expected_qty": _money(entry["expected_qty"]),
                    "actual_qty": _money(entry["actual_qty"]),
                    "discrepancy": _money(entry["discrepancy"]),
                    "discrepancy_source": entry["discrepancy_source"],
                    "possible_cause": entry["possible_cause"],
                }
            )

        payload = {
            "items": items,
            "total": len(items),
            "period": _period_payload(date_from, date_to),
        }
        _set_cached_report(cache_key, payload)
        return payload

    rows = (
        db.query(InventoryMovement, InventoryItem)
        .join(InventoryItem, InventoryItem.id == InventoryMovement.inventory_item_id)
        .filter(
            InventoryMovement.created_at >= date_from if date_from is not None else True,
            InventoryMovement.created_at <= date_to if date_to is not None else True,
        )
        .all()
    )
    inventory_items = [inventory_item for _, inventory_item in rows]
    meta_map = _inventory_item_metadata_map(db, inventory_items=inventory_items)

    grouped: dict[UUID, dict] = {}
    for movement, inventory_item in rows:
        entry = grouped.setdefault(
            inventory_item.id,
            {
                "expected_qty": Decimal("0"),
                "actual_qty": Decimal("0"),
                "manual_adjust_qty": Decimal("0"),
                "stock_return_qty": Decimal("0"),
                "item_name": meta_map.get(inventory_item.id, {}).get("item_name") or str(inventory_item.item_id),
            },
        )
        qty_delta = _to_decimal(movement.qty_delta_base, "0")
        if qty_delta < 0:
            decrease = abs(qty_delta)
            entry["actual_qty"] += decrease
            if str(movement.source_type or "") in EXPECTED_STOCK_SOURCE_TYPES:
                entry["expected_qty"] += decrease
            elif str(movement.source_type or "") == "manual_adjust":
                entry["manual_adjust_qty"] += decrease
        elif str(movement.source_type or "") == "stock_return":
            entry["stock_return_qty"] += qty_delta

    items = []
    for entry in sorted(grouped.values(), key=lambda item: item["item_name"]):
        discrepancy = entry["actual_qty"] - entry["expected_qty"]
        if discrepancy == 0 and entry["stock_return_qty"] == 0:
            continue
        discrepancy_source = "unknown"
        possible_cause = "unknown"
        if entry["manual_adjust_qty"] > 0:
            discrepancy_source = "manual_adjust"
            possible_cause = "manual_adjustment"
        elif entry["stock_return_qty"] > 0:
            discrepancy_source = "stock_return"
            possible_cause = "returned_to_stock"
        elif discrepancy > 0:
            discrepancy_source = "unknown"
            possible_cause = "untracked_consumption"
        items.append(
            {
                "item_name": entry["item_name"],
                "expected_qty": _money(entry["expected_qty"]),
                "actual_qty": _money(entry["actual_qty"]),
                "discrepancy": _money(discrepancy),
                "discrepancy_source": discrepancy_source,
                "possible_cause": possible_cause,
            }
        )

    payload = {
        "items": items,
        "total": len(items),
        "period": _period_payload(date_from, date_to),
    }
    _set_cached_report(cache_key, payload)
    return payload


def get_backlog_report(db: Session, *, tenant_id: UUID | None) -> dict:
    now_ts = datetime.now(timezone.utc)
    orders = [
        row
        for row in _order_scope_query(db, tenant_id=tenant_id).all()
        if row.status in OPEN_STATUSES
    ]
    total_open_orders = len(orders)
    total_open_value = sum((_to_decimal(row.grand_total) for row in orders), Decimal("0"))

    order_ids = [row.id for row in orders]
    progress_map = _order_progress_map(db, order_ids=order_ids)

    stage_rows = (
        db.query(OrderProductionStage, ProductionStage)
        .join(ProductionStage, ProductionStage.id == OrderProductionStage.production_stage_id)
        .filter(
            OrderProductionStage.order_id.in_(order_ids) if order_ids else False,
            OrderProductionStage.status == "in_progress",
        )
        .order_by(asc(ProductionStage.sort_order))
        .all()
    )
    stage_map: dict[UUID, str] = {}
    for row, stage in stage_rows:
        if row.order_id not in stage_map:
            stage_map[row.order_id] = stage.name

    orders_payload = []
    by_priority = {
        "critical": {"count": 0, "value": Decimal("0.00")},
        "urgent": {"count": 0, "value": Decimal("0.00")},
        "normal": {"count": 0, "value": Decimal("0.00")},
    }

    for row in sorted(orders, key=lambda x: (_to_utc(x.due_date) or datetime.max.replace(tzinfo=timezone.utc))):
        due = _to_utc(row.due_date)
        days_until_due = None
        if due is not None:
            days_until_due = int((due - now_ts).days)
        p = str(row.priority or "normal")
        if p not in by_priority:
            p = "normal"
        by_priority[p]["count"] += 1
        by_priority[p]["value"] = (by_priority[p]["value"] + _to_decimal(row.grand_total)).quantize(Decimal("0.01"))
        orders_payload.append(
            {
                "order_id": str(row.id),
                "order_code": row.order_code,
                "customer_name": getattr(row.customer, "name", None),
                "status": row.status,
                "priority": row.priority,
                "due_date": due,
                "days_until_due": days_until_due,
                "current_stage": stage_map.get(row.id),
                "production_progress": progress_map.get(row.id, 0.0),
                "grand_total": _to_decimal(row.grand_total).quantize(Decimal("0.01")),
                "payment_status": row.payment_status,
            }
        )

    return {
        "total_open_orders": total_open_orders,
        "total_open_value": total_open_value.quantize(Decimal("0.01")),
        "orders": orders_payload,
        "by_priority": by_priority,
    }
