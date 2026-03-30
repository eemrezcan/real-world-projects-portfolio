from __future__ import annotations

from collections import defaultdict
from decimal import Decimal
from hashlib import sha256
import json
from typing import Any, Dict, List, Optional
from uuid import UUID

from fastapi.encoders import jsonable_encoder
from sqlalchemy.orm import Session

from app.crud.cart import (
    _get_active_optimizable_material_specs,
    _get_active_project_profile_id_set,
    get_project_optimization_requirement_flags,
    validate_project_optimization_sections,
)
from app.models.app_user import AppUser
from app.models.bulk_optimization import BulkOptimization
from app.models.cart import Cart
from app.models.cart_folder import CartFolder
from app.models.cart_optimization import CartOptimization
from app.schemas.bulk_optimization import BulkOptimizationSaveIn
from app.schemas.inventory import ProfileDeductionIn
from app.schemas.cart import OptimizationDeductionIn
from app.services.inventory import reconcile_project_inventory
from app.services.optimization_contract import extract_other_material_engine_key


BULK_CONTENT_PIN_VERSION = 1


def _dedupe_project_ids(values: List[UUID]) -> List[UUID]:
    seen: set[UUID] = set()
    out: List[UUID] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        out.append(value)
    return out


def _normalize_text(value: object) -> str:
    return str(value or "").strip()


def _extract_project_rows(deductions: List[dict], cart_id: UUID) -> tuple[List[dict], List[dict]]:
    profile_rows: List[dict] = []
    material_rows: List[dict] = []
    for raw in deductions:
        try:
            row_project_id = UUID(str(raw.get("cart_id")))
        except Exception:
            continue
        if row_project_id != cart_id:
            continue
        item_type = _normalize_text(raw.get("item_type")).lower()
        if item_type == "profile":
            profile_rows.append(raw)
        elif item_type == "other_material":
            material_rows.append(raw)
    return profile_rows, material_rows


def _normalize_number(value: object) -> int | float | str:
    try:
        decimal_value = Decimal(str(value))
    except Exception:
        return str(value).strip()
    if decimal_value == decimal_value.to_integral_value():
        return int(decimal_value)
    return float(decimal_value.normalize())


def _stable_json(value: object) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _canonicalize_value(value: object) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (int, float, Decimal)):
        return _normalize_number(value)
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict):
        normalized = {
            str(key).strip(): _canonicalize_value(raw_value)
            for key, raw_value in value.items()
        }
        return {key: normalized[key] for key in sorted(normalized.keys())}
    if isinstance(value, (list, tuple, set)):
        items = [_canonicalize_value(item) for item in value]
        return sorted(items, key=_stable_json)
    return str(value)


def _build_project_optimization_pin_snapshot(db: Session, *, cart_id: UUID) -> dict[str, Any]:
    rows = (
        db.query(CartOptimization)
        .filter(CartOptimization.cart_id == cart_id)
        .all()
    )
    rows_by_type = {str(row.optimization_type): row for row in rows}
    snapshot: dict[str, Any] = {}

    for optimization_type in ("profile", "other_material"):
        row = rows_by_type.get(optimization_type)
        snapshot[optimization_type] = {
            "status": str(getattr(row, "status", None) or "none"),
            "deductions": _canonicalize_value(getattr(row, "deductions", None) or []),
            "engine_snapshot": (
                _canonicalize_value(getattr(row, "engine_snapshot", None))
                if isinstance(getattr(row, "engine_snapshot", None), dict)
                else None
            ),
        }

    return snapshot


