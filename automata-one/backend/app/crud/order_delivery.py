from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy import Date, and_, asc, cast, desc
from sqlalchemy.orm import Session

from app.crud import order as order_crud
from app.models.order import Order
from app.models.order_delivery import OrderDelivery


def get_delivery_by_order_id(db: Session, *, order_id: UUID) -> OrderDelivery | None:
    row = (
        db.query(OrderDelivery)
        .join(Order, Order.id == OrderDelivery.order_id)
        .filter(OrderDelivery.order_id == order_id)
        .first()
    )
    return row


def get_or_create_delivery(db: Session, *, order_id: UUID) -> OrderDelivery:
    row = get_delivery_by_order_id(db, order_id=order_id)
    if row is not None:
        return row

    row = OrderDelivery(
        order_id=order_id,
        status="pending",
    )
    db.add(row)
    db.flush()
    return row


def update_delivery(
    db: Session,
    *,
    order: Order,
    data,
    performed_by: UUID,
) -> OrderDelivery:
    delivery = get_or_create_delivery(db, order_id=order.id)
    payload = data.dict(exclude_unset=True)
    old_state = {
        "status": delivery.status,
        "planned_delivery_date": delivery.planned_delivery_date.isoformat() if delivery.planned_delivery_date else None,
        "actual_delivery_date": delivery.actual_delivery_date.isoformat() if delivery.actual_delivery_date else None,
        "delivery_city": delivery.delivery_city,
    }

    if "planned_delivery_date" in payload:
        delivery.planned_delivery_date = payload["planned_delivery_date"]
    if "actual_delivery_date" in payload:
        delivery.actual_delivery_date = payload["actual_delivery_date"]
    if "delivery_address" in payload:
        delivery.delivery_address = payload["delivery_address"]
    if "delivery_city" in payload:
        delivery.delivery_city = payload["delivery_city"]
    if "vehicle_info" in payload:
        delivery.vehicle_info = payload["vehicle_info"]
    if "delivery_notes" in payload:
        delivery.delivery_notes = payload["delivery_notes"]
    if "status" in payload and payload["status"] is not None:
        delivery.status = payload["status"]

    db.add(delivery)
    db.flush()

    order_crud.add_order_history(
        db,
        order_id=order.id,
        action="delivery_updated",
        old_value=old_state.get("status"),
        new_value=delivery.status,
        details={
            "before": old_state,
            "after": {
                "status": delivery.status,
                "planned_delivery_date": (
                    delivery.planned_delivery_date.isoformat() if delivery.planned_delivery_date else None
                ),
                "actual_delivery_date": (
                    delivery.actual_delivery_date.isoformat() if delivery.actual_delivery_date else None
                ),
                "delivery_city": delivery.delivery_city,
            },
        },
        performed_by=performed_by,
    )

    if "status" in payload and payload["status"] is not None and payload["status"] != old_state.get("status"):
        try:
            from app.services import notification as notification_service

            status_map = {
                "scheduled": "delivery_scheduled",
                "in_transit": "delivery_in_transit",
                "delivered": "delivery_completed",
            }
            n_type = status_map.get(payload["status"])
            if n_type:
                notification_service.send_order_notification(
                    db,
                    order=order,
                    notification_type=n_type,
                )
        except Exception:
            pass
    return delivery


def _delivery_list_base_query(db: Session, *, tenant_id: UUID | None = None):
    query = (
        db.query(OrderDelivery)
        .join(Order, Order.id == OrderDelivery.order_id)
    )
    if tenant_id is not None:
        query = query.filter(Order.tenant_id == tenant_id)
    return query


def get_todays_deliveries(db: Session, *, tenant_id: UUID | None = None) -> list[OrderDelivery]:
    today = date.today()
    rows = (
        _delivery_list_base_query(db, tenant_id=tenant_id)
        .filter(cast(OrderDelivery.planned_delivery_date, Date) == today)
        .order_by(asc(OrderDelivery.planned_delivery_date), desc(OrderDelivery.created_at))
        .all()
    )
    return rows


def get_upcoming_deliveries(
    db: Session,
    *,
    days: int = 7,
    tenant_id: UUID | None = None,
) -> list[OrderDelivery]:
    today_start = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    end_ts = today_start + timedelta(days=max(days, 0))

    rows = (
        _delivery_list_base_query(db, tenant_id=tenant_id)
        .filter(
            and_(
                OrderDelivery.planned_delivery_date.isnot(None),
                OrderDelivery.planned_delivery_date >= today_start,
                OrderDelivery.planned_delivery_date <= end_ts,
            )
        )
        .order_by(asc(OrderDelivery.planned_delivery_date), desc(OrderDelivery.created_at))
        .all()
    )
    return rows
