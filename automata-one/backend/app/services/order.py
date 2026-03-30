from __future__ import annotations

from datetime import datetime
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.crud import order as order_crud
from app.crud import order_delivery as order_delivery_crud
from app.crud import order_version as order_version_crud
from app.crud import production_stage as production_stage_crud
from app.models.app_user import AppUser
from app.models.order import Order
from app.models.cart import Cart
from app.services import activity as activity_service
from app.services import delivery as delivery_service
from app.services import notification as notification_service
from app.services.cart_product_components import (
    build_project_product_metadata_view,
    calculate_glass_total_area_m2,
    calculate_profile_total_weight_kg,
)


VALID_TRANSITIONS = order_crud.VALID_TRANSITIONS
TWO_PLACES = Decimal("0.01")


def _to_decimal(value: object, default: str = "0") -> Decimal:
    if value is None:
        return Decimal(default)
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(default)


def _to_non_negative_int(value: object) -> int:
    try:
        normalized = int(value or 0)
    except (TypeError, ValueError):
        return 0
    return max(normalized, 0)


def _round_metric(value: Decimal) -> float:
    return float(value.quantize(TWO_PLACES))


def _metadata_dict(value: object) -> dict:
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    if hasattr(value, "dict"):
        return value.dict(exclude_none=True)
    return {}


def _calculate_profile_weight_kg(profile_row) -> Decimal:
    profile_obj = getattr(profile_row, "profile", None)
    return calculate_profile_total_weight_kg(
        explicit_total_weight_kg=getattr(profile_row, "total_weight_kg", None),
        unit_weight=getattr(profile_obj, "birim_agirlik", None),
        cut_length_mm=getattr(profile_row, "cut_length_mm", None),
        cut_count=getattr(profile_row, "cut_count", None),
    )


def _calculate_glass_area_m2(glass_row) -> Decimal:
    return calculate_glass_total_area_m2(
        explicit_area_m2=getattr(glass_row, "area_m2", None),
        width_mm=getattr(glass_row, "width_mm", None),
        height_mm=getattr(glass_row, "height_mm", None),
        count=getattr(glass_row, "count", None),
    )


def calculate_order_product_summary(cart_detail) -> dict[str, int | float]:
    total_systems = len(getattr(cart_detail, "systems", []) or [])
    total_system_units = 0
    unique_profile_ids: set[UUID] = set()
    total_profile_cuts = 0
    total_profile_weight_kg = Decimal("0")
    total_glasses = 0
    total_glass_area_m2 = Decimal("0")
    total_materials = 0
    total_remotes = 0

    for system in getattr(cart_detail, "systems", []) or []:
        system_quantity = _to_non_negative_int(getattr(system, "quantity", 0))
        total_system_units += system_quantity

        for profile in getattr(system, "profiles", []) or []:
            unique_profile_ids.add(getattr(profile, "profile_id"))
            row_cut_count = _to_non_negative_int(getattr(profile, "cut_count", 0))
            total_profile_cuts += row_cut_count * system_quantity
            total_profile_weight_kg += _calculate_profile_weight_kg(profile) * system_quantity

        for glass in getattr(system, "glasses", []) or []:
            glass_count = _to_non_negative_int(getattr(glass, "count", 0))
            total_glasses += glass_count * system_quantity
            total_glass_area_m2 += _calculate_glass_area_m2(glass) * system_quantity

        for material in getattr(system, "materials", []) or []:
            material_count = _to_non_negative_int(getattr(material, "count", 0))
            total_materials += material_count * system_quantity

        for remote in getattr(system, "remotes", []) or []:
            remote_count = _to_non_negative_int(getattr(remote, "count", 0))
            total_remotes += remote_count * system_quantity

    for profile in getattr(cart_detail, "extra_profiles", []) or []:
        unique_profile_ids.add(getattr(profile, "profile_id"))
        total_profile_cuts += _to_non_negative_int(getattr(profile, "cut_count", 0))
        total_profile_weight_kg += _calculate_profile_weight_kg(profile)

    for glass in getattr(cart_detail, "extra_glasses", []) or []:
        total_glasses += _to_non_negative_int(getattr(glass, "count", 0))
        total_glass_area_m2 += _calculate_glass_area_m2(glass)

    for material in getattr(cart_detail, "extra_requirements", []) or []:
        total_materials += _to_non_negative_int(getattr(material, "count", 0))

    for remote in getattr(cart_detail, "extra_remotes", []) or []:
        total_remotes += _to_non_negative_int(getattr(remote, "count", 0))

    for product in getattr(cart_detail, "products", []) or []:
        source_type = str(getattr(product, "source_type", "") or "")
        raw_metadata = _metadata_dict(getattr(product, "metadata", None))
        metadata = (
            build_project_product_metadata_view(
                raw_metadata,
                source_type=source_type,
            )
            if source_type in {"profile", "glass_type", "other_material", "remote"}
            else raw_metadata
        ) or {}
        if source_type == "profile":
            source_id = getattr(product, "source_id", None)
            if source_id is not None:
                unique_profile_ids.add(source_id)
            total_profile_cuts += _to_non_negative_int(metadata.get("cut_count", getattr(product, "quantity", 0)))
            total_profile_weight_kg += calculate_profile_total_weight_kg(
                explicit_total_weight_kg=metadata.get("total_weight_kg"),
                unit_weight=metadata.get("profile_unit_weight"),
                cut_length_mm=metadata.get("cut_length_mm"),
                cut_count=metadata.get("cut_count", getattr(product, "quantity", 0)),
            )
        elif source_type == "glass_type":
            total_glasses += _to_non_negative_int(metadata.get("count", getattr(product, "quantity", 0)))
            total_glass_area_m2 += calculate_glass_total_area_m2(
                explicit_area_m2=metadata.get("area_m2"),
                width_mm=metadata.get("width_mm"),
                height_mm=metadata.get("height_mm"),
                count=metadata.get("count", getattr(product, "quantity", 0)),
            )
        elif source_type == "other_material":
            total_materials += _to_non_negative_int(metadata.get("count", getattr(product, "quantity", 0)))
        elif source_type == "remote":
            total_remotes += _to_non_negative_int(metadata.get("count", getattr(product, "quantity", 0)))

    return {
        "total_systems": total_systems,
        "total_system_units": total_system_units,
        "total_profiles": len(unique_profile_ids),
        "total_profile_cuts": total_profile_cuts,
        "total_profile_weight_kg": _round_metric(total_profile_weight_kg),
        "total_glasses": total_glasses,
        "total_glass_area_m2": _round_metric(total_glass_area_m2),
        "total_materials": total_materials,
        "total_remotes": total_remotes,
    }


