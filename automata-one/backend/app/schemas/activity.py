from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field


ActivityEntityType = Literal["cart", "order"]
ActivityKind = Literal["user_note", "system", "pdf", "status_change"]
ActivityVisibility = Literal["internal", "customer"]


class ActivityCreateIn(BaseModel):
    entity_type: ActivityEntityType
    entity_id: UUID
    content: str = Field(..., min_length=1)
    visibility: ActivityVisibility = "internal"
    kind: ActivityKind = "user_note"


class ActivityItemOut(BaseModel):
    id: UUID
    entity_type: ActivityEntityType
    entity_id: UUID
    kind: ActivityKind
    content: str
    visibility: ActivityVisibility
    created_by: Optional[UUID] = None
    creator_name: Optional[str] = None
    creator_role: Optional[str] = None
    created_at: datetime

    class Config:
        orm_mode = True


class ActivityPageOut(BaseModel):
    items: list[ActivityItemOut] = Field(default_factory=list)
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool
