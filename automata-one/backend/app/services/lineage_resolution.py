from __future__ import annotations

from collections import Counter
import copy
import hashlib
import json
import logging
from threading import Lock
from dataclasses import dataclass
from typing import Any, Iterable
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import inspect
from sqlalchemy.orm import Session

from app.models.cart import Cart, CartSystem
from app.models.system import SystemLineageNode, SystemVariant
from app.schemas.system import (
    AccordionItemReadModel,
    CanonicalNodeCreateRequest,
    CanonicalNodeUpdateRequest,
    CanonicalNodeWriteResultModel,
    LeafEffectiveReadModel,
    LeafEffectiveReadRequest,
    LeafIdentityRead,
    LeafProvenanceReadModel,
    LeafProvenanceReadRequest,
    LineageTreeReadModel,
    ProvenanceContribution,
    ProvenanceLayer,
    SameSourceGroupReadModel,
    SUBCHILD_INHERITANCE_BUCKETS,
    SubchildCreateRequest,
    SubchildDetailReadModel,
    SubChildLineageReadModel,
    SubchildUpdateRequest,
)

LINEAGE_DEPTH_SOFT_WARNING = 7
LINEAGE_DEPTH_HARD_LIMIT = 9
_LEGACY_CANONICAL_UUID_FIELDS = {
    "system_variant_id",
    "parent_lineage_node_id",
    "lineage_node_id",
}
logger = logging.getLogger(__name__)
_LEGACY_WRAPPER_TELEMETRY_LOCK = Lock()
_LEGACY_WRAPPER_TELEMETRY: Counter[str] = Counter()
_CALC_KEY_FIELD_BY_BUCKET = {
    "calc_variables": "key",
    "calc_rules": "key",
    "derived_variables": "id",
}


def clear_legacy_wrapper_telemetry() -> None:
    with _LEGACY_WRAPPER_TELEMETRY_LOCK:
        _LEGACY_WRAPPER_TELEMETRY.clear()


def get_legacy_wrapper_telemetry_snapshot() -> dict[str, int]:
    with _LEGACY_WRAPPER_TELEMETRY_LOCK:
        return dict(_LEGACY_WRAPPER_TELEMETRY)


@dataclass(frozen=True)
class ResolvedLineageNode:
    lineage_node_id: UUID
    legacy_system_variant_id: UUID
    parent_lineage_node_id: UUID | None
    depth: int
    source_kind: str


@dataclass(frozen=True)
class ResolvedSubchildContext:
    lineage_node_id: UUID
    owning_system_id: UUID
    owning_system_variant_id: UUID
    immediate_parent_type: str
    immediate_parent_id: UUID


@dataclass(frozen=True)
class ResolvedTerminalCandidateInputs:
    lineage_node_id: UUID
    owning_system_id: UUID
    owning_system_variant_id: UUID
    subchild_name: str
    lineage_path: list[UUID]
    catalog_snapshot_id: str
    effective_payload: dict[str, Any]
    effective_payload_digest: str


@dataclass(frozen=True)
class _CreateSubchildContext:
    system_id: UUID
    mother_subchild_id: UUID | None
    mother_depth: int | None
    mother_is_sellable: bool


@dataclass(frozen=True)
class _SubchildDomainContext:
    node: SystemLineageNode
    system_id: UUID
    mother_subchild_id: UUID | None
    name: str
    depth: int
    is_sellable: bool
    child_count: int
    inheritance: dict[str, Any]
    local_definitions: dict[str, list[dict[str, Any]]]
    visible_definition_ids: dict[str, list[UUID]]
    inherited_by_bucket: dict[str, list[dict[str, Any]]]
    effective_by_bucket: dict[str, list[dict[str, Any]]]


class LineageInvariantViolation(ValueError):
    def __init__(self, reason_code: str, details: dict[str, object] | None = None):
        self.reason_code = reason_code
        self.details = details or {}
        super().__init__(reason_code)


