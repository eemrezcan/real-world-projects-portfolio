from datetime import datetime
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field, root_validator


class BulkOptimizationDeductionIn(BaseModel):
    cart_id: UUID
    item_type: Literal["profile", "other_material"]
    item_id: UUID
    variant_key: Optional[str] = Field(None, max_length=50)
    qty: float = Field(..., gt=0)
    uom: str = Field(..., min_length=1, max_length=20)


class BulkOptimizationSaveIn(BaseModel):
    cart_ids: List[UUID] = Field(default_factory=list)
    folder_id: Optional[UUID] = None
    results: Dict[str, Any] = Field(default_factory=dict)
    deductions: List[BulkOptimizationDeductionIn] = Field(default_factory=list)

    @root_validator(pre=True)
    def drop_legacy_engine_fields(cls, values):
        data = dict(values or {})
        data.pop("optimization_type", None)
        data.pop("engine_used", None)
        data.pop("engine_key", None)
        return data


class BulkOptimizationOut(BaseModel):
    id: UUID
    optimization_type: Literal["mixed"]
    engine_key: Optional[str] = None
    engine_used: Optional[str] = None
    engine_snapshot: Optional[Dict[str, Any]] = None
    status: str
    results: Optional[Dict[str, Any]] = None
    deductions: Optional[List[Dict[str, Any]]] = None
    cart_ids: List[UUID] = Field(default_factory=list)
    folder_id: Optional[UUID] = None
    applied_to_stock: bool = False
    optimized_at: datetime
    created_by: Optional[UUID] = None

    class Config:
        orm_mode = True


class BulkOptimizationListOut(BaseModel):
    items: List[BulkOptimizationOut] = Field(default_factory=list)
    total: int


class BulkApplyFailedItem(BaseModel):
    cart_id: UUID
    reason: str


class BulkApplyStockOut(BaseModel):
    bulk_id: UUID
    total_projects: int
    applied_count: int
    failed_count: int
    applied_to_stock: bool
    applied_cart_ids: List[UUID] = Field(default_factory=list)
    failed: List[BulkApplyFailedItem] = Field(default_factory=list)
