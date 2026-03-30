from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, List, Literal, Optional
from uuid import UUID

from pydantic import BaseModel, Field, root_validator


ApprovalState = Literal[
    "PRICE_SYNC_RUNNING",
    "PRICE_SYNC_FAILED",
    "READY_FOR_APPROVAL",
    "FINAL_PRICE_REVALIDATION_RUNNING",
    "APPROVAL_COMMITTING",
    "APPROVED",
]
PricingSyncStatus = Literal["RUNNING", "FAILED", "SUCCESS"]
PricingSyncTrigger = Literal["ON_OPEN", "ON_APPROVAL"]
PendingApprovalStatus = Literal["FINAL_PRICE_REVALIDATION_RUNNING", "COMMITTING"]
ApprovalRole = Literal["dealer", "admin"]
ReasonCode = Literal[
    "SELECTED_LEAF_DELETED",
    "DESCENDANT_WILL_BE_REMOVED",
    "REQUIRED_ANCESTOR_INACTIVE",
    "LINEAGE_PARENT_MISSING",
    "LINEAGE_CYCLE_DETECTED",
    "LINEAGE_DEPTH_HARD_LIMIT_EXCEEDED",
    "TEMPLATE_REFERENCE_REMOVED",
    "EXCLUDED_TOKEN_INVALID",
    "PRICE_STALE_AT_APPROVAL",
    "APPROVAL_CONTEXT_EXPIRED",
]


class RetryPriceSyncRequest(BaseModel):
    reason: Optional[Literal["USER_RETRY"]] = "USER_RETRY"

    class Config:
        extra = "forbid"


class ApproveCartRequest(BaseModel):
    # Approval confirmation stays scoped to approval publish-impact checks and
    # is intentionally separate from computed-system candidate_token handling.
    freshness_token: str = Field(..., min_length=1)
    impact_confirmation_token: Optional[str] = Field(None, min_length=1)
    expected_impact_hash: Optional[str] = Field(None, min_length=1)
    client_request_id: Optional[str] = None

    class Config:
        extra = "forbid"


class CartOpenResolveRequest(BaseModel):
    trigger: Literal["cart_open"] = "cart_open"
    client_open_token: Optional[str] = Field(None, min_length=1, max_length=128)

    class Config:
        extra = "forbid"


class ApprovalPricingSyncOut(BaseModel):
    status: PricingSyncStatus
    trigger: Optional[PricingSyncTrigger] = None
    retryable: bool = False
    last_synced_at: Optional[datetime] = None

    class Config:
        extra = "forbid"


class ApprovalPendingOut(BaseModel):
    status: PendingApprovalStatus
    request_retained: bool = True

    class Config:
        extra = "forbid"


class ApprovalCartSummaryOut(BaseModel):
    currency: str = "TRY"
    line_count: int = 0
    grand_total: Decimal = Field(default=Decimal("0"))

    class Config:
        extra = "forbid"


class SubChildPublishImpactReadModel(BaseModel):
    impact_hash: Optional[str] = None
    requires_confirmation: bool = False
    confirmation_token: Optional[str] = Field(None, min_length=1)
    confirmation_expires_at: Optional[datetime] = None
    authority_scope: Literal["approval_only"] = "approval_only"
    impacted_count: int = Field(default=0, ge=0)
    top_reason_codes: list[str] = Field(default_factory=list)

    class Config:
        extra = "forbid"


class ApprovalContextResponse(BaseModel):
    cart_id: UUID
    cart_revision: int = Field(..., ge=0)
    freshness_state: Literal["fresh", "stale", "blocked"]
    freshness_token: str = Field(..., min_length=1)
    blocking_reason_codes: list[ReasonCode] = Field(default_factory=list)
    blocking_rows_count: int = Field(..., ge=0)
    checked_at: datetime
    sub_child_publish_impact: Optional[SubChildPublishImpactReadModel] = None
    # Legacy fields remain optional so older internal tests/helpers can still
    # construct the model while routes emit only the new contract fields.
    role: Optional[ApprovalRole] = None
    approval_state: Optional[ApprovalState] = None
    pricing_sync: Optional[ApprovalPricingSyncOut] = None
    pending_approval: Optional[ApprovalPendingOut] = None
    cart_summary: Optional[ApprovalCartSummaryOut] = None
    can_approve: Optional[bool] = None
    ui_message: Optional[str] = None

    class Config:
        extra = "forbid"


class ApprovalRoleViewOut(BaseModel):
    type: ApprovalRole
    message: str

    class Config:
        extra = "forbid"


