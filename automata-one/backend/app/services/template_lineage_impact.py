from __future__ import annotations

from dataclasses import dataclass
from datetime import timezone
import logging
from typing import Any, Iterable, Optional
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.crud import cart_approval_runtime as runtime_crud
from app.crud import system_variant as system_variant_crud
from app.crud.cart import get_project
from app.models.cart import (
    Cart,
    CartSystem,
    CartSystemGlass,
    CartSystemMaterial,
    CartSystemProfile,
    CartSystemRemote,
)
from app.models.cart_product import CartProduct
from app.models.system_glass_template import SystemGlassTemplate
from app.models.system_material_template import SystemMaterialTemplate
from app.models.system_profile_template import SystemProfileTemplate
from app.models.system_remote_template import SystemRemoteTemplate
from app.schemas.cart_approval import CartImpactPreviewRequest
from app.schemas.system import (
    ImpactedNodeReadModel,
    SubChildImpactPreviewReadModel,
    SubChildImpactPreviewRequest,
    SubChildWriteResultModel,
)
from app.services import activity as activity_service
from app.services import cart_pricing_hooks
from app.services import cart_approval as project_approval_service
from app.services.lineage_resolution import LineageInvariantViolation, raise_contract_error

TEMPLATE_REFERENCE_REMOVED = "TEMPLATE_REFERENCE_REMOVED"
DESCENDANT_WILL_BE_REMOVED = "DESCENDANT_WILL_BE_REMOVED"
SELECTED_LEAF_DELETED = "SELECTED_LEAF_DELETED"
LINEAGE_PARENT_MISSING = "LINEAGE_PARENT_MISSING"
REQUIRED_ANCESTOR_INACTIVE = "REQUIRED_ANCESTOR_INACTIVE"
logger = logging.getLogger(__name__)
TRANSITION_ONLY_PREVIEW_NOTE = (
    "Transition-only preview surface; not authoritative for computed-system add flow."
)

_MASTER_ITEM_BINDINGS = {
    "profile": (SystemProfileTemplate, SystemProfileTemplate.profile_id),
    "glass": (SystemGlassTemplate, SystemGlassTemplate.glass_type_id),
    "other_material": (SystemMaterialTemplate, SystemMaterialTemplate.material_id),
    "remote": (SystemRemoteTemplate, SystemRemoteTemplate.remote_id),
}

_TEMPLATE_IMPACT_BINDINGS = {
    "profile": (
        SystemProfileTemplate,
        CartSystemProfile,
        CartSystemProfile.profile_template_id,
    ),
    "glass": (
        SystemGlassTemplate,
        CartSystemGlass,
        CartSystemGlass.glass_template_id,
    ),
    "other_material": (
        SystemMaterialTemplate,
        CartSystemMaterial,
        CartSystemMaterial.material_template_id,
    ),
    "remote": (
        SystemRemoteTemplate,
        CartSystemRemote,
        CartSystemRemote.remote_template_id,
    ),
}


@dataclass(frozen=True)
class ImpactedDraftRow:
    cart_id: UUID
    row_id: UUID
    reason_code: str = TEMPLATE_REFERENCE_REMOVED


@dataclass(frozen=True)
class TemplateRemovalPreview:
    template_kind: str
    template_id: UUID
    system_variant_id: UUID
    impacted_rows: tuple[ImpactedDraftRow, ...]
    reason_code: str = TEMPLATE_REFERENCE_REMOVED

    @property
    def impacted_descendant_count(self) -> int:
        return len(self.impacted_rows)


def ensure_master_item_delete_allowed(
    session: Session,
    *,
    item_type: str,
    item_id: UUID,
) -> None:
    binding = _MASTER_ITEM_BINDINGS.get(str(item_type))
    if binding is None:
        raise ValueError("Unsupported master item type")

    template_model, template_attr = binding
    with session.no_autoflush:
        child_count = (
            session.query(func.count(template_model.id))
            .filter(template_attr == item_id)
            .scalar()
        ) or 0

    if int(child_count or 0) > 0:
        raise LineageInvariantViolation(
            "LINEAGE_PARENT_DELETE_FORBIDDEN",
            {
                "item_type": str(item_type),
                "item_id": str(item_id),
                "is_template_bound": True,
                "child_count": int(child_count),
            },
        )


