from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import inspect
from sqlalchemy.orm import Session, joinedload, selectinload

from app.crud import cart_approval_runtime as approval_runtime_crud
from app.crud import cart_product as project_product_crud
from app.crud import system_variant as system_variant_crud
from app.crud import order_version as order_version_crud
from app.models.order import Order
from app.models.order_version import OrderVersion
from app.models.cart import CartComputedSystem, CartSystem
from app.models.cart_approval_runtime import CartApprovalRuntime
from app.models.cart_product import CartProduct
from app.models.system import SystemLineageNode, SystemVariant
from app.services import lineage_resolution
from app.services import cart_computed_system
from app.services.lineage_resolution import (
    bind_project_system_lineage,
    ensure_root_lineage_node,
    sync_system_variant_lineage,
)


@dataclass(frozen=True)
class ReleaseBackfillSummary:
    lineage_roots_backfilled: int = 0
    project_system_bindings_backfilled: int = 0
    order_snapshot_restore_targets_backfilled: int = 0
    sub_child_lineage_metadata_backfilled: int = 0
    project_system_selection_fields_backfilled: int = 0
    order_version_snapshot_columns_backfilled: int = 0
    project_product_lineage_fields_backfilled: int = 0
    approval_runtime_payloads_backfilled: int = 0
    catalog_hierarchy_ready: bool = False
    computed_submit_binding_ready: bool = False
    legacy_wrapper_cutover_ready: bool = False
    legacy_computed_payload_ready: bool = False
    rollout_gate_ready: bool = False
    rollout_alerts: tuple[str, ...] = ()


_REQUIRED_COMPUTED_SUBMIT_COLUMNS = {
    "cart_id",
    "terminal_subchild_id",
    "catalog_snapshot_id",
    "candidate_token_hash",
    "candidate_fingerprint",
    "computed_payload",
}
_REQUIRED_COMPUTED_SUBMIT_INDEXES = {
    "ix_project_computed_system_project_id",
    "ix_project_computed_system_terminal_subchild_id",
}
_KNOWN_REPO_LEGACY_WRAPPER_CONSUMERS: tuple[str, ...] = ()
_MAX_ALLOWED_LEGACY_WRAPPER_EVENTS = 0


def _list_system_variant_ids(session: Session) -> list[UUID]:
    return [row[0] for row in session.query(SystemVariant.id).all()]


def _existing_lineage_variant_ids(session: Session) -> set[UUID]:
    return {
        row[0]
        for row in session.query(SystemLineageNode.legacy_system_variant_id).all()
    }


def _iter_project_systems(session: Session) -> list[CartSystem]:
    return list(session.query(CartSystem).all())


def _load_lineage_node(session: Session, lineage_node_id: UUID | None) -> SystemLineageNode | None:
    if lineage_node_id is None:
        return None
    return (
        session.query(SystemLineageNode)
        .filter(SystemLineageNode.id == lineage_node_id)
        .first()
    )


def _iter_orders_with_projects(session: Session) -> list[Order]:
    return list(
        session.query(Order)
        .options(joinedload(Order.cart))
        .all()
    )


def _iter_system_variants(session: Session) -> list[SystemVariant]:
    return list(session.query(SystemVariant).all())


def _iter_order_versions(session: Session) -> list[OrderVersion]:
    return list(session.query(OrderVersion).all())


def _iter_project_products(session: Session) -> list[CartProduct]:
    return list(
        session.query(CartProduct)
        .options(selectinload(CartProduct.product))
        .all()
    )


def _iter_runtime_rows(session: Session) -> list[CartApprovalRuntime]:
    return list(session.query(CartApprovalRuntime).all())


def _iter_project_computed_system_rows(session: Session) -> list[CartComputedSystem]:
    return list(session.query(CartComputedSystem).all())


def ensure_rollout_gate(condition: bool, code: str, message: str) -> None:
    if condition:
        return
    raise RuntimeError(f"{code}: {message}")


