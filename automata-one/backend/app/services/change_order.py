from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.crud import order as order_crud
from app.models.order import Order
from app.schemas.datetime_utils import parse_optional_frontend_datetime
from app.schemas.order_version import ChangeSummaryIn


SUPPORTED_ORDER_UPDATE_FIELDS = {"priority", "due_date", "notes"}
SUPPORTED_STOCK_RESOLUTION_MODES = {"cancel", "allow_negative"}
SUPPORTED_PROJECT_ACTIONS = {
    "add_product",
    "update_product",
    "delete_product",
    "add_systems",
    "update_system",
    "delete_system",
    "update_system_inclusion",
    "set_requirement_active",
    "bulk_update_requirement_items",
}
SUPPORTED_ITEM_TYPES = {
    "system",
    "product",
    "system_profile",
    "system_glass",
    "system_material",
    "system_remote",
    "extra_profile",
    "extra_glass",
    "extra_material",
    "extra_remote",
}
ITEM_TYPE_ALIASES = {
    "system": "system",
    "project_system": "system",
    "product": "product",
    "cart_product": "product",
    "system_profile": "system_profile",
    "project_system_profile": "system_profile",
    "system_glass": "system_glass",
    "project_system_glass": "system_glass",
    "system_material": "system_material",
    "project_system_material": "system_material",
    "system_remote": "system_remote",
    "project_system_remote": "system_remote",
    "extra_profile": "extra_profile",
    "project_extra_profile": "extra_profile",
    "extra_glass": "extra_glass",
    "project_extra_glass": "extra_glass",
    "extra_material": "extra_material",
    "project_extra_material": "extra_material",
    "extra_remote": "extra_remote",
    "project_extra_remote": "extra_remote",
}
ITEM_FIELD_ALIASES = {
    "glass_color_1": "glass_color_text_1",
    "glass_color_2": "glass_color_text_2",
}
ITEM_ALLOWED_FIELDS: dict[str, set[str]] = {
    "system": {
        "system_variant_id",
        "width_mm",
        "height_mm",
        "quantity",
        "variable_values",
    },
    "product": {
        "product_id",
        "product_variant_id",
        "quantity",
        "note",
        "is_active",
        "order_index",
    },
    "system_profile": {
        "cart_system_id",
        "profile_id",
        "cut_length_mm",
        "cut_count",
        "total_weight_kg",
        "unit_price",
        "order_index",
        "is_cart_active",
        "profile_color_id",
        "profile_color_text",
        "is_painted",
    },
    "system_glass": {
        "cart_system_id",
        "glass_type_id",
        "width_mm",
        "height_mm",
        "count",
        "area_m2",
        "order_index",
        "unit_price",
        "is_cart_active",
        "glass_color_id_1",
        "glass_color_text_1",
        "glass_color_id_2",
        "glass_color_text_2",
    },
    "system_material": {
        "cart_system_id",
        "material_id",
        "cut_length_mm",
        "type",
        "piece_length_mm",
        "variant_key",
        "optimization_result",
        "count",
        "unit_price",
        "order_index",
        "is_cart_active",
    },
    "system_remote": {
        "cart_system_id",
        "remote_id",
        "count",
        "unit_price",
        "order_index",
        "is_cart_active",
    },
    "extra_profile": {
        "profile_id",
        "cut_length_mm",
        "cut_count",
        "unit_price",
        "is_painted",
        "profile_color_id",
        "profile_color_text",
    },
    "extra_glass": {
        "glass_type_id",
        "width_mm",
        "height_mm",
        "count",
        "area_m2",
        "unit_price",
        "glass_color_id_1",
        "glass_color_text_1",
        "glass_color_id_2",
        "glass_color_text_2",
    },
    "extra_material": {
        "material_id",
        "count",
        "cut_length_mm",
        "unit_price",
    },
    "extra_remote": {
        "remote_id",
        "count",
        "unit_price",
    },
}
ITEM_OPERATION_META_FIELDS = {
    "item_type",
    "type",
    "id",
    "item_id",
    "fields",
    "changes",
    "field",
    "old",
    "new",
    "op",
    "operation",
}


def _to_json_compatible(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _to_json_compatible(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_to_json_compatible(v) for v in value]
    if isinstance(value, tuple):
        return [_to_json_compatible(v) for v in value]
    if isinstance(value, set):
        return [_to_json_compatible(v) for v in sorted(value, key=lambda x: str(x))]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, UUID):
        return str(value)
    return value


def _normalize_item_type(value: Any) -> str | None:
    normalized = str(value or "").strip().lower()
    if not normalized:
        return None
    canonical = ITEM_TYPE_ALIASES.get(normalized, normalized)
    if canonical in SUPPORTED_ITEM_TYPES:
        return canonical
    return None


