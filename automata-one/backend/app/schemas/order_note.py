from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field


OrderNoteVisibility = Literal["internal", "customer"]


class OrderNoteCreate(BaseModel):
    content: str = Field(..., min_length=1)
    visibility: OrderNoteVisibility = "internal"


class OrderNoteUpdate(BaseModel):
    content: Optional[str] = Field(default=None, min_length=1)
    visibility: Optional[OrderNoteVisibility] = None


class OrderNoteOut(BaseModel):
    id: UUID
    order_id: UUID
    visibility: OrderNoteVisibility
    content: str
    created_by: UUID
    creator_name: Optional[str] = None
    creator_role: Optional[str] = None
    created_at: datetime
    updated_at: Optional[datetime] = None

    class Config:
        orm_mode = True


class OrderNotePageOut(BaseModel):
    items: list[OrderNoteOut]
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool


class OrderCustomerNoteOut(BaseModel):
    id: UUID
    order_id: UUID
    content: str
    created_at: datetime
    updated_at: Optional[datetime] = None

    class Config:
        orm_mode = True


class OrderCustomerNotePageOut(BaseModel):
    items: list[OrderCustomerNoteOut]
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool
