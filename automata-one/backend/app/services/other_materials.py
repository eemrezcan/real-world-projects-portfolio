from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Optional
from uuid import UUID

from sqlalchemy.orm import Session

from app.models.other_material_variant import OtherMaterialVariant


VALID_SATIS_TURLERI = {"adet", "olcu"}
VALID_OPTIMIZASYON_TURLERI = {"bfd_material", "toplam_mm_min_adet"}
LEGACY_OPTIMIZASYON_TURU_ALIASES = {"ffd_material": "bfd_material"}


@dataclass(frozen=True)
class OtherMaterialMode:
    varyantli: bool
    satis_turu: str
    optimizasyon_turu: Optional[str]

    @property
    def uses_variant_stock(self) -> bool:
        return self.varyantli

    @property
    def uses_other_material_optimization(self) -> bool:
        return self.varyantli and self.optimizasyon_turu is not None

    @property
    def requires_variant_key(self) -> bool:
        return self.varyantli


def normalize_other_material_variant_key(value: object) -> str:
    cleaned = str(value or "").strip()
    if not cleaned:
        return ""
    try:
        numeric = Decimal(cleaned)
    except Exception:
        return cleaned
    if numeric == numeric.to_integral_value():
        return str(int(numeric))
    return cleaned


def list_valid_other_material_optimization_types() -> tuple[str, ...]:
    return tuple(sorted(VALID_OPTIMIZASYON_TURLERI))


def normalize_other_material_optimization_type(
    value: object,
    *,
    allow_legacy_alias: bool = True,
) -> Optional[str]:
    normalized = str(value or "").strip().lower() or None
    if normalized is None:
        return None
    if allow_legacy_alias:
        normalized = LEGACY_OPTIMIZASYON_TURU_ALIASES.get(normalized, normalized)
    if normalized not in VALID_OPTIMIZASYON_TURLERI:
        raise ValueError(
            f"optimizasyon_turu must be one of: {', '.join(list_valid_other_material_optimization_types())}"
        )
    return normalized


def _normalize_birim_to_satis_turu(birim: object) -> str:
    normalized = str(birim or "").strip().upper()
    if normalized in {"M", "KG", "M2"}:
        return "olcu"
    return "adet"


def resolve_other_material_mode_from_values(
    *,
    varyantli: object = None,
    satis_turu: object = None,
    optimizasyon_turu: object = None,
    birim: object = None,
    strict: bool = False,
) -> OtherMaterialMode:
    normalized_varyantli = bool(varyantli) if varyantli is not None else False
    normalized_satis_turu = str(satis_turu or "").strip().lower()
    if not normalized_satis_turu:
        normalized_satis_turu = _normalize_birim_to_satis_turu(birim)

    if normalized_satis_turu not in VALID_SATIS_TURLERI:
        raise ValueError("satis_turu must be one of: adet, olcu")

    normalized_optimizasyon_turu = normalize_other_material_optimization_type(
        optimizasyon_turu,
        allow_legacy_alias=not strict,
    )

    optimization_allowed = normalized_varyantli
    if not optimization_allowed:
        if normalized_optimizasyon_turu is not None and strict:
            raise ValueError("optimizasyon_turu can only be set when varyantli=true")
        if strict:
            normalized_optimizasyon_turu = None

    return OtherMaterialMode(
        varyantli=normalized_varyantli,
        satis_turu=normalized_satis_turu,
        optimizasyon_turu=normalized_optimizasyon_turu,
    )


def resolve_other_material_mode(material: object, *, strict: bool = False) -> OtherMaterialMode:
    return resolve_other_material_mode_from_values(
        varyantli=getattr(material, "varyantli", None),
        satis_turu=getattr(material, "satis_turu", None),
        optimizasyon_turu=getattr(material, "optimizasyon_turu", None),
        birim=getattr(material, "birim", None),
        strict=strict,
    )


def hydrate_other_material_mode(material: object) -> object:
    if material is None:
        return None
    mode = resolve_other_material_mode(material)
    setattr(material, "varyantli", mode.varyantli)
    setattr(material, "satis_turu", mode.satis_turu)
    setattr(material, "optimizasyon_turu", mode.optimizasyon_turu)
    return material


def inventory_uom_for_other_material(mode: OtherMaterialMode, *, birim: object) -> str:
    if mode.uses_variant_stock:
        return "ADET"
    raw = str(birim or "ADET").strip().upper()
    if raw in {"ADET", "M", "KG", "M2"}:
        return raw
    return "ADET"


def get_active_other_material_variant(
    db: Session,
    *,
    material_id: UUID,
    variant_key: object,
) -> OtherMaterialVariant | None:
    normalized_key = normalize_other_material_variant_key(variant_key)
    if not normalized_key:
        return None

    rows = (
        db.query(OtherMaterialVariant)
        .filter(
            OtherMaterialVariant.material_id == material_id,
            OtherMaterialVariant.is_active == True,  # noqa: E712
        )
        .all()
    )
    for row in rows:
        if normalize_other_material_variant_key(row.length_mm) == normalized_key:
            return row
    return None


def get_default_active_other_material_variant(
    db: Session,
    *,
    material_id: UUID,
) -> OtherMaterialVariant | None:
    return (
        db.query(OtherMaterialVariant)
        .filter(
            OtherMaterialVariant.material_id == material_id,
            OtherMaterialVariant.is_active == True,  # noqa: E712
        )
        .order_by(OtherMaterialVariant.length_mm.asc(), OtherMaterialVariant.id.asc())
        .first()
    )


def list_active_other_material_variant_keys(
    db: Session,
    *,
    material_id: UUID,
) -> list[str]:
    rows = (
        db.query(OtherMaterialVariant.length_mm)
        .filter(
            OtherMaterialVariant.material_id == material_id,
            OtherMaterialVariant.is_active == True,  # noqa: E712
        )
        .order_by(OtherMaterialVariant.length_mm.asc())
        .all()
    )
    out: list[str] = []
    seen: set[str] = set()
    for (length_mm,) in rows:
        key = normalize_other_material_variant_key(length_mm)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(key)
    return out
