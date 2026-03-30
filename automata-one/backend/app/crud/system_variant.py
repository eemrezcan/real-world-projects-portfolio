from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from uuid import uuid4, UUID
from typing import Any, Dict, Optional, Tuple, List, Iterable

from fastapi import status
from sqlalchemy.orm import Session, selectinload
from sqlalchemy import or_, asc

from app.models.cart import CartSystem
from app.models.system import System, SystemLineageNode, SystemVariant
from app.services.lineage_resolution import (
    assign_system_variant_parent,
    ensure_root_lineage_node,
    raise_contract_error,
    sync_system_variant_lineage,
)
from app.schemas.system import (
    SubChildNodeReadModel,
    SubChildWriteResultModel,
    SUBCHILD_INHERITANCE_BUCKETS,
    SystemVariantCreate,
    SystemVariantUpdate,
    SystemVariantOut,  # kullanılmıyor ama bırakmak sorun değil
)


# ————— SystemVariant CRUD —————

_CANONICAL_LOCAL_OVERRIDES_KEY = "canonical_local_overrides"
_CANONICAL_LOCAL_OVERRIDES_PATCHES_KEY = "canonical_local_overrides_patches"
_CANONICAL_PRICING_INPUTS_KEYS = (
    "canonical_pricing_inputs",
    "pricing_inputs",
)
_SUBCHILD_CONTRACT_KEY = "subchild_contract"
_SUBCHILD_IS_SELLABLE_KEY = "is_sellable"
_SUBCHILD_INHERITANCE_KEY = "inheritance"
_SUBCHILD_LOCAL_DEFINITIONS_KEY = "local_definitions"
_CALC_BUCKET_KEY_FIELDS = {
    "calc_variables": "key",
    "calc_rules": "key",
    "derived_variables": "id",
}


class SubchildDefinitionConflictError(ValueError):
    def __init__(self, *, code: str, message: str, details: dict[str, Any]):
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details


def _canonical_root_identity(variant_id: UUID) -> str:
    return f"sv-root-{variant_id}"


def ensure_system_variant_canonical_fields(variant: SystemVariant) -> SystemVariant:
    if not getattr(variant, "lineage_root_identity", None):
        variant.lineage_root_identity = _canonical_root_identity(getattr(variant, "id"))
    current_revision = int(getattr(variant, "lineage_revision", 0) or 0)
    variant.lineage_revision = max(current_revision, 1)
    return variant


def load_canonical_lineage_tree(
    db: Session,
    *,
    system_variant_id: UUID,
) -> Dict[str, object]:
    variant = get_system_variant(db, system_variant_id)
    if variant is None:
        raise ValueError("SystemVariant not found")
    ensure_system_variant_canonical_fields(variant)
    root_node = getattr(variant, "lineage_node", None)
    if root_node is None:
        raise ValueError("SystemVariant lineage root not found")
    node_by_id, children_by_parent = _build_tree_index(db)
    subtree_ids = _collect_subtree_ids(
        root_lineage_node_id=root_node.id,
        children_by_parent=children_by_parent,
    )
    nodes = [
        node_by_id[node_id]
        for node_id in sorted(
            subtree_ids,
            key=lambda item: (
                int(getattr(node_by_id[item], "depth", 0) or 0),
                str(item),
            ),
        )
        if node_id in node_by_id
    ]
    return {
        "system_variant": variant,
        "root_node": root_node,
        "nodes": nodes,
    }


def list_invalid_depth_rows(db: Session) -> List[Dict[str, object]]:
    rows = (
        db.query(SystemLineageNode)
        .filter(SystemLineageNode.depth > 9)
        .order_by(SystemLineageNode.depth.desc(), SystemLineageNode.id.asc())
        .all()
    )
    return [
        {
            "lineage_node_id": row.id,
            "legacy_system_variant_id": row.legacy_system_variant_id,
            "depth": int(getattr(row, "depth", 0) or 0),
            "archive_state": getattr(row, "archive_state", None),
        }
        for row in rows
    ]


def get_canonical_variant(db: Session, *, system_variant_id: UUID) -> SystemVariant | None:
    return (
        db.query(SystemVariant)
        .options(selectinload(SystemVariant.lineage_node))
        .filter(SystemVariant.id == system_variant_id)
        .first()
    )


def get_canonical_lineage_node(db: Session, *, lineage_node_id: UUID) -> SystemLineageNode | None:
    return (
        db.query(SystemLineageNode)
        .options(selectinload(SystemLineageNode.legacy_system_variant))
        .filter(SystemLineageNode.id == lineage_node_id)
        .first()
    )


def get_system_root(db: Session, *, system_id: UUID) -> System | None:
    return (
        db.query(System)
        .options(selectinload(System.variants).selectinload(SystemVariant.lineage_node))
        .filter(System.id == system_id)
        .first()
    )


def get_subchild_node(db: Session, *, subchild_id: UUID) -> SystemLineageNode | None:
    return (
        db.query(SystemLineageNode)
        .options(
            selectinload(SystemLineageNode.legacy_system_variant).selectinload(SystemVariant.system)
        )
        .filter(SystemLineageNode.id == subchild_id)
        .first()
    )


def _normalize_canonical_source_kind(value: object) -> str:
    normalized = str(value or "inherited").strip().lower()
    return "local" if normalized == "local" else "inherited"


def _normalize_archive_state(value: object) -> str:
    normalized = str(value or "active").strip().lower()
    return "archived" if normalized == "archived" else "active"


def _is_visible_subchild_node(node: SystemLineageNode | None) -> bool:
    if node is None:
        return False
    if _normalize_archive_state(getattr(node, "archive_state", None)) == "archived":
        return False
    variant = getattr(node, "legacy_system_variant", None)
    if variant is None:
        return False
    return not bool(getattr(variant, "is_deleted", False))


def _canonical_overrides_payload(value: object) -> Dict[str, list[Dict[str, Any]]]:
    if not isinstance(value, dict):
        return {
            "formulas": [],
            "materials": [],
            "relations": [],
        }
    payload: Dict[str, list[Dict[str, Any]]] = {}
    for key in ("formulas", "materials", "relations"):
        raw_items = value.get(key, [])
        payload[key] = list(raw_items) if isinstance(raw_items, list) else []
    return payload


def read_canonical_local_overrides(variant: SystemVariant | None) -> Dict[str, list[Dict[str, Any]]]:
    calc_config = _normalize_calc_config(getattr(variant, "calc_config", None))
    return _canonical_overrides_payload(calc_config.get(_CANONICAL_LOCAL_OVERRIDES_KEY))


def read_canonical_override_patches(variant: SystemVariant | None) -> List[Dict[str, Any]]:
    calc_config = _normalize_calc_config(getattr(variant, "calc_config", None))
    raw_patches = calc_config.get(_CANONICAL_LOCAL_OVERRIDES_PATCHES_KEY, [])
    if not isinstance(raw_patches, list):
        return []
    return [
        dict(patch)
        for patch in raw_patches
        if isinstance(patch, dict)
    ]


def read_canonical_pricing_inputs(variant: SystemVariant | None) -> Dict[str, Any]:
    calc_config = _normalize_calc_config(getattr(variant, "calc_config", None))
    for key in _CANONICAL_PRICING_INPUTS_KEYS:
        raw_value = calc_config.get(key)
        if isinstance(raw_value, dict):
            return dict(raw_value)
    return {}


def _append_canonical_override_patch(
    variant: SystemVariant,
    *,
    local_overrides: Dict[str, list[Dict[str, Any]]] | None = None,
    local_overrides_patch: List[Dict[str, Any]] | None = None,
) -> SystemVariant:
    calc_config = _normalize_calc_config(getattr(variant, "calc_config", None))
    if local_overrides is not None:
        calc_config[_CANONICAL_LOCAL_OVERRIDES_KEY] = _canonical_overrides_payload(local_overrides)
    if local_overrides_patch is not None:
        existing_patch_history = calc_config.get(_CANONICAL_LOCAL_OVERRIDES_PATCHES_KEY, [])
        if not isinstance(existing_patch_history, list):
            existing_patch_history = []
        calc_config[_CANONICAL_LOCAL_OVERRIDES_PATCHES_KEY] = [
            *existing_patch_history,
            *list(local_overrides_patch),
        ]
    variant.calc_config = calc_config
    return variant