def _dict_to_namespace(value: Any) -> Any:
    if isinstance(value, dict):
        return SimpleNamespace(**{str(key): _dict_to_namespace(val) for key, val in value.items()})
    if isinstance(value, list):
        return [_dict_to_namespace(item) for item in value]
    return value


def calculate_order_product_summary_from_snapshot(items_snapshot: dict[str, Any] | None) -> dict[str, int | float]:
    payload = dict(items_snapshot or {})
    snapshot_namespace = SimpleNamespace(
        systems=_dict_to_namespace(payload.get("systems", [])),
        products=_dict_to_namespace(payload.get("products", [])),
        extra_profiles=_dict_to_namespace(payload.get("extra_profiles", [])),
        extra_glasses=_dict_to_namespace(payload.get("extra_glasses", [])),
        extra_requirements=_dict_to_namespace(payload.get("extra_requirements", [])),
        extra_remotes=_dict_to_namespace(payload.get("extra_remotes", [])),
    )
    return calculate_order_product_summary(snapshot_namespace)


def _get_frozen_snapshot_or_raise(db: Session, *, order_id: UUID):
    row = order_version_crud.get_baseline_order_version(db, order_id=order_id)
    if row is None:
        raise ValueError("ORDER_SNAPSHOT_UNAVAILABLE")
    if order_version_crud.get_snapshot_version_id(row) is None:
        raise ValueError("ORDER_SNAPSHOT_UNAVAILABLE")
    if not isinstance(getattr(row, "items_snapshot", None), dict):
        raise ValueError("ORDER_SNAPSHOT_UNAVAILABLE")
    return row


def _get_snapshot_by_version_id_or_raise(
    db: Session,
    *,
    order_id: UUID,
    snapshot_version_id: str,
):
    row = order_version_crud.get_order_version_by_snapshot_version_id(
        db,
        order_id=order_id,
        snapshot_version_id=snapshot_version_id,
    )
    if row is None:
        raise ValueError("ORDER_SNAPSHOT_UNAVAILABLE")
    if order_version_crud.get_snapshot_version_id(row) is None:
        raise ValueError("ORDER_SNAPSHOT_UNAVAILABLE")
    if not isinstance(getattr(row, "items_snapshot", None), dict):
        raise ValueError("ORDER_SNAPSHOT_UNAVAILABLE")
    return row


