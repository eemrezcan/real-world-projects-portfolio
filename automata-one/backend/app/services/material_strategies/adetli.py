from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional

from .base import BaseMaterialStrategy, MaterialRequirement


def _normalize_uom(birim: str) -> str:
    raw = (birim or "ADET").upper()
    if raw in {"ADET", "M", "KG"}:
        return raw
    return "ADET"


class AdetliStrategy(BaseMaterialStrategy):
    def calculate_requirement(
        self,
        *,
        count: int,
        cut_length_mm: Optional[Decimal],
        birim: str,
        birim_agirlik: Decimal,
        variants: Optional[list[dict[str, Any]]] = None,
    ) -> MaterialRequirement:
        uom = _normalize_uom(birim)
        return MaterialRequirement(
            material_id=None,
            total_qty=Decimal(int(count or 0)),
            uom=uom,
            variant_deductions=None,
            metadata=None,
        )

    def calculate_stock_deduction(self, *, requirement: MaterialRequirement) -> list[dict[str, Any]]:
        return [{"variant_key": None, "qty": requirement.total_qty, "uom": requirement.uom}]

    def get_input_schema(self) -> dict[str, Any]:
        return {"fields": ["count"]}
