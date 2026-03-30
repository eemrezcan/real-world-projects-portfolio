from __future__ import annotations

import json
from datetime import timezone
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session

from app.crud import system_variant as system_variant_crud
from app.schemas.system import (
    EffectiveFormulaDefinition,
    EffectiveLineItemDefinition,
    EffectiveSystemReadModel,
    SellableSurfaceReadModel,
    TerminalCandidateResponse,
    TerminalSubchildRef,
)
from app.services.candidate_token import CandidateTokenClaims, CandidateTokenService
from app.services.catalog_browse import CatalogBrowseContractError, CatalogBrowseService
from app.services.lineage_resolution import LineageResolutionService, ResolvedTerminalCandidateInputs

SELLABLE_SURFACE_FORMULAS_SOURCE = "calc_rules_projection"


class TerminalCandidateService:
    def __init__(self, db: Session) -> None:
        self.db = db
        self.catalog_browse = CatalogBrowseService(db)
        self.lineage_resolution = LineageResolutionService(db)
        self.token_service = CandidateTokenService()

    def build_terminal_candidate(
        self,
        *,
        subchild_id: UUID,
        actor,
    ) -> TerminalCandidateResponse:
        browse_response = self.catalog_browse.list_subchild_children(
            subchild_id=subchild_id,
            actor=actor,
        )
        if browse_response.subchildren:
            raise CatalogBrowseContractError(
                status_code=409,
                code="SUBCHILD_NOT_TERMINAL",
                message="Subchild is not terminal.",
                details={"subchild_id": str(subchild_id)},
            )

        resolved = self.lineage_resolution.resolve_terminal_candidate_inputs(
            subchild_id=subchild_id,
        )
        expires_at = self.token_service.default_expires_at()
        candidate_token = self.token_service.mint(
            CandidateTokenClaims(
                terminal_subchild_id=str(resolved.lineage_node_id),
                catalog_snapshot_id=resolved.catalog_snapshot_id,
                fingerprint=resolved.effective_payload_digest,
                expires_at=expires_at,
                scope_key=self.token_service.build_scope_key(actor=actor),
            )
        )
        return TerminalCandidateResponse(
            candidate_token=candidate_token,
            candidate_expires_at=self._serialize_datetime(expires_at),
            catalog_snapshot_id=resolved.catalog_snapshot_id,
            terminal_subchild=TerminalSubchildRef(
                subchild_id=str(resolved.lineage_node_id),
                name=resolved.subchild_name,
                path=[
                    str(resolved.owning_system_id),
                    *[str(path_node_id) for path_node_id in resolved.lineage_path],
                ],
            ),
            effective_system=self._build_effective_system(resolved=resolved),
        )

    def build_sellable_surface(
        self,
        *,
        subchild_id: UUID,
        actor,
    ) -> SellableSurfaceReadModel:
        context = self.lineage_resolution.resolve_subchild_read_context(
            subchild_id=subchild_id,
            actor=actor,
        )
        self._assert_subchild_is_sellable_terminal(context=context)
        return SellableSurfaceReadModel(
            subchild_id=context.node.id,
            is_sellable=True,
            depth=context.depth,
            sellable_surface=self._build_sellable_surface_payload(context=context),
            composition=self._build_sellable_surface_composition(context=context),
        )

    def _build_effective_system(
        self,
        *,
        resolved: ResolvedTerminalCandidateInputs,
    ) -> EffectiveSystemReadModel:
        effective_payload = dict(resolved.effective_payload)
        line_item_definitions = [
            EffectiveLineItemDefinition(
                item_key=self._material_key(item),
                label=self._first_non_empty(item.get("label"), item.get("name"), self._material_key(item)),
                unit=self._first_non_empty(item.get("unit"), item.get("uom"), item.get("birim"), "ADET"),
                formula_expression=self._material_formula_expression(item),
                input_schema=dict(item.get("input_schema") or {}) if isinstance(item.get("input_schema"), dict) else {},
            )
            for item in list(effective_payload.get("materials") or [])
            if isinstance(item, dict)
        ]
        formula_definitions = [
            EffectiveFormulaDefinition(
                formula_key=self._formula_key(item),
                expression=self._first_non_empty(
                    item.get("expression"),
                    item.get("expr"),
                    item.get("formula_expression"),
                    "0",
                ),
                depends_on=[
                    str(dependency)
                    for dependency in list(item.get("depends_on") or [])
                    if dependency not in (None, "")
                ],
            )
            for item in list(effective_payload.get("formulas") or [])
            if isinstance(item, dict)
        ]
        return EffectiveSystemReadModel(
            effective_system_id=str(resolved.lineage_node_id),
            display_name=resolved.subchild_name,
            line_item_definitions=line_item_definitions,
            formula_definitions=formula_definitions,
        )

    def _assert_subchild_is_sellable_terminal(self, *, context) -> None:
        if context.child_count == 0 and context.is_sellable is True:
            return
        raise CatalogBrowseContractError(
            status_code=409,
            code="SELLABLE_ONLY_TERMINAL",
            message="Only sellable terminal subchildren can expose a sellable surface.",
            details={
                "subchild_id": str(context.node.id),
                "child_count": int(context.child_count),
                "is_sellable": bool(context.is_sellable),
            },
        )

    def _build_sellable_surface_payload(self, *, context) -> dict[str, Any]:
        return {
            "items": self._collect_bucket_items(
                context=context,
                buckets=(
                    "profile_items",
                    "glass_items",
                    "other_material_items",
                    "remote_items",
                ),
            ),
            "calc_rules": self._collect_bucket_items(context=context, buckets=("calc_rules",)),
            "calc_variables": self._collect_bucket_items(context=context, buckets=("calc_variables",)),
            "derived_variables": self._collect_bucket_items(context=context, buckets=("derived_variables",)),
            # Public formulas stay as an explicit projection of calc_rules until a
            # separate formulas authoring/storage bucket exists.
            "formulas": self._collect_formula_items(context=context),
        }

    def _build_sellable_surface_composition(self, *, context) -> dict[str, Any]:
        inherited_sources: list[dict[str, Any]] = []
        seen_source_ids: set[UUID] = set()
        for source_subchild_id in self._collect_inherited_source_ids(context=context):
            if source_subchild_id in seen_source_ids:
                continue
            seen_source_ids.add(source_subchild_id)
            source_node = system_variant_crud.get_subchild_node(
                self.db,
                subchild_id=source_subchild_id,
            )
            inherited_sources.append(
                {
                    "subchild_id": str(source_subchild_id),
                    "depth": int(getattr(source_node, "depth", 0) or 0),
                }
            )
        return {
            "inherited_sources": inherited_sources,
            "local_source": {"subchild_id": str(context.node.id)},
        }

    def _collect_bucket_items(
        self,
        *,
        context,
        buckets: tuple[str, ...],
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for bucket in buckets:
            for raw_item in list(context.effective_by_bucket.get(bucket, []) or []):
                serialized_item = self._serialize_surface_item(raw_item)
                if serialized_item:
                    items.append(serialized_item)
        return items

    def _collect_formula_items(self, *, context) -> list[dict[str, Any]]:
        formulas: list[dict[str, Any]] = []
        for raw_item in list(context.effective_by_bucket.get("calc_rules", []) or []):
            serialized_item = self._serialize_surface_item(raw_item)
            if not serialized_item:
                continue
            formula_payload = {
                "definition_id": serialized_item["definition_id"],
                "expression": serialized_item.get("expression"),
            }
            if "source_subchild_id" in serialized_item:
                formula_payload["source_subchild_id"] = serialized_item["source_subchild_id"]
            formulas.append(formula_payload)
        return formulas

    def _collect_inherited_source_ids(self, *, context) -> list[UUID]:
        inherited_source_ids: list[UUID] = []
        for bucket_items in context.effective_by_bucket.values():
            for raw_item in list(bucket_items or []):
                source_subchild_id = self._coerce_uuid(raw_item.get("source_subchild_id"))
                if source_subchild_id is None or source_subchild_id == context.node.id:
                    continue
                if source_subchild_id not in inherited_source_ids:
                    inherited_source_ids.append(source_subchild_id)
        return inherited_source_ids

    def _serialize_surface_item(self, raw_item: dict[str, Any]) -> dict[str, Any]:
        definition_id = self._coerce_uuid(raw_item.get("definition_id"))
        if definition_id is None:
            return {}
        payload: dict[str, Any] = {"definition_id": str(definition_id)}
        for field in ("label", "expression", "type"):
            value = raw_item.get(field)
            if value in (None, ""):
                continue
            payload[field] = str(value)
        source_subchild_id = self._coerce_uuid(raw_item.get("source_subchild_id"))
        if source_subchild_id is not None:
            payload["source_subchild_id"] = str(source_subchild_id)
        return payload

    def _coerce_uuid(self, value: object) -> UUID | None:
        if value in (None, ""):
            return None
        if isinstance(value, UUID):
            return value
        try:
            return UUID(str(value))
        except (TypeError, ValueError, AttributeError):
            return None

    def _material_key(self, item: dict[str, Any]) -> str:
        return self._first_non_empty(
            item.get("item_key"),
            item.get("material_id"),
            item.get("id"),
            item.get("code"),
            item.get("name"),
            self._stable_fallback(item),
        )

    def _formula_key(self, item: dict[str, Any]) -> str:
        return self._first_non_empty(
            item.get("formula_key"),
            item.get("formula_id"),
            item.get("id"),
            item.get("code"),
            item.get("name"),
            self._stable_fallback(item),
        )

    def _material_formula_expression(self, item: dict[str, Any]) -> str:
        return self._first_non_empty(
            item.get("formula_expression"),
            item.get("formula_quantity"),
            item.get("quantity_formula"),
            item.get("formula"),
            item.get("expr"),
            item.get("qty"),
            item.get("quantity"),
            "1",
        )

    def _first_non_empty(self, *values: object) -> str:
        for value in values:
            if value in (None, ""):
                continue
            return str(value)
        return ""

    def _stable_fallback(self, item: dict[str, Any]) -> str:
        return json.dumps(item, sort_keys=True, separators=(",", ":"))

    def _serialize_datetime(self, value) -> str:
        return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
