from datetime import datetime
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field


ProductionStageStatus = Literal["pending", "in_progress", "completed", "skipped"]


class ProductionStageCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = None
    sort_order: int = 0
    color_hex: Optional[str] = Field(None, regex=r"^#[0-9A-Fa-f]{6}$")


class ProductionStageUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    description: Optional[str] = None
    sort_order: Optional[int] = None
    color_hex: Optional[str] = Field(None, regex=r"^#[0-9A-Fa-f]{6}$")
    is_active: Optional[bool] = None


class ProductionStageOut(BaseModel):
    id: UUID
    name: str
    description: Optional[str] = None
    sort_order: int
    color_hex: Optional[str] = None
    is_active: bool
    is_default: bool
    created_at: datetime
    updated_at: datetime

    class Config:
        orm_mode = True


class ProductionStageReorderIn(BaseModel):
    stage_ids: list[UUID] = Field(..., min_items=1)


class OrderProductionStageUpdate(BaseModel):
    status: ProductionStageStatus
    planned_start_date: Optional[datetime] = None
    planned_end_date: Optional[datetime] = None
    actual_start_date: Optional[datetime] = None
    actual_end_date: Optional[datetime] = None
    notes: Optional[str] = None


class OrderProductionStageOut(BaseModel):
    id: UUID
    order_id: UUID
    production_stage_id: UUID
    stage_name: str
    stage_color_hex: Optional[str] = None
    stage_sort_order: int
    status: ProductionStageStatus
    planned_start_date: Optional[datetime] = None
    planned_end_date: Optional[datetime] = None
    actual_start_date: Optional[datetime] = None
    actual_end_date: Optional[datetime] = None
    notes: Optional[str] = None
    updated_by: Optional[UUID] = None
    updated_at: datetime

    class Config:
        orm_mode = True


class OrderProductionBulkUpdateItem(BaseModel):
    stage_id: UUID
    status: ProductionStageStatus
    planned_start_date: Optional[datetime] = None
    planned_end_date: Optional[datetime] = None
    actual_start_date: Optional[datetime] = None
    actual_end_date: Optional[datetime] = None
    notes: Optional[str] = None


class OrderProductionBulkUpdateIn(BaseModel):
    updates: list[OrderProductionBulkUpdateItem] = Field(..., min_items=1)


class OrderProductionProgressOut(BaseModel):
    total_stages: int
    completed: int
    in_progress: int
    pending: int
    skipped: int
    progress_percent: float
    current_stage: Optional[str] = None
    is_on_schedule: bool
    estimated_completion: Optional[datetime] = None


class OrderProductionDatesUpdate(BaseModel):
    planned_production_start: Optional[datetime] = None
    planned_production_end: Optional[datetime] = None
    actual_production_start: Optional[datetime] = None
    actual_production_end: Optional[datetime] = None
