from __future__ import annotations

import html
from datetime import datetime, timedelta, timezone
from uuid import UUID

from sqlalchemy.orm import Session

from app.core.mailer import brand_subject, send_email
from app.crud import notification as notification_crud
from app.models.app_user import AppUser
from app.models.notification import Notification
from app.models.notification_config import NotificationConfig
from app.models.notification_email_job import NotificationEmailJob
from app.models.order import Order


DEFAULT_NOTIFICATION_CONFIGS: list[dict] = [
    {"notification_type": "order_created", "is_locked": False, "recipients": "owner_and_admin"},
    {"notification_type": "order_confirmed", "is_locked": False, "recipients": "owner_only"},
    {"notification_type": "order_status_changed", "is_locked": False, "recipients": "owner_only"},
    {"notification_type": "order_cancelled", "is_locked": False, "recipients": "owner_and_admin"},
    {"notification_type": "change_order_by_dealer", "is_locked": True, "recipients": "admin_only"},
    {"notification_type": "change_order_approved", "is_locked": False, "recipients": "owner_only"},
    {"notification_type": "change_order_rejected", "is_locked": False, "recipients": "owner_only"},
    {"notification_type": "production_started", "is_locked": False, "recipients": "owner_only"},
    {"notification_type": "production_stage_completed", "is_locked": False, "recipients": "owner_only"},
    {"notification_type": "production_completed", "is_locked": False, "recipients": "owner_only"},
    {"notification_type": "production_delayed", "is_locked": False, "recipients": "owner_and_admin"},
    {"notification_type": "delivery_scheduled", "is_locked": False, "recipients": "owner_only"},
    {"notification_type": "delivery_in_transit", "is_locked": False, "recipients": "owner_only"},
    {"notification_type": "delivery_completed", "is_locked": False, "recipients": "owner_only"},
    {"notification_type": "payment_received", "is_locked": False, "recipients": "owner_only"},
    {"notification_type": "payment_overdue", "is_locked": False, "recipients": "owner_and_admin"},
    {"notification_type": "price_update", "is_locked": False, "recipients": "all_dealers"},
    {"notification_type": "custom_message", "is_locked": False, "recipients": "owner_and_admin"},
    {"notification_type": "stock_low", "is_locked": False, "recipients": "admin_only"},
]


EMAIL_TEMPLATES: dict[str, str] = {
    "order_created": (
        "<h2>Yeni Sipariş Oluşturuldu</h2>"
        "<p>Sipariş: <strong>{order_code}</strong></p>"
        "<p>Müşteri: {customer_name}</p>"
        "<p>Toplam: {grand_total} TL</p>"
    ),
    "order_status_changed": (
        "<h2>Sipariş Durumu Değişti</h2>"
        "<p>Sipariş: <strong>{order_code}</strong></p>"
        "<p>Eski durum: {old_status}</p>"
        "<p>Yeni durum: <strong>{new_status}</strong></p>"
    ),
}

EMAIL_JOB_MAX_ATTEMPTS = 5
EMAIL_RETRY_MAX_DELAY_MINUTES = 60


class _SafeTemplateDict(dict):
    def __missing__(self, key: str) -> str:
        return "{" + str(key) + "}"


def _render_text_template(template: str | None, context: dict, *, fallback: str) -> str:
    raw_template = str(template or "").strip()
    if not raw_template:
        return fallback
    try:
        rendered = raw_template.format_map(_SafeTemplateDict(context))
    except Exception:
        return fallback
    return str(rendered)


def _text_to_html(value: str) -> str:
    safe = html.escape(str(value or ""))
    lines = [line for line in safe.splitlines() if line.strip()]
    if not lines:
        return "<p></p>"
    return "".join(f"<p>{line}</p>" for line in lines)


def render_email(template_key: str, context: dict) -> str:
    template = EMAIL_TEMPLATES.get(template_key)
    if not template:
        body = str(context.get("body") or "")
        return f"<p>{body}</p>"
    try:
        return template.format(**context)
    except Exception:
        return f"<p>{str(context.get('body') or '')}</p>"


def seed_notification_configs(db: Session) -> int:
    created = 0
    for cfg in DEFAULT_NOTIFICATION_CONFIGS:
        existing = notification_crud.get_notification_config_by_type(
            db,
            notification_type=cfg["notification_type"],
        )
        if existing is not None:
            continue
        row = NotificationConfig(
            notification_type=cfg["notification_type"],
            is_enabled=True,
            send_email=True,
            send_in_app=True,
            recipients=cfg["recipients"],
            is_locked=cfg["is_locked"],
            title_template=None,
            body_template=None,
        )
        db.add(row)
        created += 1
    db.flush()
    return created


def _resolve_channels(config: NotificationConfig, *, force_email: bool | None = None) -> list[str]:
    channels: list[str] = []
    if config.send_in_app:
        channels.append("in_app")
    if force_email is True or config.send_email:
        channels.append("email")
    if not channels:
        channels.append("in_app")
    return channels


def _next_retry_delay_minutes(attempt_count: int) -> int:
    attempt = max(int(attempt_count), 1)
    return min(2 ** (attempt - 1), EMAIL_RETRY_MAX_DELAY_MINUTES)


def send_notification(
    db: Session,
    *,
    notification_type: str,
    recipients: list[UUID],
    title: str,
    body: str,
    reference_type: str | None = None,
    reference_id: UUID | None = None,
    template_vars: dict | None = None,
    force_email: bool | None = None,
) -> list[Notification]:
    if not recipients:
        return []

    config = notification_crud.get_notification_config_by_type(db, notification_type=notification_type)
    if config is None:
        seed_notification_configs(db)
        config = notification_crud.get_notification_config_by_type(db, notification_type=notification_type)
    if config is None:
        return []

    if not config.is_enabled and not config.is_locked:
        return []

    unique_recipients = list({recipient_id for recipient_id in recipients})
    channels = _resolve_channels(config, force_email=force_email)
    out: list[Notification] = []
    for recipient_id in unique_recipients:
        recipient = db.query(AppUser).filter(AppUser.id == recipient_id).first()
        context = dict(template_vars or {})
        if recipient is not None:
            context.setdefault("recipient_name", str(getattr(recipient, "name", "") or ""))
            context.setdefault("recipient_email", str(getattr(recipient, "email", "") or ""))
        context.setdefault("title", title)
        context.setdefault("body", body)

        rendered_title = _render_text_template(config.title_template, context, fallback=title)
        context["title"] = rendered_title
        rendered_body = _render_text_template(config.body_template, context, fallback=body)
        context["body"] = rendered_body

        row = Notification(
            recipient_id=recipient_id,
            notification_type=notification_type,
            title=rendered_title,
            body=rendered_body,
            body_html=None,
            reference_type=reference_type,
            reference_id=reference_id,
            is_read=False,
            channels=channels,
            email_sent=False,
        )
        db.add(row)
        db.flush()

        if "email" in channels:
            if recipient is not None and recipient.email:
                if str(config.body_template or "").strip():
                    html_body = _text_to_html(rendered_body)
                else:
                    html_body = render_email(notification_type, context)
                row.body_html = html_body
                db.add(row)
                db.flush()
                notification_crud.create_notification_email_job(
                    db,
                    notification_id=row.id,
                    recipient_id=recipient_id,
                    recipient_email=recipient.email,
                    subject=brand_subject(rendered_title),
                    body_html=html_body,
                    max_attempts=EMAIL_JOB_MAX_ATTEMPTS,
                )
        out.append(row)
    return out


def _get_admin_ids(db: Session) -> list[UUID]:
    rows = db.query(AppUser.id).filter(AppUser.role == "admin", AppUser.is_deleted == False).all()  # noqa: E712
    return [row.id for row in rows]


def _get_dealer_ids(db: Session) -> list[UUID]:
    rows = db.query(AppUser.id).filter(AppUser.role == "dealer", AppUser.is_deleted == False).all()  # noqa: E712
    return [row.id for row in rows]