def _audit_catalog_hierarchy_contract_readiness(session: Session) -> dict[str, int]:
    node_by_id, _ = system_variant_crud._build_tree_index(session)
    missing_parent_nodes = 0
    missing_project_bindings = 0
    parent_mismatch_rows = 0

    for node in session.query(SystemLineageNode).all():
        parent_id = system_variant_crud._normalize_uuid_value(getattr(node, "parent_id", None))
        if parent_id is not None and parent_id not in node_by_id:
            missing_parent_nodes += 1

    for row in _iter_project_systems(session):
        lineage_node_id = system_variant_crud._normalize_uuid_value(getattr(row, "lineage_node_id", None))
        if lineage_node_id is None or lineage_node_id not in node_by_id:
            missing_project_bindings += 1
            continue

        expected_parent_id = system_variant_crud._normalize_uuid_value(
            getattr(node_by_id[lineage_node_id], "parent_id", None)
        )
        actual_parent_id = system_variant_crud._normalize_uuid_value(
            getattr(row, "parent_lineage_node_id", None)
        )
        if actual_parent_id != expected_parent_id:
            parent_mismatch_rows += 1

    return {
        "missing_parent_nodes": missing_parent_nodes,
        "missing_project_bindings": missing_project_bindings,
        "parent_mismatch_rows": parent_mismatch_rows,
    }


def verify_catalog_hierarchy_contract_readiness(session: Session) -> dict[str, int]:
    details = _audit_catalog_hierarchy_contract_readiness(session)
    total_issues = sum(int(value) for value in details.values())
    ensure_rollout_gate(
        total_issues == 0,
        "CATALOG_HIERARCHY_NOT_READY",
        (
            "owner/mother lineage invariants are not rollout-safe: "
            f"missing_parent_nodes={details['missing_parent_nodes']}, "
            f"missing_project_bindings={details['missing_project_bindings']}, "
            f"parent_mismatch_rows={details['parent_mismatch_rows']}"
        ),
    )
    return details


def _audit_computed_submit_binding_readiness(session: Session) -> dict[str, object]:
    table_name = CartComputedSystem.__tablename__
    columns: set[str] = set()
    indexes: set[str] = set()
    table_present = False

    try:
        bind = getattr(session, "bind", None)
        if bind is None and hasattr(session, "get_bind"):
            bind = session.get_bind()
        inspector = inspect(bind)
        table_names = set(inspector.get_table_names())
        table_present = table_name in table_names
        if table_present:
            columns = {str(column.get("name")) for column in inspector.get_columns(table_name)}
            indexes = {str(index.get("name")) for index in inspector.get_indexes(table_name)}
    except Exception:
        table_present = True
        columns = set(CartComputedSystem.__table__.columns.keys())
        indexes = {
            str(index.name)
            for index in CartComputedSystem.__table__.indexes
            if getattr(index, "name", None)
        }

    missing_columns = sorted(_REQUIRED_COMPUTED_SUBMIT_COLUMNS - columns)
    missing_indexes = sorted(_REQUIRED_COMPUTED_SUBMIT_INDEXES - indexes)
    return {
        "table_present": table_present,
        "missing_columns": missing_columns,
        "missing_indexes": missing_indexes,
    }


def verify_computed_submit_binding_readiness(session: Session) -> dict[str, object]:
    details = _audit_computed_submit_binding_readiness(session)
    ensure_rollout_gate(
        bool(details["table_present"]) and not details["missing_columns"] and not details["missing_indexes"],
        "COMPUTED_SUBMIT_BINDING_NOT_READY",
        (
            "candidate binding storage is not rollout-safe: "
            f"table_present={details['table_present']}, "
            f"missing_columns={details['missing_columns']}, "
            f"missing_indexes={details['missing_indexes']}"
        ),
    )
    return details


def _audit_legacy_wrapper_cutover_readiness(
    telemetry_snapshot: dict[str, int] | None = None,
) -> dict[str, object]:
    snapshot = telemetry_snapshot or lineage_resolution.get_legacy_wrapper_telemetry_snapshot()
    active_events = {
        str(event): int(count)
        for event, count in dict(snapshot or {}).items()
        if str(event).startswith("legacy_") and int(count or 0) > 0
    }
    return {
        "known_repo_consumers": list(_KNOWN_REPO_LEGACY_WRAPPER_CONSUMERS),
        "active_events": active_events,
        "total_hits": sum(active_events.values()),
        "max_allowed_hits": _MAX_ALLOWED_LEGACY_WRAPPER_EVENTS,
    }


def verify_legacy_wrapper_cutover_readiness(
    telemetry_snapshot: dict[str, int] | None = None,
) -> dict[str, object]:
    details = _audit_legacy_wrapper_cutover_readiness(telemetry_snapshot=telemetry_snapshot)
    ensure_rollout_gate(
        int(details["total_hits"]) <= int(details["max_allowed_hits"]),
        "LEGACY_WRAPPER_CUTOVER_NOT_READY",
        (
            "legacy wrapper traffic must be zero before rollout sign-off: "
            f"active_events={details['active_events']}, "
            f"known_repo_consumers={details['known_repo_consumers']}, "
            f"max_allowed_hits={details['max_allowed_hits']}"
        ),
    )
    return details


def _audit_legacy_computed_payload_reference_readiness(session: Session) -> dict[str, object]:
    rows_requiring_backfill: list[str] = []
    line_items_requiring_backfill = 0

    for row in _iter_project_computed_system_rows(session):
        gap_count = cart_computed_system.count_legacy_computed_payload_reference_gaps(
            getattr(row, "computed_payload", None),
        )
        if gap_count <= 0:
            continue
        rows_requiring_backfill.append(str(getattr(row, "id", "")))
        line_items_requiring_backfill += gap_count

    return {
        "rows_requiring_backfill": rows_requiring_backfill,
        "line_items_requiring_backfill": int(line_items_requiring_backfill),
        "checksum_recipe_version": cart_computed_system.PROJECT_COMPUTED_CHECKSUM_RECIPE_VERSION,
    }


def verify_legacy_computed_payload_reference_readiness(session: Session) -> dict[str, object]:
    details = _audit_legacy_computed_payload_reference_readiness(session)
    ensure_rollout_gate(
        not details["rows_requiring_backfill"],
        "LEGACY_COMPUTED_PAYLOAD_REFERENCE_NOT_READY",
        (
            "legacy computed payload rows still depend on item_key-only bindings: "
            f"rows_requiring_backfill={details['rows_requiring_backfill']}, "
            f"line_items_requiring_backfill={details['line_items_requiring_backfill']}, "
            f"checksum_recipe_version={details['checksum_recipe_version']}"
        ),
    )
    return details


def _capture_rollout_gate_alerts(session: Session) -> tuple[bool, bool, bool, bool, tuple[str, ...]]:
    alerts: list[str] = []

    try:
        verify_catalog_hierarchy_contract_readiness(session)
        catalog_hierarchy_ready = True
    except RuntimeError as exc:
        catalog_hierarchy_ready = False
        alerts.append(str(exc))

    try:
        verify_computed_submit_binding_readiness(session)
        computed_submit_binding_ready = True
    except RuntimeError as exc:
        computed_submit_binding_ready = False
        alerts.append(str(exc))

    try:
        verify_legacy_wrapper_cutover_readiness()
        legacy_wrapper_cutover_ready = True
    except RuntimeError as exc:
        legacy_wrapper_cutover_ready = False
        alerts.append(str(exc))

    try:
        verify_legacy_computed_payload_reference_readiness(session)
        legacy_computed_payload_ready = True
    except RuntimeError as exc:
        legacy_computed_payload_ready = False
        alerts.append(str(exc))

    return (
        catalog_hierarchy_ready,
        computed_submit_binding_ready,
        legacy_wrapper_cutover_ready,
        legacy_computed_payload_ready,
        tuple(alerts),
    )


def _resolve_backfill_actor_id(order: Order) -> UUID:
    cart = getattr(order, "cart", None)
    actor_id = (
        getattr(order, "created_by", None)
        or getattr(cart, "created_by", None)
        or getattr(order, "tenant_id", None)
    )
    if actor_id is None:
        raise ValueError(f"Backfill actor could not be resolved for order {getattr(order, 'id', None)}")
    return actor_id


def backfill_lineage_roots(session: Session) -> int:
    created_count = 0
    existing_variant_ids = _existing_lineage_variant_ids(session)
    for variant_id in _list_system_variant_ids(session):
        if variant_id not in existing_variant_ids:
            created_count += 1
        ensure_root_lineage_node(session, variant_id)
    return created_count


