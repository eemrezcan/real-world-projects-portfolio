from __future__ import annotations

from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
from uuid import UUID

from sqlalchemy import and_, desc, func
from sqlalchemy.orm import Session

from app.crud import order as order_crud
from app.models.app_user import AppUser
from app.models.order import Order
from app.models.order_payment import OrderPayment


def _to_decimal(value: object, default: str = "0") -> Decimal:
    if value is None:
        return Decimal(default)
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(default)


def recalculate_payment_status(db: Session, *, order: Order) -> str:
    total_paid = (
        db.query(func.coalesce(func.sum(OrderPayment.amount), 0))
        .filter(
            OrderPayment.order_id == order.id,
            OrderPayment.is_paid == True,  # noqa: E712
        )
        .scalar()
    )
    total_paid_decimal = _to_decimal(total_paid, "0")
    grand_total = _to_decimal(order.grand_total, "0")
    remaining = grand_total - total_paid_decimal
    if remaining < 0:
        remaining = Decimal("0")

    if total_paid_decimal <= 0:
        status = "unpaid"
    elif total_paid_decimal < grand_total:
        status = "partial"
    else:
        status = "paid"

    due_date = order.payment_due_date
    now_ts = datetime.now(timezone.utc)
    if due_date is not None and due_date.tzinfo is None:
        due_date = due_date.replace(tzinfo=timezone.utc)
    if due_date is not None and due_date < now_ts and remaining > 0:
        status = "overdue"

    order.total_paid = total_paid_decimal
    order.remaining_balance = remaining
    order.payment_status = status
    db.add(order)
    db.flush()
    return status


def get_order_payment_by_id(db: Session, *, order_id: UUID, payment_id: UUID) -> OrderPayment | None:
    row = (
        db.query(OrderPayment)
        .filter(
            OrderPayment.id == payment_id,
            OrderPayment.order_id == order_id,
        )
        .first()
    )
    return row


def add_payment(
    db: Session,
    *,
    order: Order,
    data,
    recorded_by: UUID,
) -> OrderPayment:
    if order.status == "cancelled":
        raise ValueError("Cancelled order is read-only")

    row = OrderPayment(
        order_id=order.id,
        amount=data.amount,
        payment_method=data.payment_method,
        payment_date=data.payment_date,
        due_date=data.due_date,
        is_paid=data.is_paid,
        reference_no=data.reference_no,
        notes=data.notes,
        recorded_by=recorded_by,
    )
    db.add(row)
    db.flush()

    if data.due_date is not None and order.payment_due_date is None:
        order.payment_due_date = data.due_date
        db.add(order)
        db.flush()

    recalculate_payment_status(db, order=order)
    order_crud.add_order_history(
        db,
        order_id=order.id,
        action="payment_added",
        old_value=None,
        new_value=str(row.amount),
        details={
            "payment_id": str(row.id),
            "payment_method": row.payment_method,
            "is_paid": row.is_paid,
        },
        performed_by=recorded_by,
    )
    try:
        from app.services import notification as notification_service

        notification_service.send_order_notification(
            db,
            order=order,
            notification_type="payment_received",
        )
    except Exception:
        pass
    return row


def update_payment(
    db: Session,
    *,
    order: Order,
    payment_id: UUID,
    data,
    performed_by: UUID,
) -> OrderPayment:
    if order.status == "cancelled":
        raise ValueError("Cancelled order is read-only")

    row = get_order_payment_by_id(db, order_id=order.id, payment_id=payment_id)
    if row is None:
        raise ValueError("Payment not found")

    payload = data.dict(exclude_unset=True)
    old_amount = row.amount
    for field in ["amount", "payment_method", "payment_date", "due_date", "is_paid", "reference_no", "notes"]:
        if field in payload:
            setattr(row, field, payload[field])
    db.add(row)
    db.flush()

    recalculate_payment_status(db, order=order)
    order_crud.add_order_history(
        db,
        order_id=order.id,
        action="payment_updated",
        old_value=str(old_amount),
        new_value=str(row.amount),
        details={"payment_id": str(row.id)},
        performed_by=performed_by,
    )
    return row


