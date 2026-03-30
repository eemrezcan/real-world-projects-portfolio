from datetime import datetime
from typing import Optional
from uuid import UUID

from pydantic import BaseModel, Field


class CustomerGroupCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = None
    sort_order: int = 0
    is_active: bool = True
    price_list_id: Optional[UUID] = None


class CustomerGroupUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    description: Optional[str] = None
    sort_order: Optional[int] = None
    is_active: Optional[bool] = None
    price_list_id: Optional[UUID] = None


class CustomerGroupAssignIn(BaseModel):
    customer_id: UUID


class CustomerGroupOut(BaseModel):
    id: UUID
    name: str
    description: Optional[str] = None
    sort_order: int
    is_active: bool
    price_list_id: Optional[UUID] = None
    price_list_name: Optional[str] = None
    customer_count: int = 0
    created_at: datetime
    updated_at: datetime

    class Config:
        orm_mode = True


class CustomerGroupPageOut(BaseModel):
    items: list[CustomerGroupOut]
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool
