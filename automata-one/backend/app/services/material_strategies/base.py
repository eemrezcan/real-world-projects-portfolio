from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Optional
from uuid import UUID


@dataclass
class MaterialRequirement:
    material_id: Optional[UUID]
    total_qty: Decimal
    uom: str
    variant_deductions: Optional[list[dict[str, Any]]] = None
    metadata: Optional[dict[str, Any]] = None


class BaseMaterialStrategy(ABC):
    @abstractmethod
    def calculate_requirement(
        self,
        *,
        count: int,
        cut_length_mm: Optional[Decimal],
        birim: str,
        birim_agirlik: Decimal,
        variants: Optional[list[dict[str, Any]]] = None,
    ) -> MaterialRequirement:
        ...

    @abstractmethod
    def calculate_stock_deduction(self, *, requirement: MaterialRequirement) -> list[dict[str, Any]]:
        ...

    @abstractmethod
    def get_input_schema(self) -> dict[str, Any]:
        ...
