from datetime import datetime
from typing import List, Optional
from uuid import UUID

from pydantic import BaseModel, Field


class FolderCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    description: Optional[str] = None


class FolderUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    description: Optional[str] = None


class FolderOut(BaseModel):
    id: UUID
    name: str
    description: Optional[str] = None
    cart_count: int = 0
    created_at: datetime
    updated_at: datetime

    class Config:
        orm_mode = True


class FolderAssignCartsIn(BaseModel):
    cart_ids: List[UUID] = Field(default_factory=list)


class FolderAssignSkippedItem(BaseModel):
    cart_id: UUID
    reason: str


class FolderAssignCartsOut(BaseModel):
    folder_id: UUID
    assigned_count: int
    skipped_count: int
    assigned_cart_ids: List[UUID] = Field(default_factory=list)
    skipped: List[FolderAssignSkippedItem] = Field(default_factory=list)