def load_lineage_chain(
    db: Session,
    *,
    lineage_node_id: UUID,
    system_variant_id: UUID,
) -> List[Dict[str, object]]:
    leaf_node = get_canonical_lineage_node(db, lineage_node_id=lineage_node_id)
    if leaf_node is None:
        raise ValueError("LINEAGE_NODE_NOT_FOUND")
    leaf_variant = getattr(leaf_node, "legacy_system_variant", None)
    if leaf_variant is None or getattr(leaf_variant, "id", None) != system_variant_id:
        raise ValueError("LINEAGE_NODE_NOT_FOUND")
    ensure_system_variant_canonical_fields(leaf_variant)

    node_by_id, children_by_parent = _build_tree_index(db)
    leaf_node = node_by_id.get(leaf_node.id, leaf_node)
    if not _is_leaf_node(
        lineage_node_id=leaf_node.id,
        children_by_parent=children_by_parent,
    ):
        raise ValueError("LINEAGE_TARGET_NOT_LEAF")

    lineage_path = _build_provenance_path(
        lineage_node=leaf_node,
        node_by_id=node_by_id,
    )
    if not lineage_path or lineage_path[-1] != leaf_node.id:
        raise ValueError("LINEAGE_NODE_NOT_FOUND")

    root_node = node_by_id.get(lineage_path[0], leaf_node)
    base_depth = int(getattr(root_node, "depth", 0) or 0)
    lineage_revision = max(
        [
            int(getattr(leaf_variant, "lineage_revision", 0) or 0),
            *[
                int(getattr(node_by_id[path_node_id], "revision", 0) or 0)
                for path_node_id in lineage_path
                if path_node_id in node_by_id
            ],
        ],
        default=1,
    )
    chain: List[Dict[str, object]] = []
    for path_node_id in lineage_path:
        node = node_by_id.get(path_node_id)
        if node is None:
            raise ValueError("LINEAGE_NODE_NOT_FOUND")
        variant = getattr(node, "legacy_system_variant", None)
        if variant is None:
            raise ValueError("LINEAGE_NODE_NOT_FOUND")
        ensure_system_variant_canonical_fields(variant)
        chain.append(
            {
                "lineage_node_id": node.id,
                "system_variant_id": variant.id,
                "parent_lineage_node_id": getattr(node, "parent_id", None),
                "depth": max(int(getattr(node, "depth", 0) or 0) - base_depth, 0),
                "stored_depth": int(getattr(node, "depth", 0) or 0),
                "source_kind": _normalize_canonical_source_kind(getattr(node, "source_kind", None)),
                "archive_state": _normalize_archive_state(getattr(node, "archive_state", None)),
                "display_name": _node_display_name(node),
                "lineage_revision": lineage_revision,
                "lineage_root_identity": getattr(
                    leaf_variant,
                    "lineage_root_identity",
                    _canonical_root_identity(leaf_variant.id),
                ),
            }
        )
    return chain


def load_effective_merge_inputs(
    db: Session,
    *,
    lineage_node_ids: List[UUID],
) -> List[Dict[str, object]]:
    if not lineage_node_ids:
        return []
    nodes = (
        db.query(SystemLineageNode)
        .options(selectinload(SystemLineageNode.legacy_system_variant))
        .filter(SystemLineageNode.id.in_(lineage_node_ids))
        .all()
    )
    node_by_id = {node.id: node for node in nodes}
    out: List[Dict[str, object]] = []
    for lineage_node_id in lineage_node_ids:
        node = node_by_id.get(lineage_node_id)
        if node is None:
            raise ValueError("LINEAGE_NODE_NOT_FOUND")
        variant = getattr(node, "legacy_system_variant", None)
        if variant is None:
            raise ValueError("LINEAGE_NODE_NOT_FOUND")
        ensure_system_variant_canonical_fields(variant)
        out.append(
            {
                "lineage_node_id": node.id,
                "system_variant_id": variant.id,
                "source_kind": _normalize_canonical_source_kind(getattr(node, "source_kind", None)),
                "archive_state": _normalize_archive_state(getattr(node, "archive_state", None)),
                "local_overrides": read_canonical_local_overrides(variant),
                "local_overrides_patch": read_canonical_override_patches(variant),
                "pricing_inputs": read_canonical_pricing_inputs(variant),
            }
        )
    return out


def load_effective_candidate_inputs(
    db: Session,
    *,
    lineage_node_id: UUID,
) -> Dict[str, object]:
    lineage_node = get_canonical_lineage_node(db, lineage_node_id=lineage_node_id)
    if lineage_node is None:
        raise ValueError("LINEAGE_NODE_NOT_FOUND")

    node_by_id, _ = _build_tree_index(db)
    lineage_node = node_by_id.get(lineage_node.id, lineage_node)
    lineage_path = _build_provenance_path(
        lineage_node=lineage_node,
        node_by_id=node_by_id,
    )
    if not lineage_path or lineage_path[-1] != lineage_node.id:
        raise ValueError("LINEAGE_NODE_NOT_FOUND")

    lineage_nodes = [node_by_id.get(node_id) for node_id in lineage_path]
    if any(node is None for node in lineage_nodes):
        raise ValueError("LINEAGE_NODE_NOT_FOUND")

    merge_inputs = load_effective_merge_inputs(
        db,
        lineage_node_ids=list(lineage_path),
    )
    return {
        "lineage_node": lineage_node,
        "lineage_path": list(lineage_path),
        "lineage_nodes": list(lineage_nodes),
        "merge_inputs": merge_inputs,
    }


def _canonical_tree_root_node_id(
    *,
    lineage_node: SystemLineageNode,
    node_by_id: dict[UUID, SystemLineageNode],
) -> UUID:
    cursor = node_by_id.get(lineage_node.id, lineage_node)
    visited: set[UUID] = set()
    while cursor is not None:
        cursor_id = getattr(cursor, "id", None)
        if cursor_id is None or cursor_id in visited:
            break
        visited.add(cursor_id)
        parent_id = getattr(cursor, "parent_id", None)
        if parent_id is None:
            return cursor_id
        cursor = node_by_id.get(parent_id)
    return lineage_node.id


def _canonical_recalculate_subtree_depths(
    db: Session,
    *,
    lineage_node: SystemLineageNode,
) -> None:
    _, children_by_parent = _build_tree_index(db)
    queue: list[SystemLineageNode] = [lineage_node]
    visited: set[UUID] = set()
    while queue:
        current = queue.pop(0)
        current_id = getattr(current, "id", None)
        if current_id is None or current_id in visited:
            continue
        visited.add(current_id)
        current_depth = int(getattr(current, "depth", 0) or 0)
        for child in children_by_parent.get(current_id, []):
            child.depth = current_depth + 1
            db.add(child)
            queue.append(child)
    db.flush()


def _canonical_refresh_subtree_paths(
    db: Session,
    *,
    lineage_node: SystemLineageNode,
) -> None:
    node_by_id, children_by_parent = _build_tree_index(db)
    subtree_ids = _collect_subtree_ids(
        root_lineage_node_id=lineage_node.id,
        children_by_parent=children_by_parent,
    )
    ordered_ids = sorted(
        subtree_ids,
        key=lambda item: (
            int(getattr(node_by_id[item], "depth", 0) or 0),
            str(item),
        ),
    )
    for node_id in ordered_ids:
        node = node_by_id[node_id]
        node.provenance_path = _build_provenance_path(
            lineage_node=node,
            node_by_id=node_by_id,
        )
        db.add(node)
    db.flush()


def _bump_canonical_component_revision(
    db: Session,
    *,
    lineage_node: SystemLineageNode,
) -> int:
    node_by_id, children_by_parent = _build_tree_index(db)
    root_node_id = _canonical_tree_root_node_id(
        lineage_node=lineage_node,
        node_by_id=node_by_id,
    )
    component_ids = _collect_subtree_ids(
        root_lineage_node_id=root_node_id,
        children_by_parent=children_by_parent,
    )
    current_revision = max(
        [
            int(getattr(node_by_id[node_id], "revision", 0) or 0)
            for node_id in component_ids
            if node_id in node_by_id
        ]
        + [
            int(getattr(getattr(node_by_id[node_id], "legacy_system_variant", None), "lineage_revision", 0) or 0)
            for node_id in component_ids
            if node_id in node_by_id
        ],
        default=0,
    )
    new_revision = max(current_revision, 0) + 1
    for node_id in component_ids:
        node = node_by_id.get(node_id)
        if node is None:
            continue
        node.revision = new_revision
        db.add(node)
        variant = getattr(node, "legacy_system_variant", None)
        if variant is not None:
            ensure_system_variant_canonical_fields(variant)
            variant.lineage_revision = new_revision
            db.add(variant)
    db.flush()
    return new_revision


def build_lineage_tree_read_model(
    db: Session,
    *,
    system_variant_id: UUID,
) -> Dict[str, object]:
    variant = get_canonical_variant(db, system_variant_id=system_variant_id)
    if variant is None:
        raise ValueError("SYSTEM_VARIANT_NOT_FOUND")
    ensure_system_variant_canonical_fields(variant)
    root_node = getattr(variant, "lineage_node", None) or ensure_root_lineage_node(db, variant.id)
    node_by_id, children_by_parent = _build_tree_index(db)
    root_node = node_by_id.get(root_node.id, root_node)
    subtree_ids = _collect_subtree_ids(
        root_lineage_node_id=root_node.id,
        children_by_parent=children_by_parent,
    )
    base_depth = int(getattr(root_node, "depth", 0) or 0)
    ordered_ids = sorted(
        subtree_ids,
        key=lambda item: (
            int(getattr(node_by_id[item], "depth", 0) or 0),
            str(item),
        ),
    )
    nodes = []
    for node_id in ordered_ids:
        node = node_by_id[node_id]
        parent_id = getattr(node, "parent_id", None)
        nodes.append(
            {
                "lineage_node_id": node.id,
                "parent_lineage_node_id": None if node.id == root_node.id else parent_id,
                "depth": max(int(getattr(node, "depth", 0) or 0) - base_depth, 0),
                "source_kind": _normalize_canonical_source_kind(getattr(node, "source_kind", None)),
                "archive_state": _normalize_archive_state(getattr(node, "archive_state", None)),
            }
        )
    return {
        "system_variant_id": variant.id,
        "lineage_root_identity": getattr(variant, "lineage_root_identity", _canonical_root_identity(variant.id)),
        "lineage_revision": max(
            int(getattr(variant, "lineage_revision", 0) or 0),
            int(getattr(root_node, "revision", 0) or 0),
            1,
        ),
        "nodes": nodes,
    }


def insert_lineage_node(
    db: Session,
    *,
    payload: Dict[str, object],
) -> Dict[str, object]:
    system_variant_id = payload["system_variant_id"]
    variant = get_canonical_variant(db, system_variant_id=system_variant_id)
    if variant is None:
        raise ValueError("SYSTEM_VARIANT_NOT_FOUND")
    ensure_system_variant_canonical_fields(variant)
    lineage_node = getattr(variant, "lineage_node", None) or ensure_root_lineage_node(db, variant.id)
    parent_lineage_node_id = payload.get("parent_lineage_node_id")
    parent_node = (
        get_canonical_lineage_node(db, lineage_node_id=parent_lineage_node_id)
        if parent_lineage_node_id is not None
        else None
    )
    parent_variant = getattr(parent_node, "legacy_system_variant", None) if parent_node is not None else None

    lineage_node.parent_id = getattr(parent_node, "id", None)
    lineage_node.depth = int(payload.get("depth", 0) or 0)
    lineage_node.display_name = str(payload.get("display_name", "") or "").strip() or None
    lineage_node.source_kind = _normalize_canonical_source_kind(payload.get("source_kind"))
    lineage_node.archive_state = "active"
    variant.parent_system_variant_id = getattr(parent_variant, "id", None)
    _append_canonical_override_patch(
        variant,
        local_overrides=payload.get("local_overrides"),
        local_overrides_patch=[],
    )
    db.add(variant)
    db.add(lineage_node)
    db.flush()
    _canonical_recalculate_subtree_depths(db, lineage_node=lineage_node)
    _canonical_refresh_subtree_paths(db, lineage_node=lineage_node)
    lineage_revision = _bump_canonical_component_revision(db, lineage_node=lineage_node)
    db.commit()
    db.refresh(variant)
    db.refresh(lineage_node)
    return {
        "lineage_node_id": lineage_node.id,
        "system_variant_id": variant.id,
        "lineage_revision": lineage_revision,
        "depth": int(getattr(lineage_node, "depth", 0) or 0),
        "warnings": list(payload.get("warnings", [])),
    }


def patch_lineage_node(
    db: Session,
    *,
    lineage_node_id: UUID,
    payload: Dict[str, object],
) -> Dict[str, object]:
    lineage_node = get_canonical_lineage_node(db, lineage_node_id=lineage_node_id)
    if lineage_node is None:
        raise ValueError("LINEAGE_NODE_NOT_FOUND")
    variant = getattr(lineage_node, "legacy_system_variant", None)
    if variant is None:
        raise ValueError("SYSTEM_VARIANT_NOT_FOUND")
    ensure_system_variant_canonical_fields(variant)
    if payload.get("display_name") is not None:
        lineage_node.display_name = str(payload.get("display_name") or "").strip() or None
    if payload.get("archive_state") is not None:
        lineage_node.archive_state = _normalize_archive_state(payload.get("archive_state"))
    if payload.get("local_overrides_patch") is not None:
        _append_canonical_override_patch(
            variant,
            local_overrides_patch=list(payload.get("local_overrides_patch") or []),
        )
    db.add(variant)
    db.add(lineage_node)
    db.flush()
    lineage_revision = _bump_canonical_component_revision(db, lineage_node=lineage_node)
    db.commit()
    db.refresh(variant)
    db.refresh(lineage_node)
    return {
        "lineage_node_id": lineage_node.id,
        "system_variant_id": variant.id,
        "lineage_revision": lineage_revision,
        "depth": int(getattr(lineage_node, "depth", 0) or 0),
        "warnings": list(payload.get("warnings", [])),
    }


def _coerce_positive_sort_index(value: object) -> int | None:
    if value is None:
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return max(parsed, 1)


def _list_subchild_siblings(
    db: Session,
    *,
    system_id: UUID,
    parent_system_variant_id: UUID | None,
    exclude_variant_id: UUID | None = None,
) -> list[SystemVariant]:
    query = db.query(SystemVariant).filter(
        SystemVariant.system_id == system_id,
        SystemVariant.is_deleted == False,  # noqa: E712
    )
    if parent_system_variant_id is None:
        query = query.filter(SystemVariant.parent_system_variant_id.is_(None))
    else:
        query = query.filter(SystemVariant.parent_system_variant_id == parent_system_variant_id)
    if exclude_variant_id is not None:
        query = query.filter(SystemVariant.id != exclude_variant_id)
    return (
        query.order_by(
            asc(SystemVariant.sort_index),
            asc(SystemVariant.created_at),
            asc(SystemVariant.id),
        ).all()
    )


def _first_missing_positive_sort_index(siblings: Iterable[SystemVariant]) -> int:
    used: set[int] = set()
    for sibling in siblings:
        sort_index = _coerce_positive_sort_index(getattr(sibling, "sort_index", None))
        if sort_index is not None:
            used.add(sort_index)
    candidate = 1
    while candidate in used:
        candidate += 1
    return candidate


def _reindex_subchild_siblings(
    db: Session,
    *,
    siblings: list[SystemVariant],
    target_variant: SystemVariant,
    target_sort_index: int,
) -> None:
    ordered = sorted(
        siblings,
        key=lambda item: (
            int(getattr(item, "sort_index", 0) or 0),
            str(getattr(item, "name", "") or "").lower(),
            str(getattr(item, "id", "")),
        ),
    )
    insertion_at = min(max(int(target_sort_index), 1), len(ordered) + 1) - 1
    ordered.insert(insertion_at, target_variant)
    for index, variant in enumerate(ordered, start=1):
        variant.sort_index = index
        db.add(variant)


def create_subchild_node(
    db: Session,
    *,
    system_id: UUID,
    mother_subchild_id: UUID | None,
    name: str,
    is_sellable: bool,
    inheritance: dict[str, Any],
    local_definitions: dict[str, list[dict[str, Any]]],
    sort_index: int | None = None,
) -> SystemLineageNode:
    system = get_system_root(db, system_id=system_id)
    if system is None:
        raise ValueError("SYSTEM_NOT_FOUND")

    mother_node = get_subchild_node(db, subchild_id=mother_subchild_id) if mother_subchild_id is not None else None
    mother_variant = getattr(mother_node, "legacy_system_variant", None) if mother_node is not None else None
    normalized_name = str(name or "").strip()
    parent_system_variant_id = getattr(mother_variant, "id", None)
    variant = SystemVariant(
        id=uuid4(),
        system_id=system.id,
        name=normalized_name,
        parent_system_variant_id=parent_system_variant_id,
    )
    siblings = _list_subchild_siblings(
        db,
        system_id=system.id,
        parent_system_variant_id=parent_system_variant_id,
    )
    target_sort_index = _coerce_positive_sort_index(sort_index)
    if target_sort_index is None:
        target_sort_index = _first_missing_positive_sort_index(siblings)
    _reindex_subchild_siblings(
        db,
        siblings=siblings,
        target_variant=variant,
        target_sort_index=target_sort_index,
    )
    ensure_system_variant_canonical_fields(variant)
    write_subchild_contract(
        variant,
        is_sellable=is_sellable,
        inheritance=inheritance,
        local_definitions=local_definitions,
    )
    db.add(variant)
    db.flush()

    lineage_node = assign_system_variant_parent(
        db,
        variant=variant,
        parent_system_variant_id=parent_system_variant_id,
    )
    _sync_lineage_persistence_fields(
        db,
        lineage_node=lineage_node,
        display_name=normalized_name,
        source_kind="local",
        resolution_state="active",
    )
    db.add(variant)
    db.add(lineage_node)
    _bump_canonical_component_revision(db, lineage_node=lineage_node)
    db.commit()
    db.refresh(variant)
    db.refresh(lineage_node)
    return lineage_node


