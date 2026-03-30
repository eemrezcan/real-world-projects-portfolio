from __future__ import annotations

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.services import lineage_resolution
from app.schemas.system import (
    CanonicalNodeCreateRequest,
    CanonicalNodeUpdateRequest,
    CanonicalOverrides,
    LeafEffectiveReadRequest,
    LeafProvenanceReadRequest,
)


class LineageResolutionServiceTests(TestCase):
    def test_validate_parent_change_rejects_reparenting(self) -> None:
        with self.assertRaises(lineage_resolution.LineageInvariantViolation) as ctx:
            lineage_resolution.validate_parent_change(uuid4(), uuid4())

        self.assertEqual(ctx.exception.reason_code, "LINEAGE_REPARENT_FORBIDDEN")

    def test_ensure_depth_within_limit_rejects_hard_limit(self) -> None:
        with self.assertRaises(lineage_resolution.LineageInvariantViolation) as ctx:
            lineage_resolution.ensure_depth_within_limit(
                lineage_resolution.LINEAGE_DEPTH_HARD_LIMIT + 1
            )

        self.assertEqual(ctx.exception.reason_code, "LINEAGE_DEPTH_HARD_LIMIT_EXCEEDED")

    def test_get_lineage_tree_shapes_crud_payload(self) -> None:
        db = MagicMock()
        service = lineage_resolution.LineageResolutionService(db)
        system_variant_id = uuid4()
        root_lineage_node_id = uuid4()

        with patch(
            "app.crud.system_variant.build_lineage_tree_read_model",
            return_value={
                "system_variant_id": system_variant_id,
                "lineage_root_identity": "sv-root-demo",
                "lineage_revision": 4,
                "nodes": [
                    {
                        "lineage_node_id": root_lineage_node_id,
                        "parent_lineage_node_id": None,
                        "depth": 0,
                        "source_kind": "inherited",
                        "archive_state": "active",
                    }
                ],
            },
        ):
            result = service.get_lineage_tree(system_variant_id=system_variant_id)

        self.assertEqual(result.system_variant_id, system_variant_id)
        self.assertEqual(result.lineage_revision, 4)
        self.assertEqual(result.nodes[0].lineage_node_id, root_lineage_node_id)

    def test_create_lineage_node_requires_current_parent_revision(self) -> None:
        db = MagicMock()
        service = lineage_resolution.LineageResolutionService(db)
        system_variant_id = uuid4()
        parent_lineage_node_id = uuid4()
        variant = SimpleNamespace(
            id=system_variant_id,
            system_id=uuid4(),
            lineage_node=SimpleNamespace(
                id=uuid4(),
                parent_id=None,
                depth=0,
                revision=1,
                legacy_system_variant=None,
            ),
        )
        parent_variant = SimpleNamespace(id=uuid4(), system_id=variant.system_id, lineage_revision=7)
        parent_node = SimpleNamespace(
            id=parent_lineage_node_id,
            depth=2,
            revision=7,
            legacy_system_variant=parent_variant,
        )
        payload = CanonicalNodeCreateRequest(
            system_variant_id=system_variant_id,
            parent_lineage_node_id=parent_lineage_node_id,
            display_name="Node A",
            source_kind="local",
            local_overrides=CanonicalOverrides(),
            expected_parent_revision=6,
            elevation_reason=None,
        )

        with patch(
            "app.crud.system_variant.get_canonical_variant",
            return_value=variant,
        ), patch(
            "app.crud.system_variant.get_canonical_lineage_node",
            return_value=parent_node,
        ):
            with self.assertRaises(lineage_resolution.LineageContractError) as ctx:
                service.create_lineage_node(
                    payload=payload,
                    idempotency_key=None,
                    actor=SimpleNamespace(id=uuid4(), role="admin"),
                )

        self.assertEqual(ctx.exception.code, "LINEAGE_REVISION_CONFLICT")

    def test_create_lineage_node_requires_elevation_for_depth_eight(self) -> None:
        db = MagicMock()
        service = lineage_resolution.LineageResolutionService(db)
        system_variant_id = uuid4()
        parent_lineage_node_id = uuid4()
        lineage_node = SimpleNamespace(
            id=uuid4(),
            parent_id=None,
            depth=0,
            revision=1,
            legacy_system_variant=None,
        )
        variant = SimpleNamespace(
            id=system_variant_id,
            system_id=uuid4(),
            lineage_node=lineage_node,
        )
        parent_variant = SimpleNamespace(id=uuid4(), system_id=variant.system_id, lineage_revision=5)
        parent_node = SimpleNamespace(
            id=parent_lineage_node_id,
            depth=7,
            revision=5,
            legacy_system_variant=parent_variant,
        )
        payload = CanonicalNodeCreateRequest(
            system_variant_id=system_variant_id,
            parent_lineage_node_id=parent_lineage_node_id,
            display_name="Node A",
            source_kind="local",
            local_overrides=CanonicalOverrides(),
            expected_parent_revision=5,
            elevation_reason=None,
        )

        with patch(
            "app.crud.system_variant.get_canonical_variant",
            return_value=variant,
        ), patch(
            "app.crud.system_variant.get_canonical_lineage_node",
            return_value=parent_node,
        ), patch(
            "app.crud.system_variant._build_tree_index",
            return_value=({lineage_node.id: lineage_node}, {None: []}),
        ), patch(
            "app.crud.system_variant._collect_subtree_ids",
            return_value={lineage_node.id},
        ):
            with self.assertRaises(lineage_resolution.LineageContractError) as ctx:
                service.create_lineage_node(
                    payload=payload,
                    idempotency_key=None,
                    actor=SimpleNamespace(id=uuid4(), role="admin"),
                )

        self.assertEqual(ctx.exception.code, "LINEAGE_DEPTH_SOFT_LIMIT_REQUIRES_ELEVATION")

    def test_update_lineage_node_delegates_patch_to_crud(self) -> None:
        db = MagicMock()
        service = lineage_resolution.LineageResolutionService(db)
        lineage_node_id = uuid4()
        node_variant = SimpleNamespace(lineage_revision=4)
        lineage_node = SimpleNamespace(
            id=lineage_node_id,
            revision=4,
            legacy_system_variant=node_variant,
        )
        payload = CanonicalNodeUpdateRequest(
            lineage_revision=4,
            archive_state="archived",
        )

        with patch(
            "app.crud.system_variant.get_canonical_lineage_node",
            return_value=lineage_node,
        ), patch(
            "app.crud.system_variant.patch_lineage_node",
            return_value={
                "lineage_node_id": lineage_node_id,
                "system_variant_id": uuid4(),
                "lineage_revision": 5,
                "depth": 2,
                "warnings": [],
            },
        ) as patch_mock:
            result = service.update_lineage_node(
                lineage_node_id=lineage_node_id,
                payload=payload,
                actor=SimpleNamespace(id=uuid4(), role="admin"),
            )

        self.assertEqual(result.lineage_revision, 5)
        self.assertEqual(
            patch_mock.call_args.kwargs["payload"]["archive_state"],
            "archived",
        )

    def test_compute_effective_payload_digest_is_stable(self) -> None:
        service = lineage_resolution.LineageResolutionService(MagicMock())

        first = service._compute_effective_payload_digest({"materials": []})
        second = service._compute_effective_payload_digest({"materials": []})

        self.assertEqual(first, second)
        self.assertTrue(first.startswith("sha256:"))

    def test_resolve_terminal_candidate_inputs_builds_snapshot_and_digest(self) -> None:
        service = lineage_resolution.LineageResolutionService(MagicMock())
        system_id = uuid4()
        root_variant_id = uuid4()
        leaf_variant_id = uuid4()
        root_lineage_node_id = uuid4()
        leaf_lineage_node_id = uuid4()
        root_node = SimpleNamespace(
            id=root_lineage_node_id,
            parent_id=None,
            depth=0,
            display_name="Root",
            source_kind="inherited",
            archive_state="active",
            legacy_system_variant=SimpleNamespace(
                id=root_variant_id,
                system_id=system_id,
                lineage_revision=5,
                lineage_root_identity="sv-root-demo",
            ),
        )
        leaf_node = SimpleNamespace(
            id=leaf_lineage_node_id,
            parent_id=root_lineage_node_id,
            depth=1,
            display_name="Leaf",
            source_kind="local",
            archive_state="active",
            legacy_system_variant=SimpleNamespace(
                id=leaf_variant_id,
                system_id=system_id,
                lineage_revision=7,
                lineage_root_identity="sv-root-demo",
            ),
        )

        with patch.object(
            service,
            "resolve_subchild_context",
            return_value=lineage_resolution.ResolvedSubchildContext(
                lineage_node_id=leaf_lineage_node_id,
                owning_system_id=system_id,
                owning_system_variant_id=root_variant_id,
                immediate_parent_type="subchild",
                immediate_parent_id=root_lineage_node_id,
            ),
        ), patch(
            "app.crud.system_variant.load_effective_candidate_inputs",
            return_value={
                "lineage_node": leaf_node,
                "lineage_path": [root_lineage_node_id, leaf_lineage_node_id],
                "lineage_nodes": [root_node, leaf_node],
                "merge_inputs": [
                    {
                        "lineage_node_id": root_lineage_node_id,
                        "local_overrides": {
                            "formulas": [{"formula_id": "f_margin", "expr": "base"}],
                            "materials": [],
                            "relations": [],
                        },
                        "local_overrides_patch": [],
                        "pricing_inputs": {},
                    },
                    {
                        "lineage_node_id": leaf_lineage_node_id,
                        "local_overrides": {
                            "formulas": [],
                            "materials": [{"material_id": "m_sensor", "qty": 1}],
                            "relations": [],
                        },
                        "local_overrides_patch": [],
                        "pricing_inputs": {"unit_price_try": 1200},
                    },
                ],
            },
        ):
            result = service.resolve_terminal_candidate_inputs(subchild_id=leaf_lineage_node_id)

        self.assertEqual(result.lineage_node_id, leaf_lineage_node_id)
        self.assertEqual(result.subchild_name, "Leaf")
        self.assertEqual(result.lineage_path, [root_lineage_node_id, leaf_lineage_node_id])
        self.assertTrue(result.catalog_snapshot_id.startswith("catalog-snapshot:"))
        self.assertTrue(result.effective_payload_digest.startswith("sha256:"))
        self.assertEqual(result.effective_payload["materials"][0]["material_id"], "m_sensor")

    def test_resolve_effective_leaf_returns_merged_payload_and_digest(self) -> None:
        service = lineage_resolution.LineageResolutionService(MagicMock())
        leaf_lineage_node_id = uuid4()
        leaf_variant_id = uuid4()
        chain = [
            {
                "lineage_node_id": uuid4(),
                "system_variant_id": uuid4(),
                "depth": 0,
                "lineage_revision": 8,
                "lineage_root_identity": "sv-root-demo",
                "source_kind": "inherited",
                "archive_state": "active",
                "local_overrides": {
                    "formulas": [{"formula_id": "f_margin", "expr": "base"}],
                    "materials": [],
                    "relations": [],
                },
                "local_overrides_patch": [],
                "pricing_inputs": {},
            },
            {
                "lineage_node_id": leaf_lineage_node_id,
                "system_variant_id": leaf_variant_id,
                "depth": 1,
                "lineage_revision": 8,
                "lineage_root_identity": "sv-root-demo",
                "source_kind": "local",
                "archive_state": "active",
                "local_overrides": {
                    "formulas": [{"formula_id": "f_margin", "expr": "(base*1.12)+labor"}],
                    "materials": [{"material_id": "m_steel", "qty": 1.25}],
                    "relations": [],
                },
                "local_overrides_patch": [
                    {"op": "replace", "path": "/pricing_inputs/waste_rate", "value": 0.03}
                ],
                "pricing_inputs": {},
            },
        ]
        payload = LeafEffectiveReadRequest(
            system_variant_id=leaf_variant_id,
            expected_lineage_revision=8,
            include=["formulas", "materials", "pricing_inputs"],
            strict_depth_guard=True,
        )

        with patch.object(
            service,
            "_load_canonical_leaf_context",
            return_value=chain,
        ):
            result = service.resolve_effective_leaf(
                lineage_node_id=leaf_lineage_node_id,
                payload=payload,
            )

        self.assertEqual(result.system_variant_id, leaf_variant_id)
        self.assertEqual(result.resolved_leaf.lineage_node_id, leaf_lineage_node_id)
        self.assertEqual(result.effective["formulas"][0]["expr"], "(base*1.12)+labor")
        self.assertEqual(result.effective["pricing_inputs"]["waste_rate"], 0.03)
        self.assertTrue(result.effective_payload_digest.startswith("sha256:"))

    def test_resolve_effective_leaf_rejects_stale_revision(self) -> None:
        service = lineage_resolution.LineageResolutionService(MagicMock())
        leaf_lineage_node_id = uuid4()
        leaf_variant_id = uuid4()
        chain = [
            {
                "lineage_node_id": leaf_lineage_node_id,
                "system_variant_id": leaf_variant_id,
                "depth": 0,
                "lineage_revision": 5,
                "lineage_root_identity": "sv-root-demo",
                "source_kind": "local",
                "archive_state": "active",
                "local_overrides": {"formulas": [], "materials": [], "relations": []},
                "local_overrides_patch": [],
                "pricing_inputs": {},
            }
        ]
        payload = LeafEffectiveReadRequest(
            system_variant_id=leaf_variant_id,
            expected_lineage_revision=4,
            include=["formulas"],
            strict_depth_guard=True,
        )

        with patch.object(
            service,
            "_load_canonical_leaf_context",
            return_value=chain,
        ):
            with self.assertRaises(lineage_resolution.LineageContractError) as ctx:
                service.resolve_effective_leaf(
                    lineage_node_id=leaf_lineage_node_id,
                    payload=payload,
                )

        self.assertEqual(ctx.exception.status_code, 412)
        self.assertEqual(ctx.exception.code, "EFFECTIVE_RESOLUTION_STALE")

    def test_read_leaf_provenance_returns_root_to_leaf_layers(self) -> None:
        service = lineage_resolution.LineageResolutionService(MagicMock())
        root_lineage_node_id = uuid4()
        leaf_lineage_node_id = uuid4()
        leaf_variant_id = uuid4()
        chain = [
            {
                "lineage_node_id": root_lineage_node_id,
                "system_variant_id": uuid4(),
                "depth": 0,
                "lineage_revision": 6,
                "lineage_root_identity": "sv-root-demo",
                "source_kind": "inherited",
                "archive_state": "active",
                "local_overrides": {
                    "formulas": [{"formula_id": "f_margin", "expr": "base"}],
                    "materials": [],
                    "relations": [],
                },
                "local_overrides_patch": [],
                "pricing_inputs": {},
            },
            {
                "lineage_node_id": leaf_lineage_node_id,
                "system_variant_id": leaf_variant_id,
                "depth": 1,
                "lineage_revision": 6,
                "lineage_root_identity": "sv-root-demo",
                "source_kind": "local",
                "archive_state": "active",
                "local_overrides": {
                    "formulas": [],
                    "materials": [{"material_id": "m_steel", "qty": 1.25}],
                    "relations": [{"target": "labor", "mode": "override", "value": 0.85}],
                },
                "local_overrides_patch": [],
                "pricing_inputs": {},
            },
        ]
        payload = LeafProvenanceReadRequest(
            system_variant_id=leaf_variant_id,
            expected_lineage_revision=6,
            include_archived_layers=False,
        )

        with patch.object(
            service,
            "_load_canonical_leaf_context",
            return_value=chain,
        ):
            result = service.read_leaf_provenance(
                lineage_node_id=leaf_lineage_node_id,
                payload=payload,
            )

        self.assertEqual(
            [layer.depth for layer in result.layers],
            [0, 1],
        )
        self.assertEqual(
            result.field_origin_index["relations.labor"]["lineage_node_id"],
            str(leaf_lineage_node_id),
        )
        self.assertEqual(
            result.effective_summary["changed_fields_count"],
            len(result.field_origin_index),
        )

    def test_bind_project_system_lineage_sets_canonical_fields(self) -> None:
        project_system = SimpleNamespace(
            id=uuid4(),
            system_variant_id=uuid4(),
            lineage_node_id=None,
            parent_lineage_node_id=None,
            source_kind=None,
            resolution_state=None,
        )
        resolved = lineage_resolution.ResolvedLineageNode(
            lineage_node_id=uuid4(),
            legacy_system_variant_id=project_system.system_variant_id,
            parent_lineage_node_id=uuid4(),
            depth=1,
            source_kind="local",
        )

        with patch.object(lineage_resolution, "resolve_lineage_node", return_value=resolved):
            result = lineage_resolution.bind_project_system_lineage(
                MagicMock(),
                project_system=project_system,
            )

        self.assertEqual(result.lineage_node_id, resolved.lineage_node_id)
        self.assertEqual(project_system.lineage_node_id, resolved.lineage_node_id)
        self.assertEqual(project_system.parent_lineage_node_id, resolved.parent_lineage_node_id)
        self.assertEqual(project_system.source_kind, "local")
        self.assertEqual(project_system.resolution_state, "active")

    def test_bind_project_system_lineage_rejects_existing_rebinding(self) -> None:
        project_system = SimpleNamespace(
            id=uuid4(),
            system_variant_id=uuid4(),
            lineage_node_id=uuid4(),
            parent_lineage_node_id=None,
            source_kind="local",
            resolution_state="active",
        )
        resolved = lineage_resolution.ResolvedLineageNode(
            lineage_node_id=uuid4(),
            legacy_system_variant_id=project_system.system_variant_id,
            parent_lineage_node_id=None,
            depth=0,
            source_kind="local",
        )

        with patch.object(lineage_resolution, "resolve_lineage_node", return_value=resolved):
            with self.assertRaises(lineage_resolution.LineageInvariantViolation) as ctx:
                lineage_resolution.bind_project_system_lineage(
                    MagicMock(),
                    project_system=project_system,
                )

        self.assertEqual(ctx.exception.reason_code, "LINEAGE_REPARENT_FORBIDDEN")

    def test_assign_system_variant_parent_sets_authoritative_parent_once(self) -> None:
        session = MagicMock()
        variant = SimpleNamespace(
            id=uuid4(),
            system_id=uuid4(),
            parent_system_variant_id=None,
            is_active=True,
            is_deleted=False,
        )
        parent_variant = SimpleNamespace(
            id=uuid4(),
            system_id=variant.system_id,
            parent_system_variant_id=None,
            is_active=True,
            is_deleted=False,
        )
        lineage_node = SimpleNamespace(
            id=uuid4(),
            legacy_system_variant_id=variant.id,
            parent_id=None,
            depth=0,
        )
        parent_lineage_node = SimpleNamespace(
            id=uuid4(),
            legacy_system_variant_id=parent_variant.id,
            parent_id=None,
            depth=2,
        )

        with patch.object(
            lineage_resolution,
            "ensure_root_lineage_node",
            side_effect=[lineage_node, parent_lineage_node],
        ), patch.object(
            lineage_resolution,
            "_load_system_variant",
            return_value=parent_variant,
        ), patch.object(
            lineage_resolution,
            "ensure_no_cycle",
        ), patch.object(
            lineage_resolution,
            "_propagate_lineage_depths",
        ) as propagate_mock, patch.object(
            lineage_resolution,
            "_sync_project_system_bindings_for_variant",
        ) as sync_bindings_mock:
            result = lineage_resolution.assign_system_variant_parent(
                session,
                variant=variant,
                parent_system_variant_id=parent_variant.id,
            )

        self.assertIs(result, lineage_node)
        self.assertEqual(variant.parent_system_variant_id, parent_variant.id)
        self.assertEqual(lineage_node.parent_id, parent_lineage_node.id)
        self.assertEqual(lineage_node.depth, 3)
        propagate_mock.assert_called_once_with(session, lineage_node=lineage_node)
        sync_bindings_mock.assert_called_once_with(
            session,
            variant_id=variant.id,
            lineage_node=lineage_node,
        )

    def test_assign_system_variant_parent_rejects_reparenting(self) -> None:
        existing_parent_id = uuid4()
        variant = SimpleNamespace(
            id=uuid4(),
            system_id=uuid4(),
            parent_system_variant_id=existing_parent_id,
        )

        with self.assertRaises(lineage_resolution.LineageInvariantViolation) as ctx:
            lineage_resolution.assign_system_variant_parent(
                MagicMock(),
                variant=variant,
                parent_system_variant_id=uuid4(),
            )

        self.assertEqual(ctx.exception.reason_code, "LINEAGE_REPARENT_FORBIDDEN")

    def test_sync_system_variant_lineage_rejects_cross_system_parent(self) -> None:
        session = MagicMock()
        variant = SimpleNamespace(
            id=uuid4(),
            system_id=uuid4(),
            parent_system_variant_id=uuid4(),
            is_active=True,
            is_deleted=False,
        )
        lineage_node = SimpleNamespace(
            id=uuid4(),
            legacy_system_variant_id=variant.id,
            parent_id=None,
            depth=0,
        )
        foreign_parent = SimpleNamespace(
            id=variant.parent_system_variant_id,
            system_id=uuid4(),
            is_active=True,
            is_deleted=False,
        )

        with patch.object(
            lineage_resolution,
            "ensure_root_lineage_node",
            return_value=lineage_node,
        ), patch.object(
            lineage_resolution,
            "_load_system_variant",
            return_value=foreign_parent,
        ):
            with self.assertRaises(lineage_resolution.LineageInvariantViolation) as ctx:
                lineage_resolution.sync_system_variant_lineage(
                    session,
                    variant=variant,
                )

        self.assertEqual(ctx.exception.reason_code, "LINEAGE_PARENT_MISSING")

    def test_resolve_lineage_node_uses_root_only_fallback_before_parent_authoring_schema(self) -> None:
        lineage_node = SimpleNamespace(
            id=uuid4(),
            legacy_system_variant_id=uuid4(),
            parent_id=None,
            depth=0,
        )

        with patch.object(
            lineage_resolution,
            "_system_variant_parent_authoring_available",
            return_value=False,
        ), patch.object(
            lineage_resolution,
            "ensure_root_lineage_node",
            return_value=lineage_node,
        ) as ensure_root_mock, patch.object(
            lineage_resolution,
            "_load_system_variant",
        ) as load_variant_mock:
            result = lineage_resolution.resolve_lineage_node(
                MagicMock(),
                lineage_node.legacy_system_variant_id,
            )

        ensure_root_mock.assert_called_once()
        load_variant_mock.assert_not_called()
        self.assertEqual(result.lineage_node_id, lineage_node.id)
        self.assertIsNone(result.parent_lineage_node_id)

    def test_build_lineage_manifest_deduplicates_and_serializes_rows(self) -> None:
        lineage_id = uuid4()
        variant_id = uuid4()
        rows = [
            SimpleNamespace(
                id=uuid4(),
                lineage_node_id=lineage_id,
                parent_lineage_node_id=None,
                system_variant_id=variant_id,
                source_kind="local",
            ),
            SimpleNamespace(
                id=uuid4(),
                lineage_node_id=lineage_id,
                parent_lineage_node_id=None,
                system_variant_id=variant_id,
                source_kind="local",
            ),
        ]

        manifest = lineage_resolution.build_lineage_manifest(rows)

        self.assertEqual(len(manifest), 1)
        self.assertEqual(manifest[0]["lineage_node_id"], str(lineage_id))
        self.assertEqual(manifest[0]["selected_leaf_variant_id"], str(variant_id))

    def test_lineage_revision_conflict_logs_observability_event(self) -> None:
        service = lineage_resolution.LineageResolutionService(MagicMock())

        with patch.object(lineage_resolution.logger, "info") as logger_mock:
            with self.assertRaises(lineage_resolution.LineageContractError):
                service._assert_revision_is_current(
                    expected_revision=3,
                    actual_revision=4,
                    lineage_node_id=uuid4(),
                )

        logger_mock.assert_called_once()
        self.assertEqual(logger_mock.call_args.args[0], "lineage_contract_event")

    def test_effective_resolution_stale_logs_observability_event(self) -> None:
        service = lineage_resolution.LineageResolutionService(MagicMock())

        with patch.object(lineage_resolution.logger, "info") as logger_mock:
            with self.assertRaises(lineage_resolution.LineageContractError):
                service._assert_effective_read_revision_is_current(
                    expected_revision=3,
                    actual_revision=4,
                    lineage_node_id=uuid4(),
                )

        logger_mock.assert_called_once()
        self.assertEqual(logger_mock.call_args.args[0], "lineage_contract_event")
