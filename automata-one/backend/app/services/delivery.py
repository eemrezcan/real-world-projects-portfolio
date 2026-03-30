from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy.orm import Session

from app.crud import order as order_crud
from app.models.customer import Customer
from app.models.order import Order
from app.models.order_delivery import OrderDelivery


DELIVERY_STATUS_TRANSITIONS: dict[str, set[str]] = {
    "pending": {"scheduled", "cancelled"},
    "scheduled": {"in_transit", "cancelled"},
    "in_transit": {"delivered", "cancelled"},
    "delivered": set(),
    "cancelled": set(),
}


def auto_populate_delivery_address(
    db: Session,
    *,
    order: Order,
    delivery: OrderDelivery,
) -> None:
    customer = order.customer
    if customer is None and order.customer_id is not None:
        customer = db.query(Customer).filter(Customer.id == order.customer_id).first()
    if customer is None:
        return
    if not delivery.delivery_address:
        if customer.address:
            delivery.delivery_address = customer.address
        elif customer.city:
            delivery.delivery_address = customer.city
    if not delivery.delivery_city and customer.city:
        delivery.delivery_city = customer.city
    db.add(delivery)
    db.flush()


def update_delivery_status(
    db: Session,
    *,
    order: Order,
    delivery: OrderDelivery,
    new_status: str,
    performed_by: UUID,
) -> OrderDelivery:
    old_status = str(delivery.status)
    if new_status != old_status:
        allowed = DELIVERY_STATUS_TRANSITIONS.get(old_status, set())
        if new_status not in allowed:
            raise ValueError(f"Invalid delivery status transition: {old_status} -> {new_status}")

    delivery.status = new_status
    if new_status == "delivered":
        delivery.actual_delivery_date = datetime.now(timezone.utc)
        if order.status != "delivered":
            old_order_status = str(order.status)
            order.status = "delivered"
            db.add(order)
            db.flush()
            order_crud.add_order_history(
                db,
                order_id=order.id,
                action="status_changed",
                old_value=old_order_status,
                new_value="delivered",
                performed_by=performed_by,
            )

    db.add(delivery)
    db.flush()

    order_crud.add_order_history(
        db,
        order_id=order.id,
        action="delivery_status_changed",
        old_value=old_status,
        new_value=new_status,
        details={"delivery_id": str(delivery.id)},
        performed_by=performed_by,
    )
    try:
        from app.services import notification as notification_service

        status_map = {
            "scheduled": "delivery_scheduled",
            "in_transit": "delivery_in_transit",
            "delivered": "delivery_completed",
        }
        n_type = status_map.get(new_status)
        if n_type:
            notification_service.send_order_notification(
                db,
                order=order,
                notification_type=n_type,
            )
    except Exception:
        pass
    return delivery