def delete_payment(
    db: Session,
    *,
    order: Order,
    payment_id: UUID,
    performed_by: UUID,
) -> None:
    if order.status == "cancelled":
        raise ValueError("Cancelled order is read-only")
    row = get_order_payment_by_id(db, order_id=order.id, payment_id=payment_id)
    if row is None:
        raise ValueError("Payment not found")

    old_amount = row.amount
    db.delete(row)
    db.flush()
    recalculate_payment_status(db, order=order)
    order_crud.add_order_history(
        db,
        order_id=order.id,
        action="payment_deleted",
        old_value=str(old_amount),
        new_value="0",
        details={"payment_id": str(payment_id)},
        performed_by=performed_by,
    )


def get_order_payments(db: Session, *, order_id: UUID) -> list[OrderPayment]:
    rows = (
        db.query(OrderPayment, AppUser.name.label("recorder_name"))
        .outerjoin(AppUser, AppUser.id == OrderPayment.recorded_by)
        .filter(OrderPayment.order_id == order_id)
        .order_by(desc(OrderPayment.payment_date), desc(OrderPayment.created_at))
        .all()
    )
    out: list[OrderPayment] = []
    for payment, recorder_name in rows:
        setattr(payment, "recorder_name", recorder_name)
        out.append(payment)
    return out


def get_payment_summary(db: Session, *, order: Order) -> dict:
    payments = get_order_payments(db, order_id=order.id)
    recalculate_payment_status(db, order=order)

    now_ts = datetime.now(timezone.utc)
    unpaid_due_rows = (
        db.query(OrderPayment)
        .filter(
            OrderPayment.order_id == order.id,
            OrderPayment.is_paid == False,  # noqa: E712
            OrderPayment.due_date.isnot(None),
        )
        .all()
    )

    next_due_date = None
    overdue_amount = Decimal("0")
    for row in unpaid_due_rows:
        due = row.due_date
        if due is None:
            continue
        if due.tzinfo is None:
            due = due.replace(tzinfo=timezone.utc)
        if next_due_date is None or due < next_due_date:
            next_due_date = due
        if due < now_ts:
            overdue_amount += _to_decimal(row.amount)

    return {
        "grand_total": _to_decimal(order.grand_total),
        "total_paid": _to_decimal(order.total_paid),
        "remaining_balance": _to_decimal(order.remaining_balance),
        "payment_status": order.payment_status,
        "payment_count": len(payments),
        "next_due_date": next_due_date,
        "overdue_amount": overdue_amount,
    }


def get_overdue_orders(db: Session, *, tenant_id: UUID | None = None) -> list[Order]:
    query = db.query(Order).filter(Order.payment_status == "overdue")
    if tenant_id is not None:
        query = query.filter(Order.tenant_id == tenant_id)
    return query.order_by(desc(Order.payment_due_date), desc(Order.created_at)).all()


def get_upcoming_due_payments(
    db: Session,
    *,
    days: int = 30,
    tenant_id: UUID | None = None,
) -> list[OrderPayment]:
    now_ts = datetime.now(timezone.utc)
    end_ts = now_ts + timedelta(days=max(days, 1))

    query = (
        db.query(OrderPayment)
        .join(Order, Order.id == OrderPayment.order_id)
        .filter(
            and_(
                OrderPayment.is_paid == False,  # noqa: E712
                OrderPayment.due_date.isnot(None),
                OrderPayment.due_date >= now_ts,
                OrderPayment.due_date <= end_ts,
            )
        )
        .order_by(OrderPayment.due_date.asc(), OrderPayment.created_at.asc())
    )
    if tenant_id is not None:
        query = query.filter(Order.tenant_id == tenant_id)

    return query.all()


def mark_payment_as_paid(
    db: Session,
    *,
    order: Order,
    payment_id: UUID,
    performed_by: UUID,
) -> OrderPayment:
    if order.status == "cancelled":
        raise ValueError("Cancelled order is read-only")
    row = get_order_payment_by_id(db, order_id=order.id, payment_id=payment_id)
    if row is None:
        raise ValueError("Payment not found")
    row.is_paid = True
    db.add(row)
    db.flush()
    recalculate_payment_status(db, order=order)
    order_crud.add_order_history(
        db,
        order_id=order.id,
        action="payment_marked_paid",
        old_value="false",
        new_value="true",
        details={"payment_id": str(payment_id)},
        performed_by=performed_by,
    )
    return row
