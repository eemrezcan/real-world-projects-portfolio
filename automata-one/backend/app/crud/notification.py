from __future__ import annotations

from datetime import datetime, timezone
from math import ceil
from uuid import UUID

from sqlalchemy import desc
from sqlalchemy.orm import Session

from app.models.notification import Notification
from app.models.notification_config import NotificationConfig
from app.models.notification_email_job import NotificationEmailJob


def get_notifications(
    db: Session,
    user_id: UUID,
    *,
    page: int = 1,
    limit: int = 20,
    unread_only: bool = False,
    notification_type: str | None = None,
) -> tuple[list[Notification], int]:
    query = db.query(Notification).filter(Notification.recipient_id == user_id)
    if unread_only:
        query = query.filter(Notification.is_read == False)  # noqa: E712
    if notification_type:
        query = query.filter(Notification.notification_type == notification_type)

    total = query.order_by(None).count()
    items = (
        query.order_by(desc(Notification.created_at), desc(Notification.id))
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )
    return items, total


def get_unread_count(db: Session, user_id: UUID) -> int:
    return (
        db.query(Notification)
        .filter(
            Notification.recipient_id == user_id,
            Notification.is_read == False,  # noqa: E712
        )
        .count()
    )


def get_notification_by_id_for_user(db: Session, *, notification_id: UUID, user_id: UUID) -> Notification | None:
    return (
        db.query(Notification)
        .filter(
            Notification.id == notification_id,
            Notification.recipient_id == user_id,
        )
        .first()
    )


def mark_as_read(db: Session, *, notification_id: UUID, user_id: UUID) -> Notification:
    row = get_notification_by_id_for_user(db, notification_id=notification_id, user_id=user_id)
    if row is None:
        raise ValueError("Notification not found")
    if not row.is_read:
        row.is_read = True
        row.read_at = datetime.now(timezone.utc)
        db.add(row)
        db.flush()
    return row


def mark_all_as_read(db: Session, *, user_id: UUID) -> int:
    rows = (
        db.query(Notification)
        .filter(
            Notification.recipient_id == user_id,
            Notification.is_read == False,  # noqa: E712
        )
        .all()
    )
    now_ts = datetime.now(timezone.utc)
    for row in rows:
        row.is_read = True
        row.read_at = now_ts
        db.add(row)
    db.flush()
    return len(rows)


def get_notification_configs(db: Session) -> list[NotificationConfig]:
    return (
        db.query(NotificationConfig)
        .order_by(NotificationConfig.notification_type.asc())
        .all()
    )


def get_notification_config_by_type(db: Session, *, notification_type: str) -> NotificationConfig | None:
    return (
        db.query(NotificationConfig)
        .filter(NotificationConfig.notification_type == notification_type)
        .first()
    )


def update_notification_config(
    db: Session,
    *,
    notification_type: str,
    data,
) -> NotificationConfig:
    row = get_notification_config_by_type(db, notification_type=notification_type)
    if row is None:
        raise ValueError("Notification config not found")
    if row.is_locked:
        raise ValueError("Locked notification config cannot be updated")

    payload = data.dict(exclude_unset=True)
    for field in ["is_enabled", "send_email", "send_in_app", "recipients", "title_template", "body_template"]:
        if field in payload:
            setattr(row, field, payload[field])
    db.add(row)
    db.flush()
    return row


def create_notification_email_job(
    db: Session,
    *,
    notification_id: UUID,
    recipient_id: UUID,
    recipient_email: str,
    subject: str,
    body_html: str,
    max_attempts: int = 5,
) -> NotificationEmailJob:
    existing = (
        db.query(NotificationEmailJob)
        .filter(NotificationEmailJob.notification_id == notification_id)
        .first()
    )
    if existing is not None:
        return existing
    row = NotificationEmailJob(
        notification_id=notification_id,
        recipient_id=recipient_id,
        recipient_email=recipient_email,
        subject=subject,
        body_html=body_html,
        status="pending",
        attempt_count=0,
        max_attempts=max(int(max_attempts), 1),
    )
    db.add(row)
    db.flush()
    return row


def get_notification_email_jobs(
    db: Session,
    *,
    page: int = 1,
    limit: int = 50,
    status: str | None = None,
) -> tuple[list[NotificationEmailJob], int]:
    query = db.query(NotificationEmailJob)
    if status:
        query = query.filter(NotificationEmailJob.status == status)
    total = query.order_by(None).count()
    rows = (
        query.order_by(desc(NotificationEmailJob.created_at), desc(NotificationEmailJob.id))
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )
    return rows, total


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
