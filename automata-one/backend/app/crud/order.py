from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from math import ceil
from typing import Optional
from uuid import UUID

from sqlalchemy import and_, asc, case, desc, func, or_
from sqlalchemy.orm import Session, joinedload

from app.crud.order_pricing_snapshot import get_latest_pricing_snapshot
from app.models.app_user import AppUser
from app.models.customer import Customer
from app.models.order import Order
from app.models.order_code import OrderCodeLedger, OrderCodeRule
from app.models.order_history import OrderHistory
from app.models.cart import Cart
from app.schemas.order import OrderCodeRuleUpdate


VALID_TRANSITIONS: dict[str, list[str]] = {
    "new": ["approved", "confirmed", "cancelled"],
    "approved": ["confirmed", "cancelled"],
    "confirmed": ["in_production", "cancelled"],
    "in_production": ["produced", "cancelled"],
    "produced": ["ready_for_delivery", "cancelled"],
    "ready_for_delivery": ["in_delivery", "cancelled"],
    "in_delivery": ["delivered", "cancelled"],
    "delivered": [],
    "cancelled": ["approved"],
}


def _to_decimal(value: object, default: str = "0") -> Decimal:
    if value is None:
        return Decimal(default)
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(default)


def _extract_snapshot_financials(snapshot) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    if snapshot is None:
        return Decimal("0"), Decimal("0"), Decimal("0"), Decimal("0.20")

    totals = getattr(snapshot, "totals", None) or {}
    subtotal = _to_decimal(totals.get("subtotal", totals.get("toplam")), "0")
    tax_amount = _to_decimal(totals.get("tax_amount", totals.get("kdv")), "0")
    grand_total = _to_decimal(totals.get("grand_total", totals.get("genelToplam")), "0")
    explicit_tax_rate = totals.get("tax_rate")

    if explicit_tax_rate is not None:
        tax_rate = _to_decimal(explicit_tax_rate, "0.20").quantize(Decimal("0.0001"))
    elif subtotal > 0:
        tax_rate = (tax_amount / subtotal).quantize(Decimal("0.0001"))
    else:
        tax_rate = Decimal("0.20")

    return subtotal, tax_amount, grand_total, tax_rate


def sync_order_financials_from_snapshot(
    db: Session,
    *,
    order: Order,
    snapshot,
) -> Order:
    subtotal, tax_amount, grand_total, tax_rate = _extract_snapshot_financials(snapshot)
    order.pricing_snapshot_id = getattr(snapshot, "id", None)
    order.subtotal = subtotal
    order.tax_rate = tax_rate
    order.tax_amount = tax_amount
    order.grand_total = grand_total
    db.add(order)
    db.flush()

    from app.crud import order_payment as order_payment_crud

    order_payment_crud.recalculate_payment_status(db, order=order)
    return order


def _attach_order_display_fields(order: Order) -> None:
    cart = getattr(order, "cart", None)
    customer = getattr(order, "customer", None)
    tenant = getattr(order, "tenant", None)

    setattr(order, "cart_name", getattr(cart, "cart_name", None))
    setattr(order, "cart_code", getattr(cart, "cart_code", None))
    setattr(order, "customer_name", getattr(customer, "name", None))
    setattr(order, "customer_company", getattr(customer, "company_name", None))
    setattr(order, "tenant_name", getattr(tenant, "name", None))


def _to_progress_float(value: object) -> float | None:
    if value is None:
        return None
    try:
        return round(float(value), 2)
    except (TypeError, ValueError):
        return None


def _attach_order_progress(db: Session, order: Order) -> None:
    _ = db
    setattr(order, "production_progress", _to_progress_float(getattr(order, "production_progress", None)))


def add_order_history(
    db: Session,
    *,
    order_id: UUID,
    action: str,
    performed_by: UUID,
    old_value: str | None = None,
    new_value: str | None = None,
    details: dict | None = None,
) -> OrderHistory:
    row = OrderHistory(
        order_id=order_id,
        action=action,
        old_value=old_value,
        new_value=new_value,
        details=details,
        performed_by=performed_by,
    )
    db.add(row)
    db.flush()
    return row


