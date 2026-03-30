from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional
from uuid import UUID, uuid4

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.models.cart_approval_runtime import CartApprovalRuntime


PROCESSING_LOCK_TIMEOUT_SECONDS = 300
LOCAL_FALLBACK_WORKER_MODE = "LOCAL_FALLBACK"
IMPACT_CONFIRMATION_TTL_SECONDS = 300
IMPACT_RUNTIME_PAYLOAD_VERSION = 2
LINEAGE_PREVIEW_TOKEN_TTL_SECONDS = 300


@dataclass(frozen=True)
class ImpactConfirmationRecord:
    confirmation_token: str | None
    impact_hash: str
    confirmation_expires_at: datetime | None
    requires_confirmation: bool
    action: str
    lineage_node_id: UUID
    expected_revision: int
    impacted_nodes: tuple[dict[str, object], ...]


@dataclass(frozen=True)
class LineagePreviewTokenRecord:
    freshness_token: str
    impact_confirmation_token: str | None
    expires_at: datetime
    lineage_node_id: UUID
    token_consumed: bool


@dataclass(frozen=True)
class LineageApplyReplayRecord:
    idempotency_key: str
    request_fingerprint: str
    result_payload: dict[str, object]
    created_at: datetime


def _copy_json_payload(payload: dict | None) -> dict | None:
    if payload is None:
        return None
    return dict(payload)


def _parse_runtime_datetime(value: object) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=timezone.utc)
    return parsed


def _split_sync_payload(payload: dict | None) -> tuple[dict | None, dict | None]:
    if not isinstance(payload, dict):
        return None, None
    if "price_sync" in payload or "impact_runtime" in payload:
        sync_payload = payload.get("price_sync")
        impact_runtime = payload.get("impact_runtime")
        return (
            dict(sync_payload) if isinstance(sync_payload, dict) else None,
            dict(impact_runtime) if isinstance(impact_runtime, dict) else None,
        )
    return dict(payload), None


def _merge_sync_payload(
    *,
    price_sync: dict | None,
    impact_runtime: dict | None,
) -> dict | None:
    sync_copy = _copy_json_payload(price_sync)
    impact_copy = _copy_json_payload(impact_runtime)
    if impact_copy is None:
        return sync_copy
    return {
        "price_sync": sync_copy,
        "impact_runtime": impact_copy,
    }


def _split_approval_payload(payload: dict | None) -> tuple[dict | None, dict | None]:
    if not isinstance(payload, dict):
        return None, None
    if "pending_approval" in payload or "freshness" in payload:
        pending_payload = payload.get("pending_approval")
        freshness_payload = payload.get("freshness")
        return (
            dict(pending_payload) if isinstance(pending_payload, dict) else None,
            dict(freshness_payload) if isinstance(freshness_payload, dict) else None,
        )
    return dict(payload), None


def _merge_approval_payload(
    *,
    pending_approval: dict | None,
    freshness: dict | None,
) -> dict | None:
    pending_copy = _copy_json_payload(pending_approval)
    freshness_copy = _copy_json_payload(freshness)
    if freshness_copy is None:
        return pending_copy
    return {
        "pending_approval": pending_copy,
        "freshness": freshness_copy,
    }


def _normalize_impacted_nodes_payload(
    impacted_nodes: Iterable[object] | None,
) -> list[dict[str, object]]:
    normalized: list[dict[str, object]] = []
    for item in impacted_nodes or ():
        if isinstance(item, dict):
            lineage_node_id = item.get("lineage_node_id")
            display_name = item.get("display_name")
            impact_reason_code = item.get("impact_reason_code")
            impact_scope = item.get("impact_scope")
        else:
            lineage_node_id = getattr(item, "lineage_node_id", None)
            display_name = getattr(item, "display_name", None)
            impact_reason_code = getattr(item, "impact_reason_code", None)
            impact_scope = getattr(item, "impact_scope", None)
        if lineage_node_id is None:
            continue
        normalized.append(
            {
                "lineage_node_id": str(lineage_node_id),
                "display_name": str(display_name or ""),
                "impact_reason_code": str(impact_reason_code or ""),
                "impact_scope": str(impact_scope or ""),
            }
        )
    normalized.sort(
        key=lambda item: (
            str(item.get("impact_scope") or ""),
            str(item.get("impact_reason_code") or ""),
            str(item.get("lineage_node_id") or ""),
        )
    )
    return normalized


def build_impact_hash(
    *,
    action: str,
    lineage_node_id: UUID,
    expected_revision: int,
    impacted_nodes: Iterable[object] | None,
) -> str:
    payload = {
        "action": str(action),
        "lineage_node_id": str(lineage_node_id),
        "expected_revision": max(int(expected_revision), 0),
        "impacted_nodes": _normalize_impacted_nodes_payload(impacted_nodes),
    }
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return f"sha256:{digest}"


def _prune_impact_confirmations(
    confirmations: dict[str, object] | None,
    *,
    observed_at: datetime,
) -> dict[str, object]:
    if not isinstance(confirmations, dict):
        return {}
    active: dict[str, object] = {}
    for token, payload in confirmations.items():
        if not isinstance(payload, dict):
            continue
        expires_at = _parse_runtime_datetime(payload.get("expires_at"))
        consumed_at = _parse_runtime_datetime(payload.get("consumed_at"))
        if consumed_at is not None:
            continue
        if expires_at is None or expires_at <= observed_at:
            continue
        active[str(token)] = dict(payload)
    return active


def _impact_summary_from_nodes(
    *,
    action: str,
    impact_hash: str,
    requires_confirmation: bool,
    confirmation_token: str | None,
    confirmation_expires_at: datetime | None,
    impacted_nodes: list[dict[str, object]],
    expected_revision: int,
    observed_at: datetime,
) -> dict[str, object]:
    top_reason_codes = list(
        dict.fromkeys(
            str(item.get("impact_reason_code") or "")
            for item in impacted_nodes
            if str(item.get("impact_reason_code") or "")
        )
    )
    return {
        "action": str(action),
        "impact_hash": impact_hash,
        "requires_confirmation": bool(requires_confirmation),
        "impacted_count": len(impacted_nodes),
        "top_reason_codes": top_reason_codes,
        "confirmation_token": confirmation_token,
        "confirmation_expires_at": (
            confirmation_expires_at.astimezone(timezone.utc).isoformat()
            if confirmation_expires_at is not None
            else None
        ),
        "expected_revision": max(int(expected_revision), 0),
        "updated_at": observed_at.astimezone(timezone.utc).isoformat(),
    }


def _normalize_reason_code_list(values: object) -> list[str]:
    normalized: list[str] = []
    if isinstance(values, (list, tuple, set)):
        iterable = values
    elif values in (None, ""):
        iterable = []
    else:
        iterable = [values]
    for value in iterable:
        reason_code = str(value or "").strip()
        if not reason_code or reason_code in normalized:
            continue
        normalized.append(reason_code)
    return normalized