def patch_subchild_node(
    db: Session,
    *,
    subchild_id: UUID,
    name: str | None = None,
    is_sellable: bool | None = None,
    inheritance: dict[str, Any] | None = None,
    local_definitions: dict[str, list[dict[str, Any]]] | None = None,
    sort_index: int | None = None,
) -> SystemLineageNode:
    lineage_node = get_subchild_node(db, subchild_id=subchild_id)
    if lineage_node is None:
        raise ValueError("LINEAGE_NODE_NOT_FOUND")
    variant = getattr(lineage_node, "legacy_system_variant", None)
    if variant is None:
        raise ValueError("SYSTEM_VARIANT_NOT_FOUND")

    normalized_name = None
    if name is not None:
        normalized_name = str(name or "").strip()
        variant.name = normalized_name
    normalized_sort_index = _coerce_positive_sort_index(sort_index)
    if normalized_sort_index is not None:
        siblings = _list_subchild_siblings(
            db,
            system_id=variant.system_id,
            parent_system_variant_id=getattr(variant, "parent_system_variant_id", None),
            exclude_variant_id=variant.id,
        )
        _reindex_subchild_siblings(
            db,
            siblings=siblings,
            target_variant=variant,
            target_sort_index=normalized_sort_index,
        )
    write_subchild_contract(
        variant,
        is_sellable=is_sellable,
        inheritance=inheritance,
        local_definitions=local_definitions,
    )
    _sync_lineage_persistence_fields(
        db,
        lineage_node=lineage_node,
        display_name=normalized_name,
        source_kind="local",
        resolution_state="active",
    )
    db.add(variant)
    db.add(lineage_node)
    _bump_canonical_component_revision(db, lineage_node=lineage_node)
    db.commit()
    db.refresh(variant)
    db.refresh(lineage_node)
    return lineage_node


def create_system_variant(db: Session, system_id: UUID, payload: SystemVariantCreate) -> SystemVariant:
    """
    Create a new SystemVariant record and return it.
    is_active / sort_index alanları payload'dan gelebilir.
    """
    data = payload.dict(exclude_unset=True, exclude={"system_id"})
    parent_system_variant_id = data.pop("parent_system_variant_id", None)
    obj = SystemVariant(id=uuid4(), system_id=system_id, **data)  # ✅ is_active, sort_index gelebilir
    ensure_system_variant_canonical_fields(obj)
    db.add(obj)
    db.flush()
    assign_system_variant_parent(
        db,
        variant=obj,
        parent_system_variant_id=parent_system_variant_id,
    )
    db.commit()
    db.refresh(obj)
    return obj


def get_system_variants(db: Session) -> List[SystemVariant]:
    """List all system variants."""
    return (
        db.query(SystemVariant)
        .options(selectinload(SystemVariant.system))  # ✅ system ilişkisinin adı
        .filter(SystemVariant.is_deleted == False)
        .order_by(
            asc(SystemVariant.sort_index),
            asc(SystemVariant.name),
            asc(SystemVariant.created_at),
        )
        .all()
    )


def get_system_variants_page(
    db: Session,
    is_admin: bool,
    q: Optional[str],
    limit: Optional[int],
    offset: int,
    only_active: Optional[bool] = None,
) -> Tuple[List[SystemVariant], int]:
    """
    Tüm varyantlar için sayfalama:
    - SystemVariant.is_deleted=False ve System.is_deleted=False
    - admin değilse: her ikisi de is_published=True
    - q varsa: variant adı veya system adı içinde ilike
    - only_active=True ise: hem SystemVariant hem System aktif olmalı
    """
    base_q = (
        db.query(SystemVariant)
        .join(System, SystemVariant.system_id == System.id)
        .filter(SystemVariant.is_deleted == False, System.is_deleted == False)
        .options(selectinload(SystemVariant.system))  # ✅ eager load
    )

    if not is_admin:
        base_q = base_q.filter(
            SystemVariant.is_published == True,
            System.is_published == True
        )

    if only_active is True:
        base_q = base_q.filter(
            SystemVariant.is_active == True,
            System.is_active == True
        )

    if q:
        like = f"%{q}%"
        base_q = base_q.filter(or_(SystemVariant.name.ilike(like), System.name.ilike(like)))

    total = base_q.order_by(None).count()

    q_items = base_q.order_by(
        asc(SystemVariant.sort_index),
        asc(SystemVariant.name),
        asc(SystemVariant.created_at),
    )
    items = q_items.all() if limit is None else q_items.offset(offset).limit(limit).all()
    return items, total


def get_variants_for_system_page(
    db: Session,
    system_id: UUID,
    is_admin: bool,
    q: Optional[str],
    limit: Optional[int],
    offset: int,
    only_active: Optional[bool] = None,
) -> Tuple[List[SystemVariant], int]:
    """
    Belirli bir sistem için varyantları sayfalı döndürür.
    - SystemVariant/System is_deleted=False
    - admin değilse: her ikisi de is_published=True
    - only_active=True ise: hem SystemVariant hem System aktif olmalı
    """
    base_q = (
        db.query(SystemVariant)
        .join(System, SystemVariant.system_id == System.id)
        .filter(
            SystemVariant.system_id == system_id,
            SystemVariant.is_deleted == False,
            System.is_deleted == False,
        )
        .options(selectinload(SystemVariant.system))  # ✅ eager load
    )

    if not is_admin:
        base_q = base_q.filter(
            SystemVariant.is_published == True,
            System.is_published == True
        )

    if only_active is True:
        base_q = base_q.filter(
            SystemVariant.is_active == True,
            System.is_active == True
        )

    if q:
        like = f"%{q}%"
        base_q = base_q.filter(SystemVariant.name.ilike(like))

    total = base_q.order_by(None).count()

    q_items = base_q.order_by(
        asc(SystemVariant.sort_index),
        asc(SystemVariant.name),
        asc(SystemVariant.created_at),
    )
    items = q_items.all() if limit is None else q_items.offset(offset).limit(limit).all()
    return items, total



def get_system_variant(db: Session, variant_id: UUID) -> SystemVariant | None:
    """Get a single system variant by ID."""
    return (
        db.query(SystemVariant)
        .options(selectinload(SystemVariant.system))  # ✅ eager load
        .filter_by(id=variant_id)
        .first()
    )



def update_system_variant(db: Session, variant_id: UUID, payload: SystemVariantUpdate) -> SystemVariant | None:
    """Update fields of an existing system variant."""
    obj = get_system_variant(db, variant_id)
    if not obj:
        return None
    data = payload.dict(exclude_unset=True)
    parent_system_variant_id = data.pop("parent_system_variant_id", None) if "parent_system_variant_id" in data else None
    parent_requested = "parent_system_variant_id" in data or "parent_system_variant_id" in (getattr(payload, "__fields_set__", set()) or set())
    for field, value in data.items():  # sort_index dahil
        setattr(obj, field, value)
    ensure_system_variant_canonical_fields(obj)
    db.flush()
    if parent_requested:
        assign_system_variant_parent(
            db,
            variant=obj,
            parent_system_variant_id=parent_system_variant_id,
        )
    else:
        sync_system_variant_lineage(db, variant=obj)
    db.commit()
    db.refresh(obj)
    return obj


def delete_system_variant(db: Session, variant_id: UUID) -> bool:
    """Delete a system variant by ID."""
    deleted = db.query(SystemVariant).filter_by(id=variant_id).delete()
    db.commit()
    return bool(deleted)


# ————— Fetch variants by system —————

def get_variants_for_system(
    db: Session,
    system_id: UUID,
    only_active: Optional[bool] = None,
) -> List[SystemVariant]:
    """
    Verilen system_id'ye ait tüm SystemVariant kayıtlarını döner.
    only_active=True ise sadece aktif varyantlar.
    """
    q = (
        db.query(SystemVariant)
        .options(selectinload(SystemVariant.system))  # ✅ eager load
        .filter(
            SystemVariant.system_id == system_id,
            SystemVariant.is_deleted == False,
        )
    )
    if only_active is True:
        q = q.filter(SystemVariant.is_active == True)

    return q.order_by(
        asc(SystemVariant.sort_index),
        asc(SystemVariant.name),
        asc(SystemVariant.created_at),
    ).all()



def reassign_variant_system(db: Session, variant_id: UUID, new_system_id: UUID) -> Optional[SystemVariant]:
    """
    Bir SystemVariant'ın bağlı olduğu System'i değiştirir.
    Kurallar:
    - variant mevcut ve silinmemiş olmalı
    - hedef system mevcut ve silinmemiş olmalı
    Not: is_active/is_published kontrolünü burada zorunlu tutmuyoruz; iş kuralına göre ekleyebilirsin.
    """
    variant = db.query(SystemVariant).filter(SystemVariant.id == variant_id).first()
    if not variant or variant.is_deleted:
        return None

    system = db.query(System).filter(System.id == new_system_id).first()
    if not system or system.is_deleted:
        return None

    if variant.parent_system_variant_id is not None:
        parent_variant = (
            db.query(SystemVariant)
            .filter(SystemVariant.id == variant.parent_system_variant_id)
            .first()
        )
        if parent_variant is not None and parent_variant.system_id != system.id:
            return None

    variant.system_id = system.id
    ensure_system_variant_canonical_fields(variant)
    db.add(variant)
    db.flush()
    sync_system_variant_lineage(db, variant=variant)
    db.commit()
    db.refresh(variant)
    return variant