def get_or_create_order_code_rule(
    db: Session,
    owner_id: UUID,
    *,
    commit: bool = False,
    for_update: bool = False,
) -> OrderCodeRule:
    query = db.query(OrderCodeRule).filter(OrderCodeRule.owner_id == owner_id)
    if for_update:
        query = query.with_for_update()

    rule = query.first()
    if rule is not None:
        return rule

    rule = OrderCodeRule(
        owner_id=owner_id,
        prefix="SIP",
        separator="-",
        start_number=1,
        current_number=0,
        is_active=True,
    )
    db.add(rule)
    db.flush()

    if commit:
        db.commit()
        db.refresh(rule)

    return rule


def _next_available_number_and_code(db: Session, owner_id: UUID, rule: OrderCodeRule) -> tuple[int, str]:
    next_number = max(int(rule.current_number or 0) + 1, int(rule.start_number or 1))

    while True:
        candidate_code = f"{rule.prefix}{rule.separator}{next_number}"

        exists_ledger = (
            db.query(OrderCodeLedger.id)
            .filter(
                OrderCodeLedger.owner_id == owner_id,
                OrderCodeLedger.number == next_number,
            )
            .first()
        )
        exists_order = (
            db.query(Order.id)
            .filter(
                Order.tenant_id == owner_id,
                Order.order_code == candidate_code,
            )
            .first()
        )

        if not exists_ledger and not exists_order:
            return next_number, candidate_code

        next_number += 1


def issue_next_order_code(db: Session, owner_id: UUID) -> str:
    rule = get_or_create_order_code_rule(db, owner_id, for_update=True)

    number, code = _next_available_number_and_code(db, owner_id, rule)

    db.add(OrderCodeLedger(owner_id=owner_id, number=number))
    rule.current_number = number
    db.add(rule)
    db.flush()

    return code


def preview_next_order_code(db: Session, owner_id: UUID) -> tuple[int, str]:
    rule = get_or_create_order_code_rule(db, owner_id)
    return _next_available_number_and_code(db, owner_id, rule)


def update_order_code_rule(
    db: Session,
    *,
    owner_id: UUID,
    data: OrderCodeRuleUpdate,
) -> OrderCodeRule:
    rule = get_or_create_order_code_rule(db, owner_id, for_update=True)

    payload = data.dict(exclude_unset=True)

    if "prefix" in payload and payload["prefix"] is not None:
        rule.prefix = payload["prefix"]
    if "separator" in payload and payload["separator"] is not None:
        rule.separator = payload["separator"]
    if "start_number" in payload and payload["start_number"] is not None:
        rule.start_number = int(payload["start_number"])
        if int(rule.current_number or 0) < rule.start_number - 1:
            rule.current_number = max(rule.start_number - 1, 0)

    if bool(payload.get("reset_sequence", False)):
        effective_start = int(payload.get("start_number", rule.start_number or 1))
        rule.current_number = max(effective_start - 1, 0)

    db.add(rule)
    db.flush()
    return rule


def create_order_from_project(
    db: Session,
    *,
    cart: Cart,
    tenant_id: UUID,
    priority: str = "normal",
    due_date: datetime | None = None,
    notes: str | None = None,
    created_by: UUID,
) -> Order:
    existing = get_order_by_cart_id(db, cart.id)
    if existing is not None:
        return existing

    order_code = issue_next_order_code(db, tenant_id)
    snapshot = get_latest_pricing_snapshot(db, cart_id=cart.id)
    subtotal, tax_amount, grand_total, tax_rate = _extract_snapshot_financials(snapshot)

    order = Order(
        order_code=order_code,
        cart_id=cart.id,
        tenant_id=tenant_id,
        customer_id=cart.customer_id,
        status="approved",
        priority=priority,
        due_date=due_date,
        approval_date=cart.approval_date,
        pricing_snapshot_id=(snapshot.id if snapshot is not None else None),
        subtotal=subtotal,
        discount_total=Decimal("0"),
        tax_rate=tax_rate,
        tax_amount=tax_amount,
        grand_total=grand_total,
        payment_status="unpaid",
        total_paid=Decimal("0"),
        remaining_balance=grand_total,
        payment_due_date=due_date,
        notes=notes,
        production_progress=Decimal("0"),
        current_version=1,
        created_by=created_by,
    )
    db.add(order)
    db.flush()

    add_order_history(
        db,
        order_id=order.id,
        action="created",
        performed_by=created_by,
        details={"source": "cart_approval", "cart_id": str(cart.id)},
    )

    return order


