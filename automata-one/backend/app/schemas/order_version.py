from datetime import datetime
from typing import Annotated, Any, Literal, Optional, Union
from uuid import UUID

from pydantic import BaseModel, Field, root_validator

from app.schemas.order import OrderPriority
from app.schemas.cart import (
    CartRequirementActiveUpdate,
    CartRequirementItemUpdate,
    SystemRequirement,
)
from app.schemas.cart_product import CartProductAdd, CartProductUpdate


class OrderUpdatesIn(BaseModel):
    priority: Optional[OrderPriority] = None
    due_date: Optional[datetime] = None
    notes: Optional[str] = None

    class Config:
        extra = "forbid"


class CartActionUpdateProductPayload(BaseModel):
    cart_product_id: UUID
    changes: CartProductUpdate

    class Config:
        extra = "forbid"


class CartActionDeleteProductPayload(BaseModel):
    cart_product_id: UUID

    class Config:
        extra = "forbid"


class CartActionAddSystemsPayload(BaseModel):
    systems: list[SystemRequirement] = Field(default_factory=list, min_items=1)

    class Config:
        extra = "forbid"


class CartActionUpdateSystemPayload(BaseModel):
    cart_system_id: UUID
    system: SystemRequirement

    class Config:
        extra = "forbid"


class CartActionDeleteSystemPayload(BaseModel):
    cart_system_id: UUID

    class Config:
        extra = "forbid"


class CartActionUpdateSystemInclusionPayload(BaseModel):
    cart_system_id: UUID
    inclusion_config: Optional[dict[str, Any]] = None

    class Config:
        extra = "forbid"


class CartActionSetRequirementActivePayload(CartRequirementActiveUpdate):
    class Config:
        extra = "forbid"


class CartActionBulkUpdateRequirementItemsPayload(BaseModel):
    items: list[CartRequirementItemUpdate] = Field(default_factory=list, min_items=1)

    class Config:
        extra = "forbid"


class AddProductCartActionIn(BaseModel):
    action: Literal["add_product"]
    payload: CartProductAdd


class UpdateProductCartActionIn(BaseModel):
    action: Literal["update_product"]
    payload: CartActionUpdateProductPayload


class DeleteProductCartActionIn(BaseModel):
    action: Literal["delete_product"]
    payload: CartActionDeleteProductPayload


class AddSystemsCartActionIn(BaseModel):
    action: Literal["add_systems"]
    payload: CartActionAddSystemsPayload


class UpdateSystemCartActionIn(BaseModel):
    action: Literal["update_system"]
    payload: CartActionUpdateSystemPayload


class DeleteSystemCartActionIn(BaseModel):
    action: Literal["delete_system"]
    payload: CartActionDeleteSystemPayload


class UpdateSystemInclusionCartActionIn(BaseModel):
    action: Literal["update_system_inclusion"]
    payload: CartActionUpdateSystemInclusionPayload


class SetRequirementActiveCartActionIn(BaseModel):
    action: Literal["set_requirement_active"]
    payload: CartActionSetRequirementActivePayload


class BulkUpdateRequirementItemsCartActionIn(BaseModel):
    action: Literal["bulk_update_requirement_items"]
    payload: CartActionBulkUpdateRequirementItemsPayload


CartActionIn = Annotated[
    Union[
        AddProductCartActionIn,
        UpdateProductCartActionIn,
        DeleteProductCartActionIn,
        AddSystemsCartActionIn,
        UpdateSystemCartActionIn,
        DeleteSystemCartActionIn,
        UpdateSystemInclusionCartActionIn,
        SetRequirementActiveCartActionIn,
        BulkUpdateRequirementItemsCartActionIn,
    ],
    Field(discriminator="action"),
]


class ChangeSummaryIn(BaseModel):
    order_updates: OrderUpdatesIn = Field(default_factory=OrderUpdatesIn)
    item_changes: dict[str, Any] = Field(default_factory=dict)
    project_actions: list[CartActionIn] = Field(default_factory=list)
    stock_impact: Optional[dict[str, Any]] = None

    class Config:
        extra = "forbid"