_SUB_CHILD_REASON_VARIANT_CODE_KEY = "sub_child_reason_variant_code"
_SUB_CHILD_TEMPLATE_LINEAGE_NODE_ID_KEY = "sub_child_template_lineage_node_id"
_SUB_CHILD_SOURCE_KIND_KEY = "sub_child_source_kind"
_SUB_CHILD_CLIENT_MUTATION_ID_KEY = "sub_child_client_mutation_id"
_SUB_CHILD_DEFAULT_REASON_VARIANT_CODE = "legacy_unclassified"


@dataclass(frozen=True)
class SubChildWriteCartion:
    lineage_node: SystemLineageNode
    effective_target_lineage_node_id: UUID
    ancestor_context_lineage_node_ids: list[UUID]
    revision: int
    source_kind: str
    resolution_state: str


@dataclass(frozen=True)
class CatalogSubchildCartion:
    subchild_id: UUID
    name: str
    has_children: bool
    is_terminal: bool


def _normalize_calc_config(value: object) -> dict:
    if isinstance(value, dict):
        return dict(value)
    return {}


def _empty_subchild_bucket_map() -> dict[str, list[dict[str, Any]]]:
    return {bucket: [] for bucket in SUBCHILD_INHERITANCE_BUCKETS}


def _empty_visible_definition_ids() -> dict[str, list[UUID]]:
    return {bucket: [] for bucket in SUBCHILD_INHERITANCE_BUCKETS}


def _empty_inheritance_selection() -> dict[str, Any]:
    payload: dict[str, Any] = {bucket: "none" for bucket in SUBCHILD_INHERITANCE_BUCKETS}
    payload["selected_ids"] = {}
    return payload


def _normalize_subchild_definition_item(
    raw_item: object,
    *,
    allocate_missing_id: bool,
) -> dict[str, Any]:
    item = raw_item if isinstance(raw_item, dict) else {}
    normalized: dict[str, Any] = {}
    definition_id = _normalize_uuid_value(item.get("definition_id"))
    if definition_id is None and allocate_missing_id:
        definition_id = uuid4()
    if definition_id is not None:
        normalized["definition_id"] = definition_id

    def _normalize_json_value(value: object) -> object | None:
        if value in (None, ""):
            return None
        if isinstance(value, UUID):
            return str(value)
        if isinstance(value, (str, int, float, bool)):
            return value
        if isinstance(value, list):
            normalized_list = []
            for entry in value:
                normalized_entry = _normalize_json_value(entry)
                if normalized_entry is not None:
                    normalized_list.append(normalized_entry)
            return normalized_list
        if isinstance(value, dict):
            normalized_dict: dict[str, object] = {}
            for key, raw_child in value.items():
                normalized_child = _normalize_json_value(raw_child)
                if normalized_child is None:
                    continue
                normalized_dict[str(key)] = normalized_child
            return normalized_dict
        return str(value)

    for field, value in item.items():
        if field == "definition_id":
            continue
        normalized_value = _normalize_json_value(value)
        if normalized_value is None:
            continue
        normalized[field] = normalized_value
    return normalized


def _normalize_local_definitions_payload(
    raw_value: object,
    *,
    allocate_missing_ids: bool,
) -> dict[str, list[dict[str, Any]]]:
    payload = raw_value if isinstance(raw_value, dict) else {}
    normalized = _empty_subchild_bucket_map()
    for bucket in SUBCHILD_INHERITANCE_BUCKETS:
        raw_items = payload.get(bucket, [])
        if not isinstance(raw_items, list):
            continue
        bucket_items: list[dict[str, Any]] = []
        for raw_item in raw_items:
            normalized_item = _normalize_subchild_definition_item(
                raw_item,
                allocate_missing_id=allocate_missing_ids,
            )
            if normalized_item:
                bucket_items.append(normalized_item)
        normalized[bucket] = bucket_items
    return normalized


def _normalize_inheritance_selection(raw_value: object) -> dict[str, Any]:
    payload = raw_value if isinstance(raw_value, dict) else {}
    normalized = _empty_inheritance_selection()
    for bucket in SUBCHILD_INHERITANCE_BUCKETS:
        mode = str(payload.get(bucket, "none") or "none").strip().lower()
        normalized[bucket] = mode if mode in {"all", "none", "selected"} else "none"

    raw_selected_ids = payload.get("selected_ids", {})
    selected_ids: dict[str, list[UUID]] = {}
    if isinstance(raw_selected_ids, dict):
        for bucket in SUBCHILD_INHERITANCE_BUCKETS:
            if normalized[bucket] != "selected":
                continue
            bucket_ids: list[UUID] = []
            for raw_id in list(raw_selected_ids.get(bucket, []) or []):
                normalized_uuid = _normalize_uuid_value(raw_id)
                if normalized_uuid is None or normalized_uuid in bucket_ids:
                    continue
                bucket_ids.append(normalized_uuid)
            if bucket_ids:
                selected_ids[bucket] = bucket_ids
    normalized["selected_ids"] = selected_ids
    return normalized


def _serialize_subchild_definition_item(item: dict[str, Any]) -> dict[str, Any]:
    serialized: dict[str, Any] = {}
    definition_id = _normalize_uuid_value(item.get("definition_id"))
    if definition_id is not None:
        serialized["definition_id"] = str(definition_id)

    def _serialize_json_value(value: object) -> object | None:
        if value in (None, ""):
            return None
        if isinstance(value, UUID):
            return str(value)
        if isinstance(value, (str, int, float, bool)):
            return value
        if isinstance(value, list):
            out_list = []
            for entry in value:
                serialized_entry = _serialize_json_value(entry)
                if serialized_entry is not None:
                    out_list.append(serialized_entry)
            return out_list
        if isinstance(value, dict):
            out_dict: dict[str, object] = {}
            for key, raw_child in value.items():
                serialized_child = _serialize_json_value(raw_child)
                if serialized_child is None:
                    continue
                out_dict[str(key)] = serialized_child
            return out_dict
        return str(value)

    for field, value in item.items():
        if field == "definition_id":
            continue
        serialized_value = _serialize_json_value(value)
        if serialized_value is None:
            continue
        serialized[field] = serialized_value
    return serialized


def _serialize_local_definitions_payload(
    payload: dict[str, list[dict[str, Any]]],
) -> dict[str, list[dict[str, Any]]]:
    serialized = _empty_subchild_bucket_map()
    for bucket in SUBCHILD_INHERITANCE_BUCKETS:
        bucket_items: list[dict[str, Any]] = []
        for item in list(payload.get(bucket, []) or []):
            serialized_item = _serialize_subchild_definition_item(item)
            if serialized_item:
                bucket_items.append(serialized_item)
        serialized[bucket] = bucket_items
    return serialized


def _serialize_inheritance_selection(payload: dict[str, Any]) -> dict[str, Any]:
    serialized = _empty_inheritance_selection()
    selected_ids: dict[str, list[str]] = {}
    for bucket in SUBCHILD_INHERITANCE_BUCKETS:
        mode = str(payload.get(bucket, "none") or "none").strip().lower()
        serialized[bucket] = mode if mode in {"all", "none", "selected"} else "none"
        if serialized[bucket] != "selected":
            continue
        bucket_ids = [
            str(bucket_id)
            for bucket_id in list(payload.get("selected_ids", {}).get(bucket, []) or [])
            if _normalize_uuid_value(bucket_id) is not None
        ]
        if bucket_ids:
            selected_ids[bucket] = bucket_ids
    serialized["selected_ids"] = selected_ids
    return serialized


def read_subchild_contract(variant: SystemVariant | None) -> dict[str, Any]:
    calc_config = _normalize_calc_config(getattr(variant, "calc_config", None))
    raw_contract = calc_config.get(_SUBCHILD_CONTRACT_KEY, {})
    contract = raw_contract if isinstance(raw_contract, dict) else {}
    return {
        _SUBCHILD_IS_SELLABLE_KEY: bool(contract.get(_SUBCHILD_IS_SELLABLE_KEY, False)),
        _SUBCHILD_INHERITANCE_KEY: _normalize_inheritance_selection(
            contract.get(_SUBCHILD_INHERITANCE_KEY),
        ),
        _SUBCHILD_LOCAL_DEFINITIONS_KEY: _normalize_local_definitions_payload(
            contract.get(_SUBCHILD_LOCAL_DEFINITIONS_KEY),
            allocate_missing_ids=True,
        ),
    }