def normalize_impact_runtime_payload(
    payload: dict | None,
    *,
    observed_at: datetime | None = None,
) -> dict | None:
    if payload is None or not isinstance(payload, dict):
        return None

    now = observed_at or datetime.now(timezone.utc)
    runtime_payload = dict(payload)
    runtime_payload["payload_version"] = IMPACT_RUNTIME_PAYLOAD_VERSION
    runtime_payload["confirmations"] = _prune_impact_confirmations(
        runtime_payload.get("confirmations"),
        observed_at=now,
    )

    latest_publish_impact = runtime_payload.get("latest_publish_impact")
    if isinstance(latest_publish_impact, dict):
        normalized_publish_impact = dict(latest_publish_impact)
        normalized_publish_impact["action"] = str(normalized_publish_impact.get("action") or "")
        normalized_publish_impact["impact_hash"] = str(normalized_publish_impact.get("impact_hash") or "")
        normalized_publish_impact["requires_confirmation"] = bool(
            normalized_publish_impact.get("requires_confirmation", False)
        )
        normalized_publish_impact["impacted_count"] = max(
            int(normalized_publish_impact.get("impacted_count") or 0),
            0,
        )
        normalized_publish_impact["top_reason_codes"] = _normalize_reason_code_list(
            normalized_publish_impact.get("top_reason_codes")
        )
        normalized_publish_impact["confirmation_token"] = (
            str(normalized_publish_impact.get("confirmation_token"))
            if normalized_publish_impact.get("confirmation_token") not in (None, "")
            else None
        )
        expires_at = _parse_runtime_datetime(normalized_publish_impact.get("confirmation_expires_at"))
        normalized_publish_impact["confirmation_expires_at"] = (
            expires_at.astimezone(timezone.utc).isoformat()
            if expires_at is not None
            else None
        )
        normalized_publish_impact["expected_revision"] = max(
            int(normalized_publish_impact.get("expected_revision") or 0),
            0,
        )
        updated_at = _parse_runtime_datetime(normalized_publish_impact.get("updated_at")) or now
        normalized_publish_impact["updated_at"] = updated_at.astimezone(timezone.utc).isoformat()
        runtime_payload["latest_publish_impact"] = normalized_publish_impact
    elif "latest_publish_impact" in runtime_payload:
        runtime_payload.pop("latest_publish_impact", None)

    return runtime_payload


def raise_impact_confirmation_required(*, cart_id: UUID, lineage_node_id: UUID) -> None:
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "error_code": "IMPACT_CONFIRMATION_REQUIRED",
            "message": "Action requires explicit impact confirmation.",
            "details": {
                "cart_id": str(cart_id),
                "lineage_node_id": str(lineage_node_id),
            },
            "retryable": True,
        },
    )


def raise_impact_confirmation_expired(*, cart_id: UUID, lineage_node_id: UUID) -> None:
    raise HTTPException(
        status_code=status.HTTP_409_CONFLICT,
        detail={
            "error_code": "IMPACT_CONFIRMATION_EXPIRED",
            "message": "Impact confirmation expired; re-run preview before retrying.",
            "details": {
                "cart_id": str(cart_id),
                "lineage_node_id": str(lineage_node_id),
            },
            "retryable": True,
        },
    )


def _prune_if_empty(db: Session, row: CartApprovalRuntime) -> None:
    if row.sync_state is not None or row.approval_state is not None:
        return
    if row.processing_lock_token is not None or row.processing_locked_at is not None:
        return
    if (
        row.lineage_node_id is not None
        or row.freshness_token is not None
        or row.impact_confirmation_token is not None
        or row.expires_at is not None
    ):
        return
    db.delete(row)
    db.flush()


def get_lineage_preview_token_state(
    db: Session,
    *,
    cart_id: UUID,
) -> dict[str, object] | None:
    row = get_runtime_row(db, cart_id=cart_id)
    if row is None:
        return None
    freshness_token = str(getattr(row, "freshness_token", "") or "")
    impact_confirmation_token = (
        str(getattr(row, "impact_confirmation_token", ""))
        if getattr(row, "impact_confirmation_token", None) not in (None, "")
        else None
    )
    lineage_node_id = getattr(row, "lineage_node_id", None)
    expires_at = getattr(row, "expires_at", None)
    if not freshness_token and impact_confirmation_token is None and lineage_node_id is None and expires_at is None:
        return None
    return {
        "cart_id": cart_id,
        "lineage_node_id": lineage_node_id,
        "freshness_token": freshness_token or None,
        "impact_confirmation_token": impact_confirmation_token,
        "token_consumed": bool(getattr(row, "token_consumed", False)),
        "expires_at": expires_at,
    }


def issue_lineage_preview_tokens(
    db: Session,
    *,
    cart_id: UUID,
    lineage_node_id: UUID,
    requires_confirmation: bool,
    observed_at: datetime | None = None,
    ttl_seconds: int = LINEAGE_PREVIEW_TOKEN_TTL_SECONDS,
) -> LineagePreviewTokenRecord:
    now = observed_at or datetime.now(timezone.utc)
    expires_at = now + timedelta(seconds=max(int(ttl_seconds), 1))
    freshness_token = f"lf_{now.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{uuid4().hex[:12]}"
    impact_confirmation_token = (
        f"lic_{uuid4().hex[:12]}"
        if requires_confirmation
        else None
    )

    row = get_or_create_runtime_row(db, cart_id=cart_id, for_update=True)
    row.lineage_node_id = lineage_node_id
    row.freshness_token = freshness_token
    row.impact_confirmation_token = impact_confirmation_token
    row.token_consumed = False
    row.expires_at = expires_at
    db.add(row)
    db.flush()
    return LineagePreviewTokenRecord(
        freshness_token=freshness_token,
        impact_confirmation_token=impact_confirmation_token,
        expires_at=expires_at,
        lineage_node_id=lineage_node_id,
        token_consumed=False,
    )


def consume_lineage_preview_tokens(
    db: Session,
    *,
    cart_id: UUID,
    lineage_node_id: UUID,
    freshness_token: str,
    impact_confirmation_token: str | None = None,
    observed_at: datetime | None = None,
) -> dict[str, object]:
    now = observed_at or datetime.now(timezone.utc)
    row = get_runtime_row(db, cart_id=cart_id, for_update=True)
    if row is None:
        raise ValueError("LINEAGE_PREVIEW_STALE")

    expires_at = getattr(row, "expires_at", None)
    stored_lineage_node_id = getattr(row, "lineage_node_id", None)
    stored_freshness_token = str(getattr(row, "freshness_token", "") or "")
    stored_confirmation_token = (
        str(getattr(row, "impact_confirmation_token", ""))
        if getattr(row, "impact_confirmation_token", None) not in (None, "")
        else None
    )
    if (
        stored_lineage_node_id != lineage_node_id
        or stored_freshness_token != str(freshness_token)
        or bool(getattr(row, "token_consumed", False))
        or expires_at is None
        or expires_at <= now
    ):
        raise ValueError("LINEAGE_PREVIEW_STALE")

    if stored_confirmation_token is not None:
        if not impact_confirmation_token:
            raise ValueError("LINEAGE_IMPACT_CONFIRMATION_REQUIRED")
        if str(impact_confirmation_token) != stored_confirmation_token:
            raise ValueError("LINEAGE_IMPACT_CONFIRMATION_EXPIRED")

    row.token_consumed = True
    row.expires_at = now
    db.add(row)
    db.flush()
    return {
        "cart_id": cart_id,
        "lineage_node_id": stored_lineage_node_id,
        "freshness_token": stored_freshness_token,
        "impact_confirmation_token": stored_confirmation_token,
        "token_consumed": True,
        "expires_at": now,
    }


def get_lineage_apply_replay(
    db: Session,
    *,
    cart_id: UUID,
    idempotency_key: str,
) -> dict[str, object] | None:
    row = get_runtime_row(db, cart_id=cart_id)
    if row is None:
        return None
    _, impact_runtime = _split_sync_payload(row.sync_state)
    impact_runtime = normalize_impact_runtime_payload(impact_runtime)
    if not isinstance(impact_runtime, dict):
        return None
    replays = impact_runtime.get("lineage_apply_replays")
    if not isinstance(replays, dict):
        return None
    payload = replays.get(str(idempotency_key))
    return dict(payload) if isinstance(payload, dict) else None


def store_lineage_apply_replay(
    db: Session,
    *,
    cart_id: UUID,
    idempotency_key: str,
    request_fingerprint: str,
    result_payload: dict[str, object],
    observed_at: datetime | None = None,
) -> LineageApplyReplayRecord:
    now = observed_at or datetime.now(timezone.utc)
    row = get_or_create_runtime_row(db, cart_id=cart_id, for_update=True)
    sync_state, impact_runtime = _split_sync_payload(row.sync_state)
    runtime_payload = normalize_impact_runtime_payload(
        impact_runtime,
        observed_at=now,
    ) or {
        "payload_version": IMPACT_RUNTIME_PAYLOAD_VERSION,
        "confirmations": {},
    }
    replays = dict(runtime_payload.get("lineage_apply_replays") or {})
    replay_payload = {
        "idempotency_key": str(idempotency_key),
        "request_fingerprint": str(request_fingerprint),
        "result_payload": dict(result_payload or {}),
        "created_at": now.astimezone(timezone.utc).isoformat(),
    }
    replays[str(idempotency_key)] = replay_payload
    runtime_payload["lineage_apply_replays"] = replays
    row.sync_state = _merge_sync_payload(
        price_sync=sync_state,
        impact_runtime=runtime_payload,
    )
    db.add(row)
    db.flush()
    return LineageApplyReplayRecord(
        idempotency_key=str(idempotency_key),
        request_fingerprint=str(request_fingerprint),
        result_payload=dict(result_payload or {}),
        created_at=now,
    )


def get_runtime_row(
    db: Session,
    *,
    cart_id: UUID,
    for_update: bool = False,
) -> Optional[CartApprovalRuntime]:
    query = db.query(CartApprovalRuntime).filter(CartApprovalRuntime.cart_id == cart_id)
    if for_update:
        query = query.with_for_update()
    return query.first()


def get_or_create_runtime_row(
    db: Session,
    *,
    cart_id: UUID,
    for_update: bool = False,
) -> CartApprovalRuntime:
    row = get_runtime_row(db, cart_id=cart_id, for_update=for_update)
    if row is not None:
        return row

    row = CartApprovalRuntime(cart_id=cart_id)
    db.add(row)
    db.flush()
    if for_update:
        locked_row = get_runtime_row(db, cart_id=cart_id, for_update=True)
        if locked_row is not None:
            return locked_row
    return row


def clear_runtime_state(db: Session, *, cart_id: UUID | None = None) -> None:
    query = db.query(CartApprovalRuntime)
    if cart_id is not None:
        query = query.filter(CartApprovalRuntime.cart_id == cart_id)
    query.delete(synchronize_session=False)
    db.flush()


def list_runtime_rows(db: Session) -> list[CartApprovalRuntime]:
    return (
        db.query(CartApprovalRuntime)
        .order_by(CartApprovalRuntime.updated_at.asc(), CartApprovalRuntime.id.asc())
        .all()
    )


def get_sync_state(db: Session, *, cart_id: UUID) -> dict | None:
    row = get_runtime_row(db, cart_id=cart_id)
    if row is None:
        return None
    sync_state, _ = _split_sync_payload(row.sync_state)
    return _copy_json_payload(sync_state)


def set_sync_state(
    db: Session,
    *,
    cart_id: UUID,
    sync_state: dict | None,
    worker_mode: str | None = None,
) -> None:
    row = get_or_create_runtime_row(db, cart_id=cart_id)
    _, impact_runtime = _split_sync_payload(row.sync_state)
    row.sync_state = _merge_sync_payload(
        price_sync=sync_state,
        impact_runtime=impact_runtime,
    )
    if worker_mode is not None:
        row.last_worker_mode = worker_mode
    db.add(row)
    db.flush()
    _prune_if_empty(db, row)


def get_approval_state(db: Session, *, cart_id: UUID) -> dict | None:
    row = get_runtime_row(db, cart_id=cart_id)
    if row is None:
        return None
    pending_state, _ = _split_approval_payload(row.approval_state)
    return _copy_json_payload(pending_state)


def set_approval_state(
    db: Session,
    *,
    cart_id: UUID,
    approval_state: dict | None,
    clear_processing_lock: bool = False,
    worker_mode: str | None = None,
) -> None:
    row = get_or_create_runtime_row(db, cart_id=cart_id)
    _, freshness_state = _split_approval_payload(row.approval_state)
    row.approval_state = _merge_approval_payload(
        pending_approval=approval_state,
        freshness=freshness_state,
    )
    if clear_processing_lock:
        row.processing_lock_token = None
        row.processing_locked_at = None
    if worker_mode is not None:
        row.last_worker_mode = worker_mode
    db.add(row)
    db.flush()
    _prune_if_empty(db, row)