def _restore_financial_snapshot(db: Session, *, order: Order, order_version) -> None:
    pricing_snapshot = getattr(order_version, "pricing_snapshot", None)
    if not isinstance(pricing_snapshot, dict):
        raise ValueError("ORDER_SNAPSHOT_UNAVAILABLE")
    order_crud.sync_order_financials_from_snapshot(
        db,
        order=order,
        snapshot=SimpleNamespace(**pricing_snapshot),
    )


def _record_reactivation_history(
    db: Session,
    *,
    order: Order,
    performed_by: UUID,
    restore_snapshot_version_id: str,
    reason_text: str | None,
    client_request_id: str | None,
) -> None:
    details: dict[str, Any] = {
        "reason_code": "ADMIN_RESTORE_REQUEST",
        "restore_snapshot_version_id": restore_snapshot_version_id,
    }
    if reason_text:
        details["reason_text"] = reason_text
    if client_request_id:
        details["client_request_id"] = client_request_id

    order_crud.add_order_history(
        db,
        order_id=order.id,
        action="reactivated",
        performed_by=performed_by,
        old_value="cancelled",
        new_value="approved",
        details=details,
    )


def _record_order_lifecycle_observability(
    db: Session,
    *,
    order: Order,
    actor_id: UUID | None,
    action: str,
    outcome: str,
    reason_codes: list[str] | None = None,
    details: dict[str, Any] | None = None,
    record_activity: bool = False,
) -> None:
    import app.services.cart_approval as project_approval_service

    normalized_reason_codes = [str(code) for code in (reason_codes or []) if str(code or "").strip()]
    durable_failure = outcome in {"state_conflict", "snapshot_unavailable"}
    observability_db = None if durable_failure else db
    project_approval_service.record_approval_audit(
        cart_id=order.cart_id,
        actor_id=actor_id,
        action=action,
        outcome=outcome,
        details=details,
        reason_codes=normalized_reason_codes,
        source="order",
        db=observability_db,
    )
    project_approval_service.emit_approval_metric(
        event_name=f"order_lifecycle_{action}",
        outcome=outcome,
        cart_id=order.cart_id,
        db=observability_db,
    )

    if not record_activity:
        return

    content = f"Order lifecycle sonucu: {action} -> {outcome}."
    if normalized_reason_codes:
        content = f"{content} reason_codes={normalized_reason_codes}"
    if details:
        content = f"{content} {details}"
    try:
        if durable_failure:
            activity_service.record_system_activity_durable(
                entity_type="order",
                entity_id=order.id,
                content=content,
                created_by=actor_id,
            )
        else:
            activity_service.record_system_activity(
                db,
                entity_type="order",
                entity_id=order.id,
                content=content,
                created_by=actor_id,
            )
    except Exception:
        pass


def get_order_reason_code_history(db: Session, *, order_id: UUID, limit: int = 100) -> list[dict[str, Any]]:
    rows, _ = order_crud.get_order_history(db, order_id=order_id, page=1, limit=limit)
    history: list[dict[str, Any]] = []
    for row in rows:
        details = getattr(row, "details", None) or {}
        reason_code = details.get("reason_code")
        if not reason_code:
            continue
        history.append(
            {
                "action": getattr(row, "action", None),
                "reason_code": reason_code,
                "reason_text": details.get("reason_text") or details.get("reason"),
                "restore_snapshot_version_id": details.get("restore_snapshot_version_id"),
                "client_request_id": details.get("client_request_id"),
                "performed_by": str(getattr(row, "performed_by", "") or ""),
                "performer_name": getattr(row, "performer_name", None),
                "performed_at": getattr(row, "performed_at", None),
            }
        )
    return history


def create_order_on_project_approval(
    db: Session,
    *,
    cart: Cart,
    tenant_id: UUID,
    performed_by: UUID,
    priority: str = "normal",
    due_date: datetime | None = None,
    notes: str | None = None,
    source_cart_revision: int | None = None,
    client_request_id: str | None = None,
) -> Order:
    existing = order_crud.get_order_by_cart_id(db, cart.id)
    if existing is not None:
        if getattr(existing, "status", None) == "new":
            existing = order_crud.change_order_status(
                db,
                order=existing,
                new_status="approved",
                performed_by=performed_by,
            )
        from app.services import cart_approval as project_approval_service

        project_approval_service.emit_approval_metric(
            event_name="order_creation",
            outcome="reused_existing",
            cart_id=cart.id,
        )
        return existing

    created = order_crud.create_order_from_project(
        db,
        cart=cart,
        tenant_id=tenant_id,
        priority=priority,
        due_date=due_date,
        notes=notes,
        created_by=performed_by,
    )
    delivery = order_delivery_crud.get_or_create_delivery(db, order_id=created.id)
    delivery_service.auto_populate_delivery_address(
        db,
        order=created,
        delivery=delivery,
    )
    production_stage_crud.initialize_order_stages(db, created.id)
    notification_service.send_order_notification(
        db,
        order=created,
        notification_type="order_created",
    )
    from app.services import cart_approval as project_approval_service

    project_approval_service.emit_approval_metric(
        event_name="order_creation",
        outcome="created",
        cart_id=cart.id,
    )
    return created