class ApproveCartResponse(BaseModel):
    cart_id: UUID
    approval_state: Literal["APPROVED"] = "APPROVED"
    order_id: str
    idempotent_reuse: bool = False
    approved_at: Optional[datetime] = None
    role_view: ApprovalRoleViewOut
    inventory_resolution: Optional[Literal["NEGATIVE_STOCK_FALLBACK"]] = None

    class Config:
        extra = "forbid"


class CartRowReadModel(BaseModel):
    row_id: str = Field(..., min_length=1)
    row_type: Literal["system", "product"]
    lineage_node_id: Optional[str] = None
    parent_lineage_node_id: Optional[str] = None
    ancestor_context_lineage_node_ids: list[str] = Field(default_factory=list)
    same_source_group_id: Optional[str] = None
    selected_leaf_variant_id: Optional[str] = None
    source_kind: Literal["inherited", "local"]
    quantity: float = Field(..., gt=0)
    unit_price: float = Field(..., ge=0)
    total_price: float = Field(..., ge=0)
    resolution_state: Literal["active", "auto_removed"]
    invalidation_reason_code: Optional[ReasonCode] = None

    @root_validator
    def validate_system_rows(cls, values):
        if values.get("row_type") == "system" and not values.get("lineage_node_id"):
            raise ValueError("system rows require lineage_node_id")
        return values

    class Config:
        orm_mode = True
        extra = "forbid"


class SyncVisibilityReadModel(BaseModel):
    mode: Literal["silent", "informational"]
    admin_notices: list[str] = Field(default_factory=list)

    class Config:
        extra = "forbid"


class AutoRemovalReasonCount(BaseModel):
    reason_code: ReasonCode
    count: int = Field(..., ge=1)

    class Config:
        extra = "forbid"


class AutoRemovalSummaryReadModel(BaseModel):
    removed_count: int = Field(..., ge=0)
    reasons: list[AutoRemovalReasonCount] = Field(default_factory=list)

    class Config:
        extra = "forbid"


class CartOpenResolveResponse(BaseModel):
    cart_id: UUID
    cart_revision: int = Field(..., ge=0)
    resolved_at: datetime
    resolution_state: Literal["resolved", "blocked"]
    rows: list[CartRowReadModel]
    auto_removed_summary: Optional[AutoRemovalSummaryReadModel] = None
    sync_visibility: SyncVisibilityReadModel
    blocking_reason_codes: list[ReasonCode] = Field(default_factory=list)

    class Config:
        orm_mode = True
        extra = "forbid"


class CartImpactPreviewRequest(BaseModel):
    system_variant_id: UUID
    lineage_node_id: UUID
    lineage_revision: int = Field(..., ge=1)
    effective_payload_digest: str = Field(..., regex=r"^sha256:[a-f0-9]{8,}$")
    quantity: float = Field(1, gt=0)

    class Config:
        extra = "forbid"


class CartImpactPreviewReadModel(BaseModel):
    cart_id: UUID
    lineage_node_id: UUID
    lineage_revision: int = Field(..., ge=1)
    transition_surface: Literal["legacy_lineage_apply"] = "legacy_lineage_apply"
    pricing_delta: Dict[str, Any]
    conflicts: List[Dict[str, Any]] = Field(default_factory=list)
    freshness_token: str
    impact_confirmation_token: Optional[str]

    class Config:
        extra = "forbid"


class CartApplyLeafRequest(BaseModel):
    system_variant_id: UUID
    lineage_node_id: UUID
    lineage_revision: int = Field(..., ge=1)
    effective_payload_digest: str = Field(..., regex=r"^sha256:[a-f0-9]{8,}$")
    freshness_token: str = Field(..., min_length=8)
    impact_confirmation_token: Optional[str] = None
    application_mode: Literal["sellable_product"]

    class Config:
        extra = "forbid"


class CartApplyLeafWriteResultModel(BaseModel):
    cart_id: UUID
    application_id: UUID
    project_sellable_product_id: UUID = Field(
        ...,
        description=(
            "Compatibility alias. The current backend maps this field to CartSystem.id "
            "until a dedicated sellable-product persistence entity exists."
        ),
    )
    lineage_node_id: UUID
    lineage_revision: int = Field(..., ge=1)
    transition_surface: Literal["legacy_lineage_apply"] = "legacy_lineage_apply"
    status: Literal["applied", "idempotent_replay"]

    class Config:
        extra = "forbid"
