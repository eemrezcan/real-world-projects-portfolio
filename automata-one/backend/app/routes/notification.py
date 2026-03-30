from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin
from app.core.security import get_current_user
from app.crud import notification as notification_crud
from app.db.session import get_db
from app.models.app_user import AppUser
from app.schemas.notification import (
    CustomNotificationCreate,
    NotificationEmailJobOut,
    NotificationEmailJobPageOut,
    NotificationEmailJobProcessOut,
    NotificationConfigOut,
    NotificationConfigUpdate,
    NotificationOut,
    NotificationPageOut,
    PriceUpdateNotificationIn,
)
from app.services import notification as notification_service


router = APIRouter(prefix="/api/notifications", tags=["Notifications"])


@router.get("/", response_model=NotificationPageOut)
def get_my_notifications(
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=20, ge=1, le=200),
    unread_only: bool = Query(default=False),
    type: str | None = Query(default=None),
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    items, total = notification_crud.get_notifications(
        db,
        current_user.id,
        page=page,
        limit=limit,
        unread_only=unread_only,
        notification_type=type,
    )
    unread_count = notification_crud.get_unread_count(db, current_user.id)
    return NotificationPageOut(
        items=[NotificationOut.from_orm(item) for item in items],
        total=total,
        page=page,
        limit=limit,
        unread_count=unread_count,
    )


@router.get("/unread-count")
def get_my_unread_count(
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    return {"unread_count": notification_crud.get_unread_count(db, current_user.id)}


@router.put("/{notification_id}/read", response_model=NotificationOut)
def mark_notification_read(
    notification_id: UUID,
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    try:
        row = notification_crud.mark_as_read(
            db,
            notification_id=notification_id,
            user_id=current_user.id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    db.commit()
    return NotificationOut.from_orm(row)


@router.put("/read-all")
def mark_all_notifications_read(
    db: Session = Depends(get_db),
    current_user: AppUser = Depends(get_current_user),
):
    affected = notification_crud.mark_all_as_read(db, user_id=current_user.id)
    db.commit()
    return {"updated": affected}


@router.get("/config", response_model=list[NotificationConfigOut], dependencies=[Depends(get_current_admin)])
def list_notification_configs(
    db: Session = Depends(get_db),
):
    if not notification_crud.get_notification_configs(db):
        notification_service.seed_notification_configs(db)
        db.commit()
    rows = notification_crud.get_notification_configs(db)
    return [NotificationConfigOut.from_orm(row) for row in rows]


@router.put("/config/{notification_type}", response_model=NotificationConfigOut, dependencies=[Depends(get_current_admin)])
def update_notification_config(
    notification_type: str,
    payload: NotificationConfigUpdate,
    db: Session = Depends(get_db),
):
    if notification_crud.get_notification_config_by_type(db, notification_type=notification_type) is None:
        notification_service.seed_notification_configs(db)
        db.flush()
    try:
        row = notification_crud.update_notification_config(
            db,
            notification_type=notification_type,
            data=payload,
        )
    except ValueError as exc:
        detail = str(exc)
        lower = detail.lower()
        if "not found" in lower:
            raise HTTPException(status_code=404, detail=detail)
        if "locked" in lower:
            raise HTTPException(status_code=409, detail=detail)
        raise HTTPException(status_code=400, detail=detail)

    db.commit()
    return NotificationConfigOut.from_orm(row)


@router.post("/send", response_model=list[NotificationOut], dependencies=[Depends(get_current_admin)])
def send_custom_notification(
    payload: CustomNotificationCreate,
    db: Session = Depends(get_db),
    current_admin: AppUser = Depends(get_current_admin),
):
    rows = notification_service.send_custom_notification(
        db,
        sender_id=current_admin.id,
        recipient_ids=payload.recipient_ids,
        title=payload.title,
        body=payload.body,
        send_email_enabled=payload.send_email,
    )
    db.commit()
    return [NotificationOut.from_orm(row) for row in rows]


@router.post("/send-price-update", response_model=list[NotificationOut], dependencies=[Depends(get_current_admin)])
def send_price_update_notification(
    payload: PriceUpdateNotificationIn,
    db: Session = Depends(get_db),
    current_admin: AppUser = Depends(get_current_admin),
):
    rows = notification_service.send_price_update_notification(
        db,
        updated_items=payload.updated_items,
        performed_by=current_admin.id,
        message=payload.message,
    )
    db.commit()
    return [NotificationOut.from_orm(row) for row in rows]


@router.get("/email-jobs", response_model=NotificationEmailJobPageOut, dependencies=[Depends(get_current_admin)])
def list_email_jobs(
    page: int = Query(default=1, ge=1),
    limit: int = Query(default=50, ge=1, le=200),
    status: str | None = Query(default=None, pattern="^(pending|processing|failed|sent|dead_letter)$"),
    db: Session = Depends(get_db),
):
    rows, total = notification_crud.get_notification_email_jobs(
        db,
        page=page,
        limit=limit,
        status=status,
    )
    meta = notification_crud.build_page_meta(total=total, page=page, limit=limit)
    return NotificationEmailJobPageOut(
        items=[NotificationEmailJobOut.from_orm(row) for row in rows],
        **meta,
    )


@router.post("/email-jobs/process", response_model=NotificationEmailJobProcessOut, dependencies=[Depends(get_current_admin)])
def process_email_jobs(
    limit: int = Query(default=50, ge=1, le=500),
    db: Session = Depends(get_db),
):
    result = notification_service.process_email_jobs(db, limit=limit)
    db.commit()
    return NotificationEmailJobProcessOut(**result)