def collect_template_removal_impacts(
    session: Session,
    *,
    template_kind: str,
    template_id: UUID,
) -> TemplateRemovalPreview | None:
    binding = _TEMPLATE_IMPACT_BINDINGS.get(str(template_kind))
    if binding is None:
        raise ValueError("Unsupported template kind")

    template_model, project_item_model, project_item_template_attr = binding

    with session.no_autoflush:
        template_row = (
            session.query(template_model.id, template_model.system_variant_id)
            .filter(template_model.id == template_id)
            .first()
        )
    if template_row is None:
        return None

    with session.no_autoflush:
        impacted = (
            session.query(CartSystem.cart_id, CartSystem.id)
            .join(Cart, Cart.id == CartSystem.cart_id)
            .join(project_item_model, project_item_model.cart_system_id == CartSystem.id)
            .filter(
                project_item_template_attr == template_id,
                Cart.is_teklif == True,  # noqa: E712
            )
            .distinct()
            .order_by(CartSystem.id.asc())
            .all()
        )

    return TemplateRemovalPreview(
        template_kind=str(template_kind),
        template_id=template_id,
        system_variant_id=template_row.system_variant_id,
        impacted_rows=tuple(
            ImpactedDraftRow(
                cart_id=cart_id,
                row_id=cart_system_id,
            )
            for cart_id, cart_system_id in impacted
        ),
    )


def serialize_template_removal_preview(preview: TemplateRemovalPreview) -> dict[str, object]:
    return {
        "template_kind": preview.template_kind,
        "template_id": str(preview.template_id),
        "system_variant_id": str(preview.system_variant_id),
        "requires_double_confirmation": True,
        "impacted_descendant_count": preview.impacted_descendant_count,
        "reason_code": preview.reason_code,
        "impacted_project_ids": [str(row.cart_id) for row in preview.impacted_rows],
        "impacted_row_ids": [str(row.row_id) for row in preview.impacted_rows],
    }


@dataclass(frozen=True)
class ImpactedNode:
    lineage_node_id: UUID
    display_name: str
    impact_reason_code: str
    impact_scope: str


@dataclass(frozen=True)
class CartLineageApplicationImpactPreview:
    cart: Cart
    pricing_delta: dict[str, object]
    conflicts: tuple[dict[str, object], ...]
    requires_confirmation: bool


def log_lineage_impact_event(event: str, payload: dict[str, object]) -> None:
    logger.info("lineage_impact_event", extra={"event": event, **payload})