def claim_processing_lock(
    db: Session,
    *,
    cart_id: UUID,
    acceptable_statuses: Iterable[str],
    worker_mode: str = LOCAL_FALLBACK_WORKER_MODE,
    observed_at: datetime | None = None,
    timeout_seconds: int = PROCESSING_LOCK_TIMEOUT_SECONDS,
) -> dict | None:
    now = observed_at or datetime.now(timezone.utc)
    row = get_runtime_row(db, cart_id=cart_id, for_update=True)
    if row is None or not row.approval_state:
        return None

    approval_state, freshness_state = _split_approval_payload(row.approval_state)
    if approval_state is None:
        return None
    if approval_state.get("status") not in set(acceptable_statuses):
        return None

    lock_is_stale = False
    if row.processing_lock_token:
        if row.processing_locked_at is None:
            lock_is_stale = True
        else:
            expires_at = row.processing_locked_at + timedelta(seconds=max(int(timeout_seconds), 1))
            lock_is_stale = expires_at <= now

    if row.processing_lock_token and not lock_is_stale:
        return None

    row.processing_lock_token = uuid4().hex
    row.processing_locked_at = now
    row.last_worker_mode = worker_mode
    approval_state["status"] = "APPROVAL_COMMITTING"
    approval_state["updated_at"] = now.isoformat()
    row.approval_state = _merge_approval_payload(
        pending_approval=approval_state,
        freshness=freshness_state,
    )
    db.add(row)
    db.flush()
    return dict(approval_state)


def get_freshness_state(db: Session, *, cart_id: UUID) -> dict | None:
    row = get_runtime_row(db, cart_id=cart_id)
    if row is None:
        return None
    _, freshness_state = _split_approval_payload(row.approval_state)
    return _copy_json_payload(freshness_state)


def set_freshness_state(
    db: Session,
    *,
    cart_id: UUID,
    freshness_state: dict | None,
    worker_mode: str | None = None,
) -> None:
    row = get_or_create_runtime_row(db, cart_id=cart_id)
    pending_state, _ = _split_approval_payload(row.approval_state)
    row.approval_state = _merge_approval_payload(
        pending_approval=pending_state,
        freshness=freshness_state,
    )
    if worker_mode is not None:
        row.last_worker_mode = worker_mode
    db.add(row)
    db.flush()
    _prune_if_empty(db, row)


def issue_freshness_token(
    db: Session,
    *,
    cart_id: UUID,
    cart_revision: int,
    ttl_seconds: int,
    observed_at: datetime | None = None,
) -> str:
    now = observed_at or datetime.now(timezone.utc)
    expires_at = now + timedelta(seconds=max(int(ttl_seconds), 1))
    token = f"fr_{now.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{max(int(cart_revision), 0)}_{uuid4().hex[:12]}"
    set_freshness_state(
        db,
        cart_id=cart_id,
        freshness_state={
            "token": token,
            "cart_revision": max(int(cart_revision), 0),
            "issued_at": now.isoformat(),
            "expires_at": expires_at.isoformat(),
            "consumed_at": None,
        },
    )
    return token


def consume_freshness_token(
    db: Session,
    *,
    cart_id: UUID,
    token: str,
    cart_revision: int,
    observed_at: datetime | None = None,
) -> dict:
    now = observed_at or datetime.now(timezone.utc)
    row = get_runtime_row(db, cart_id=cart_id, for_update=True)
    if row is None:
        raise ValueError("APPROVAL_CONTEXT_EXPIRED")

    pending_state, freshness_state = _split_approval_payload(row.approval_state)
    if freshness_state is None:
        raise ValueError("APPROVAL_CONTEXT_EXPIRED")

    expires_at = _parse_runtime_datetime(freshness_state.get("expires_at"))
    consumed_at = _parse_runtime_datetime(freshness_state.get("consumed_at"))
    stored_token = str(freshness_state.get("token") or "")
    stored_revision = int(freshness_state.get("cart_revision") or 0)
    if (
        not stored_token
        or stored_token != token
        or stored_revision != max(int(cart_revision), 0)
        or consumed_at is not None
        or expires_at is None
        or expires_at <= now
    ):
        raise ValueError("APPROVAL_CONTEXT_EXPIRED")

    freshness_state["consumed_at"] = now.isoformat()
    row.approval_state = _merge_approval_payload(
        pending_approval=pending_state,
        freshness=freshness_state,
    )
    db.add(row)
    db.flush()
    return dict(freshness_state)


def mint_impact_confirmation(
    db: Session,
    *,
    cart_id: UUID,
    lineage_node_id: UUID,
    action: str,
    impacted_nodes: Iterable[object] | None,
    expected_revision: int,
    requires_confirmation: bool,
    observed_at: datetime | None = None,
    ttl_seconds: int = IMPACT_CONFIRMATION_TTL_SECONDS,
) -> ImpactConfirmationRecord:
    now = observed_at or datetime.now(timezone.utc)
    normalized_nodes = _normalize_impacted_nodes_payload(impacted_nodes)
    impact_hash = build_impact_hash(
        action=action,
        lineage_node_id=lineage_node_id,
        expected_revision=expected_revision,
        impacted_nodes=normalized_nodes,
    )

    confirmation_token: str | None = None
    confirmation_expires_at: datetime | None = None

    row = get_or_create_runtime_row(db, cart_id=cart_id, for_update=True)
    sync_state, impact_runtime = _split_sync_payload(row.sync_state)
    runtime_payload = normalize_impact_runtime_payload(
        impact_runtime,
        observed_at=now,
    ) or {
        "payload_version": IMPACT_RUNTIME_PAYLOAD_VERSION,
        "confirmations": {},
    }
    confirmations = dict(runtime_payload.get("confirmations") or {})

    if requires_confirmation:
        confirmation_token = f"ict_{uuid4().hex[:12]}"
        confirmation_expires_at = now + timedelta(seconds=max(int(ttl_seconds), 1))
        confirmations[confirmation_token] = {
            "token": confirmation_token,
            "action": str(action),
            "lineage_node_id": str(lineage_node_id),
            "impact_hash": impact_hash,
            "expected_revision": max(int(expected_revision), 0),
            "requires_confirmation": True,
            "impacted_nodes": normalized_nodes,
            "created_at": now.isoformat(),
            "expires_at": confirmation_expires_at.isoformat(),
            "consumed_at": None,
        }

    runtime_payload["confirmations"] = confirmations
    if action in {"publish_draft", "activate_draft"}:
        runtime_payload["latest_publish_impact"] = _impact_summary_from_nodes(
            action=action,
            impact_hash=impact_hash,
            requires_confirmation=requires_confirmation,
            confirmation_token=confirmation_token,
            confirmation_expires_at=confirmation_expires_at,
            impacted_nodes=normalized_nodes,
            expected_revision=expected_revision,
            observed_at=now,
        )

    row.sync_state = _merge_sync_payload(
        price_sync=sync_state,
        impact_runtime=runtime_payload,
    )
    db.add(row)
    db.flush()
    return ImpactConfirmationRecord(
        confirmation_token=confirmation_token,
        impact_hash=impact_hash,
        confirmation_expires_at=confirmation_expires_at,
        requires_confirmation=bool(requires_confirmation),
        action=str(action),
        lineage_node_id=lineage_node_id,
        expected_revision=max(int(expected_revision), 0),
        impacted_nodes=tuple(normalized_nodes),
    )


