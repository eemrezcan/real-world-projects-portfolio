from __future__ import annotations

from collections import Counter
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
import logging
from threading import Lock
from typing import Any
from uuid import UUID, uuid4

from fastapi.encoders import jsonable_encoder
from sqlalchemy.orm import Session

from app.crud.cart import get_project
from app.models.cart import Cart, CartComputedSystem
from app.schemas.cart_computed_system import ComputedPayload, ComputedSystemReadModel, ComputedSystemSubmitRequest
from app.services.catalog_browse import CatalogBrowseContractError
from app.services.lineage_resolution import LineageContractError
from app.services.terminal_candidate import TerminalCandidateService

logger = logging.getLogger(__name__)
_PROJECT_COMPUTED_SYSTEM_METRICS_LOCK = Lock()
_PROJECT_COMPUTED_SYSTEM_METRICS: Counter[str] = Counter()
PROJECT_COMPUTED_CHECKSUM_RECIPE_VERSION = "subchild-sellable-surface-v1"


@dataclass(frozen=True)
class CartComputedSystemContractError(Exception):
    status_code: int
    code: str
    message: str
    details: dict[str, object]

    def __str__(self) -> str:
        return self.message


def log_project_computed_system_event(event: str, payload: dict[str, object]) -> None:
    logger.info("project_computed_system_event", extra={"event": event, **payload})


def clear_project_computed_system_metrics() -> None:
    with _PROJECT_COMPUTED_SYSTEM_METRICS_LOCK:
        _PROJECT_COMPUTED_SYSTEM_METRICS.clear()


def get_project_computed_system_metrics_snapshot() -> dict[str, int]:
    with _PROJECT_COMPUTED_SYSTEM_METRICS_LOCK:
        return dict(_PROJECT_COMPUTED_SYSTEM_METRICS)


def build_project_computed_checksum_payload(
    *,
    payload: ComputedSystemSubmitRequest,
    current_surface,
) -> dict[str, Any]:
    return {
        "subchild_id": str(current_surface.subchild_id),
        "inputs": jsonable_encoder(payload.inputs, exclude_none=True),
        "formula_engine": payload.client_context.formula_engine,
        "formula_engine_version": payload.client_context.formula_engine_version,
        "sellable_surface": jsonable_encoder(
            current_surface.sellable_surface,
            exclude_none=True,
        ),
    }


