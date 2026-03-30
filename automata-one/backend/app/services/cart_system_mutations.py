from __future__ import annotations

from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.crud.cart import (
    add_only_systems_to_project,
    delete_project_system,
    invalidate_project_optimizations,
    invalidate_project_stock_sync_if_approved,
    normalize_project_system_inclusion_config,
    update_project_system,
    update_project_system_inclusion,
)
from app.models.cart import CartSystem
from app.schemas.cart import CartRowMutationWriteModel, InclusionConfig, SystemRequirement
from app.services import cart_pricing_hooks


def apply_project_content_mutation_side_effects(
    db: Session,
    *,
    cart_id: UUID,
    actor: Any,
    optimization_types: list[str] | None = None,
) -> None:
    if optimization_types != []:
        invalidate_project_optimizations(
            db,
            cart_id=cart_id,
            actor=actor,
            optimization_types=optimization_types or None,
            commit=False,
        )
    invalidate_project_stock_sync_if_approved(
        db,
        cart_id=cart_id,
        commit=False,
    )
    cart_pricing_hooks.mark_project_content_changed(
        db,
        cart_id=cart_id,
        commit=False,
    )


def _raise_lineage_reparent_forbidden(*, row_id: UUID, requested_lineage_id: str) -> None:
    raise HTTPException(
        status_code=422,
        detail={
            "error_code": "LINEAGE_INVARIANT_VIOLATION",
            "message": "Draft rows cannot change lineage binding.",
            "details": {
                "reason_code": "LINEAGE_REPARENT_FORBIDDEN",
                "row_id": str(row_id),
                "requested_lineage_node_id": requested_lineage_id,
            },
            "retryable": False,
        },
    )


def _raise_lineage_mutation_forbidden(*, row_id: UUID, lock_reason: str) -> None:
    raise HTTPException(
        status_code=409,
        detail={
            "error_code": "LINEAGE_MUTATION_FORBIDDEN",
            "message": "Inherited cart system rows are immutable.",
            "details": {
                "row_id": str(row_id),
                "lock_reason": lock_reason,
            },
            "retryable": False,
        },
    )


def _raise_same_source_group_locked(*, row_id: UUID, group_id: str, lock_reason: str) -> None:
    raise HTTPException(
        status_code=409,
        detail={
            "error_code": "SAME_SOURCE_GROUP_LOCKED",
            "message": "The selected same-source group is currently immutable.",
            "details": {
                "row_id": str(row_id),
                "same_source_group_id": group_id,
                "lock_reason": lock_reason,
            },
            "retryable": False,
        },
    )


def _load_project_system_row(
    db: Session,
    *,
    cart_id: UUID,
    cart_system_id: UUID,
) -> CartSystem | None:
    return (
        db.query(CartSystem)
        .filter(
            CartSystem.id == cart_system_id,
            CartSystem.cart_id == cart_id,
        )
        .first()
    )


def _ensure_project_system_mutation_allowed(project_system: CartSystem) -> None:
    source_kind = str(getattr(project_system, "source_kind", "local") or "local").strip().lower()
    same_source_group_id = str(getattr(project_system, "same_source_group_id", "") or "").strip()
    if source_kind == "inherited" and same_source_group_id:
        _raise_same_source_group_locked(
            row_id=project_system.id,
            group_id=same_source_group_id,
            lock_reason="inherited_same_source",
        )
    if source_kind == "inherited":
        _raise_lineage_mutation_forbidden(
            row_id=project_system.id,
            lock_reason="inherited_source",
        )


def _build_system_requirement_from_mutation(
    project_system: CartSystem,
    *,
    payload: CartRowMutationWriteModel,
) -> SystemRequirement:
    return SystemRequirement(
        system_variant_id=project_system.system_variant_id,
        width_mm=float(getattr(project_system, "width_mm", 0) or 0),
        height_mm=float(getattr(project_system, "height_mm", 0) or 0),
        quantity=int(payload.quantity if payload.quantity is not None else getattr(project_system, "quantity", 0) or 0),
        variable_values=(
            payload.variable_values
            if payload.variable_values is not None
            else dict(getattr(project_system, "variable_values", {}) or {})
        ),
        inclusion_config=(
            payload.inclusion_config
            if payload.inclusion_config is not None
            else normalize_project_system_inclusion_config(getattr(project_system, "inclusion_config", None))
        ),
    )


