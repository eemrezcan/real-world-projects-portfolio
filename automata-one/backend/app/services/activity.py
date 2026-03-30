from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import logging
from typing import Optional
from uuid import UUID

from sqlalchemy import and_, case, cast, desc, func, literal, or_, select, String, union_all
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.models.activity import Activity
from app.models.app_user import AppUser
from app.models.order_history import OrderHistory
from app.models.order_note import OrderNote
from app.schemas.activity import ActivityCreateIn


LEGACY_NOTE_HISTORY_ACTIONS = {"note_added", "note_updated", "note_deleted"}
logger = logging.getLogger(__name__)


@dataclass
class ActivityFeedItem:
    id: UUID
    entity_type: str
    entity_id: UUID
    kind: str
    content: str
    visibility: str
    created_by: UUID | None
    creator_name: str | None
    creator_role: str | None
    created_at: datetime


def _normalize_content(value: str) -> str:
    text = value.strip()
    if not text:
        raise ValueError("Activity content cannot be empty")
    return text


def create_activity(
    db: Session,
    *,
    payload: ActivityCreateIn,
    created_by: UUID | None,
) -> Activity:
    row = Activity(
        entity_type=payload.entity_type,
        entity_id=payload.entity_id,
        kind=payload.kind,
        content=_normalize_content(payload.content),
        visibility=payload.visibility,
        created_by=created_by,
    )
    db.add(row)
    db.flush()

    if created_by is not None:
        creator = db.query(AppUser).filter(AppUser.id == created_by).first()
        setattr(row, "creator_name", getattr(creator, "name", None))
        setattr(row, "creator_role", getattr(creator, "role", None))
    else:
        setattr(row, "creator_name", None)
        setattr(row, "creator_role", None)
    return row


def record_system_activity(
    db: Session,
    *,
    entity_type: str,
    entity_id: UUID,
    content: str,
    created_by: UUID | None,
    visibility: str = "internal",
) -> Activity:
    return create_activity(
        db,
        payload=ActivityCreateIn(
            entity_type=entity_type,
            entity_id=entity_id,
            kind="system",
            visibility=visibility,
            content=content,
        ),
        created_by=created_by,
    )


def record_system_activity_durable(
    *,
    entity_type: str,
    entity_id: UUID,
    content: str,
    created_by: UUID | None,
    visibility: str = "internal",
) -> Activity:
    managed_db = SessionLocal()
    try:
        row = record_system_activity(
            managed_db,
            entity_type=entity_type,
            entity_id=entity_id,
            content=content,
            created_by=created_by,
            visibility=visibility,
        )
        managed_db.commit()
        return row
    except Exception:
        managed_db.rollback()
        logger.exception(
            "durable_activity_write_failed entity_type=%s entity_id=%s",
            entity_type,
            entity_id,
        )
        raise
    finally:
        managed_db.close()


def _compact_context_text(context: dict[str, object] | None) -> str:
    if not context:
        return ""
    pieces: list[str] = []
    for key in sorted(context):
        value = context[key]
        if value in (None, "", [], {}):
            continue
        pieces.append(f"{key}={value}")
    return " ".join(pieces)


def record_lineage_cutover_event(
    db: Session,
    *,
    cart_id: UUID,
    event_type: str,
    payload: dict[str, object] | None = None,
    created_by: UUID | None = None,
    visibility: str = "internal",
) -> Activity:
    context_text = _compact_context_text(payload)
    content = f"Lineage rollout event: {event_type}."
    if context_text:
        content = f"{content} {context_text}"
    return record_system_activity(
        db,
        entity_type="cart",
        entity_id=cart_id,
        content=content,
        created_by=created_by,
        visibility=visibility,
    )


def record_lineage_cutover_event_durable(
    *,
    cart_id: UUID,
    event_type: str,
    payload: dict[str, object] | None = None,
    created_by: UUID | None = None,
    visibility: str = "internal",
) -> Activity:
    context_text = _compact_context_text(payload)
    content = f"Lineage rollout event: {event_type}."
    if context_text:
        content = f"{content} {context_text}"
    return record_system_activity_durable(
        entity_type="cart",
        entity_id=cart_id,
        content=content,
        created_by=created_by,
        visibility=visibility,
    )


def record_error_outcome(
    db: Session,
    *,
    cart_id: UUID,
    error_code: str,
    context: dict[str, object] | None = None,
    created_by: UUID | None = None,
    visibility: str = "internal",
) -> Activity:
    context_text = _compact_context_text(context)
    content = f"Lineage rollout error: {error_code}."
    if context_text:
        content = f"{content} {context_text}"
    return record_system_activity(
        db,
        entity_type="cart",
        entity_id=cart_id,
        content=content,
        created_by=created_by,
        visibility=visibility,
    )


