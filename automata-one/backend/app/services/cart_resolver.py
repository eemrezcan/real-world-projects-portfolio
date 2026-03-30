from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Optional
from uuid import UUID

from sqlalchemy.orm import Session, selectinload

from app.crud import cart as project_crud
from app.crud import cart_product as project_product_crud
from app.crud import system_variant as system_variant_crud
from app.crud.order_pricing_snapshot import (
    build_generated_pricing_snapshot_payload,
    create_generated_pricing_snapshot,
    get_latest_pricing_snapshot,
)
from app.models.cart import Cart, CartSystem
from app.models.cart_product import CartProduct
from app.models.system import SystemLineageNode
from app.schemas.cart_approval import CartOpenResolveRequest, CartRowReadModel
from app.services import activity as activity_service
from app.services import cart_approval
from app.services.lineage_resolution import (
    LINEAGE_DEPTH_HARD_LIMIT,
    LineageInvariantViolation,
    bind_project_system_lineage,
)
from app.services.cart_pricing import mark_project_prices_fresh, project_prices_require_refresh
from app.services.cart_pricing_hooks import mark_project_systems_auto_removed_for_reason


_SYSTEM_INACTIVE_REASON_CODES = {
    "SYSTEM_INACTIVE",
    "SYSTEM_VARIANT_INACTIVE",
}
_AUTO_REMOVABLE_LINEAGE_REASONS = {
    "LINEAGE_PARENT_MISSING",
    "LINEAGE_CYCLE_DETECTED",
    "LINEAGE_DEPTH_HARD_LIMIT_EXCEEDED",
}


