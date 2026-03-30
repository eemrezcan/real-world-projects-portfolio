from __future__ import annotations

from typing import Any, Optional
from uuid import UUID

from app.services.other_materials import normalize_other_material_optimization_type


def normalize_other_material_engine_key(value: object) -> str:
    normalized = normalize_other_material_optimization_type(value, allow_legacy_alias=False)
    if normalized is None:
        raise ValueError("other_material.engine_key is required")
    return normalized


def build_profile_engine_snapshot(
    *,
    source: str,
    deductions: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "selection_allowed": False,
        "source": source,
        "deduction_count": len(deductions),
    }


def resolve_other_material_engine_metadata(
    *,
    requested_engine_key: object = None,
    material_engine_by_id: dict[UUID, Optional[str]],
    deductions: list[dict[str, Any]],
) -> tuple[Optional[str], dict[str, Any]]:
    requested: Optional[str] = None
    if requested_engine_key not in (None, ""):
        requested = normalize_other_material_engine_key(requested_engine_key)

    material_ids: list[UUID] = []
    materials_by_engine: dict[str, list[str]] = {}

    for raw in deductions:
        try:
            material_id = UUID(str(raw.get("item_id")))
        except Exception:
            continue
        engine_key = material_engine_by_id.get(material_id)
        if not engine_key:
            continue
        material_ids.append(material_id)
        materials_by_engine.setdefault(engine_key, [])
        material_id_str = str(material_id)
        if material_id_str not in materials_by_engine[engine_key]:
            materials_by_engine[engine_key].append(material_id_str)

    engine_keys = sorted(materials_by_engine.keys())
    if not engine_keys:
        raise ValueError("Other material optimization deductions do not reference active engine-enabled materials.")

    if requested is not None and requested not in engine_keys:
        raise ValueError(
            "other_material.engine_key does not match the engine_key defined on the optimized cart materials"
        )

    canonical_engine_key = requested or (engine_keys[0] if len(engine_keys) == 1 else None)

    snapshot: dict[str, Any] = {
        "engine_keys": engine_keys,
        "deduction_count": len(deductions),
        "material_count": len({str(material_id) for material_id in material_ids}),
        "materials_by_engine": {
            engine_key: sorted(material_ids)
            for engine_key, material_ids in sorted(materials_by_engine.items(), key=lambda item: item[0])
        },
    }
    if canonical_engine_key is not None:
        snapshot["engine_key"] = canonical_engine_key
    if requested is not None:
        snapshot["requested_engine_key"] = requested

    return canonical_engine_key, snapshot


def extract_other_material_engine_key(
    *,
    engine_used: object,
    engine_snapshot: object,
) -> Optional[str]:
    if isinstance(engine_snapshot, dict):
        snapshot_engine_key = engine_snapshot.get("engine_key")
        if snapshot_engine_key not in (None, ""):
            try:
                return normalize_other_material_engine_key(snapshot_engine_key)
            except ValueError:
                pass

    if engine_used in (None, ""):
        return None
    try:
        return normalize_other_material_optimization_type(engine_used, allow_legacy_alias=True)
    except ValueError:
        return None


def serialize_optimization_detail(
    *,
    optimization_type: str,
    status: object,
    optimized_at: object,
    deductions: object,
    results: object,
    engine_used: object,
    engine_snapshot: object,
) -> dict[str, Any]:
    engine_key = None
    legacy_engine_used = None
    normalized_snapshot = engine_snapshot if isinstance(engine_snapshot, dict) else None
    normalized_results = results if isinstance(results, dict) else None

    if optimization_type == "other_material":
        engine_key = extract_other_material_engine_key(
            engine_used=engine_used,
            engine_snapshot=engine_snapshot,
        )
        legacy_engine_used = engine_key

    payload = {
        "status": str(status or "none"),
        "engine_key": engine_key,
        "engine_used": legacy_engine_used,
        "engine_snapshot": normalized_snapshot,
        "optimized_at": optimized_at,
        "deductions": deductions,
        "results": normalized_results,
    }

    if optimization_type == "remote":
        payload.update(
            {
                "plan": list((normalized_results or {}).get("plan") or []),
                "total_system_count": (normalized_results or {}).get("total_system_count"),
                "total_remotes": (normalized_results or {}).get("total_remotes"),
                "total_price": (normalized_results or {}).get("total_price"),
            }
        )

    return payload