def backfill_system_variant_parent_links(session: Session) -> int:
    updated_count = 0
    parent_variant_by_child: dict[UUID, UUID] = {}
    rows = (
        session.query(
            SystemLineageNode.legacy_system_variant_id,
            SystemLineageNode.parent_id,
        )
        .all()
    )
    lineage_by_id = {
        row.id: row.legacy_system_variant_id
        for row in session.query(SystemLineageNode.id, SystemLineageNode.legacy_system_variant_id).all()
    }
    for child_variant_id, parent_lineage_id in rows:
        if parent_lineage_id is None:
            continue
        parent_variant_id = lineage_by_id.get(parent_lineage_id)
        if parent_variant_id is not None:
            parent_variant_by_child[child_variant_id] = parent_variant_id

    for variant in _iter_system_variants(session):
        requested_parent_variant_id = parent_variant_by_child.get(getattr(variant, "id", None))
        if getattr(variant, "parent_system_variant_id", None) is None and requested_parent_variant_id is not None:
            variant.parent_system_variant_id = requested_parent_variant_id
            session.add(variant)
            updated_count += 1
        sync_system_variant_lineage(session, variant=variant)
    session.flush()
    return updated_count


def backfill_project_system_lineage_bindings(session: Session) -> int:
    updated_count = 0
    for row in _iter_project_systems(session):
        if getattr(row, "lineage_node_id", None) is None:
            bind_project_system_lineage(
                session,
                project_system=row,
                source_kind=str(getattr(row, "source_kind", "local") or "local"),
            )
            updated_count += 1
            continue

        lineage_node = _load_lineage_node(session, getattr(row, "lineage_node_id", None))
        if lineage_node is None:
            bind_project_system_lineage(
                session,
                project_system=row,
                source_kind=str(getattr(row, "source_kind", "local") or "local"),
            )
            updated_count += 1
            continue

        expected_parent_id = getattr(lineage_node, "parent_id", None)
        if getattr(row, "parent_lineage_node_id", None) != expected_parent_id:
            row.parent_lineage_node_id = expected_parent_id
            session.add(row)
            updated_count += 1
    session.flush()
    return updated_count


def backfill_sub_child_lineage_metadata(session: Session) -> int:
    updated_count = 0
    rows = list(
        session.query(SystemLineageNode)
        .options(joinedload(SystemLineageNode.legacy_system_variant))
        .all()
    )
    for row in rows:
        before = (
            getattr(row, "display_name", None),
            getattr(row, "reason_variant_code", None),
            getattr(row, "source_kind", None),
            getattr(row, "resolution_state", None),
            getattr(row, "template_lineage_node_id", None),
            getattr(row, "same_source_group_id", None),
            getattr(row, "append_only_key", None),
            tuple(getattr(row, "provenance_path", None) or []),
            getattr(row, "revision", None),
        )
        system_variant_crud._sync_lineage_persistence_fields(
            session,
            lineage_node=row,
            cart_scope_id=getattr(row, "cart_scope_id", None),
            increment_revision=False,
        )
        after = (
            getattr(row, "display_name", None),
            getattr(row, "reason_variant_code", None),
            getattr(row, "source_kind", None),
            getattr(row, "resolution_state", None),
            getattr(row, "template_lineage_node_id", None),
            getattr(row, "same_source_group_id", None),
            getattr(row, "append_only_key", None),
            tuple(getattr(row, "provenance_path", None) or []),
            getattr(row, "revision", None),
        )
        if before != after:
            updated_count += 1
    session.flush()
    return updated_count