def get_order_by_id(db: Session, order_id: UUID) -> Order | None:
    order = (
        db.query(Order)
        .options(
            joinedload(Order.cart),
            joinedload(Order.customer),
            joinedload(Order.tenant),
        )
        .filter(Order.id == order_id)
        .first()
    )
    if order is not None:
        _attach_order_display_fields(order)
        _attach_order_progress(db, order)
    return order


def get_order_by_cart_id(db: Session, cart_id: UUID) -> Order | None:
    return db.query(Order).filter(Order.cart_id == cart_id).first()


def get_orders_page(
    db: Session,
    tenant_id: UUID | None,
    *,
    page: int = 1,
    limit: int = 20,
    status: str | None = None,
    priority: str | None = None,
    customer_id: UUID | None = None,
    search: str | None = None,
    sort_by: str = "created_at",
    sort_dir: str = "desc",
    due_date_from: datetime | None = None,
    due_date_to: datetime | None = None,
    overdue: bool = False,
) -> tuple[list[Order], int]:
    query = (
        db.query(Order)
        .join(Cart, Cart.id == Order.cart_id)
        .outerjoin(Customer, Customer.id == Order.customer_id)
        .outerjoin(AppUser, AppUser.id == Order.tenant_id)
        .options(
            joinedload(Order.cart),
            joinedload(Order.customer),
            joinedload(Order.tenant),
        )
    )

    if tenant_id is not None:
        query = query.filter(Order.tenant_id == tenant_id)

    if status:
        query = query.filter(Order.status == status)
    if priority:
        query = query.filter(Order.priority == priority)
    if customer_id:
        query = query.filter(Order.customer_id == customer_id)

    if search:
        like_term = f"%{search.strip().lower()}%"
        query = query.filter(
            or_(
                func.lower(Order.order_code).like(like_term),
                func.lower(Cart.cart_name).like(like_term),
                func.lower(Cart.cart_code).like(like_term),
            )
        )

    if due_date_from is not None:
        query = query.filter(Order.due_date >= due_date_from)
    if due_date_to is not None:
        query = query.filter(Order.due_date <= due_date_to)
    if overdue:
        query = query.filter(
            and_(
                Order.due_date.isnot(None),
                Order.due_date < datetime.now(timezone.utc),
                Order.status.notin_(["delivered", "cancelled"]),
            )
        )

    total = query.order_by(None).count()

    priority_rank = case(
        (Order.priority == "critical", 1),
        (Order.priority == "urgent", 2),
        else_=3,
    )

    if sort_by == "priority_due_date":
        query = query.order_by(
            asc(priority_rank),
            asc(Order.due_date).nullslast(),
            desc(Order.created_at),
        )
    elif sort_by == "production_progress":
        progress_sort_expr = Order.production_progress
        if sort_dir == "asc":
            query = query.order_by(
                asc(progress_sort_expr).nullslast(),
                desc(Order.created_at),
            )
        else:
            query = query.order_by(
                desc(progress_sort_expr).nullslast(),
                desc(Order.created_at),
            )
    else:
        sort_map = {
            "created_at": Order.created_at,
            "due_date": Order.due_date,
            "status": Order.status,
            "grand_total": Order.grand_total,
            "priority": priority_rank,
        }
        sort_expr = sort_map.get(sort_by, Order.created_at)

        if sort_by == "due_date":
            if sort_dir == "asc":
                query = query.order_by(asc(Order.due_date).nullslast(), asc(Order.created_at))
            else:
                query = query.order_by(desc(Order.due_date).nullslast(), desc(Order.created_at))
        else:
            if sort_dir == "asc":
                query = query.order_by(asc(sort_expr), asc(Order.created_at))
            else:
                query = query.order_by(desc(sort_expr), desc(Order.created_at))

    rows = query.offset((page - 1) * limit).limit(limit).all()

    items: list[Order] = []
    for row in rows:
        _attach_order_display_fields(row)
        setattr(row, "production_progress", _to_progress_float(getattr(row, "production_progress", None)))
        items.append(row)

    return items, total


