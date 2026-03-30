from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional

from .base import BaseMaterialStrategy, MaterialRequirement


def _normalize_uom(birim: str) -> str:
    raw = (birim or "ADET").upper()
    if raw in {"ADET", "M", "KG"}:
        return raw
    return "ADET"


class OptimizasyonluStrategy(BaseMaterialStrategy):
    """Optimization result is expected from frontend and only validated in backend."""

    def calculate_requirement(
        self,
        *,
        count: int,
        cut_length_mm: Optional[Decimal],
        birim: str,
        birim_agirlik: Decimal,
        variants: Optional[list[dict[str, Any]]] = None,
    ) -> MaterialRequirement:
        normalized_uom = _normalize_uom(birim)
        count_decimal = Decimal(int(count or 0))
        if normalized_uom == "M":
            length_mm = Decimal(str(cut_length_mm)) if cut_length_mm is not None else Decimal("0")
            total_qty = (length_mm / Decimal("1000")) * count_decimal
        else:
            total_qty = count_decimal

        return MaterialRequirement(
            material_id=None,
            total_qty=total_qty,
            uom=normalized_uom,
            variant_deductions=variants,
            metadata={"requires_optimization": True},
        )

    def calculate_stock_deduction(self, *, requirement: MaterialRequirement) -> list[dict[str, Any]]:
        deductions = requirement.variant_deductions or []
        if not deductions:
            raise ValueError("optimizasyonlu material requires variant_deductions")

        normalized: list[dict[str, Any]] = []
        for row in deductions:
            variant_key = str(row.get("variant_key", "")).strip()
            if not variant_key:
                raise ValueError("variant_key is required for optimizasyonlu material deduction")
            qty = Decimal(str(row.get("qty", 0)))
            if qty <= 0:
                raise ValueError("qty must be positive for optimizasyonlu material deduction")
            uom = str(row.get("uom") or requirement.uom or "ADET").upper()
            normalized.append({"variant_key": variant_key, "qty": qty, "uom": uom})
        return normalized

    def get_input_schema(self) -> dict[str, Any]:
        return {"fields": ["count", "cut_length_mm"], "requires_optimization": True}
