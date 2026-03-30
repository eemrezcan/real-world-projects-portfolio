from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field, root_validator, validator

from app.schemas.activity import ActivityItemOut
from app.schemas.customer import CustomerOut
from app.schemas.datetime_utils import parse_optional_frontend_datetime
from app.schemas.order_delivery import OrderDeliveryOut
from app.schemas.order_payment import OrderCostAnalysis, OrderPaymentOut, OrderPaymentSummary
from app.schemas.production_stage import OrderProductionProgressOut, OrderProductionStageOut
from app.schemas.user import DealerOut


OrderStatus = Literal[
    "new",
    "approved",
    "confirmed",
    "in_production",
    "produced",
    "ready_for_delivery",
    "in_delivery",
    "delivered",
    "cancelled",
]
OrderPriority = Literal["normal", "urgent", "critical"]
PaymentStatus = Literal["unpaid", "partial", "paid", "overdue"]


class OrderUpdate(BaseModel):
    priority: Optional[OrderPriority] = None
    due_date: Optional[datetime] = None
    notes: Optional[str] = None

    @validator("due_date", pre=True)
    def parse_due_date(cls, value):
        return parse_optional_frontend_datetime(
            value,
            field_name="due_date",
            end_of_day_for_date_only=True,
        )


class OrderStatusUpdate(BaseModel):
    status: OrderStatus


class OrderCancelIn(BaseModel):
    reason_code: Optional[Literal["DEALER_REQUEST", "ADMIN_DIRECT"]] = None
    reason_text: Optional[str] = Field(None, max_length=500)
    client_request_id: Optional[str] = Field(None, min_length=1, max_length=128)
    reason: Optional[str] = Field(None, min_length=1, max_length=500, description="Legacy compatibility field.")
    revert_stock: bool = True

    @root_validator(pre=True)
    def normalize_legacy_reason(cls, values):
        data = dict(values or {})
        if data.get("reason_text") in (None, "") and data.get("reason") not in (None, ""):
            data["reason_text"] = data.get("reason")
        return data

    class Config:
        extra = "forbid"


class OrderReactivateRequest(BaseModel):
    restore_snapshot_version_id: str = Field(..., min_length=1, max_length=128)
    reason_text: Optional[str] = Field(None, max_length=500)
    client_request_id: Optional[str] = Field(None, min_length=1, max_length=128)

    class Config:
        extra = "forbid"


class OrderLifecycleResponse(BaseModel):
    order_id: UUID
    status: OrderStatus
    snapshot_version_id: str
    message: str


class OrderListOut(BaseModel):
    id: UUID
    order_code: str
    cart_name: Optional[str] = None
    customer_name: Optional[str] = None
    status: OrderStatus
    priority: OrderPriority
    due_date: Optional[datetime] = None
    planned_production_start: Optional[datetime] = None
    planned_production_end: Optional[datetime] = None
    actual_production_start: Optional[datetime] = None
    actual_production_end: Optional[datetime] = None
    production_progress: Optional[float] = None
    grand_total: Decimal
    payment_status: PaymentStatus
    total_paid: Decimal
    remaining_balance: Decimal
    payment_due_date: Optional[datetime] = None
    created_at: datetime

    class Config:
        orm_mode = True


class OrderOut(BaseModel):
    id: UUID
    order_code: str
    cart_id: UUID
    tenant_id: UUID
    customer_id: Optional[UUID] = None

    status: OrderStatus
    priority: OrderPriority

    due_date: Optional[datetime] = None
    approval_date: Optional[datetime] = None
    cancellation_date: Optional[datetime] = None
    cancellation_reason: Optional[str] = None
    planned_production_start: Optional[datetime] = None
    planned_production_end: Optional[datetime] = None
    actual_production_start: Optional[datetime] = None
    actual_production_end: Optional[datetime] = None

    pricing_snapshot_id: Optional[UUID] = None

    subtotal: Decimal
    discount_total: Decimal
    tax_rate: Decimal
    tax_amount: Decimal
    grand_total: Decimal
    payment_status: PaymentStatus
    total_paid: Decimal
    remaining_balance: Decimal
    payment_due_date: Optional[datetime] = None

    notes: Optional[str] = None
    current_version: int

    created_by: Optional[UUID] = None
    created_at: datetime
    updated_at: datetime

    cart_name: Optional[str] = None
    cart_code: Optional[str] = None
    customer_name: Optional[str] = None
    customer_company: Optional[str] = None
    tenant_name: Optional[str] = None
    production_progress: Optional[float] = None

    class Config:
        orm_mode = True