def hash_project_computed_checksum_payload(payload: Any) -> str:
    serialized = json.dumps(
        jsonable_encoder(payload, exclude_none=True),
        sort_keys=True,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    return f"sha256:{digest}"


def count_legacy_computed_payload_reference_gaps(raw_payload: dict[str, Any] | None) -> int:
    if not isinstance(raw_payload, dict):
        return 0
    line_items = raw_payload.get("line_items")
    if not isinstance(line_items, list):
        return 0
    gap_count = 0
    for line_item in line_items:
        if not isinstance(line_item, dict):
            continue
        source_item_id = line_item.get("source_item_id")
        item_key = line_item.get("item_key")
        if source_item_id in (None, "") and item_key not in (None, ""):
            gap_count += 1
    return gap_count


class CartComputedSystemService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.sellable_surface_service = TerminalCandidateService(db)

    def submit(
        self,
        *,
        cart_id: UUID,
        payload: ComputedSystemSubmitRequest,
        actor,
    ) -> ComputedSystemReadModel:
        observed_subchild_id = self._stringify_identifier(getattr(payload, "subchild_id", None))
        cart = None
        try:
            cart = self._ensure_project_access(cart_id=cart_id, actor=actor)
            current_surface = self._load_current_sellable_surface(
                subchild_id=payload.subchild_id,
                actor=actor,
            )
            self._assert_payload_matches_surface(
                payload=payload,
                current_surface=current_surface,
            )
            current_surface_checksum = self._build_current_surface_checksum(
                payload=payload,
                current_surface=current_surface,
            )
            self._assert_surface_is_fresh(
                payload=payload,
                current_surface_checksum=current_surface_checksum,
            )
            row = self._persist_computed_system(
                cart=cart,
                payload=payload,
                actor=actor,
                current_surface_checksum=current_surface_checksum,
            )
            self._record_submit_event(
                cart_id=cart.id,
                subchild_id=payload.subchild_id,
                outcome="submitted",
                details={
                    "line_item_count": len(payload.computed_payload.line_items),
                    "sellable_surface_checksum": current_surface_checksum,
                },
            )
            return self._build_read_model(row)
        except CartComputedSystemContractError as exc:
            self.db.rollback()
            self._record_submit_event(
                cart_id=getattr(cart, "id", cart_id),
                subchild_id=observed_subchild_id,
                outcome=exc.code.lower(),
                details=dict(exc.details or {}),
            )
            raise
        except Exception:
            self.db.rollback()
            self._record_submit_event(
                cart_id=getattr(cart, "id", cart_id),
                subchild_id=observed_subchild_id,
                outcome="unexpected_error",
                details={},
            )
            raise

    def get(
        self,
        *,
        cart_id: UUID,
        computed_system_id: UUID,
        actor,
    ) -> ComputedSystemReadModel:
        cart = self._ensure_project_access(cart_id=cart_id, actor=actor)
        row = self._load_computed_system(
            cart=cart,
            computed_system_id=computed_system_id,
        )
        return self._build_read_model(row)

    def _ensure_project_access(self, *, cart_id: UUID, actor) -> Cart:
        cart = get_project(self.db, cart_id)
        if cart is None:
            raise CartComputedSystemContractError(
                status_code=404,
                code="PROJECT_NOT_FOUND",
                message="Cart not found.",
                details={"cart_id": str(cart_id)},
            )
        if getattr(actor, "role", None) not in {"dealer", "admin"} or getattr(cart, "created_by", None) != getattr(actor, "id", None):
            raise CartComputedSystemContractError(
                status_code=403,
                code="FORBIDDEN",
                message="Cart access denied.",
                details={"cart_id": str(cart_id)},
            )
        return cart

    def _load_computed_system(
        self,
        *,
        cart: Cart,
        computed_system_id: UUID,
    ) -> CartComputedSystem:
        row = (
            self.db.query(CartComputedSystem)
            .filter(
                CartComputedSystem.id == computed_system_id,
                CartComputedSystem.cart_id == cart.id,
            )
            .first()
        )
        if row is not None:
            return row
        raise CartComputedSystemContractError(
            status_code=404,
            code="PROJECT_NOT_FOUND",
            message="Cart or computed system not found in allowed scope.",
            details={"computed_system_id": str(computed_system_id)},
        )

    def _load_current_sellable_surface(self, *, subchild_id: UUID, actor):
        try:
            return self.sellable_surface_service.build_sellable_surface(
                subchild_id=subchild_id,
                actor=actor,
            )
        except (CatalogBrowseContractError, LineageContractError) as exc:
            raise CartComputedSystemContractError(
                status_code=exc.status_code,
                code=exc.code,
                message=exc.message,
                details=dict(exc.details or {}),
            ) from exc

    def _assert_payload_matches_surface(
        self,
        *,
        payload: ComputedSystemSubmitRequest,
        current_surface,
    ) -> None:
        visible_source_item_ids = {
            str(item.get("definition_id"))
            for item in list((current_surface.sellable_surface or {}).get("items", []) or [])
            if isinstance(item, dict) and item.get("definition_id") not in (None, "")
        }
        invalid_source_item_ids = sorted(
            {
                str(line_item.source_item_id)
                for line_item in payload.computed_payload.line_items
                if str(line_item.source_item_id) not in visible_source_item_ids
            }
        )
        if not invalid_source_item_ids:
            return
        raise CartComputedSystemContractError(
            status_code=422,
            code="INVALID_REFERENCE_ID",
            message="Computed payload references unavailable sellable-surface items.",
            details={
                "source_item_ids": invalid_source_item_ids,
                "subchild_id": str(payload.subchild_id),
            },
        )

    def _assert_surface_is_fresh(
        self,
        *,
        payload: ComputedSystemSubmitRequest,
        current_surface_checksum: str,
    ) -> None:
        if payload.client_context.client_calculation_checksum == current_surface_checksum:
            return
        raise CartComputedSystemContractError(
            status_code=409,
            code="STALE_SELLABLE_SURFACE",
            message="Sellable surface changed after read; refetch required.",
            details={
                "subchild_id": str(payload.subchild_id),
                "client_calculation_checksum": payload.client_context.client_calculation_checksum,
                "current_sellable_surface_checksum": current_surface_checksum,
            },
        )

    def _build_current_surface_checksum(
        self,
        *,
        payload: ComputedSystemSubmitRequest,
        current_surface,
    ) -> str:
        checksum_payload = build_project_computed_checksum_payload(
            payload=payload,
            current_surface=current_surface,
        )
        return hash_project_computed_checksum_payload(checksum_payload)

    def _persist_computed_system(
        self,
        *,
        cart: Cart,
        payload: ComputedSystemSubmitRequest,
        actor,
        current_surface_checksum: str,
    ) -> CartComputedSystem:
        row = CartComputedSystem(
            id=uuid4(),
            cart_id=cart.id,
            terminal_subchild_id=payload.subchild_id,
            catalog_snapshot_id=None,
            candidate_token_hash=self._build_internal_binding_hash(
                cart_id=cart.id,
                subchild_id=payload.subchild_id,
                current_surface_checksum=current_surface_checksum,
            ),
            candidate_fingerprint=current_surface_checksum,
            computed_payload=self._encode_payload(payload.computed_payload),
            client_context=self._encode_client_context(
                payload=payload,
                current_surface_checksum=current_surface_checksum,
            ),
            submitted_by=getattr(actor, "id", None),
            created_at=datetime.now(timezone.utc),
        )
        self.db.add(row)
        self.db.commit()
        self.db.refresh(row)
        return row

    def _build_internal_binding_hash(
        self,
        *,
        cart_id: UUID,
        subchild_id: UUID,
        current_surface_checksum: str,
    ) -> str:
        serialized = f"{cart_id}:{subchild_id}:{current_surface_checksum}"
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()

    def _encode_payload(self, payload: ComputedPayload) -> dict[str, Any]:
        return jsonable_encoder(payload, exclude_none=True)

    def _encode_client_context(
        self,
        *,
        payload: ComputedSystemSubmitRequest,
        current_surface_checksum: str,
    ) -> dict[str, Any]:
        encoded = jsonable_encoder(payload.client_context, exclude_none=True)
        encoded["checksum_recipe_version"] = PROJECT_COMPUTED_CHECKSUM_RECIPE_VERSION
        encoded["submitted_inputs"] = jsonable_encoder(payload.inputs, exclude_none=True)
        encoded["sellable_surface_checksum"] = current_surface_checksum
        return encoded

    def _build_read_model(self, row: CartComputedSystem) -> ComputedSystemReadModel:
        created_at = getattr(row, "created_at", None)
        created_at_value = (
            created_at.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
            if created_at is not None
            else ""
        )
        return ComputedSystemReadModel(
            computed_system_id=str(row.id),
            cart_id=str(row.cart_id),
            subchild_id=str(row.terminal_subchild_id),
            inputs=self._extract_inputs(getattr(row, "client_context", None)),
            catalog_snapshot_id=getattr(row, "catalog_snapshot_id", None),
            computed_payload=ComputedPayload.parse_obj(getattr(row, "computed_payload", {}) or {}),
            created_at=created_at_value,
        )

    def _extract_inputs(self, client_context: dict[str, Any] | None) -> dict[str, Any]:
        if not isinstance(client_context, dict):
            return {}
        submitted_inputs = client_context.get("submitted_inputs")
        if isinstance(submitted_inputs, dict):
            return dict(submitted_inputs)
        fallback_inputs = client_context.get("inputs")
        if isinstance(fallback_inputs, dict):
            return dict(fallback_inputs)
        return {}

    def _hash_json_payload(self, payload: Any, *, prefixed: bool) -> str:
        serialized = json.dumps(
            jsonable_encoder(payload, exclude_none=True),
            sort_keys=True,
            separators=(",", ":"),
        )
        digest = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        if prefixed:
            return f"sha256:{digest}"
        return digest

    def _record_submit_event(
        self,
        *,
        cart_id: UUID,
        subchild_id: UUID | str | None,
        outcome: str,
        details: dict[str, object] | None = None,
    ) -> None:
        metric_key = f"computed_submit:{outcome}"
        with _PROJECT_COMPUTED_SYSTEM_METRICS_LOCK:
            _PROJECT_COMPUTED_SYSTEM_METRICS[metric_key] += 1
        log_project_computed_system_event(
            "computed_submit",
            {
                "cart_id": str(cart_id),
                "subchild_id": self._stringify_identifier(subchild_id),
                "outcome": str(outcome),
                "details": dict(details or {}),
            },
        )

    def _stringify_identifier(self, value: UUID | str | None) -> str | None:
        if value in (None, ""):
            return None
        return str(value)