def backfill_project_system_selection_fields(session: Session) -> int:
    updated_count = 0
    node_by_id, children_by_parent = system_variant_crud._build_tree_index(session)
    for row in _iter_project_systems(session):
        ancestor_context_lineage_node_ids = [
            system_variant_crud._normalize_uuid_value(value)
            for value in list(getattr(row, "ancestor_context_lineage_node_ids", None) or [])
        ]
        ancestor_context_lineage_node_ids = [
            value for value in ancestor_context_lineage_node_ids if value is not None
        ]
        root_lineage_node_id = (
            ancestor_context_lineage_node_ids[0]
            if ancestor_context_lineage_node_ids
            else system_variant_crud._normalize_uuid_value(getattr(row, "lineage_node_id", None))
        )
        if root_lineage_node_id is None or root_lineage_node_id not in node_by_id:
            continue
        lineage_node = node_by_id[root_lineage_node_id]
        subtree_ids = system_variant_crud._collect_subtree_ids(
            root_lineage_node_id=root_lineage_node_id,
            children_by_parent=children_by_parent,
        )
        target_lineage_node_id = system_variant_crud._normalize_uuid_value(
            getattr(row, "effective_cart_selection_target_lineage_node_id", None)
        )
        if target_lineage_node_id is None or not system_variant_crud._is_leaf_node(
            lineage_node_id=target_lineage_node_id,
            children_by_parent=children_by_parent,
            subtree_ids=subtree_ids,
        ):
            target_lineage_node_id = system_variant_crud._default_effective_target(
                root_node=lineage_node,
                subtree_ids=subtree_ids,
                node_by_id=node_by_id,
                children_by_parent=children_by_parent,
                selected_project_rows=[row],
            )
        ancestor_context_lineage_node_ids = system_variant_crud._ancestor_context_lineage_node_ids(
            root_lineage_node_id=root_lineage_node_id,
            target_lineage_node_id=target_lineage_node_id,
            node_by_id=node_by_id,
        )
        target_node = node_by_id.get(target_lineage_node_id)
        if target_node is None:
            continue
        row_changed = False
        if getattr(row, "effective_cart_selection_target_lineage_node_id", None) != target_lineage_node_id:
            row.effective_cart_selection_target_lineage_node_id = target_lineage_node_id
            row_changed = True
        if list(getattr(row, "ancestor_context_lineage_node_ids", None) or []) != ancestor_context_lineage_node_ids:
            row.ancestor_context_lineage_node_ids = ancestor_context_lineage_node_ids
            row_changed = True
        same_source_group_id = system_variant_crud._same_source_group_id(target_node)
        if getattr(row, "same_source_group_id", None) != same_source_group_id:
            row.same_source_group_id = same_source_group_id
            row_changed = True
        if getattr(row, "selection_revision", None) is None:
            row.selection_revision = 0
            row_changed = True
        if row_changed:
            session.add(row)
            updated_count += 1
    session.flush()
    return updated_count


def backfill_order_snapshot_restore_targets(session: Session) -> int:
    backfilled_count = 0
    for order in _iter_orders_with_projects(session):
        baseline = order_version_crud.get_baseline_order_version(session, order_id=order.id)
        if baseline is not None and order_version_crud.get_snapshot_version_id(baseline) is not None:
            continue

        cart = getattr(order, "cart", None)
        order_version_crud.ensure_baseline_order_version(
            session,
            order=order,
            created_by=_resolve_backfill_actor_id(order),
            reason="legacy_snapshot_backfill_phase04_01",
            source_cart_revision=getattr(cart, "cart_revision", None) if cart is not None else None,
        )
        backfilled_count += 1
    session.flush()
    return backfilled_count


def backfill_order_version_snapshot_columns(session: Session) -> int:
    updated_count = 0
    for row in _iter_order_versions(session):
        before = (
            getattr(row, "snapshot_version_id", None),
            dict(getattr(row, "snapshot_data", None) or {}),
            getattr(row, "lineage_manifest", None),
        )
        snapshot_version_id = order_version_crud.ensure_snapshot_version_fields(
            row,
            read_snapshot_data=True,
            allow_generated_fallback=True,
        )
        if snapshot_version_id is None:
            continue
        after = (
            getattr(row, "snapshot_version_id", None),
            dict(getattr(row, "snapshot_data", None) or {}),
            getattr(row, "lineage_manifest", None),
        )
        if before == after:
            continue
        session.add(row)
        updated_count += 1
    session.flush()
    return updated_count


def backfill_project_product_lineage_fields(session: Session) -> int:
    updated_count = 0
    for row in _iter_project_products(session):
        preserve_existing_when_unresolved = (
            str(getattr(row, "resolution_state", "active") or "active") == "auto_removed"
            or not bool(getattr(row, "is_active", True))
        )
        changed = project_product_crud.sync_project_product_lineage_projection_row(
            session,
            row=row,
            product=getattr(row, "product", None),
            preserve_existing_when_unresolved=preserve_existing_when_unresolved,
        )
        if not changed:
            continue
        session.add(row)
        updated_count += 1
    session.flush()
    return updated_count