def _build_project_content_pin(db: Session, *, cart_id: UUID) -> dict[str, Any]:
    cart = db.query(Cart).filter(Cart.id == cart_id).first()
    if cart is None:
        raise ValueError("Cart not found")

    active_profile_ids = sorted(str(profile_id) for profile_id in _get_active_project_profile_id_set(db, cart_id))
    active_other_materials = [
        {
            "item_id": str(material_id),
            "uom": str(spec.get("uom") or "").strip().upper(),
            "engine_key": str(spec.get("engine_key") or "").strip().lower(),
        }
        for material_id, spec in sorted(_get_active_optimizable_material_specs(db, cart_id).items(), key=lambda item: str(item[0]))
    ]
    pin_payload = _canonicalize_value(
        {
            "approved_state": not bool(cart.is_teklif),
            "active_profile_ids": active_profile_ids,
            "active_other_materials": active_other_materials,
            "optimizations": _build_project_optimization_pin_snapshot(db, cart_id=cart_id),
        }
    )
    return {
        "cart_id": str(cart_id),
        "content_hash": sha256(_stable_json(pin_payload).encode("utf-8")).hexdigest(),
        "pin_version": BULK_CONTENT_PIN_VERSION,
        "approved_state": not bool(cart.is_teklif),
    }


def _build_project_content_pins(db: Session, *, cart_ids: List[UUID]) -> list[dict[str, Any]]:
    return [
        _build_project_content_pin(db, cart_id=cart_id)
        for cart_id in cart_ids
    ]


def _serialize_bulk_optimization(row: BulkOptimization) -> dict[str, Any]:
    engine_key = extract_other_material_engine_key(
        engine_used=getattr(row, "engine_used", None),
        engine_snapshot=getattr(row, "engine_snapshot", None),
    )
    return {
        "id": row.id,
        "optimization_type": "mixed",
        "engine_key": engine_key,
        "engine_used": engine_key,
        "engine_snapshot": getattr(row, "engine_snapshot", None)
        if isinstance(getattr(row, "engine_snapshot", None), dict)
        else None,
        "status": str(row.status or "current"),
        "results": row.results,
        "deductions": row.deductions,
        "cart_ids": list(row.cart_ids or []),
        "folder_id": row.folder_id,
        "applied_to_stock": bool(getattr(row, "applied_to_stock", False)),
        "optimized_at": row.optimized_at,
        "created_by": row.created_by,
    }