class OrderPageOut(BaseModel):
    items: list[OrderListOut]
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool


class OrderHistoryOut(BaseModel):
    id: UUID
    action: str
    old_value: Optional[str] = None
    new_value: Optional[str] = None
    details: Optional[dict] = None
    performed_by: Optional[UUID] = None
    performer_name: Optional[str] = None
    performed_at: datetime

    class Config:
        orm_mode = True


class OrderHistoryPageOut(BaseModel):
    items: list[OrderHistoryOut]
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool


class OrderCodeRuleOut(BaseModel):
    id: UUID
    owner_id: UUID
    prefix: str
    separator: str
    start_number: int
    current_number: int
    is_active: bool
    created_at: datetime
    updated_at: datetime

    class Config:
        orm_mode = True


class OrderCodeRuleUpdate(BaseModel):
    prefix: Optional[str] = Field(None, min_length=2, max_length=32, regex=r"^[A-Z0-9]+$")
    separator: Optional[str] = Field(None, min_length=1, max_length=5)
    start_number: Optional[int] = Field(None, ge=0)
    reset_sequence: Optional[bool] = False


class NextOrderCodeOut(BaseModel):
    next_number: int
    next_code: str


class FrozenLineageRowReadModel(BaseModel):
    cart_system_id: Optional[str] = None
    effective_cart_selection_target_lineage_node_id: Optional[str] = None
    ancestor_context_lineage_node_ids: list[str] = Field(default_factory=list)
    same_source_group_id: Optional[str] = None
    source_kind: Optional[str] = None

    class Config:
        extra = "forbid"


class FrozenLineageManifestReadModel(BaseModel):
    manifest_version: int = 1
    system_rows: list[FrozenLineageRowReadModel] = Field(default_factory=list)

    class Config:
        extra = "forbid"


class DealerOrderDetailOut(BaseModel):
    order: OrderOut
    snapshot_version_id: str
    source_cart_revision: Optional[int] = None
    items_snapshot: dict[str, Any] = Field(default_factory=dict)
    pricing_snapshot: Optional[dict[str, Any]] = None
    lineage_manifest: FrozenLineageManifestReadModel = Field(default_factory=FrozenLineageManifestReadModel)
    activities: list[ActivityItemOut] = Field(default_factory=list)
    pdf_available: bool = True


class AdminOrderProductSummaryOut(BaseModel):
    total_systems: int = 0
    total_system_units: int = 0
    total_profiles: int = 0
    total_profile_cuts: int = 0
    total_profile_weight_kg: float = 0
    total_glasses: int = 0
    total_glass_area_m2: float = 0
    total_materials: int = 0
    total_remotes: int = 0


class AdminOrderDetailOut(BaseModel):
    order: OrderOut
    snapshot_version_id: str
    source_cart_revision: Optional[int] = None
    items_snapshot: dict[str, Any] = Field(default_factory=dict)
    lineage_manifest: FrozenLineageManifestReadModel = Field(default_factory=FrozenLineageManifestReadModel)
    customer: Optional[CustomerOut] = None
    dealer: Optional[DealerOut] = None
    pricing_snapshot: Optional[dict[str, Any]] = None
    product_summary: AdminOrderProductSummaryOut
    payment_summary: OrderPaymentSummary
    payments: list[OrderPaymentOut] = Field(default_factory=list)
    delivery: Optional[OrderDeliveryOut] = None
    production_stages: list[OrderProductionStageOut] = Field(default_factory=list)
    production_progress: OrderProductionProgressOut
    cost_analysis: OrderCostAnalysis
    auto_removal_diagnostics: dict[str, Any] = Field(default_factory=dict)
    reason_code_history: list[dict[str, Any]] = Field(default_factory=list)
    activities: list[ActivityItemOut] = Field(default_factory=list)
    pdf_available: bool = True
