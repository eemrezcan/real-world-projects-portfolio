from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.other_material import OtherMaterial
from app.models.other_material_variant import OtherMaterialVariant


def get_variants_by_material(
    db: Session,
    material_id: UUID,
    *,
    only_active: bool = True,
) -> list[OtherMaterialVariant]:
    query = db.query(OtherMaterialVariant).filter(OtherMaterialVariant.material_id == material_id)
    if only_active:
        query = query.filter(OtherMaterialVariant.is_active == True)  # noqa: E712
    return query.order_by(OtherMaterialVariant.length_mm.asc()).all()


def upsert_variants(db: Session, material_id: UUID, variants: list[dict[str, Any]]) -> list[OtherMaterialVariant]:
    existing_rows = (
        db.query(OtherMaterialVariant)
        .filter(OtherMaterialVariant.material_id == material_id)
        .all()
    )
    existing_by_length = {
        int(row.length_mm): row
        for row in existing_rows
    }
    # Keep all variant state changes on ORM instances so repeated reads in the
    # same session cannot leave rows inactive because of stale identity map state.
    for row in existing_rows:
        row.is_active = False

    out: list[OtherMaterialVariant] = []
    for row in variants:
        length_mm = int(row["length_mm"])
        existing = existing_by_length.get(length_mm)

        if existing is None:
            existing = OtherMaterialVariant(material_id=material_id, length_mm=length_mm)
            db.add(existing)
            existing_by_length[length_mm] = existing

        existing.label = row.get("label")
        existing.unit_price_override = row.get("unit_price_override")
        existing.is_active = True
        out.append(existing)

    db.flush()
    return sorted(out, key=lambda x: int(x.length_mm))


def resolve_variant_price(material: OtherMaterial, variant: OtherMaterialVariant) -> Decimal:
    if variant.unit_price_override is not None:
        return Decimal(str(variant.unit_price_override))

    if material.unit_price is None:
        return Decimal("0")

    length_m = Decimal(str(variant.length_mm)) / Decimal("1000")
    return length_m * Decimal(str(material.unit_price))