def _extract_fields_from_operation(raw_op: dict[str, Any]) -> dict[str, Any]:
    fields = raw_op.get("fields")
    if isinstance(fields, dict):
        return dict(fields)

    raw_changes = raw_op.get("changes")
    if isinstance(raw_changes, dict):
        out: dict[str, Any] = {}
        for key, payload in raw_changes.items():
            if isinstance(payload, dict) and "new" in payload:
                out[str(key)] = payload.get("new")
            else:
                out[str(key)] = payload
        if out:
            return out

    if "field" in raw_op and "new" in raw_op:
        return {str(raw_op["field"]): raw_op.get("new")}

    return {k: v for k, v in raw_op.items() if k not in ITEM_OPERATION_META_FIELDS}


def _normalize_item_fields(item_type: str, fields: dict[str, Any]) -> dict[str, Any]:
    normalized: dict[str, Any] = {}
    for key, value in fields.items():
        raw_key = str(key).strip()
        if not raw_key:
            continue
        mapped_key = ITEM_FIELD_ALIASES.get(raw_key, raw_key)
        normalized[mapped_key] = value

    unknown = sorted(set(normalized.keys()) - ITEM_ALLOWED_FIELDS[item_type])
    if unknown:
        raise ValueError(f"Unsupported fields for {item_type}: {', '.join(unknown)}")
    return normalized


def _normalize_item_changes_payload(item_changes: Any) -> dict[str, Any]:
    if item_changes in (None, {}):
        return {"updates": [], "creates": [], "deletes": [], "ignored": [], "meta": {}}
    if not isinstance(item_changes, dict):
        raise ValueError("item_changes must be an object")

    updates: list[dict[str, Any]] = []
    creates: list[dict[str, Any]] = []
    deletes: list[dict[str, Any]] = []
    ignored: list[dict[str, Any]] = []
    meta = item_changes.get("meta")
    normalized_meta = _to_json_compatible(meta) if isinstance(meta, dict) else {}

    update_lists = [item_changes.get("updates"), item_changes.get("update_items"), item_changes.get("modified_items")]
    for bucket in update_lists:
        if not isinstance(bucket, list):
            continue
        for raw in bucket:
            if not isinstance(raw, dict):
                ignored.append({"reason": "update_row_not_object", "row": _to_json_compatible(raw)})
                continue
            item_type = _normalize_item_type(raw.get("item_type") or raw.get("type"))
            item_id = raw.get("id") or raw.get("item_id")
            if item_type is None or item_id in (None, ""):
                ignored.append({"reason": "update_missing_item_type_or_id", "row": _to_json_compatible(raw)})
                continue
            fields = _extract_fields_from_operation(raw)
            if not fields:
                ignored.append({"reason": "update_missing_fields", "row": _to_json_compatible(raw)})
                continue
            normalized_fields = _normalize_item_fields(item_type, fields)
            if not normalized_fields:
                ignored.append({"reason": "update_no_supported_fields", "row": _to_json_compatible(raw)})
                continue
            updates.append(
                {
                    "item_type": item_type,
                    "id": str(item_id),
                    "fields": _to_json_compatible(normalized_fields),
                }
            )

    create_lists = [item_changes.get("creates"), item_changes.get("create_items"), item_changes.get("added_items")]
    for bucket in create_lists:
        if not isinstance(bucket, list):
            continue
        for raw in bucket:
            if not isinstance(raw, dict):
                ignored.append({"reason": "create_row_not_object", "row": _to_json_compatible(raw)})
                continue
            item_type = _normalize_item_type(raw.get("item_type") or raw.get("type"))
            if item_type is None:
                ignored.append({"reason": "create_missing_item_type", "row": _to_json_compatible(raw)})
                continue
            fields = _extract_fields_from_operation(raw)
            if not fields:
                ignored.append({"reason": "create_missing_fields", "row": _to_json_compatible(raw)})
                continue
            normalized_fields = _normalize_item_fields(item_type, fields)
            if not normalized_fields:
                ignored.append({"reason": "create_no_supported_fields", "row": _to_json_compatible(raw)})
                continue
            creates.append(
                {
                    "item_type": item_type,
                    "id": str(raw.get("id") or raw.get("item_id")) if raw.get("id") or raw.get("item_id") else None,
                    "fields": _to_json_compatible(normalized_fields),
                }
            )

    delete_lists = [item_changes.get("deletes"), item_changes.get("delete_items"), item_changes.get("removed_items")]
    for bucket in delete_lists:
        if not isinstance(bucket, list):
            continue
        for raw in bucket:
            if not isinstance(raw, dict):
                ignored.append({"reason": "delete_row_not_object", "row": _to_json_compatible(raw)})
                continue
            item_type = _normalize_item_type(raw.get("item_type") or raw.get("type"))
            item_id = raw.get("id") or raw.get("item_id")
            if item_type is None or item_id in (None, ""):
                ignored.append({"reason": "delete_missing_item_type_or_id", "row": _to_json_compatible(raw)})
                continue
            deletes.append({"item_type": item_type, "id": str(item_id)})

    return {
        "updates": updates,
        "creates": creates,
        "deletes": deletes,
        "ignored": ignored,
        "meta": normalized_meta,
    }