def apply_add_project_systems_mutation(
    db: Session,
    *,
    cart_id: UUID,
    systems: list[SystemRequirement],
    actor: Any,
    enforce_editable: bool,
) -> Any:
    try:
        cart = add_only_systems_to_project(
            db,
            cart_id,
            systems,
            commit=False,
            enforce_editable=enforce_editable,
        )
        apply_project_content_mutation_side_effects(
            db,
            cart_id=cart_id,
            actor=actor,
        )
        db.commit()
        db.refresh(cart)
        return cart
    except Exception:
        db.rollback()
        raise


def apply_update_project_system_mutation(
    db: Session,
    *,
    cart_id: UUID,
    cart_system_id: UUID,
    payload: CartRowMutationWriteModel,
    actor: Any,
) -> Any:
    try:
        current_row = _load_project_system_row(
            db,
            cart_id=cart_id,
            cart_system_id=cart_system_id,
        )
        if current_row is None:
            db.rollback()
            return None
        _ensure_project_system_mutation_allowed(current_row)

        requested_lineage_id = payload.lineage_node_id
        current_lineage_id = (
            str(getattr(current_row, "lineage_node_id", "")) if getattr(current_row, "lineage_node_id", None) is not None else None
        )
        if requested_lineage_id not in (None, "", current_lineage_id):
            _raise_lineage_reparent_forbidden(
                row_id=current_row.id,
                requested_lineage_id=str(requested_lineage_id),
            )

        payload_data = payload.dict(exclude_unset=True)
        payload_data.pop("row_id", None)
        payload_data.pop("lineage_node_id", None)
        if not payload_data:
            db.refresh(current_row)
            return current_row

        update_payload = _build_system_requirement_from_mutation(
            current_row,
            payload=payload,
        )
        updated = update_project_system(
            db,
            cart_id,
            cart_system_id,
            update_payload,
            commit=False,
        )
        if updated is None:
            db.rollback()
            return None
        apply_project_content_mutation_side_effects(
            db,
            cart_id=cart_id,
            actor=actor,
        )
        db.commit()
        db.refresh(updated)
        return updated
    except Exception:
        db.rollback()
        raise


def apply_update_project_system_inclusion_mutation(
    db: Session,
    *,
    cart_id: UUID,
    cart_system_id: UUID,
    inclusion_config: InclusionConfig | dict[str, Any] | None,
    actor: Any,
) -> Any:
    try:
        current_row = _load_project_system_row(
            db,
            cart_id=cart_id,
            cart_system_id=cart_system_id,
        )
        if current_row is None:
            db.rollback()
            return None
        _ensure_project_system_mutation_allowed(current_row)

        updated = update_project_system_inclusion(
            db,
            cart_id=cart_id,
            cart_system_id=cart_system_id,
            inclusion_config=inclusion_config,
            commit=False,
        )
        if updated is None:
            db.rollback()
            return None
        apply_project_content_mutation_side_effects(
            db,
            cart_id=cart_id,
            actor=actor,
        )
        db.commit()
        db.refresh(updated)
        return updated
    except Exception:
        db.rollback()
        raise


def apply_delete_project_system_mutation(
    db: Session,
    *,
    cart_id: UUID,
    cart_system_id: UUID,
    actor: Any,
) -> bool:
    try:
        current_row = _load_project_system_row(
            db,
            cart_id=cart_id,
            cart_system_id=cart_system_id,
        )
        if current_row is None:
            db.rollback()
            return False
        _ensure_project_system_mutation_allowed(current_row)

        deleted = delete_project_system(
            db,
            cart_id,
            cart_system_id,
            commit=False,
        )
        if not deleted:
            db.rollback()
            return False
        apply_project_content_mutation_side_effects(
            db,
            cart_id=cart_id,
            actor=actor,
        )
        db.commit()
        return True
    except Exception:
        db.rollback()
        raise