def consume_impact_confirmation(
    db: Session,
    *,
    cart_id: UUID,
    lineage_node_id: UUID,
    confirmation_token: str | None,
    expected_revision: int,
    action: str,
    expected_impact_hash: str | None = None,
    observed_at: datetime | None = None,
) -> dict[str, object]:
    if not confirmation_token:
        raise_impact_confirmation_required(
            cart_id=cart_id,
            lineage_node_id=lineage_node_id,
        )

    now = observed_at or datetime.now(timezone.utc)
    row = get_runtime_row(db, cart_id=cart_id, for_update=True)
    if row is None:
        raise_impact_confirmation_expired(
            cart_id=cart_id,
            lineage_node_id=lineage_node_id,
        )

    sync_state, impact_runtime = _split_sync_payload(row.sync_state)
    runtime_payload = normalize_impact_runtime_payload(
        impact_runtime,
        observed_at=now,
    ) or {
        "payload_version": IMPACT_RUNTIME_PAYLOAD_VERSION,
        "confirmations": {},
    }
    confirmations = dict(runtime_payload.get("confirmations") or {})
    payload = confirmations.get(str(confirmation_token))
    if not isinstance(payload, dict):
        raise_impact_confirmation_expired(
            cart_id=cart_id,
            lineage_node_id=lineage_node_id,
        )

    expires_at = _parse_runtime_datetime(payload.get("expires_at"))
    consumed_at = _parse_runtime_datetime(payload.get("consumed_at"))
    stored_revision = int(payload.get("expected_revision") or 0)
    stored_action = str(payload.get("action") or "")
    stored_lineage_node_id = str(payload.get("lineage_node_id") or "")
    stored_impact_hash = str(payload.get("impact_hash") or "")
    if (
        consumed_at is not None
        or expires_at is None
        or expires_at <= now
        or stored_revision != max(int(expected_revision), 0)
        or stored_action != str(action)
        or stored_lineage_node_id != str(lineage_node_id)
        or (
            expected_impact_hash is not None
            and stored_impact_hash != str(expected_impact_hash)
        )
    ):
        raise_impact_confirmation_expired(
            cart_id=cart_id,
            lineage_node_id=lineage_node_id,
        )

    payload["consumed_at"] = now.isoformat()
    confirmations[str(confirmation_token)] = payload
    runtime_payload["confirmations"] = confirmations
    row.sync_state = _merge_sync_payload(
        price_sync=sync_state,
        impact_runtime=runtime_payload,
    )
    db.add(row)
    db.flush()
    return dict(payload)


def load_latest_publish_impact(
    db: Session,
    *,
    cart_id: UUID,
    cart_revision: int | None = None,
) -> dict[str, object] | None:
    row = get_runtime_row(db, cart_id=cart_id)
    if row is None:
        return None
    _, impact_runtime = _split_sync_payload(row.sync_state)
    impact_runtime = normalize_impact_runtime_payload(impact_runtime)
    if not isinstance(impact_runtime, dict):
        return None
    payload = impact_runtime.get("latest_publish_impact")
    if not isinstance(payload, dict):
        return None
    if cart_revision is not None and int(payload.get("expected_revision") or 0) != max(int(cart_revision), 0):
        return None
    return dict(payload)


def consume_publish_impact_confirmation(
    db: Session,
    *,
    cart_id: UUID,
    cart_revision: int,
    impact_confirmation_token: str | None,
    expected_impact_hash: str | None,
    observed_at: datetime | None = None,
) -> dict[str, object] | None:
    latest_publish_impact = load_latest_publish_impact(
        db,
        cart_id=cart_id,
        cart_revision=cart_revision,
    )
    if not isinstance(latest_publish_impact, dict):
        return None
    if not bool(latest_publish_impact.get("requires_confirmation", False)):
        return latest_publish_impact
    if not impact_confirmation_token or not expected_impact_hash:
        raise_impact_confirmation_required(
            cart_id=cart_id,
            lineage_node_id=cart_id,
        )

    action = str(latest_publish_impact.get("action") or "")
    if action not in {"publish_draft", "activate_draft"}:
        raise_impact_confirmation_expired(
            cart_id=cart_id,
            lineage_node_id=cart_id,
        )

    return consume_impact_confirmation(
        db,
        cart_id=cart_id,
        lineage_node_id=cart_id,
        confirmation_token=impact_confirmation_token,
        expected_revision=max(int(cart_revision), 0),
        action=action,
        expected_impact_hash=expected_impact_hash,
        observed_at=observed_at,
    )