def _normalize_project_actions_payload(project_actions: Any) -> list[dict[str, Any]]:
    if project_actions in (None, []):
        return []
    if not isinstance(project_actions, list):
        raise ValueError("project_actions must be a list")

    normalized: list[dict[str, Any]] = []
    for raw in project_actions:
        if not isinstance(raw, dict):
            raise ValueError("project_actions entries must be objects")
        action = str(raw.get("action") or "").strip().lower()
        if action not in SUPPORTED_PROJECT_ACTIONS:
            raise ValueError(
                "project_actions.action must be one of: "
                + ", ".join(sorted(SUPPORTED_PROJECT_ACTIONS))
            )
        payload = raw.get("payload") or {}
        if not isinstance(payload, dict):
            raise ValueError("project_actions.payload must be an object")
        normalized.append(
            {
                "action": action,
                "payload": _to_json_compatible(payload),
            }
        )
    return normalized


def normalize_proposed_changes(proposed_changes: ChangeSummaryIn) -> dict[str, Any]:
    payload = proposed_changes.dict(exclude_unset=True)
    order_updates = payload.get("order_updates") or {}
    item_changes = payload.get("item_changes") or {}
    project_actions = payload.get("project_actions") or []
    stock_impact = payload.get("stock_impact")

    if not order_updates and not item_changes and not project_actions:
        raise ValueError("proposed_changes must include order_updates, item_changes or project_actions")

    normalized_item_changes = _normalize_item_changes_payload(item_changes)
    normalized_project_actions = _normalize_project_actions_payload(project_actions)
    normalized = {
        "order_updates": _to_json_compatible(order_updates),
        "item_changes": _to_json_compatible(normalized_item_changes),
        "project_actions": _to_json_compatible(normalized_project_actions),
        "stock_impact": _to_json_compatible(stock_impact) if stock_impact is not None else None,
    }
    return normalized


def extract_order_updates(change_summary: dict[str, Any] | None) -> dict[str, Any]:
    summary = change_summary or {}
    updates = dict(summary.get("order_updates") or {})
    unsupported = sorted(set(updates.keys()) - SUPPORTED_ORDER_UPDATE_FIELDS)
    if unsupported:
        raise ValueError(f"Unsupported order_updates fields: {', '.join(unsupported)}")
    return updates


def extract_item_change_operations(change_summary: dict[str, Any] | None) -> dict[str, Any]:
    summary = change_summary or {}
    return _normalize_item_changes_payload(summary.get("item_changes") or {})


def extract_project_action_operations(change_summary: dict[str, Any] | None) -> list[dict[str, Any]]:
    summary = change_summary or {}
    return _normalize_project_actions_payload(summary.get("project_actions") or [])


def extract_stock_impact_config(stock_impact: dict[str, Any] | None) -> dict[str, Any]:
    if stock_impact is None:
        return {
            "enabled": False,
            "mode": "cancel",
            "reason": "CHANGE_ORDER_APPROVE",
            "note": None,
        }
    if not isinstance(stock_impact, dict):
        raise ValueError("stock_impact must be an object")

    enabled_raw = stock_impact.get("enabled")
    enabled = bool(enabled_raw) if enabled_raw is not None else True
    mode = str(stock_impact.get("mode") or stock_impact.get("stock_resolution") or "cancel").strip().lower()
    if mode not in SUPPORTED_STOCK_RESOLUTION_MODES:
        raise ValueError("stock_impact mode must be one of: cancel, allow_negative")

    reason = str(stock_impact.get("reason") or "CHANGE_ORDER_APPROVE").strip() or "CHANGE_ORDER_APPROVE"
    note_raw = stock_impact.get("note")
    note = str(note_raw).strip() if note_raw is not None else None
    return {
        "enabled": enabled,
        "mode": mode,
        "reason": reason,
        "note": note or None,
    }


def _parse_datetime_or_none(value: Any) -> datetime | None:
    return parse_optional_frontend_datetime(
        value,
        field_name="due_date",
        end_of_day_for_date_only=True,
    )


