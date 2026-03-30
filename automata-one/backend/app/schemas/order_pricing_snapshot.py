from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field, validator


class PricingSnapshotIn(BaseModel):
    mode: Literal["press", "painted", "default"]
    rows: List[Dict[str, Any]] = Field(default_factory=list)
    totals: Dict[str, Any] = Field(default_factory=dict)

    @validator("totals")
    def validate_totals(cls, value: Dict[str, Any]) -> Dict[str, Any]:
        required_key_pairs = (
            ("subtotal", "toplam"),
            ("tax_amount", "kdv"),
            ("grand_total", "genelToplam"),
        )
        for primary_key, legacy_key in required_key_pairs:
            if primary_key not in value and legacy_key not in value:
                raise ValueError(f"totals.{primary_key} or totals.{legacy_key} is required")
            for candidate in (primary_key, legacy_key):
                if candidate not in value:
                    continue
                try:
                    float(value[candidate])
                except (TypeError, ValueError):
                    raise ValueError(f"totals.{candidate} must be numeric")
        return value


class PricingSnapshotOut(BaseModel):
    id: UUID
    cart_id: UUID
    mode: Literal["press", "painted", "default"]
    rows: List[Dict[str, Any]] = Field(default_factory=list)
    totals: Dict[str, Any] = Field(default_factory=dict)
    created_by: Optional[UUID] = None
    created_at: datetime

    class Config:
        orm_mode = True


class PricingSnapshotHistoryOut(BaseModel):
    items: List[PricingSnapshotOut] = Field(default_factory=list)
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool
