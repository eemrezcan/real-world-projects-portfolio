from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.cart_approval_audit_event import CartApprovalAuditEvent
from app.models.cart_approval_metric_counter import CartApprovalMetricCounter
from app.models.cart_price_sync_retry_cooldown import CartPriceSyncRetryCooldown


def _normalize_reason_codes(reason_codes: list[str] | tuple[str, ...] | set[str] | None) -> list[str]:
    normalized: list[str] = []
    for reason_code in reason_codes or []:
        cleaned = str(reason_code or "").strip()
        if not cleaned or cleaned in normalized:
            continue
        normalized.append(cleaned)
    return normalized


def create_audit_event(
    db: Session,
    *,
    cart_id: UUID,
    actor_id: UUID | None,
    action: str,
    outcome: str,
    details: dict[str, object] | None = None,
    reason_codes: list[str] | tuple[str, ...] | set[str] | None = None,
    source: str = "approval",
    created_at: datetime | None = None,
) -> CartApprovalAuditEvent:
    row = CartApprovalAuditEvent(
        cart_id=cart_id,
        actor_id=actor_id,
        action=action,
        outcome=outcome,
        details=details or {},
        reason_codes=_normalize_reason_codes(reason_codes),
        source=source,
        created_at=created_at or datetime.now(timezone.utc),
    )
    db.add(row)
    db.flush()
    return row


def list_audit_events(
    db: Session,
    *,
    cart_id: UUID | None = None,
    limit: int = 1000,
) -> list[CartApprovalAuditEvent]:
    query = db.query(CartApprovalAuditEvent)
    if cart_id is not None:
        query = query.filter(CartApprovalAuditEvent.cart_id == cart_id)
    return (
        query.order_by(
            CartApprovalAuditEvent.created_at.asc(),
            CartApprovalAuditEvent.id.asc(),
        )
        .limit(max(int(limit), 1))
        .all()
    )


def clear_audit_events(db: Session, *, cart_id: UUID | None = None) -> None:
    query = db.query(CartApprovalAuditEvent)
    if cart_id is not None:
        query = query.filter(CartApprovalAuditEvent.cart_id == cart_id)
    query.delete(synchronize_session=False)
    db.flush()


def record_cart_open_outcome(
    db: Session,
    *,
    cart_id: UUID,
    actor_id: UUID | None,
    outcome: str,
    reason_codes: list[str] | tuple[str, ...] | set[str] | None = None,
    details: dict[str, object] | None = None,
) -> None:
    normalized_reason_codes = _normalize_reason_codes(reason_codes)
    create_audit_event(
        db,
        cart_id=cart_id,
        actor_id=actor_id,
        action="cart_open_resolve",
        outcome=outcome,
        details=details,
        reason_codes=normalized_reason_codes,
        source="cart_open",
    )
    increment_metric_counter(
        db,
        metric_name="cart_open_resolve",
        outcome=outcome,
        cart_id=cart_id,
    )


def record_lifecycle_outcome(
    db: Session,
    *,
    cart_id: UUID,
    actor_id: UUID | None,
    action: str,
    outcome: str,
    reason_codes: list[str] | tuple[str, ...] | set[str] | None = None,
    details: dict[str, object] | None = None,
) -> None:
    normalized_reason_codes = _normalize_reason_codes(reason_codes)
    create_audit_event(
        db,
        cart_id=cart_id,
        actor_id=actor_id,
        action=action,
        outcome=outcome,
        details=details,
        reason_codes=normalized_reason_codes,
        source="order",
    )
    increment_metric_counter(
        db,
        metric_name=f"order_lifecycle_{action}",
        outcome=outcome,
        cart_id=cart_id,
    )


def increment_metric_counter(
    db: Session,
    *,
    metric_name: str,
    outcome: str,
    cart_id: UUID | None = None,
    increment_by: int = 1,
    observed_at: datetime | None = None,
) -> CartApprovalMetricCounter:
    row = (
        db.query(CartApprovalMetricCounter)
        .filter(
            CartApprovalMetricCounter.metric_name == metric_name,
            CartApprovalMetricCounter.outcome == outcome,
        )
        .with_for_update()
        .first()
    )
    if row is None:
        row = CartApprovalMetricCounter(
            metric_name=metric_name,
            outcome=outcome,
            count=0,
        )
    row.count = int(row.count or 0) + max(int(increment_by), 1)
    row.last_cart_id = cart_id
    row.updated_at = observed_at or datetime.now(timezone.utc)
    db.add(row)
    db.flush()
    return row


def get_metric_snapshot(db: Session) -> dict[str, int]:
    rows = db.query(CartApprovalMetricCounter).all()
    return {
        f"{row.metric_name}:{row.outcome}": int(row.count or 0)
        for row in rows
    }


def clear_metric_counters(db: Session) -> None:
    db.query(CartApprovalMetricCounter).delete(synchronize_session=False)
    db.flush()


def get_retry_cooldown_requested_at(
    db: Session,
    *,
    cart_id: UUID,
    actor_id: UUID,
) -> datetime | None:
    row = (
        db.query(CartPriceSyncRetryCooldown)
        .filter(
            CartPriceSyncRetryCooldown.cart_id == cart_id,
            CartPriceSyncRetryCooldown.actor_id == actor_id,
        )
        .first()
    )
    if row is None:
        return None
    return row.requested_at


def upsert_retry_cooldown_request(
    db: Session,
    *,
    cart_id: UUID,
    actor_id: UUID,
    requested_at: datetime | None = None,
) -> CartPriceSyncRetryCooldown:
    row = (
        db.query(CartPriceSyncRetryCooldown)
        .filter(
            CartPriceSyncRetryCooldown.cart_id == cart_id,
            CartPriceSyncRetryCooldown.actor_id == actor_id,
        )
        .with_for_update()
        .first()
    )
    if row is None:
        row = CartPriceSyncRetryCooldown(
            cart_id=cart_id,
            actor_id=actor_id,
        )
    row.requested_at = requested_at or datetime.now(timezone.utc)
    row.updated_at = row.requested_at
    db.add(row)
    db.flush()
    return row


def clear_retry_cooldown_state(
    db: Session,
    *,
    cart_id: UUID | None = None,
    actor_id: UUID | None = None,
) -> None:
    query = db.query(CartPriceSyncRetryCooldown)
    if cart_id is not None:
        query = query.filter(CartPriceSyncRetryCooldown.cart_id == cart_id)
    if actor_id is not None:
        query = query.filter(CartPriceSyncRetryCooldown.actor_id == actor_id)
    query.delete(synchronize_session=False)
    db.flush()