def _validate_bulk_payload(
    db: Session,
    *,
    actor_id: UUID,
    cart_ids: List[UUID],
    folder_id: Optional[UUID],
    deductions: List[dict],
) -> dict[str, Any]:
    if not cart_ids:
        raise ValueError("cart_ids cannot be empty")
    if not deductions:
        raise ValueError("deductions cannot be empty")

    project_rows = db.query(Cart).filter(Cart.id.in_(cart_ids)).all()
    projects_by_id = {row.id: row for row in project_rows}
    missing_projects = [str(pid) for pid in cart_ids if pid not in projects_by_id]
    if missing_projects:
        raise ValueError(f"Cart not found: {', '.join(missing_projects)}")
    unapproved_projects = [str(pid) for pid in cart_ids if bool(projects_by_id[pid].is_teklif)]
    if unapproved_projects:
        raise ValueError(f"Cart is not approved for bulk stock create: {', '.join(unapproved_projects)}")

    if folder_id is not None:
        folder_exists = (
            db.query(CartFolder.id)
            .filter(
                CartFolder.id == folder_id,
                CartFolder.created_by == actor_id,
                CartFolder.is_active == True,  # noqa: E712
            )
            .first()
        )
        if folder_exists is None:
            raise ValueError("Folder not found")

    project_set = set(cart_ids)
    for raw in deductions:
        try:
            row_project_id = UUID(str(raw.get("cart_id")))
            _ = UUID(str(raw.get("item_id")))
        except Exception:
            raise ValueError("Invalid deduction cart_id/item_id")

        if row_project_id not in project_set:
            raise ValueError("Each deduction.cart_id must exist in cart_ids")

        item_type = _normalize_text(raw.get("item_type")).lower()
        if item_type not in {"profile", "other_material"}:
            raise ValueError("item_type must be one of: profile, other_material")

        variant_key = _normalize_text(raw.get("variant_key"))
        if not variant_key:
            raise ValueError("variant_key is required for bulk deductions")

        qty = float(raw.get("qty") or 0)
        if qty <= 0:
            raise ValueError("qty must be positive")

        uom = _normalize_text(raw.get("uom")).upper()
        if not uom:
            raise ValueError("uom is required")
        if item_type == "profile" and uom != "ADET":
            raise ValueError("profile deduction uom must be ADET")

    aggregate_engine_keys: set[str] = set()
    aggregate_material_ids: set[str] = set()
    project_engine_keys: dict[str, list[str]] = {}
    projects_by_engine: dict[str, int] = defaultdict(int)
    other_material_deduction_count = 0

    for cart_id in cart_ids:
        profile_rows, material_rows = _extract_project_rows(deductions, cart_id)
        flags = get_project_optimization_requirement_flags(db, cart_id=cart_id)

        if flags["has_profiles"] and not profile_rows:
            raise ValueError(f"Bulk optimization is missing profile deductions for cart {cart_id}")
        if flags["has_other_material"] and not material_rows:
            raise ValueError(f"Bulk optimization is missing other_material deductions for cart {cart_id}")
        if not profile_rows and not material_rows:
            raise ValueError(f"Bulk optimization does not include any deductions for cart {cart_id}")

        validation = validate_project_optimization_sections(
            db,
            cart_id=cart_id,
            profile_deductions=profile_rows or None,
            other_material_deductions=material_rows or None,
        )

        if material_rows:
            other_material_deduction_count += len(material_rows)

        other_material_meta = validation.get("other_material")
        if other_material_meta:
            snapshot = other_material_meta.get("engine_snapshot") or {}
            engine_keys = [str(value) for value in snapshot.get("engine_keys") or []]
            project_engine_keys[str(cart_id)] = sorted(engine_keys)
            for engine_key in engine_keys:
                aggregate_engine_keys.add(engine_key)
                projects_by_engine[engine_key] += 1
            for material_ids in (snapshot.get("materials_by_engine") or {}).values():
                for material_id in material_ids or []:
                    aggregate_material_ids.add(str(material_id))
        else:
            project_engine_keys[str(cart_id)] = []

    canonical_engine_key = sorted(aggregate_engine_keys)[0] if len(aggregate_engine_keys) == 1 else None
    engine_snapshot: dict[str, Any] = {
        "scope": "bulk_stock",
        "engine_keys": sorted(aggregate_engine_keys),
        "project_count": len(cart_ids),
        "material_count": len(aggregate_material_ids),
        "deduction_count": other_material_deduction_count,
        "project_engine_keys": project_engine_keys,
        "projects_by_engine": {
            engine_key: projects_by_engine[engine_key]
            for engine_key in sorted(projects_by_engine.keys())
        },
    }
    if canonical_engine_key is not None:
        engine_snapshot["engine_key"] = canonical_engine_key

    return {
        "engine_key": canonical_engine_key,
        "engine_snapshot": engine_snapshot,
        "cart_content_pins": _build_project_content_pins(db, cart_ids=cart_ids),
    }


