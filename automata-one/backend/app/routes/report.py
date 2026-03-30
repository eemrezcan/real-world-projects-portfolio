from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin
from app.core.security import get_current_user
from app.db.session import get_db
from app.models.app_user import AppUser
from app.schemas.report import (
    BacklogOut,
    CustomerOrderHistoryOut,
    DashboardOut,
    DealerBehaviorOut,
    DealerPerformanceOut,
    DeliveryTimeOut,
    ProductSalesListOut,
    ProductSalesOut,
    SalesOverviewOut,
    StockConsumptionOut,
    StockDiscrepancyOut,
    SystemSalesListOut,
    WasteReportOut,
    VolumeReportOut,
)
from app.services import finance as finance_service
from app.services import report as report_service


router = APIRouter(prefix="/api/reports", tags=["Reports"])


def _tenant_id_for_user(current_user: AppUser):
    return None if current_user.role == "admin" else current_user.id


@router.get("/orders/dashboard", response_model=DashboardOut)
def get_order_dashboard(
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    tenant_id = _tenant_id_for_user(current_user)
    return report_service.get_order_dashboard(db, tenant_id=tenant_id)


@router.get("/orders/volume", response_model=VolumeReportOut)
def get_order_volume(
    period: str = Query(default="monthly"),
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    now_ts = datetime.now(UTC)
    effective_from = date_from or (now_ts - timedelta(days=30))
    effective_to = date_to or now_ts
    if effective_from > effective_to:
        raise HTTPException(status_code=400, detail="date_from cannot be greater than date_to")

    tenant_id = _tenant_id_for_user(current_user)
    try:
        return report_service.get_order_volume_report(
            db,
            tenant_id=tenant_id,
            period=period,
            date_from=effective_from,
            date_to=effective_to,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/orders/delivery-time", response_model=DeliveryTimeOut)
def get_delivery_time_analysis(
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    group_by: str = Query(default="overall"),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=400, detail="date_from cannot be greater than date_to")
    group_by_norm = str(group_by or "overall").strip().lower()
    if group_by_norm not in {"overall", "dealer", "system_type"}:
        raise HTTPException(status_code=400, detail="group_by must be one of: overall, dealer, system_type")

    tenant_id = _tenant_id_for_user(current_user)
    return report_service.get_delivery_time_analysis(
        db,
        tenant_id=tenant_id,
        date_from=date_from,
        date_to=date_to,
        group_by=group_by_norm,
    )


@router.get("/customers/{customer_id}/orders", response_model=CustomerOrderHistoryOut)
def get_customer_orders_history(
    customer_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    tenant_id = _tenant_id_for_user(current_user)
    try:
        return report_service.get_customer_order_history(
            db,
            customer_id=customer_id,
            tenant_id=tenant_id,
        )
    except ValueError as exc:
        detail = str(exc)
        status_code = 404 if "not found" in detail.lower() else 400
        raise HTTPException(status_code=status_code, detail=detail)


@router.get("/dealers/performance", response_model=DealerPerformanceOut)
def get_dealer_performance(
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=400, detail="date_from cannot be greater than date_to")
    return report_service.get_dealer_performance_report(db, date_from=date_from, date_to=date_to)


@router.get("/products/sales", response_model=ProductSalesOut)
def get_product_sales(
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=400, detail="date_from cannot be greater than date_to")
    tenant_id = _tenant_id_for_user(current_user)
    return report_service.get_product_sales_analysis(
        db,
        tenant_id=tenant_id,
        date_from=date_from,
        date_to=date_to,
    )


@router.get("/sales/overview", response_model=SalesOverviewOut)
def get_sales_overview(
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    dealer_id: UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=400, detail="date_from cannot be greater than date_to")
    return report_service.get_sales_overview(
        db,
        date_from=date_from,
        date_to=date_to,
        dealer_id=dealer_id,
    )


@router.get("/sales/systems", response_model=SystemSalesListOut)
def get_sales_by_systems(
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    dealer_id: UUID | None = Query(default=None),
    system_id: UUID | None = Query(default=None),
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=400, detail="date_from cannot be greater than date_to")
    return report_service.get_sales_by_systems(
        db,
        date_from=date_from,
        date_to=date_to,
        dealer_id=dealer_id,
        system_id=system_id,
    )


@router.get("/sales/products", response_model=ProductSalesListOut)
def get_sales_by_products(
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    dealer_id: UUID | None = Query(default=None),
    category: str | None = Query(default=None),
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=400, detail="date_from cannot be greater than date_to")
    return report_service.get_sales_by_products(
        db,
        date_from=date_from,
        date_to=date_to,
        dealer_id=dealer_id,
        category=category,
    )


@router.get("/stock/consumption", response_model=StockConsumptionOut)
def get_stock_consumption(
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    source_type: str | None = Query(default=None),
    item_type: str | None = Query(default=None),
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=400, detail="date_from cannot be greater than date_to")
    return report_service.get_stock_consumption_report(
        db,
        date_from=date_from,
        date_to=date_to,
        source_type=source_type,
        item_type=item_type,
    )


@router.get("/stock/waste", response_model=WasteReportOut)
def get_stock_waste(
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=400, detail="date_from cannot be greater than date_to")
    return report_service.get_waste_report(
        db,
        date_from=date_from,
        date_to=date_to,
    )


@router.get("/dealer/behavior", response_model=DealerBehaviorOut)
def get_dealer_behavior(
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=400, detail="date_from cannot be greater than date_to")
    return report_service.get_dealer_behavior_report(
        db,
        date_from=date_from,
        date_to=date_to,
    )


@router.get("/stock/discrepancy", response_model=StockDiscrepancyOut)
def get_stock_discrepancy(
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    db: Session = Depends(get_db),
    _: AppUser = Depends(get_current_admin),
):
    if date_from and date_to and date_from > date_to:
        raise HTTPException(status_code=400, detail="date_from cannot be greater than date_to")
    return report_service.get_stock_discrepancy_report(
        db,
        date_from=date_from,
        date_to=date_to,
    )


@router.get("/orders/backlog", response_model=BacklogOut)
def get_orders_backlog(
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    tenant_id = _tenant_id_for_user(current_user)
    return report_service.get_backlog_report(db, tenant_id=tenant_id)


@router.get("/finance/revenue-summary")
def get_revenue_summary(
    date_from: datetime | None = Query(default=None),
    date_to: datetime | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    now_ts = datetime.now(UTC)
    effective_from = date_from or (now_ts - timedelta(days=30))
    effective_to = date_to or now_ts
    if effective_from > effective_to:
        raise HTTPException(status_code=400, detail="date_from cannot be greater than date_to")
    tenant_id = _tenant_id_for_user(current_user)
    return finance_service.calculate_revenue_summary(
        db,
        tenant_id=tenant_id,
        date_from=effective_from,
        date_to=effective_to,
    )


@router.get("/finance/overdue-payments")
def get_overdue_payments_report(
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    tenant_id = _tenant_id_for_user(current_user)
    return {
        "items": finance_service.check_overdue_payments(db, tenant_id=tenant_id),
    }
