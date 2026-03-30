from __future__ import annotations

from datetime import datetime, timedelta, timezone
from statistics import mean
from uuid import UUID

from sqlalchemy import asc
from sqlalchemy.orm import Session

from app.models.order import Order
from app.models.order_production_stage import OrderProductionStage
from app.models.production_stage import ProductionStage


def check_production_progress(db: Session, order_id: UUID) -> dict:
    rows = (
        db.query(OrderProductionStage)
        .filter(OrderProductionStage.order_id == order_id)
        .order_by(asc(OrderProductionStage.created_at), asc(OrderProductionStage.id))
        .all()
    )

    total = len(rows)
    completed = sum(1 for row in rows if row.status == "completed")
    in_progress = sum(1 for row in rows if row.status == "in_progress")
    pending = sum(1 for row in rows if row.status == "pending")
    skipped = sum(1 for row in rows if row.status == "skipped")

    if total > 0:
        progress_percent = round(((completed + skipped) / total) * 100, 2)
    else:
        progress_percent = 0.0

    current_stage = None
    current_stage_row = (
        db.query(ProductionStage.name)
        .join(OrderProductionStage, OrderProductionStage.production_stage_id == ProductionStage.id)
        .filter(
            OrderProductionStage.order_id == order_id,
            OrderProductionStage.status == "in_progress",
        )
        .order_by(asc(ProductionStage.sort_order), asc(ProductionStage.created_at))
        .first()
    )
    if current_stage_row is not None:
        current_stage = current_stage_row.name

    now_ts = datetime.now(timezone.utc)
    is_on_schedule = True
    for row in rows:
        if row.planned_end_date is not None and row.planned_end_date < now_ts and row.status not in {"completed", "skipped"}:
            is_on_schedule = False
            break

    completed_durations_sec: list[float] = []
    for row in rows:
        if row.status != "completed":
            continue
        if row.actual_start_date is None or row.actual_end_date is None:
            continue
        if row.actual_end_date < row.actual_start_date:
            continue
        completed_durations_sec.append((row.actual_end_date - row.actual_start_date).total_seconds())

    remaining = sum(1 for row in rows if row.status in {"pending", "in_progress"})
    estimated_completion = None
    if remaining == 0:
        order = db.query(Order).filter(Order.id == order_id).first()
        estimated_completion = getattr(order, "actual_production_end", None)
    else:
        if completed_durations_sec:
            avg_duration_sec = mean(completed_durations_sec)
            estimated_completion = now_ts + timedelta(seconds=avg_duration_sec * remaining)
        else:
            estimated_completion = now_ts + timedelta(days=remaining)

    return {
        "total_stages": total,
        "completed": completed,
        "in_progress": in_progress,
        "pending": pending,
        "skipped": skipped,
        "progress_percent": progress_percent,
        "current_stage": current_stage,
        "is_on_schedule": is_on_schedule,
        "estimated_completion": estimated_completion,
    }


def get_orders_by_priority_and_due_date(db: Session, tenant_id: UUID | None = None) -> list[Order]:
    query = db.query(Order)
    if tenant_id is not None:
        query = query.filter(Order.tenant_id == tenant_id)

    priority_rank = {
        "critical": 1,
        "urgent": 2,
        "normal": 3,
    }
    return sorted(
        query.all(),
        key=lambda row: (
            priority_rank.get(row.priority, 9),
            row.due_date is None,
            row.due_date or datetime.max,
            row.created_at or datetime.min,
        ),
    )


def get_delayed_orders(db: Session, tenant_id: UUID | None = None) -> list[dict]:
    query = db.query(Order).filter(Order.due_date.isnot(None))
    if tenant_id is not None:
        query = query.filter(Order.tenant_id == tenant_id)

    now_ts = datetime.now(timezone.utc)
    delayed = (
        query.filter(Order.due_date < now_ts)
        .filter(Order.status.notin_(["delivered", "cancelled"]))
        .all()
    )

    out: list[dict] = []
    for order in delayed:
        stage_row = (
            db.query(OrderProductionStage, ProductionStage.name.label("stage_name"))
            .join(ProductionStage, ProductionStage.id == OrderProductionStage.production_stage_id)
            .filter(
                OrderProductionStage.order_id == order.id,
                OrderProductionStage.status == "in_progress",
            )
            .order_by(asc(ProductionStage.sort_order), asc(ProductionStage.created_at))
            .first()
        )
        current_stage = None
        if stage_row is not None:
            _, stage_name = stage_row
            current_stage = stage_name

        due_date = order.due_date
        days_overdue = 0
        if due_date is not None:
            days_overdue = max((now_ts - due_date).days, 0)

        out.append(
            {
                "order": order,
                "days_overdue": days_overdue,
                "current_stage": current_stage,
            }
        )
    return out