class TemplateLineageImpactService:
    def __init__(self, db: Session) -> None:
        self.db = db

    def ensure_project_access(self, *, cart_id: UUID, actor) -> Cart:
        return self._ensure_project_access(cart_id=cart_id, actor=actor)

    def _impact_reason_codes(self, impacted_nodes: Iterable[ImpactedNode]) -> list[str]:
        reason_codes: list[str] = []
        for item in impacted_nodes:
            reason_code = str(getattr(item, "impact_reason_code", "") or "").strip()
            if not reason_code or reason_code in reason_codes:
                continue
            reason_codes.append(reason_code)
        return reason_codes

    def _record_impact_observability(
        self,
        *,
        cart_id: UUID,
        actor_id: UUID | None,
        event_name: str,
        outcome: str,
        action: str,
        target_lineage_node_id: UUID | None,
        expected_revision: int,
        impacted_nodes: Iterable[ImpactedNode] = (),
        requires_confirmation: bool | None = None,
        error_code: str | None = None,
        details: dict[str, object] | None = None,
    ) -> None:
        normalized_impacted_nodes = list(impacted_nodes)
        reason_codes = self._impact_reason_codes(normalized_impacted_nodes)
        log_lineage_impact_event(
            event_name,
            {
                "cart_id": str(cart_id),
                "actor_id": str(actor_id) if actor_id is not None else None,
                "outcome": outcome,
                "action": action,
                "target_lineage_node_id": (
                    str(target_lineage_node_id) if target_lineage_node_id is not None else None
                ),
                "expected_revision": max(int(expected_revision), 0),
                "impacted_count": len(normalized_impacted_nodes),
                "requires_confirmation": bool(requires_confirmation) if requires_confirmation is not None else None,
                "reason_codes": reason_codes,
                "error_code": error_code,
            },
        )
        durable_failure = bool(error_code) or outcome == "failed"
        observability_db = None if durable_failure else self.db
        payload_details = {
            "action": action,
            "target_lineage_node_id": (
                str(target_lineage_node_id) if target_lineage_node_id is not None else None
            ),
            "expected_revision": max(int(expected_revision), 0),
            "impacted_count": len(normalized_impacted_nodes),
            **(details or {}),
        }
        if requires_confirmation is not None:
            payload_details["requires_confirmation"] = bool(requires_confirmation)
        if error_code:
            payload_details["error_code"] = error_code

        project_approval_service.record_approval_audit(
            cart_id=cart_id,
            actor_id=actor_id,
            action=event_name,
            outcome=outcome,
            details=payload_details,
            reason_codes=reason_codes,
            source="lineage_impact",
            db=observability_db,
        )
        project_approval_service.emit_approval_metric(
            event_name=event_name,
            outcome=outcome,
            cart_id=cart_id,
            db=observability_db,
        )
        try:
            if error_code:
                activity_service.record_error_outcome_durable(
                    cart_id=cart_id,
                    error_code=error_code,
                    context=payload_details,
                    created_by=actor_id,
                )
            else:
                activity_service.record_lineage_cutover_event(
                    self.db,
                    cart_id=cart_id,
                    event_type=f"{event_name}:{outcome}",
                    payload={
                        **payload_details,
                        "reason_codes": reason_codes,
                    },
                    created_by=actor_id,
                )
        except Exception:
            pass

    def _ensure_project_access(self, *, cart_id: UUID, actor) -> Cart:
        cart = get_project(self.db, cart_id)
        if cart is None:
            raise_contract_error(
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="PROJECT_NOT_FOUND",
                message="Cart not found.",
                details={"cart_id": str(cart_id)},
                retryable=False,
            )
        if getattr(actor, "role", None) not in {"dealer", "admin"}:
            raise_contract_error(
                status_code=status.HTTP_403_FORBIDDEN,
                error_code="ROLE_ACCESS_DENIED",
                message="Cart access denied.",
                details={"cart_id": str(cart_id)},
                retryable=False,
            )
        if getattr(cart, "created_by", None) != getattr(actor, "id", None):
            raise_contract_error(
                status_code=status.HTTP_403_FORBIDDEN,
                error_code="ROLE_ACCESS_DENIED",
                message="Cart access denied.",
                details={"cart_id": str(cart_id)},
                retryable=False,
            )
        if not bool(getattr(cart, "is_teklif", True)):
            raise_contract_error(
                status_code=status.HTTP_409_CONFLICT,
                error_code="ORDER_SNAPSHOT_FROZEN",
                message="Order snapshot is frozen for mutation.",
                details={"cart_id": str(cart_id)},
                retryable=False,
            )
        return cart

    def _normalize_preview_money(self, value: object) -> float | None:
        if value in (None, ""):
            return None
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    def _build_lineage_pricing_delta(
        self,
        *,
        payload: CartImpactPreviewRequest,
        canonical_leaf,
    ) -> dict[str, object]:
        pricing_inputs = dict(getattr(canonical_leaf, "effective", {}).get("pricing_inputs") or {})
        unit_price_estimate = None
        pricing_basis = "none"
        for key in (
            "unit_price_try",
            "unit_price",
            "estimated_unit_price",
            "source_unit_price",
            "sell_price",
        ):
            candidate = self._normalize_preview_money(pricing_inputs.get(key))
            if candidate is None:
                continue
            unit_price_estimate = candidate
            pricing_basis = key
            break
        grand_total_delta = self._normalize_preview_money(pricing_inputs.get("grand_total_delta"))
        if grand_total_delta is None and unit_price_estimate is not None:
            grand_total_delta = round(unit_price_estimate * float(payload.quantity), 4)
        return {
            "pricing_basis": pricing_basis,
            "quantity": float(payload.quantity),
            "unit_price_estimate": unit_price_estimate,
            "grand_total_delta": grand_total_delta,
            "pricing_inputs": pricing_inputs,
        }

    def _build_lineage_application_conflicts(
        self,
        *,
        cart_id: UUID,
        payload: CartImpactPreviewRequest,
    ) -> list[dict[str, object]]:
        rows = (
            self.db.query(CartSystem)
            .filter(
                CartSystem.cart_id == cart_id,
                CartSystem.system_variant_id == payload.system_variant_id,
            )
            .all()
        )
        if not rows:
            raise_contract_error(
                status_code=status.HTTP_404_NOT_FOUND,
                error_code="PROJECT_APPLY_TARGET_NOT_FOUND",
                message="Cart apply target does not exist for this canonical reference.",
                details={
                    "cart_id": str(cart_id),
                    "system_variant_id": str(payload.system_variant_id),
                },
                retryable=False,
            )
        conflicts: list[dict[str, object]] = []
        for row in rows:
            current_lineage_node_id = system_variant_crud._normalize_uuid_value(
                getattr(row, "effective_cart_selection_target_lineage_node_id", None)
            ) or system_variant_crud._normalize_uuid_value(getattr(row, "lineage_node_id", None))
            current_revision = getattr(row, "pinned_lineage_revision", None)
            current_digest = getattr(row, "effective_payload_digest", None)
            same_leaf = current_lineage_node_id == payload.lineage_node_id
            same_revision = current_revision in (None, payload.lineage_revision)
            same_digest = current_digest in (None, payload.effective_payload_digest)
            if same_leaf and same_revision and same_digest:
                continue
            conflicts.append(
                {
                    "code": "PROJECT_SELECTION_REPLACED",
                    "cart_system_id": str(row.id),
                    "existing_lineage_node_id": (
                        str(current_lineage_node_id) if current_lineage_node_id is not None else None
                    ),
                    "requested_lineage_node_id": str(payload.lineage_node_id),
                    "existing_lineage_revision": current_revision,
                    "requested_lineage_revision": payload.lineage_revision,
                    "existing_effective_payload_digest": current_digest,
                    "requested_effective_payload_digest": payload.effective_payload_digest,
                    "resolution_state": str(getattr(row, "resolution_state", "active") or "active"),
                }
            )
        return conflicts

    def preview_lineage_leaf_application(
        self,
        *,
        cart_id: UUID,
        payload: CartImpactPreviewRequest,
        canonical_leaf,
        actor,
    ) -> CartLineageApplicationImpactPreview:
        cart = self._ensure_project_access(cart_id=cart_id, actor=actor)
        try:
            pricing_delta = self._build_lineage_pricing_delta(
                payload=payload,
                canonical_leaf=canonical_leaf,
            )
            conflicts = self._build_lineage_application_conflicts(
                cart_id=cart.id,
                payload=payload,
            )
            requires_confirmation = bool(conflicts)
            self._record_impact_observability(
                cart_id=cart.id,
                actor_id=getattr(actor, "id", None),
                event_name="lineage_apply_preview",
                outcome="confirmation_required" if requires_confirmation else "ready",
                action="preview_lineage_leaf_application",
                target_lineage_node_id=payload.lineage_node_id,
                expected_revision=payload.lineage_revision,
                requires_confirmation=requires_confirmation,
                details={
                    "system_variant_id": str(payload.system_variant_id),
                    "effective_payload_digest": getattr(canonical_leaf, "effective_payload_digest", None),
                    "quantity": float(payload.quantity),
                    "conflict_count": len(conflicts),
                    "pricing_delta": pricing_delta,
                },
            )
            return CartLineageApplicationImpactPreview(
                cart=cart,
                pricing_delta=pricing_delta,
                conflicts=tuple(conflicts),
                requires_confirmation=requires_confirmation,
            )
        except HTTPException as exc:
            detail = getattr(exc, "detail", {}) or {}
            self._record_impact_observability(
                cart_id=cart.id,
                actor_id=getattr(actor, "id", None),
                event_name="lineage_apply_preview",
                outcome="failed",
                action="preview_lineage_leaf_application",
                target_lineage_node_id=payload.lineage_node_id,
                expected_revision=payload.lineage_revision,
                error_code=str(detail.get("error_code") or "LINEAGE_APPLY_PREVIEW_FAILED"),
                details=dict(detail.get("details", {}) or {}),
            )
            raise

    def _load_lineage_node(self, *, lineage_node_id: UUID):
        return system_variant_crud._load_lineage_node(self.db, lineage_node_id=lineage_node_id)

    def _parent_revision_for_delete(self, *, lineage_node) -> int:
        parent_id = getattr(lineage_node, "parent_id", None)
        if parent_id is None:
            return int(getattr(lineage_node, "revision", 0) or 0)
        parent_node = self._load_lineage_node(lineage_node_id=parent_id)
        return int(getattr(parent_node, "revision", 0) or 0)

    def _assert_delete_preview_revision(self, *, lineage_node, expected_revision: int) -> None:
        actual_revision = self._parent_revision_for_delete(lineage_node=lineage_node)
        if actual_revision == max(int(expected_revision), 0):
            return
        raise_contract_error(
            status_code=status.HTTP_409_CONFLICT,
            error_code="APPROVAL_FRESHNESS_FAILED",
            message="Impact preview is stale; refresh before retrying.",
            details={
                "lineage_node_id": str(getattr(lineage_node, "id", "")),
                "expected_revision": max(int(expected_revision), 0),
                "actual_revision": actual_revision,
            },
            retryable=True,
        )

    def _assert_delete_commit_revision(self, *, lineage_node, expected_parent_revision: int) -> None:
        actual_revision = self._parent_revision_for_delete(lineage_node=lineage_node)
        if actual_revision == max(int(expected_parent_revision), 0):
            return
        raise_contract_error(
            status_code=status.HTTP_409_CONFLICT,
            error_code="LINEAGE_INVARIANT_VIOLATION",
            message="Parent lineage revision is stale.",
            details={
                "reason_code": "STALE_PARENT_REVISION",
                "lineage_node_id": str(getattr(lineage_node, "id", "")),
                "expected_parent_revision": max(int(expected_parent_revision), 0),
                "actual_parent_revision": actual_revision,
            },
            retryable=True,
        )

    def _assert_delete_allowed(self, *, lineage_node) -> None:
        if system_variant_crud._node_source_kind(lineage_node) == "local":
            return
        raise_contract_error(
            status_code=status.HTTP_409_CONFLICT,
            error_code="LINEAGE_MUTATION_FORBIDDEN",
            message="Inherited node cannot be structurally mutated.",
            details={"lineage_node_id": str(getattr(lineage_node, "id", ""))},
            retryable=False,
        )

    def _collect_delete_impacted_nodes(
        self,
        *,
        cart_id: UUID,
        lineage_node_id: UUID,
        include_descendants: bool,
    ) -> list[ImpactedNode]:
        target_node = self._load_lineage_node(lineage_node_id=lineage_node_id)
        node_by_id, children_by_parent = system_variant_crud._build_tree_index(self.db)
        subtree_ids = system_variant_crud._collect_subtree_ids(
            root_lineage_node_id=target_node.id,
            children_by_parent=children_by_parent,
        )
        impacted: dict[UUID, ImpactedNode] = {}

        descendant_ids = sorted(
            (node_id for node_id in subtree_ids if node_id != target_node.id),
            key=str,
        )
        if descendant_ids:
            direct_reason = (
                LINEAGE_PARENT_MISSING
                if descendant_ids
                else SELECTED_LEAF_DELETED
            )
            impacted[target_node.id] = ImpactedNode(
                lineage_node_id=target_node.id,
                display_name=system_variant_crud._node_display_name(target_node),
                impact_reason_code=direct_reason,
                impact_scope="direct",
            )

        if include_descendants:
            for descendant_id in descendant_ids:
                descendant = node_by_id.get(descendant_id)
                if descendant is None:
                    continue
                if system_variant_crud._node_resolution_state(descendant) == "auto_removed":
                    continue
                impacted[descendant_id] = ImpactedNode(
                    lineage_node_id=descendant_id,
                    display_name=system_variant_crud._node_display_name(descendant),
                    impact_reason_code=(
                        SELECTED_LEAF_DELETED
                        if system_variant_crud._is_leaf_node(
                            lineage_node_id=descendant_id,
                            children_by_parent=children_by_parent,
                            subtree_ids=subtree_ids,
                        )
                        else DESCENDANT_WILL_BE_REMOVED
                    ),
                    impact_scope="descendant",
                )

        project_rows = [
            row
            for row in system_variant_crud._project_rows_for_subtree(
                self.db,
                cart_id=cart_id,
                subtree_ids=subtree_ids,
            )
            if str(getattr(row, "resolution_state", "active") or "active") != "auto_removed"
        ]
        for row in project_rows:
            effective_target_id = system_variant_crud._normalize_uuid_value(
                getattr(row, "effective_cart_selection_target_lineage_node_id", None)
            )
            candidate_id = effective_target_id or getattr(row, "lineage_node_id", None)
            candidate = node_by_id.get(candidate_id) if candidate_id is not None else None
            if candidate is None or candidate.id in impacted:
                continue
            impacted[candidate.id] = ImpactedNode(
                lineage_node_id=candidate.id,
                display_name=system_variant_crud._node_display_name(candidate),
                impact_reason_code=SELECTED_LEAF_DELETED,
                impact_scope="direct" if candidate.id == target_node.id else "descendant",
            )

        return [
            impacted[node_id]
            for node_id in sorted(impacted, key=str)
        ]

    def _collect_publish_or_activate_impacts(
        self,
        *,
        cart_id: UUID,
        action: str,
    ) -> list[ImpactedNode]:
        node_by_id, _ = system_variant_crud._build_tree_index(self.db)
        impacted: dict[UUID, ImpactedNode] = {}
        impact_scope = "publish" if action == "publish_draft" else "active"

        project_system_rows = (
            self.db.query(CartSystem)
            .filter(CartSystem.cart_id == cart_id)
            .all()
        )
        for row in project_system_rows:
            reason_code = str(getattr(row, "invalidation_reason_code", "") or "")
            if not reason_code and str(getattr(row, "resolution_state", "active") or "active") == "auto_removed":
                reason_code = REQUIRED_ANCESTOR_INACTIVE
            lineage_node_id = system_variant_crud._normalize_uuid_value(
                getattr(row, "effective_cart_selection_target_lineage_node_id", None)
            ) or system_variant_crud._normalize_uuid_value(getattr(row, "lineage_node_id", None))
            if not reason_code or lineage_node_id is None or lineage_node_id in impacted:
                continue
            node = node_by_id.get(lineage_node_id)
            impacted[lineage_node_id] = ImpactedNode(
                lineage_node_id=lineage_node_id,
                display_name=(
                    system_variant_crud._node_display_name(node)
                    if node is not None
                    else str(lineage_node_id)
                ),
                impact_reason_code=reason_code,
                impact_scope=impact_scope,
            )

        project_product_rows = (
            self.db.query(CartProduct)
            .filter(CartProduct.cart_id == cart_id)
            .all()
        )
        for row in project_product_rows:
            lineage_node_id = system_variant_crud._normalize_uuid_value(
                getattr(row, "provenance_lineage_node_id", None)
            )
            reason_code = str(getattr(row, "invalidation_reason_code", "") or "")
            if lineage_node_id is None or not reason_code or lineage_node_id in impacted:
                continue
            node = node_by_id.get(lineage_node_id)
            impacted[lineage_node_id] = ImpactedNode(
                lineage_node_id=lineage_node_id,
                display_name=(
                    system_variant_crud._node_display_name(node)
                    if node is not None
                    else str(lineage_node_id)
                ),
                impact_reason_code=reason_code,
                impact_scope=impact_scope,
            )

        return [
            impacted[node_id]
            for node_id in sorted(impacted, key=str)
        ]

    def _preview_response(
        self,
        *,
        cart_id: UUID,
        actor_id: UUID | None,
        confirmation_subject_id: UUID,
        action: str,
        target_lineage_node_id: UUID | None,
        expected_revision: int,
        impacted_nodes: list[ImpactedNode],
        requires_confirmation: bool,
    ) -> SubChildImpactPreviewReadModel:
        confirmation = runtime_crud.mint_impact_confirmation(
            self.db,
            cart_id=cart_id,
            lineage_node_id=confirmation_subject_id,
            action=action,
            impacted_nodes=impacted_nodes,
            expected_revision=expected_revision,
            requires_confirmation=requires_confirmation,
        )
        self._record_impact_observability(
            cart_id=cart_id,
            actor_id=actor_id,
            event_name="lineage_impact_preview",
            outcome="confirmation_required" if requires_confirmation else "ready",
            action=action,
            target_lineage_node_id=target_lineage_node_id,
            expected_revision=expected_revision,
            impacted_nodes=impacted_nodes,
            requires_confirmation=requires_confirmation,
            details={
                "impact_hash": confirmation.impact_hash,
            },
        )
        return SubChildImpactPreviewReadModel(
            action=action,
            target_lineage_node_id=target_lineage_node_id,
            impact_hash=confirmation.impact_hash,
            requires_confirmation=confirmation.requires_confirmation,
            confirmation_token=confirmation.confirmation_token,
            confirmation_expires_at=confirmation.confirmation_expires_at,
            transition_surface="approval_transition_only",
            impacted_nodes=[
                ImpactedNodeReadModel(**item)
                for item in confirmation.impacted_nodes
            ],
            blocking_errors=[],
        )

    def preview_sub_child_impact(
        self,
        *,
        lineage_node_id: UUID,
        cart_id: UUID,
        payload: SubChildImpactPreviewRequest,
        actor,
    ) -> SubChildImpactPreviewReadModel:
        """Transition-only preview surface; not authoritative for computed-system add flow."""
        cart = self._ensure_project_access(cart_id=cart_id, actor=actor)
        try:
            if payload.action == "delete_sub_child":
                if payload.target_lineage_node_id != lineage_node_id:
                    raise_contract_error(
                        status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                        error_code="LINEAGE_INVARIANT_VIOLATION",
                        message="Impact preview target does not match the route target.",
                        details={
                            "lineage_node_id": str(lineage_node_id),
                            "target_lineage_node_id": str(payload.target_lineage_node_id),
                        },
                        retryable=False,
                    )
                target_node = self._load_lineage_node(lineage_node_id=lineage_node_id)
                self._assert_delete_allowed(lineage_node=target_node)
                self._assert_delete_preview_revision(
                    lineage_node=target_node,
                    expected_revision=payload.expected_revision,
                )
                impacted_nodes = self._collect_delete_impacted_nodes(
                    cart_id=cart_id,
                    lineage_node_id=lineage_node_id,
                    include_descendants=payload.include_descendants,
                )
                return self._preview_response(
                    cart_id=cart.id,
                    actor_id=getattr(actor, "id", None),
                    confirmation_subject_id=lineage_node_id,
                    action=payload.action,
                    target_lineage_node_id=lineage_node_id,
                    expected_revision=payload.expected_revision,
                    impacted_nodes=impacted_nodes,
                    requires_confirmation=bool(impacted_nodes),
                )

            if int(getattr(cart, "cart_revision", 0) or 0) != max(int(payload.expected_revision), 0):
                raise_contract_error(
                    status_code=status.HTTP_409_CONFLICT,
                    error_code="APPROVAL_FRESHNESS_FAILED",
                    message="Impact preview is stale; refresh before retrying.",
                    details={
                        "cart_id": str(cart.id),
                        "expected_revision": max(int(payload.expected_revision), 0),
                        "actual_revision": int(getattr(cart, "cart_revision", 0) or 0),
                    },
                    retryable=True,
                )
            self._load_lineage_node(lineage_node_id=lineage_node_id)
            impacted_nodes = self._collect_publish_or_activate_impacts(
                cart_id=cart.id,
                action=payload.action,
            )
            return self._preview_response(
                cart_id=cart.id,
                actor_id=getattr(actor, "id", None),
                confirmation_subject_id=cart.id,
                action=payload.action,
                target_lineage_node_id=lineage_node_id,
                expected_revision=payload.expected_revision,
                impacted_nodes=impacted_nodes,
                requires_confirmation=bool(impacted_nodes),
            )
        except HTTPException as exc:
            detail = getattr(exc, "detail", {}) or {}
            self._record_impact_observability(
                cart_id=cart.id,
                actor_id=getattr(actor, "id", None),
                event_name="lineage_impact_preview",
                outcome="failed",
                action=payload.action,
                target_lineage_node_id=lineage_node_id,
                expected_revision=payload.expected_revision,
                error_code=str(detail.get("error_code") or "LINEAGE_IMPACT_PREVIEW_FAILED"),
                details=dict(detail.get("details", {}) or {}),
            )
            raise

    def preview_publish_or_activate_impact(
        self,
        *,
        cart_id: UUID,
        action: str,
        expected_revision: int,
        actor,
    ) -> SubChildImpactPreviewReadModel:
        cart = self._ensure_project_access(cart_id=cart_id, actor=actor)
        try:
            if int(getattr(cart, "cart_revision", 0) or 0) != max(int(expected_revision), 0):
                raise_contract_error(
                    status_code=status.HTTP_409_CONFLICT,
                    error_code="APPROVAL_FRESHNESS_FAILED",
                    message="Impact preview is stale; refresh before retrying.",
                    details={
                        "cart_id": str(cart.id),
                        "expected_revision": max(int(expected_revision), 0),
                        "actual_revision": int(getattr(cart, "cart_revision", 0) or 0),
                    },
                    retryable=True,
                )
            impacted_nodes = self._collect_publish_or_activate_impacts(
                cart_id=cart.id,
                action=action,
            )
            return self._preview_response(
                cart_id=cart.id,
                actor_id=getattr(actor, "id", None),
                confirmation_subject_id=cart.id,
                action=action,
                target_lineage_node_id=None,
                expected_revision=expected_revision,
                impacted_nodes=impacted_nodes,
                requires_confirmation=bool(impacted_nodes),
            )
        except HTTPException as exc:
            detail = getattr(exc, "detail", {}) or {}
            self._record_impact_observability(
                cart_id=cart.id,
                actor_id=getattr(actor, "id", None),
                event_name="lineage_impact_preview",
                outcome="failed",
                action=action,
                target_lineage_node_id=None,
                expected_revision=expected_revision,
                error_code=str(detail.get("error_code") or "LINEAGE_IMPACT_PREVIEW_FAILED"),
                details=dict(detail.get("details", {}) or {}),
            )
            raise

    def delete_sub_child_with_confirmation(
        self,
        *,
        sub_child_lineage_node_id: UUID,
        cart_id: UUID,
        expected_parent_revision: int,
        confirmation_token: Optional[str],
        actor,
    ) -> SubChildWriteResultModel:
        cart = self._ensure_project_access(cart_id=cart_id, actor=actor)
        try:
            target_node = self._load_lineage_node(lineage_node_id=sub_child_lineage_node_id)
            self._assert_delete_allowed(lineage_node=target_node)
            self._assert_delete_commit_revision(
                lineage_node=target_node,
                expected_parent_revision=expected_parent_revision,
            )

            if system_variant_crud._node_resolution_state(target_node) == "auto_removed":
                return system_variant_crud.build_sub_child_write_result(
                    system_variant_crud.SubChildWriteCartion(
                        lineage_node=target_node,
                        effective_target_lineage_node_id=sub_child_lineage_node_id,
                        ancestor_context_lineage_node_ids=[],
                        revision=int(getattr(target_node, "revision", 0) or 0),
                        source_kind=system_variant_crud._node_source_kind(target_node),
                        resolution_state="auto_removed",
                    )
                )

            impacted_nodes = self._collect_delete_impacted_nodes(
                cart_id=cart.id,
                lineage_node_id=sub_child_lineage_node_id,
                include_descendants=True,
            )
            if impacted_nodes:
                runtime_crud.consume_impact_confirmation(
                    self.db,
                    cart_id=cart.id,
                    lineage_node_id=sub_child_lineage_node_id,
                    confirmation_token=confirmation_token,
                    expected_revision=expected_parent_revision,
                    action="delete_sub_child",
                    expected_impact_hash=runtime_crud.build_impact_hash(
                        action="delete_sub_child",
                        lineage_node_id=sub_child_lineage_node_id,
                        expected_revision=expected_parent_revision,
                        impacted_nodes=impacted_nodes,
                    ),
                )

            node_by_id, children_by_parent = system_variant_crud._build_tree_index(self.db)
            subtree_ids = system_variant_crud._collect_subtree_ids(
                root_lineage_node_id=target_node.id,
                children_by_parent=children_by_parent,
            )
            subtree_nodes = sorted(
                (node_by_id[node_id] for node_id in subtree_ids if node_id in node_by_id),
                key=lambda item: (
                    int(getattr(item, "depth", 0) or 0),
                    str(getattr(item, "id", "")),
                ),
                reverse=True,
            )
            for node in subtree_nodes:
                legacy_variant = getattr(node, "legacy_system_variant", None)
                if legacy_variant is not None:
                    legacy_variant.is_active = False
                    self.db.add(legacy_variant)
                node.is_active = False
                node.lineage_status_reason = "SUB_CHILD_DELETED"
                system_variant_crud._sync_lineage_persistence_fields(
                    self.db,
                    lineage_node=node,
                    display_name=system_variant_crud._node_display_name(node),
                    reason_variant_code=system_variant_crud._node_reason_variant_code(node),
                    source_kind=system_variant_crud._node_source_kind(node),
                    resolution_state="auto_removed",
                    template_lineage_node_id=system_variant_crud._node_template_lineage_node_id(node),
                    cart_scope_id=getattr(node, "cart_scope_id", None),
                    increment_revision=True,
                )

            parent_id = getattr(target_node, "parent_id", None)
            parent_node = node_by_id.get(parent_id) if parent_id is not None else None
            if parent_node is not None:
                system_variant_crud._sync_lineage_persistence_fields(
                    self.db,
                    lineage_node=parent_node,
                    increment_revision=True,
                    cart_scope_id=getattr(parent_node, "cart_scope_id", None),
                )

            stale_summary = cart_pricing_hooks.mark_impacted_rows_stale(
                db=self.db,
                cart_id=cart.id,
                impacted_nodes=impacted_nodes,
                actor=actor,
                commit=False,
            )
            self._record_impact_observability(
                cart_id=cart.id,
                actor_id=getattr(actor, "id", None),
                event_name="lineage_impact_delete",
                outcome="deleted",
                action="delete_sub_child",
                target_lineage_node_id=sub_child_lineage_node_id,
                expected_revision=expected_parent_revision,
                impacted_nodes=impacted_nodes,
                requires_confirmation=bool(impacted_nodes),
                details=stale_summary,
            )
            self.db.commit()
            self.db.refresh(target_node)
            if parent_node is not None:
                self.db.refresh(parent_node)
            return system_variant_crud.build_sub_child_write_result(
                system_variant_crud.SubChildWriteCartion(
                    lineage_node=target_node,
                    effective_target_lineage_node_id=(
                        parent_node.id if parent_node is not None else target_node.id
                    ),
                    ancestor_context_lineage_node_ids=(
                        [parent_node.id] if parent_node is not None else []
                    ),
                    revision=system_variant_crud._variant_revision_for_node(target_node),
                    source_kind=system_variant_crud._node_source_kind(target_node),
                    resolution_state=system_variant_crud._node_resolution_state(target_node),
                )
            )
        except HTTPException as exc:
            detail = getattr(exc, "detail", {}) or {}
            self._record_impact_observability(
                cart_id=cart.id,
                actor_id=getattr(actor, "id", None),
                event_name="lineage_impact_delete",
                outcome="failed",
                action="delete_sub_child",
                target_lineage_node_id=sub_child_lineage_node_id,
                expected_revision=expected_parent_revision,
                error_code=str(detail.get("error_code") or "LINEAGE_IMPACT_DELETE_FAILED"),
                details=dict(detail.get("details", {}) or {}),
            )
            raise