def write_subchild_contract(
    variant: SystemVariant,
    *,
    is_sellable: bool | None = None,
    inheritance: dict[str, Any] | None = None,
    local_definitions: dict[str, list[dict[str, Any]]] | None = None,
) -> SystemVariant:
    current = read_subchild_contract(variant)
    next_payload = {
        _SUBCHILD_IS_SELLABLE_KEY: (
            current[_SUBCHILD_IS_SELLABLE_KEY]
            if is_sellable is None
            else bool(is_sellable)
        ),
        _SUBCHILD_INHERITANCE_KEY: (
            current[_SUBCHILD_INHERITANCE_KEY]
            if inheritance is None
            else _normalize_inheritance_selection(inheritance)
        ),
        _SUBCHILD_LOCAL_DEFINITIONS_KEY: (
            current[_SUBCHILD_LOCAL_DEFINITIONS_KEY]
            if local_definitions is None
            else _normalize_local_definitions_payload(
                local_definitions,
                allocate_missing_ids=True,
            )
        ),
    }
    calc_config = _normalize_calc_config(getattr(variant, "calc_config", None))
    calc_config[_SUBCHILD_CONTRACT_KEY] = {
        _SUBCHILD_IS_SELLABLE_KEY: next_payload[_SUBCHILD_IS_SELLABLE_KEY],
        _SUBCHILD_INHERITANCE_KEY: _serialize_inheritance_selection(
            next_payload[_SUBCHILD_INHERITANCE_KEY],
        ),
        _SUBCHILD_LOCAL_DEFINITIONS_KEY: _serialize_local_definitions_payload(
            next_payload[_SUBCHILD_LOCAL_DEFINITIONS_KEY],
        ),
    }
    variant.calc_config = calc_config
    return variant


def compute_same_source_group_id(
    *,
    source_kind: str,
    template_lineage_node_id: UUID | None,
    lineage_node_id: UUID,
) -> str:
    anchor = template_lineage_node_id or lineage_node_id
    normalized_source_kind = "inherited" if source_kind == "inherited" else "local"
    return f"grp:{normalized_source_kind}:{anchor}"


def build_append_only_key(
    *,
    parent_id: UUID | None,
    template_lineage_node_id: UUID | None,
    lineage_node_id: UUID | None,
    reason_variant_code: str,
) -> str:
    anchor = template_lineage_node_id or lineage_node_id
    return f"{parent_id}:{anchor}:{reason_variant_code}"


def _normalize_uuid_value(value: object) -> UUID | None:
    if value in (None, ""):
        return None
    if isinstance(value, UUID):
        return value
    try:
        return UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return None


def _normalize_uuid_list(value: object) -> list[UUID]:
    if not isinstance(value, list):
        return []
    normalized: list[UUID] = []
    for item in value:
        item_uuid = _normalize_uuid_value(item)
        if item_uuid is not None:
            normalized.append(item_uuid)
    return normalized


def _node_display_name(node: SystemLineageNode) -> str:
    stored_name = str(getattr(node, "display_name", "") or "").strip()
    if stored_name:
        return stored_name
    variant = getattr(node, "legacy_system_variant", None)
    name = getattr(variant, "name", None)
    if isinstance(name, str) and name.strip():
        return name.strip()
    return str(getattr(node, "id", ""))


def _node_reason_variant_code(node: SystemLineageNode) -> str:
    stored_reason_variant_code = str(getattr(node, "reason_variant_code", "") or "").strip()
    if stored_reason_variant_code:
        return stored_reason_variant_code
    variant = getattr(node, "legacy_system_variant", None)
    calc_config = _normalize_calc_config(getattr(variant, "calc_config", None))
    reason_variant_code = str(calc_config.get(_SUB_CHILD_REASON_VARIANT_CODE_KEY, "") or "").strip()
    return reason_variant_code or _SUB_CHILD_DEFAULT_REASON_VARIANT_CODE


def _node_template_lineage_node_id(node: SystemLineageNode) -> UUID | None:
    stored_template_lineage_node_id = _normalize_uuid_value(getattr(node, "template_lineage_node_id", None))
    if stored_template_lineage_node_id is not None:
        return stored_template_lineage_node_id
    variant = getattr(node, "legacy_system_variant", None)
    calc_config = _normalize_calc_config(getattr(variant, "calc_config", None))
    return _normalize_uuid_value(calc_config.get(_SUB_CHILD_TEMPLATE_LINEAGE_NODE_ID_KEY))


def _node_source_kind(node: SystemLineageNode) -> str:
    stored_source_kind = str(getattr(node, "source_kind", "") or "").strip().lower()
    if stored_source_kind in {"inherited", "local"}:
        return stored_source_kind
    variant = getattr(node, "legacy_system_variant", None)
    calc_config = _normalize_calc_config(getattr(variant, "calc_config", None))
    source_kind = str(calc_config.get(_SUB_CHILD_SOURCE_KIND_KEY, "") or "").strip().lower()
    if source_kind in {"inherited", "local"}:
        return source_kind
    return "inherited"


def _node_resolution_state(node: SystemLineageNode) -> str:
    stored_resolution_state = str(getattr(node, "resolution_state", "") or "").strip().lower()
    if stored_resolution_state in {"active", "auto_removed"}:
        return stored_resolution_state
    return "active" if bool(getattr(node, "is_active", True)) else "auto_removed"


def _lineage_revision(*timestamps: object) -> int:
    values: list[int] = []
    for timestamp in timestamps:
        if isinstance(timestamp, datetime):
            values.append(max(0, int(timestamp.timestamp())))
    return max(values, default=0)


def _variant_revision_for_node(node: SystemLineageNode) -> int:
    stored_revision = getattr(node, "revision", None)
    if stored_revision is not None:
        try:
            return int(stored_revision)
        except (TypeError, ValueError):
            pass
    variant = getattr(node, "legacy_system_variant", None)
    return _lineage_revision(
        getattr(variant, "updated_at", None),
        getattr(node, "updated_at", None),
        getattr(node, "created_at", None),
    )


def _same_source_group_id(node: SystemLineageNode, *, group_by_parent: bool = True) -> str:
    stored_group_id = str(getattr(node, "same_source_group_id", "") or "").strip()
    if stored_group_id:
        return stored_group_id
    return compute_same_source_group_id(
        source_kind=_node_source_kind(node),
        template_lineage_node_id=_node_template_lineage_node_id(node),
        lineage_node_id=getattr(node, "id"),
    )


def _sorted_nodes(nodes: Iterable[SystemLineageNode]) -> list[SystemLineageNode]:
    return sorted(
        nodes,
        key=lambda item: (
            int(getattr(getattr(item, "legacy_system_variant", None), "sort_index", 0) or 0),
            _node_display_name(item).lower(),
            str(getattr(item, "id", "")),
        ),
    )


def _load_lineage_node(db: Session, *, lineage_node_id: UUID) -> SystemLineageNode:
    node = (
        db.query(SystemLineageNode)
        .options(selectinload(SystemLineageNode.legacy_system_variant).selectinload(SystemVariant.system))
        .filter(SystemLineageNode.id == lineage_node_id)
        .first()
    )
    if node is None:
        raise_contract_error(
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="LINEAGE_NODE_NOT_FOUND",
            message="Lineage node does not exist in this cart.",
            details={"lineage_node_id": str(lineage_node_id)},
            retryable=True,
        )
    return node


def _build_tree_index(
    db: Session,
) -> tuple[dict[UUID, SystemLineageNode], dict[UUID | None, list[SystemLineageNode]]]:
    nodes = (
        db.query(SystemLineageNode)
        .options(selectinload(SystemLineageNode.legacy_system_variant).selectinload(SystemVariant.system))
        .all()
    )
    node_by_id = {node.id: node for node in nodes}
    children_by_parent: dict[UUID | None, list[SystemLineageNode]] = defaultdict(list)
    for node in nodes:
        children_by_parent[getattr(node, "parent_id", None)].append(node)
    for parent_id, items in list(children_by_parent.items()):
        children_by_parent[parent_id] = _sorted_nodes(items)
    return node_by_id, children_by_parent


def _collect_subtree_ids(
    *,
    root_lineage_node_id: UUID,
    children_by_parent: dict[UUID | None, list[SystemLineageNode]],
) -> set[UUID]:
    collected: set[UUID] = set()
    queue = [root_lineage_node_id]
    while queue:
        current_id = queue.pop(0)
        if current_id in collected:
            continue
        collected.add(current_id)
        for child in children_by_parent.get(current_id, []):
            queue.append(child.id)
    return collected


def _ancestor_context_lineage_node_ids(
    *,
    root_lineage_node_id: UUID,
    target_lineage_node_id: UUID,
    node_by_id: dict[UUID, SystemLineageNode],
) -> list[UUID]:
    if target_lineage_node_id == root_lineage_node_id:
        return []

    chain: list[UUID] = []
    cursor = node_by_id.get(target_lineage_node_id)
    visited: set[UUID] = set()
    while cursor is not None:
        cursor_id = getattr(cursor, "id", None)
        if cursor_id is None or cursor_id in visited:
            break
        visited.add(cursor_id)
        parent_id = getattr(cursor, "parent_id", None)
        if parent_id is None:
            break
        chain.append(parent_id)
        if parent_id == root_lineage_node_id:
            break
        cursor = node_by_id.get(parent_id)
    chain.reverse()
    return chain


