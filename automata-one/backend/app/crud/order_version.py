from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import desc
from sqlalchemy.inspection import inspect as sa_inspect
from sqlalchemy.orm import Session, selectinload

from app.crud import order as order_crud
from app.crud import cart_product as project_product_crud
from app.models.app_user import AppUser
from app.models.order import Order
from app.models.order_version import OrderVersion
from app.models.cart import (
    Cart,
    CartSystem,
)
from app.models.order_pricing_snapshot import OrderPricingSnapshot
from app.models.cart_profile_deduction import CartProfileDeduction
from app.services import change_order as change_order_service


LINEAGE_MANIFEST_VERSION = 2
LEGACY_LINEAGE_MANIFEST_VERSION = 1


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


def _row_to_dict(row: Any) -> dict[str, Any]:
    mapper = sa_inspect(row.__class__)
    out: dict[str, Any] = {}
    for attr in mapper.column_attrs:
        key = attr.key
        out[key] = _to_json_compatible(getattr(row, key))
    return out


def build_empty_lineage_manifest() -> dict[str, Any]:
    return {
        "manifest_version": LINEAGE_MANIFEST_VERSION,
        "system_rows": [],
    }


def _snapshot_order_data(order: Order) -> dict[str, Any]:
    return _row_to_dict(order)


def _stringify_optional(value: Any) -> str | None:
    if value in (None, ""):
        return None
    text = str(value).strip()
    return text or None


def _stringify_list(values: Any) -> list[str]:
    if values in (None, ""):
        return []
    if isinstance(values, (list, tuple, set)):
        raw_values = values
    else:
        raw_values = [values]
    normalized: list[str] = []
    for value in raw_values:
        item = _stringify_optional(value)
        if item is not None:
            normalized.append(item)
    return normalized


def _normalize_lineage_manifest_row(
    row: Any,
    *,
    legacy_fallback: bool,
) -> dict[str, Any]:
    if isinstance(row, dict):
        getter = row.get
    else:
        getter = lambda key, default=None: getattr(row, key, default)

    effective_target = _stringify_optional(
        getter("effective_cart_selection_target_lineage_node_id")
    )
    if effective_target is None and legacy_fallback:
        effective_target = _stringify_optional(getter("lineage_node_id"))

    ancestor_context = _stringify_list(getter("ancestor_context_lineage_node_ids"))
    if not ancestor_context and legacy_fallback:
        legacy_parent = _stringify_optional(getter("parent_lineage_node_id"))
        if legacy_parent is not None:
            ancestor_context = [legacy_parent]

    return {
        "cart_system_id": _stringify_optional(getter("cart_system_id")),
        "effective_cart_selection_target_lineage_node_id": effective_target,
        "ancestor_context_lineage_node_ids": ancestor_context,
        "same_source_group_id": _stringify_optional(getter("same_source_group_id")),
        "source_kind": str(getter("source_kind", "local") or "local"),
    }


def build_lineage_manifest(project_systems: list[CartSystem]) -> dict[str, Any]:
    system_rows = [
        _normalize_lineage_manifest_row(row, legacy_fallback=False)
        for row in sorted(project_systems, key=lambda current: str(getattr(current, "id", "")))
    ]
    if not system_rows:
        return build_empty_lineage_manifest()
    return {
        "manifest_version": LINEAGE_MANIFEST_VERSION,
        "system_rows": system_rows,
    }


def build_lineage_manifest_for_project(db: Session, *, cart_id: UUID) -> dict[str, Any]:
    rows = (
        db.query(CartSystem)
        .filter(CartSystem.cart_id == cart_id)
        .all()
    )
    return build_lineage_manifest(rows)


def normalize_lineage_manifest(raw_manifest: Any) -> dict[str, Any]:
    if isinstance(raw_manifest, dict):
        raw_rows = raw_manifest.get("system_rows")
        if isinstance(raw_rows, list):
            try:
                manifest_version = int(raw_manifest.get("manifest_version") or LINEAGE_MANIFEST_VERSION)
            except (TypeError, ValueError):
                manifest_version = LINEAGE_MANIFEST_VERSION
            return {
                "manifest_version": manifest_version,
                "system_rows": [
                    _normalize_lineage_manifest_row(row, legacy_fallback=False)
                    for row in raw_rows
                    if isinstance(row, dict)
                ],
            }
        return build_empty_lineage_manifest()

    if isinstance(raw_manifest, list):
        return {
            "manifest_version": LEGACY_LINEAGE_MANIFEST_VERSION,
            "system_rows": [
                _normalize_lineage_manifest_row(row, legacy_fallback=True)
                for row in raw_manifest
                if isinstance(row, dict)
            ],
        }

    return {
        "manifest_version": LEGACY_LINEAGE_MANIFEST_VERSION,
        "system_rows": [],
    }