def update_order(
    db: Session,
    *,
    order: Order,
    priority: str | None,
    due_date: datetime | None,
    notes: str | None,
    performed_by: UUID,
) -> Order:
    changes: list[tuple[str, str | None, str | None]] = []

    if priority is not None and priority != order.priority:
        changes.append(("priority_changed", str(order.priority), str(priority)))
        order.priority = priority

    if due_date is not None and due_date != order.due_date:
        old_val = order.due_date.isoformat() if order.due_date else None
        new_val = due_date.isoformat() if due_date else None
        changes.append(("due_date_changed", old_val, new_val))
        order.due_date = due_date

    if notes is not None and notes != order.notes:
        changes.append(("notes_changed", order.notes, notes))
        order.notes = notes

    db.add(order)
    db.flush()

    for action, old_value, new_value in changes:
        add_order_history(
            db,
            order_id=order.id,
            action=action,
            performed_by=performed_by,
            old_value=old_value,
            new_value=new_value,
        )

    return order


def change_order_status(db: Session, *, order: Order, new_status: str, performed_by: UUID) -> Order:
    old_status = str(order.status)
    if new_status == old_status:
        return order

    allowed = VALID_TRANSITIONS.get(old_status, [])
    if new_status not in allowed:
        raise ValueError(f"Invalid status transition: {old_status} -> {new_status}")

    order.status = new_status
    if new_status == "cancelled" and order.cancellation_date is None:
        order.cancellation_date = datetime.now(timezone.utc)
    elif old_status == "cancelled" and new_status != "cancelled":
        order.cancellation_date = None
        order.cancellation_reason = None

    db.add(order)
    db.flush()

    add_order_history(
        db,
        order_id=order.id,
        action="status_changed",
        performed_by=performed_by,
        old_value=old_status,
        new_value=new_status,
    )
    try:
        from app.services import notification as notification_service

        notification_service.send_order_notification(
            db,
            order=order,
            notification_type="order_status_changed",
            extra_context={"old_status": old_status, "new_status": new_status},
        )
        if new_status == "confirmed":
            notification_service.send_order_notification(
                db,
                order=order,
                notification_type="order_confirmed",
                extra_context={"old_status": old_status, "new_status": new_status},
            )
    except Exception:
        pass
    return order


def force_cancel_order(
    db: Session,
    *,
    order: Order,
    reason: str | None,
    reason_code: str,
    performed_by: UUID,
    client_request_id: str | None = None,
) -> Order:
    reason_text = (reason or "").strip()

    if order.status == "delivered":
        raise ValueError("Delivered order cannot be cancelled")

    old_status = str(order.status)
    old_reason = order.cancellation_reason

    order.status = "cancelled"
    if order.cancellation_date is None:
        order.cancellation_date = datetime.now(timezone.utc)
    order.cancellation_reason = reason_text

    db.add(order)
    db.flush()

    if old_status != "cancelled" or old_reason != reason_text:
        details = {"reason_code": reason_code}
        if reason_text:
            details["reason_text"] = reason_text
        if client_request_id:
            details["client_request_id"] = client_request_id
        add_order_history(
            db,
            order_id=order.id,
            action="cancelled",
            performed_by=performed_by,
            old_value=old_status,
            new_value="cancelled",
            details=details,
        )

    return order


def get_order_history(
    db: Session,
    *,
    order_id: UUID,
    page: int = 1,
    limit: int = 50,
) -> tuple[list[OrderHistory], int]:
    query = (
        db.query(OrderHistory, AppUser.name.label("performer_name"))
        .outerjoin(AppUser, AppUser.id == OrderHistory.performed_by)
        .filter(OrderHistory.order_id == order_id)
    )

    total = query.order_by(None).count()
    rows = (
        query.order_by(desc(OrderHistory.performed_at), desc(OrderHistory.id))
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )

    items: list[OrderHistory] = []
    for row, performer_name in rows:
        setattr(row, "performer_name", performer_name)
        items.append(row)

    return items, total


def build_page_meta(*, total: int, page: int, limit: int) -> dict:
    total_pages = ceil(total / limit) if total > 0 else 0
    return {
        "total": total,
        "page": page,
        "limit": limit,
        "total_pages": total_pages,
        "has_next": (page < total_pages) if total_pages > 0 else False,
        "has_prev": (page > 1) and (total_pages > 0),
    }


def ensure_order_access(order: Order | None, *, current_user: AppUser) -> Order:
    if order is None:
        raise ValueError("Order not found")
    if current_user.role == "admin":
        return order
    if order.tenant_id != current_user.id:
        raise ValueError("Order not found")
    return order