def _is_leaf_node(
    *,
    lineage_node_id: UUID,
    children_by_parent: dict[UUID | None, list[SystemLineageNode]],
    subtree_ids: set[UUID] | None = None,
) -> bool:
    for child in children_by_parent.get(lineage_node_id, []):
        if subtree_ids is None or child.id in subtree_ids:
            return False
    return True


def _leaf_nodes_for_subtree(
    *,
    subtree_ids: set[UUID],
    children_by_parent: dict[UUID | None, list[SystemLineageNode]],
    node_by_id: dict[UUID, SystemLineageNode],
) -> list[SystemLineageNode]:
    leaves = [
        node_by_id[node_id]
        for node_id in subtree_ids
        if node_id in node_by_id and _is_leaf_node(
            lineage_node_id=node_id,
            children_by_parent=children_by_parent,
            subtree_ids=subtree_ids,
        )
    ]
    return _sorted_nodes(leaves)


def _build_provenance_path(
    *,
    lineage_node: SystemLineageNode,
    node_by_id: dict[UUID, SystemLineageNode],
) -> list[UUID]:
    path: list[UUID] = []
    cursor = lineage_node
    visited: set[UUID] = set()
    while cursor is not None:
        cursor_id = getattr(cursor, "id", None)
        if cursor_id is None or cursor_id in visited:
            break
        visited.add(cursor_id)
        path.append(cursor_id)
        parent_id = getattr(cursor, "parent_id", None)
        if parent_id is None:
            break
        cursor = node_by_id.get(parent_id)
    path.reverse()
    return path


def _clone_surface_item(
    item: dict[str, Any],
    *,
    source_subchild_id: UUID,
) -> dict[str, Any]:
    cloned = _normalize_subchild_definition_item(
        item,
        allocate_missing_id=True,
    )
    cloned["source_subchild_id"] = source_subchild_id
    return cloned


def _resolve_inherited_bucket_items(
    *,
    parent_effective_items: list[dict[str, Any]],
    inheritance_mode: str,
    selected_ids: list[UUID],
) -> list[dict[str, Any]]:
    if inheritance_mode == "none":
        return []
    if inheritance_mode == "all":
        return [dict(item) for item in parent_effective_items]
    selected_id_set = set(selected_ids)
    return [
        dict(item)
        for item in parent_effective_items
        if _normalize_uuid_value(item.get("definition_id")) in selected_id_set
    ]


def _normalize_calc_item_key(*, bucket: str, item: dict[str, Any]) -> str:
    key_field = _CALC_BUCKET_KEY_FIELDS.get(bucket)
    if key_field is None:
        return ""
    return str(item.get(key_field) or "").strip()


def _assert_no_calc_bucket_merge_conflicts(
    *,
    bucket: str,
    inherited_items: list[dict[str, Any]],
    local_items: list[dict[str, Any]],
    target_subchild_id: UUID,
) -> None:
    if bucket not in _CALC_BUCKET_KEY_FIELDS:
        return

    inherited_by_key: dict[str, UUID | None] = {}
    for item in inherited_items:
        key = _normalize_calc_item_key(bucket=bucket, item=item)
        if not key:
            continue
        inherited_by_key.setdefault(key, _normalize_uuid_value(item.get("source_subchild_id")))

    seen_local_keys: set[str] = set()
    for item in local_items:
        key = _normalize_calc_item_key(bucket=bucket, item=item)
        if not key:
            continue
        if key in seen_local_keys:
            raise SubchildDefinitionConflictError(
                code="DUPLICATE_LOCAL_KEY",
                message="Local calc definitions contain duplicate keys.",
                details={
                    "subchild_id": str(target_subchild_id),
                    "bucket": bucket,
                    "key": key,
                },
            )
        seen_local_keys.add(key)
        if key in inherited_by_key:
            raise SubchildDefinitionConflictError(
                code="INHERITED_KEY_CONFLICT",
                message="Inherited calc keys cannot be redefined locally.",
                details={
                    "subchild_id": str(target_subchild_id),
                    "bucket": bucket,
                    "key": key,
                    "inherited_source_subchild_id": (
                        str(inherited_by_key[key]) if inherited_by_key[key] is not None else None
                    ),
                },
            )


def build_subchild_definition_surface(
    db: Session,
    *,
    subchild_id: UUID,
) -> dict[str, Any]:
    lineage_node = get_subchild_node(db, subchild_id=subchild_id)
    if lineage_node is None:
        raise ValueError("LINEAGE_NODE_NOT_FOUND")

    node_by_id, children_by_parent = _build_tree_index(db)
    lineage_node = node_by_id.get(lineage_node.id, lineage_node)
    lineage_path_ids = _build_provenance_path(
        lineage_node=lineage_node,
        node_by_id=node_by_id,
    )
    if not lineage_path_ids or lineage_path_ids[-1] != lineage_node.id:
        raise ValueError("LINEAGE_NODE_NOT_FOUND")
    lineage_path = [node_by_id[node_id] for node_id in lineage_path_ids if node_id in node_by_id]
    if not lineage_path:
        raise ValueError("LINEAGE_NODE_NOT_FOUND")

    root_node = lineage_path[0]
    root_variant = getattr(root_node, "legacy_system_variant", None)
    system_id = getattr(root_variant, "system_id", None)
    if system_id is None:
        raise ValueError("SYSTEM_NOT_FOUND")

    current_effective = _empty_subchild_bucket_map()
    target_contract = read_subchild_contract(getattr(lineage_node, "legacy_system_variant", None))
    target_inherited = _empty_subchild_bucket_map()
    target_local = _empty_subchild_bucket_map()
    for path_node in lineage_path:
        contract = read_subchild_contract(getattr(path_node, "legacy_system_variant", None))
        selected_ids = contract[_SUBCHILD_INHERITANCE_KEY]["selected_ids"]
        inherited_surface = _empty_subchild_bucket_map()
        for bucket in SUBCHILD_INHERITANCE_BUCKETS:
            inherited_surface[bucket] = _resolve_inherited_bucket_items(
                parent_effective_items=current_effective.get(bucket, []),
                inheritance_mode=str(contract[_SUBCHILD_INHERITANCE_KEY].get(bucket, "none")),
                selected_ids=list(selected_ids.get(bucket, [])),
            )
        local_surface = _empty_subchild_bucket_map()
        for bucket in SUBCHILD_INHERITANCE_BUCKETS:
            local_surface[bucket] = [
                _clone_surface_item(item, source_subchild_id=path_node.id)
                for item in list(contract[_SUBCHILD_LOCAL_DEFINITIONS_KEY].get(bucket, []) or [])
            ]
            _assert_no_calc_bucket_merge_conflicts(
                bucket=bucket,
                inherited_items=inherited_surface[bucket],
                local_items=local_surface[bucket],
                target_subchild_id=path_node.id,
            )
        current_effective = {
            bucket: [
                *[dict(item) for item in inherited_surface.get(bucket, [])],
                *[dict(item) for item in local_surface.get(bucket, [])],
            ]
            for bucket in SUBCHILD_INHERITANCE_BUCKETS
        }
        if path_node.id == lineage_node.id:
            target_contract = contract
            target_inherited = inherited_surface
            target_local = local_surface

    return {
        "subchild_id": lineage_node.id,
        "system_id": system_id,
        "mother_subchild_id": getattr(lineage_node, "parent_id", None),
        "name": _node_display_name(lineage_node),
        "sort_index": int(getattr(getattr(lineage_node, "legacy_system_variant", None), "sort_index", 0) or 0),
        "depth": int(getattr(lineage_node, "depth", 0) or 0),
        "child_count": sum(
            1
            for child in children_by_parent.get(lineage_node.id, [])
            if _is_visible_subchild_node(child)
        ),
        "is_sellable": bool(target_contract[_SUBCHILD_IS_SELLABLE_KEY]),
        "inheritance": target_contract[_SUBCHILD_INHERITANCE_KEY],
        "local_definitions": target_contract[_SUBCHILD_LOCAL_DEFINITIONS_KEY],
        "inherited_by_bucket": target_inherited,
        "effective_by_bucket": current_effective,
    }


def list_visible_definition_ids(
    db: Session,
    *,
    subchild_id: UUID | None,
    system_id: UUID | None,
) -> dict[str, list[UUID]]:
    if subchild_id is None:
        if system_id is not None and get_system_root(db, system_id=system_id) is None:
            raise ValueError("SYSTEM_NOT_FOUND")
        return _empty_visible_definition_ids()

    surface = build_subchild_definition_surface(db, subchild_id=subchild_id)
    return {
        bucket: [
            definition_id
            for definition_id in (
                _normalize_uuid_value(item.get("definition_id"))
                for item in list(surface["effective_by_bucket"].get(bucket, []) or [])
            )
            if definition_id is not None
        ]
        for bucket in SUBCHILD_INHERITANCE_BUCKETS
    }


def count_children(db: Session, *, subchild_id: UUID) -> int:
    _, children_by_parent = _build_tree_index(db)
    return sum(
        1
        for child in children_by_parent.get(subchild_id, [])
        if _is_visible_subchild_node(child)
    )


def ensure_append_only_slot_available(
    db,
    *,
    parent_id: UUID | None,
    append_only_key: str,
    exclude_lineage_node_id: UUID | None = None,
) -> None:
    existing_rows = (
        db.query(SystemLineageNode)
        .filter(SystemLineageNode.parent_id == parent_id, SystemLineageNode.append_only_key == append_only_key)
        .all()
    )
    for existing in existing_rows:
        if exclude_lineage_node_id is not None and getattr(existing, "id", None) == exclude_lineage_node_id:
            continue
        if _node_source_kind(existing) != "local":
            continue
        if _node_resolution_state(existing) == "auto_removed":
            continue
        raise_contract_error(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            error_code="LINEAGE_APPEND_ONLY_VIOLATION",
            message="A conflicting active child already occupies this append-only lineage slot.",
            details={"parent_id": str(parent_id), "append_only_key": append_only_key},
            retryable=False,
        )


def _sync_lineage_persistence_fields(
    db,
    *,
    lineage_node: SystemLineageNode,
    display_name: str | None = None,
    reason_variant_code: str | None = None,
    source_kind: str | None = None,
    resolution_state: str | None = None,
    template_lineage_node_id: UUID | None = None,
    cart_scope_id: UUID | None = None,
    increment_revision: bool = False,
) -> SystemLineageNode:
    node_by_id, _ = _build_tree_index(db)
    node_by_id[getattr(lineage_node, "id")] = lineage_node

    normalized_display_name = (display_name or _node_display_name(lineage_node)).strip()
    normalized_reason_variant_code = (
        str(reason_variant_code or _node_reason_variant_code(lineage_node) or "").strip()
        or _SUB_CHILD_DEFAULT_REASON_VARIANT_CODE
    )
    normalized_source_kind = str(source_kind or _node_source_kind(lineage_node) or "inherited").strip().lower()
    if normalized_source_kind not in {"local", "inherited"}:
        normalized_source_kind = "inherited"
    normalized_resolution_state = str(
        resolution_state or _node_resolution_state(lineage_node) or "active"
    ).strip().lower()
    if normalized_resolution_state not in {"active", "auto_removed"}:
        normalized_resolution_state = "active"
    normalized_template_lineage_node_id = template_lineage_node_id
    if normalized_template_lineage_node_id is None:
        normalized_template_lineage_node_id = _node_template_lineage_node_id(lineage_node)

    lineage_node.cart_scope_id = cart_scope_id
    lineage_node.display_name = normalized_display_name
    lineage_node.reason_variant_code = normalized_reason_variant_code
    lineage_node.source_kind = normalized_source_kind
    lineage_node.resolution_state = normalized_resolution_state
    lineage_node.template_lineage_node_id = normalized_template_lineage_node_id
    lineage_node.same_source_group_id = compute_same_source_group_id(
        source_kind=normalized_source_kind,
        template_lineage_node_id=normalized_template_lineage_node_id,
        lineage_node_id=getattr(lineage_node, "id"),
    )
    lineage_node.append_only_key = build_append_only_key(
        parent_id=getattr(lineage_node, "parent_id", None),
        template_lineage_node_id=normalized_template_lineage_node_id,
        lineage_node_id=getattr(lineage_node, "id", None),
        reason_variant_code=normalized_reason_variant_code,
    )
    lineage_node.provenance_path = _build_provenance_path(lineage_node=lineage_node, node_by_id=node_by_id)
    lineage_node.revision = int(getattr(lineage_node, "revision", 0) or 0)
    if increment_revision:
        lineage_node.revision += 1
    db.add(lineage_node)
    db.flush()
    return lineage_node


def _default_effective_target(
    *,
    root_node: SystemLineageNode,
    subtree_ids: set[UUID],
    node_by_id: dict[UUID, SystemLineageNode],
    children_by_parent: dict[UUID | None, list[SystemLineageNode]],
    selected_project_rows: list[CartSystem],
) -> UUID:
    active_rows = [
        row
        for row in selected_project_rows
        if getattr(row, "lineage_node_id", None) in subtree_ids
        and str(getattr(row, "resolution_state", "active") or "active") != "auto_removed"
    ]
    for row in sorted(active_rows, key=lambda item: str(getattr(item, "id", ""))):
        row_target = _normalize_uuid_value(
            getattr(row, "effective_cart_selection_target_lineage_node_id", None)
        ) or getattr(row, "lineage_node_id", None)
        if row_target is None:
            continue
        if _is_leaf_node(
            lineage_node_id=row_target,
            children_by_parent=children_by_parent,
            subtree_ids=subtree_ids,
        ):
            return row_target

    if _is_leaf_node(
        lineage_node_id=root_node.id,
        children_by_parent=children_by_parent,
        subtree_ids=subtree_ids,
    ):
        return root_node.id

    leaves = _leaf_nodes_for_subtree(
        subtree_ids=subtree_ids,
        children_by_parent=children_by_parent,
        node_by_id=node_by_id,
    )
    if leaves:
        return leaves[0].id
    return root_node.id


def _project_rows_for_subtree(db: Session, *, cart_id: UUID, subtree_ids: set[UUID]) -> list[CartSystem]:
    if not subtree_ids:
        return []
    return (
        db.query(CartSystem)
        .filter(
            CartSystem.cart_id == cart_id,
            CartSystem.lineage_node_id.in_(subtree_ids),
        )
        .all()
    )


def _build_sub_child_node(
    *,
    node: SystemLineageNode,
    subtree_ids: set[UUID],
    children_by_parent: dict[UUID | None, list[SystemLineageNode]],
) -> SubChildNodeReadModel:
    descendant_count = len(
        _collect_subtree_ids(
            root_lineage_node_id=node.id,
            children_by_parent=children_by_parent,
        )
        - {node.id}
    )
    is_leaf = _is_leaf_node(
        lineage_node_id=node.id,
        children_by_parent=children_by_parent,
        subtree_ids=subtree_ids,
    )
    source_kind = _node_source_kind(node)
    return SubChildNodeReadModel(
        lineage_node_id=node.id,
        legacy_system_variant_id=getattr(node, "legacy_system_variant_id", None),
        parent_lineage_node_id=getattr(node, "parent_id", None),
        display_name=_node_display_name(node),
        reason_variant_code=_node_reason_variant_code(node),
        source_kind=source_kind,
        resolution_state=_node_resolution_state(node),
        is_leaf=is_leaf,
        is_mutable=source_kind == "local",
        is_selectable=bool(getattr(node, "is_active", True)),
        same_source_group_id=_same_source_group_id(node),
        descendant_count=descendant_count,
    )


def build_catalog_subchild_projection(
    db: Session,
    *,
    lineage_node_id: UUID,
    visible_lineage_node_ids: set[UUID] | None = None,
    node_by_id: dict[UUID, SystemLineageNode] | None = None,
    children_by_parent: dict[UUID | None, list[SystemLineageNode]] | None = None,
) -> dict[str, object]:
    if node_by_id is None or children_by_parent is None:
        node_by_id, children_by_parent = _build_tree_index(db)

    node = node_by_id.get(lineage_node_id)
    if node is None:
        raise ValueError("LINEAGE_NODE_NOT_FOUND")

    visible_children = [
        child
        for child in children_by_parent.get(lineage_node_id, [])
        if visible_lineage_node_ids is None or child.id in visible_lineage_node_ids
    ]
    has_children = bool(visible_children)
    variant = getattr(node, "legacy_system_variant", None)
    subchild_contract = read_subchild_contract(variant)
    projection = CatalogSubchildCartion(
        subchild_id=node.id,
        name=_node_display_name(node),
        has_children=has_children,
        is_terminal=not has_children,
    )
    return {
        "subchild_id": projection.subchild_id,
        "name": projection.name,
        "mother_subchild_id": getattr(node, "parent_id", None),
        "sort_index": int(getattr(variant, "sort_index", 0) or 0),
        "depth": int(getattr(node, "depth", 0) or 0),
        "child_count": len(visible_children),
        "is_sellable": bool(subchild_contract.get(_SUBCHILD_IS_SELLABLE_KEY, False)),
        "has_children": projection.has_children,
        "is_terminal": projection.is_terminal,
    }


def build_sub_child_write_result(result: SubChildWriteCartion) -> SubChildWriteResultModel:
    return SubChildWriteResultModel(
        lineage_node_id=result.lineage_node.id,
        parent_lineage_node_id=getattr(result.lineage_node, "parent_id", None),
        revision=result.revision,
        source_kind="inherited" if result.source_kind == "inherited" else "local",
        resolution_state=result.resolution_state,
        effective_cart_selection_target_lineage_node_id=result.effective_target_lineage_node_id,
        ancestor_context_lineage_node_ids=result.ancestor_context_lineage_node_ids,
    )