def backfill_project_approval_runtime_payloads(session: Session) -> int:
    updated_count = 0
    for row in _iter_runtime_rows(session):
        sync_state, impact_runtime = approval_runtime_crud._split_sync_payload(getattr(row, "sync_state", None))
        normalized_impact_runtime = approval_runtime_crud.normalize_impact_runtime_payload(impact_runtime)
        merged_sync_state = approval_runtime_crud._merge_sync_payload(
            price_sync=sync_state,
            impact_runtime=normalized_impact_runtime,
        )
        if getattr(row, "sync_state", None) == merged_sync_state:
            continue
        row.sync_state = merged_sync_state
        session.add(row)
        updated_count += 1
    session.flush()
    return updated_count


def backfill_release_guardrails(session: Session) -> ReleaseBackfillSummary:
    lineage_roots_backfilled = backfill_lineage_roots(session)
    project_system_bindings_backfilled = backfill_project_system_lineage_bindings(session)
    order_snapshot_restore_targets_backfilled = backfill_order_snapshot_restore_targets(session)
    (
        catalog_hierarchy_ready,
        computed_submit_binding_ready,
        legacy_wrapper_cutover_ready,
        legacy_computed_payload_ready,
        rollout_alerts,
    ) = _capture_rollout_gate_alerts(
        session
    )
    return ReleaseBackfillSummary(
        lineage_roots_backfilled=lineage_roots_backfilled,
        project_system_bindings_backfilled=project_system_bindings_backfilled,
        order_snapshot_restore_targets_backfilled=order_snapshot_restore_targets_backfilled,
        catalog_hierarchy_ready=catalog_hierarchy_ready,
        computed_submit_binding_ready=computed_submit_binding_ready,
        legacy_wrapper_cutover_ready=legacy_wrapper_cutover_ready,
        legacy_computed_payload_ready=legacy_computed_payload_ready,
        rollout_gate_ready=(
            catalog_hierarchy_ready
            and computed_submit_binding_ready
            and legacy_wrapper_cutover_ready
            and legacy_computed_payload_ready
        ),
        rollout_alerts=rollout_alerts,
    )


def backfill_sub_child_option_a_foundation(session: Session) -> ReleaseBackfillSummary:
    lineage_roots_backfilled = backfill_lineage_roots(session)
    project_system_bindings_backfilled = backfill_project_system_lineage_bindings(session)
    sub_child_lineage_metadata_backfilled = backfill_sub_child_lineage_metadata(session)
    project_system_selection_fields_backfilled = backfill_project_system_selection_fields(session)
    return ReleaseBackfillSummary(
        lineage_roots_backfilled=lineage_roots_backfilled,
        project_system_bindings_backfilled=project_system_bindings_backfilled,
        sub_child_lineage_metadata_backfilled=sub_child_lineage_metadata_backfilled,
        project_system_selection_fields_backfilled=project_system_selection_fields_backfilled,
    )


def backfill_phase04_sub_child_cutover(session: Session) -> ReleaseBackfillSummary:
    project_system_selection_fields_backfilled = backfill_project_system_selection_fields(session)
    order_snapshot_restore_targets_backfilled = backfill_order_snapshot_restore_targets(session)
    order_version_snapshot_columns_backfilled = backfill_order_version_snapshot_columns(session)
    project_product_lineage_fields_backfilled = backfill_project_product_lineage_fields(session)
    approval_runtime_payloads_backfilled = backfill_project_approval_runtime_payloads(session)
    return ReleaseBackfillSummary(
        project_system_selection_fields_backfilled=project_system_selection_fields_backfilled,
        order_snapshot_restore_targets_backfilled=order_snapshot_restore_targets_backfilled,
        order_version_snapshot_columns_backfilled=order_version_snapshot_columns_backfilled,
        project_product_lineage_fields_backfilled=project_product_lineage_fields_backfilled,
        approval_runtime_payloads_backfilled=approval_runtime_payloads_backfilled,
    )
