from __future__ import annotations

from datetime import datetime
from math import ceil
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin
from app.core.security import get_current_user
from app.crud import change_order as change_order_crud
from app.crud import order as order_crud
from app.crud import order_delivery as order_delivery_crud
from app.crud import order_discount as order_discount_crud
from app.crud import order_note as order_note_crud
from app.crud import order_payment as order_payment_crud
from app.crud import order_version as order_version_crud
from app.crud import production_stage as production_stage_crud
from app.db.session import get_db
from app.models.app_user import AppUser
from app.models.order_pricing_snapshot import OrderPricingSnapshot
from app.schemas.activity import ActivityItemOut, ActivityPageOut
from app.schemas.customer import CustomerOut
from app.schemas.order_delivery import (
    OrderDeliveryOut,
    OrderDeliveryStatusUpdate,
    OrderDeliveryUpdate,
    ProductStockReturnRequest,
    StockReturnOut,
    StockReturnRequest,
)
from app.schemas.order import (
    AdminOrderDetailOut,
    DealerOrderDetailOut,
    AdminOrderProductSummaryOut,
    NextOrderCodeOut,
    OrderCancelIn,
    OrderCodeRuleOut,
    OrderCodeRuleUpdate,
    OrderHistoryOut,
    OrderHistoryPageOut,
    OrderLifecycleResponse,
    OrderListOut,
    OrderOut,
    OrderPageOut,
    OrderReactivateRequest,
    OrderStatusUpdate,
    OrderUpdate,
)
from app.schemas.order_discount import OrderDiscountCreate, OrderDiscountListOut, OrderDiscountOut
from app.schemas.order_note import (
    OrderCustomerNoteOut,
    OrderCustomerNotePageOut,
    OrderNoteCreate,
    OrderNoteOut,
    OrderNotePageOut,
    OrderNoteUpdate,
)
from app.schemas.order_payment import (
    OrderCostAnalysis,
    OrderPaymentCreate,
    OrderPaymentOut,
    OrderPaymentSummary,
    OrderPaymentUpdate,
)
from app.schemas.order_version import (
    ChangeOrderCreateIn,
    ChangeOrderOut,
    ChangeOrderPageOut,
    ChangeOrderReviewIn,
    OrderVersionCompareOut,
    OrderVersionOut,
    OrderVersionPageOut,
)
from app.schemas.production_stage import (
    OrderProductionBulkUpdateIn,
    OrderProductionDatesUpdate,
    OrderProductionProgressOut,
    OrderProductionStageOut,
    OrderProductionStageUpdate,
)
from app.schemas.user import DealerOut
from app.services import order as order_service
from app.services.activity import get_merged_activities
from app.services import production as production_service
from app.services import finance as finance_service
from app.services import delivery as delivery_service
from app.services import inventory as inventory_service
from app.services.cart_view import (
    build_admin_order_project_detail_out,
    build_dealer_order_project_detail_out,
    build_snapshot_order_admin_diagnostics,
    build_snapshot_order_detail_payload,
)

router = APIRouter(prefix="/api/orders", tags=["Orders"])


def _raise_order_not_found() -> None:
    raise HTTPException(status_code=404, detail="Order not found")


def _raise_role_access_denied_http(order_id: UUID | None = None) -> HTTPException:
    return HTTPException(
        status_code=403,
        detail={
            "error_code": "ROLE_ACCESS_DENIED",
            "message": "Order access denied.",
            "details": {"order_id": str(order_id)} if order_id is not None else {},
            "retryable": False,
        },
    )


def _raise_order_domain_http_error(
    *,
    status_code: int,
    error_code: str,
    message: str,
    details: dict | None = None,
    retryable: bool = False,
) -> None:
    raise HTTPException(
        status_code=status_code,
        detail={
            "error_code": error_code,
            "message": message,
            "details": details or {},
            "retryable": retryable,
        },
    )


def _to_order_out(order_obj) -> OrderOut:
    return OrderOut.from_orm(order_obj)


def _to_order_list_out(order_obj) -> OrderListOut:
    return OrderListOut.from_orm(order_obj)


def _to_order_lifecycle_response(
    order_obj,
    *,
    snapshot_version_id: str,
    message: str,
) -> OrderLifecycleResponse:
    return OrderLifecycleResponse(
        order_id=order_obj.id,
        status=order_obj.status,
        snapshot_version_id=snapshot_version_id,
        message=message,
    )


def _to_delivery_out(delivery_obj) -> OrderDeliveryOut:
    return OrderDeliveryOut.from_orm(delivery_obj)


def _get_order_pricing_snapshot(db: Session, order_obj) -> OrderPricingSnapshot | None:
    if order_obj.pricing_snapshot_id is None:
        return None
    return (
        db.query(OrderPricingSnapshot)
        .filter(OrderPricingSnapshot.id == order_obj.pricing_snapshot_id)
        .first()
    )


def _build_activity_items(
    db: Session,
    *,
    order_id: UUID,
    cart_id: UUID,
    limit: int = 100,
) -> list[ActivityItemOut]:
    activities, _ = get_merged_activities(
        db,
        order_id=order_id,
        cart_id=cart_id,
        page=1,
        limit=limit,
    )
    return [ActivityItemOut.from_orm(item) for item in activities]


def _ensure_order_open_for_production(order_obj) -> None:
    if order_obj.status in {"delivered", "cancelled"}:
        raise HTTPException(status_code=409, detail="Production updates are not allowed for delivered/cancelled orders")


def _ensure_order_not_cancelled_for_write(order_obj) -> None:
    if order_obj.status == "cancelled":
        raise HTTPException(status_code=409, detail="Cancelled order is read-only")


def _get_order_with_access(db: Session, order_id: UUID, current_user: AppUser):
    order = order_crud.get_order_by_id(db, order_id)
    try:
        return order_crud.ensure_order_access(order, current_user=current_user)
    except ValueError:
        _raise_order_not_found()


def _require_order_role(current_user: AppUser, *, allowed_roles: set[str], order_id: UUID) -> None:
    if current_user.role not in allowed_roles:
        raise _raise_role_access_denied_http(order_id)


def _get_frozen_snapshot_detail_payload(db: Session, *, order_id: UUID):
    row = order_version_crud.get_baseline_order_version(db, order_id=order_id)
    if row is None:
        _raise_order_domain_http_error(
            status_code=409,
            error_code="ORDER_SNAPSHOT_UNAVAILABLE",
            message="Frozen order snapshot is unavailable.",
            details={"order_id": str(order_id)},
        )
    try:
        payload = build_snapshot_order_detail_payload(row)
    except ValueError:
        _raise_order_domain_http_error(
            status_code=409,
            error_code="ORDER_SNAPSHOT_UNAVAILABLE",
            message="Frozen order snapshot is unavailable.",
            details={"order_id": str(order_id)},
        )
    return row, payload


def _raise_order_conflict_from_value_error(exc: ValueError, *, order, requested_action: str) -> None:
    code = str(exc)
    if code == "ORDER_STATE_CONFLICT":
        _raise_order_domain_http_error(
            status_code=409,
            error_code="ORDER_STATE_CONFLICT",
            message="Lifecycle action is not valid for the current order state.",
            details={
                "order_id": str(order.id),
                "current_status": str(order.status),
                "requested_action": requested_action,
            },
        )
    if code == "ORDER_SNAPSHOT_UNAVAILABLE":
        _raise_order_domain_http_error(
            status_code=409,
            error_code="ORDER_SNAPSHOT_UNAVAILABLE",
            message="Frozen order snapshot is unavailable.",
            details={
                "order_id": str(order.id),
                "requested_action": requested_action,
            },
        )
    raise HTTPException(status_code=400, detail=code)


@router.get("/me/order-code", response_model=OrderCodeRuleOut)
def get_my_order_code_rule(
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    row = order_crud.get_or_create_order_code_rule(db, current_user.id, commit=True)
    return OrderCodeRuleOut.from_orm(row)


@router.put("/me/order-code", response_model=OrderCodeRuleOut)
def update_my_order_code_rule(
    payload: OrderCodeRuleUpdate,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    row = order_crud.update_order_code_rule(db, owner_id=current_user.id, data=payload)
    db.commit()
    db.refresh(row)
    return OrderCodeRuleOut.from_orm(row)


@router.get("/me/order-code/preview", response_model=NextOrderCodeOut)
def preview_my_next_order_code(
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    number, code = order_crud.preview_next_order_code(db, current_user.id)
    return NextOrderCodeOut(next_number=number, next_code=code)


@router.get("", response_model=OrderPageOut)
def list_orders(
    status: str | None = Query(default=None),
    priority: str | None = Query(default=None),
    customer_id: UUID | None = Query(default=None),
    search: str | None = Query(default=None, min_length=1),
    sort_by: str = Query(default="created_at"),
    sort_dir: str = Query(default="desc"),
    overdue: bool = Query(default=False),
    due_date_from: datetime | None = Query(default=None),
    due_date_to: datetime | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    tenant_id = None if current_user.role == "admin" else current_user.id
    if due_date_from and due_date_to and due_date_from > due_date_to:
        raise HTTPException(status_code=400, detail="due_date_from cannot be greater than due_date_to")

    items, total = order_crud.get_orders_page(
        db,
        tenant_id,
        page=page,
        limit=limit,
        status=status,
        priority=priority,
        customer_id=customer_id,
        search=search,
        sort_by=sort_by,
        sort_dir=sort_dir,
        due_date_from=due_date_from,
        due_date_to=due_date_to,
        overdue=overdue,
    )

    total_pages = ceil(total / limit) if total > 0 else 0
    return OrderPageOut(
        items=[_to_order_list_out(item) for item in items],
        total=total,
        page=page,
        limit=limit,
        total_pages=total_pages,
        has_next=(page < total_pages) if total_pages > 0 else False,
        has_prev=(page > 1) and (total_pages > 0),
    )


@router.get("/deliveries/today", response_model=list[OrderDeliveryOut])
def get_todays_deliveries(
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    tenant_id = None if current_user.role == "admin" else current_user.id
    rows = order_delivery_crud.get_todays_deliveries(db, tenant_id=tenant_id)
    return [_to_delivery_out(row) for row in rows]


@router.get("/deliveries/upcoming", response_model=list[OrderDeliveryOut])
def get_upcoming_deliveries(
    days: int = Query(default=7, ge=1, le=90),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    tenant_id = None if current_user.role == "admin" else current_user.id
    rows = order_delivery_crud.get_upcoming_deliveries(db, days=days, tenant_id=tenant_id)
    return [_to_delivery_out(row) for row in rows]


@router.get("/payments/overdue", response_model=list[OrderListOut])
def get_overdue_order_payments(
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    tenant_id = None if current_user.role == "admin" else current_user.id
    rows = order_payment_crud.get_overdue_orders(db, tenant_id=tenant_id)
    return [OrderListOut.from_orm(row) for row in rows]


@router.get("/payments/upcoming", response_model=list[OrderPaymentOut])
def get_upcoming_due_payments(
    days: int = Query(default=30, ge=1, le=180),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    tenant_id = None if current_user.role == "admin" else current_user.id
    rows = order_payment_crud.get_upcoming_due_payments(db, days=days, tenant_id=tenant_id)
    return [OrderPaymentOut.from_orm(row) for row in rows]


@router.get("/{order_id}", response_model=OrderOut)
def get_order_detail(
    order_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    order = _get_order_with_access(db, order_id, current_user)
    return _to_order_out(order)


@router.get("/{order_id}/activities", response_model=ActivityPageOut)
def list_order_activities(
    order_id: UUID,
    page: int = Query(1, ge=1),
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    order = _get_order_with_access(db, order_id, current_user)
    cart = getattr(order, "cart", None)
    if cart is None:
        raise HTTPException(status_code=404, detail="Cart not found")

    activities, total = get_merged_activities(
        db,
        order_id=order.id,
        cart_id=cart.id,
        page=page,
        limit=limit,
    )
    total_pages = ceil(total / limit) if total > 0 else 0
    return ActivityPageOut(
        items=[ActivityItemOut.from_orm(item) for item in activities],
        total=total,
        page=page,
        limit=limit,
        total_pages=total_pages,
        has_next=(page < total_pages) if total_pages > 0 else False,
        has_prev=(page > 1) and (total_pages > 0),
    )


@router.get("/{order_id}/dealer-detail", response_model=DealerOrderDetailOut)
def get_dealer_order_detail(
    order_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _require_order_role(current_user, allowed_roles={"dealer"}, order_id=order_id)
    order = _get_order_with_access(db, order_id, current_user)
    _, snapshot_payload = _get_frozen_snapshot_detail_payload(db, order_id=order.id)

    return DealerOrderDetailOut(
        order=_to_order_out(order),
        **snapshot_payload,
        activities=_build_activity_items(
            db,
            order_id=order.id,
            cart_id=order.cart_id,
        ),
        pdf_available=True,
    )


@router.get("/{order_id}/admin-detail", response_model=AdminOrderDetailOut)
def get_admin_order_detail(
    order_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _require_order_role(current_user, allowed_roles={"admin"}, order_id=order_id)
    order = _get_order_with_access(db, order_id, current_user)
    frozen_snapshot, snapshot_payload = _get_frozen_snapshot_detail_payload(db, order_id=order.id)

    payments = order_payment_crud.get_order_payments(db, order_id=order.id)
    payment_summary = order_payment_crud.get_payment_summary(db, order=order)
    delivery = order_delivery_crud.get_delivery_by_order_id(db, order_id=order.id)
    production_rows = production_stage_crud.get_order_stages(db, order.id)
    production_progress = production_service.check_production_progress(db, order.id)
    cost_analysis = finance_service.get_order_cost_analysis(db, order=order)
    reason_code_history = order_service.get_order_reason_code_history(db, order_id=order.id)
    diagnostics = build_snapshot_order_admin_diagnostics(
        frozen_snapshot,
        reason_code_history=reason_code_history,
    )

    response = AdminOrderDetailOut(
        order=_to_order_out(order),
        **snapshot_payload,
        customer=(
            CustomerOut.from_orm(order.customer)
            if getattr(order, "customer", None) is not None
            else None
        ),
        dealer=DealerOut.from_orm(order.tenant) if getattr(order, "tenant", None) is not None else None,
        product_summary=AdminOrderProductSummaryOut(
            **order_service.calculate_order_product_summary_from_snapshot(
                snapshot_payload.get("items_snapshot")
            )
        ),
        payment_summary=OrderPaymentSummary(**payment_summary),
        payments=[OrderPaymentOut.from_orm(row) for row in payments],
        delivery=_to_delivery_out(delivery) if delivery is not None else None,
        production_stages=[OrderProductionStageOut.from_orm(row) for row in production_rows],
        production_progress=OrderProductionProgressOut(**production_progress),
        cost_analysis=OrderCostAnalysis(**cost_analysis),
        **diagnostics,
        activities=_build_activity_items(
            db,
            order_id=order.id,
            cart_id=order.cart_id,
        ),
        pdf_available=True,
    )
    return response


@router.put("/{order_id}", response_model=OrderOut)
def update_order(
    order_id: UUID,
    payload: OrderUpdate,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    order = _get_order_with_access(db, order_id, current_user)
    _ensure_order_not_cancelled_for_write(order)

    updated = order_crud.update_order(
        db,
        order=order,
        priority=payload.priority,
        due_date=payload.due_date,
        notes=payload.notes,
        performed_by=current_user.id,
    )
    db.commit()

    refreshed = order_crud.get_order_by_id(db, updated.id)
    if refreshed is None:
        _raise_order_not_found()
    return _to_order_out(refreshed)


@router.put("/{order_id}/status", response_model=OrderOut)
def update_order_status(
    order_id: UUID,
    payload: OrderStatusUpdate,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _require_order_role(current_user, allowed_roles={"admin"}, order_id=order_id)
    order = _get_order_with_access(db, order_id, current_user)
    if payload.status in {"approved", "cancelled"}:
        _raise_order_domain_http_error(
            status_code=409,
            error_code="ORDER_STATE_CONFLICT",
            message="Use explicit cancel/reactivate lifecycle endpoints for this transition.",
            details={
                "order_id": str(order.id),
                "current_status": str(order.status),
                "requested_action": "generic_status_update",
                "requested_status": payload.status,
            },
        )
    _ensure_order_not_cancelled_for_write(order)

    try:
        updated = order_crud.change_order_status(
            db,
            order=order,
            new_status=payload.status,
            performed_by=current_user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    db.commit()
    refreshed = order_crud.get_order_by_id(db, updated.id)
    if refreshed is None:
        _raise_order_not_found()
    return _to_order_out(refreshed)


@router.post("/{order_id}/cancel", response_model=OrderLifecycleResponse)
def cancel_order(
    order_id: UUID,
    payload: OrderCancelIn,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    order = _get_order_with_access(db, order_id, current_user)
    if current_user.role not in {"dealer", "admin"}:
        raise _raise_role_access_denied_http(order_id)

    effective_reason_code = payload.reason_code
    if current_user.role == "admin":
        effective_reason_code = effective_reason_code or "ADMIN_DIRECT"
        if effective_reason_code != "ADMIN_DIRECT":
            raise _raise_role_access_denied_http(order_id)
    else:
        effective_reason_code = effective_reason_code or "DEALER_REQUEST"
        if effective_reason_code != "DEALER_REQUEST":
            raise _raise_role_access_denied_http(order_id)

    try:
        updated, snapshot_version_id, message = order_service.cancel_order(
            db,
            order=order,
            reason_code=effective_reason_code,
            reason_text=payload.reason_text,
            performed_by=current_user.id,
            revert_stock=payload.revert_stock,
            client_request_id=payload.client_request_id,
        )
    except ValueError as exc:
        _raise_order_conflict_from_value_error(exc, order=order, requested_action="cancel")

    db.commit()

    refreshed = order_crud.get_order_by_id(db, updated.id)
    if refreshed is None:
        _raise_order_not_found()
    return _to_order_lifecycle_response(
        refreshed,
        snapshot_version_id=snapshot_version_id,
        message=message,
    )


@router.post("/{order_id}/reactivate", response_model=OrderLifecycleResponse)
def reactivate_order(
    order_id: UUID,
    payload: OrderReactivateRequest,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _require_order_role(current_user, allowed_roles={"admin"}, order_id=order_id)
    order = _get_order_with_access(db, order_id, current_user)

    try:
        updated, snapshot_version_id, message = order_service.reactivate_order(
            db,
            order=order,
            restore_snapshot_version_id=payload.restore_snapshot_version_id,
            performed_by=current_user.id,
            reason_text=payload.reason_text,
            client_request_id=payload.client_request_id,
        )
    except ValueError as exc:
        _raise_order_conflict_from_value_error(exc, order=order, requested_action="reactivate")

    db.commit()

    refreshed = order_crud.get_order_by_id(db, updated.id)
    if refreshed is None:
        _raise_order_not_found()
    return _to_order_lifecycle_response(
        refreshed,
        snapshot_version_id=snapshot_version_id,
        message=message,
    )


@router.get("/{order_id}/delivery", response_model=OrderDeliveryOut)
def get_order_delivery(
    order_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    order = _get_order_with_access(db, order_id, current_user)
    row = order_delivery_crud.get_or_create_delivery(db, order_id=order.id)
    db.commit()
    return _to_delivery_out(row)


@router.put("/{order_id}/delivery", response_model=OrderDeliveryOut)
def update_order_delivery(
    order_id: UUID,
    payload: OrderDeliveryUpdate,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    order = _get_order_with_access(db, order_id, current_user)
    _ensure_order_not_cancelled_for_write(order)
    row = order_delivery_crud.update_delivery(
        db,
        order=order,
        data=payload,
        performed_by=current_user.id,
    )
    db.commit()
    db.refresh(row)
    return _to_delivery_out(row)


@router.put("/{order_id}/delivery/status", response_model=OrderDeliveryOut)
def update_order_delivery_status(
    order_id: UUID,
    payload: OrderDeliveryStatusUpdate,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    order = _get_order_with_access(db, order_id, current_user)
    _ensure_order_not_cancelled_for_write(order)
    delivery = order_delivery_crud.get_or_create_delivery(db, order_id=order.id)

    try:
        updated = delivery_service.update_delivery_status(
            db,
            order=order,
            delivery=delivery,
            new_status=payload.status,
            performed_by=current_user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    db.commit()
    db.refresh(updated)
    return _to_delivery_out(updated)


@router.post("/{order_id}/stock-return", response_model=StockReturnOut)
def create_order_stock_return(
    order_id: UUID,
    payload: StockReturnRequest,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    order = _get_order_with_access(db, order_id, current_user)
    _ensure_order_not_cancelled_for_write(order)

    try:
        movements, skipped_count = inventory_service.restore_stock_on_return(
            db,
            order=order,
            returned_items=[item.dict() for item in payload.items],
            reason="order_return",
            performed_by=current_user.id,
            general_notes=payload.general_notes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    db.commit()
    return StockReturnOut(movement_count=len(movements), skipped_count=skipped_count)


@router.post("/{order_id}/stock-return/product", response_model=StockReturnOut)
def create_order_product_stock_return(
    order_id: UUID,
    payload: ProductStockReturnRequest,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    order = _get_order_with_access(db, order_id, current_user)
    _ensure_order_not_cancelled_for_write(order)

    try:
        returned_item = inventory_service.build_product_stock_return_item(
            db,
            order=order,
            cart_product_id=payload.cart_product_id,
            quantity=payload.quantity,
            return_reason=payload.return_reason,
        )
        movements, skipped_count = inventory_service.restore_stock_on_return(
            db,
            order=order,
            returned_items=[returned_item],
            reason="order_return",
            performed_by=current_user.id,
            general_notes=payload.general_notes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    db.commit()
    return StockReturnOut(movement_count=len(movements), skipped_count=skipped_count)


@router.get("/{order_id}/notes", response_model=OrderNotePageOut)
def list_order_notes(
    order_id: UUID,
    visibility: str | None = Query(default=None, pattern="^(internal|customer)$"),
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _get_order_with_access(db, order_id, current_user)
    rows, total = order_note_crud.get_order_notes(
        db,
        order_id=order_id,
        visibility=visibility,
        page=page,
        limit=limit,
    )
    meta = order_crud.build_page_meta(total=total, page=page, limit=limit)
    return OrderNotePageOut(
        items=[OrderNoteOut.from_orm(row) for row in rows],
        **meta,
    )


@router.get("/{order_id}/notes/customer-feed", response_model=OrderCustomerNotePageOut)
def list_customer_visible_order_notes(
    order_id: UUID,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _get_order_with_access(db, order_id, current_user)
    rows, total = order_note_crud.get_order_notes(
        db,
        order_id=order_id,
        visibility="customer",
        page=page,
        limit=limit,
    )
    meta = order_crud.build_page_meta(total=total, page=page, limit=limit)
    return OrderCustomerNotePageOut(
        items=[OrderCustomerNoteOut.from_orm(row) for row in rows],
        **meta,
    )


@router.post("/{order_id}/notes", response_model=OrderNoteOut, status_code=201)
def add_order_note(
    order_id: UUID,
    payload: OrderNoteCreate,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    order = _get_order_with_access(db, order_id, current_user)
    row = order_note_crud.add_note(
        db,
        order=order,
        data=payload,
        created_by=current_user.id,
    )
    db.commit()
    db.refresh(row)
    return OrderNoteOut.from_orm(row)


@router.put("/{order_id}/notes/{note_id}", response_model=OrderNoteOut)
def update_order_note(
    order_id: UUID,
    note_id: UUID,
    payload: OrderNoteUpdate,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    order = _get_order_with_access(db, order_id, current_user)
    try:
        row = order_note_crud.update_note(
            db,
            order=order,
            note_id=note_id,
            data=payload,
            actor=current_user,
        )
    except ValueError as exc:
        detail = str(exc)
        lower = detail.lower()
        if "not found" in lower:
            raise HTTPException(status_code=404, detail=detail)
        if "forbidden" in lower:
            raise HTTPException(status_code=403, detail=detail)
        raise HTTPException(status_code=400, detail=detail)
    db.commit()
    db.refresh(row)
    return OrderNoteOut.from_orm(row)


@router.delete("/{order_id}/notes/{note_id}", status_code=204)
def delete_order_note(
    order_id: UUID,
    note_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    order = _get_order_with_access(db, order_id, current_user)
    try:
        order_note_crud.delete_note(
            db,
            order=order,
            note_id=note_id,
            actor=current_user,
        )
    except ValueError as exc:
        detail = str(exc)
        lower = detail.lower()
        if "not found" in lower:
            raise HTTPException(status_code=404, detail=detail)
        if "forbidden" in lower:
            raise HTTPException(status_code=403, detail=detail)
        raise HTTPException(status_code=400, detail=detail)
    db.commit()
    return None


@router.get("/{order_id}/payments", response_model=list[OrderPaymentOut])
def list_order_payments(
    order_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _get_order_with_access(db, order_id, current_user)
    rows = order_payment_crud.get_order_payments(db, order_id=order_id)
    return [OrderPaymentOut.from_orm(row) for row in rows]


@router.post("/{order_id}/payments", response_model=OrderPaymentOut, status_code=201)
def add_order_payment(
    order_id: UUID,
    payload: OrderPaymentCreate,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    order = _get_order_with_access(db, order_id, current_user)
    try:
        row = order_payment_crud.add_payment(
            db,
            order=order,
            data=payload,
            recorded_by=current_user.id,
        )
    except ValueError as exc:
        detail = str(exc)
        status_code = 409 if "read-only" in detail.lower() else 400
        raise HTTPException(status_code=status_code, detail=detail)

    db.commit()
    db.refresh(row)
    return OrderPaymentOut.from_orm(row)


@router.get("/{order_id}/payments/summary", response_model=OrderPaymentSummary)
def get_order_payment_summary(
    order_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    order = _get_order_with_access(db, order_id, current_user)
    data = order_payment_crud.get_payment_summary(db, order=order)
    db.commit()
    return OrderPaymentSummary(**data)


@router.put("/{order_id}/payments/{payment_id}/mark-paid", response_model=OrderPaymentOut)
def mark_order_payment_paid(
    order_id: UUID,
    payment_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    order = _get_order_with_access(db, order_id, current_user)
    try:
        row = order_payment_crud.mark_payment_as_paid(
            db,
            order=order,
            payment_id=payment_id,
            performed_by=current_user.id,
        )
    except ValueError as exc:
        detail = str(exc)
        lower = detail.lower()
        if "not found" in lower:
            raise HTTPException(status_code=404, detail=detail)
        status_code = 409 if "read-only" in lower else 400
        raise HTTPException(status_code=status_code, detail=detail)
    db.commit()
    db.refresh(row)
    return OrderPaymentOut.from_orm(row)


@router.put("/{order_id}/payments/{payment_id}", response_model=OrderPaymentOut)
def update_order_payment(
    order_id: UUID,
    payment_id: UUID,
    payload: OrderPaymentUpdate,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    order = _get_order_with_access(db, order_id, current_user)
    try:
        row = order_payment_crud.update_payment(
            db,
            order=order,
            payment_id=payment_id,
            data=payload,
            performed_by=current_user.id,
        )
    except ValueError as exc:
        detail = str(exc)
        lower = detail.lower()
        if "not found" in lower:
            raise HTTPException(status_code=404, detail=detail)
        status_code = 409 if "read-only" in lower else 400
        raise HTTPException(status_code=status_code, detail=detail)

    db.commit()
    db.refresh(row)
    return OrderPaymentOut.from_orm(row)


@router.delete("/{order_id}/payments/{payment_id}", status_code=204)
def delete_order_payment(
    order_id: UUID,
    payment_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    order = _get_order_with_access(db, order_id, current_user)
    try:
        order_payment_crud.delete_payment(
            db,
            order=order,
            payment_id=payment_id,
            performed_by=current_user.id,
        )
    except ValueError as exc:
        detail = str(exc)
        lower = detail.lower()
        if "not found" in lower:
            raise HTTPException(status_code=404, detail=detail)
        status_code = 409 if "read-only" in lower else 400
        raise HTTPException(status_code=status_code, detail=detail)
    db.commit()
    return None


@router.get("/{order_id}/cost-analysis", response_model=OrderCostAnalysis)
def get_order_cost_analysis(
    order_id: UUID,
    db: Session = Depends(get_db),
    current_admin: AppUser = Depends(get_current_admin),
):
    order = _get_order_with_access(db, order_id, current_admin)
    data = finance_service.get_order_cost_analysis(db, order=order)
    return OrderCostAnalysis(**data)


@router.get("/{order_id}/discounts", response_model=OrderDiscountListOut)
def list_order_discounts(
    order_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _get_order_with_access(db, order_id, current_user)
    rows = order_discount_crud.get_order_discounts(db, order_id=order_id)
    return OrderDiscountListOut(
        items=[OrderDiscountOut.from_orm(row) for row in rows],
        total=len(rows),
    )


@router.post("/{order_id}/discounts", response_model=OrderDiscountOut, status_code=201)
def add_order_discount(
    order_id: UUID,
    payload: OrderDiscountCreate,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    order = _get_order_with_access(db, order_id, current_user)
    _ensure_order_not_cancelled_for_write(order)
    try:
        row = order_discount_crud.add_order_discount(
            db,
            order=order,
            data=payload,
            applied_by=current_user.id,
        )
        db.commit()
        db.refresh(row)
    except ValueError as exc:
        db.rollback()
        detail = str(exc)
        status_code = 409 if "read-only" in detail.lower() else 400
        raise HTTPException(status_code=status_code, detail=detail)
    return OrderDiscountOut.from_orm(row)


@router.delete("/{order_id}/discounts/{discount_id}", status_code=204)
def delete_order_discount(
    order_id: UUID,
    discount_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    order = _get_order_with_access(db, order_id, current_user)
    _ensure_order_not_cancelled_for_write(order)
    try:
        order_discount_crud.remove_order_discount(
            db,
            order=order,
            discount_id=discount_id,
            performed_by=current_user.id,
        )
        db.commit()
    except ValueError as exc:
        db.rollback()
        detail = str(exc)
        lower = detail.lower()
        if "not found" in lower:
            raise HTTPException(status_code=404, detail=detail)
        status_code = 409 if "read-only" in lower else 400
        raise HTTPException(status_code=status_code, detail=detail)


@router.get("/{order_id}/versions", response_model=OrderVersionPageOut)
def list_order_versions(
    order_id: UUID,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _get_order_with_access(db, order_id, current_user)
    items, total = order_version_crud.get_order_versions_page(
        db,
        order_id=order_id,
        page=page,
        limit=limit,
    )
    meta = order_crud.build_page_meta(total=total, page=page, limit=limit)
    return OrderVersionPageOut(
        items=[OrderVersionOut.from_orm(item) for item in items],
        **meta,
    )


@router.get("/{order_id}/versions/compare", response_model=OrderVersionCompareOut)
def compare_order_versions(
    order_id: UUID,
    from_version: int = Query(..., ge=1),
    to_version: int = Query(..., ge=1),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _get_order_with_access(db, order_id, current_user)
    if from_version > to_version:
        raise HTTPException(status_code=400, detail="from_version cannot be greater than to_version")

    try:
        differences = order_version_crud.compare_versions(
            db,
            order_id=order_id,
            from_version=from_version,
            to_version=to_version,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

    return OrderVersionCompareOut(
        from_version=from_version,
        to_version=to_version,
        differences=differences,
    )


@router.get("/{order_id}/versions/{version_no}", response_model=OrderVersionOut)
def get_order_version_detail(
    order_id: UUID,
    version_no: int,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _get_order_with_access(db, order_id, current_user)

    row = order_version_crud.get_order_version_by_number(
        db,
        order_id=order_id,
        version_number=version_no,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Version not found")
    return OrderVersionOut.from_orm(row)


@router.get("/{order_id}/changes", response_model=ChangeOrderPageOut)
def list_order_change_requests(
    order_id: UUID,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _get_order_with_access(db, order_id, current_user)
    items, total = change_order_crud.list_change_orders_page(
        db,
        order_id=order_id,
        page=page,
        limit=limit,
    )
    meta = order_crud.build_page_meta(total=total, page=page, limit=limit)
    return ChangeOrderPageOut(
        items=[ChangeOrderOut.from_orm(item) for item in items],
        **meta,
    )


@router.post("/{order_id}/changes", response_model=ChangeOrderOut, status_code=201)
def create_order_change_request(
    order_id: UUID,
    payload: ChangeOrderCreateIn,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    order = _get_order_with_access(db, order_id, current_user)
    _ensure_order_not_cancelled_for_write(order)

    try:
        row = change_order_crud.create_change_order(
            db,
            order=order,
            reason=payload.reason,
            proposed_changes=payload.proposed_changes,
            requested_by=current_user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    db.commit()
    refreshed = change_order_crud.get_change_order_by_id(db, order_id=order_id, change_id=row.id)
    if refreshed is None:
        raise HTTPException(status_code=404, detail="Change order not found")
    return ChangeOrderOut.from_orm(refreshed)


@router.put("/{order_id}/changes/{change_id}/review", response_model=ChangeOrderOut)
def review_order_change_request(
    order_id: UUID,
    change_id: UUID,
    payload: ChangeOrderReviewIn,
    db: Session = Depends(get_db),
    current_admin: AppUser = Depends(get_current_admin),
):
    order = _get_order_with_access(db, order_id, current_admin)
    _ensure_order_not_cancelled_for_write(order)

    row = change_order_crud.get_change_order_by_id(
        db,
        order_id=order_id,
        change_id=change_id,
    )
    if row is None:
        raise HTTPException(status_code=404, detail="Change order not found")

    try:
        updated = change_order_crud.review_change_order(
            db,
            order=order,
            change_order=row,
            action=payload.action,
            reviewed_by=current_admin.id,
            review_note=payload.review_note,
        )
    except ValueError as exc:
        detail = str(exc)
        lower = detail.lower()
        if "pending" in lower or "read-only" in lower:
            raise HTTPException(status_code=409, detail=detail)
        raise HTTPException(status_code=400, detail=detail)

    db.commit()
    refreshed = change_order_crud.get_change_order_by_id(db, order_id=order_id, change_id=updated.id)
    if refreshed is None:
        raise HTTPException(status_code=404, detail="Change order not found")
    return ChangeOrderOut.from_orm(refreshed)


@router.get("/{order_id}/production", response_model=list[OrderProductionStageOut])
def get_order_production_stages(
    order_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _get_order_with_access(db, order_id, current_user)
    rows = production_stage_crud.get_order_stages(db, order_id)
    return [OrderProductionStageOut.from_orm(row) for row in rows]


@router.get("/{order_id}/production/progress", response_model=OrderProductionProgressOut)
def get_order_production_progress(
    order_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _get_order_with_access(db, order_id, current_user)
    progress = production_service.check_production_progress(db, order_id)
    return OrderProductionProgressOut(**progress)


@router.put("/{order_id}/production-dates", response_model=OrderOut)
def update_order_production_dates(
    order_id: UUID,
    payload: OrderProductionDatesUpdate,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    order = _get_order_with_access(db, order_id, current_user)
    _ensure_order_not_cancelled_for_write(order)

    try:
        updated = production_stage_crud.update_order_production_dates(
            db,
            order=order,
            data=payload,
            performed_by=current_user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    db.commit()
    refreshed = order_crud.get_order_by_id(db, updated.id)
    if refreshed is None:
        _raise_order_not_found()
    return _to_order_out(refreshed)


@router.put("/{order_id}/production/bulk", response_model=list[OrderProductionStageOut])
def bulk_update_order_production_stages(
    order_id: UUID,
    payload: OrderProductionBulkUpdateIn,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    order = _get_order_with_access(db, order_id, current_user)
    _ensure_order_not_cancelled_for_write(order)
    _ensure_order_open_for_production(order)

    try:
        updated_rows = production_stage_crud.bulk_update_order_stages(
            db,
            order=order,
            updates=payload.updates,
            performed_by=current_user.id,
        )
    except ValueError as exc:
        db.rollback()
        detail = str(exc)
        status_code = 404 if "not found" in detail.lower() else 400
        raise HTTPException(status_code=status_code, detail=detail)

    db.commit()
    return [OrderProductionStageOut.from_orm(row) for row in updated_rows]


@router.put("/{order_id}/production/{stage_id}", response_model=OrderProductionStageOut)
def update_order_production_stage(
    order_id: UUID,
    stage_id: UUID,
    payload: OrderProductionStageUpdate,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    order = _get_order_with_access(db, order_id, current_user)
    _ensure_order_not_cancelled_for_write(order)
    _ensure_order_open_for_production(order)

    try:
        updated = production_stage_crud.update_order_stage(
            db,
            order=order,
            stage_id=stage_id,
            data=payload,
            performed_by=current_user.id,
        )
    except ValueError as exc:
        db.rollback()
        detail = str(exc)
        status_code = 404 if "not found" in detail.lower() else 400
        raise HTTPException(status_code=status_code, detail=detail)

    db.commit()
    return OrderProductionStageOut.from_orm(updated)


@router.get("/{order_id}/history", response_model=OrderHistoryPageOut)
def get_order_history(
    order_id: UUID,
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    _get_order_with_access(db, order_id, current_user)
    items, total = order_crud.get_order_history(db, order_id=order_id, page=page, limit=limit)
    meta = order_crud.build_page_meta(total=total, page=page, limit=limit)
    return OrderHistoryPageOut(
        items=[OrderHistoryOut.from_orm(item) for item in items],
        **meta,
    )