def record_error_outcome_durable(
    *,
    cart_id: UUID,
    error_code: str,
    context: dict[str, object] | None = None,
    created_by: UUID | None = None,
    visibility: str = "internal",
) -> Activity:
    context_text = _compact_context_text(context)
    content = f"Lineage rollout error: {error_code}."
    if context_text:
        content = f"{content} {context_text}"
    return record_system_activity_durable(
        entity_type="cart",
        entity_id=cart_id,
        content=content,
        created_by=created_by,
        visibility=visibility,
    )


def _activity_item_from_row(row: Activity, user: AppUser | None) -> ActivityFeedItem:
    return ActivityFeedItem(
        id=row.id,
        entity_type=row.entity_type,
        entity_id=row.entity_id,
        kind=row.kind,
        content=row.content,
        visibility=row.visibility,
        created_by=row.created_by,
        creator_name=getattr(user, "name", None),
        creator_role=getattr(user, "role", None),
        created_at=row.created_at,
    )


def _history_content_from_values(
    action: object,
    old_value: object,
    new_value: object,
    details: dict | None,
) -> str:
    action = str(action or "").strip()
    details = details or {}

    if action == "created":
        return "Siparis olusturuldu."
    if action == "status_changed":
        if old_value or new_value:
            return f"Siparis durumu degisti: {old_value or '-'} -> {new_value or '-'}."
        return "Siparis durumu guncellendi."
    if action == "cancelled":
        reason = details.get("reason_text") or details.get("reason")
        if reason:
            return f"Siparis iptal edildi. Sebep: {reason}"
        return "Siparis iptal edildi."
    if action == "reactivated":
        reason = details.get("reason_text")
        if reason:
            return f"Siparis yeniden aktive edildi. Not: {reason}"
        return "Siparis yeniden aktive edildi."
    if action == "priority_changed":
        return f"Oncelik degisti: {old_value or '-'} -> {new_value or '-'}."
    if action == "due_date_changed":
        return f"Termin tarihi guncellendi: {old_value or '-'} -> {new_value or '-'}."
    if action == "notes_changed":
        return "Siparis notu guncellendi."
    if action == "version_created":
        version_number = details.get("version_number")
        reason = details.get("reason")
        if version_number is not None and reason:
            return f"Versiyon {version_number} olusturuldu. Sebep: {reason}"
        if version_number is not None:
            return f"Versiyon {version_number} olusturuldu."
        return "Yeni siparis versiyonu olusturuldu."
    if action == "change_requested":
        reason = details.get("reason")
        if reason:
            return f"Degisiklik talebi olusturuldu. Sebep: {reason}"
        return "Degisiklik talebi olusturuldu."
    if action == "change_approved":
        if details.get("auto_approved"):
            review_note = details.get("review_note")
            if review_note:
                return f"Admin dogrudan degisikligi auto-approved olarak kaydetti. Not: {review_note}"
            return "Admin dogrudan degisikligi auto-approved olarak kaydetti."
        review_note = details.get("review_note")
        if review_note:
            return f"Degisiklik talebi onaylandi. Not: {review_note}"
        return "Degisiklik talebi onaylandi."
    if action == "change_rejected":
        review_note = details.get("review_note")
        if review_note:
            return f"Degisiklik talebi reddedildi. Not: {review_note}"
        return "Degisiklik talebi reddedildi."
    if action == "payment_created":
        return "Siparis odemesi eklendi."
    if action == "payment_added":
        return "Siparis odemesi eklendi."
    if action == "payment_updated":
        return "Siparis odemesi guncellendi."
    if action == "payment_deleted":
        return "Siparis odemesi silindi."
    if action == "payment_marked_paid":
        return "Siparis odemesi odendi olarak isaretlendi."
    if action == "delivery_updated":
        return "Teslimat bilgileri guncellendi."
    if action == "delivery_status_changed":
        if old_value or new_value:
            return f"Teslimat durumu degisti: {old_value or '-'} -> {new_value or '-'}."
        return "Teslimat durumu guncellendi."
    if action == "production_stage_updated":
        stage_name = details.get("stage_name") if isinstance(details, dict) else None
        if stage_name and new_value:
            return f"Uretim asamasi guncellendi: {stage_name} -> {new_value}."
        return "Uretim asamasi guncellendi."
    if action == "production_dates_updated":
        return "Uretim tarihleri guncellendi."
    if action == "stock_returned":
        return "Stok iadesi kaydedildi."
    if action == "discount_added":
        return "Siparis iskontosu eklendi."
    if action == "discount_removed":
        return "Siparis iskontosu kaldirildi."
    if action == "order_totals_recalculated":
        return "Siparis toplamlari yeniden hesaplandi."
    if action == "change_items_applied":
        return "Onaylanan degisiklik kalemlere uygulandi."
    if action == "change_stock_impact_applied":
        return "Onaylanan degisikligin stok etkisi uygulandi."

    pieces = []
    if old_value or new_value:
        pieces.append(f"{old_value or '-'} -> {new_value or '-'}")
    if isinstance(details, dict) and details.get("reason"):
        pieces.append(str(details["reason"]))
    if pieces:
        return f"{action}: {' | '.join(pieces)}"
    return action.replace("_", " ").strip().capitalize() or "Sistem aktivitesi"