class CartCartResolverContractError(Exception):
    def __init__(
        self,
        *,
        status_code: int,
        error_code: str,
        message: str,
        details: Optional[dict[str, object]] = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.message = message
        self.details = details or {}
        self.retryable = retryable


@dataclass(frozen=True)
class _SystemPricingAggregate:
    quantity: Decimal
    unit_price: Decimal
    total_price: Decimal


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _to_decimal(value: object, default: str = "0") -> Decimal:
    if value is None:
        return Decimal(default)
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(default)


def _to_float(value: Decimal) -> float:
    return float(value)


def _normalize_uuid_list(values: object) -> list[UUID]:
    normalized: list[UUID] = []
    for value in list(values or []):
        try:
            normalized.append(UUID(str(value)))
        except (TypeError, ValueError, AttributeError):
            continue
    return normalized


def _contract_source_kind(value: object) -> str:
    return "inherited" if str(value or "").strip().lower() == "inherited" else "local"


def _project_product_source_kind(product_row: CartProduct) -> str:
    lock_reason = str(getattr(product_row, "inherited_source_lock_reason", "") or "").strip()
    same_source_group_id = str(getattr(product_row, "same_source_group_id", "") or "").strip()
    if lock_reason:
        return "inherited"
    if getattr(product_row, "provenance_lineage_node_id", None) is not None:
        return "inherited"
    if same_source_group_id.startswith("grp:inherited:"):
        return "inherited"
    return "local"


def _sort_key(row) -> tuple[int, str, str]:
    return (
        int(getattr(row, "order_index", 0) or 0),
        str(getattr(row, "created_at", "") or ""),
        str(getattr(row, "id", "") or ""),
    )


def _load_project_for_cart(db: Session, *, cart_id: UUID) -> Cart | None:
    return (
        db.query(Cart)
        .options(
            selectinload(Cart.systems),
            selectinload(Cart.products).selectinload(CartProduct.product),
            selectinload(Cart.products).selectinload(CartProduct.product_variant),
        )
        .filter(Cart.id == cart_id)
        .first()
    )


def _normalize_lineage_invariant_error(
    *,
    row_id: UUID,
    reason_code: str,
    details: Optional[dict[str, object]] = None,
) -> CartCartResolverContractError:
    return CartCartResolverContractError(
        status_code=422,
        error_code="LINEAGE_INVARIANT_VIOLATION",
        message="Cart lineage resolution failed.",
        details={
            "row_id": str(row_id),
            "reason_code": reason_code,
            **(details or {}),
        },
        retryable=False,
    )


def _map_inactive_lineage_reason(node: SystemLineageNode, *, is_leaf: bool) -> str:
    raw_reason = str(getattr(node, "lineage_status_reason", "") or "").strip().upper()
    if is_leaf and raw_reason == "SYSTEM_VARIANT_DELETED":
        return "SELECTED_LEAF_DELETED"
    if raw_reason in _SYSTEM_INACTIVE_REASON_CODES or raw_reason == "SYSTEM_VARIANT_DELETED":
        return "REQUIRED_ANCESTOR_INACTIVE"
    return "REQUIRED_ANCESTOR_INACTIVE"


def _resolve_lineage_node_or_none(db: Session, *, lineage_node_id: UUID | None) -> SystemLineageNode | None:
    if lineage_node_id is None:
        return None
    return (
        db.query(SystemLineageNode)
        .filter(SystemLineageNode.id == lineage_node_id)
        .first()
    )


def _resolve_cart_root_lineage_node_id(
    row: CartSystem,
    *,
    node_by_id: dict[UUID, SystemLineageNode],
) -> UUID | None:
    ancestor_context = _normalize_uuid_list(getattr(row, "ancestor_context_lineage_node_ids", None))
    if ancestor_context:
        root_id = ancestor_context[0]
        if root_id in node_by_id:
            return root_id
    lineage_node_id = getattr(row, "lineage_node_id", None)
    if lineage_node_id in node_by_id:
        return lineage_node_id
    effective_target_id = getattr(row, "effective_cart_selection_target_lineage_node_id", None)
    if effective_target_id in node_by_id:
        return effective_target_id
    return None


def _normalize_system_cart_projection(
    db: Session,
    *,
    row: CartSystem,
    node_by_id: dict[UUID, SystemLineageNode],
    children_by_parent: dict[UUID | None, list[SystemLineageNode]],
) -> bool:
    root_lineage_node_id = _resolve_cart_root_lineage_node_id(row, node_by_id=node_by_id)
    if root_lineage_node_id is None:
        return False
    root_node = node_by_id.get(root_lineage_node_id)
    if root_node is None:
        return False

    subtree_ids = system_variant_crud._collect_subtree_ids(
        root_lineage_node_id=root_lineage_node_id,
        children_by_parent=children_by_parent,
    )
    if not subtree_ids:
        subtree_ids = {root_lineage_node_id}

    current_target_id = (
        getattr(row, "effective_cart_selection_target_lineage_node_id", None)
        or getattr(row, "lineage_node_id", None)
    )
    if current_target_id is not None and system_variant_crud._is_leaf_node(
        lineage_node_id=current_target_id,
        children_by_parent=children_by_parent,
        subtree_ids=subtree_ids,
    ):
        target_lineage_node_id = current_target_id
    else:
        target_lineage_node_id = system_variant_crud._default_effective_target(
            root_node=root_node,
            subtree_ids=subtree_ids,
            node_by_id=node_by_id,
            children_by_parent=children_by_parent,
            selected_project_rows=[row],
        )

    target_node = node_by_id.get(target_lineage_node_id)
    if target_node is None:
        return False

    ancestor_context = system_variant_crud._ancestor_context_lineage_node_ids(
        root_lineage_node_id=root_lineage_node_id,
        target_lineage_node_id=target_lineage_node_id,
        node_by_id=node_by_id,
    )
    expected_parent_id = getattr(target_node, "parent_id", None)
    expected_same_source_group_id = system_variant_crud._same_source_group_id(target_node)
    expected_source_kind = _contract_source_kind(system_variant_crud._node_source_kind(target_node))
    expected_variant_id = getattr(target_node, "legacy_system_variant_id", None)

    changed = False
    if getattr(row, "lineage_node_id", None) != target_lineage_node_id:
        row.lineage_node_id = target_lineage_node_id
        changed = True
    if getattr(row, "parent_lineage_node_id", None) != expected_parent_id:
        row.parent_lineage_node_id = expected_parent_id
        changed = True
    if getattr(row, "effective_cart_selection_target_lineage_node_id", None) != target_lineage_node_id:
        row.effective_cart_selection_target_lineage_node_id = target_lineage_node_id
        changed = True
    if _normalize_uuid_list(getattr(row, "ancestor_context_lineage_node_ids", None)) != ancestor_context:
        row.ancestor_context_lineage_node_ids = ancestor_context
        changed = True
    if str(getattr(row, "same_source_group_id", "") or "") != expected_same_source_group_id:
        row.same_source_group_id = expected_same_source_group_id
        changed = True
    if _contract_source_kind(getattr(row, "source_kind", None)) != expected_source_kind:
        row.source_kind = expected_source_kind
        changed = True
    if expected_variant_id is not None and getattr(row, "system_variant_id", None) != expected_variant_id:
        row.system_variant_id = expected_variant_id
        changed = True

    if changed:
        row.selection_revision = int(getattr(row, "selection_revision", 0) or 0) + 1
        db.add(row)
    return changed


def _ensure_system_lineage_binding(db: Session, *, row: CartSystem) -> str | None:
    if getattr(row, "lineage_node_id", None) is not None:
        lineage_node = _resolve_lineage_node_or_none(
            db,
            lineage_node_id=getattr(row, "lineage_node_id", None),
        )
        if lineage_node is not None:
            expected_parent_id = getattr(lineage_node, "parent_id", None)
            if getattr(row, "parent_lineage_node_id", None) != expected_parent_id:
                row.parent_lineage_node_id = expected_parent_id
                db.add(row)
        return None
    try:
        bind_project_system_lineage(
            db,
            project_system=row,
            source_kind=str(getattr(row, "source_kind", "local") or "local"),
        )
    except LineageInvariantViolation as exc:
        if exc.reason_code in _AUTO_REMOVABLE_LINEAGE_REASONS:
            return exc.reason_code
        raise _normalize_lineage_invariant_error(
            row_id=row.id,
            reason_code=exc.reason_code,
            details=exc.details,
        )
    return None


def _evaluate_lineage_chain(db: Session, *, row: CartSystem) -> str | None:
    bind_reason = _ensure_system_lineage_binding(db, row=row)
    if bind_reason is not None:
        return bind_reason

    lineage_node = _resolve_lineage_node_or_none(db, lineage_node_id=getattr(row, "lineage_node_id", None))
    if lineage_node is None:
        return "LINEAGE_PARENT_MISSING"
    if getattr(lineage_node, "legacy_system_variant_id", None) != getattr(row, "system_variant_id", None):
        raise _normalize_lineage_invariant_error(
            row_id=row.id,
            reason_code="LINEAGE_REPARENT_FORBIDDEN",
            details={
                "lineage_node_id": str(getattr(lineage_node, "id", "")),
                "legacy_system_variant_id": str(getattr(lineage_node, "legacy_system_variant_id", "")),
                "selected_leaf_variant_id": str(getattr(row, "system_variant_id", "")),
            },
        )

    cursor = lineage_node
    visited: set[UUID] = set()
    depth = 0
    while cursor is not None:
        cursor_id = getattr(cursor, "id", None)
        if cursor_id is None:
            return "LINEAGE_PARENT_MISSING"
        if cursor_id in visited:
            return "LINEAGE_CYCLE_DETECTED"
        visited.add(cursor_id)
        cursor_depth = int(getattr(cursor, "depth", depth) or depth)
        if max(depth, cursor_depth) >= LINEAGE_DEPTH_HARD_LIMIT:
            return "LINEAGE_DEPTH_HARD_LIMIT_EXCEEDED"
        if not bool(getattr(cursor, "is_active", True)):
            return _map_inactive_lineage_reason(cursor, is_leaf=(cursor_id == getattr(lineage_node, "id", None)))
        parent_id = getattr(cursor, "parent_id", None)
        if parent_id is None:
            return None
        cursor = _resolve_lineage_node_or_none(db, lineage_node_id=parent_id)
        if cursor is None:
            return "LINEAGE_PARENT_MISSING"
        depth += 1
    return None


def _reconcile_project_system_rows(db: Session, *, cart: Cart) -> bool:
    node_by_id, children_by_parent = system_variant_crud._build_tree_index(db)
    grouped_ids: dict[str, list[UUID]] = defaultdict(list)
    projection_changed = False
    for row in list(getattr(cart, "systems", []) or []):
        if str(getattr(row, "resolution_state", "active") or "active") == "auto_removed":
            continue
        projection_changed = _normalize_system_cart_projection(
            db,
            row=row,
            node_by_id=node_by_id,
            children_by_parent=children_by_parent,
        ) or projection_changed
        reason_code = _evaluate_lineage_chain(db, row=row)
        if reason_code is not None:
            grouped_ids[reason_code].append(row.id)

    auto_removed_changed = False
    for reason_code, project_system_ids in grouped_ids.items():
        updated = mark_project_systems_auto_removed_for_reason(
            db,
            project_system_ids=project_system_ids,
            reason_code=reason_code,
            commit=False,
        )
        auto_removed_changed = auto_removed_changed or updated > 0

    if projection_changed and not auto_removed_changed:
        cart.cart_revision = int(getattr(cart, "cart_revision", 0) or 0) + 1
        db.add(cart)
        db.flush()
    return projection_changed or auto_removed_changed


def _needs_pricing_refresh(db: Session, *, cart: Cart, rows_changed: bool) -> bool:
    if rows_changed:
        return True
    if project_prices_require_refresh(cart):
        return True
    return get_latest_pricing_snapshot(db, cart_id=cart.id) is None


def _refresh_project_pricing(db: Session, *, cart: Cart, actor_id: UUID) -> None:
    project_crud.refresh_project_price_snapshots(
        db,
        cart_id=cart.id,
        include_inactive=False,
    )
    create_generated_pricing_snapshot(
        db,
        cart_id=cart.id,
        actor_id=actor_id,
        mode="default",
        commit=False,
    )
    mark_project_prices_fresh(
        db,
        cart_id=cart.id,
        synced_at=_now_utc(),
        commit=False,
    )


def _build_system_totals(db: Session, *, cart_id: UUID) -> dict[str, _SystemPricingAggregate]:
    payload = build_generated_pricing_snapshot_payload(db, cart_id=cart_id)
    totals: dict[str, Decimal] = defaultdict(lambda: Decimal("0"))
    quantities: dict[str, Decimal] = {}
    for row in payload.rows:
        cart_system_id = str(row.get("cart_system_id") or "")
        if not cart_system_id:
            continue
        totals[cart_system_id] += _to_decimal(row.get("total_price"), "0")

    cart = _load_project_for_cart(db, cart_id=cart_id)
    if cart is None:
        return {}
    for system in list(getattr(cart, "systems", []) or []):
        quantities[str(system.id)] = _to_decimal(getattr(system, "quantity", None), "0")

    aggregates: dict[str, _SystemPricingAggregate] = {}
    for cart_system_id, total_price in totals.items():
        quantity = quantities.get(cart_system_id, Decimal("0"))
        unit_price = Decimal("0")
        if quantity > 0:
            unit_price = total_price / quantity
        aggregates[cart_system_id] = _SystemPricingAggregate(
            quantity=quantity if quantity > 0 else Decimal("1"),
            unit_price=unit_price if unit_price >= 0 else Decimal("0"),
            total_price=total_price if total_price >= 0 else Decimal("0"),
        )
    return aggregates


def _build_system_row(
    system: CartSystem,
    *,
    totals: dict[str, _SystemPricingAggregate],
    node_by_id: dict[UUID, SystemLineageNode],
) -> CartRowReadModel:
    row_state = str(getattr(system, "resolution_state", "active") or "active")
    aggregate = totals.get(str(system.id))
    quantity = _to_decimal(getattr(system, "quantity", None), "0")
    unit_price = Decimal("0")
    total_price = Decimal("0")
    if row_state == "active" and aggregate is not None:
        quantity = aggregate.quantity
        unit_price = aggregate.unit_price
        total_price = aggregate.total_price
    effective_target_id = (
        getattr(system, "effective_cart_selection_target_lineage_node_id", None)
        or getattr(system, "lineage_node_id", None)
    )
    target_node = node_by_id.get(effective_target_id)
    lineage_node_id = getattr(target_node, "id", None) or effective_target_id
    parent_lineage_node_id = getattr(target_node, "parent_id", None)
    if parent_lineage_node_id is None:
        parent_lineage_node_id = getattr(system, "parent_lineage_node_id", None)
    selected_leaf_variant_id = getattr(target_node, "legacy_system_variant_id", None)
    if selected_leaf_variant_id is None:
        selected_leaf_variant_id = getattr(system, "system_variant_id", None)
    same_source_group_id = str(getattr(system, "same_source_group_id", "") or "").strip()
    if not same_source_group_id and target_node is not None:
        same_source_group_id = system_variant_crud._same_source_group_id(target_node)
    return CartRowReadModel(
        row_id=str(system.id),
        row_type="system",
        lineage_node_id=str(lineage_node_id) if lineage_node_id is not None else None,
        parent_lineage_node_id=(
            str(parent_lineage_node_id)
            if parent_lineage_node_id is not None
            else None
        ),
        ancestor_context_lineage_node_ids=[
            str(lineage_node_id)
            for lineage_node_id in _normalize_uuid_list(getattr(system, "ancestor_context_lineage_node_ids", None))
        ],
        same_source_group_id=same_source_group_id or None,
        selected_leaf_variant_id=(
            str(selected_leaf_variant_id) if selected_leaf_variant_id is not None else None
        ),
        source_kind=_contract_source_kind(getattr(system, "source_kind", "local")),
        quantity=_to_float(quantity if quantity > 0 else Decimal("1")),
        unit_price=_to_float(unit_price if unit_price >= 0 else Decimal("0")),
        total_price=_to_float(total_price if total_price >= 0 else Decimal("0")),
        resolution_state="auto_removed" if row_state == "auto_removed" else "active",
        invalidation_reason_code=(
            str(getattr(system, "invalidation_reason_code", "") or "") or None
        ),
    )


def _build_product_row(product_row: CartProduct) -> CartRowReadModel:
    quantity, _, _ = project_product_crud.resolve_project_product_pricing_basis(
        product=getattr(product_row, "product", None),
        quantity=getattr(product_row, "quantity", None),
        metadata=getattr(product_row, "component_metadata", None),
    )
    unit_price = _to_decimal(getattr(product_row, "unit_price", None), "0")
    total_price = quantity * unit_price
    row_state = str(getattr(product_row, "resolution_state", "active") or "active")
    if row_state == "auto_removed" or not bool(getattr(product_row, "is_active", True)):
        unit_price = Decimal("0")
        total_price = Decimal("0")
    return CartRowReadModel(
        row_id=str(product_row.id),
        row_type="product",
        lineage_node_id=None,
        parent_lineage_node_id=None,
        ancestor_context_lineage_node_ids=[],
        same_source_group_id=(str(getattr(product_row, "same_source_group_id", "") or "").strip() or None),
        selected_leaf_variant_id=None,
        source_kind=_project_product_source_kind(product_row),
        quantity=_to_float(quantity if quantity > 0 else Decimal("1")),
        unit_price=_to_float(unit_price if unit_price >= 0 else Decimal("0")),
        total_price=_to_float(total_price if total_price >= 0 else Decimal("0")),
        resolution_state="auto_removed" if row_state == "auto_removed" or not bool(getattr(product_row, "is_active", True)) else "active",
        invalidation_reason_code=(
            str(getattr(product_row, "invalidation_reason_code", "") or "") or None
        ),
    )


def _build_cart_rows(db: Session, *, cart: Cart) -> list[CartRowReadModel]:
    system_totals = _build_system_totals(db, cart_id=cart.id)
    node_by_id, _ = system_variant_crud._build_tree_index(db)
    rows: list[CartRowReadModel] = []
    for system in sorted(list(getattr(cart, "systems", []) or []), key=_sort_key):
        rows.append(_build_system_row(system, totals=system_totals, node_by_id=node_by_id))
    for product_row in sorted(list(getattr(cart, "products", []) or []), key=_sort_key):
        rows.append(_build_product_row(product_row))
    return rows


def _collect_reason_codes(rows: list[CartRowReadModel]) -> list[str]:
    reason_codes: list[str] = []
    for row in rows:
        reason_code = str(getattr(row, "invalidation_reason_code", "") or "").strip()
        if not reason_code or reason_code in reason_codes:
            continue
        reason_codes.append(reason_code)
    return reason_codes


def _record_cart_open_activity(
    db: Session,
    *,
    cart_id: UUID,
    actor_id: UUID | None,
    outcome: str,
    viewer_role: str,
    reason_codes: list[str],
    auto_removed_count: int,
    durable: bool = False,
) -> None:
    if outcome == "resolved" and not reason_codes:
        return
    try:
        payload = {
            "viewer_role": viewer_role or "unknown",
            "reason_codes": reason_codes,
            "auto_removed_count": max(int(auto_removed_count), 0),
        }
        if durable:
            activity_service.record_lineage_cutover_event_durable(
                cart_id=cart_id,
                event_type=f"cart_open_resolve:{outcome}",
                payload=payload,
                created_by=actor_id,
            )
        else:
            activity_service.record_lineage_cutover_event(
                db,
                cart_id=cart_id,
                event_type=f"cart_open_resolve:{outcome}",
                payload=payload,
                created_by=actor_id,
            )
    except Exception:
        pass


def _record_cart_open_observability(
    db: Session,
    *,
    cart: Cart,
    actor_id: UUID | None,
    viewer_role: str,
    outcome: str,
    reason_codes: list[str],
    auto_removed_count: int,
) -> None:
    normalized_reason_codes = list(reason_codes)
    durable_failure = outcome == "failed"
    observability_db = None if durable_failure else db
    cart_approval.record_approval_audit(
        cart_id=cart.id,
        actor_id=actor_id,
        action="cart_open_resolve",
        outcome=outcome,
        details={
            "cart_revision": int(getattr(cart, "cart_revision", 0) or 0),
            "viewer_role": viewer_role or "unknown",
            "auto_removed_count": max(int(auto_removed_count), 0),
        },
        reason_codes=normalized_reason_codes,
        source="cart_open",
        db=observability_db,
    )
    cart_approval.emit_approval_metric(
        event_name="cart_open_resolve",
        outcome=outcome,
        cart_id=cart.id,
        db=observability_db,
    )
    _record_cart_open_activity(
        db,
        cart_id=cart.id,
        actor_id=actor_id,
        outcome=outcome,
        viewer_role=viewer_role,
        reason_codes=normalized_reason_codes,
        auto_removed_count=auto_removed_count,
        durable=durable_failure,
    )


def open_resolve_project_cart(
    db: Session,
    *,
    cart: Cart,
    user,
    payload: CartOpenResolveRequest,
):
    _ = payload
    try:
        resolved_project = _load_project_for_cart(db, cart_id=cart.id)
        if resolved_project is None:
            raise CartCartResolverContractError(
                status_code=404,
                error_code="PROJECT_NOT_FOUND",
                message="Cart not found.",
                details={"cart_id": str(cart.id)},
                retryable=False,
            )

        rows_changed = _reconcile_project_system_rows(db, cart=resolved_project)
        if _needs_pricing_refresh(db, cart=resolved_project, rows_changed=rows_changed):
            _refresh_project_pricing(db, cart=resolved_project, actor_id=user.id)

        refreshed_project = _load_project_for_cart(db, cart_id=cart.id)
        if refreshed_project is None:
            raise CartCartResolverContractError(
                status_code=404,
                error_code="PROJECT_NOT_FOUND",
                message="Cart not found.",
                details={"cart_id": str(cart.id)},
                retryable=False,
            )
        rows = _build_cart_rows(db, cart=refreshed_project)
        response = cart_approval.build_cart_open_response(
            cart=refreshed_project,
            rows=rows,
            viewer_role=str(getattr(user, "role", "") or ""),
            resolved_at=_now_utc(),
        )
        reason_codes = list(getattr(response, "blocking_reason_codes", []) or []) or _collect_reason_codes(rows)
        _record_cart_open_observability(
            db,
            cart=refreshed_project,
            actor_id=getattr(user, "id", None),
            viewer_role=str(getattr(user, "role", "") or ""),
            outcome=str(getattr(response, "resolution_state", "resolved") or "resolved"),
            reason_codes=reason_codes,
            auto_removed_count=int(
                getattr(getattr(response, "auto_removed_summary", None), "removed_count", 0) or 0
            ),
        )
        db.commit()
        return response
    except CartCartResolverContractError as exc:
        _record_cart_open_observability(
            db,
            cart=cart,
            actor_id=getattr(user, "id", None),
            viewer_role=str(getattr(user, "role", "") or ""),
            outcome="failed",
            reason_codes=[
                str(exc.details.get("reason_code") or exc.error_code)
            ],
            auto_removed_count=0,
        )
        db.rollback()
        raise
    except Exception:
        db.rollback()
        raise