def build_legacy_snapshot_version_id(*, order_version_id: UUID | None) -> str | None:
    if order_version_id is None:
        return None
    normalized = str(order_version_id).replace("-", "")
    if not normalized:
        return None
    return f"osv_legacy_{normalized[:12]}"


def _snapshot_items_data(db: Session, *, cart_id: UUID) -> dict[str, Any]:
    cart = (
        db.query(Cart)
        .populate_existing()
        .options(
            selectinload(Cart.systems).selectinload(CartSystem.profiles),
            selectinload(Cart.systems).selectinload(CartSystem.glasses),
            selectinload(Cart.systems).selectinload(CartSystem.materials),
            selectinload(Cart.systems).selectinload(CartSystem.remotes),
        )
        .filter(Cart.id == cart_id)
        .first()
    )
    if cart is None:
        return {
            "systems": [],
            "products": [],
            "extra_materials": [],
            "extra_profiles": [],
            "extra_glasses": [],
            "extra_remotes": [],
            "profile_deductions": [],
        }

    systems_out: list[dict[str, Any]] = []
    for system in sorted(cart.systems, key=lambda x: str(x.id)):
        system_row: dict[str, Any] = _row_to_dict(system)
        system_row["profiles"] = [
            _row_to_dict(row) for row in sorted(system.profiles, key=lambda x: str(x.id))
        ]
        system_row["glasses"] = [
            _row_to_dict(row) for row in sorted(system.glasses, key=lambda x: str(x.id))
        ]
        system_row["materials"] = [
            _row_to_dict(row) for row in sorted(system.materials, key=lambda x: str(x.id))
        ]
        system_row["remotes"] = [
            _row_to_dict(row) for row in sorted(system.remotes, key=lambda x: str(x.id))
        ]
        systems_out.append(system_row)

    profile_deductions = (
        db.query(CartProfileDeduction)
        .filter(CartProfileDeduction.cart_id == cart_id)
        .order_by(
            CartProfileDeduction.profile_id.asc(),
            CartProfileDeduction.variant_key.asc(),
            CartProfileDeduction.id.asc(),
        )
        .all()
    )

    def to_rows(rows: list[Any]) -> list[dict[str, Any]]:
        return [_row_to_dict(row) for row in sorted(rows, key=lambda x: str(x.id))]

    product_payload = project_product_crud.get_project_products(db, cart_id)
    products_out = [_to_json_compatible(item.dict()) for item in product_payload.items]
    return {
        "systems": systems_out,
        "products": products_out,
        "extra_materials": [],
        "extra_profiles": [],
        "extra_glasses": [],
        "extra_remotes": [],
        "profile_deductions": to_rows(profile_deductions),
    }


def _snapshot_pricing_data(db: Session, *, order: Order) -> dict[str, Any] | None:
    if order.pricing_snapshot_id is None:
        return None
    snapshot = (
        db.query(OrderPricingSnapshot)
        .filter(OrderPricingSnapshot.id == order.pricing_snapshot_id)
        .first()
    )
    if snapshot is None:
        return None
    return _row_to_dict(snapshot)


def _build_snapshot_boundary_data(
    *,
    snapshot_data: dict[str, Any],
    source_cart_revision: int | None,
    snapshot_version_id: str | None,
    client_request_id: str | None,
) -> tuple[dict[str, Any], str]:
    payload = dict(snapshot_data)
    effective_snapshot_version_id = str(snapshot_version_id or f"osv_{uuid4().hex[:12]}")
    payload["snapshot_version_id"] = effective_snapshot_version_id
    if source_cart_revision is not None:
        payload["source_cart_revision"] = max(int(source_cart_revision), 0)
    if client_request_id:
        payload["client_request_id"] = client_request_id
    return payload, effective_snapshot_version_id


def _resolve_snapshot_version_id(
    order_version: OrderVersion | None,
    *,
    read_snapshot_data: bool = False,
    allow_generated_fallback: bool = False,
) -> str | None:
    if order_version is None:
        return None
    snapshot_version_id = _stringify_optional(getattr(order_version, "snapshot_version_id", None))
    if snapshot_version_id is None and read_snapshot_data:
        snapshot_data = getattr(order_version, "snapshot_data", None) or {}
        snapshot_version_id = _stringify_optional(snapshot_data.get("snapshot_version_id"))
    if snapshot_version_id is None and allow_generated_fallback:
        snapshot_version_id = build_legacy_snapshot_version_id(
            order_version_id=getattr(order_version, "id", None),
        )
    return snapshot_version_id


def ensure_snapshot_version_fields(
    order_version: OrderVersion | None,
    *,
    read_snapshot_data: bool = False,
    allow_generated_fallback: bool = False,
) -> str | None:
    snapshot_version_id = _resolve_snapshot_version_id(
        order_version,
        read_snapshot_data=read_snapshot_data,
        allow_generated_fallback=allow_generated_fallback,
    )
    if order_version is None or snapshot_version_id is None:
        return None

    if getattr(order_version, "snapshot_version_id", None) != snapshot_version_id:
        setattr(order_version, "snapshot_version_id", snapshot_version_id)

    snapshot_data = dict(getattr(order_version, "snapshot_data", None) or {})
    if snapshot_data.get("snapshot_version_id") != snapshot_version_id:
        snapshot_data["snapshot_version_id"] = snapshot_version_id
        order_version.snapshot_data = snapshot_data

    raw_manifest = getattr(order_version, "lineage_manifest", None)
    if raw_manifest in (None, []):
        normalized_manifest = build_empty_lineage_manifest()
    else:
        normalized_manifest = normalize_lineage_manifest(raw_manifest)
    if getattr(order_version, "lineage_manifest", None) != normalized_manifest:
        order_version.lineage_manifest = normalized_manifest

    return snapshot_version_id


def get_snapshot_version_id(order_version: OrderVersion | None) -> str | None:
    snapshot_version_id = _resolve_snapshot_version_id(order_version)
    if snapshot_version_id is None:
        return None
    if order_version is not None:
        setattr(order_version, "snapshot_version_id", snapshot_version_id)
    return snapshot_version_id


def create_order_version(
    db: Session,
    *,
    order: Order,
    reason: str | None,
    created_by: UUID,
    source_cart_revision: int | None = None,
    snapshot_version_id: str | None = None,
    client_request_id: str | None = None,
) -> OrderVersion:
    locked_order = (
        db.query(Order)
        .filter(Order.id == order.id)
        .with_for_update()
        .first()
    )
    if locked_order is None:
        raise ValueError("Order not found")

    version_number = int(locked_order.current_version or 1)
    snapshot_data, effective_snapshot_version_id = _build_snapshot_boundary_data(
        snapshot_data=_snapshot_order_data(locked_order),
        source_cart_revision=source_cart_revision,
        snapshot_version_id=snapshot_version_id,
        client_request_id=client_request_id,
    )
    row = OrderVersion(
        order_id=locked_order.id,
        version_number=version_number,
        snapshot_version_id=effective_snapshot_version_id,
        snapshot_data=snapshot_data,
        items_snapshot=_snapshot_items_data(db, cart_id=locked_order.cart_id),
        pricing_snapshot=_snapshot_pricing_data(db, order=locked_order),
        lineage_manifest=build_lineage_manifest_for_project(db, cart_id=locked_order.cart_id),
        reason=reason,
        created_by=created_by,
    )
    db.add(row)
    db.flush()
    setattr(row, "snapshot_version_id", effective_snapshot_version_id)

    locked_order.current_version = version_number + 1
    db.add(locked_order)
    db.flush()

    order_crud.add_order_history(
        db,
        order_id=locked_order.id,
        action="version_created",
        old_value=None,
        new_value=str(version_number),
        details={"version_number": version_number, "reason": reason},
        performed_by=created_by,
    )
    return row


def ensure_baseline_order_version(
    db: Session,
    *,
    order: Order,
    created_by: UUID,
    reason: str = "project_approval_baseline",
    source_cart_revision: int | None = None,
    client_request_id: str | None = None,
) -> OrderVersion:
    existing = (
        db.query(OrderVersion)
        .filter(
            OrderVersion.order_id == order.id,
            OrderVersion.version_number == 1,
        )
        .first()
    )
    if existing is not None:
        snapshot_data, effective_snapshot_version_id = _build_snapshot_boundary_data(
            snapshot_data=dict(existing.snapshot_data or {}),
            source_cart_revision=source_cart_revision,
            snapshot_version_id=get_snapshot_version_id(existing),
            client_request_id=client_request_id,
        )
        existing.snapshot_version_id = effective_snapshot_version_id
        existing.snapshot_data = snapshot_data
        ensure_snapshot_version_fields(existing)
        db.add(existing)
        db.flush()
        setattr(existing, "snapshot_version_id", effective_snapshot_version_id)
        return existing
    return create_order_version(
        db,
        order=order,
        reason=reason,
        created_by=created_by,
        source_cart_revision=source_cart_revision,
        client_request_id=client_request_id,
    )


def get_baseline_order_version(
    db: Session,
    *,
    order_id: UUID,
) -> OrderVersion | None:
    row = (
        db.query(OrderVersion)
        .filter(
            OrderVersion.order_id == order_id,
            OrderVersion.version_number == 1,
        )
        .first()
    )
    if row is None:
        return None
    get_snapshot_version_id(row)
    return row


def get_order_version_by_snapshot_version_id(
    db: Session,
    *,
    order_id: UUID,
    snapshot_version_id: str,
) -> OrderVersion | None:
    target = str(snapshot_version_id or "").strip()
    if not target:
        return None

    row = (
        db.query(OrderVersion)
        .filter(
            OrderVersion.order_id == order_id,
            OrderVersion.snapshot_version_id == target,
        )
        .order_by(OrderVersion.version_number.asc(), OrderVersion.created_at.asc())
        .first()
    )
    return row


def get_order_versions_page(
    db: Session,
    *,
    order_id: UUID,
    page: int = 1,
    limit: int = 50,
) -> tuple[list[OrderVersion], int]:
    query = (
        db.query(OrderVersion, AppUser.name.label("creator_name"))
        .outerjoin(AppUser, AppUser.id == OrderVersion.created_by)
        .filter(OrderVersion.order_id == order_id)
    )

    total = query.order_by(None).count()
    rows = (
        query.order_by(desc(OrderVersion.version_number), desc(OrderVersion.created_at), desc(OrderVersion.id))
        .offset((page - 1) * limit)
        .limit(limit)
        .all()
    )

    items: list[OrderVersion] = []
    for row, creator_name in rows:
        setattr(row, "creator_name", creator_name)
        get_snapshot_version_id(row)
        items.append(row)
    return items, total


def get_order_version_by_number(
    db: Session,
    *,
    order_id: UUID,
    version_number: int,
) -> OrderVersion | None:
    row = (
        db.query(OrderVersion, AppUser.name.label("creator_name"))
        .outerjoin(AppUser, AppUser.id == OrderVersion.created_by)
        .filter(
            OrderVersion.order_id == order_id,
            OrderVersion.version_number == version_number,
        )
        .first()
    )
    if row is None:
        return None
    order_version, creator_name = row
    setattr(order_version, "creator_name", creator_name)
    get_snapshot_version_id(order_version)
    return order_version


def compare_versions(
    db: Session,
    *,
    order_id: UUID,
    from_version: int,
    to_version: int,
) -> dict[str, Any]:
    from_row = get_order_version_by_number(
        db,
        order_id=order_id,
        version_number=from_version,
    )
    to_row = get_order_version_by_number(
        db,
        order_id=order_id,
        version_number=to_version,
    )
    if from_row is None or to_row is None:
        raise ValueError("Version not found")

    return change_order_service.build_version_compare(
        from_snapshot_data=from_row.snapshot_data or {},
        to_snapshot_data=to_row.snapshot_data or {},
        from_items_snapshot=from_row.items_snapshot or {},
        to_items_snapshot=to_row.items_snapshot or {},
        from_pricing_snapshot=from_row.pricing_snapshot,
        to_pricing_snapshot=to_row.pricing_snapshot,
    )
