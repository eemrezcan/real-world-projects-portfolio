from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy.orm import Session, selectinload

from app.crud import system_variant as system_variant_crud
from app.models.system import System, SystemLineageNode, SystemVariant
from app.schemas.system import (
    CatalogParentRef,
    CatalogSubchildNode,
    CatalogSubchildrenResponse,
    CatalogSystemNode,
    CatalogSystemsResponse,
    SubchildSummaryReadModel,
)
from app.services.lineage_resolution import LineageContractError, LineageResolutionService, ensure_root_lineage_node


@dataclass(frozen=True)
class CatalogBrowseContractError(Exception):
    status_code: int
    code: str
    message: str
    details: dict[str, object]

    def __str__(self) -> str:
        return self.message


class CatalogBrowseService:
    DEFAULT_PAGE_SIZE = 20

    def __init__(self, db: Session) -> None:
        self.db = db
        self.lineage_resolution = LineageResolutionService(db)

    def list_systems(
        self,
        *,
        cursor: str | None,
        search: str | None,
        actor,
    ) -> CatalogSystemsResponse:
        page = self._decode_cursor(cursor)
        is_admin = self._is_admin(actor)

        query = (
            self.db.query(System)
            .options(selectinload(System.variants).selectinload(SystemVariant.lineage_node))
            .filter(System.is_deleted == False)  # noqa: E712
        )
        if not is_admin:
            query = query.filter(
                System.is_active == True,  # noqa: E712
                System.is_published == True,  # noqa: E712
            )
        if search:
            query = query.filter(System.name.ilike(f"%{search.strip()}%"))

        visible_rows: list[tuple[System, list[SystemVariant]]] = []
        for system in query.order_by(System.sort_index.asc(), System.name.asc(), System.created_at.desc()).all():
            root_variants = self._visible_root_variants(system=system, is_admin=is_admin)
            if not is_admin and not root_variants:
                continue
            visible_rows.append((system, root_variants))

        start = (page - 1) * self.DEFAULT_PAGE_SIZE
        end = start + self.DEFAULT_PAGE_SIZE
        page_rows = visible_rows[start:end]
        next_cursor = str(page + 1) if end < len(visible_rows) else None

        return CatalogSystemsResponse(
            systems=[
                CatalogSystemNode(
                    system_id=system.id,
                    name=str(system.name),
                    has_children=bool(root_variants),
                )
                for system, root_variants in page_rows
            ],
            next_cursor=next_cursor,
        )

    def list_system_subchildren(
        self,
        *,
        system_id: UUID,
        actor,
    ) -> CatalogSubchildrenResponse:
        is_admin = self._is_admin(actor)
        system = self._load_visible_system(system_id=system_id, is_admin=is_admin)
        root_variants = self._visible_root_variants(system=system, is_admin=is_admin)
        node_by_id, children_by_parent = system_variant_crud._build_tree_index(self.db)
        visible_lineage_node_ids = self._visible_lineage_node_ids(node_by_id=node_by_id, is_admin=is_admin)
        rows = [
            self._build_catalog_subchild_row(
                lineage_node_id=self._require_lineage_node(variant).id,
                expected_parent_type="system",
                expected_parent_id=system.id,
                expected_owning_system_id=system.id,
                expected_owning_system_variant_id=None,
                visible_lineage_node_ids=visible_lineage_node_ids,
                node_by_id=node_by_id,
                children_by_parent=children_by_parent,
            )
            for variant in root_variants
        ]
        return self._build_subchildren_response(
            parent_type="system",
            parent_id=system.id,
            rows=rows,
        )

    def list_system_subchildren_summary(
        self,
        *,
        system_id: UUID,
        actor,
    ) -> list[SubchildSummaryReadModel]:
        is_admin = self._is_admin(actor)
        system = self._load_visible_system(system_id=system_id, is_admin=is_admin)
        root_variants = self._visible_root_variants(system=system, is_admin=is_admin)
        node_by_id, children_by_parent = system_variant_crud._build_tree_index(self.db)
        visible_lineage_node_ids = self._visible_lineage_node_ids(
            node_by_id=node_by_id,
            is_admin=is_admin,
        )
        return [
            self._to_subchild_summary(
                self._build_catalog_subchild_row(
                    lineage_node_id=self._require_lineage_node(variant).id,
                    expected_parent_type="system",
                    expected_parent_id=system.id,
                    expected_owning_system_id=system.id,
                    expected_owning_system_variant_id=None,
                    visible_lineage_node_ids=visible_lineage_node_ids,
                    node_by_id=node_by_id,
                    children_by_parent=children_by_parent,
                )
            )
            for variant in root_variants
        ]

    def list_subchild_children(
        self,
        *,
        subchild_id: UUID,
        actor,
    ) -> CatalogSubchildrenResponse:
        is_admin = self._is_admin(actor)
        parent_node = self._load_visible_subchild(subchild_id=subchild_id, is_admin=is_admin)
        node_by_id, children_by_parent = system_variant_crud._build_tree_index(self.db)
        visible_lineage_node_ids = self._visible_lineage_node_ids(node_by_id=node_by_id, is_admin=is_admin)
        parent_context = self._resolve_subchild_context(subchild_id=parent_node.id)
        rows = [
            self._build_catalog_subchild_row(
                lineage_node_id=child.id,
                expected_parent_type="subchild",
                expected_parent_id=parent_node.id,
                expected_owning_system_id=parent_context.owning_system_id,
                expected_owning_system_variant_id=parent_context.owning_system_variant_id,
                visible_lineage_node_ids=visible_lineage_node_ids,
                node_by_id=node_by_id,
                children_by_parent=children_by_parent,
            )
            for child in children_by_parent.get(parent_node.id, [])
            if child.id in visible_lineage_node_ids
        ]
        return self._build_subchildren_response(
            parent_type="subchild",
            parent_id=parent_node.id,
            rows=rows,
        )

    def list_subchild_children_summary(
        self,
        *,
        subchild_id: UUID,
        actor,
    ) -> list[SubchildSummaryReadModel]:
        is_admin = self._is_admin(actor)
        parent_node = self._load_visible_subchild(subchild_id=subchild_id, is_admin=is_admin)
        node_by_id, children_by_parent = system_variant_crud._build_tree_index(self.db)
        visible_lineage_node_ids = self._visible_lineage_node_ids(
            node_by_id=node_by_id,
            is_admin=is_admin,
        )
        parent_context = self._resolve_subchild_context(subchild_id=parent_node.id)
        return [
            self._to_subchild_summary(
                self._build_catalog_subchild_row(
                    lineage_node_id=child.id,
                    expected_parent_type="subchild",
                    expected_parent_id=parent_node.id,
                    expected_owning_system_id=parent_context.owning_system_id,
                    expected_owning_system_variant_id=parent_context.owning_system_variant_id,
                    visible_lineage_node_ids=visible_lineage_node_ids,
                    node_by_id=node_by_id,
                    children_by_parent=children_by_parent,
                )
            )
            for child in children_by_parent.get(parent_node.id, [])
            if child.id in visible_lineage_node_ids
        ]

    def _decode_cursor(self, cursor: str | None) -> int:
        if cursor in (None, ""):
            return 1
        try:
            page = int(cursor)
        except (TypeError, ValueError) as exc:
            raise CatalogBrowseContractError(
                status_code=400,
                code="BAD_CURSOR",
                message="Cursor must be a positive integer string.",
                details={"cursor": cursor},
            ) from exc
        if page < 1:
            raise CatalogBrowseContractError(
                status_code=400,
                code="BAD_CURSOR",
                message="Cursor must be a positive integer string.",
                details={"cursor": cursor},
            )
        return page

    def _is_admin(self, actor) -> bool:
        return getattr(actor, "role", None) == "admin"

    def _load_visible_system(self, *, system_id: UUID, is_admin: bool) -> System:
        query = (
            self.db.query(System)
            .options(selectinload(System.variants).selectinload(SystemVariant.lineage_node))
            .filter(
                System.id == system_id,
                System.is_deleted == False,  # noqa: E712
            )
        )
        if not is_admin:
            query = query.filter(
                System.is_active == True,  # noqa: E712
                System.is_published == True,  # noqa: E712
            )
        system = query.first()
        if system is None:
            raise CatalogBrowseContractError(
                status_code=404,
                code="SYSTEM_NOT_FOUND",
                message="System not found.",
                details={"system_id": str(system_id)},
            )
        return system

    def _load_visible_subchild(self, *, subchild_id: UUID, is_admin: bool) -> SystemLineageNode:
        node = system_variant_crud.get_canonical_lineage_node(self.db, lineage_node_id=subchild_id)
        if node is None or not self._is_visible_node(node=node, is_admin=is_admin):
            raise CatalogBrowseContractError(
                status_code=404,
                code="SUBCHILD_NOT_FOUND",
                message="Subchild not found.",
                details={"subchild_id": str(subchild_id)},
            )
        return node

    def _visible_root_variants(self, *, system: System, is_admin: bool) -> list[SystemVariant]:
        variants = [
            variant
            for variant in sorted(
                list(getattr(system, "variants", []) or []),
                key=lambda row: (
                    int(getattr(row, "sort_index", 0) or 0),
                    str(getattr(row, "name", "") or "").lower(),
                    str(getattr(row, "created_at", "") or ""),
                ),
            )
            if (
                getattr(variant, "parent_system_variant_id", None) is None
                and self._is_visible_variant(variant=variant, is_admin=is_admin)
                and self._is_visible_node(
                    node=self._require_lineage_node(variant),
                    is_admin=is_admin,
                )
            )
        ]
        return variants

    def _require_lineage_node(self, variant: SystemVariant) -> SystemLineageNode:
        node = getattr(variant, "lineage_node", None)
        if node is None:
            node = ensure_root_lineage_node(self.db, variant.id)
        if node is None:
            raise CatalogBrowseContractError(
                status_code=404,
                code="SUBCHILD_NOT_FOUND",
                message="Subchild not found.",
                details={"system_variant_id": str(getattr(variant, "id", ""))},
            )
        return node

    def _is_visible_variant(self, *, variant: SystemVariant | None, is_admin: bool) -> bool:
        if variant is None or bool(getattr(variant, "is_deleted", False)):
            return False
        if is_admin:
            return True
        system = getattr(variant, "system", None)
        return bool(
            getattr(variant, "is_active", False)
            and getattr(variant, "is_published", False)
            and system is not None
            and not bool(getattr(system, "is_deleted", False))
            and bool(getattr(system, "is_active", False))
            and bool(getattr(system, "is_published", False))
        )

    def _is_visible_node(self, *, node: SystemLineageNode | None, is_admin: bool) -> bool:
        if node is None:
            return False
        if str(getattr(node, "archive_state", "active") or "active").strip().lower() == "archived":
            return False
        variant = getattr(node, "legacy_system_variant", None) if node is not None else None
        return self._is_visible_variant(variant=variant, is_admin=is_admin)

    def _visible_lineage_node_ids(
        self,
        *,
        node_by_id: dict[UUID, SystemLineageNode],
        is_admin: bool,
    ) -> set[UUID]:
        return {
            node_id
            for node_id, node in node_by_id.items()
            if self._is_visible_node(node=node, is_admin=is_admin)
        }

    def _resolve_subchild_context(self, *, subchild_id: UUID):
        try:
            return self.lineage_resolution.resolve_subchild_context(subchild_id=subchild_id)
        except LineageContractError as exc:
            raise CatalogBrowseContractError(
                status_code=exc.status_code,
                code=exc.code,
                message=exc.message,
                details=exc.details,
            ) from exc

    def _build_catalog_subchild_row(
        self,
        *,
        lineage_node_id: UUID,
        expected_parent_type: str,
        expected_parent_id: UUID,
        expected_owning_system_id: UUID,
        expected_owning_system_variant_id: UUID | None,
        visible_lineage_node_ids: set[UUID],
        node_by_id: dict[UUID, SystemLineageNode],
        children_by_parent: dict[UUID | None, list[SystemLineageNode]],
    ) -> dict[str, object]:
        context = self._resolve_subchild_context(subchild_id=lineage_node_id)
        if (
            context.immediate_parent_type != expected_parent_type
            or context.immediate_parent_id != expected_parent_id
            or context.owning_system_id != expected_owning_system_id
            or (
                expected_owning_system_variant_id is not None
                and context.owning_system_variant_id != expected_owning_system_variant_id
            )
        ):
            raise CatalogBrowseContractError(
                status_code=409,
                code="SUBCHILD_CONTEXT_INVALID",
                message="Subchild context could not be resolved.",
                details={"subchild_id": str(lineage_node_id)},
            )
        try:
            return system_variant_crud.build_catalog_subchild_projection(
                self.db,
                lineage_node_id=lineage_node_id,
                visible_lineage_node_ids=visible_lineage_node_ids,
                node_by_id=node_by_id,
                children_by_parent=children_by_parent,
            )
        except ValueError as exc:
            raise CatalogBrowseContractError(
                status_code=404,
                code="SUBCHILD_NOT_FOUND",
                message="Subchild not found.",
                details={"subchild_id": str(lineage_node_id)},
            ) from exc

    def _build_subchildren_response(
        self,
        *,
        parent_type: str,
        parent_id: UUID,
        rows: list[dict[str, object]],
    ) -> CatalogSubchildrenResponse:
        return CatalogSubchildrenResponse(
            parent=CatalogParentRef(parent_type=parent_type, parent_id=parent_id),
            subchildren=[
                CatalogSubchildNode(
                    subchild_id=row["subchild_id"],
                    name=row["name"],
                    is_terminal=row["is_terminal"],
                    has_children=row["has_children"],
                )
                for row in rows
            ],
        )

    def _to_subchild_summary(self, row: dict[str, object]) -> SubchildSummaryReadModel:
        depth = int(row.get("depth", 0) or 0)
        child_count = int(row.get("child_count", 0) or 0)
        is_terminal = bool(row.get("is_terminal", child_count == 0))
        return SubchildSummaryReadModel(
            subchild_id=row["subchild_id"],
            name=str(row.get("name", "") or ""),
            mother_subchild_id=row.get("mother_subchild_id"),
            sort_index=int(row.get("sort_index", 0) or 0),
            depth=depth,
            is_terminal=is_terminal,
            is_sellable=bool(row.get("is_sellable", False)),
            child_count=child_count,
            depth_warning=depth >= 7,
            depth_blocked=depth >= 9,
        )