def create_bulk_optimization(
    db: Session,
    *,
    actor: AppUser,
    payload: BulkOptimizationSaveIn,
) -> BulkOptimization:
    deduped_project_ids = _dedupe_project_ids(list(payload.cart_ids or []))
    deductions = [row.dict() for row in (payload.deductions or [])]

    metadata = _validate_bulk_payload(
        db,
        actor_id=actor.id,
        cart_ids=deduped_project_ids,
        folder_id=payload.folder_id,
        deductions=deductions,
    )

    row = BulkOptimization(
        optimization_scope="mixed",
        engine_used=metadata.get("engine_key"),
        engine_snapshot=metadata.get("engine_snapshot"),
        cart_content_pins=jsonable_encoder(metadata.get("cart_content_pins")),
        status="current",
        results=jsonable_encoder(payload.results),
        deductions=jsonable_encoder(deductions),
        cart_ids=deduped_project_ids,
        folder_id=payload.folder_id,
        applied_to_stock=False,
        created_by=actor.id,
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def get_bulk_optimization(
    db: Session,
    *,
    bulk_id: UUID,
    actor: AppUser,
) -> Optional[BulkOptimization]:
    return (
        db.query(BulkOptimization)
        .filter(BulkOptimization.id == bulk_id)
        .first()
    )


def list_bulk_optimizations(
    db: Session,
    *,
    actor: AppUser,
    folder_id: Optional[UUID] = None,
) -> List[BulkOptimization]:
    q = db.query(BulkOptimization)
    if folder_id is not None:
        q = q.filter(BulkOptimization.folder_id == folder_id)
    return q.order_by(BulkOptimization.optimized_at.desc()).all()


def serialize_bulk_optimization(row: BulkOptimization) -> dict[str, Any]:
    return _serialize_bulk_optimization(row)


def apply_bulk_optimization_to_stock(
    db: Session,
    *,
    bulk_id: UUID,
    actor: AppUser,
) -> dict:
    bulk = get_bulk_optimization(db, bulk_id=bulk_id, actor=actor)
    if bulk is None:
        raise ValueError("Bulk optimization not found")
    if bool(bulk.applied_to_stock):
        raise ValueError("Bulk optimization already applied to stock")

    cart_ids = list(bulk.cart_ids or [])
    raw_deductions = list(bulk.deductions or [])
    raw_pins = getattr(bulk, "cart_content_pins", None)
    enforce_pins = isinstance(raw_pins, list)
    pins_by_project: dict[UUID, dict[str, Any]] = {}
    if enforce_pins:
        for raw_pin in raw_pins:
            if not isinstance(raw_pin, dict):
                continue
            try:
                pinned_project_id = UUID(str(raw_pin.get("cart_id")))
            except Exception:
                continue
            pins_by_project[pinned_project_id] = raw_pin

    applied_cart_ids: List[UUID] = []
    failed: List[dict] = []

    for cart_id in cart_ids:
        try:
            cart = db.query(Cart).filter(Cart.id == cart_id).first()
            if cart is None:
                raise ValueError("Cart not found")
            if bool(cart.is_teklif):
                raise ValueError("Cart is not approved for bulk stock apply")

            if enforce_pins:
                pinned = pins_by_project.get(cart_id)
                try:
                    pin_version = int((pinned or {}).get("pin_version") or 0)
                except Exception:
                    pin_version = 0
                if pinned is None or pin_version != BULK_CONTENT_PIN_VERSION:
                    raise ValueError("Bulk optimization pin does not match current cart content")
                current_pin = _build_project_content_pin(db, cart_id=cart_id)
                if str(pinned.get("content_hash") or "") != current_pin["content_hash"]:
                    raise ValueError("Bulk optimization pin does not match current cart content")

            profile_rows, material_rows = _extract_project_rows(raw_deductions, cart_id)
            if not profile_rows and not material_rows:
                raise ValueError("Cart deductions are missing for bulk apply")

            profile_deductions = [
                ProfileDeductionIn(
                    profile_id=UUID(str(row.get("item_id"))),
                    variant_key=_normalize_text(row.get("variant_key")),
                    qty=int(float(row.get("qty"))),
                )
                for row in profile_rows
            ]
            material_deductions = [
                OptimizationDeductionIn(
                    item_type="other_material",
                    item_id=UUID(str(row.get("item_id"))),
                    variant_key=_normalize_text(row.get("variant_key")),
                    qty=float(row.get("qty")),
                    uom=_normalize_text(row.get("uom")).upper(),
                )
                for row in material_rows
            ]

            reconcile_project_inventory(
                db,
                cart_id=cart_id,
                actor=actor,
                stock_resolution="allow_negative",
                profile_deductions=profile_deductions or None,
                other_material_deductions=material_deductions or None,
                persist_optimization_state=False,
                snapshot_source=f"bulk_optimization:{bulk_id}",
            )
            applied_cart_ids.append(cart_id)
        except Exception as exc:
            db.rollback()
            failed.append({"cart_id": cart_id, "reason": str(exc)})

    if not failed and cart_ids:
        latest = get_bulk_optimization(db, bulk_id=bulk_id, actor=actor)
        if latest is not None:
            latest.applied_to_stock = True
            db.commit()
            db.refresh(latest)
            bulk = latest

    return {
        "bulk_id": bulk.id,
        "total_projects": len(cart_ids),
        "applied_count": len(applied_cart_ids),
        "failed_count": len(failed),
        "applied_to_stock": bool(getattr(bulk, "applied_to_stock", False)),
        "applied_cart_ids": applied_cart_ids,
        "failed": failed,
    }
