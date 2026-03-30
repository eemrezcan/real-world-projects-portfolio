from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Iterable
from uuid import UUID

from sqlalchemy import asc, case, func, or_
from sqlalchemy.orm import Session

from app.models.order import Order
from app.models.order_history import OrderHistory
from app.models.order_production_stage import OrderProductionStage
from app.models.production_stage import ProductionStage
from app.schemas.production_stage import (
    OrderProductionDatesUpdate,
    OrderProductionStageUpdate,
    ProductionStageCreate,
    ProductionStageUpdate,
)


STAGE_TRANSITIONS: dict[str, set[str]] = {
    "pending": {"in_progress", "completed", "skipped"},
    "in_progress": {"pending", "completed", "skipped"},
    "completed": {"pending", "in_progress"},
    "skipped": {"pending", "in_progress"},
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _attach_stage_display_fields(link: OrderProductionStage, stage: ProductionStage) -> None:
    setattr(link, "stage_name", stage.name)
    setattr(link, "stage_color_hex", stage.color_hex)
    setattr(link, "stage_sort_order", stage.sort_order)


def _add_order_history(
    db: Session,
    *,
    order_id: UUID,
    action: str,
    performed_by: UUID,
    old_value: str | None = None,
    new_value: str | None = None,
    details: dict | None = None,
) -> None:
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


def get_production_stage_by_id(db: Session, stage_id: UUID) -> ProductionStage | None:
    return db.query(ProductionStage).filter(ProductionStage.id == stage_id).first()


def get_production_stages(db: Session, *, active_only: bool = True) -> list[ProductionStage]:
    query = db.query(ProductionStage)
    if active_only:
        query = query.filter(ProductionStage.is_active == True)  # noqa: E712
    return query.order_by(asc(ProductionStage.sort_order), asc(ProductionStage.created_at)).all()


def create_production_stage(db: Session, data: ProductionStageCreate) -> ProductionStage:
    stage = ProductionStage(
        name=data.name.strip(),
        description=data.description,
        sort_order=int(data.sort_order),
        color_hex=data.color_hex,
        is_active=True,
        is_default=False,
    )
    db.add(stage)
    db.flush()
    return stage


def update_production_stage(db: Session, stage_id: UUID, data: ProductionStageUpdate) -> ProductionStage:
    stage = get_production_stage_by_id(db, stage_id)
    if stage is None:
        raise ValueError("Production stage not found")

    payload = data.dict(exclude_unset=True)
    if "name" in payload and payload["name"] is not None:
        stage.name = payload["name"].strip()
    if "description" in payload:
        stage.description = payload["description"]
    if "sort_order" in payload and payload["sort_order"] is not None:
        stage.sort_order = int(payload["sort_order"])
    if "color_hex" in payload:
        stage.color_hex = payload["color_hex"]
    if "is_active" in payload and payload["is_active"] is not None:
        stage.is_active = bool(payload["is_active"])

    db.add(stage)
    db.flush()
    return stage


def delete_production_stage(db: Session, stage_id: UUID) -> None:
    stage = get_production_stage_by_id(db, stage_id)
    if stage is None:
        raise ValueError("Production stage not found")
    if stage.is_default:
        raise ValueError("Default stages cannot be deleted")

    is_used = (
        db.query(OrderProductionStage.id)
        .filter(OrderProductionStage.production_stage_id == stage_id)
        .first()
        is not None
    )
    if is_used:
        raise ValueError("Production stage is used by existing orders")

    db.delete(stage)
    db.flush()


def reorder_production_stages(db: Session, stage_ids: list[UUID]) -> list[ProductionStage]:
    if len(stage_ids) != len(set(stage_ids)):
        raise ValueError("stage_ids must be unique")

    active_stages = get_production_stages(db, active_only=True)
    active_ids = {row.id for row in active_stages}
    requested_ids = set(stage_ids)

    if active_ids != requested_ids:
        raise ValueError("stage_ids must include all active stages exactly once")

    stage_map = {row.id: row for row in active_stages}
    for index, stage_id in enumerate(stage_ids, start=1):
        stage = stage_map[stage_id]
        stage.sort_order = index
        db.add(stage)

    db.flush()
    return get_production_stages(db, active_only=False)


def initialize_order_stages(db: Session, order_id: UUID) -> list[OrderProductionStage]:
    stages = get_production_stages(db, active_only=True)
    if not stages:
        return []

    existing_stage_ids = {
        row.production_stage_id
        for row in db.query(OrderProductionStage.production_stage_id).filter(OrderProductionStage.order_id == order_id).all()
    }

    for stage in stages:
        if stage.id in existing_stage_ids:
            continue
        db.add(
            OrderProductionStage(
                order_id=order_id,
                production_stage_id=stage.id,
                status="pending",
            )
        )
    db.flush()
    order = db.query(Order).filter(Order.id == order_id).first()
    if order is not None:
        _sync_order_progress_cache(db, order)
    return get_order_stages(db, order_id)


def get_order_stages(db: Session, order_id: UUID) -> list[OrderProductionStage]:
    rows = (
        db.query(OrderProductionStage, ProductionStage)
        .join(ProductionStage, ProductionStage.id == OrderProductionStage.production_stage_id)
        .filter(OrderProductionStage.order_id == order_id)
        .order_by(asc(ProductionStage.sort_order), asc(ProductionStage.created_at))
        .all()
    )
    out: list[OrderProductionStage] = []
    for link, stage in rows:
        _attach_stage_display_fields(link, stage)
        out.append(link)
    return out


def _validate_transition(old_status: str, new_status: str) -> None:
    if new_status == old_status:
        return
    allowed = STAGE_TRANSITIONS.get(old_status, set())
    if new_status not in allowed:
        raise ValueError(f"Invalid production stage transition: {old_status} -> {new_status}")


def _validate_date_consistency(
    *,
    planned_start: datetime | None,
    planned_end: datetime | None,
    actual_start: datetime | None,
    actual_end: datetime | None,
) -> None:
    if planned_start is not None and planned_end is not None and planned_end < planned_start:
        raise ValueError("planned_end_date cannot be earlier than planned_start_date")
    if actual_start is not None and actual_end is not None and actual_end < actual_start:
        raise ValueError("actual_end_date cannot be earlier than actual_start_date")


def _sync_order_actual_dates(db: Session, order: Order) -> None:
    rows = (
        db.query(
            OrderProductionStage.status,
            OrderProductionStage.actual_start_date,
            OrderProductionStage.actual_end_date,
        )
        .filter(OrderProductionStage.order_id == order.id)
        .all()
    )

    if not rows:
        order.actual_production_start = None
        order.actual_production_end = None
        db.add(order)
        db.flush()
        return

    start_candidates = [
        row.actual_start_date
        for row in rows
        if row.actual_start_date is not None and row.status in {"in_progress", "completed"}
    ]
    order.actual_production_start = min(start_candidates) if start_candidates else None

    all_done = all(row.status in {"completed", "skipped"} for row in rows)
    if all_done:
        end_candidates = [row.actual_end_date for row in rows if row.actual_end_date is not None]
        order.actual_production_end = max(end_candidates) if end_candidates else _now()
    else:
        order.actual_production_end = None

    db.add(order)
    db.flush()


def _sync_order_progress_cache(db: Session, order: Order) -> None:
    row = (
        db.query(
            func.count(OrderProductionStage.id).label("total_count"),
            func.coalesce(
                func.sum(
                    case(
                        (OrderProductionStage.status.in_(("completed", "skipped")), 1),
                        else_=0,
                    )
                ),
                0,
            ).label("done_count"),
        )
        .filter(OrderProductionStage.order_id == order.id)
        .one()
    )
    total_count = int(row.total_count or 0)
    done_count = int(row.done_count or 0)

    if total_count <= 0:
        order.production_progress = Decimal("0.00")
    else:
        order.production_progress = (
            (Decimal(done_count) * Decimal("100")) / Decimal(total_count)
        ).quantize(Decimal("0.01"))
    db.add(order)
    db.flush()


def update_order_stage(
    db: Session,
    *,
    order: Order,
    stage_id: UUID,
    data: OrderProductionStageUpdate,
    performed_by: UUID,
) -> OrderProductionStage:
    row = (
        db.query(OrderProductionStage, ProductionStage)
        .join(ProductionStage, ProductionStage.id == OrderProductionStage.production_stage_id)
        .filter(
            OrderProductionStage.order_id == order.id,
            or_(
                OrderProductionStage.production_stage_id == stage_id,
                OrderProductionStage.id == stage_id,
            ),
        )
        .first()
    )
    if row is None:
        raise ValueError("Order production stage not found")

    link, stage = row
    old_status = str(link.status)
    new_status = data.status
    _validate_transition(old_status, new_status)

    payload = data.dict(exclude_unset=True)
    if "planned_start_date" in payload:
        link.planned_start_date = payload["planned_start_date"]
    if "planned_end_date" in payload:
        link.planned_end_date = payload["planned_end_date"]
    if "notes" in payload:
        link.notes = payload["notes"]

    now_ts = _now()
    link.status = new_status
    if new_status == "pending":
        link.actual_start_date = None
        link.actual_end_date = None
    elif new_status == "in_progress":
        link.actual_start_date = payload.get("actual_start_date") or now_ts
        link.actual_end_date = None
    elif new_status == "completed":
        link.actual_start_date = payload.get("actual_start_date") or link.actual_start_date or now_ts
        link.actual_end_date = payload.get("actual_end_date") or now_ts
    elif new_status == "skipped":
        link.actual_start_date = None
        link.actual_end_date = None

    _validate_date_consistency(
        planned_start=link.planned_start_date,
        planned_end=link.planned_end_date,
        actual_start=link.actual_start_date,
        actual_end=link.actual_end_date,
    )

    link.updated_by = performed_by
    db.add(link)
    db.flush()

    _sync_order_actual_dates(db, order)
    _sync_order_progress_cache(db, order)
    _add_order_history(
        db,
        order_id=order.id,
        action="production_stage_updated",
        old_value=old_status,
        new_value=link.status,
        performed_by=performed_by,
        details={
            "stage_id": str(stage.id),
            "stage_name": stage.name,
            "status": link.status,
            "planned_start_date": (link.planned_start_date.isoformat() if link.planned_start_date else None),
            "planned_end_date": (link.planned_end_date.isoformat() if link.planned_end_date else None),
            "actual_start_date": (link.actual_start_date.isoformat() if link.actual_start_date else None),
            "actual_end_date": (link.actual_end_date.isoformat() if link.actual_end_date else None),
        },
    )

    try:
        from app.services import notification as notification_service

        if old_status == "pending" and link.status == "in_progress":
            notification_service.send_order_notification(
                db,
                order=order,
                notification_type="production_started",
                extra_context={"stage_name": stage.name},
            )
        if link.status == "completed":
            notification_service.send_order_notification(
                db,
                order=order,
                notification_type="production_stage_completed",
                extra_context={"stage_name": stage.name},
            )
        if order.actual_production_end is not None:
            notification_service.send_order_notification(
                db,
                order=order,
                notification_type="production_completed",
            )
    except Exception:
        pass

    _attach_stage_display_fields(link, stage)
    return link


def bulk_update_order_stages(
    db: Session,
    *,
    order: Order,
    updates: Iterable,
    performed_by: UUID,
) -> list[OrderProductionStage]:
    seen: set[UUID] = set()
    out: list[OrderProductionStage] = []
    for update in updates:
        stage_id = update.stage_id
        if stage_id in seen:
            raise ValueError("Duplicate stage_id in bulk update payload")
        seen.add(stage_id)

        payload = OrderProductionStageUpdate(
            status=update.status,
            planned_start_date=update.planned_start_date,
            planned_end_date=update.planned_end_date,
            actual_start_date=update.actual_start_date,
            actual_end_date=update.actual_end_date,
            notes=update.notes,
        )
        out.append(
            update_order_stage(
                db,
                order=order,
                stage_id=stage_id,
                data=payload,
                performed_by=performed_by,
            )
        )
    return out


def update_order_production_dates(
    db: Session,
    *,
    order: Order,
    data: OrderProductionDatesUpdate,
    performed_by: UUID,
) -> Order:
    payload = data.dict(exclude_unset=True)
    if "planned_production_start" in payload:
        order.planned_production_start = payload["planned_production_start"]
    if "planned_production_end" in payload:
        order.planned_production_end = payload["planned_production_end"]
    if "actual_production_start" in payload:
        order.actual_production_start = payload["actual_production_start"]
    if "actual_production_end" in payload:
        order.actual_production_end = payload["actual_production_end"]

    _validate_date_consistency(
        planned_start=order.planned_production_start,
        planned_end=order.planned_production_end,
        actual_start=order.actual_production_start,
        actual_end=order.actual_production_end,
    )

    db.add(order)
    db.flush()
    _add_order_history(
        db,
        order_id=order.id,
        action="production_dates_updated",
        old_value=None,
        new_value=None,
        performed_by=performed_by,
        details={
            "planned_production_start": (
                order.planned_production_start.isoformat() if order.planned_production_start else None
            ),
            "planned_production_end": (
                order.planned_production_end.isoformat() if order.planned_production_end else None
            ),
            "actual_production_start": (
                order.actual_production_start.isoformat() if order.actual_production_start else None
            ),
            "actual_production_end": (
                order.actual_production_end.isoformat() if order.actual_production_end else None
            ),
        },
    )
    return order