class LineageContractError(Exception):
    def __init__(
        self,
        *,
        status_code: int,
        code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass(frozen=True)
class _VariantLineageSnapshot:
    id: UUID
    system_id: UUID | None
    is_active: bool
    is_deleted: bool


def ensure_depth_within_limit(depth: int) -> int:
    if depth > LINEAGE_DEPTH_HARD_LIMIT:
        raise LineageInvariantViolation(
            "LINEAGE_DEPTH_HARD_LIMIT_EXCEEDED",
            {"depth": depth, "hard_limit": LINEAGE_DEPTH_HARD_LIMIT},
        )
    return depth


def validate_parent_change(
    existing_parent_id: UUID | None,
    requested_parent_id: UUID | None,
) -> None:
    if existing_parent_id != requested_parent_id:
        raise LineageInvariantViolation(
            "LINEAGE_REPARENT_FORBIDDEN",
            {
                "existing_parent_id": str(existing_parent_id) if existing_parent_id else None,
                "requested_parent_id": str(requested_parent_id) if requested_parent_id else None,
            },
        )


def ensure_parent_delete_allowed(session: Session, lineage_node_id: UUID) -> None:
    with session.no_autoflush:
        child_exists = (
            session.query(SystemLineageNode.id)
            .filter(SystemLineageNode.parent_id == lineage_node_id)
            .first()
        )
    if child_exists is not None:
        raise LineageInvariantViolation(
            "LINEAGE_PARENT_DELETE_FORBIDDEN",
            {"lineage_node_id": str(lineage_node_id)},
        )


def ensure_no_cycle(
    session: Session,
    *,
    lineage_node_id: UUID,
    requested_parent_id: UUID | None,
) -> None:
    if requested_parent_id is None:
        return

    cursor = requested_parent_id
    visited: set[UUID] = {lineage_node_id}
    while cursor is not None:
        if cursor in visited:
            raise LineageInvariantViolation(
                "LINEAGE_CYCLE_DETECTED",
                {
                    "lineage_node_id": str(lineage_node_id),
                    "requested_parent_id": str(requested_parent_id),
                },
            )
        visited.add(cursor)
        with session.no_autoflush:
            parent = (
                session.query(SystemLineageNode.parent_id)
                .filter(SystemLineageNode.id == cursor)
                .first()
            )
        cursor = parent[0] if parent else None


def _lineage_status_from_variant(variant: SystemVariant) -> tuple[bool, str | None]:
    if bool(getattr(variant, "is_deleted", False)):
        return False, "SYSTEM_VARIANT_DELETED"
    if not bool(getattr(variant, "is_active", True)):
        return False, "SYSTEM_VARIANT_INACTIVE"
    return True, None


def _system_variant_parent_authoring_available(session: Session) -> bool:
    try:
        columns = inspect(session.get_bind()).get_columns("system_variant")
    except Exception:
        return True
    return any(str(column.get("name")) == "parent_system_variant_id" for column in columns)


def _load_system_variant(session: Session, variant_id: UUID | None) -> SystemVariant | None:
    if variant_id is None:
        return None
    with session.no_autoflush:
        return (
            session.query(SystemVariant)
            .filter(SystemVariant.id == variant_id)
            .first()
        )


def _load_lineage_node_for_variant(
    session: Session,
    *,
    legacy_system_variant_id: UUID | None,
) -> SystemLineageNode | None:
    if legacy_system_variant_id is None:
        return None
    with session.no_autoflush:
        return (
            session.query(SystemLineageNode)
            .filter(SystemLineageNode.legacy_system_variant_id == legacy_system_variant_id)
            .first()
        )


def _propagate_lineage_depths(
    session: Session,
    *,
    lineage_node: SystemLineageNode,
) -> None:
    queue: list[SystemLineageNode] = [lineage_node]
    visited: set[UUID] = set()
    while queue:
        current = queue.pop(0)
        current_id = getattr(current, "id", None)
        if current_id is None or current_id in visited:
            continue
        visited.add(current_id)
        base_depth = int(getattr(current, "depth", 0) or 0)
        children = (
            session.query(SystemLineageNode)
            .filter(SystemLineageNode.parent_id == current_id)
            .all()
        )
        for child in children:
            child.depth = ensure_depth_within_limit(base_depth + 1)
            session.add(child)
            queue.append(child)


def _sync_project_system_bindings_for_variant(
    session: Session,
    *,
    variant_id: UUID,
    lineage_node: SystemLineageNode,
) -> None:
    rows = (
        session.query(CartSystem)
        .filter(CartSystem.system_variant_id == variant_id)
        .all()
    )
    for row in rows:
        row.lineage_node_id = lineage_node.id
        row.parent_lineage_node_id = lineage_node.parent_id
        if not getattr(row, "source_kind", None):
            row.source_kind = "local"
        if not getattr(row, "resolution_state", None):
            row.resolution_state = "active"
        session.add(row)


def sync_system_variant_lineage(
    session: Session,
    *,
    variant: SystemVariant,
) -> SystemLineageNode:
    lineage_node = ensure_root_lineage_node(session, variant.id)
    parent_variant_id = getattr(variant, "parent_system_variant_id", None)
    parent_lineage_node = None
    depth = 0

    if parent_variant_id is not None:
        parent_variant = _load_system_variant(session, parent_variant_id)
        if parent_variant is None:
            raise LineageInvariantViolation(
                "LINEAGE_PARENT_MISSING",
                {"parent_system_variant_id": str(parent_variant_id)},
            )
        if getattr(parent_variant, "system_id", None) != getattr(variant, "system_id", None):
            raise LineageInvariantViolation(
                "LINEAGE_PARENT_MISSING",
                {
                    "parent_system_variant_id": str(parent_variant_id),
                    "system_id": str(getattr(variant, "system_id", None)),
                },
            )
        parent_lineage_node = ensure_root_lineage_node(session, parent_variant.id)
        ensure_no_cycle(
            session,
            lineage_node_id=lineage_node.id,
            requested_parent_id=parent_lineage_node.id,
        )
        depth = ensure_depth_within_limit(int(getattr(parent_lineage_node, "depth", 0) or 0) + 1)

    requested_parent_id = getattr(parent_lineage_node, "id", None)
    current_parent_id = getattr(lineage_node, "parent_id", None)
    if current_parent_id is not None and current_parent_id != requested_parent_id:
        raise LineageInvariantViolation(
            "LINEAGE_REPARENT_FORBIDDEN",
            {
                "lineage_node_id": str(getattr(lineage_node, "id", "")),
                "existing_parent_id": str(current_parent_id),
                "requested_parent_id": str(requested_parent_id) if requested_parent_id else None,
            },
        )

    lineage_node.parent_id = requested_parent_id
    lineage_node.depth = ensure_depth_within_limit(depth)
    session.add(lineage_node)
    _propagate_lineage_depths(session, lineage_node=lineage_node)
    _sync_project_system_bindings_for_variant(session, variant_id=variant.id, lineage_node=lineage_node)
    session.flush()
    return lineage_node


def assign_system_variant_parent(
    session: Session,
    *,
    variant: SystemVariant,
    parent_system_variant_id: UUID | None,
) -> SystemLineageNode:
    current_parent_variant_id = getattr(variant, "parent_system_variant_id", None)
    if current_parent_variant_id is not None and current_parent_variant_id != parent_system_variant_id:
        raise LineageInvariantViolation(
            "LINEAGE_REPARENT_FORBIDDEN",
            {
                "system_variant_id": str(getattr(variant, "id", "")),
                "existing_parent_system_variant_id": str(current_parent_variant_id),
                "requested_parent_system_variant_id": (
                    str(parent_system_variant_id) if parent_system_variant_id is not None else None
                ),
            },
        )
    variant.parent_system_variant_id = parent_system_variant_id
    session.add(variant)
    session.flush()
    return sync_system_variant_lineage(session, variant=variant)


def ensure_root_lineage_node(session: Session, legacy_system_variant_id: UUID) -> SystemLineageNode:
    with session.no_autoflush:
        variant_row = (
            session.query(
                SystemVariant.id,
                SystemVariant.system_id,
                SystemVariant.is_active,
                SystemVariant.is_deleted,
            )
            .filter(SystemVariant.id == legacy_system_variant_id)
            .first()
        )
    if variant_row is None:
        raise LineageInvariantViolation(
            "LINEAGE_PARENT_MISSING",
            {"legacy_system_variant_id": str(legacy_system_variant_id)},
        )
    variant = _VariantLineageSnapshot(
        id=variant_row.id,
        system_id=getattr(variant_row, "system_id", None),
        is_active=bool(getattr(variant_row, "is_active", True)),
        is_deleted=bool(getattr(variant_row, "is_deleted", False)),
    )

    with session.no_autoflush:
        lineage_node = (
            session.query(SystemLineageNode)
            .filter(SystemLineageNode.legacy_system_variant_id == legacy_system_variant_id)
            .first()
        )
    is_active, lineage_reason = _lineage_status_from_variant(variant)

    if lineage_node is None:
        lineage_node = SystemLineageNode(
            legacy_system_variant_id=variant.id,
            parent_id=None,
            depth=ensure_depth_within_limit(0),
            is_active=is_active,
            lineage_status_reason=lineage_reason,
        )
        session.add(lineage_node)
        session.flush()
        return lineage_node

    lineage_node.is_active = is_active
    lineage_node.lineage_status_reason = lineage_reason
    lineage_node.depth = ensure_depth_within_limit(int(lineage_node.depth or 0))
    session.add(lineage_node)
    session.flush()
    return lineage_node


def resolve_lineage_node(
    session: Session,
    legacy_system_variant_id: UUID,
    *,
    source_kind: str = "local",
) -> ResolvedLineageNode:
    if _system_variant_parent_authoring_available(session):
        variant = _load_system_variant(session, legacy_system_variant_id)
        if variant is None:
            raise LineageInvariantViolation(
                "LINEAGE_PARENT_MISSING",
                {"legacy_system_variant_id": str(legacy_system_variant_id)},
            )
        lineage_node = sync_system_variant_lineage(session, variant=variant)
    else:
        lineage_node = ensure_root_lineage_node(session, legacy_system_variant_id)
    return ResolvedLineageNode(
        lineage_node_id=lineage_node.id,
        legacy_system_variant_id=lineage_node.legacy_system_variant_id,
        parent_lineage_node_id=lineage_node.parent_id,
        depth=ensure_depth_within_limit(int(lineage_node.depth or 0)),
        source_kind=source_kind,
    )


def bind_project_system_lineage(
    session: Session,
    *,
    project_system: CartSystem,
    source_kind: str = "local",
) -> ResolvedLineageNode:
    resolved = resolve_lineage_node(
        session,
        project_system.system_variant_id,
        source_kind=source_kind,
    )
    current_lineage_node_id = getattr(project_system, "lineage_node_id", None)
    if current_lineage_node_id is not None and current_lineage_node_id != resolved.lineage_node_id:
        raise LineageInvariantViolation(
            "LINEAGE_REPARENT_FORBIDDEN",
            {
                "cart_system_id": str(getattr(project_system, "id", "")),
                "existing_lineage_node_id": str(current_lineage_node_id),
                "resolved_lineage_node_id": str(resolved.lineage_node_id),
            },
        )

    current_parent_lineage_node_id = getattr(project_system, "parent_lineage_node_id", None)
    if current_parent_lineage_node_id is not None:
        validate_parent_change(
            current_parent_lineage_node_id,
            resolved.parent_lineage_node_id,
        )

    project_system.lineage_node_id = resolved.lineage_node_id
    project_system.parent_lineage_node_id = resolved.parent_lineage_node_id
    project_system.source_kind = source_kind
    if not getattr(project_system, "resolution_state", None):
        project_system.resolution_state = "active"
    return resolved


def build_lineage_manifest(project_systems: Iterable[CartSystem]) -> list[dict[str, object]]:
    manifest: list[dict[str, object]] = []
    seen: set[tuple[str, str]] = set()
    rows = sorted(project_systems, key=lambda row: str(getattr(row, "id", "")))
    for row in rows:
        lineage_node_id = getattr(row, "lineage_node_id", None)
        if lineage_node_id is None:
            continue
        selected_leaf_variant_id = getattr(row, "system_variant_id", None)
        dedupe_key = (str(lineage_node_id), str(selected_leaf_variant_id))
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        manifest.append(
            {
                "lineage_node_id": str(lineage_node_id),
                "parent_lineage_node_id": (
                    str(getattr(row, "parent_lineage_node_id", None))
                    if getattr(row, "parent_lineage_node_id", None) is not None
                    else None
                ),
                "selected_leaf_variant_id": (
                    str(selected_leaf_variant_id) if selected_leaf_variant_id is not None else None
                ),
                "source_kind": getattr(row, "source_kind", "local"),
            }
        )
    return manifest


def build_lineage_manifest_for_project(session: Session, *, cart_id: UUID) -> list[dict[str, object]]:
    with session.no_autoflush:
        project_systems = (
            session.query(CartSystem)
            .filter(CartSystem.cart_id == cart_id)
            .all()
        )
    return build_lineage_manifest(project_systems)


def raise_contract_error(
    *,
    status_code: int,
    error_code: str,
    message: str,
    details: dict[str, object] | None = None,
    retryable: bool = False,
) -> None:
    raise HTTPException(
        status_code=status_code,
        detail={
            "error_code": error_code,
            "message": message,
            "details": details or {},
            "retryable": retryable,
        },
    )


def reject_legacy_canonical_payload(payload: dict[str, Any] | None) -> None:
    if not isinstance(payload, dict):
        return

    source_kind = str(payload.get("source_kind", "") or "").strip().lower()
    if source_kind in {"same_source", "template"}:
        raise_contract_error(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            error_code="ENUM_SOURCE_KIND_UNSUPPORTED",
            message="Unsupported source_kind value.",
            details={"field": "source_kind", "allowed_values": ["inherited", "local"]},
            retryable=False,
        )

    for field in _LEGACY_CANONICAL_UUID_FIELDS:
        if isinstance(payload.get(field), int):
            raise_contract_error(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                error_code="LEGACY_ID_TYPE_UNSUPPORTED",
                message="Canonical identity fields must be UUID values.",
                details={"field": field},
                retryable=False,
            )


def raise_legacy_route_retired(
    *,
    error_code: str,
    message: str,
    successor_endpoint: str,
    details: dict[str, object] | None = None,
) -> None:
    payload_details = {
        "successor_endpoint": successor_endpoint,
    }
    if details:
        payload_details.update(details)
    raise_contract_error(
        status_code=status.HTTP_410_GONE,
        error_code=error_code,
        message=message,
        details=payload_details,
        retryable=False,
    )


def log_lineage_contract_event(event: str, payload: dict[str, Any]) -> None:
    if str(event).startswith("legacy_"):
        with _LEGACY_WRAPPER_TELEMETRY_LOCK:
            _LEGACY_WRAPPER_TELEMETRY[str(event)] += 1
    logger.info("lineage_contract_event", extra={"event": event, **payload})


def ensure_effective_target_is_leaf(*, is_leaf: bool, lineage_node_id: UUID) -> None:
    if is_leaf:
        return
    raise_contract_error(
        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
        error_code="CART_SELECTION_TARGET_NOT_LEAF",
        message="Effective cart selection target must be a leaf lineage node.",
        details={"lineage_node_id": str(lineage_node_id)},
        retryable=False,
    )


class LegacySubchildAdapterService:
    """Read-only compatibility bridge; legacy mutation paths stay retired."""

    def __init__(self, db: Session) -> None:
        self.db = db
        self._lineage_service = LineageResolutionService(db)

    def read_legacy_subchild_tree(
        self,
        *,
        lineage_node_id: UUID,
        cart_id: UUID,
        view: str,
        include_same_source_groups: bool,
        actor,
    ) -> SubChildLineageReadModel:
        from app.crud import system_variant as system_variant_crud

        if view not in {"draft", "active"}:
            raise_contract_error(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                error_code="LINEAGE_INVARIANT_VIOLATION",
                message="Unsupported lineage view.",
                details={"view": view},
                retryable=False,
            )
        log_lineage_contract_event(
            "legacy_subchild_read_bridge_used",
            {
                "lineage_node_id": str(lineage_node_id),
                "cart_id": str(cart_id),
                "view": view,
                "include_same_source_groups": bool(include_same_source_groups),
            },
        )
        cart = self._lineage_service._ensure_project_access(cart_id=cart_id, actor=actor)
        root_node = system_variant_crud._load_lineage_node(
            self.db,
            lineage_node_id=lineage_node_id,
        )
        system_variant_id = system_variant_crud._normalize_uuid_value(
            getattr(root_node, "legacy_system_variant_id", None)
        )
        if system_variant_id is None:
            raise_contract_error(
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="LINEAGE_NODE_NOT_FOUND",
                message="Lineage node does not exist in this cart.",
                details={"lineage_node_id": str(lineage_node_id)},
                retryable=False,
            )
        canonical_tree = self._lineage_service.get_lineage_tree(
            system_variant_id=system_variant_id,
            actor=actor,
        )
        return self._to_legacy_tree_response(
            cart=cart,
            lineage_node_id=lineage_node_id,
            canonical_tree=canonical_tree,
            view=view,
            include_same_source_groups=include_same_source_groups,
        )

    def archive_legacy_subchild(
        self,
        *,
        lineage_node_id: UUID,
        lineage_revision: int,
        actor,
    ) -> CanonicalNodeWriteResultModel:
        return self._lineage_service.update_lineage_node(
            lineage_node_id=lineage_node_id,
            payload=CanonicalNodeUpdateRequest(
                lineage_revision=max(int(lineage_revision), 1),
                archive_state="archived",
            ),
            actor=actor,
        )

    def retire_legacy_create(
        self,
        *,
        parent_lineage_node_id: UUID,
        payload: dict[str, Any],
        idempotency_key: str | None,
    ) -> None:
        reject_legacy_canonical_payload(payload)
        log_lineage_contract_event(
            "legacy_subchild_create_retired_used",
            {
                "parent_lineage_node_id": str(parent_lineage_node_id),
                "idempotency_key_present": bool(idempotency_key),
            },
        )
        raise_legacy_route_retired(
            error_code="LEGACY_SUB_CHILD_CREATE_RETIRED",
            message="Legacy sub-child create endpoint is retired; use canonical lineage create.",
            successor_endpoint="/api/canonical/lineage/nodes",
            details={
                "parent_lineage_node_id": str(parent_lineage_node_id),
                "idempotency_key_present": bool(idempotency_key),
            },
        )

    def retire_legacy_update(
        self,
        *,
        sub_child_lineage_node_id: UUID,
        cart_id: UUID | None,
        payload: dict[str, Any],
    ) -> None:
        reject_legacy_canonical_payload(payload)
        log_lineage_contract_event(
            "legacy_subchild_update_retired_used",
            {
                "lineage_node_id": str(sub_child_lineage_node_id),
                "cart_id": str(cart_id) if cart_id is not None else None,
            },
        )
        raise_legacy_route_retired(
            error_code="LEGACY_SUB_CHILD_UPDATE_RETIRED",
            message="Legacy sub-child update endpoint is retired; use canonical lineage patch.",
            successor_endpoint=f"/api/canonical/lineage/nodes/{sub_child_lineage_node_id}",
            details={
                "lineage_node_id": str(sub_child_lineage_node_id),
                "cart_id": str(cart_id) if cart_id is not None else None,
            },
        )

    def retire_legacy_selection(
        self,
        *,
        lineage_node_id: UUID,
        cart_id: UUID | None,
        payload: dict[str, Any],
    ) -> None:
        reject_legacy_canonical_payload(payload)
        log_lineage_contract_event(
            "legacy_selection_retired_used",
            {
                "lineage_node_id": str(lineage_node_id),
                "cart_id": str(cart_id) if cart_id is not None else None,
            },
        )
        raise_legacy_route_retired(
            error_code="LEGACY_SELECTION_FLOW_RETIRED",
            message="Legacy descendant selection flow is retired; use canonical resolve plus cart preview/apply.",
            successor_endpoint=f"/api/canonical/lineage/leaves/{lineage_node_id}/resolve-effective",
            details={
                "lineage_node_id": str(lineage_node_id),
                "cart_id": str(cart_id) if cart_id is not None else None,
                "project_preview_endpoint": (
                    f"/api/carts/{cart_id}/lineage-leaf-applications/preview-impact"
                    if cart_id is not None
                    else "/api/carts/{cart_id}/lineage-leaf-applications/preview-impact"
                ),
                "project_apply_endpoint": (
                    f"/api/carts/{cart_id}/lineage-leaf-applications"
                    if cart_id is not None
                    else "/api/carts/{cart_id}/lineage-leaf-applications"
                ),
            },
        )

    def _to_legacy_tree_response(
        self,
        *,
        cart: Cart,
        lineage_node_id: UUID,
        canonical_tree: LineageTreeReadModel,
        view: str,
        include_same_source_groups: bool,
    ) -> SubChildLineageReadModel:
        from app.crud import system_variant as system_variant_crud

        del include_same_source_groups

        node_by_id, children_by_parent = system_variant_crud._build_tree_index(self.db)
        root_node = node_by_id.get(lineage_node_id) or system_variant_crud._load_lineage_node(
            self.db,
            lineage_node_id=lineage_node_id,
        )
        subtree_ids = {
            UUID(str(node.lineage_node_id))
            for node in canonical_tree.nodes
        } or {lineage_node_id}
        direct_children = [
            child
            for child in children_by_parent.get(root_node.id, [])
            if getattr(child, "id", None) in subtree_ids
        ]
        grouped_nodes: dict[str, list] = {}
        for node in direct_children:
            read_model = system_variant_crud._build_sub_child_node(
                node=node,
                subtree_ids=subtree_ids,
                children_by_parent=children_by_parent,
            )
            group_id = str(getattr(read_model, "same_source_group_id", "") or "")
            grouped_nodes.setdefault(group_id, []).append(read_model)

        same_source_groups: list[SameSourceGroupReadModel] = []
        for group_id in sorted(grouped_nodes):
            nodes = sorted(
                grouped_nodes[group_id],
                key=lambda item: (item.display_name.lower(), str(item.lineage_node_id)),
            )
            same_source_groups.append(
                SameSourceGroupReadModel(
                    same_source_group_id=group_id,
                    source_kind=nodes[0].source_kind if nodes else "local",
                    group_label="Inherited" if nodes and nodes[0].source_kind == "inherited" else "Local",
                    is_group_mutable=all(node.is_mutable for node in nodes),
                    group_lock_reason=None if all(node.is_mutable for node in nodes) else "inherited_template",
                    nodes=nodes,
                )
            )

        project_rows = system_variant_crud._project_rows_for_subtree(
            self.db,
            cart_id=cart.id,
            subtree_ids=subtree_ids,
        )
        effective_target_lineage_node_id = system_variant_crud._default_effective_target(
            root_node=root_node,
            subtree_ids=subtree_ids,
            node_by_id=node_by_id,
            children_by_parent=children_by_parent,
            selected_project_rows=project_rows,
        )
        ancestor_context_lineage_node_ids: list[UUID] = []
        for row in project_rows:
            row_effective_target = system_variant_crud._normalize_uuid_value(
                getattr(row, "effective_cart_selection_target_lineage_node_id", None)
            )
            if row_effective_target != effective_target_lineage_node_id:
                continue
            stored_context = system_variant_crud._normalize_uuid_list(
                getattr(row, "ancestor_context_lineage_node_ids", None)
            )
            if stored_context:
                ancestor_context_lineage_node_ids = stored_context
                break
        if not ancestor_context_lineage_node_ids:
            ancestor_context_lineage_node_ids = system_variant_crud._ancestor_context_lineage_node_ids(
                root_lineage_node_id=root_node.id,
                target_lineage_node_id=effective_target_lineage_node_id,
                node_by_id=node_by_id,
            )

        warnings = ["legacy_wrapper_to_canonical_tree"]
        if view == "active":
            warnings.append("active_view_uses_current_lineage_state")
        return SubChildLineageReadModel(
            cart_id=cart.id,
            root_lineage_node_id=root_node.id,
            cart_revision=int(getattr(cart, "cart_revision", 0) or 0),
            snapshot_version_id=None,
            effective_cart_selection_target_lineage_node_id=effective_target_lineage_node_id,
            ancestor_context_lineage_node_ids=ancestor_context_lineage_node_ids,
            same_source_groups=same_source_groups,
            mutability_policy_version="phase04.01",
            transition_surface="legacy_wrapper",
            deprecated_params=["include_same_source_groups"],
            successor_endpoints=[
                "/api/subchildren/{subchild_id}",
                "/api/subchildren/{subchild_id}/subchildren",
            ],
            warnings=warnings,
        )


class LineageResolutionService:
    def __init__(self, db: Session) -> None:
        self.db = db

    def resolve_subchild_context(self, *, subchild_id: UUID) -> ResolvedSubchildContext:
        from app.crud import system_variant as system_variant_crud

        lineage_node = system_variant_crud.get_canonical_lineage_node(
            self.db,
            lineage_node_id=subchild_id,
        )
        if lineage_node is None:
            raise LineageContractError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="SUBCHILD_NOT_FOUND",
                message="Subchild not found.",
                details={"subchild_id": str(subchild_id)},
            )

        node_by_id, _ = system_variant_crud._build_tree_index(self.db)
        lineage_node = node_by_id.get(lineage_node.id, lineage_node)
        lineage_path = system_variant_crud._build_provenance_path(
            lineage_node=lineage_node,
            node_by_id=node_by_id,
        )
        if not lineage_path:
            raise LineageContractError(
                status_code=status.HTTP_409_CONFLICT,
                code="SUBCHILD_CONTEXT_INVALID",
                message="Subchild context could not be resolved.",
                details={"subchild_id": str(subchild_id)},
            )

        owning_root_node = node_by_id.get(lineage_path[0])
        owning_variant = getattr(owning_root_node, "legacy_system_variant", None) if owning_root_node is not None else None
        owning_system_id = getattr(owning_variant, "system_id", None)
        owning_system_variant_id = getattr(owning_variant, "id", None)
        if owning_root_node is None or owning_system_id is None or owning_system_variant_id is None:
            raise LineageContractError(
                status_code=status.HTTP_409_CONFLICT,
                code="SUBCHILD_CONTEXT_INVALID",
                message="Subchild context could not be resolved.",
                details={"subchild_id": str(subchild_id)},
            )

        immediate_parent_id = getattr(lineage_node, "parent_id", None)
        if immediate_parent_id is None:
            immediate_parent_type = "system"
            immediate_parent_id = owning_system_id
        else:
            immediate_parent_type = "subchild"

        return ResolvedSubchildContext(
            lineage_node_id=lineage_node.id,
            owning_system_id=owning_system_id,
            owning_system_variant_id=owning_system_variant_id,
            immediate_parent_type=immediate_parent_type,
            immediate_parent_id=immediate_parent_id,
        )

    def resolve_terminal_candidate_inputs(
        self,
        *,
        subchild_id: UUID,
    ) -> ResolvedTerminalCandidateInputs:
        from app.crud import system_variant as system_variant_crud

        context = self.resolve_subchild_context(subchild_id=subchild_id)
        try:
            candidate_inputs = system_variant_crud.load_effective_candidate_inputs(
                self.db,
                lineage_node_id=subchild_id,
            )
        except ValueError as exc:
            raise LineageContractError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="SUBCHILD_NOT_FOUND",
                message="Subchild not found.",
                details={"subchild_id": str(subchild_id)},
            ) from exc

        lineage_node = candidate_inputs["lineage_node"]
        lineage_path = [UUID(str(item)) for item in candidate_inputs["lineage_path"]]
        lineage_nodes = list(candidate_inputs["lineage_nodes"])
        merge_inputs = list(candidate_inputs["merge_inputs"])
        merge_input_by_id = {
            UUID(str(entry["lineage_node_id"])): entry
            for entry in merge_inputs
        }

        hydrated_chain: list[dict[str, Any]] = []
        for path_node in lineage_nodes:
            path_node_id = UUID(str(getattr(path_node, "id", "")))
            merge_entry = merge_input_by_id.get(path_node_id)
            variant = getattr(path_node, "legacy_system_variant", None)
            if merge_entry is None or variant is None:
                raise LineageContractError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="SUBCHILD_CONTEXT_INVALID",
                    message="Subchild context could not be resolved.",
                    details={"subchild_id": str(subchild_id)},
                )
            system_variant_crud.ensure_system_variant_canonical_fields(variant)
            hydrated_chain.append(
                {
                    "lineage_node_id": path_node_id,
                    "system_variant_id": UUID(str(getattr(variant, "id"))),
                    "parent_lineage_node_id": getattr(path_node, "parent_id", None),
                    "depth": max(len(hydrated_chain), 0),
                    "stored_depth": int(getattr(path_node, "depth", 0) or 0),
                    "source_kind": system_variant_crud._normalize_canonical_source_kind(
                        getattr(path_node, "source_kind", None),
                    ),
                    "archive_state": system_variant_crud._normalize_archive_state(
                        getattr(path_node, "archive_state", None),
                    ),
                    "display_name": system_variant_crud._node_display_name(path_node),
                    "lineage_revision": int(getattr(variant, "lineage_revision", 0) or 0),
                    "lineage_root_identity": str(
                        getattr(
                            variant,
                            "lineage_root_identity",
                            system_variant_crud._canonical_root_identity(UUID(str(getattr(variant, "id")))),
                        )
                    ),
                    **merge_entry,
                }
            )

        effective_payload = self._merge_effective_payload(
            chain=hydrated_chain,
            include=["formulas", "materials", "relations", "pricing_inputs"],
        )
        effective_payload_digest = self._compute_effective_payload_digest(effective_payload)
        catalog_snapshot_id = self._build_catalog_snapshot_id(chain=hydrated_chain)

        return ResolvedTerminalCandidateInputs(
            lineage_node_id=context.lineage_node_id,
            owning_system_id=context.owning_system_id,
            owning_system_variant_id=context.owning_system_variant_id,
            subchild_name=system_variant_crud._node_display_name(lineage_node),
            lineage_path=lineage_path,
            catalog_snapshot_id=catalog_snapshot_id,
            effective_payload=effective_payload,
            effective_payload_digest=effective_payload_digest,
        )

    def create_subchild(
        self,
        *,
        system_id: UUID | None,
        mother_subchild_id: UUID | None,
        payload: SubchildCreateRequest,
        actor=None,
        idempotency_key: str | None,
    ) -> SubchildDetailReadModel:
        from app.crud import system_variant as system_variant_crud

        del idempotency_key

        self._ensure_subchild_write_actor(actor)
        context = self._resolve_create_context(
            system_id=system_id,
            mother_subchild_id=mother_subchild_id,
        )
        target_depth = self._compute_target_depth(mother_depth=context.mother_depth)
        self._assert_depth_not_blocked(target_depth)
        self._assert_mother_can_accept_child(context=context)
        self._assert_inheritance_selection_visible(
            system_id=context.system_id,
            mother_subchild_id=context.mother_subchild_id,
            inheritance=payload.inheritance,
        )
        visible_definition_ids = system_variant_crud.list_visible_definition_ids(
            self.db,
            subchild_id=context.mother_subchild_id,
            system_id=context.system_id,
        )
        self._assert_no_inherited_key_conflict(
            subchild_id=None,
            visible_definition_ids=visible_definition_ids,
            inheritance=payload.inheritance.dict(),
            local_definitions=payload.local_definitions.dict(),
            system_id=context.system_id,
            mother_subchild_id=context.mother_subchild_id,
        )
        node = system_variant_crud.create_subchild_node(
            self.db,
            system_id=context.system_id,
            mother_subchild_id=context.mother_subchild_id,
            name=str(payload.name).strip(),
            is_sellable=payload.is_sellable,
            sort_index=payload.sort_index,
            inheritance=payload.inheritance.dict(),
            local_definitions=payload.local_definitions.dict(),
        )
        return self.get_subchild_detail(subchild_id=node.id, actor=actor)

    def update_subchild(
        self,
        *,
        subchild_id: UUID,
        payload: SubchildUpdateRequest,
        actor=None,
    ) -> SubchildDetailReadModel:
        from app.crud import system_variant as system_variant_crud

        self._ensure_subchild_write_actor(actor)
        context = self._resolve_existing_subchild(subchild_id=subchild_id)
        self._assert_expected_depth_matches(context=context, expected_depth=payload.expected_depth)

        prospective_inheritance = (
            payload.inheritance.dict()
            if payload.inheritance is not None
            else context.inheritance
        )
        prospective_local_definitions = (
            payload.local_definitions.dict()
            if payload.local_definitions is not None
            else context.local_definitions
        )

        if payload.inheritance is not None:
            self._assert_inheritance_selection_visible(
                system_id=context.system_id,
                mother_subchild_id=context.mother_subchild_id,
                inheritance=payload.inheritance,
            )
        self._assert_no_inherited_key_conflict(
            subchild_id=subchild_id,
            visible_definition_ids=context.visible_definition_ids,
            inheritance=prospective_inheritance,
            local_definitions=prospective_local_definitions,
            system_id=getattr(context, "system_id", None),
            mother_subchild_id=getattr(context, "mother_subchild_id", None),
        )
        self._assert_sellable_transition_allowed(
            context=context,
            new_is_sellable=payload.is_sellable,
        )
        system_variant_crud.patch_subchild_node(
            self.db,
            subchild_id=subchild_id,
            name=payload.name,
            is_sellable=payload.is_sellable,
            sort_index=payload.sort_index,
            inheritance=(payload.inheritance.dict() if payload.inheritance is not None else None),
            local_definitions=(
                payload.local_definitions.dict()
                if payload.local_definitions is not None
                else None
            ),
        )
        return self.get_subchild_detail(subchild_id=subchild_id, actor=actor)

    def get_subchild_detail(
        self,
        *,
        subchild_id: UUID,
        actor=None,
    ) -> SubchildDetailReadModel:
        del actor

        context = self._resolve_existing_subchild(subchild_id=subchild_id)
        inherited_surface = self._build_accordion_surface(
            bucket_items=context.inherited_by_bucket,
            editable=False,
        )
        local_surface = self._build_accordion_surface(
            bucket_items=context.local_definitions,
            editable=True,
        )
        return SubchildDetailReadModel(
            subchild_id=context.node.id,
            system_id=context.system_id,
            mother_subchild_id=context.mother_subchild_id,
            name=context.name,
            depth=context.depth,
            is_sellable=context.is_sellable,
            depth_policy=self._build_depth_policy(context.depth),
            inheritance_summary=self._build_inheritance_summary(context),
            accordion_surface={
                "inherited": inherited_surface,
                "local": local_surface,
            },
            effective_surface=self._build_effective_surface(context),
        )

    def resolve_subchild_read_context(self, *, subchild_id: UUID, actor=None):
        del actor
        return self._resolve_existing_subchild(subchild_id=subchild_id)

    def _resolve_create_context(
        self,
        *,
        system_id: UUID | None,
        mother_subchild_id: UUID | None,
    ) -> _CreateSubchildContext:
        from app.crud import system_variant as system_variant_crud

        if system_id is None and mother_subchild_id is None:
            raise LineageContractError(
                status_code=status.HTTP_400_BAD_REQUEST,
                code="BAD_REQUEST",
                message="Create context is missing.",
                details={},
            )
        if system_id is not None and mother_subchild_id is not None:
            raise LineageContractError(
                status_code=status.HTTP_400_BAD_REQUEST,
                code="BAD_REQUEST",
                message="Create context is ambiguous.",
                details={},
            )
        if mother_subchild_id is not None:
            mother_node = system_variant_crud.get_subchild_node(
                self.db,
                subchild_id=mother_subchild_id,
            )
            if mother_node is None:
                raise LineageContractError(
                    status_code=status.HTTP_404_NOT_FOUND,
                    code="SUBCHILD_NOT_FOUND",
                    message="Subchild not found.",
                    details={"subchild_id": str(mother_subchild_id)},
                )
            mother_variant = getattr(mother_node, "legacy_system_variant", None)
            owning_system_id = getattr(mother_variant, "system_id", None)
            if owning_system_id is None:
                raise LineageContractError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="SUBCHILD_CONTEXT_INVALID",
                    message="Subchild context could not be resolved.",
                    details={"subchild_id": str(mother_subchild_id)},
                )
            mother_contract = system_variant_crud.read_subchild_contract(mother_variant)
            return _CreateSubchildContext(
                system_id=owning_system_id,
                mother_subchild_id=mother_subchild_id,
                mother_depth=int(getattr(mother_node, "depth", 0) or 0),
                mother_is_sellable=bool(mother_contract.get("is_sellable", False)),
            )

        system = system_variant_crud.get_system_root(self.db, system_id=system_id)
        if system is None:
            raise LineageContractError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="SYSTEM_NOT_FOUND",
                message="System not found.",
                details={"system_id": str(system_id)},
            )
        return _CreateSubchildContext(
            system_id=system.id,
            mother_subchild_id=None,
            mother_depth=None,
            mother_is_sellable=False,
        )

    def _resolve_existing_subchild(self, *, subchild_id: UUID) -> _SubchildDomainContext:
        from app.crud import system_variant as system_variant_crud

        node = system_variant_crud.get_subchild_node(self.db, subchild_id=subchild_id)
        if node is None:
            raise LineageContractError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="SUBCHILD_NOT_FOUND",
                message="Subchild not found.",
                details={"subchild_id": str(subchild_id)},
            )
        try:
            surface = system_variant_crud.build_subchild_definition_surface(
                self.db,
                subchild_id=subchild_id,
            )
            visible_definition_ids = system_variant_crud.list_visible_definition_ids(
                self.db,
                subchild_id=surface["mother_subchild_id"],
                system_id=surface["system_id"],
            )
        except system_variant_crud.SubchildDefinitionConflictError as exc:
            raise LineageContractError(
                status_code=status.HTTP_409_CONFLICT,
                code=exc.code,
                message=exc.message,
                details=exc.details,
            ) from exc
        except ValueError as exc:
            raise LineageContractError(
                status_code=status.HTTP_409_CONFLICT,
                code="SUBCHILD_CONTEXT_INVALID",
                message="Subchild context could not be resolved.",
                details={"subchild_id": str(subchild_id)},
            ) from exc

        return _SubchildDomainContext(
            node=node,
            system_id=UUID(str(surface["system_id"])),
            mother_subchild_id=surface["mother_subchild_id"],
            name=str(surface["name"]),
            depth=int(surface["depth"]),
            is_sellable=bool(surface["is_sellable"]),
            child_count=int(surface["child_count"]),
            inheritance=dict(surface["inheritance"]),
            local_definitions={
                bucket: list(surface["local_definitions"].get(bucket, []) or [])
                for bucket in SUBCHILD_INHERITANCE_BUCKETS
            },
            visible_definition_ids={
                bucket: list(visible_definition_ids.get(bucket, []) or [])
                for bucket in SUBCHILD_INHERITANCE_BUCKETS
            },
            inherited_by_bucket={
                bucket: list(surface["inherited_by_bucket"].get(bucket, []) or [])
                for bucket in SUBCHILD_INHERITANCE_BUCKETS
            },
            effective_by_bucket={
                bucket: list(surface["effective_by_bucket"].get(bucket, []) or [])
                for bucket in SUBCHILD_INHERITANCE_BUCKETS
            },
        )

    def _compute_target_depth(self, *, mother_depth: int | None) -> int:
        if mother_depth is None:
            return 0
        return max(int(mother_depth), 0) + 1

    def _ensure_subchild_write_actor(self, actor) -> None:
        if getattr(actor, "role", None) in {"dealer", "admin"}:
            return
        raise LineageContractError(
            status_code=status.HTTP_403_FORBIDDEN,
            code="FORBIDDEN",
            message="Subchild write access denied.",
            details={},
        )

    def _assert_depth_not_blocked(self, target_depth: int) -> None:
        if target_depth < LINEAGE_DEPTH_HARD_LIMIT:
            return
        raise LineageContractError(
            status_code=status.HTTP_409_CONFLICT,
            code="DEPTH_LIMIT_BLOCKED",
            message="Depth hard limit exceeded.",
            details={
                "target_depth": target_depth,
                "hard_limit": LINEAGE_DEPTH_HARD_LIMIT,
            },
        )

    def _assert_mother_can_accept_child(self, *, context: _CreateSubchildContext) -> None:
        if not context.mother_is_sellable:
            return
        raise LineageContractError(
            status_code=status.HTTP_409_CONFLICT,
            code="SELLABLE_CANNOT_BE_MOTHER",
            message="Sellable subchild cannot become a mother.",
            details={
                "mother_subchild_id": (
                    str(context.mother_subchild_id) if context.mother_subchild_id is not None else None
                ),
            },
        )

    def _assert_expected_depth_matches(
        self,
        *,
        context: _SubchildDomainContext,
        expected_depth: int | None,
    ) -> None:
        if expected_depth is None or int(expected_depth) == context.depth:
            return
        raise LineageContractError(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            code="BAD_REQUEST",
            message="expected_depth does not match current subchild depth.",
            details={
                "subchild_id": str(context.node.id),
                "expected_depth": int(expected_depth),
                "current_depth": context.depth,
            },
        )

    def _assert_inheritance_selection_visible(
        self,
        *,
        system_id: UUID,
        mother_subchild_id: UUID | None,
        inheritance,
    ) -> None:
        from app.crud import system_variant as system_variant_crud

        try:
            visible_definition_ids = system_variant_crud.list_visible_definition_ids(
                self.db,
                subchild_id=mother_subchild_id,
                system_id=system_id,
            )
        except ValueError as exc:
            error_code = "SUBCHILD_NOT_FOUND" if mother_subchild_id is not None else "SYSTEM_NOT_FOUND"
            error_key = "subchild_id" if mother_subchild_id is not None else "system_id"
            error_value = mother_subchild_id if mother_subchild_id is not None else system_id
            raise LineageContractError(
                status_code=status.HTTP_404_NOT_FOUND,
                code=error_code,
                message="Subchild not found." if mother_subchild_id is not None else "System not found.",
                details={error_key: str(error_value)},
            ) from exc

        for bucket in SUBCHILD_INHERITANCE_BUCKETS:
            if getattr(inheritance, bucket) != "selected":
                continue
            allowed_ids = set(visible_definition_ids.get(bucket, []) or [])
            for definition_id in list((inheritance.selected_ids or {}).get(bucket, []) or []):
                normalized_definition_id = self._coerce_uuid(definition_id)
                if normalized_definition_id not in allowed_ids:
                    raise LineageContractError(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        code="INVALID_REFERENCE_ID",
                        message="Selected definition does not belong to the visible source scope.",
                        details={
                            "bucket": bucket,
                            "definition_id": str(normalized_definition_id),
                        },
                    )

    def _assert_no_inherited_key_conflict(
        self,
        *,
        subchild_id: UUID | None,
        visible_definition_ids: dict[str, list[UUID]],
        inheritance: dict[str, Any],
        local_definitions: dict[str, list[dict[str, Any]]],
        system_id: UUID,
        mother_subchild_id: UUID | None,
    ) -> None:
        inherited_definition_ids = self._resolve_inherited_definition_ids(
            inheritance=inheritance,
            visible_definition_ids=visible_definition_ids,
        )
        for bucket in SUBCHILD_INHERITANCE_BUCKETS:
            inherited_ids = set(inherited_definition_ids.get(bucket, []) or [])
            for item in list(local_definitions.get(bucket, []) or []):
                definition_id = self._coerce_uuid(item.get("definition_id"))
                if definition_id is None or definition_id not in inherited_ids:
                    continue
                raise LineageContractError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="INHERITED_KEY_CONFLICT",
                    message="Inherited definitions cannot be redefined locally.",
                    details={
                        "subchild_id": str(subchild_id) if subchild_id is not None else None,
                        "bucket": bucket,
                        "definition_id": str(definition_id),
                    },
                )
        local_calc_keys = self._extract_local_calc_keys_with_validation(
            subchild_id=subchild_id,
            local_definitions=local_definitions,
        )
        inherited_calc_keys = self._resolve_inherited_calc_keys(
            inheritance=inheritance,
            inherited_definition_ids=inherited_definition_ids,
            system_id=system_id,
            mother_subchild_id=mother_subchild_id,
        )
        for bucket, inherited_keys in inherited_calc_keys.items():
            conflicts = sorted(local_calc_keys.get(bucket, set()) & inherited_keys)
            if not conflicts:
                continue
            raise LineageContractError(
                status_code=status.HTTP_409_CONFLICT,
                code="INHERITED_KEY_CONFLICT",
                message="Inherited calc keys cannot be redefined locally.",
                details={
                    "subchild_id": str(subchild_id) if subchild_id is not None else None,
                    "bucket": bucket,
                    "key": conflicts[0],
                },
            )

    def _calc_item_key(self, *, bucket: str, item: dict[str, Any]) -> str:
        key_field = _CALC_KEY_FIELD_BY_BUCKET.get(bucket)
        if key_field is None:
            return ""
        return str(item.get(key_field) or "").strip()

    def _extract_local_calc_keys_with_validation(
        self,
        *,
        subchild_id: UUID | None,
        local_definitions: dict[str, list[dict[str, Any]]],
    ) -> dict[str, set[str]]:
        calc_keys_by_bucket: dict[str, set[str]] = {
            bucket: set()
            for bucket in _CALC_KEY_FIELD_BY_BUCKET
        }
        for bucket in _CALC_KEY_FIELD_BY_BUCKET:
            seen: set[str] = set()
            for item in list(local_definitions.get(bucket, []) or []):
                key = self._calc_item_key(bucket=bucket, item=item)
                if not key:
                    continue
                if key in seen:
                    raise LineageContractError(
                        status_code=status.HTTP_409_CONFLICT,
                        code="DUPLICATE_LOCAL_KEY",
                        message="Local calc definitions contain duplicate keys.",
                        details={
                            "subchild_id": str(subchild_id) if subchild_id is not None else None,
                            "bucket": bucket,
                            "key": key,
                        },
                    )
                seen.add(key)
            calc_keys_by_bucket[bucket] = seen
        return calc_keys_by_bucket

    def _resolve_inherited_calc_keys(
        self,
        *,
        inheritance: dict[str, Any],
        inherited_definition_ids: dict[str, list[UUID]],
        system_id: UUID,
        mother_subchild_id: UUID | None,
    ) -> dict[str, set[str]]:
        del inheritance
        if mother_subchild_id is None:
            return {bucket: set() for bucket in _CALC_KEY_FIELD_BY_BUCKET}

        from app.crud import system_variant as system_variant_crud

        try:
            source_surface = system_variant_crud.build_subchild_definition_surface(
                self.db,
                subchild_id=mother_subchild_id,
            )
        except system_variant_crud.SubchildDefinitionConflictError as exc:
            raise LineageContractError(
                status_code=status.HTTP_409_CONFLICT,
                code=exc.code,
                message=exc.message,
                details=exc.details,
            ) from exc
        except ValueError as exc:
            raise LineageContractError(
                status_code=status.HTTP_409_CONFLICT,
                code="SUBCHILD_CONTEXT_INVALID",
                message="Subchild context could not be resolved.",
                details={"subchild_id": str(mother_subchild_id)},
            ) from exc

        source_system_id = self._coerce_uuid(source_surface.get("system_id"))
        if source_system_id != system_id:
            raise LineageContractError(
                status_code=status.HTTP_409_CONFLICT,
                code="SUBCHILD_CONTEXT_INVALID",
                message="Subchild context could not be resolved.",
                details={"subchild_id": str(mother_subchild_id)},
            )

        definition_key_map: dict[str, dict[UUID, str]] = {
            bucket: {}
            for bucket in _CALC_KEY_FIELD_BY_BUCKET
        }
        for bucket in _CALC_KEY_FIELD_BY_BUCKET:
            bucket_map: dict[UUID, str] = {}
            for item in list(source_surface.get("effective_by_bucket", {}).get(bucket, []) or []):
                definition_id = self._coerce_uuid(item.get("definition_id"))
                key = self._calc_item_key(bucket=bucket, item=item)
                if definition_id is None or not key:
                    continue
                bucket_map[definition_id] = key
            definition_key_map[bucket] = bucket_map

        inherited_keys: dict[str, set[str]] = {
            bucket: set()
            for bucket in _CALC_KEY_FIELD_BY_BUCKET
        }
        for bucket in _CALC_KEY_FIELD_BY_BUCKET:
            keys = {
                definition_key_map[bucket][definition_id]
                for definition_id in list(inherited_definition_ids.get(bucket, []) or [])
                if definition_id in definition_key_map[bucket]
            }
            inherited_keys[bucket] = keys
        return inherited_keys

    def _assert_sellable_transition_allowed(
        self,
        *,
        context: _SubchildDomainContext,
        new_is_sellable: bool | None,
    ) -> None:
        if new_is_sellable is not True:
            return
        if context.child_count == 0:
            return
        raise LineageContractError(
            status_code=status.HTTP_409_CONFLICT,
            code="SELLABLE_ONLY_TERMINAL",
            message="Only terminal subchildren can be sellable.",
            details={"child_count": context.child_count},
        )

    def _resolve_inherited_definition_ids(
        self,
        *,
        inheritance: dict[str, Any],
        visible_definition_ids: dict[str, list[UUID]],
    ) -> dict[str, list[UUID]]:
        selected_ids = inheritance.get("selected_ids", {})
        resolved: dict[str, list[UUID]] = {}
        for bucket in SUBCHILD_INHERITANCE_BUCKETS:
            mode = str(inheritance.get(bucket, "none") or "none").strip().lower()
            if mode == "all":
                resolved[bucket] = list(visible_definition_ids.get(bucket, []) or [])
                continue
            if mode == "selected":
                resolved[bucket] = [
                    definition_id
                    for definition_id in (
                        self._coerce_uuid(raw_definition_id)
                        for raw_definition_id in list(selected_ids.get(bucket, []) or [])
                    )
                    if definition_id is not None
                ]
                continue
            resolved[bucket] = []
        return resolved

    def _build_depth_policy(self, depth: int) -> dict[str, Any]:
        normalized_depth = max(int(depth), 0)
        return {
            "soft_limit": LINEAGE_DEPTH_SOFT_WARNING,
            "hard_limit": LINEAGE_DEPTH_HARD_LIMIT,
            "warning": normalized_depth >= LINEAGE_DEPTH_SOFT_WARNING,
            "blocked": normalized_depth >= LINEAGE_DEPTH_HARD_LIMIT,
        }

    def _build_inheritance_summary(self, context: _SubchildDomainContext) -> dict[str, Any]:
        summary: dict[str, Any] = {}
        inherited_source = "mother" if context.mother_subchild_id is not None else "system"
        for bucket in SUBCHILD_INHERITANCE_BUCKETS:
            inherited_ids = [
                str(definition_id)
                for definition_id in (
                    self._coerce_uuid(item.get("definition_id"))
                    for item in list(context.inherited_by_bucket.get(bucket, []) or [])
                )
                if definition_id is not None
            ]
            summary[bucket] = {
                "source": inherited_source if inherited_ids else "local",
                "mode": str(context.inheritance.get(bucket, "none") or "none"),
                "definition_ids": inherited_ids,
            }
        return summary

    def _build_accordion_surface(
        self,
        *,
        bucket_items: dict[str, list[dict[str, Any]]],
        editable: bool,
    ) -> dict[str, Any]:
        surface: dict[str, Any] = {}
        for bucket in SUBCHILD_INHERITANCE_BUCKETS:
            surface[bucket] = [
                AccordionItemReadModel(
                    definition_id=self._coerce_uuid(item.get("definition_id")),
                    label=item.get("label"),
                    expression=item.get("expression"),
                    editable=editable,
                ).dict()
                for item in list(bucket_items.get(bucket, []) or [])
                if self._coerce_uuid(item.get("definition_id")) is not None
            ]
        return surface

    def _build_effective_surface(self, context: _SubchildDomainContext) -> dict[str, Any]:
        output_key_by_bucket = {
            "profile_items": "profile_item_ids",
            "glass_items": "glass_item_ids",
            "other_material_items": "other_material_item_ids",
            "remote_items": "remote_item_ids",
            "calc_rules": "calc_rule_ids",
            "calc_variables": "calc_variable_ids",
            "derived_variables": "derived_variable_ids",
        }
        return {
            output_key_by_bucket[bucket]: [
                str(definition_id)
                for definition_id in (
                    self._coerce_uuid(item.get("definition_id"))
                    for item in list(context.effective_by_bucket.get(bucket, []) or [])
                )
                if definition_id is not None
            ]
            for bucket in SUBCHILD_INHERITANCE_BUCKETS
        }

    def _coerce_uuid(self, value: object) -> UUID | None:
        if value in (None, ""):
            return None
        if isinstance(value, UUID):
            return value
        try:
            return UUID(str(value))
        except (TypeError, ValueError, AttributeError):
            return None

    def get_lineage_tree(self, *, system_variant_id: UUID, actor=None):
        from app.crud import system_variant as system_variant_crud

        try:
            payload = system_variant_crud.build_lineage_tree_read_model(
                self.db,
                system_variant_id=system_variant_id,
            )
        except ValueError as exc:
            raise LineageContractError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="LINEAGE_NODE_NOT_FOUND",
                message="Canonical lineage tree does not exist.",
                details={"system_variant_id": str(system_variant_id)},
            ) from exc
        return LineageTreeReadModel.parse_obj(payload)

    def create_lineage_node(
        self,
        *,
        payload: CanonicalNodeCreateRequest,
        idempotency_key: str | None,
        actor=None,
    ):
        from app.crud import system_variant as system_variant_crud

        del idempotency_key

        self._ensure_canonical_write_actor(actor)
        self._validate_source_kind(payload.source_kind)

        variant = system_variant_crud.get_canonical_variant(
            self.db,
            system_variant_id=payload.system_variant_id,
        )
        if variant is None:
            raise LineageContractError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="LINEAGE_NODE_NOT_FOUND",
                message="Canonical lineage node does not exist.",
                details={"system_variant_id": str(payload.system_variant_id)},
            )
        lineage_node = getattr(variant, "lineage_node", None) or ensure_root_lineage_node(
            self.db,
            variant.id,
        )

        parent_node = None
        if payload.parent_lineage_node_id is not None:
            parent_node = system_variant_crud.get_canonical_lineage_node(
                self.db,
                lineage_node_id=payload.parent_lineage_node_id,
            )
            if parent_node is None:
                raise LineageContractError(
                    status_code=status.HTTP_404_NOT_FOUND,
                    code="LINEAGE_NODE_NOT_FOUND",
                    message="Canonical parent lineage node does not exist.",
                    details={"lineage_node_id": str(payload.parent_lineage_node_id)},
                )
            parent_variant = getattr(parent_node, "legacy_system_variant", None)
            if (
                parent_variant is not None
                and getattr(parent_variant, "system_id", None) != getattr(variant, "system_id", None)
            ):
                raise LineageContractError(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    code="BAD_REQUEST",
                    message="Canonical parent must belong to the same system.",
                    details={
                        "reason_code": "CROSS_SYSTEM_PARENT",
                        "system_variant_id": str(payload.system_variant_id),
                        "parent_lineage_node_id": str(payload.parent_lineage_node_id),
                    },
                )

        revision_anchor = parent_node or lineage_node
        actual_revision = max(
            int(getattr(revision_anchor, "revision", 0) or 0),
            int(getattr(getattr(revision_anchor, "legacy_system_variant", None), "lineage_revision", 0) or 0),
            1,
        )
        self._assert_revision_is_current(
            expected_revision=payload.expected_parent_revision,
            actual_revision=actual_revision,
            lineage_node_id=getattr(revision_anchor, "id", None),
        )
        self._ensure_parentage_is_valid(
            lineage_node=lineage_node,
            requested_parent=parent_node,
        )
        resulting_depth, max_resulting_depth = self._calculate_subtree_depth_outcome(
            lineage_node=lineage_node,
            requested_parent=parent_node,
        )
        warnings = self._enforce_depth_policy(
            resulting_depth=resulting_depth,
            max_resulting_depth=max_resulting_depth,
            elevation_reason=payload.elevation_reason,
        )
        result = system_variant_crud.insert_lineage_node(
            self.db,
            payload={
                "system_variant_id": payload.system_variant_id,
                "parent_lineage_node_id": payload.parent_lineage_node_id,
                "display_name": payload.display_name,
                "source_kind": payload.source_kind,
                "local_overrides": payload.local_overrides.dict(),
                "depth": resulting_depth,
                "warnings": warnings,
            },
        )
        return CanonicalNodeWriteResultModel.parse_obj(result)

    def update_lineage_node(
        self,
        *,
        lineage_node_id: UUID,
        payload: CanonicalNodeUpdateRequest,
        actor=None,
    ):
        from app.crud import system_variant as system_variant_crud

        self._ensure_canonical_write_actor(actor)
        lineage_node = system_variant_crud.get_canonical_lineage_node(
            self.db,
            lineage_node_id=lineage_node_id,
        )
        if lineage_node is None:
            raise LineageContractError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="LINEAGE_NODE_NOT_FOUND",
                message="Canonical lineage node does not exist.",
                details={"lineage_node_id": str(lineage_node_id)},
            )
        actual_revision = max(
            int(getattr(lineage_node, "revision", 0) or 0),
            int(getattr(getattr(lineage_node, "legacy_system_variant", None), "lineage_revision", 0) or 0),
            1,
        )
        self._assert_revision_is_current(
            expected_revision=payload.lineage_revision,
            actual_revision=actual_revision,
            lineage_node_id=lineage_node_id,
        )
        result = system_variant_crud.patch_lineage_node(
            self.db,
            lineage_node_id=lineage_node_id,
            payload={
                "display_name": payload.display_name,
                "local_overrides_patch": payload.local_overrides_patch,
                "archive_state": payload.archive_state,
                "warnings": [],
            },
        )
        return CanonicalNodeWriteResultModel.parse_obj(result)

    def resolve_effective_leaf(
        self,
        *,
        lineage_node_id: UUID,
        payload: LeafEffectiveReadRequest,
        actor=None,
    ):
        del actor

        chain = self._load_canonical_leaf_context(
            lineage_node_id=lineage_node_id,
            system_variant_id=payload.system_variant_id,
        )
        current_revision = int(chain[-1]["lineage_revision"])
        self._assert_effective_read_revision_is_current(
            expected_revision=payload.expected_lineage_revision,
            actual_revision=current_revision,
            lineage_node_id=lineage_node_id,
        )
        if payload.strict_depth_guard:
            self._assert_chain_depth_guard(chain)
        include = self._normalize_include_fields(payload.include)
        effective_payload = self._merge_effective_payload(
            chain=chain,
            include=include,
        )
        digest = self._compute_effective_payload_digest(effective_payload)
        return self._build_effective_read_model(
            chain=chain,
            effective_payload=effective_payload,
            digest=digest,
        )

    def read_leaf_provenance(
        self,
        *,
        lineage_node_id: UUID,
        payload: LeafProvenanceReadRequest,
        actor=None,
    ):
        del actor

        chain = self._load_canonical_leaf_context(
            lineage_node_id=lineage_node_id,
            system_variant_id=payload.system_variant_id,
        )
        current_revision = int(chain[-1]["lineage_revision"])
        self._assert_revision_is_current(
            expected_revision=payload.expected_lineage_revision,
            actual_revision=current_revision,
            lineage_node_id=lineage_node_id,
        )
        self._assert_chain_depth_guard(chain)
        layers = self._build_provenance_layers(
            chain=chain,
            include_archived_layers=payload.include_archived_layers,
        )
        effective_payload = self._merge_effective_payload(
            chain=chain,
            include=["formulas", "materials", "relations", "pricing_inputs"],
        )
        digest = self._compute_effective_payload_digest(effective_payload)
        return self._build_provenance_read_model(
            chain=chain,
            layers=layers,
            effective_payload=effective_payload,
            digest=digest,
        )

    def _ensure_canonical_write_actor(self, actor) -> None:
        if getattr(actor, "role", None) not in {"dealer", "admin"}:
            raise LineageContractError(
                status_code=status.HTTP_403_FORBIDDEN,
                code="FORBIDDEN_SCOPE",
                message="Canonical write access denied.",
                details={},
            )

    def _assert_revision_is_current(
        self,
        *,
        expected_revision: int,
        actual_revision: int,
        lineage_node_id: UUID | None,
    ) -> None:
        if expected_revision == actual_revision:
            return
        log_lineage_contract_event(
            "lineage_revision_conflict",
            {
                "expected_lineage_revision": expected_revision,
                "actual_lineage_revision": actual_revision,
                "lineage_node_id": str(lineage_node_id) if lineage_node_id is not None else None,
            },
        )
        raise LineageContractError(
            status_code=status.HTTP_409_CONFLICT,
            code="LINEAGE_REVISION_CONFLICT",
            message="Lineage revision mismatch.",
            details={
                "expected_lineage_revision": expected_revision,
                "actual_lineage_revision": actual_revision,
                "lineage_node_id": str(lineage_node_id) if lineage_node_id is not None else None,
            },
        )

    def _assert_effective_read_revision_is_current(
        self,
        *,
        expected_revision: int,
        actual_revision: int,
        lineage_node_id: UUID,
    ) -> None:
        if expected_revision == actual_revision:
            return
        log_lineage_contract_event(
            "effective_resolution_stale",
            {
                "expected_lineage_revision": expected_revision,
                "actual_lineage_revision": actual_revision,
                "lineage_node_id": str(lineage_node_id),
            },
        )
        raise LineageContractError(
            status_code=status.HTTP_412_PRECONDITION_FAILED,
            code="EFFECTIVE_RESOLUTION_STALE",
            message="Effective resolution is stale.",
            details={
                "expected_lineage_revision": expected_revision,
                "actual_lineage_revision": actual_revision,
                "lineage_node_id": str(lineage_node_id),
            },
        )

    def _validate_source_kind(self, source_kind: str) -> None:
        if source_kind in {"inherited", "local"}:
            return
        raise LineageContractError(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            code="ENUM_SOURCE_KIND_UNSUPPORTED",
            message="Unsupported source_kind value.",
            details={"allowed_values": ["inherited", "local"]},
        )

    def _ensure_parentage_is_valid(
        self,
        *,
        lineage_node: SystemLineageNode,
        requested_parent: SystemLineageNode | None,
    ) -> None:
        from app.crud import system_variant as system_variant_crud

        current_parent_id = getattr(lineage_node, "parent_id", None)
        requested_parent_id = getattr(requested_parent, "id", None)
        if current_parent_id is not None:
            if current_parent_id == requested_parent_id:
                raise LineageContractError(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    code="BAD_REQUEST",
                    message="Canonical lineage node already exists.",
                    details={
                        "reason_code": "LINEAGE_NODE_ALREADY_EXISTS",
                        "lineage_node_id": str(getattr(lineage_node, "id", "")),
                    },
                )
            raise LineageContractError(
                status_code=status.HTTP_400_BAD_REQUEST,
                code="BAD_REQUEST",
                message="Canonical parentage is immutable once set.",
                details={
                    "reason_code": "LINEAGE_REPARENT_FORBIDDEN",
                    "lineage_node_id": str(getattr(lineage_node, "id", "")),
                    "existing_parent_lineage_node_id": str(current_parent_id),
                    "requested_parent_lineage_node_id": (
                        str(requested_parent_id) if requested_parent_id is not None else None
                    ),
                },
            )
        if requested_parent_id is None:
            return
        node_by_id, children_by_parent = system_variant_crud._build_tree_index(self.db)
        subtree_ids = system_variant_crud._collect_subtree_ids(
            root_lineage_node_id=lineage_node.id,
            children_by_parent=children_by_parent,
        )
        if requested_parent_id == lineage_node.id or requested_parent_id in subtree_ids:
            raise LineageContractError(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                code="BAD_REQUEST",
                message="Canonical tree cannot contain cycles.",
                details={
                    "reason_code": "LINEAGE_CYCLE_DETECTED",
                    "lineage_node_id": str(lineage_node.id),
                    "requested_parent_lineage_node_id": str(requested_parent_id),
                },
            )

    def _calculate_subtree_depth_outcome(
        self,
        *,
        lineage_node: SystemLineageNode,
        requested_parent: SystemLineageNode | None,
    ) -> tuple[int, int]:
        from app.crud import system_variant as system_variant_crud

        node_by_id, children_by_parent = system_variant_crud._build_tree_index(self.db)
        subtree_ids = system_variant_crud._collect_subtree_ids(
            root_lineage_node_id=lineage_node.id,
            children_by_parent=children_by_parent,
        )
        current_node = node_by_id.get(lineage_node.id, lineage_node)
        current_depth = int(getattr(current_node, "depth", 0) or 0)
        max_offset = max(
            [
                int(getattr(node_by_id[node_id], "depth", current_depth) or current_depth) - current_depth
                for node_id in subtree_ids
                if node_id in node_by_id
            ],
            default=0,
        )
        resulting_depth = (
            int(getattr(requested_parent, "depth", 0) or 0) + 1
            if requested_parent is not None
            else 0
        )
        return resulting_depth, resulting_depth + max_offset

    def _enforce_depth_policy(
        self,
        *,
        resulting_depth: int,
        max_resulting_depth: int,
        elevation_reason: str | None,
    ) -> list[str]:
        warnings: list[str] = []
        if max_resulting_depth > LINEAGE_DEPTH_HARD_LIMIT:
            raise LineageContractError(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                code="LINEAGE_DEPTH_HARD_LIMIT_EXCEEDED",
                message="Lineage depth exceeds the hard limit.",
                details={
                    "depth": max_resulting_depth,
                    "hard_limit": LINEAGE_DEPTH_HARD_LIMIT,
                },
            )
        if max_resulting_depth >= LINEAGE_DEPTH_SOFT_WARNING + 1:
            if not elevation_reason:
                raise LineageContractError(
                    status_code=status.HTTP_409_CONFLICT,
                    code="LINEAGE_DEPTH_SOFT_LIMIT_REQUIRES_ELEVATION",
                    message="Depth 8..9 writes require an explicit elevation reason.",
                    details={
                        "depth": max_resulting_depth,
                        "soft_limit": LINEAGE_DEPTH_SOFT_WARNING + 1,
                    },
                )
            warnings.append("depth_soft_limit_elevated")
        elif resulting_depth >= LINEAGE_DEPTH_SOFT_WARNING:
            warnings.append("depth_soft_warning")
        return warnings

    def _load_canonical_leaf_context(
        self,
        *,
        lineage_node_id: UUID,
        system_variant_id: UUID,
    ) -> list[dict[str, Any]]:
        from app.crud import system_variant as system_variant_crud

        try:
            chain = system_variant_crud.load_lineage_chain(
                self.db,
                lineage_node_id=lineage_node_id,
                system_variant_id=system_variant_id,
            )
            merge_inputs = system_variant_crud.load_effective_merge_inputs(
                self.db,
                lineage_node_ids=[UUID(str(entry["lineage_node_id"])) for entry in chain],
            )
        except ValueError as exc:
            reason = str(exc)
            if reason == "LINEAGE_TARGET_NOT_LEAF":
                raise LineageContractError(
                    status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                    code="BAD_REQUEST",
                    message="Canonical read target must be a leaf lineage node.",
                    details={
                        "lineage_node_id": str(lineage_node_id),
                        "system_variant_id": str(system_variant_id),
                    },
                ) from exc
            raise LineageContractError(
                status_code=status.HTTP_404_NOT_FOUND,
                code="LINEAGE_NODE_NOT_FOUND",
                message="Canonical lineage node does not exist.",
                details={
                    "lineage_node_id": str(lineage_node_id),
                    "system_variant_id": str(system_variant_id),
                },
            ) from exc

        merge_input_by_id = {
            UUID(str(entry["lineage_node_id"])): entry
            for entry in merge_inputs
        }
        hydrated_chain: list[dict[str, Any]] = []
        for entry in chain:
            entry_id = UUID(str(entry["lineage_node_id"]))
            merge_entry = merge_input_by_id.get(entry_id)
            if merge_entry is None:
                raise LineageContractError(
                    status_code=status.HTTP_404_NOT_FOUND,
                    code="LINEAGE_NODE_NOT_FOUND",
                    message="Canonical lineage node does not exist.",
                    details={
                        "lineage_node_id": str(lineage_node_id),
                        "system_variant_id": str(system_variant_id),
                    },
                )
            hydrated_chain.append({**entry, **merge_entry})
        return hydrated_chain

    def _assert_chain_depth_guard(self, chain: list[dict[str, Any]]) -> None:
        max_depth = max(
            [int(entry.get("depth", 0) or 0) for entry in chain],
            default=0,
        )
        if max_depth <= LINEAGE_DEPTH_HARD_LIMIT:
            return
        raise LineageContractError(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            code="LINEAGE_DEPTH_HARD_LIMIT_EXCEEDED",
            message="Lineage depth exceeds the hard limit.",
            details={
                "depth": max_depth,
                "hard_limit": LINEAGE_DEPTH_HARD_LIMIT,
            },
        )

    def _normalize_include_fields(self, include: Iterable[str]) -> list[str]:
        normalized: list[str] = []
        seen: set[str] = set()
        for item in include:
            normalized_item = str(item or "").strip()
            if not normalized_item or normalized_item in seen:
                continue
            seen.add(normalized_item)
            normalized.append(normalized_item)
        return normalized

    def _merge_effective_payload(
        self,
        *,
        chain: list[dict[str, Any]],
        include: list[str],
    ) -> dict[str, Any]:
        effective_lists = {
            "formulas": {},
            "materials": {},
            "relations": {},
        }
        effective_pricing_inputs: dict[str, Any] = {}
        for entry in chain:
            layer_payload = self._build_layer_payload(entry)
            for category in ("formulas", "materials", "relations"):
                self._merge_named_items(
                    effective_lists[category],
                    layer_payload[category],
                    category=category,
                )
            effective_pricing_inputs.update(copy.deepcopy(layer_payload["pricing_inputs"]))

        effective: dict[str, Any] = {}
        for category in include:
            if category == "pricing_inputs":
                effective["pricing_inputs"] = {
                    key: effective_pricing_inputs[key]
                    for key in sorted(effective_pricing_inputs)
                }
            elif category in effective_lists:
                effective[category] = self._sorted_named_items(
                    effective_lists[category],
                    category=category,
                )
        return effective

    def _build_layer_payload(self, entry: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "formulas": {},
            "materials": {},
            "relations": {},
            "pricing_inputs": {},
        }
        local_overrides = entry.get("local_overrides", {}) or {}
        for category in ("formulas", "materials", "relations"):
            self._merge_named_items(
                payload[category],
                local_overrides.get(category, []),
                category=category,
            )
        if isinstance(entry.get("pricing_inputs"), dict):
            payload["pricing_inputs"].update(copy.deepcopy(entry["pricing_inputs"]))
        for patch in entry.get("local_overrides_patch", []) or []:
            self._apply_override_patch(payload, patch)
        return payload

    def _apply_override_patch(self, payload: dict[str, Any], patch: Any) -> None:
        if not isinstance(patch, dict):
            return

        for category in ("formulas", "materials", "relations"):
            direct_items = patch.get(category)
            if isinstance(direct_items, list):
                self._merge_named_items(
                    payload[category],
                    direct_items,
                    category=category,
                )
        direct_pricing_inputs = patch.get("pricing_inputs")
        if isinstance(direct_pricing_inputs, dict):
            payload["pricing_inputs"].update(copy.deepcopy(direct_pricing_inputs))

        raw_path = patch.get("path", patch.get("field"))
        if raw_path in (None, ""):
            return
        op = str(patch.get("op", "replace") or "replace").strip().lower()
        normalized_path = [
            segment
            for segment in str(raw_path).replace(".", "/").strip("/").split("/")
            if segment
        ]
        if not normalized_path:
            return

        category = normalized_path[0]
        item_key = normalized_path[1] if len(normalized_path) > 1 else None
        value = patch.get("value", patch.get("items"))
        if category in {"formulas", "materials", "relations"}:
            if op == "remove":
                if item_key is None:
                    payload[category].clear()
                else:
                    payload[category].pop(item_key, None)
                return
            if item_key is None:
                if op == "replace":
                    payload[category].clear()
                if isinstance(value, list):
                    self._merge_named_items(
                        payload[category],
                        value,
                        category=category,
                    )
                return
            if isinstance(value, dict):
                payload[category][item_key] = copy.deepcopy(value)
            return

        if category != "pricing_inputs":
            return
        if op == "remove":
            if item_key is None:
                payload["pricing_inputs"].clear()
            else:
                payload["pricing_inputs"].pop(item_key, None)
            return
        if item_key is None:
            if op == "replace":
                payload["pricing_inputs"].clear()
            if isinstance(value, dict):
                payload["pricing_inputs"].update(copy.deepcopy(value))
            return
        payload["pricing_inputs"][item_key] = copy.deepcopy(value)

    def _merge_named_items(
        self,
        target: dict[str, dict[str, Any]],
        items: Any,
        *,
        category: str,
    ) -> None:
        if isinstance(items, dict):
            iterator = items.values()
        elif isinstance(items, list):
            iterator = items
        else:
            return
        for item in iterator:
            if not isinstance(item, dict):
                continue
            target[self._canonical_item_key(category=category, item=item)] = copy.deepcopy(item)

    def _sorted_named_items(
        self,
        items: dict[str, dict[str, Any]],
        *,
        category: str,
    ) -> list[dict[str, Any]]:
        del category
        return [
            items[item_key]
            for item_key in sorted(items)
        ]

    def _canonical_item_key(self, *, category: str, item: dict[str, Any]) -> str:
        candidate_fields = {
            "formulas": ("formula_id", "id", "code", "name"),
            "materials": ("material_id", "id", "code", "name"),
            "relations": ("target", "relation_id", "id", "code", "name"),
        }.get(category, ("id", "code", "name"))
        for field in candidate_fields:
            value = item.get(field)
            if value not in (None, ""):
                return str(value)
        return json.dumps(item, sort_keys=True, separators=(",", ":"))

    def _compute_effective_payload_digest(self, payload: dict[str, Any]) -> str:
        serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return f"sha256:{hashlib.sha256(serialized.encode('utf-8')).hexdigest()}"

    def _build_catalog_snapshot_id(self, *, chain: list[dict[str, Any]]) -> str:
        revision_vector = [
            {
                "lineage_node_id": str(entry["lineage_node_id"]),
                "system_variant_id": str(entry["system_variant_id"]),
                "lineage_revision": int(entry["lineage_revision"]),
            }
            for entry in chain
        ]
        serialized = json.dumps(revision_vector, sort_keys=True, separators=(",", ":"))
        digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()[:24]
        return f"catalog-snapshot:{digest}"

    def _build_effective_read_model(
        self,
        *,
        chain: list[dict[str, Any]],
        effective_payload: dict[str, Any],
        digest: str,
    ) -> LeafEffectiveReadModel:
        leaf_entry = chain[-1]
        lineage_path = [
            UUID(str(entry["lineage_node_id"]))
            for entry in chain
        ]
        return LeafEffectiveReadModel(
            system_variant_id=UUID(str(leaf_entry["system_variant_id"])),
            lineage_root_identity=str(leaf_entry["lineage_root_identity"]),
            lineage_revision=int(leaf_entry["lineage_revision"]),
            resolved_leaf=LeafIdentityRead(
                lineage_node_id=UUID(str(leaf_entry["lineage_node_id"])),
                depth=int(leaf_entry["depth"]),
                lineage_path=lineage_path,
            ),
            effective=effective_payload,
            effective_payload_digest=digest,
        )

    def _build_provenance_layers(
        self,
        *,
        chain: list[dict[str, Any]],
        include_archived_layers: bool,
    ) -> list[ProvenanceLayer]:
        layers: list[ProvenanceLayer] = []
        last_index = len(chain) - 1
        for index, entry in enumerate(chain):
            if (
                str(entry.get("archive_state", "active")) == "archived"
                and not include_archived_layers
                and index != last_index
            ):
                continue
            layer_payload = self._build_layer_payload(entry)
            layers.append(
                ProvenanceLayer(
                    lineage_node_id=UUID(str(entry["lineage_node_id"])),
                    depth=int(entry["depth"]),
                    source_kind=str(entry["source_kind"]),
                    contributions=self._build_layer_contributions(
                        layer_payload=layer_payload,
                        chain_index=index,
                        source_kind=str(entry["source_kind"]),
                    ),
                )
            )
        return layers

    def _build_layer_contributions(
        self,
        *,
        layer_payload: dict[str, Any],
        chain_index: int,
        source_kind: str,
    ) -> list[ProvenanceContribution]:
        origin = "base" if chain_index == 0 else ("override" if source_kind == "local" else "inherited")
        contributions: list[ProvenanceContribution] = []
        for category in ("formulas", "materials", "relations"):
            for item_key in sorted(layer_payload[category]):
                contributions.append(
                    ProvenanceContribution(
                        field=f"{category}.{item_key}",
                        origin=origin,
                    )
                )
        for pricing_key in sorted(layer_payload["pricing_inputs"]):
            contributions.append(
                ProvenanceContribution(
                    field=f"pricing_inputs.{pricing_key}",
                    origin=origin,
                )
            )
        return contributions

    def _build_field_origin_index(
        self,
        *,
        layers: list[ProvenanceLayer],
    ) -> dict[str, dict[str, Any]]:
        field_origin_index: dict[str, dict[str, Any]] = {}
        for layer in layers:
            for contribution in layer.contributions:
                field_origin_index[contribution.field] = {
                    "lineage_node_id": str(layer.lineage_node_id),
                    "origin": contribution.origin,
                }
        return field_origin_index

    def _build_provenance_read_model(
        self,
        *,
        chain: list[dict[str, Any]],
        layers: list[ProvenanceLayer],
        effective_payload: dict[str, Any],
        digest: str,
    ) -> LeafProvenanceReadModel:
        leaf_entry = chain[-1]
        field_origin_index = self._build_field_origin_index(layers=layers)
        return LeafProvenanceReadModel(
            system_variant_id=UUID(str(leaf_entry["system_variant_id"])),
            lineage_revision=int(leaf_entry["lineage_revision"]),
            leaf_lineage_node_id=UUID(str(leaf_entry["lineage_node_id"])),
            layers=layers,
            effective_summary={
                "effective_payload_digest": digest,
                "changed_fields_count": len(field_origin_index),
                "effective_payload": effective_payload,
            },
            field_origin_index=field_origin_index,
        )

    def _ensure_project_access(self, *, cart_id: UUID, actor, require_draft: bool = False) -> Cart:
        from app.crud.cart import get_project

        cart = get_project(self.db, cart_id)
        if cart is None:
            raise_contract_error(
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="PROJECT_NOT_FOUND",
                message="Cart not found.",
                details={"cart_id": str(cart_id)},
                retryable=False,
            )
        if getattr(actor, "role", None) not in {"dealer", "admin"}:
            raise_contract_error(
                status_code=status.HTTP_403_FORBIDDEN,
                error_code="ROLE_ACCESS_DENIED",
                message="Cart access denied.",
                details={"cart_id": str(cart_id)},
                retryable=False,
            )
        if getattr(cart, "created_by", None) != getattr(actor, "id", None):
            raise_contract_error(
                status_code=status.HTTP_403_FORBIDDEN,
                error_code="ROLE_ACCESS_DENIED",
                message="Cart access denied.",
                details={"cart_id": str(cart_id)},
                retryable=False,
            )
        if require_draft and not bool(getattr(cart, "is_teklif", True)):
            raise_contract_error(
                status_code=status.HTTP_409_CONFLICT,
                error_code="ORDER_SNAPSHOT_FROZEN",
                message="Order snapshot is frozen for mutation.",
                details={"cart_id": str(cart_id)},
                retryable=False,
            )
        return cart