def _resolve_order_recipients(
    db: Session,
    *,
    order: Order,
    recipient_policy: str,
    extra_recipients: list[UUID] | None = None,
) -> list[UUID]:
    recipients: set[UUID] = set(extra_recipients or [])
    owner_id = order.tenant_id
    policy = str(recipient_policy or "").strip().lower()
    if policy == "admin_only":
        recipients.update(_get_admin_ids(db))
    elif policy in {"dealer_only", "owner_only"}:
        # Legacy behavior: dealer_only targets the order owner.
        recipients.add(owner_id)
    elif policy == "all_dealers":
        recipients.update(_get_dealer_ids(db))
    elif policy in {"owner_and_admin", "all"}:
        # Legacy "all" stays scoped to owner + admins to avoid global fanout.
        recipients.update(_get_admin_ids(db))
        recipients.add(owner_id)
    else:
        recipients.update(_get_admin_ids(db))
        recipients.add(owner_id)
    return list(recipients)


def _build_order_message(notification_type: str, order: Order, extra_context: dict | None = None) -> tuple[str, str]:
    context = extra_context or {}
    code = order.order_code
    status = order.status
    if notification_type == "order_created":
        return (
            f"Yeni Sipariş: {code}",
            f"{code} kodlu sipariş oluşturuldu.",
        )
    if notification_type == "order_confirmed":
        return (
            f"Sipariş Onaylandı: {code}",
            f"{code} kodlu sipariş onaylandı.",
        )
    if notification_type == "order_cancelled":
        return (
            f"Sipariş İptal: {code}",
            f"{code} kodlu sipariş iptal edildi.",
        )
    if notification_type == "payment_received":
        return (
            f"Ödeme Alındı: {code}",
            f"{code} siparişi için ödeme kaydı eklendi.",
        )
    if notification_type == "delivery_scheduled":
        return (
            f"Teslimat Planlandı: {code}",
            f"{code} siparişi için teslimat planlandı.",
        )
    if notification_type == "delivery_in_transit":
        return (
            f"Sevkiyat Başladı: {code}",
            f"{code} siparişi sevkiyata çıktı.",
        )
    if notification_type == "delivery_completed":
        return (
            f"Teslimat Tamamlandı: {code}",
            f"{code} siparişi teslim edildi.",
        )
    if notification_type == "production_stage_completed":
        stage_name = str(context.get("stage_name") or "Aşama")
        return (
            f"Üretim Aşaması Tamamlandı: {code}",
            f"{code} siparişinde {stage_name} aşaması tamamlandı.",
        )
    if notification_type == "production_started":
        return (
            f"Üretim Başladı: {code}",
            f"{code} siparişi üretime alındı.",
        )
    if notification_type == "change_order_by_dealer":
        return (
            f"Değişiklik Talebi: {code}",
            f"{code} siparişi için bayi değişiklik talebi oluşturdu.",
        )
    if notification_type == "change_order_approved":
        return (
            f"Değişiklik Onaylandı: {code}",
            f"{code} siparişi değişiklik talebi onaylandı.",
        )
    if notification_type == "change_order_rejected":
        return (
            f"Değişiklik Reddedildi: {code}",
            f"{code} siparişi değişiklik talebi reddedildi.",
        )
    return (
        f"Sipariş Bildirimi: {code}",
        f"{code} siparişinde durum güncellendi: {status}.",
    )


def send_order_notification(
    db: Session,
    *,
    order: Order,
    notification_type: str,
    extra_recipients: list[UUID] | None = None,
    extra_context: dict | None = None,
) -> list[Notification]:
    config = notification_crud.get_notification_config_by_type(db, notification_type=notification_type)
    if config is None:
        seed_notification_configs(db)
        config = notification_crud.get_notification_config_by_type(db, notification_type=notification_type)
    if config is None:
        return []

    recipients = _resolve_order_recipients(
        db,
        order=order,
        recipient_policy=config.recipients,
        extra_recipients=extra_recipients,
    )
    title, body = _build_order_message(notification_type, order, extra_context=extra_context)
    template_vars = {
        "order_code": order.order_code,
        "customer_name": getattr(order, "customer_name", None) or "",
        "grand_total": str(order.grand_total),
        "old_status": str((extra_context or {}).get("old_status") or ""),
        "new_status": str((extra_context or {}).get("new_status") or ""),
        "body": body,
    }
    return send_notification(
        db,
        notification_type=notification_type,
        recipients=recipients,
        title=title,
        body=body,
        reference_type="order",
        reference_id=order.id,
        template_vars=template_vars,
    )


