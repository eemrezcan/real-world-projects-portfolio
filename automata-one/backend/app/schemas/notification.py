from __future__ import annotations

from datetime import datetime
from typing import Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field


class NotificationOut(BaseModel):
    id: UUID
    notification_type: str
    title: str
    body: str
    reference_type: Optional[str] = None
    reference_id: Optional[UUID] = None
    is_read: bool
    read_at: Optional[datetime] = None
    channels: list[str]
    created_at: datetime

    class Config:
        orm_mode = True


class NotificationPageOut(BaseModel):
    items: list[NotificationOut]
    total: int
    page: int
    limit: int
    unread_count: int


class NotificationConfigOut(BaseModel):
    id: UUID
    notification_type: str
    is_enabled: bool
    send_email: bool
    send_in_app: bool
    recipients: str
    is_locked: bool
    title_template: Optional[str] = None
    body_template: Optional[str] = None

    class Config:
        orm_mode = True


class NotificationConfigUpdate(BaseModel):
    is_enabled: Optional[bool] = None
    send_email: Optional[bool] = None
    send_in_app: Optional[bool] = None
    recipients: Optional[str] = Field(
        default=None,
        regex=r"^(all|admin_only|dealer_only|owner_only|owner_and_admin|all_dealers)$",
    )
    title_template: Optional[str] = None
    body_template: Optional[str] = None


class CustomNotificationCreate(BaseModel):
    recipient_ids: list[UUID] = Field(..., min_items=1)
    title: str = Field(..., min_length=1)
    body: str = Field(..., min_length=1)
    send_email: bool = True


class PriceUpdateNotificationIn(BaseModel):
    message: str = Field(..., min_length=1)
    updated_items: list[dict] = Field(default_factory=list)


EmailJobStatus = Literal["pending", "processing", "failed", "sent", "dead_letter"]


class NotificationEmailJobOut(BaseModel):
    id: UUID
    notification_id: UUID
    recipient_id: UUID
    recipient_email: str
    subject: str
    status: EmailJobStatus
    attempt_count: int
    max_attempts: int
    next_attempt_at: datetime
    last_attempt_at: Optional[datetime] = None
    sent_at: Optional[datetime] = None
    last_error: Optional[str] = None
    created_at: datetime
    updated_at: datetime

    class Config:
        orm_mode = True


class NotificationEmailJobPageOut(BaseModel):
    items: list[NotificationEmailJobOut]
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool


class NotificationEmailJobProcessOut(BaseModel):
    processed: int
    sent: int
    failed: int
    dead_letter: int
