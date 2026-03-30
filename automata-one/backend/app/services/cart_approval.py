from __future__ import annotations

import hashlib
import json
import logging
from collections import Counter
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from threading import Lock, Thread
from typing import Any, Literal, Optional
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.core.exceptions import (
    FailedStockTxError,
    InProgressStockTxError,
    InsufficientStockError,
    PriceSyncRequiredError,
    CartRequirementsValidationError,
)
from app.crud import cart_approval_observability as approval_observability_crud
from app.crud import cart_approval_runtime as approval_runtime_crud
from app.crud import order as order_crud
from app.crud.cart import refresh_project_price_snapshots
from app.crud.order_pricing_snapshot import (
    build_generated_pricing_snapshot_payload,
    create_generated_pricing_snapshot,
    get_latest_pricing_snapshot,
)
from app.db.session import SessionLocal
from app.models.app_user import AppUser
from app.models.cart import (
    Cart,
    CartSystem,
    CartSystemGlass,
    CartSystemMaterial,
    CartSystemProfile,
    CartSystemRemote,
)
from app.models.system import SystemLineageNode
from app.schemas.activity import ActivityCreateIn
from app.schemas.inventory import ProfileDeductionIn
from app.schemas.cart import OptimizationDeductionIn
from app.schemas.cart_approval import (
    ApprovalCartSummaryOut,
    ApprovalContextResponse,
    ApprovalPendingOut,
    ApprovalPricingSyncOut,
    ApprovalRoleViewOut,
    AutoRemovalReasonCount,
    AutoRemovalSummaryReadModel,
    CartOpenResolveResponse,
    CartRowReadModel,
    ApproveCartRequest,
    ApproveCartResponse,
    CartApplyLeafRequest,
    CartApplyLeafWriteResultModel,
    CartImpactPreviewReadModel,
    CartImpactPreviewRequest,
    SubChildPublishImpactReadModel,
    SyncVisibilityReadModel,
)
from app.schemas.system import LeafEffectiveReadRequest
from app.services import activity as activity_service
from app.services import inventory as inventory_service
from app.services import cart_pricing
from app.services.lineage_resolution import LineageContractError, LineageResolutionService
from app.services.cart_pricing import (
    RetryCooldownError,
    clear_price_sync_retry_runtime_state,
    enforce_retry_cooldown,
    mark_project_prices_fresh,
    record_retry_cooldown_request,
)


PriceSyncTrigger = Literal["ON_OPEN", "ON_APPROVAL"]
_SYNC_RUNNING = "RUNNING"
_SYNC_FAILED = "FAILED"
_REVALIDATION_RUNNING = "FINAL_PRICE_REVALIDATION_RUNNING"
_COMMITTING = "APPROVAL_COMMITTING"
_APPROVED = "APPROVED"
_APPROVAL_FAILED = "FAILED"

_DEFAULT_SYNC_FAILED_MESSAGE = "Fiyat güncelleme tamamlanamadı."
_RETRY_COOLDOWN_MESSAGE = "Fiyat senkronu çok sık tekrar deneniyor. Lütfen birkaç saniye sonra yeniden deneyin."
_SYNC_JOBS_LOCK = Lock()
_SYNC_JOBS: dict[UUID, "_PriceSyncJobState"] = {}
_PENDING_APPROVALS_LOCK = Lock()
_PENDING_APPROVALS: dict[UUID, "_PendingApprovalState"] = {}
_FRESHNESS_TOKENS_LOCK = Lock()
_FRESHNESS_TOKENS: dict[UUID, dict[str, object]] = {}
_LINEAGE_PREVIEW_TOKENS_LOCK = Lock()
_LINEAGE_PREVIEW_TOKENS: dict[UUID, dict[str, object]] = {}
_LINEAGE_APPLY_REPLAYS_LOCK = Lock()
_LINEAGE_APPLY_REPLAYS: dict[UUID, dict[str, dict[str, object]]] = {}
_APPROVAL_AUDIT_LOCK = Lock()
_APPROVAL_AUDIT_EVENTS: list[dict[str, object]] = []
_APPROVAL_METRICS_LOCK = Lock()
_APPROVAL_METRICS: Counter[str] = Counter()
_RUNTIME_STATE_BACKEND: Literal["database", "memory"] = "database"
_OBSERVABILITY_BACKEND: Literal["database", "memory"] = "database"
FRESHNESS_TOKEN_TTL_SECONDS = 300
LINEAGE_PREVIEW_TOKEN_TTL_SECONDS = 300
logger = logging.getLogger(__name__)
APPROVAL_CONFIRMATION_AUTHORITY_SCOPE = "approval_only"
PROJECT_LINEAGE_APPLY_TRANSITION_NOTE = (
    "Transition-only lineage apply surface; primary happy path is computed-system submit."
)
_APPROVAL_AUTO_REMOVAL_REASON_CODES = {
    "SELECTED_LEAF_DELETED",
    "DESCENDANT_WILL_BE_REMOVED",
    "REQUIRED_ANCESTOR_INACTIVE",
    "LINEAGE_PARENT_MISSING",
    "LINEAGE_CYCLE_DETECTED",
    "LINEAGE_DEPTH_HARD_LIMIT_EXCEEDED",
    "TEMPLATE_REFERENCE_REMOVED",
}


class CartApprovalContractError(Exception):
    def __init__(
        self,
        *,
        status_code: int,
        code: str,
        message: str,
        retryable: bool = False,
        ui_action: Optional[str] = None,
        details: Optional[dict[str, object]] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.retryable = retryable
        self.ui_action = ui_action
        self.details = details or {}


class CartLineageApplyContractError(Exception):
    def __init__(
        self,
        *,
        status_code: int,
        code: str,
        message: str,
        details: Optional[dict[str, object]] = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or {}


def log_project_lineage_apply_event(event: str, payload: dict[str, object]) -> None:
    logger.info("project_lineage_apply_event", extra={"event": event, **payload})


class CartLineageApplyService:
    """Transition-only lineage apply surface; primary happy path is computed-system submit."""

    def __init__(self, db: Session | None = None) -> None:
        self.db = db

    def preview_application(
        self,
        *,
        cart_id: UUID,
        payload: CartImpactPreviewRequest,
        actor=None,
    ) -> CartImpactPreviewReadModel:
        impact_service = self._impact_service()
        try:
            canonical_leaf = self._load_and_validate_canonical_reference(payload=payload)
            impact_preview = impact_service.preview_lineage_leaf_application(
                cart_id=cart_id,
                payload=payload,
                canonical_leaf=canonical_leaf,
                actor=actor,
            )
            token_state = _issue_lineage_preview_tokens_with_db(
                cart_id=impact_preview.cart.id,
                lineage_node_id=payload.lineage_node_id,
                requires_confirmation=impact_preview.requires_confirmation,
                db=self.db,
            )
            return CartImpactPreviewReadModel(
                cart_id=impact_preview.cart.id,
                lineage_node_id=payload.lineage_node_id,
                lineage_revision=int(getattr(canonical_leaf, "lineage_revision", payload.lineage_revision)),
                pricing_delta=dict(impact_preview.pricing_delta),
                conflicts=[dict(item) for item in impact_preview.conflicts],
                freshness_token=str(token_state["freshness_token"]),
                impact_confirmation_token=(
                    str(token_state["impact_confirmation_token"])
                    if token_state.get("impact_confirmation_token") not in (None, "")
                    else None
                ),
            )
        except CartLineageApplyContractError:
            raise
        except LineageContractError as exc:
            raise CartLineageApplyContractError(
                status_code=exc.status_code,
                code=exc.code,
                message=exc.message,
                details=dict(exc.details or {}),
            ) from exc
        except HTTPException as exc:
            raise self._translate_http_contract_error(exc) from exc

    def apply_leaf(
        self,
        *,
        cart_id: UUID,
        payload: CartApplyLeafRequest,
        idempotency_key: str,
        actor=None,
    ) -> CartApplyLeafWriteResultModel:
        try:
            replay = self._load_idempotent_replay(
                cart_id=cart_id,
                idempotency_key=idempotency_key,
                payload=payload,
            )
            if replay is not None:
                return replay

            cart = self._ensure_project_access(cart_id=cart_id, actor=actor)
            canonical_leaf = self._load_and_validate_canonical_reference(payload=payload)
            self._assert_preview_tokens(cart_id=cart.id, payload=payload)
            tracking_context = (
                cart_pricing.suspend_price_stale_tracking(self.db)
                if isinstance(getattr(self.db, "info", None), dict)
                else nullcontext()
            )
            with tracking_context:
                project_system = self._persist_project_selection(
                    cart=cart,
                    payload=payload,
                    canonical_leaf=canonical_leaf,
                )
                self._mark_pricing_state_dirty(
                    cart=cart,
                    payload=payload,
                    actor=actor,
                )
                self._consume_preview_tokens(cart_id=cart.id, payload=payload)
                result = self._build_apply_result(
                    cart_id=cart.id,
                    project_system=project_system,
                    canonical_leaf=canonical_leaf,
                    status="applied",
                )
                self._store_idempotent_result(
                    cart_id=cart.id,
                    idempotency_key=idempotency_key,
                    payload=payload,
                    result=result,
                )
                if self.db is not None and hasattr(self.db, "commit"):
                    self.db.commit()
                return result
        except CartLineageApplyContractError:
            self._rollback_apply_transaction()
            raise
        except LineageContractError as exc:
            self._rollback_apply_transaction()
            raise CartLineageApplyContractError(
                status_code=exc.status_code,
                code=exc.code,
                message=exc.message,
                details=dict(exc.details or {}),
            ) from exc
        except HTTPException as exc:
            self._rollback_apply_transaction()
            raise self._translate_http_contract_error(exc) from exc
        except Exception:
            self._rollback_apply_transaction()
            raise

    def _impact_service(self):
        from app.services.template_lineage_impact import TemplateLineageImpactService

        return TemplateLineageImpactService(self.db)

    def _ensure_project_access(self, *, cart_id: UUID, actor) -> Cart:
        return self._impact_service().ensure_project_access(cart_id=cart_id, actor=actor)

    def _load_and_validate_canonical_reference(
        self,
        *,
        payload,
    ):
        canonical_leaf = LineageResolutionService(self.db).resolve_effective_leaf(
            lineage_node_id=payload.lineage_node_id,
            payload=LeafEffectiveReadRequest(
                system_variant_id=payload.system_variant_id,
                expected_lineage_revision=payload.lineage_revision,
                include=["formulas", "materials", "relations", "pricing_inputs"],
                strict_depth_guard=True,
            ),
        )
        actual_digest = str(getattr(canonical_leaf, "effective_payload_digest", "") or "")
        if actual_digest == payload.effective_payload_digest:
            return canonical_leaf
        log_project_lineage_apply_event(
            "effective_resolution_stale",
            {
                "cart_id": None,
                "lineage_node_id": str(payload.lineage_node_id),
                "expected_lineage_revision": int(payload.lineage_revision),
                "actual_lineage_revision": int(getattr(canonical_leaf, "lineage_revision", payload.lineage_revision)),
                "expected_effective_payload_digest": str(payload.effective_payload_digest),
                "actual_effective_payload_digest": actual_digest,
            },
        )
        raise CartLineageApplyContractError(
            status_code=412,
            code="EFFECTIVE_RESOLUTION_STALE",
            message="Effective resolution is stale.",
            details={
                "lineage_node_id": str(payload.lineage_node_id),
                "expected_lineage_revision": int(payload.lineage_revision),
                "actual_lineage_revision": int(getattr(canonical_leaf, "lineage_revision", payload.lineage_revision)),
                "expected_effective_payload_digest": payload.effective_payload_digest,
                "actual_effective_payload_digest": actual_digest,
            },
        )

    def _load_idempotent_replay(
        self,
        *,
        cart_id: UUID,
        idempotency_key: str,
        payload: CartApplyLeafRequest,
    ) -> CartApplyLeafWriteResultModel | None:
        replay = _get_lineage_apply_replay_with_db(
            cart_id=cart_id,
            idempotency_key=idempotency_key,
            db=self.db,
        )
        if not isinstance(replay, dict):
            return None
        request_fingerprint = self._build_lineage_apply_request_fingerprint(
            cart_id=cart_id,
            payload=payload,
        )
        stored_fingerprint = str(replay.get("request_fingerprint") or "")
        if stored_fingerprint and stored_fingerprint != request_fingerprint:
            raise CartLineageApplyContractError(
                status_code=409,
                code="IDEMPOTENCY_KEY_REUSED",
                message="Idempotency key was already used for a different apply request.",
                details={"cart_id": str(cart_id), "idempotency_key": idempotency_key},
            )
        result_payload = dict(replay.get("result_payload") or {})
        if not result_payload:
            return None
        log_project_lineage_apply_event(
            "idempotent_replay",
            {
                "cart_id": str(cart_id),
                "idempotency_key": idempotency_key,
                "lineage_node_id": str(payload.lineage_node_id),
            },
        )
        result_payload["status"] = "idempotent_replay"
        return CartApplyLeafWriteResultModel.parse_obj(result_payload)

    def _build_lineage_apply_request_fingerprint(
        self,
        *,
        cart_id: UUID,
        payload: CartApplyLeafRequest,
    ) -> str:
        fingerprint_payload = {
            "cart_id": str(cart_id),
            "system_variant_id": str(payload.system_variant_id),
            "lineage_node_id": str(payload.lineage_node_id),
            "lineage_revision": int(payload.lineage_revision),
            "effective_payload_digest": str(payload.effective_payload_digest),
            "application_mode": str(payload.application_mode),
        }
        serialized = json.dumps(
            fingerprint_payload,
            sort_keys=True,
            separators=(",", ":"),
        )
        return f"sha256:{hashlib.sha256(serialized.encode('utf-8')).hexdigest()}"

    def _persist_project_selection(
        self,
        *,
        cart: Cart,
        payload: CartApplyLeafRequest,
        canonical_leaf,
    ) -> CartSystem:
        project_system = self._load_apply_target_project_system(
            cart_id=cart.id,
            system_variant_id=payload.system_variant_id,
            lineage_node_id=payload.lineage_node_id,
        )
        lineage_path = [
            UUID(str(value))
            for value in list(getattr(getattr(canonical_leaf, "resolved_leaf", None), "lineage_path", []) or [])
        ]
        parent_lineage_node_id = lineage_path[-2] if len(lineage_path) >= 2 else None
        source_row = (
            self.db.query(SystemLineageNode)
            .filter(SystemLineageNode.id == payload.lineage_node_id)
            .first()
            if self.db is not None and hasattr(self.db, "query")
            else None
        )
        project_system.system_variant_id = payload.system_variant_id
        project_system.lineage_node_id = payload.lineage_node_id
        project_system.parent_lineage_node_id = parent_lineage_node_id
        project_system.effective_cart_selection_target_lineage_node_id = payload.lineage_node_id
        project_system.ancestor_context_lineage_node_ids = lineage_path[:-1]
        project_system.same_source_group_id = (
            str(getattr(source_row, "same_source_group_id", "") or "")
            or str(getattr(project_system, "same_source_group_id", "") or "")
            or f"grp:{payload.lineage_node_id}"
        )
        project_system.selection_revision = int(getattr(project_system, "selection_revision", 0) or 0) + 1
        project_system.pinned_lineage_revision = int(getattr(canonical_leaf, "lineage_revision", payload.lineage_revision))
        project_system.effective_payload_digest = str(getattr(canonical_leaf, "effective_payload_digest", payload.effective_payload_digest))
        project_system.application_mode = payload.application_mode
        project_system.source_kind = (
            str(getattr(source_row, "source_kind", "") or "")
            or str(getattr(project_system, "source_kind", "") or "local")
        )
        project_system.resolution_state = "active"
        project_system.invalidation_reason_code = None
        self.db.add(project_system)

        for model in (
            CartSystemProfile,
            CartSystemGlass,
            CartSystemMaterial,
            CartSystemRemote,
        ):
            field_name = "is_cart_active"
            if self.db is not None and hasattr(self.db, "query"):
                (
                    self.db.query(model)
                    .filter(model.cart_system_id == project_system.id)
                    .update({field_name: True}, synchronize_session=False)
                )
        if self.db is not None and hasattr(self.db, "flush"):
            self.db.flush()
        return project_system

    def _load_apply_target_project_system(
        self,
        *,
        cart_id: UUID,
        system_variant_id: UUID,
        lineage_node_id: UUID,
    ) -> CartSystem:
        rows = (
            self.db.query(CartSystem)
            .filter(
                CartSystem.cart_id == cart_id,
                CartSystem.system_variant_id == system_variant_id,
            )
            .order_by(CartSystem.updated_at.desc(), CartSystem.created_at.desc(), CartSystem.id.asc())
            .all()
        )
        if not rows:
            raise CartLineageApplyContractError(
                status_code=404,
                code="PROJECT_APPLY_TARGET_NOT_FOUND",
                message="Cart apply target does not exist for this canonical reference.",
                details={
                    "cart_id": str(cart_id),
                    "system_variant_id": str(system_variant_id),
                },
            )
        for row in rows:
            effective_target = (
                getattr(row, "effective_cart_selection_target_lineage_node_id", None)
                or getattr(row, "lineage_node_id", None)
            )
            if effective_target == lineage_node_id:
                return row
        for row in rows:
            if str(getattr(row, "resolution_state", "active") or "active") != "auto_removed":
                return row
        return rows[0]

    def _mark_pricing_state_dirty(
        self,
        *,
        cart: Cart,
        payload: CartApplyLeafRequest,
        actor,
    ):
        actor_id = getattr(actor, "id", None) or getattr(cart, "created_by", None)
        tracking_context = (
            cart_pricing.suspend_price_stale_tracking(self.db)
            if isinstance(getattr(self.db, "info", None), dict)
            else nullcontext()
        )
        with tracking_context:
            snapshot = (
                get_latest_pricing_snapshot(self.db, cart_id=cart.id)
                if self.db is not None and hasattr(self.db, "query")
                else None
            )
            if snapshot is None and actor_id is not None:
                snapshot = create_generated_pricing_snapshot(
                    self.db,
                    cart_id=cart.id,
                    actor_id=actor_id,
                    commit=False,
                )
            if snapshot is not None:
                snapshot.recompute_state = "pending_recompute"
                snapshot.invalidation_reason_code = "LINEAGE_APPLY_PENDING"
                snapshot.source_lineage_revision = int(payload.lineage_revision)
                self.db.add(snapshot)
            cart.price_stale = True
            cart.cart_revision = int(getattr(cart, "cart_revision", 0) or 0) + 1
            self.db.add(cart)
            if self.db is not None and hasattr(self.db, "flush"):
                self.db.flush()
            return snapshot

    def _consume_preview_tokens(
        self,
        *,
        cart_id: UUID,
        payload: CartApplyLeafRequest,
    ) -> dict[str, object]:
        try:
            return _consume_lineage_preview_tokens_with_db(
                cart_id=cart_id,
                lineage_node_id=payload.lineage_node_id,
                freshness_token=payload.freshness_token,
                impact_confirmation_token=payload.impact_confirmation_token,
                db=self.db,
            )
        except ValueError as exc:
            reason = str(exc)
            if reason == "LINEAGE_PREVIEW_STALE":
                log_project_lineage_apply_event(
                    "effective_resolution_stale",
                    {
                        "cart_id": str(cart_id),
                        "lineage_node_id": str(payload.lineage_node_id),
                        "reason": reason,
                    },
                )
                raise CartLineageApplyContractError(
                    status_code=412,
                    code="EFFECTIVE_RESOLUTION_STALE",
                    message="Preview freshness token is stale.",
                    details={
                        "cart_id": str(cart_id),
                        "lineage_node_id": str(payload.lineage_node_id),
                    },
                ) from exc
            if reason == "LINEAGE_IMPACT_CONFIRMATION_REQUIRED":
                log_project_lineage_apply_event(
                    "impact_confirmation_required",
                    {
                        "cart_id": str(cart_id),
                        "lineage_node_id": str(payload.lineage_node_id),
                    },
                )
                raise CartLineageApplyContractError(
                    status_code=428,
                    code="IMPACT_CONFIRMATION_REQUIRED",
                    message="Apply requires explicit impact confirmation.",
                    details={
                        "cart_id": str(cart_id),
                        "lineage_node_id": str(payload.lineage_node_id),
                    },
                ) from exc
            if reason == "LINEAGE_IMPACT_CONFIRMATION_EXPIRED":
                raise CartLineageApplyContractError(
                    status_code=409,
                    code="IMPACT_CONFIRMATION_EXPIRED",
                    message="Impact confirmation expired; re-run preview before retrying.",
                    details={
                        "cart_id": str(cart_id),
                        "lineage_node_id": str(payload.lineage_node_id),
                    },
                ) from exc
            raise

    def _assert_preview_tokens(
        self,
        *,
        cart_id: UUID,
        payload: CartApplyLeafRequest,
    ) -> dict[str, object]:
        token_state = _get_lineage_preview_token_state_with_db(cart_id, db=self.db)
        expires_at = _deserialize_datetime(
            token_state.get("expires_at") if isinstance(token_state, dict) else None
        )
        if (
            not isinstance(token_state, dict)
            or token_state.get("lineage_node_id") != payload.lineage_node_id
            or str(token_state.get("freshness_token") or "") != str(payload.freshness_token)
            or bool(token_state.get("token_consumed", False))
            or expires_at is None
            or expires_at <= _now_utc()
        ):
            log_project_lineage_apply_event(
                "effective_resolution_stale",
                {
                    "cart_id": str(cart_id),
                    "lineage_node_id": str(payload.lineage_node_id),
                    "reason": "preview_token_stale",
                },
            )
            raise CartLineageApplyContractError(
                status_code=412,
                code="EFFECTIVE_RESOLUTION_STALE",
                message="Preview freshness token is stale.",
                details={
                    "cart_id": str(cart_id),
                    "lineage_node_id": str(payload.lineage_node_id),
                },
            )
        required_confirmation = token_state.get("impact_confirmation_token")
        if required_confirmation not in (None, ""):
            if not payload.impact_confirmation_token:
                log_project_lineage_apply_event(
                    "impact_confirmation_required",
                    {
                        "cart_id": str(cart_id),
                        "lineage_node_id": str(payload.lineage_node_id),
                    },
                )
                raise CartLineageApplyContractError(
                    status_code=428,
                    code="IMPACT_CONFIRMATION_REQUIRED",
                    message="Apply requires explicit impact confirmation.",
                    details={
                        "cart_id": str(cart_id),
                        "lineage_node_id": str(payload.lineage_node_id),
                    },
                )
            if str(required_confirmation) != str(payload.impact_confirmation_token):
                raise CartLineageApplyContractError(
                    status_code=409,
                    code="IMPACT_CONFIRMATION_EXPIRED",
                    message="Impact confirmation expired; re-run preview before retrying.",
                    details={
                        "cart_id": str(cart_id),
                        "lineage_node_id": str(payload.lineage_node_id),
                    },
                )
        return token_state

    def _store_idempotent_result(
        self,
        *,
        cart_id: UUID,
        idempotency_key: str,
        payload: CartApplyLeafRequest,
        result: CartApplyLeafWriteResultModel,
    ) -> None:
        _store_lineage_apply_replay_with_db(
            cart_id=cart_id,
            idempotency_key=idempotency_key,
            request_fingerprint=self._build_lineage_apply_request_fingerprint(
                cart_id=cart_id,
                payload=payload,
            ),
            result_payload=result.dict(),
            db=self.db,
        )

    def _build_apply_result(
        self,
        *,
        cart_id: UUID,
        project_system: CartSystem,
        canonical_leaf,
        status: Literal["applied", "idempotent_replay"],
    ) -> CartApplyLeafWriteResultModel:
        application_id = uuid4()
        return CartApplyLeafWriteResultModel(
            cart_id=cart_id,
            application_id=application_id,
            project_sellable_product_id=project_system.id,
            lineage_node_id=project_system.lineage_node_id,
            lineage_revision=int(getattr(canonical_leaf, "lineage_revision", 0) or 0),
            status=status,
        )

    def _rollback_apply_transaction(self) -> None:
        if self.db is not None and hasattr(self.db, "rollback"):
            self.db.rollback()

    def _translate_http_contract_error(
        self,
        exc: HTTPException,
    ) -> CartLineageApplyContractError:
        detail = getattr(exc, "detail", {}) or {}
        if isinstance(detail, dict):
            return CartLineageApplyContractError(
                status_code=int(getattr(exc, "status_code", 500)),
                code=str(detail.get("error_code") or "PROJECT_LINEAGE_APPLY_FAILED"),
                message=str(detail.get("message") or "Cart lineage apply request failed."),
                details=dict(detail.get("details", {}) or {}),
            )
        return CartLineageApplyContractError(
            status_code=int(getattr(exc, "status_code", 500)),
            code="PROJECT_LINEAGE_APPLY_FAILED",
            message=str(detail or "Cart lineage apply request failed."),
            details={},
        )


@dataclass(frozen=True)
class _PriceSyncJobState:
    status: Literal["RUNNING", "FAILED"]
    trigger: PriceSyncTrigger
    updated_at: datetime
    error_message: Optional[str] = None


@dataclass(frozen=True)
class LegacyApprovalOptions:
    priority: str = "normal"
    due_date: Optional[datetime] = None
    profile_deductions: Optional[list[ProfileDeductionIn]] = None
    other_material_deductions: Optional[list[OptimizationDeductionIn]] = None
    other_material_engine_key: Optional[str] = None


@dataclass(frozen=True)
class _PendingApprovalState:
    status: Literal[
        "FINAL_PRICE_REVALIDATION_RUNNING",
        "APPROVAL_COMMITTING",
        "FAILED",
        "APPROVED",
    ]
    actor_id: UUID
    updated_at: datetime
    request_retained: bool = True
    error_message: Optional[str] = None
    client_request_id: Optional[str] = None
    order_id: Optional[str] = None
    approved_at: Optional[datetime] = None
    inventory_resolution: Optional[str] = None
    idempotent_reuse: bool = False
    legacy_options: Optional[LegacyApprovalOptions] = None


@dataclass(frozen=True)
class ApprovalExecutionResult:
    order_id: str
    approved_at: Optional[datetime]
    idempotent_reuse: bool
    inventory_resolution: Optional[str] = None
    snapshot_version_id: Optional[str] = None


@dataclass(frozen=True)
class ApprovalFreshnessEvaluation:
    cart_id: UUID
    cart_revision: int
    freshness_state: Literal["fresh", "stale", "blocked"]
    blocking_reason_codes: list[str]
    blocking_rows_count: int
    checked_at: datetime


def _using_memory_runtime_state() -> bool:
    return _RUNTIME_STATE_BACKEND == "memory"


def _using_memory_observability() -> bool:
    return _OBSERVABILITY_BACKEND == "memory"


def _runtime_db(db: Session | None) -> Session:
    if db is None:
        raise RuntimeError("A database session is required for durable approval runtime state.")
    return db


def _observability_db(db: Session | None) -> Session:
    if db is not None:
        return db
    return SessionLocal()


def _serialize_datetime(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.astimezone(timezone.utc).isoformat()


def _deserialize_datetime(value: object) -> datetime | None:
    if value in (None, ""):
        return None
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _serialize_legacy_options(
    legacy_options: LegacyApprovalOptions | None,
) -> dict[str, object] | None:
    if legacy_options is None:
        return None
    return {
        "priority": legacy_options.priority,
        "due_date": _serialize_datetime(legacy_options.due_date),
        "profile_deductions": [
            row.dict(exclude_none=True)
            for row in (legacy_options.profile_deductions or [])
        ],
        "other_material_deductions": [
            row.dict(exclude_none=True)
            for row in (legacy_options.other_material_deductions or [])
        ],
        "other_material_engine_key": legacy_options.other_material_engine_key,
    }


def _deserialize_legacy_options(payload: object) -> LegacyApprovalOptions | None:
    if not isinstance(payload, dict):
        return None
    return LegacyApprovalOptions(
        priority=str(payload.get("priority") or "normal"),
        due_date=_deserialize_datetime(payload.get("due_date")),
        profile_deductions=[
            ProfileDeductionIn(**row)
            for row in list(payload.get("profile_deductions") or [])
            if isinstance(row, dict)
        ]
        or None,
        other_material_deductions=[
            OptimizationDeductionIn(**row)
            for row in list(payload.get("other_material_deductions") or [])
            if isinstance(row, dict)
        ]
        or None,
        other_material_engine_key=(
            str(payload.get("other_material_engine_key"))
            if payload.get("other_material_engine_key") not in (None, "")
            else None
        ),
    )


def _serialize_sync_job_state(job_state: _PriceSyncJobState) -> dict[str, object]:
    return {
        "status": job_state.status,
        "trigger": job_state.trigger,
        "updated_at": _serialize_datetime(job_state.updated_at),
        "error_message": job_state.error_message,
    }


def _deserialize_sync_job_state(payload: object) -> _PriceSyncJobState | None:
    if not isinstance(payload, dict):
        return None
    status = str(payload.get("status") or "").upper()
    trigger = str(payload.get("trigger") or "").upper()
    if status not in {_SYNC_RUNNING, _SYNC_FAILED}:
        return None
    if trigger not in {"ON_OPEN", "ON_APPROVAL"}:
        return None
    return _PriceSyncJobState(
        status=status,
        trigger=trigger,
        updated_at=_deserialize_datetime(payload.get("updated_at")) or _now_utc(),
        error_message=(
            str(payload.get("error_message"))
            if payload.get("error_message") not in (None, "")
            else None
        ),
    )


def _serialize_pending_approval_state(
    approval_state: _PendingApprovalState,
) -> dict[str, object]:
    return {
        "status": approval_state.status,
        "actor_id": str(approval_state.actor_id),
        "updated_at": _serialize_datetime(approval_state.updated_at),
        "request_retained": bool(approval_state.request_retained),
        "error_message": approval_state.error_message,
        "client_request_id": approval_state.client_request_id,
        "order_id": approval_state.order_id,
        "approved_at": _serialize_datetime(approval_state.approved_at),
        "inventory_resolution": approval_state.inventory_resolution,
        "idempotent_reuse": bool(approval_state.idempotent_reuse),
        "legacy_options": _serialize_legacy_options(approval_state.legacy_options),
    }


def _deserialize_pending_approval_state(payload: object) -> _PendingApprovalState | None:
    if not isinstance(payload, dict):
        return None
    actor_id = payload.get("actor_id")
    if actor_id in (None, ""):
        return None
    status = str(payload.get("status") or "")
    if status not in {_REVALIDATION_RUNNING, _COMMITTING, _APPROVAL_FAILED, _APPROVED}:
        return None
    try:
        parsed_actor_id = UUID(str(actor_id))
    except (TypeError, ValueError):
        return None
    return _PendingApprovalState(
        status=status,
        actor_id=parsed_actor_id,
        updated_at=_deserialize_datetime(payload.get("updated_at")) or _now_utc(),
        request_retained=bool(payload.get("request_retained", True)),
        error_message=(
            str(payload.get("error_message"))
            if payload.get("error_message") not in (None, "")
            else None
        ),
        client_request_id=(
            str(payload.get("client_request_id"))
            if payload.get("client_request_id") not in (None, "")
            else None
        ),
        order_id=(
            str(payload.get("order_id"))
            if payload.get("order_id") not in (None, "")
            else None
        ),
        approved_at=_deserialize_datetime(payload.get("approved_at")),
        inventory_resolution=(
            str(payload.get("inventory_resolution"))
            if payload.get("inventory_resolution") not in (None, "")
            else None
        ),
        idempotent_reuse=bool(payload.get("idempotent_reuse", False)),
        legacy_options=_deserialize_legacy_options(payload.get("legacy_options")),
    )


def clear_project_approval_runtime_state(
    *,
    cart_id: Optional[UUID] = None,
    db: Session | None = None,
) -> None:
    if not _using_memory_runtime_state():
        runtime_db = _runtime_db(db) if db is not None else None
        if runtime_db is not None:
            approval_runtime_crud.clear_runtime_state(runtime_db, cart_id=cart_id)
            runtime_db.commit()
    if not _using_memory_observability():
        observability_db = db
        if observability_db is not None:
            approval_observability_crud.clear_audit_events(
                observability_db,
                cart_id=cart_id,
            )
            approval_observability_crud.clear_metric_counters(observability_db)
            clear_price_sync_retry_runtime_state(
                cart_id=cart_id,
                db=observability_db,
            )
            observability_db.commit()
    with _SYNC_JOBS_LOCK:
        if cart_id is None:
            _SYNC_JOBS.clear()
        else:
            _SYNC_JOBS.pop(cart_id, None)
    with _PENDING_APPROVALS_LOCK:
        if cart_id is None:
            _PENDING_APPROVALS.clear()
        else:
            _PENDING_APPROVALS.pop(cart_id, None)
    with _FRESHNESS_TOKENS_LOCK:
        if cart_id is None:
            _FRESHNESS_TOKENS.clear()
        else:
            _FRESHNESS_TOKENS.pop(cart_id, None)
    with _LINEAGE_PREVIEW_TOKENS_LOCK:
        if cart_id is None:
            _LINEAGE_PREVIEW_TOKENS.clear()
        else:
            _LINEAGE_PREVIEW_TOKENS.pop(cart_id, None)
    with _LINEAGE_APPLY_REPLAYS_LOCK:
        if cart_id is None:
            _LINEAGE_APPLY_REPLAYS.clear()
        else:
            _LINEAGE_APPLY_REPLAYS.pop(cart_id, None)
    with _APPROVAL_AUDIT_LOCK:
        if cart_id is None:
            _APPROVAL_AUDIT_EVENTS.clear()
        else:
            _APPROVAL_AUDIT_EVENTS[:] = [
                row for row in _APPROVAL_AUDIT_EVENTS if row.get("cart_id") != cart_id
            ]
    with _APPROVAL_METRICS_LOCK:
        _APPROVAL_METRICS.clear()
    clear_price_sync_retry_runtime_state(cart_id=cart_id, db=db)


def emit_approval_metric(
    *,
    event_name: str,
    outcome: str,
    cart_id: UUID | None = None,
    db: Session | None = None,
) -> None:
    key = f"{event_name}:{outcome}"
    with _APPROVAL_METRICS_LOCK:
        _APPROVAL_METRICS[key] += 1
        memory_count = _APPROVAL_METRICS[key]

    central_count = memory_count
    if not _using_memory_observability():
        managed_db = db is None
        observability_db = _observability_db(db)
        try:
            row = approval_observability_crud.increment_metric_counter(
                observability_db,
                metric_name=event_name,
                outcome=outcome,
                cart_id=cart_id,
            )
            central_count = int(row.count or 0)
            if managed_db:
                observability_db.commit()
        except Exception:
            if managed_db:
                observability_db.rollback()
            logger.exception(
                "approval_metric_sink_failed event=%s outcome=%s cart_id=%s",
                event_name,
                outcome,
                cart_id,
            )
        finally:
            if managed_db:
                observability_db.close()
    logger.info(
        "approval_metric event=%s outcome=%s cart_id=%s count=%s",
        event_name,
        outcome,
        cart_id,
        central_count,
    )


def get_approval_metrics_snapshot(*, db: Session | None = None) -> dict[str, int]:
    if not _using_memory_observability():
        managed_db = db is None
        observability_db = _observability_db(db)
        try:
            return approval_observability_crud.get_metric_snapshot(observability_db)
        except Exception:
            logger.exception("approval_metric_snapshot_failed")
        finally:
            if managed_db:
                observability_db.close()
    with _APPROVAL_METRICS_LOCK:
        return dict(_APPROVAL_METRICS)


def record_approval_audit(
    *,
    cart_id: UUID,
    actor_id: UUID | None,
    action: str,
    outcome: str,
    details: Optional[dict[str, object]] = None,
    reason_codes: Optional[list[str]] = None,
    source: str = "approval",
    db: Session | None = None,
) -> None:
    normalized_reason_codes = approval_observability_crud._normalize_reason_codes(reason_codes)
    payload = {
        "timestamp": _now_utc().isoformat(),
        "cart_id": cart_id,
        "actor_id": actor_id,
        "action": action,
        "outcome": outcome,
        "details": details or {},
        "reason_codes": normalized_reason_codes,
        "source": source,
    }
    with _APPROVAL_AUDIT_LOCK:
        _APPROVAL_AUDIT_EVENTS.append(payload)

    if not _using_memory_observability():
        managed_db = db is None
        observability_db = _observability_db(db)
        try:
            approval_observability_crud.create_audit_event(
                observability_db,
                cart_id=cart_id,
                actor_id=actor_id,
                action=action,
                outcome=outcome,
                details=details,
                reason_codes=normalized_reason_codes,
                source=source,
            )
            if managed_db:
                observability_db.commit()
        except Exception:
            if managed_db:
                observability_db.rollback()
            logger.exception(
                "approval_audit_sink_failed cart_id=%s action=%s outcome=%s",
                cart_id,
                action,
                outcome,
            )
        finally:
            if managed_db:
                observability_db.close()

    logger.info("approval_audit %s", payload)


def get_approval_audit_events(
    *,
    cart_id: UUID | None = None,
    db: Session | None = None,
) -> list[dict[str, object]]:
    if not _using_memory_observability():
        managed_db = db is None
        observability_db = _observability_db(db)
        try:
            rows = approval_observability_crud.list_audit_events(
                observability_db,
                cart_id=cart_id,
            )
            return [
                {
                    "timestamp": row.created_at.isoformat() if row.created_at is not None else None,
                    "cart_id": row.cart_id,
                    "actor_id": row.actor_id,
                    "action": row.action,
                    "outcome": row.outcome,
                    "details": dict(row.details or {}),
                    "reason_codes": list(getattr(row, "reason_codes", None) or []),
                    "source": getattr(row, "source", "approval"),
                }
                for row in rows
            ]
        except Exception:
            logger.exception("approval_audit_snapshot_failed cart_id=%s", cart_id)
        finally:
            if managed_db:
                observability_db.close()
    with _APPROVAL_AUDIT_LOCK:
        rows = list(_APPROVAL_AUDIT_EVENTS)
    if cart_id is None:
        return rows
    return [row for row in rows if row.get("cart_id") == cart_id]


def get_approval_rollout_summary(
    db: Session,
    *,
    stuck_pending_after_seconds: int = 300,
    repeated_price_sync_failure_threshold: int = 3,
    legacy_put_cleanup_max_traffic: int = 0,
) -> dict[str, object]:
    metrics = get_approval_metrics_snapshot(db=db)
    runtime_rows = approval_runtime_crud.list_runtime_rows(db)
    now = _now_utc()
    stuck_pending_cart_ids: list[UUID] = []
    for row in runtime_rows:
        pending = _deserialize_pending_approval_state(getattr(row, "approval_state", None))
        if pending is None or pending.status not in {_REVALIDATION_RUNNING, _COMMITTING}:
            continue
        age_seconds = max((now - pending.updated_at).total_seconds(), 0)
        if age_seconds >= max(int(stuck_pending_after_seconds), 1):
            stuck_pending_cart_ids.append(row.cart_id)

    repeated_price_sync_failed_count = int(
        metrics.get("approval_failed:price_sync_failed", 0)
        + metrics.get("price_sync:failed", 0)
    )
    duplicate_worker_pickup_count = int(metrics.get("approval_worker_pickup:deduped", 0))
    cart_open_blocked_count = int(metrics.get("cart_open_resolve:blocked", 0))
    order_snapshot_unavailable_count = int(
        metrics.get("order_lifecycle_order_cancel:snapshot_unavailable", 0)
        + metrics.get("order_lifecycle_order_reactivate:snapshot_unavailable", 0)
    )
    order_lifecycle_conflict_count = int(
        metrics.get("order_lifecycle_order_cancel:state_conflict", 0)
        + metrics.get("order_lifecycle_order_reactivate:state_conflict", 0)
    )
    legacy_put_traffic_count = sum(
        value
        for key, value in metrics.items()
        if key.startswith("legacy_put:")
    )
    alerts: list[str] = []
    if stuck_pending_cart_ids:
        alerts.append("stuck_pending")
    if repeated_price_sync_failed_count >= max(int(repeated_price_sync_failure_threshold), 1):
        alerts.append("repeated_price_sync_failed")
    if duplicate_worker_pickup_count > 0:
        alerts.append("duplicate_worker_pickup")
    if legacy_put_traffic_count > max(int(legacy_put_cleanup_max_traffic), 0):
        alerts.append("legacy_put_traffic")
    if cart_open_blocked_count > 0:
        alerts.append("cart_open_blocked")
    if order_snapshot_unavailable_count > 0:
        alerts.append("order_snapshot_unavailable")
    if order_lifecycle_conflict_count > 0:
        alerts.append("order_lifecycle_conflict")

    return {
        "alerts": alerts,
        "stuck_pending_cart_ids": stuck_pending_cart_ids,
        "repeated_price_sync_failed_count": repeated_price_sync_failed_count,
        "duplicate_worker_pickup_count": duplicate_worker_pickup_count,
        "cart_open_blocked_count": cart_open_blocked_count,
        "order_snapshot_unavailable_count": order_snapshot_unavailable_count,
        "order_lifecycle_conflict_count": order_lifecycle_conflict_count,
        "legacy_put_traffic_count": legacy_put_traffic_count,
        "cleanup_gate_ready": (
            legacy_put_traffic_count <= max(int(legacy_put_cleanup_max_traffic), 0)
            and not stuck_pending_cart_ids
            and duplicate_worker_pickup_count == 0
            and repeated_price_sync_failed_count < max(int(repeated_price_sync_failure_threshold), 1)
            and cart_open_blocked_count == 0
            and order_snapshot_unavailable_count == 0
            and order_lifecycle_conflict_count == 0
        ),
    }


def _record_project_activity(
    db: Session | None,
    *,
    cart_id: UUID,
    actor_id: UUID | None,
    action: str,
    outcome: str,
    details: Optional[dict[str, object]] = None,
    durable: bool = False,
) -> None:
    content = f"Approval event: {action} -> {outcome}."
    if details:
        content = f"{content} {details}"
    try:
        if durable or db is None:
            activity_service.record_system_activity_durable(
                entity_type="cart",
                entity_id=cart_id,
                content=content,
                created_by=actor_id,
            )
        else:
            activity_service.record_system_activity(
                db,
                entity_type="cart",
                entity_id=cart_id,
                content=content,
                created_by=actor_id,
            )
    except Exception:
        logger.exception(
            "approval_activity_write_failed cart_id=%s action=%s outcome=%s",
            cart_id,
            action,
            outcome,
        )


def _record_approval_observability(
    db: Session | None,
    *,
    cart_id: UUID,
    actor_id: UUID | None,
    action: str,
    outcome: str,
    metric_name: str | None = None,
    details: Optional[dict[str, object]] = None,
    reason_codes: Optional[list[str]] = None,
    source: str = "approval",
    persist_activity: bool = False,
    durable: bool = False,
) -> None:
    observability_db = None if durable else db
    record_approval_audit(
        cart_id=cart_id,
        actor_id=actor_id,
        action=action,
        outcome=outcome,
        details=details,
        reason_codes=reason_codes,
        source=source,
        db=observability_db,
    )
    emit_approval_metric(
        event_name=metric_name or action,
        outcome=outcome,
        cart_id=cart_id,
        db=observability_db,
    )
    if persist_activity:
        _record_project_activity(
            db,
            cart_id=cart_id,
            actor_id=actor_id,
            action=action,
            outcome=outcome,
            details=details,
            durable=durable,
        )


def _get_sync_job(cart_id: UUID) -> Optional[_PriceSyncJobState]:
    return _get_sync_job_with_db(cart_id)


def _get_sync_job_with_db(cart_id: UUID, *, db: Session | None = None) -> Optional[_PriceSyncJobState]:
    if _using_memory_runtime_state():
        with _SYNC_JOBS_LOCK:
            return _SYNC_JOBS.get(cart_id)
    payload = approval_runtime_crud.get_sync_state(_runtime_db(db), cart_id=cart_id)
    return _deserialize_sync_job_state(payload)


def _set_sync_job(cart_id: UUID, job_state: _PriceSyncJobState) -> None:
    _set_sync_job_with_db(cart_id, job_state)


def _set_sync_job_with_db(
    cart_id: UUID,
    job_state: _PriceSyncJobState,
    *,
    db: Session | None = None,
) -> None:
    if _using_memory_runtime_state():
        with _SYNC_JOBS_LOCK:
            _SYNC_JOBS[cart_id] = job_state
        return
    approval_runtime_crud.set_sync_state(
        _runtime_db(db),
        cart_id=cart_id,
        sync_state=_serialize_sync_job_state(job_state),
    )


def _pop_sync_job(cart_id: UUID) -> None:
    _pop_sync_job_with_db(cart_id)


def _pop_sync_job_with_db(cart_id: UUID, *, db: Session | None = None) -> None:
    if _using_memory_runtime_state():
        with _SYNC_JOBS_LOCK:
            _SYNC_JOBS.pop(cart_id, None)
        return
    approval_runtime_crud.set_sync_state(
        _runtime_db(db),
        cart_id=cart_id,
        sync_state=None,
    )


def _get_pending_approval(cart_id: UUID) -> Optional[_PendingApprovalState]:
    return _get_pending_approval_with_db(cart_id)


def _get_pending_approval_with_db(
    cart_id: UUID,
    *,
    db: Session | None = None,
) -> Optional[_PendingApprovalState]:
    if _using_memory_runtime_state():
        with _PENDING_APPROVALS_LOCK:
            return _PENDING_APPROVALS.get(cart_id)
    payload = approval_runtime_crud.get_approval_state(_runtime_db(db), cart_id=cart_id)
    return _deserialize_pending_approval_state(payload)


def _set_pending_approval(cart_id: UUID, approval_state: _PendingApprovalState) -> None:
    _set_pending_approval_with_db(cart_id, approval_state)


def _set_pending_approval_with_db(
    cart_id: UUID,
    approval_state: _PendingApprovalState,
    *,
    db: Session | None = None,
    clear_processing_lock: bool = False,
    worker_mode: str | None = None,
) -> None:
    if _using_memory_runtime_state():
        with _PENDING_APPROVALS_LOCK:
            _PENDING_APPROVALS[cart_id] = approval_state
        return
    approval_runtime_crud.set_approval_state(
        _runtime_db(db),
        cart_id=cart_id,
        approval_state=_serialize_pending_approval_state(approval_state),
        clear_processing_lock=clear_processing_lock,
        worker_mode=worker_mode,
    )


def _pop_pending_approval(cart_id: UUID) -> None:
    _pop_pending_approval_with_db(cart_id)


def _pop_pending_approval_with_db(cart_id: UUID, *, db: Session | None = None) -> None:
    if _using_memory_runtime_state():
        with _PENDING_APPROVALS_LOCK:
            _PENDING_APPROVALS.pop(cart_id, None)
        return
    approval_runtime_crud.set_approval_state(
        _runtime_db(db),
        cart_id=cart_id,
        approval_state=None,
        clear_processing_lock=True,
    )


def _get_freshness_token_state_with_db(
    cart_id: UUID,
    *,
    db: Session | None = None,
) -> dict[str, object] | None:
    if _using_memory_runtime_state():
        with _FRESHNESS_TOKENS_LOCK:
            payload = _FRESHNESS_TOKENS.get(cart_id)
            return dict(payload) if isinstance(payload, dict) else None
    payload = approval_runtime_crud.get_freshness_state(_runtime_db(db), cart_id=cart_id)
    return dict(payload) if isinstance(payload, dict) else None


def _get_lineage_preview_token_state_with_db(
    cart_id: UUID,
    *,
    db: Session | None = None,
) -> dict[str, object] | None:
    if _using_memory_runtime_state():
        with _LINEAGE_PREVIEW_TOKENS_LOCK:
            payload = _LINEAGE_PREVIEW_TOKENS.get(cart_id)
            return dict(payload) if isinstance(payload, dict) else None
    payload = approval_runtime_crud.get_lineage_preview_token_state(
        _runtime_db(db),
        cart_id=cart_id,
    )
    return dict(payload) if isinstance(payload, dict) else None


def _issue_lineage_preview_tokens_with_db(
    *,
    cart_id: UUID,
    lineage_node_id: UUID,
    requires_confirmation: bool,
    ttl_seconds: int = LINEAGE_PREVIEW_TOKEN_TTL_SECONDS,
    db: Session | None = None,
) -> dict[str, object]:
    now = _now_utc()
    expires_at = now + timedelta(seconds=max(int(ttl_seconds), 1))
    if _using_memory_runtime_state():
        payload = {
            "cart_id": cart_id,
            "lineage_node_id": lineage_node_id,
            "freshness_token": (
                f"lf_{now.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{uuid4().hex[:12]}"
            ),
            "impact_confirmation_token": (
                f"lic_{uuid4().hex[:12]}"
                if requires_confirmation
                else None
            ),
            "token_consumed": False,
            "expires_at": expires_at,
        }
        with _LINEAGE_PREVIEW_TOKENS_LOCK:
            _LINEAGE_PREVIEW_TOKENS[cart_id] = payload
        return dict(payload)

    record = approval_runtime_crud.issue_lineage_preview_tokens(
        _runtime_db(db),
        cart_id=cart_id,
        lineage_node_id=lineage_node_id,
        requires_confirmation=requires_confirmation,
        ttl_seconds=ttl_seconds,
        observed_at=now,
    )
    return {
        "cart_id": cart_id,
        "lineage_node_id": record.lineage_node_id,
        "freshness_token": record.freshness_token,
        "impact_confirmation_token": record.impact_confirmation_token,
        "token_consumed": record.token_consumed,
        "expires_at": record.expires_at,
    }


def _consume_lineage_preview_tokens_with_db(
    *,
    cart_id: UUID,
    lineage_node_id: UUID,
    freshness_token: str,
    impact_confirmation_token: str | None,
    db: Session | None = None,
) -> dict[str, object]:
    now = _now_utc()
    if _using_memory_runtime_state():
        with _LINEAGE_PREVIEW_TOKENS_LOCK:
            payload = _LINEAGE_PREVIEW_TOKENS.get(cart_id)
            if not isinstance(payload, dict):
                raise ValueError("LINEAGE_PREVIEW_STALE")
            expires_at = _deserialize_datetime(payload.get("expires_at"))
            if (
                payload.get("lineage_node_id") != lineage_node_id
                or str(payload.get("freshness_token") or "") != str(freshness_token)
                or bool(payload.get("token_consumed", False))
                or expires_at is None
                or expires_at <= now
            ):
                raise ValueError("LINEAGE_PREVIEW_STALE")
            stored_confirmation = payload.get("impact_confirmation_token")
            if stored_confirmation not in (None, ""):
                if not impact_confirmation_token:
                    raise ValueError("LINEAGE_IMPACT_CONFIRMATION_REQUIRED")
                if str(stored_confirmation) != str(impact_confirmation_token):
                    raise ValueError("LINEAGE_IMPACT_CONFIRMATION_EXPIRED")
            payload = dict(payload)
            payload["token_consumed"] = True
            payload["expires_at"] = now
            _LINEAGE_PREVIEW_TOKENS[cart_id] = payload
            return payload

    return approval_runtime_crud.consume_lineage_preview_tokens(
        _runtime_db(db),
        cart_id=cart_id,
        lineage_node_id=lineage_node_id,
        freshness_token=freshness_token,
        impact_confirmation_token=impact_confirmation_token,
        observed_at=now,
    )


def _get_lineage_apply_replay_with_db(
    *,
    cart_id: UUID,
    idempotency_key: str,
    db: Session | None = None,
) -> dict[str, object] | None:
    if _using_memory_runtime_state():
        with _LINEAGE_APPLY_REPLAYS_LOCK:
            payload = (_LINEAGE_APPLY_REPLAYS.get(cart_id) or {}).get(idempotency_key)
            return dict(payload) if isinstance(payload, dict) else None
    payload = approval_runtime_crud.get_lineage_apply_replay(
        _runtime_db(db),
        cart_id=cart_id,
        idempotency_key=idempotency_key,
    )
    return dict(payload) if isinstance(payload, dict) else None


def _store_lineage_apply_replay_with_db(
    *,
    cart_id: UUID,
    idempotency_key: str,
    request_fingerprint: str,
    result_payload: dict[str, object],
    db: Session | None = None,
) -> dict[str, object]:
    now = _now_utc()
    if _using_memory_runtime_state():
        payload = {
            "idempotency_key": idempotency_key,
            "request_fingerprint": request_fingerprint,
            "result_payload": dict(result_payload or {}),
            "created_at": now.isoformat(),
        }
        with _LINEAGE_APPLY_REPLAYS_LOCK:
            project_replays = dict(_LINEAGE_APPLY_REPLAYS.get(cart_id) or {})
            project_replays[idempotency_key] = payload
            _LINEAGE_APPLY_REPLAYS[cart_id] = project_replays
        return payload

    record = approval_runtime_crud.store_lineage_apply_replay(
        _runtime_db(db),
        cart_id=cart_id,
        idempotency_key=idempotency_key,
        request_fingerprint=request_fingerprint,
        result_payload=result_payload,
        observed_at=now,
    )
    return {
        "idempotency_key": record.idempotency_key,
        "request_fingerprint": record.request_fingerprint,
        "result_payload": dict(record.result_payload),
        "created_at": record.created_at.isoformat(),
    }


def _issue_freshness_token_with_db(
    *,
    cart_id: UUID,
    cart_revision: int,
    ttl_seconds: int = FRESHNESS_TOKEN_TTL_SECONDS,
    db: Session | None = None,
) -> str:
    now = _now_utc()
    if _using_memory_runtime_state():
        token = f"fr_{now.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}_{max(int(cart_revision), 0)}_{uuid4().hex[:12]}"
        with _FRESHNESS_TOKENS_LOCK:
            _FRESHNESS_TOKENS[cart_id] = {
                "token": token,
                "cart_revision": max(int(cart_revision), 0),
                "issued_at": now.isoformat(),
                "expires_at": (now + timedelta(seconds=max(int(ttl_seconds), 1))).isoformat(),
                "consumed_at": None,
            }
        return token
    return approval_runtime_crud.issue_freshness_token(
        _runtime_db(db),
        cart_id=cart_id,
        cart_revision=max(int(cart_revision), 0),
        ttl_seconds=ttl_seconds,
        observed_at=now,
    )


def _raise_approval_context_expired(
    *,
    cart_id: UUID,
    cart_revision: int,
) -> None:
    raise CartApprovalContractError(
        status_code=409,
        code="APPROVAL_CONTEXT_EXPIRED",
        message="Approval blocked: approval context expired.",
        retryable=True,
        details={
            "cart_id": str(cart_id),
            "cart_revision": max(int(cart_revision), 0),
            "blocking_reason_codes": ["APPROVAL_CONTEXT_EXPIRED"],
        },
    )


def _consume_freshness_token_with_db(
    *,
    cart_id: UUID,
    token: str,
    cart_revision: int,
    db: Session | None = None,
) -> dict[str, object]:
    now = _now_utc()
    normalized_revision = max(int(cart_revision), 0)
    if _using_memory_runtime_state():
        with _FRESHNESS_TOKENS_LOCK:
            payload = _FRESHNESS_TOKENS.get(cart_id)
            if not isinstance(payload, dict):
                _raise_approval_context_expired(cart_id=cart_id, cart_revision=normalized_revision)
            expires_at = _deserialize_datetime(payload.get("expires_at"))
            consumed_at = _deserialize_datetime(payload.get("consumed_at"))
            if (
                str(payload.get("token") or "") != token
                or int(payload.get("cart_revision") or 0) != normalized_revision
                or consumed_at is not None
                or expires_at is None
                or expires_at <= now
            ):
                _raise_approval_context_expired(cart_id=cart_id, cart_revision=normalized_revision)
            payload = dict(payload)
            payload["consumed_at"] = now.isoformat()
            _FRESHNESS_TOKENS[cart_id] = payload
            return payload

    try:
        return approval_runtime_crud.consume_freshness_token(
            _runtime_db(db),
            cart_id=cart_id,
            token=token,
            cart_revision=normalized_revision,
            observed_at=now,
        )
    except ValueError as exc:
        if str(exc) == "APPROVAL_CONTEXT_EXPIRED":
            _raise_approval_context_expired(cart_id=cart_id, cart_revision=normalized_revision)
        raise


def _normalize_publish_impact_summary(
    payload: dict[str, object] | None,
) -> SubChildPublishImpactReadModel | None:
    if not isinstance(payload, dict):
        return None
    return SubChildPublishImpactReadModel(
        impact_hash=(
            str(payload.get("impact_hash"))
            if payload.get("impact_hash") not in (None, "")
            else None
        ),
        requires_confirmation=bool(payload.get("requires_confirmation", False)),
        confirmation_token=(
            str(payload.get("confirmation_token"))
            if payload.get("confirmation_token") not in (None, "")
            else None
        ),
        confirmation_expires_at=payload.get("confirmation_expires_at"),
        authority_scope=APPROVAL_CONFIRMATION_AUTHORITY_SCOPE,
        impacted_count=max(int(payload.get("impacted_count") or 0), 0),
        top_reason_codes=[
            str(reason_code)
            for reason_code in list(payload.get("top_reason_codes") or [])
            if str(reason_code or "").strip()
        ],
    )


def _load_publish_impact_with_db(
    *,
    cart_id: UUID,
    cart_revision: int,
    db: Session | None = None,
) -> SubChildPublishImpactReadModel | None:
    if _using_memory_runtime_state():
        return None
    payload = approval_runtime_crud.load_latest_publish_impact(
        _runtime_db(db),
        cart_id=cart_id,
        cart_revision=max(int(cart_revision), 0),
    )
    return _normalize_publish_impact_summary(payload if isinstance(payload, dict) else None)


def _impact_confirmation_required_error(
    *,
    cart_id: UUID,
    cart_revision: int,
    publish_impact: SubChildPublishImpactReadModel | None,
) -> CartApprovalContractError:
    details: dict[str, object] = {
        "cart_id": str(cart_id),
        "cart_revision": max(int(cart_revision), 0),
    }
    if publish_impact is not None:
        if publish_impact.impact_hash not in (None, ""):
            details["impact_hash"] = publish_impact.impact_hash
        details["top_reason_codes"] = list(publish_impact.top_reason_codes)
        details["impacted_count"] = int(publish_impact.impacted_count)
    return CartApprovalContractError(
        status_code=409,
        code="IMPACT_CONFIRMATION_REQUIRED",
        message="Approval requires explicit confirmation of sub-child publish impact.",
        retryable=True,
        details=details,
    )


def _impact_confirmation_expired_error(
    *,
    cart_id: UUID,
    cart_revision: int,
    publish_impact: SubChildPublishImpactReadModel | None,
) -> CartApprovalContractError:
    details: dict[str, object] = {
        "cart_id": str(cart_id),
        "cart_revision": max(int(cart_revision), 0),
    }
    if publish_impact is not None and publish_impact.impact_hash not in (None, ""):
        details["impact_hash"] = publish_impact.impact_hash
    return CartApprovalContractError(
        status_code=409,
        code="IMPACT_CONFIRMATION_EXPIRED",
        message="Impact confirmation expired; refresh publish impact and retry approval.",
        retryable=True,
        details=details,
    )


def _consume_publish_impact_confirmation_with_db(
    *,
    cart_id: UUID,
    cart_revision: int,
    payload: ApproveCartRequest,
    publish_impact: SubChildPublishImpactReadModel | None,
    db: Session | None = None,
) -> None:
    if publish_impact is None or not publish_impact.requires_confirmation:
        return
    if not payload.impact_confirmation_token or not payload.expected_impact_hash:
        raise _impact_confirmation_required_error(
            cart_id=cart_id,
            cart_revision=cart_revision,
            publish_impact=publish_impact,
        )
    if _using_memory_runtime_state():
        if publish_impact.impact_hash not in (None, "") and payload.expected_impact_hash != publish_impact.impact_hash:
            raise _impact_confirmation_expired_error(
                cart_id=cart_id,
                cart_revision=cart_revision,
                publish_impact=publish_impact,
            )
        return
    try:
        approval_runtime_crud.consume_publish_impact_confirmation(
            _runtime_db(db),
            cart_id=cart_id,
            cart_revision=max(int(cart_revision), 0),
            impact_confirmation_token=payload.impact_confirmation_token,
            expected_impact_hash=payload.expected_impact_hash,
            observed_at=_now_utc(),
        )
    except HTTPException as exc:
        error_code = str(getattr(exc, "detail", {}).get("error_code") or "")
        if error_code == "IMPACT_CONFIRMATION_REQUIRED":
            raise _impact_confirmation_required_error(
                cart_id=cart_id,
                cart_revision=cart_revision,
                publish_impact=publish_impact,
            ) from exc
        if error_code == "IMPACT_CONFIRMATION_EXPIRED":
            raise _impact_confirmation_expired_error(
                cart_id=cart_id,
                cart_revision=cart_revision,
                publish_impact=publish_impact,
            ) from exc
        raise


def _claim_pending_approval_for_execution(
    *,
    db: Session,
    cart_id: UUID,
) -> Optional[_PendingApprovalState]:
    if _using_memory_runtime_state():
        pending = _get_pending_approval_with_db(cart_id, db=db)
        if pending is None or pending.status not in {_REVALIDATION_RUNNING, _COMMITTING}:
            return None
        _set_pending_approval_with_db(
            cart_id,
            _PendingApprovalState(
                status=_COMMITTING,
                actor_id=pending.actor_id,
                updated_at=_now_utc(),
                request_retained=True,
                error_message=pending.error_message,
                client_request_id=pending.client_request_id,
                order_id=pending.order_id,
                approved_at=pending.approved_at,
                inventory_resolution=pending.inventory_resolution,
                idempotent_reuse=pending.idempotent_reuse,
                legacy_options=pending.legacy_options,
            ),
            db=db,
        )
        return _get_pending_approval_with_db(cart_id, db=db)

    payload = approval_runtime_crud.claim_processing_lock(
        db,
        cart_id=cart_id,
        acceptable_statuses={_REVALIDATION_RUNNING, _COMMITTING},
        worker_mode=approval_runtime_crud.LOCAL_FALLBACK_WORKER_MODE,
    )
    return _deserialize_pending_approval_state(payload)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _to_decimal(value: object, default: str = "0") -> Decimal:
    if value is None:
        return Decimal(default)
    try:
        return Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return Decimal(default)


def _cart_summary_from_snapshot(snapshot) -> ApprovalCartSummaryOut:
    rows = list(getattr(snapshot, "rows", None) or [])
    totals = dict(getattr(snapshot, "totals", None) or {})
    currency = "TRY"
    for row in rows:
        candidate = str(row.get("price_currency") or row.get("source_currency") or "").strip()
        if candidate:
            currency = candidate
            break
    grand_total = _to_decimal(totals.get("grand_total", totals.get("genelToplam", 0)))
    return ApprovalCartSummaryOut(
        currency=currency,
        line_count=len(rows),
        grand_total=grand_total,
    )


def build_project_cart_summary(db: Session, *, cart_id: UUID) -> ApprovalCartSummaryOut:
    snapshot = get_latest_pricing_snapshot(db, cart_id=cart_id)
    if snapshot is not None:
        return _cart_summary_from_snapshot(snapshot)

    payload = build_generated_pricing_snapshot_payload(db, cart_id=cart_id)
    return ApprovalCartSummaryOut(
        currency="TRY",
        line_count=len(payload.rows),
        grand_total=_to_decimal(payload.totals.get("grand_total", payload.totals.get("genelToplam", 0))),
    )


def _auto_removed_reason_message(reason_code: str, count: int) -> str:
    templates = {
        "SELECTED_LEAF_DELETED": "{count} satir secili leaf silindigi icin otomatik kaldirildi.",
        "REQUIRED_ANCESTOR_INACTIVE": "{count} satir gerekli ancestor pasif oldugu icin otomatik kaldirildi.",
        "LINEAGE_PARENT_MISSING": "{count} satir lineage parent ref'i cozulemedigi icin otomatik kaldirildi.",
        "LINEAGE_CYCLE_DETECTED": "{count} satir lineage cycle tespit edildigi icin otomatik kaldirildi.",
        "LINEAGE_DEPTH_HARD_LIMIT_EXCEEDED": "{count} satir lineage derinlik limiti asildigi icin otomatik kaldirildi.",
        "TEMPLATE_REFERENCE_REMOVED": "{count} satir template referansi kaldirildigi icin otomatik kaldirildi.",
    }
    template = templates.get(reason_code, "{count} satir otomatik kaldirildi.")
    return template.format(count=count)


def _has_blocking_cart_rows(rows: list[CartRowReadModel]) -> bool:
    for row in rows:
        if row.row_type == "system" and row.resolution_state == "active" and not row.lineage_node_id:
            return True
    return False


def build_admin_auto_removed_summary(
    rows: list[CartRowReadModel],
) -> AutoRemovalSummaryReadModel:
    auto_removed_rows = [row for row in rows if row.resolution_state == "auto_removed"]
    reasons: dict[str, int] = {}
    for row in auto_removed_rows:
        if row.invalidation_reason_code is None:
            continue
        reasons[row.invalidation_reason_code] = reasons.get(row.invalidation_reason_code, 0) + 1
    return AutoRemovalSummaryReadModel(
        removed_count=len(auto_removed_rows),
        reasons=[
            AutoRemovalReasonCount(reason_code=reason_code, count=count)
            for reason_code, count in sorted(reasons.items())
        ],
    )


def build_sync_visibility(
    *,
    viewer_role: str,
    auto_removed_summary: AutoRemovalSummaryReadModel | None,
) -> SyncVisibilityReadModel:
    if viewer_role != "admin":
        return SyncVisibilityReadModel(mode="silent", admin_notices=[])

    notices = []
    for reason in (auto_removed_summary.reasons if auto_removed_summary is not None else []):
        notices.append(_auto_removed_reason_message(reason.reason_code, reason.count))
    return SyncVisibilityReadModel(
        mode="informational",
        admin_notices=notices,
    )


def build_cart_open_response(
    *,
    cart: Cart,
    rows: list[CartRowReadModel],
    viewer_role: str,
    resolved_at: datetime | None = None,
) -> CartOpenResolveResponse:
    visible_rows = rows
    auto_removed_summary: AutoRemovalSummaryReadModel | None = None
    if viewer_role == "admin":
        auto_removed_summary = build_admin_auto_removed_summary(rows)
    else:
        visible_rows = [row for row in rows if row.resolution_state == "active"]

    sync_visibility = build_sync_visibility(
        viewer_role=viewer_role,
        auto_removed_summary=auto_removed_summary,
    )
    blocking_reason_codes, _ = _collect_row_blockers(rows)
    if bool(getattr(cart, "price_stale", False)) and "PRICE_STALE_AT_APPROVAL" not in blocking_reason_codes:
        blocking_reason_codes = [*blocking_reason_codes, "PRICE_STALE_AT_APPROVAL"]
    return CartOpenResolveResponse(
        cart_id=cart.id,
        cart_revision=int(getattr(cart, "cart_revision", 0) or 0),
        resolved_at=resolved_at or _now_utc(),
        resolution_state=(
            "blocked"
            if bool(getattr(cart, "price_stale", False)) or _has_blocking_cart_rows(visible_rows)
            else "resolved"
        ),
        rows=visible_rows,
        auto_removed_summary=auto_removed_summary if viewer_role == "admin" else None,
        sync_visibility=sync_visibility,
        blocking_reason_codes=blocking_reason_codes,
    )


def _load_rows_for_approval(db: Session, *, cart_id: UUID) -> tuple[Cart | None, list[CartRowReadModel], dict[str, int]]:
    from app.services import cart_resolver

    if db is None or not hasattr(db, "query"):
        return None, [], {}

    resolved_project = cart_resolver._load_project_for_cart(db, cart_id=cart_id)
    if resolved_project is None:
        return None, [], {}

    latent_reasons: dict[str, int] = {}
    for system in list(getattr(resolved_project, "systems", []) or []):
        if str(getattr(system, "resolution_state", "active") or "active") == "auto_removed":
            continue
        reason_code = cart_resolver._evaluate_lineage_chain(db, row=system)
        if reason_code is None:
            continue
        latent_reasons[reason_code] = latent_reasons.get(reason_code, 0) + 1

    rows = cart_resolver._build_cart_rows(db, cart=resolved_project)
    return resolved_project, rows, latent_reasons


def _collect_row_blockers(
    rows: list[CartRowReadModel],
    *,
    latent_reasons: dict[str, int] | None = None,
) -> tuple[list[str], int]:
    reason_counts: dict[str, int] = {}
    blocking_rows_count = 0

    for row in rows:
        if row.resolution_state == "auto_removed":
            blocking_rows_count += 1
            if row.invalidation_reason_code is not None:
                reason_counts[row.invalidation_reason_code] = reason_counts.get(row.invalidation_reason_code, 0) + 1
            continue
        if row.row_type == "system" and not row.lineage_node_id:
            blocking_rows_count += 1
            reason_code = row.invalidation_reason_code or "LINEAGE_PARENT_MISSING"
            reason_counts[reason_code] = reason_counts.get(reason_code, 0) + 1

    for reason_code, count in (latent_reasons or {}).items():
        if count <= 0:
            continue
        blocking_rows_count += count
        reason_counts[reason_code] = max(reason_counts.get(reason_code, 0), count)

    return sorted(reason_counts), blocking_rows_count


def _evaluate_approval_freshness(
    db: Session,
    *,
    cart: Cart,
) -> ApprovalFreshnessEvaluation:
    checked_at = _now_utc()
    effective_project, rows, latent_reasons = _load_rows_for_approval(db, cart_id=cart.id)
    runtime_project = effective_project or cart
    blocking_reason_codes, blocking_rows_count = _collect_row_blockers(
        rows,
        latent_reasons=latent_reasons,
    )

    sync_job = _get_sync_job_with_db(cart.id, db=db)
    pricing_blocked = bool(getattr(runtime_project, "price_stale", False)) or sync_job is not None
    latest_snapshot = None
    if db is not None and hasattr(db, "query"):
        latest_snapshot = get_latest_pricing_snapshot(db, cart_id=cart.id)
    if db is not None and hasattr(db, "query") and latest_snapshot is None:
        pricing_blocked = True

    freshness_state: Literal["fresh", "stale", "blocked"] = "fresh"
    if blocking_rows_count > 0:
        freshness_state = "blocked"
    elif pricing_blocked:
        freshness_state = "stale"

    if pricing_blocked and "PRICE_STALE_AT_APPROVAL" not in blocking_reason_codes:
        blocking_reason_codes = [*blocking_reason_codes, "PRICE_STALE_AT_APPROVAL"]

    return ApprovalFreshnessEvaluation(
        cart_id=cart.id,
        cart_revision=max(int(getattr(runtime_project, "cart_revision", 0) or 0), 0),
        freshness_state=freshness_state,
        blocking_reason_codes=blocking_reason_codes,
        blocking_rows_count=max(blocking_rows_count, 0),
        checked_at=checked_at,
    )


def _build_freshness_context(
    *,
    evaluation: ApprovalFreshnessEvaluation,
    freshness_token: str,
    publish_impact: SubChildPublishImpactReadModel | None = None,
) -> ApprovalContextResponse:
    return ApprovalContextResponse(
        cart_id=evaluation.cart_id,
        cart_revision=evaluation.cart_revision,
        freshness_state=evaluation.freshness_state,
        freshness_token=freshness_token,
        blocking_reason_codes=list(evaluation.blocking_reason_codes),
        blocking_rows_count=evaluation.blocking_rows_count,
        checked_at=evaluation.checked_at,
        sub_child_publish_impact=publish_impact,
    )


def _build_context(
    *,
    db: Session,
    cart: Cart,
    viewer_role: str,
    approval_state: str,
    pricing_status: str,
    pricing_trigger: Optional[PriceSyncTrigger] = None,
    retryable: bool = False,
    ui_message: Optional[str] = None,
) -> ApprovalContextResponse:
    try:
        cart_summary = build_project_cart_summary(db, cart_id=cart.id)
    except Exception:
        cart_summary = ApprovalCartSummaryOut()

    return ApprovalContextResponse(
        cart_id=cart.id,
        role="admin" if viewer_role == "admin" else "dealer",
        approval_state=approval_state,
        pricing_sync=ApprovalPricingSyncOut(
            status=pricing_status,
            trigger=pricing_trigger,
            retryable=retryable,
            last_synced_at=getattr(cart, "price_last_synced_at", None),
        ),
        cart_summary=cart_summary,
        can_approve=approval_state in {"READY_FOR_APPROVAL", "APPROVED"},
        ui_message=ui_message,
    )


def _build_pending_approval_context(
    *,
    db: Session,
    cart: Cart,
    viewer_role: str,
    pending_approval: _PendingApprovalState,
) -> ApprovalContextResponse:
    if pending_approval.status == _COMMITTING:
        ui_message = "Sepet onayı tamamlanıyor."
        pending_status = "COMMITTING"
        approval_state = "APPROVAL_COMMITTING"
    else:
        ui_message = "Fiyatlar onay öncesi son kez doğrulanıyor."
        pending_status = "FINAL_PRICE_REVALIDATION_RUNNING"
        approval_state = "FINAL_PRICE_REVALIDATION_RUNNING"

    try:
        cart_summary = build_project_cart_summary(db, cart_id=cart.id)
    except Exception:
        cart_summary = ApprovalCartSummaryOut()

    return ApprovalContextResponse(
        cart_id=cart.id,
        role="admin" if viewer_role == "admin" else "dealer",
        approval_state=approval_state,
        pricing_sync=ApprovalPricingSyncOut(
            status="RUNNING",
            trigger="ON_APPROVAL",
            retryable=False,
            last_synced_at=getattr(cart, "price_last_synced_at", None),
        ),
        pending_approval=ApprovalPendingOut(
            status=pending_status,
            request_retained=bool(pending_approval.request_retained),
        ),
        cart_summary=cart_summary,
        can_approve=False,
        ui_message=ui_message,
    )


def _build_approved_response(
    *,
    cart_id: UUID,
    order_id: str,
    approved_at: Optional[datetime],
    viewer_role: str,
    idempotent_reuse: bool,
    inventory_resolution: Optional[str] = None,
) -> ApproveCartResponse:
    return ApproveCartResponse(
        cart_id=cart_id,
        order_id=str(order_id),
        idempotent_reuse=bool(idempotent_reuse),
        approved_at=approved_at,
        role_view=ApprovalRoleViewOut(
            type="admin" if viewer_role == "admin" else "dealer",
            message="Sepet onaylandı, sipariş oluşturuldu.",
        ),
        inventory_resolution=(
            inventory_resolution
            if viewer_role == "admin" and inventory_resolution == "NEGATIVE_STOCK_FALLBACK"
            else None
        ),
    )


def _inventory_resolution_from_mode(mode: object) -> Optional[str]:
    if str(mode or "").strip().lower() == "allow_negative":
        return "NEGATIVE_STOCK_FALLBACK"
    return None


def _approval_freshness_failed_error(
    *,
    cart_id: UUID,
    cart_revision: int,
    blocking_reason_codes: list[str],
) -> CartApprovalContractError:
    return CartApprovalContractError(
        status_code=409,
        code="APPROVAL_FRESHNESS_FAILED",
        message="Approval blocked: cart freshness check failed.",
        retryable=True,
        details={
            "cart_id": str(cart_id),
            "cart_revision": max(int(cart_revision), 0),
            "blocking_reason_codes": list(blocking_reason_codes),
        },
    )


def _auto_removal_required_error(
    *,
    cart_id: UUID,
    cart_revision: int,
    blocking_reason_codes: list[str],
    removed_count: int,
) -> CartApprovalContractError:
    return CartApprovalContractError(
        status_code=409,
        code="AUTO_REMOVAL_REQUIRED",
        message="Approval blocked: cart changed after auto-removal.",
        retryable=True,
        details={
            "cart_id": str(cart_id),
            "cart_revision": max(int(cart_revision), 0),
            "blocking_reason_codes": list(blocking_reason_codes),
            "removed_count": max(int(removed_count), 0),
        },
    )


def _sync_failure_error(message: Optional[str] = None) -> CartApprovalContractError:
    return CartApprovalContractError(
        status_code=409,
        code="PRICE_SYNC_FAILED",
        message=message or _DEFAULT_SYNC_FAILED_MESSAGE,
        retryable=True,
        ui_action="RETRY_PRICE_SYNC",
        details={"blocking_reason_codes": ["PRICE_STALE_AT_APPROVAL"]},
    )


def _retry_cooldown_error(remaining_seconds: int) -> CartApprovalContractError:
    return CartApprovalContractError(
        status_code=409,
        code="PRICE_SYNC_FAILED",
        message=f"{_RETRY_COOLDOWN_MESSAGE} ({remaining_seconds}s)",
        retryable=True,
        ui_action="RETRY_PRICE_SYNC",
        details={"blocking_reason_codes": ["PRICE_STALE_AT_APPROVAL"]},
    )


def _approval_not_ready_error(message: str = "Sepet onayı henüz tamamlanmaya hazır değil.") -> CartApprovalContractError:
    return CartApprovalContractError(
        status_code=422,
        code="APPROVAL_VALIDATION_FAILED",
        message=message,
        retryable=True,
    )


def _retain_pending_approval(
    *,
    db: Session | None = None,
    cart_id: UUID,
    actor_id: UUID,
    client_request_id: Optional[str],
    legacy_options: Optional[LegacyApprovalOptions] = None,
    status: Literal["FINAL_PRICE_REVALIDATION_RUNNING", "APPROVAL_COMMITTING"] = _REVALIDATION_RUNNING,
) -> _PendingApprovalState:
    current = _get_pending_approval_with_db(cart_id, db=db)
    next_state = _PendingApprovalState(
        status=status,
        actor_id=current.actor_id if current is not None else actor_id,
        updated_at=_now_utc(),
        request_retained=True,
        client_request_id=client_request_id or (current.client_request_id if current is not None else None),
        order_id=current.order_id if current is not None else None,
        approved_at=current.approved_at if current is not None else None,
        inventory_resolution=current.inventory_resolution if current is not None else None,
        idempotent_reuse=bool(current.idempotent_reuse) if current is not None else False,
        legacy_options=legacy_options if legacy_options is not None else (current.legacy_options if current is not None else None),
    )
    _set_pending_approval_with_db(cart_id, next_state, db=db)
    if db is not None and not _using_memory_runtime_state():
        db.commit()
    return next_state


def _mark_pending_approval_failed(
    *,
    db: Session | None = None,
    cart_id: UUID,
    pending_approval: _PendingApprovalState,
    message: Optional[str],
) -> _PendingApprovalState:
    failed_state = _PendingApprovalState(
        status=_APPROVAL_FAILED,
        actor_id=pending_approval.actor_id,
        updated_at=_now_utc(),
        request_retained=True,
        error_message=message or _DEFAULT_SYNC_FAILED_MESSAGE,
        client_request_id=pending_approval.client_request_id,
        order_id=pending_approval.order_id,
        approved_at=pending_approval.approved_at,
        inventory_resolution=pending_approval.inventory_resolution,
        idempotent_reuse=pending_approval.idempotent_reuse,
        legacy_options=pending_approval.legacy_options,
    )
    _set_pending_approval_with_db(
        cart_id,
        failed_state,
        db=db,
        clear_processing_lock=True,
        worker_mode=approval_runtime_crud.LOCAL_FALLBACK_WORKER_MODE,
    )
    return failed_state


def _execute_project_approval(
    db: Session,
    *,
    cart_id: UUID,
    actor_id: UUID,
    legacy_options: Optional[LegacyApprovalOptions] = None,
    source_cart_revision: int | None = None,
    client_request_id: str | None = None,
) -> ApprovalExecutionResult:
    approval_options = legacy_options or LegacyApprovalOptions()
    actor = db.query(AppUser).filter(AppUser.id == actor_id).first()
    if actor is None:
        raise ValueError("Approval actor not found")

    cart = db.query(Cart).filter(Cart.id == cart_id).first()
    if cart is None:
        raise ValueError("Cart not found")

    existing_order = order_crud.get_order_by_cart_id(db, cart.id)
    project_already_approved = not bool(getattr(cart, "is_teklif", True))

    try:
        approved_project, tx = inventory_service.approve_project_with_inventory(
            db,
            cart_id=cart.id,
            actor=actor,
            stock_resolution="cancel",
            priority=approval_options.priority,
            due_date=approval_options.due_date,
            profile_deductions=approval_options.profile_deductions,
            other_material_deductions=approval_options.other_material_deductions,
            other_material_engine_key=approval_options.other_material_engine_key,
            source_cart_revision=source_cart_revision,
            client_request_id=client_request_id,
        )
    except InsufficientStockError:
        _record_approval_observability(
            db,
            cart_id=cart.id,
            actor_id=actor_id,
            action="approval_inventory_resolution",
            outcome="negative_stock_fallback_requested",
            metric_name="approval_inventory_resolution",
        )
        approved_project, tx = inventory_service.approve_project_with_inventory(
            db,
            cart_id=cart.id,
            actor=actor,
            stock_resolution="allow_negative",
            priority=approval_options.priority,
            due_date=approval_options.due_date,
            profile_deductions=approval_options.profile_deductions,
            other_material_deductions=approval_options.other_material_deductions,
            other_material_engine_key=approval_options.other_material_engine_key,
            source_cart_revision=source_cart_revision,
            client_request_id=client_request_id,
        )

    order = order_crud.get_order_by_cart_id(db, cart.id)
    if order is None:
        raise RuntimeError("Approval flow did not create an order")

    return ApprovalExecutionResult(
        order_id=str(getattr(order, "order_code", None) or getattr(order, "id")),
        approved_at=getattr(approved_project, "approval_date", None),
        idempotent_reuse=bool(existing_order is not None or project_already_approved),
        inventory_resolution=_inventory_resolution_from_mode(getattr(tx, "mode", None)),
    )


def _complete_retained_approval(
    db: Session,
    *,
    cart_id: UUID,
    pending_approval: _PendingApprovalState,
) -> None:
    try:
        result = _execute_project_approval(
            db,
            cart_id=cart_id,
            actor_id=pending_approval.actor_id,
            legacy_options=pending_approval.legacy_options,
        )
        _set_pending_approval_with_db(
            cart_id,
            _PendingApprovalState(
                status=_APPROVED,
                actor_id=pending_approval.actor_id,
                updated_at=_now_utc(),
                request_retained=True,
                client_request_id=pending_approval.client_request_id,
                order_id=result.order_id,
                approved_at=result.approved_at,
                inventory_resolution=result.inventory_resolution,
                idempotent_reuse=result.idempotent_reuse,
                legacy_options=pending_approval.legacy_options,
            ),
            db=db,
            clear_processing_lock=True,
            worker_mode=approval_runtime_crud.LOCAL_FALLBACK_WORKER_MODE,
        )
        _record_approval_observability(
            db,
            cart_id=cart_id,
            actor_id=pending_approval.actor_id,
            action="approval_completed",
            outcome="approved",
            metric_name="approval_completed",
            details={"idempotent_reuse": result.idempotent_reuse},
        )
        db.commit()
    except Exception as exc:
        db.rollback()
        _mark_pending_approval_failed(
            db=db,
            cart_id=cart_id,
            pending_approval=pending_approval,
            message=str(exc) or _DEFAULT_SYNC_FAILED_MESSAGE,
        )
        _record_approval_observability(
            db,
            cart_id=cart_id,
            actor_id=pending_approval.actor_id,
            action="approval_failed",
            outcome="retained_commit_failed",
            metric_name="approval_failed",
            details={"message": str(exc) or _DEFAULT_SYNC_FAILED_MESSAGE},
        )
        db.commit()


def _run_price_sync_job(*, cart_id: UUID, actor_id: UUID, trigger: PriceSyncTrigger) -> None:
    db = SessionLocal()
    try:
        cart = db.query(Cart).filter(Cart.id == cart_id).first()
        if cart is None:
            raise ValueError("Cart not found")
        if not bool(getattr(cart, "is_teklif", True)):
            _record_approval_observability(
                db,
                cart_id=cart_id,
                actor_id=actor_id,
                action="price_sync_completed",
                outcome="project_already_approved",
                metric_name="price_sync",
                details={"trigger": trigger},
            )
            _pop_sync_job_with_db(cart_id, db=db)
            db.commit()
            return

        refresh_project_price_snapshots(
            db,
            cart_id=cart_id,
            include_inactive=False,
        )
        create_generated_pricing_snapshot(
            db,
            cart_id=cart_id,
            actor_id=actor_id,
            mode="default",
            commit=False,
        )
        mark_project_prices_fresh(
            db,
            cart_id=cart_id,
            commit=False,
        )
        pending_approval = _get_pending_approval_with_db(cart_id, db=db)
        enqueue_retained_approval = bool(
            pending_approval is not None and pending_approval.status == _REVALIDATION_RUNNING
        )
        if enqueue_retained_approval:
            _record_approval_observability(
                db,
                cart_id=cart_id,
                actor_id=actor_id,
                action="approval_worker_enqueued",
                outcome=approval_runtime_crud.LOCAL_FALLBACK_WORKER_MODE.lower(),
                metric_name="approval_worker_enqueued",
                details={"trigger": trigger},
            )
        _record_approval_observability(
            db,
            cart_id=cart_id,
            actor_id=actor_id,
            action="price_sync_completed",
            outcome="success",
            metric_name="price_sync",
            details={"trigger": trigger},
        )
        _pop_sync_job_with_db(cart_id, db=db)
        db.commit()
        if enqueue_retained_approval:
            _start_retained_approval_worker(cart_id=cart_id)
    except Exception as exc:
        db.rollback()
        pending_approval = _get_pending_approval_with_db(cart_id, db=db)
        if pending_approval is not None and pending_approval.status in {_REVALIDATION_RUNNING, _COMMITTING}:
            _mark_pending_approval_failed(
                db=db,
                cart_id=cart_id,
                pending_approval=pending_approval,
                message=str(exc) or _DEFAULT_SYNC_FAILED_MESSAGE,
            )
            _record_approval_observability(
                db,
                cart_id=cart_id,
                actor_id=actor_id,
                action="approval_failed",
                outcome="price_sync_failed",
                metric_name="approval_failed",
                details={"trigger": trigger, "message": str(exc) or _DEFAULT_SYNC_FAILED_MESSAGE},
            )
            _pop_sync_job_with_db(cart_id, db=db)
        else:
            _set_sync_job_with_db(
                cart_id,
                _PriceSyncJobState(
                    status=_SYNC_FAILED,
                    trigger=trigger,
                    updated_at=_now_utc(),
                    error_message=str(exc) or _DEFAULT_SYNC_FAILED_MESSAGE,
                ),
                db=db,
            )
            _record_approval_observability(
                db,
                cart_id=cart_id,
                actor_id=actor_id,
                action="price_sync_failed",
                outcome="failed",
                metric_name="price_sync",
                details={"trigger": trigger, "message": str(exc) or _DEFAULT_SYNC_FAILED_MESSAGE},
            )
        db.commit()
    finally:
        db.close()


def worker_run_retained_approval(*, cart_id: UUID) -> None:
    db = SessionLocal()
    try:
        pending_approval = _claim_pending_approval_for_execution(db=db, cart_id=cart_id)
        if pending_approval is None:
            emit_approval_metric(
                event_name="approval_worker_pickup",
                outcome="deduped",
                cart_id=cart_id,
            )
            db.rollback()
            return
        _complete_retained_approval(
            db,
            cart_id=cart_id,
            pending_approval=pending_approval,
        )
    finally:
        db.close()


def _start_retained_approval_worker(*, cart_id: UUID) -> None:
    thread = Thread(
        target=worker_run_retained_approval,
        kwargs={"cart_id": cart_id},
        daemon=True,
    )
    thread.start()


def _start_price_sync_job(
    *,
    db: Session | None = None,
    cart_id: UUID,
    actor_id: UUID,
    trigger: PriceSyncTrigger,
) -> bool:
    existing = _get_sync_job_with_db(cart_id, db=db)
    if existing is not None and existing.status == _SYNC_RUNNING:
        emit_approval_metric(
            event_name="price_sync_start",
            outcome="deduped",
            cart_id=cart_id,
        )
        return False

    _set_sync_job_with_db(
        cart_id,
        _PriceSyncJobState(
            status=_SYNC_RUNNING,
            trigger=trigger,
            updated_at=_now_utc(),
        ),
        db=db,
    )
    record_approval_audit(
        cart_id=cart_id,
        actor_id=actor_id,
        action="price_sync_started",
        outcome=trigger,
        details={"trigger": trigger},
    )
    emit_approval_metric(
        event_name="price_sync_start",
        outcome=trigger.lower(),
        cart_id=cart_id,
    )
    if db is not None and not _using_memory_runtime_state():
        db.commit()
    thread = Thread(
        target=_run_price_sync_job,
        kwargs={
            "cart_id": cart_id,
            "actor_id": actor_id,
            "trigger": trigger,
        },
        daemon=True,
    )
    thread.start()
    return True


def _approved_context(db: Session, *, cart: Cart, viewer_role: str) -> ApprovalContextResponse:
    evaluation = _evaluate_approval_freshness(db, cart=cart)
    freshness_token = _issue_freshness_token_with_db(
        cart_id=cart.id,
        cart_revision=evaluation.cart_revision,
        db=db,
    )
    publish_impact = _load_publish_impact_with_db(
        cart_id=cart.id,
        cart_revision=evaluation.cart_revision,
        db=db,
    )
    return _build_freshness_context(
        evaluation=evaluation,
        freshness_token=freshness_token,
        publish_impact=publish_impact,
    )


def _observe_context_return(
    db: Session,
    *,
    cart: Cart,
    actor_id: UUID,
    context: ApprovalContextResponse,
) -> ApprovalContextResponse:
    _record_approval_observability(
        db,
        cart_id=cart.id,
        actor_id=actor_id,
        action="approval_context_viewed",
        outcome=context.freshness_state,
        metric_name="approval_context",
        details={
            "blocking_rows_count": context.blocking_rows_count,
            "blocking_reason_codes": list(context.blocking_reason_codes),
            "cart_revision": context.cart_revision,
        },
    )
    return context


def get_project_approval_context(
    db: Session,
    *,
    cart: Cart,
    actor_id: UUID,
    viewer_role: str,
    auto_if_stale: bool = True,
) -> ApprovalContextResponse:
    _ = viewer_role
    _ = auto_if_stale
    evaluation = _evaluate_approval_freshness(db, cart=cart)
    freshness_token = _issue_freshness_token_with_db(
        cart_id=cart.id,
        cart_revision=evaluation.cart_revision,
        db=db,
    )
    publish_impact = _load_publish_impact_with_db(
        cart_id=cart.id,
        cart_revision=evaluation.cart_revision,
        db=db,
    )
    return _observe_context_return(
        db,
        cart=cart,
        actor_id=actor_id,
        context=_build_freshness_context(
            evaluation=evaluation,
            freshness_token=freshness_token,
            publish_impact=publish_impact,
        ),
    )


def retry_project_price_sync(
    db: Session,
    *,
    cart: Cart,
    actor_id: UUID,
    viewer_role: str,
) -> ApprovalContextResponse:
    _ = viewer_role
    if not bool(getattr(cart, "is_teklif", True)):
        _record_approval_observability(
            db,
            cart_id=cart.id,
            actor_id=actor_id,
            action="price_sync_retry_requested",
            outcome="approved_reuse",
            metric_name="price_sync_retry",
        )
        return get_project_approval_context(
            db,
            cart=cart,
            actor_id=actor_id,
            viewer_role=viewer_role,
            auto_if_stale=False,
        )

    sync_job = _get_sync_job_with_db(cart.id, db=db)
    if sync_job is not None and sync_job.status == _SYNC_RUNNING:
        _record_approval_observability(
            db,
            cart_id=cart.id,
            actor_id=actor_id,
            action="price_sync_retry_requested",
            outcome="deduped",
            metric_name="price_sync_retry",
            details={"reason": "sync_running", "trigger": sync_job.trigger},
        )
        return get_project_approval_context(
            db,
            cart=cart,
            actor_id=actor_id,
            viewer_role=viewer_role,
            auto_if_stale=False,
        )

    latest_snapshot = (
        get_latest_pricing_snapshot(db, cart_id=cart.id)
        if db is not None and hasattr(db, "query")
        else None
    )
    if bool(getattr(cart, "price_stale", False)) or sync_job is not None or latest_snapshot is None:
        try:
            enforce_retry_cooldown(cart_id=cart.id, actor_id=actor_id)
        except RetryCooldownError as exc:
            _record_approval_observability(
                db,
                cart_id=cart.id,
                actor_id=actor_id,
                action="price_sync_retry_requested",
                outcome="cooldown_blocked",
                metric_name="price_sync_retry",
                details={"remaining_seconds": exc.remaining_seconds},
            )
            raise _retry_cooldown_error(exc.remaining_seconds) from exc

        record_retry_cooldown_request(cart_id=cart.id, actor_id=actor_id)
        _start_price_sync_job(
            db=db,
            cart_id=cart.id,
            actor_id=actor_id,
            trigger="ON_OPEN",
        )
        _record_approval_observability(
            db,
            cart_id=cart.id,
            actor_id=actor_id,
            action="price_sync_retry_requested",
            outcome="accepted",
            metric_name="price_sync_retry",
            details={"trigger": "ON_OPEN"},
        )
        return get_project_approval_context(
            db,
            cart=cart,
            actor_id=actor_id,
            viewer_role=viewer_role,
            auto_if_stale=False,
        )

    _record_approval_observability(
        db,
        cart_id=cart.id,
        actor_id=actor_id,
        action="price_sync_retry_requested",
        outcome="not_needed",
        metric_name="price_sync_retry",
    )
    return get_project_approval_context(
        db,
        cart=cart,
        actor_id=actor_id,
        viewer_role=viewer_role,
        auto_if_stale=False,
    )


def approve_project(
    db: Session,
    *,
    cart: Cart,
    payload: ApproveCartRequest,
    actor_id: UUID,
    viewer_role: str,
    legacy_options: Optional[LegacyApprovalOptions] = None,
) -> ApprovalContextResponse | ApproveCartResponse:
    latest_evaluation = _evaluate_approval_freshness(db, cart=cart)
    has_auto_removal_blockers = any(
        reason_code in _APPROVAL_AUTO_REMOVAL_REASON_CODES
        for reason_code in latest_evaluation.blocking_reason_codes
    )

    try:
        _consume_freshness_token_with_db(
            cart_id=cart.id,
            token=payload.freshness_token,
            cart_revision=latest_evaluation.cart_revision,
            db=db,
        )
    except CartApprovalContractError as exc:
        if exc.code == "APPROVAL_CONTEXT_EXPIRED" and has_auto_removal_blockers:
            contract_error = _auto_removal_required_error(
                cart_id=cart.id,
                cart_revision=latest_evaluation.cart_revision,
                blocking_reason_codes=latest_evaluation.blocking_reason_codes,
                removed_count=latest_evaluation.blocking_rows_count,
            )
            _record_approval_observability(
                db,
                cart_id=cart.id,
                actor_id=actor_id,
                action="approval_failed",
                outcome="auto_removal_required",
                metric_name="approval_failed",
                details=dict(contract_error.details),
                reason_codes=latest_evaluation.blocking_reason_codes,
                durable=True,
            )
            raise contract_error from exc
        _record_approval_observability(
            db,
            cart_id=cart.id,
            actor_id=actor_id,
            action="approval_failed",
            outcome="context_expired",
            metric_name="approval_failed",
            details=dict(exc.details or {}),
            reason_codes=list(latest_evaluation.blocking_reason_codes),
            durable=True,
        )
        raise

    if latest_evaluation.freshness_state != "fresh":
        if has_auto_removal_blockers:
            contract_error = _auto_removal_required_error(
                cart_id=cart.id,
                cart_revision=latest_evaluation.cart_revision,
                blocking_reason_codes=latest_evaluation.blocking_reason_codes,
                removed_count=latest_evaluation.blocking_rows_count,
            )
            _record_approval_observability(
                db,
                cart_id=cart.id,
                actor_id=actor_id,
                action="approval_failed",
                outcome="auto_removal_required",
                metric_name="approval_failed",
                details=dict(contract_error.details),
                reason_codes=latest_evaluation.blocking_reason_codes,
                durable=True,
            )
            raise contract_error
        contract_error = _approval_freshness_failed_error(
            cart_id=cart.id,
            cart_revision=latest_evaluation.cart_revision,
            blocking_reason_codes=latest_evaluation.blocking_reason_codes,
        )
        _record_approval_observability(
            db,
            cart_id=cart.id,
            actor_id=actor_id,
            action="approval_failed",
            outcome="freshness_failed",
            metric_name="approval_failed",
            details=dict(contract_error.details),
            reason_codes=latest_evaluation.blocking_reason_codes,
            durable=True,
        )
        raise contract_error

    pending_approval = _get_pending_approval_with_db(cart.id, db=db)
    if pending_approval is not None and pending_approval.status == _APPROVED:
        order_id = pending_approval.order_id
        if order_id is None:
            order = order_crud.get_order_by_cart_id(db, cart.id)
            order_id = str(getattr(order, "order_code", None) or getattr(order, "id", None) or "")
        if order_id:
            _record_approval_observability(
                db,
                cart_id=cart.id,
                actor_id=actor_id,
                action="approval_completed",
                outcome="idempotent_reuse",
                metric_name="approval_completed",
            )
            return _build_approved_response(
                cart_id=cart.id,
                order_id=order_id,
                approved_at=pending_approval.approved_at or getattr(cart, "approval_date", None),
                viewer_role=viewer_role,
                idempotent_reuse=True,
                inventory_resolution=pending_approval.inventory_resolution,
            )

    existing_order = order_crud.get_order_by_cart_id(db, cart.id)
    if not bool(getattr(cart, "is_teklif", True)) and existing_order is not None:
        _record_approval_observability(
            db,
            cart_id=cart.id,
            actor_id=actor_id,
            action="approval_completed",
            outcome="idempotent_reuse",
            metric_name="approval_completed",
            details={"source": "existing_order"},
        )
        return _build_approved_response(
            cart_id=cart.id,
            order_id=str(getattr(existing_order, "order_code", None) or getattr(existing_order, "id")),
            approved_at=getattr(cart, "approval_date", None),
            viewer_role=viewer_role,
            idempotent_reuse=True,
        )

    publish_impact = _load_publish_impact_with_db(
        cart_id=cart.id,
        cart_revision=latest_evaluation.cart_revision,
        db=db,
    )
    try:
        _consume_publish_impact_confirmation_with_db(
            cart_id=cart.id,
            cart_revision=latest_evaluation.cart_revision,
            payload=payload,
            publish_impact=publish_impact,
            db=db,
        )
    except CartApprovalContractError as exc:
        if exc.code in {"IMPACT_CONFIRMATION_REQUIRED", "IMPACT_CONFIRMATION_EXPIRED"}:
            _record_approval_observability(
                db,
                cart_id=cart.id,
                actor_id=actor_id,
                action="approval_failed",
                outcome=exc.code.lower(),
                metric_name="approval_failed",
                details=dict(exc.details or {}),
                reason_codes=list(getattr(publish_impact, "top_reason_codes", []) or []),
                durable=True,
            )
        raise

    try:
        result = _execute_project_approval(
            db,
            cart_id=cart.id,
            actor_id=actor_id,
            legacy_options=legacy_options,
            source_cart_revision=latest_evaluation.cart_revision,
            client_request_id=payload.client_request_id,
        )
    except PriceSyncRequiredError as exc:
        _record_approval_observability(
            db,
            cart_id=cart.id,
            actor_id=actor_id,
            action="approval_failed",
            outcome="freshness_failed",
            metric_name="approval_failed",
            details={"message": str(exc)},
            durable=True,
        )
        raise _approval_freshness_failed_error(
            cart_id=cart.id,
            cart_revision=latest_evaluation.cart_revision,
            blocking_reason_codes=["PRICE_STALE_AT_APPROVAL"],
        ) from exc
    except (InProgressStockTxError, FailedStockTxError, CartRequirementsValidationError) as exc:
        _record_approval_observability(
            db,
            cart_id=cart.id,
            actor_id=actor_id,
            action="approval_failed",
            outcome="validation_failed",
            metric_name="approval_failed",
            details={"message": str(exc)},
            durable=True,
        )
        raise _approval_not_ready_error(str(exc)) from exc
    except ValueError as exc:
        if str(exc) == "Cart not found":
            _record_approval_observability(
                db,
                cart_id=cart.id,
                actor_id=actor_id,
                action="approval_failed",
                outcome="project_not_found",
                metric_name="approval_failed",
                durable=True,
            )
            raise CartApprovalContractError(
                status_code=404,
                code="PROJECT_NOT_FOUND",
                message="Cart not found",
            ) from exc
        _record_approval_observability(
            db,
            cart_id=cart.id,
            actor_id=actor_id,
            action="approval_failed",
            outcome="validation_failed",
            metric_name="approval_failed",
            details={"message": str(exc)},
            durable=True,
        )
        raise CartApprovalContractError(
            status_code=422,
            code="APPROVAL_VALIDATION_FAILED",
            message=str(exc),
            retryable=False,
        ) from exc

    _record_approval_observability(
        db,
        cart_id=cart.id,
        actor_id=actor_id,
        action="approval_completed",
        outcome="approved",
        metric_name="approval_completed",
        details={
            "idempotent_reuse": result.idempotent_reuse,
            "source_cart_revision": latest_evaluation.cart_revision,
            "snapshot_version_id": result.snapshot_version_id,
        },
    )
    return _build_approved_response(
        cart_id=cart.id,
        order_id=result.order_id,
        approved_at=result.approved_at,
        viewer_role=viewer_role,
        idempotent_reuse=result.idempotent_reuse,
        inventory_resolution=result.inventory_resolution,
    )