class ChangeOrderCreateIn(BaseModel):
    reason: str = Field(..., min_length=1)
    proposed_changes: Optional[ChangeSummaryIn] = None

    @root_validator(pre=True)
    def adapt_legacy_changes_payload(cls, values):
        data = dict(values or {})
        if data.get("proposed_changes") is not None:
            data.pop("changes", None)
            return data

        raw_changes = data.pop("changes", None)
        if not isinstance(raw_changes, list):
            return data

        updates: list[dict[str, Any]] = []
        creates: list[dict[str, Any]] = []
        deletes: list[dict[str, Any]] = []

        item_type_aliases = {
            "system": "system",
            "product": "product",
        }
        target_keys = {
            "system": ("target_id", "cart_system_id", "id", "item_id"),
            "product": ("target_id", "cart_product_id", "id", "item_id"),
        }
        meta_keys = {
            "type",
            "target_id",
            "cart_system_id",
            "cart_product_id",
            "id",
            "item_id",
            "field",
            "old_value",
            "new_value",
            "details",
        }

        for raw in raw_changes:
            if not isinstance(raw, dict):
                continue
            operation = str(raw.get("type") or "").strip().lower()
            if "_" not in operation:
                continue
            prefix, suffix = operation.split("_", 1)
            item_type = item_type_aliases.get(suffix)
            if item_type is None:
                continue

            normalized_fields = dict(raw.get("details") or {})
            if raw.get("field") not in (None, "") and "new_value" in raw:
                normalized_fields[str(raw["field"])] = raw.get("new_value")
            for key, value in raw.items():
                if key in meta_keys:
                    continue
                normalized_fields[key] = value
            if "variant_id" in normalized_fields and "product_variant_id" not in normalized_fields:
                normalized_fields["product_variant_id"] = normalized_fields.pop("variant_id")

            target_id = None
            for key in target_keys[item_type]:
                value = raw.get(key)
                if value not in (None, ""):
                    target_id = value
                    break

            if prefix == "update":
                row: dict[str, Any] = {"item_type": item_type}
                if target_id is not None:
                    row["id"] = target_id
                if normalized_fields:
                    row["fields"] = normalized_fields
                updates.append(row)
            elif prefix == "add":
                row = {"item_type": item_type, "fields": normalized_fields}
                if target_id is not None:
                    row["id"] = target_id
                creates.append(row)
            elif prefix in {"remove", "delete"} and target_id is not None:
                deletes.append({"item_type": item_type, "id": target_id})

        data["proposed_changes"] = {
            "order_updates": {},
            "item_changes": {
                "updates": updates,
                "creates": creates,
                "deletes": deletes,
            },
        }
        return data

    @root_validator
    def ensure_proposed_changes_present(cls, values):
        if values.get("proposed_changes") is None:
            raise ValueError("proposed_changes or changes is required")
        return values

    class Config:
        extra = "forbid"


class ChangeOrderReviewIn(BaseModel):
    action: Literal["approve", "reject"]
    review_note: Optional[str] = None

    @root_validator(pre=True)
    def adapt_status_alias(cls, values):
        data = dict(values or {})
        if data.get("action") is None and data.get("status") is not None:
            raw_status = str(data.get("status") or "").strip().lower()
            if raw_status == "approved":
                data["action"] = "approve"
            elif raw_status == "rejected":
                data["action"] = "reject"
            else:
                data["action"] = raw_status
        return data


class OrderVersionOut(BaseModel):
    id: UUID
    order_id: UUID
    version_number: int
    snapshot_data: dict[str, Any]
    items_snapshot: dict[str, Any]
    pricing_snapshot: Optional[dict[str, Any]] = None
    reason: Optional[str] = None
    created_by: Optional[UUID] = None
    creator_name: Optional[str] = None
    created_at: datetime

    class Config:
        orm_mode = True


class OrderVersionPageOut(BaseModel):
    items: list[OrderVersionOut]
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool


class OrderVersionCompareOut(BaseModel):
    from_version: int
    to_version: int
    differences: dict[str, Any]


class ChangeOrderOut(BaseModel):
    id: UUID
    order_id: UUID
    change_number: int
    status: str
    from_version: int
    to_version: Optional[int] = None
    change_summary: dict[str, Any]
    stock_impact: Optional[dict[str, Any]] = None
    reason: str
    requested_by: Optional[UUID] = None
    requester_name: Optional[str] = None
    reviewed_by: Optional[UUID] = None
    reviewer_name: Optional[str] = None
    review_note: Optional[str] = None
    requested_at: datetime
    reviewed_at: Optional[datetime] = None

    class Config:
        orm_mode = True


class PendingChangeOrderResponse(BaseModel):
    mode: Literal["change_order_pending"] = "change_order_pending"
    message: str
    order_id: UUID
    change_order: ChangeOrderOut


class ChangeOrderPageOut(BaseModel):
    items: list[ChangeOrderOut]
    total: int
    page: int
    limit: int
    total_pages: int
    has_next: bool
    has_prev: bool