def send_custom_notification(
    db: Session,
    *,
    sender_id: UUID,
    recipient_ids: list[UUID],
    title: str,
    body: str,
    send_email_enabled: bool = True,
) -> list[Notification]:
    _ = sender_id
    return send_notification(
        db,
        notification_type="custom_message",
        recipients=recipient_ids,
        title=title,
        body=body,
        reference_type=None,
        reference_id=None,
        template_vars={"body": body},
        force_email=send_email_enabled,
    )


def send_price_update_notification(
    db: Session,
    *,
    updated_items: list[dict],
    performed_by: UUID,
    message: str | None = None,
) -> list[Notification]:
    _ = performed_by
    recipient_ids = _get_dealer_ids(db)
    if not recipient_ids:
        return []

    body: str
    if message:
        body = message
    elif not updated_items:
        body = "Fiyat güncellemesi yapıldı."
    else:
        lines = [f"{len(updated_items)} kalemde fiyat güncellemesi yapıldı:"]
        for item in updated_items[:10]:
            item_type = str(item.get("item_type") or "item")
            item_name = str(item.get("item_name") or item.get("item_id") or "Bilinmeyen kalem")
            raw_changes = item.get("changes")
            if isinstance(raw_changes, dict) and raw_changes:
                change_chunks: list[str] = []
                for field, payload in raw_changes.items():
                    if isinstance(payload, dict):
                        old_value = payload.get("old")
                        new_value = payload.get("new")
                        change_chunks.append(f"{field}: {old_value} -> {new_value}")
                    else:
                        change_chunks.append(f"{field}: {payload}")
                details = "; ".join(change_chunks[:4])
                lines.append(f"- {item_name} ({item_type}) [{details}]")
            else:
                lines.append(f"- {item_name} ({item_type})")
        remaining = max(len(updated_items) - 10, 0)
        if remaining > 0:
            lines.append(f"+{remaining} kalem daha")
        body = "\n".join(lines)

    return send_notification(
        db,
        notification_type="price_update",
        recipients=recipient_ids,
        title="Fiyat Güncellemesi",
        body=body,
        reference_type=None,
        reference_id=None,
        template_vars={"body": body},
    )


def process_email_jobs(db: Session, *, limit: int = 50) -> dict:
    now_ts = datetime.now(timezone.utc)
    rows = (
        db.query(NotificationEmailJob)
        .filter(
            NotificationEmailJob.status.in_(("pending", "failed")),
            NotificationEmailJob.next_attempt_at <= now_ts,
        )
        .order_by(NotificationEmailJob.next_attempt_at.asc(), NotificationEmailJob.created_at.asc())
        .with_for_update(skip_locked=True)
        .limit(limit)
        .all()
    )
    if not rows:
        return {"processed": 0, "sent": 0, "failed": 0, "dead_letter": 0}

    sent_count = 0
    failed_count = 0
    dead_count = 0
    for row in rows:
        row.status = "processing"
        row.last_attempt_at = now_ts
        row.attempt_count = int(row.attempt_count or 0) + 1
        db.add(row)
        db.flush()

        try:
            send_email(row.recipient_email, row.subject, row.body_html)
            row.status = "sent"
            row.sent_at = datetime.now(timezone.utc)
            row.last_error = None
            db.add(row)

            notif = db.query(Notification).filter(Notification.id == row.notification_id).first()
            if notif is not None:
                notif.email_sent = True
                notif.email_sent_at = row.sent_at
                notif.body_html = row.body_html
                db.add(notif)
            db.flush()
            sent_count += 1
        except Exception as exc:
            if row.attempt_count >= int(row.max_attempts or EMAIL_JOB_MAX_ATTEMPTS):
                row.status = "dead_letter"
                dead_count += 1
            else:
                row.status = "failed"
                delay_min = _next_retry_delay_minutes(row.attempt_count)
                row.next_attempt_at = datetime.now(timezone.utc) + timedelta(minutes=delay_min)
                failed_count += 1
            row.last_error = str(exc)
            db.add(row)
            db.flush()

    return {
        "processed": len(rows),
        "sent": sent_count,
        "failed": failed_count,
        "dead_letter": dead_count,
    }