def _history_content(row: OrderHistory) -> str:
    return _history_content_from_values(
        getattr(row, "action", ""),
        getattr(row, "old_value", None),
        getattr(row, "new_value", None),
        getattr(row, "details", None) or {},
    )


def _history_item_from_row(row: OrderHistory, user: AppUser | None) -> ActivityFeedItem:
    return ActivityFeedItem(
        id=row.id,
        entity_type="order",
        entity_id=row.order_id,
        kind="system" if row.action != "status_changed" else "status_change",
        content=_history_content(row),
        visibility="internal",
        created_by=row.performed_by,
        creator_name=getattr(user, "name", None),
        creator_role=getattr(user, "role", None),
        created_at=row.performed_at,
    )


def _legacy_note_item_from_row(row: OrderNote, user: AppUser | None) -> ActivityFeedItem:
    return ActivityFeedItem(
        id=row.id,
        entity_type="order",
        entity_id=row.order_id,
        kind="user_note",
        content=row.content,
        visibility=row.visibility,
        created_by=row.created_by,
        creator_name=getattr(user, "name", None),
        creator_role=getattr(user, "role", None),
        created_at=row.created_at,
    )


def _activity_item_from_mapping(row) -> ActivityFeedItem:
    source_type = str(row.get("source_type") or "activity")
    kind = str(row.get("kind") or "user_note")
    content = row.get("content")
    if source_type == "history":
        content = _history_content_from_values(
            row.get("action"),
            row.get("old_value"),
            row.get("new_value"),
            row.get("details") or {},
        )

    return ActivityFeedItem(
        id=row["id"],
        entity_type=str(row["entity_type"]),
        entity_id=row["entity_id"],
        kind=kind,
        content=str(content or ""),
        visibility=str(row.get("visibility") or "internal"),
        created_by=row.get("created_by"),
        creator_name=row.get("creator_name"),
        creator_role=row.get("creator_role"),
        created_at=row["created_at"],
    )


def _build_activity_union_select(
    *,
    order_id: UUID,
    cart_id: UUID,
    visibility: Optional[str],
):
    query = (
        select(
            Activity.id.label("id"),
            Activity.entity_type.label("entity_type"),
            Activity.entity_id.label("entity_id"),
            Activity.kind.label("kind"),
            Activity.content.label("content"),
            Activity.visibility.label("visibility"),
            Activity.created_by.label("created_by"),
            AppUser.name.label("creator_name"),
            AppUser.role.label("creator_role"),
            Activity.created_at.label("created_at"),
            cast(literal("activity"), String).label("source_type"),
            cast(literal(None), String).label("action"),
            cast(literal(None), String).label("old_value"),
            cast(literal(None), String).label("new_value"),
            cast(literal(None), JSONB).label("details"),
        )
        .select_from(Activity)
        .outerjoin(AppUser, AppUser.id == Activity.created_by)
        .where(
            or_(
                and_(Activity.entity_type == "cart", Activity.entity_id == cart_id),
                and_(Activity.entity_type == "order", Activity.entity_id == order_id),
            )
        )
    )
    if visibility is not None:
        query = query.where(Activity.visibility == visibility)
    return query


def _build_legacy_note_union_select(
    *,
    order_id: UUID,
    visibility: Optional[str],
):
    query = (
        select(
            OrderNote.id.label("id"),
            cast(literal("order"), String).label("entity_type"),
            OrderNote.order_id.label("entity_id"),
            cast(literal("user_note"), String).label("kind"),
            OrderNote.content.label("content"),
            OrderNote.visibility.label("visibility"),
            OrderNote.created_by.label("created_by"),
            AppUser.name.label("creator_name"),
            AppUser.role.label("creator_role"),
            OrderNote.created_at.label("created_at"),
            cast(literal("legacy_note"), String).label("source_type"),
            cast(literal(None), String).label("action"),
            cast(literal(None), String).label("old_value"),
            cast(literal(None), String).label("new_value"),
            cast(literal(None), JSONB).label("details"),
        )
        .select_from(OrderNote)
        .outerjoin(AppUser, AppUser.id == OrderNote.created_by)
        .where(OrderNote.order_id == order_id)
    )
    if visibility is not None:
        query = query.where(OrderNote.visibility == visibility)
    return query


def _build_history_union_select(*, order_id: UUID):
    return (
        select(
            OrderHistory.id.label("id"),
            cast(literal("order"), String).label("entity_type"),
            OrderHistory.order_id.label("entity_id"),
            case(
                (OrderHistory.action == "status_changed", literal("status_change")),
                else_=literal("system"),
            ).label("kind"),
            cast(literal(None), String).label("content"),
            cast(literal("internal"), String).label("visibility"),
            OrderHistory.performed_by.label("created_by"),
            AppUser.name.label("creator_name"),
            AppUser.role.label("creator_role"),
            OrderHistory.performed_at.label("created_at"),
            cast(literal("history"), String).label("source_type"),
            OrderHistory.action.label("action"),
            OrderHistory.old_value.label("old_value"),
            OrderHistory.new_value.label("new_value"),
            OrderHistory.details.label("details"),
        )
        .select_from(OrderHistory)
        .outerjoin(AppUser, AppUser.id == OrderHistory.performed_by)
        .where(
            OrderHistory.order_id == order_id,
            ~OrderHistory.action.in_(LEGACY_NOTE_HISTORY_ACTIONS),
        )
    )


def _build_project_note_activity_union_select(
    *,
    cart_id: UUID,
    order_id: UUID | None,
    visibility: Optional[str],
):
    conditions = [
        and_(
            Activity.entity_type == "cart",
            Activity.entity_id == cart_id,
            Activity.kind == "user_note",
        )
    ]
    if order_id is not None:
        conditions.append(
            and_(
                Activity.entity_type == "order",
                Activity.entity_id == order_id,
                Activity.kind == "user_note",
            )
        )

    query = (
        select(
            Activity.id.label("id"),
            Activity.entity_type.label("entity_type"),
            Activity.entity_id.label("entity_id"),
            Activity.kind.label("kind"),
            Activity.content.label("content"),
            Activity.visibility.label("visibility"),
            Activity.created_by.label("created_by"),
            AppUser.name.label("creator_name"),
            AppUser.role.label("creator_role"),
            Activity.created_at.label("created_at"),
            cast(literal("activity"), String).label("source_type"),
            cast(literal(None), String).label("action"),
            cast(literal(None), String).label("old_value"),
            cast(literal(None), String).label("new_value"),
            cast(literal(None), JSONB).label("details"),
        )
        .select_from(Activity)
        .outerjoin(AppUser, AppUser.id == Activity.created_by)
        .where(or_(*conditions))
    )
    if visibility is not None:
        query = query.where(Activity.visibility == visibility)
    return query


def get_project_note_feed(
    db: Session,
    *,
    cart_id: UUID,
    order_id: UUID | None = None,
    visibility: Optional[str] = None,
    page: int = 1,
    limit: int = 50,
) -> tuple[list[ActivityFeedItem], int]:
    selects = [
        _build_project_note_activity_union_select(
            cart_id=cart_id,
            order_id=order_id,
            visibility=visibility,
        )
    ]
    if order_id is not None:
        selects.append(
            _build_legacy_note_union_select(
                order_id=order_id,
                visibility=visibility,
            )
        )

    merged = union_all(*selects).subquery()
    total = int(db.execute(select(func.count()).select_from(merged)).scalar_one())
    start = max(page - 1, 0) * limit
    rows = db.execute(
        select(merged)
        .order_by(
            desc(merged.c.created_at),
            desc(cast(merged.c.id, String)),
        )
        .offset(start)
        .limit(limit)
    ).all()
    items = [_activity_item_from_mapping(row._mapping) for row in rows]
    return items, total


def get_merged_activities(
    db: Session,
    *,
    order_id: UUID,
    cart_id: UUID,
    visibility: Optional[str] = None,
    page: int = 1,
    limit: int = 50,
) -> tuple[list[ActivityFeedItem], int]:
    selects = [
        _build_activity_union_select(
            order_id=order_id,
            cart_id=cart_id,
            visibility=visibility,
        ),
        _build_legacy_note_union_select(
            order_id=order_id,
            visibility=visibility,
        ),
    ]
    if visibility in (None, "internal"):
        selects.append(_build_history_union_select(order_id=order_id))

    merged = union_all(*selects).subquery()
    total = int(db.execute(select(func.count()).select_from(merged)).scalar_one())
    start = max(page - 1, 0) * limit
    rows = db.execute(
        select(merged)
        .order_by(
            desc(merged.c.created_at),
            desc(cast(merged.c.id, String)),
        )
        .offset(start)
        .limit(limit)
    ).all()
    items = [_activity_item_from_mapping(row._mapping) for row in rows]
    return items, total