def apply_order_updates(
    db: Session,
    *,
    order: Order,
    order_updates: dict[str, Any],
    performed_by: UUID,
) -> Order:
    changes: list[tuple[str, str | None, str | None]] = []

    if "priority" in order_updates:
        new_priority = order_updates.get("priority")
        if new_priority != order.priority:
            changes.append(("priority_changed", str(order.priority), str(new_priority) if new_priority is not None else None))
            order.priority = new_priority

    if "due_date" in order_updates:
        new_due_date = _parse_datetime_or_none(order_updates.get("due_date"))
        if new_due_date != order.due_date:
            old_val = order.due_date.isoformat() if order.due_date else None
            new_val = new_due_date.isoformat() if new_due_date else None
            changes.append(("due_date_changed", old_val, new_val))
            order.due_date = new_due_date

    if "notes" in order_updates:
        new_notes = order_updates.get("notes")
        if new_notes != order.notes:
            changes.append(("notes_changed", order.notes, new_notes))
            order.notes = new_notes

    db.add(order)
    db.flush()

    for action, old_value, new_value in changes:
        order_crud.add_order_history(
            db,
            order_id=order.id,
            action=action,
            old_value=old_value,
            new_value=new_value,
            performed_by=performed_by,
        )

    return order


def _list_entry_identity(value: dict[str, Any]) -> str | None:
    identity_id = value.get("id")
    if identity_id not in (None, ""):
        return f"id:{identity_id}"
    item_type = value.get("item_type")
    item_id = value.get("item_id")
    variant_key = value.get("variant_key")
    if item_type not in (None, "") and item_id not in (None, ""):
        return f"item:{item_type}:{item_id}:{variant_key or ''}"
    return None


def _build_diff(old: Any, new: Any, *, base_path: str = "") -> dict[str, list[dict[str, Any]]]:
    added: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    modified: list[dict[str, Any]] = []

    def path_join(prefix: str, key: str) -> str:
        return f"{prefix}.{key}" if prefix else key

    def walk(lhs: Any, rhs: Any, path: str) -> None:
        if isinstance(lhs, dict) and isinstance(rhs, dict):
            lhs_keys = set(lhs.keys())
            rhs_keys = set(rhs.keys())
            for key in sorted(lhs_keys - rhs_keys):
                removed.append({"field": path_join(path, str(key)), "old": _to_json_compatible(lhs[key])})
            for key in sorted(rhs_keys - lhs_keys):
                added.append({"field": path_join(path, str(key)), "new": _to_json_compatible(rhs[key])})
            for key in sorted(lhs_keys & rhs_keys):
                walk(lhs[key], rhs[key], path_join(path, str(key)))
            return

        if isinstance(lhs, list) and isinstance(rhs, list):
            lhs_is_mappable = all(isinstance(item, dict) and _list_entry_identity(item) is not None for item in lhs)
            rhs_is_mappable = all(isinstance(item, dict) and _list_entry_identity(item) is not None for item in rhs)
            if lhs_is_mappable and rhs_is_mappable:
                lhs_map = {_list_entry_identity(item): item for item in lhs}
                rhs_map = {_list_entry_identity(item): item for item in rhs}
                lhs_keys = set(lhs_map.keys())
                rhs_keys = set(rhs_map.keys())

                for key in sorted(lhs_keys - rhs_keys):
                    entry_path = f"{path}[{key}]" if path else f"[{key}]"
                    removed.append({"field": entry_path, "old": _to_json_compatible(lhs_map[key])})
                for key in sorted(rhs_keys - lhs_keys):
                    entry_path = f"{path}[{key}]" if path else f"[{key}]"
                    added.append({"field": entry_path, "new": _to_json_compatible(rhs_map[key])})
                for key in sorted(lhs_keys & rhs_keys):
                    entry_path = f"{path}[{key}]" if path else f"[{key}]"
                    walk(lhs_map[key], rhs_map[key], entry_path)
                return

            if lhs != rhs:
                modified.append(
                    {
                        "field": path or "root",
                        "old": _to_json_compatible(lhs),
                        "new": _to_json_compatible(rhs),
                    }
                )
            return

        if lhs != rhs:
            modified.append(
                {
                    "field": path or "root",
                    "old": _to_json_compatible(lhs),
                    "new": _to_json_compatible(rhs),
                }
            )

    walk(old, new, base_path)
    return {
        "added_fields": added,
        "removed_fields": removed,
        "modified_fields": modified,
    }


def build_version_compare(
    *,
    from_snapshot_data: dict[str, Any],
    to_snapshot_data: dict[str, Any],
    from_items_snapshot: dict[str, Any],
    to_items_snapshot: dict[str, Any],
    from_pricing_snapshot: dict[str, Any] | None,
    to_pricing_snapshot: dict[str, Any] | None,
) -> dict[str, Any]:
    return {
        "snapshot_data": _build_diff(from_snapshot_data or {}, to_snapshot_data or {}),
        "items_snapshot": _build_diff(from_items_snapshot or {}, to_items_snapshot or {}),
        "pricing_snapshot": _build_diff(from_pricing_snapshot or {}, to_pricing_snapshot or {}),
    }
