from __future__ import annotations

from decimal import Decimal
from typing import Any, Optional

from .base import BaseMaterialStrategy, MaterialRequirement


class MetreliStrategy(BaseMaterialStrategy):
    def calculate_requirement(
        self,
        *,
        count: int,
        cut_length_mm: Optional[Decimal],
        birim: str,
        birim_agirlik: Decimal,
        variants: Optional[list[dict[str, Any]]] = None,
    ) -> MaterialRequirement:
        length_mm = Decimal(str(cut_length_mm)) if cut_length_mm is not None else Decimal("0")
        total_m = (length_mm / Decimal("1000")) * Decimal(int(count or 0))
        return MaterialRequirement(
            material_id=None,
            total_qty=total_m,
            uom="M",
            variant_deductions=None,
            metadata=None,
        )

    def calculate_stock_deduction(self, *, requirement: MaterialRequirement) -> list[dict[str, Any]]:
        return [{"variant_key": None, "qty": requirement.total_qty, "uom": "M"}]

    def get_input_schema(self) -> dict[str, Any]:
        return {"fields": ["count", "cut_length_mm"]}