def cancel_order(
    db: Session,
    *,
    order: Order,
    reason_code: str,
    performed_by: UUID,
    reason_text: str | None = None,
    revert_stock: bool = True,
    client_request_id: str | None = None,
) -> tuple[Order, str, str]:
    normalized_reason_text = (reason_text or "").strip() or None

    if order.status == "delivered":
        _record_order_lifecycle_observability(
            db,
            order=order,
            actor_id=performed_by,
            action="order_cancel",
            outcome="state_conflict",
            reason_codes=["ORDER_STATE_CONFLICT"],
            details={"current_status": str(order.status), "requested_action": "cancel"},
        )
        raise ValueError("ORDER_STATE_CONFLICT")
    try:
        frozen_snapshot = _get_frozen_snapshot_or_raise(db, order_id=order.id)
    except ValueError:
        _record_order_lifecycle_observability(
            db,
            order=order,
            actor_id=performed_by,
            action="order_cancel",
            outcome="snapshot_unavailable",
            reason_codes=["ORDER_SNAPSHOT_UNAVAILABLE"],
            details={"requested_action": "cancel"},
        )
        raise
    snapshot_version_id = order_version_crud.get_snapshot_version_id(frozen_snapshot)
    if snapshot_version_id is None:
        _record_order_lifecycle_observability(
            db,
            order=order,
            actor_id=performed_by,
            action="order_cancel",
            outcome="snapshot_unavailable",
            reason_codes=["ORDER_SNAPSHOT_UNAVAILABLE"],
            details={"requested_action": "cancel"},
        )
        raise ValueError("ORDER_SNAPSHOT_UNAVAILABLE")
    if order.status == "cancelled":
        _record_order_lifecycle_observability(
            db,
            order=order,
            actor_id=performed_by,
            action="order_cancel",
            outcome="already_cancelled",
            reason_codes=[reason_code],
            details={"snapshot_version_id": snapshot_version_id},
            record_activity=True,
        )
        return order, snapshot_version_id, "Order already cancelled."

    order_version_crud.create_order_version(
        db,
        order=order,
        reason="cancel_before",
        created_by=performed_by,
    )

    if revert_stock:
        actor = db.query(AppUser).filter(AppUser.id == performed_by).first()
        if actor is None:
            raise ValueError("Performer user not found")

        # Import here to avoid a circular import chain during app startup.
        from app.services.inventory import revert_project_to_teklif_with_inventory

        revert_project_to_teklif_with_inventory(
            db,
            cart_id=order.cart_id,
            actor=actor,
        )

        refreshed = order_crud.get_order_by_id(db, order.id)
        if refreshed is not None:
            order = refreshed

    cancelled = order_crud.force_cancel_order(
        db,
        order=order,
        reason=normalized_reason_text,
        reason_code=reason_code,
        performed_by=performed_by,
        client_request_id=client_request_id,
    )
    notification_service.send_order_notification(
        db,
        order=cancelled,
        notification_type="order_cancelled",
    )
    _record_order_lifecycle_observability(
        db,
        order=cancelled,
        actor_id=performed_by,
        action="order_cancel",
        outcome="cancelled",
        reason_codes=[reason_code],
        details={
            "snapshot_version_id": snapshot_version_id,
            "client_request_id": client_request_id,
            "revert_stock": bool(revert_stock),
        },
        record_activity=True,
    )
    return cancelled, snapshot_version_id, "Order cancelled."


def reactivate_order(
    db: Session,
    *,
    order: Order,
    restore_snapshot_version_id: str,
    performed_by: UUID,
    reason_text: str | None = None,
    client_request_id: str | None = None,
) -> tuple[Order, str, str]:
    target_snapshot_version_id = str(restore_snapshot_version_id or "").strip()
    if not target_snapshot_version_id:
        _record_order_lifecycle_observability(
            db,
            order=order,
            actor_id=performed_by,
            action="order_reactivate",
            outcome="snapshot_unavailable",
            reason_codes=["ORDER_SNAPSHOT_UNAVAILABLE"],
            details={"requested_action": "reactivate"},
        )
        raise ValueError("ORDER_SNAPSHOT_UNAVAILABLE")

    try:
        requested_snapshot = _get_snapshot_by_version_id_or_raise(
            db,
            order_id=order.id,
            snapshot_version_id=target_snapshot_version_id,
        )
        frozen_snapshot = _get_frozen_snapshot_or_raise(db, order_id=order.id)
    except ValueError:
        _record_order_lifecycle_observability(
            db,
            order=order,
            actor_id=performed_by,
            action="order_reactivate",
            outcome="snapshot_unavailable",
            reason_codes=["ORDER_SNAPSHOT_UNAVAILABLE"],
            details={"requested_action": "reactivate"},
        )
        raise
    requested_snapshot_version_id = order_version_crud.get_snapshot_version_id(requested_snapshot)
    if requested_snapshot_version_id is None:
        _record_order_lifecycle_observability(
            db,
            order=order,
            actor_id=performed_by,
            action="order_reactivate",
            outcome="snapshot_unavailable",
            reason_codes=["ORDER_SNAPSHOT_UNAVAILABLE"],
            details={"requested_action": "reactivate"},
        )
        raise ValueError("ORDER_SNAPSHOT_UNAVAILABLE")
    frozen_snapshot_version_id = order_version_crud.get_snapshot_version_id(frozen_snapshot)
    if frozen_snapshot_version_id is None:
        _record_order_lifecycle_observability(
            db,
            order=order,
            actor_id=performed_by,
            action="order_reactivate",
            outcome="snapshot_unavailable",
            reason_codes=["ORDER_SNAPSHOT_UNAVAILABLE"],
            details={"requested_action": "reactivate"},
        )
        raise ValueError("ORDER_SNAPSHOT_UNAVAILABLE")
    if (
        target_snapshot_version_id != frozen_snapshot_version_id
        or requested_snapshot_version_id != frozen_snapshot_version_id
    ):
        _record_order_lifecycle_observability(
            db,
            order=order,
            actor_id=performed_by,
            action="order_reactivate",
            outcome="state_conflict",
            reason_codes=["ORDER_STATE_CONFLICT"],
            details={
                "current_status": str(order.status),
                "restore_snapshot_version_id": target_snapshot_version_id,
                "snapshot_version_id": frozen_snapshot_version_id,
            },
        )
        raise ValueError("ORDER_STATE_CONFLICT")

    if order.status == "approved":
        _record_order_lifecycle_observability(
            db,
            order=order,
            actor_id=performed_by,
            action="order_reactivate",
            outcome="already_approved",
            reason_codes=["ADMIN_RESTORE_REQUEST"],
            details={"snapshot_version_id": frozen_snapshot_version_id},
            record_activity=True,
        )
        return order, frozen_snapshot_version_id, "Order already active on the requested frozen snapshot."
    if order.status != "cancelled":
        _record_order_lifecycle_observability(
            db,
            order=order,
            actor_id=performed_by,
            action="order_reactivate",
            outcome="state_conflict",
            reason_codes=["ORDER_STATE_CONFLICT"],
            details={
                "current_status": str(order.status),
                "restore_snapshot_version_id": target_snapshot_version_id,
            },
        )
        raise ValueError("ORDER_STATE_CONFLICT")

    _restore_financial_snapshot(db, order=order, order_version=requested_snapshot)
    reactivated = order_crud.change_order_status(
        db,
        order=order,
        new_status="approved",
        performed_by=performed_by,
    )
    _record_reactivation_history(
        db,
        order=reactivated,
        performed_by=performed_by,
        restore_snapshot_version_id=frozen_snapshot_version_id,
        reason_text=(reason_text or "").strip() or None,
        client_request_id=client_request_id,
    )
    notification_service.send_order_notification(
        db,
        order=reactivated,
        notification_type="order_status_changed",
        extra_context={"old_status": "cancelled", "new_status": "approved"},
    )
    _record_order_lifecycle_observability(
        db,
        order=reactivated,
        actor_id=performed_by,
        action="order_reactivate",
        outcome="approved",
        reason_codes=["ADMIN_RESTORE_REQUEST"],
        details={
            "snapshot_version_id": frozen_snapshot_version_id,
            "client_request_id": client_request_id,
        },
        record_activity=True,
    )
    return reactivated, frozen_snapshot_version_id, "Order reactivated from frozen snapshot."
