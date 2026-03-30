from __future__ import annotations

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, call, patch
from uuid import uuid4

from app.services import release_backfill


class ReleaseBackfillTests(TestCase):
    def test_backfill_lineage_roots_counts_only_missing_variants(self) -> None:
        session = MagicMock()
        variant_ids = [uuid4(), uuid4(), uuid4()]
        existing_variant_ids = {variant_ids[1]}

        with patch.object(release_backfill, "_list_system_variant_ids", return_value=variant_ids), patch.object(
            release_backfill,
            "_existing_lineage_variant_ids",
            return_value=existing_variant_ids,
        ), patch.object(release_backfill, "ensure_root_lineage_node") as ensure_root_mock:
            result = release_backfill.backfill_lineage_roots(session)

        self.assertEqual(result, 2)
        self.assertEqual(
            ensure_root_mock.call_args_list,
            [
                call(session, variant_ids[0]),
                call(session, variant_ids[1]),
                call(session, variant_ids[2]),
            ],
        )

    def test_backfill_project_system_lineage_bindings_repairs_missing_and_mismatched_rows(self) -> None:
        session = MagicMock()
        missing_lineage_row = SimpleNamespace(
            id=uuid4(),
            lineage_node_id=None,
            parent_lineage_node_id=None,
            source_kind=None,
        )
        missing_node_row = SimpleNamespace(
            id=uuid4(),
            lineage_node_id=uuid4(),
            parent_lineage_node_id=None,
            source_kind="copied",
        )
        mismatched_parent_row = SimpleNamespace(
            id=uuid4(),
            lineage_node_id=uuid4(),
            parent_lineage_node_id=uuid4(),
            source_kind="template",
        )
        expected_parent_id = uuid4()

        with patch.object(
            release_backfill,
            "_iter_project_systems",
            return_value=[missing_lineage_row, missing_node_row, mismatched_parent_row],
        ), patch.object(
            release_backfill,
            "_load_lineage_node",
            side_effect=[None, SimpleNamespace(parent_id=expected_parent_id)],
        ), patch.object(release_backfill, "bind_project_system_lineage") as bind_mock:
            result = release_backfill.backfill_project_system_lineage_bindings(session)

        self.assertEqual(result, 3)
        self.assertEqual(bind_mock.call_count, 2)
        bind_mock.assert_any_call(session, project_system=missing_lineage_row, source_kind="local")
        bind_mock.assert_any_call(session, project_system=missing_node_row, source_kind="copied")
        self.assertEqual(mismatched_parent_row.parent_lineage_node_id, expected_parent_id)
        session.add.assert_called_once_with(mismatched_parent_row)
        session.flush.assert_called_once_with()

    def test_backfill_system_variant_parent_links_backfills_authoring_field_and_syncs_lineage(self) -> None:
        session = MagicMock()
        child_variant_id = uuid4()
        parent_variant_id = uuid4()
        lineage_parent_id = uuid4()
        variant_without_parent = SimpleNamespace(
            id=child_variant_id,
            parent_system_variant_id=None,
        )
        root_variant = SimpleNamespace(
            id=parent_variant_id,
            parent_system_variant_id=None,
        )

        session.query.side_effect = [
            MagicMock(
                all=MagicMock(
                    return_value=[
                        (child_variant_id, lineage_parent_id),
                        (parent_variant_id, None),
                    ]
                )
            ),
            MagicMock(
                all=MagicMock(
                    return_value=[
                        SimpleNamespace(id=lineage_parent_id, legacy_system_variant_id=parent_variant_id),
                        SimpleNamespace(id=uuid4(), legacy_system_variant_id=child_variant_id),
                    ]
                )
            ),
        ]

        with patch.object(
            release_backfill,
            "_iter_system_variants",
            return_value=[variant_without_parent, root_variant],
        ), patch.object(release_backfill, "sync_system_variant_lineage") as sync_mock:
            result = release_backfill.backfill_system_variant_parent_links(session)

        self.assertEqual(result, 1)
        self.assertEqual(variant_without_parent.parent_system_variant_id, parent_variant_id)
        self.assertEqual(sync_mock.call_count, 2)
        session.flush.assert_called_once_with()

    def test_backfill_order_snapshot_restore_targets_fills_missing_legacy_baselines(self) -> None:
        session = MagicMock()
        created_by = uuid4()
        project_creator = uuid4()
        tenant_id = uuid4()
        order_without_baseline = SimpleNamespace(
            id=uuid4(),
            created_by=created_by,
            tenant_id=tenant_id,
            project=SimpleNamespace(created_by=project_creator, cart_revision=7),
        )
        order_without_snapshot_id = SimpleNamespace(
            id=uuid4(),
            created_by=None,
            tenant_id=tenant_id,
            project=SimpleNamespace(created_by=project_creator, cart_revision=9),
        )
        order_with_snapshot = SimpleNamespace(
            id=uuid4(),
            created_by=None,
            tenant_id=tenant_id,
            project=SimpleNamespace(created_by=None, cart_revision=11),
        )
        baseline_missing_snapshot = SimpleNamespace(id=uuid4())
        baseline_with_snapshot = SimpleNamespace(id=uuid4())

        with patch.object(
            release_backfill,
            "_iter_orders_with_projects",
            return_value=[order_without_baseline, order_without_snapshot_id, order_with_snapshot],
        ), patch.object(
            release_backfill.order_version_crud,
            "get_baseline_order_version",
            side_effect=[None, baseline_missing_snapshot, baseline_with_snapshot],
        ), patch.object(
            release_backfill.order_version_crud,
            "get_snapshot_version_id",
            side_effect=[None, "osv_existing"],
        ), patch.object(
            release_backfill.order_version_crud,
            "ensure_baseline_order_version",
        ) as ensure_baseline_mock:
            result = release_backfill.backfill_order_snapshot_restore_targets(session)

        self.assertEqual(result, 2)
        self.assertEqual(ensure_baseline_mock.call_count, 2)
        first_call = ensure_baseline_mock.call_args_list[0]
        self.assertEqual(first_call.kwargs["order"], order_without_baseline)
        self.assertEqual(first_call.kwargs["created_by"], created_by)
        self.assertEqual(first_call.kwargs["reason"], "legacy_snapshot_backfill_phase04_01")
        self.assertEqual(first_call.kwargs["source_cart_revision"], 7)
        second_call = ensure_baseline_mock.call_args_list[1]
        self.assertEqual(second_call.kwargs["order"], order_without_snapshot_id)
        self.assertEqual(second_call.kwargs["created_by"], project_creator)
        self.assertEqual(second_call.kwargs["source_cart_revision"], 9)
        session.flush.assert_called_once_with()

    def test_backfill_release_guardrails_returns_summary(self) -> None:
        session = MagicMock()

        with patch.object(release_backfill, "backfill_lineage_roots", return_value=2), patch.object(
            release_backfill,
            "backfill_project_system_lineage_bindings",
            return_value=3,
        ), patch.object(
            release_backfill,
            "backfill_order_snapshot_restore_targets",
            return_value=4,
        ), patch.object(
            release_backfill,
            "verify_catalog_hierarchy_contract_readiness",
            return_value={},
        ), patch.object(
            release_backfill,
            "verify_computed_submit_binding_readiness",
            return_value={},
        ), patch.object(
            release_backfill,
            "verify_legacy_wrapper_cutover_readiness",
            return_value={},
        ), patch.object(
            release_backfill,
            "verify_legacy_computed_payload_reference_readiness",
            return_value={},
        ):
            summary = release_backfill.backfill_release_guardrails(session)

        self.assertEqual(summary.lineage_roots_backfilled, 2)
        self.assertEqual(summary.project_system_bindings_backfilled, 3)
        self.assertEqual(summary.order_snapshot_restore_targets_backfilled, 4)
        self.assertTrue(summary.catalog_hierarchy_ready)
        self.assertTrue(summary.computed_submit_binding_ready)
        self.assertTrue(summary.legacy_wrapper_cutover_ready)
        self.assertTrue(summary.legacy_computed_payload_ready)
        self.assertTrue(summary.rollout_gate_ready)
        self.assertEqual(summary.rollout_alerts, ())

    def test_backfill_release_guardrails_collects_rollout_alerts(self) -> None:
        session = MagicMock()

        with patch.object(release_backfill, "backfill_lineage_roots", return_value=0), patch.object(
            release_backfill,
            "backfill_project_system_lineage_bindings",
            return_value=0,
        ), patch.object(
            release_backfill,
            "backfill_order_snapshot_restore_targets",
            return_value=0,
        ), patch.object(
            release_backfill,
            "verify_catalog_hierarchy_contract_readiness",
            side_effect=RuntimeError("CATALOG_HIERARCHY_NOT_READY: drift"),
        ), patch.object(
            release_backfill,
            "verify_computed_submit_binding_readiness",
            return_value={},
        ), patch.object(
            release_backfill,
            "verify_legacy_wrapper_cutover_readiness",
            side_effect=RuntimeError("LEGACY_WRAPPER_CUTOVER_NOT_READY: traffic"),
        ), patch.object(
            release_backfill,
            "verify_legacy_computed_payload_reference_readiness",
            return_value={},
        ):
            summary = release_backfill.backfill_release_guardrails(session)

        self.assertFalse(summary.catalog_hierarchy_ready)
        self.assertTrue(summary.computed_submit_binding_ready)
        self.assertFalse(summary.legacy_wrapper_cutover_ready)
        self.assertTrue(summary.legacy_computed_payload_ready)
        self.assertFalse(summary.rollout_gate_ready)
        self.assertEqual(
            summary.rollout_alerts,
            ("CATALOG_HIERARCHY_NOT_READY: drift", "LEGACY_WRAPPER_CUTOVER_NOT_READY: traffic"),
        )

    def test_backfill_order_version_snapshot_columns_materializes_snapshot_id_and_manifest(self) -> None:
        session = MagicMock()
        row = SimpleNamespace(
            id=uuid4(),
            snapshot_version_id=None,
            snapshot_data={},
            lineage_manifest=[],
        )

        with patch.object(
            release_backfill,
            "_iter_order_versions",
            return_value=[row],
        ):
            result = release_backfill.backfill_order_version_snapshot_columns(session)

        self.assertEqual(result, 1)
        self.assertTrue(str(row.snapshot_version_id).startswith("osv_legacy_"))
        self.assertEqual(row.snapshot_data["snapshot_version_id"], row.snapshot_version_id)
        self.assertEqual(row.lineage_manifest["manifest_version"], 2)
        session.add.assert_called_once_with(row)
        session.flush.assert_called_once_with()

    def test_backfill_phase04_sub_child_cutover_returns_extended_summary(self) -> None:
        session = MagicMock()

        with patch.object(
            release_backfill,
            "backfill_project_system_selection_fields",
            return_value=2,
        ), patch.object(
            release_backfill,
            "backfill_order_snapshot_restore_targets",
            return_value=3,
        ), patch.object(
            release_backfill,
            "backfill_order_version_snapshot_columns",
            return_value=4,
        ), patch.object(
            release_backfill,
            "backfill_project_product_lineage_fields",
            return_value=5,
        ), patch.object(
            release_backfill,
            "backfill_project_approval_runtime_payloads",
            return_value=6,
        ):
            summary = release_backfill.backfill_phase04_sub_child_cutover(session)

        self.assertEqual(summary.project_system_selection_fields_backfilled, 2)
        self.assertEqual(summary.order_snapshot_restore_targets_backfilled, 3)
        self.assertEqual(summary.order_version_snapshot_columns_backfilled, 4)
        self.assertEqual(summary.project_product_lineage_fields_backfilled, 5)
        self.assertEqual(summary.approval_runtime_payloads_backfilled, 6)

    def test_verify_catalog_hierarchy_contract_readiness_raises_on_invariant_drift(self) -> None:
        session = MagicMock()
        broken_parent_id = uuid4()
        broken_node = SimpleNamespace(parent_id=broken_parent_id)

        with patch.object(
            release_backfill.system_variant_crud,
            "_build_tree_index",
            return_value=({}, {}),
        ), patch.object(
            release_backfill,
            "_iter_project_systems",
            return_value=[],
        ):
            session.query.return_value.all.return_value = [broken_node]
            with self.assertRaises(RuntimeError) as ctx:
                release_backfill.verify_catalog_hierarchy_contract_readiness(session)

        self.assertIn("CATALOG_HIERARCHY_NOT_READY", str(ctx.exception))
        self.assertIn("missing_parent_nodes=1", str(ctx.exception))

    def test_verify_computed_submit_binding_readiness_requires_binding_storage(self) -> None:
        session = SimpleNamespace(bind=object())
        inspector = MagicMock()
        inspector.get_table_names.return_value = ["project_computed_system"]
        inspector.get_columns.return_value = [
            {"name": "project_id"},
            {"name": "terminal_subchild_id"},
            {"name": "catalog_snapshot_id"},
            {"name": "candidate_token_hash"},
            {"name": "computed_payload"},
        ]
        inspector.get_indexes.return_value = [
            {"name": "ix_project_computed_system_project_id"},
        ]

        with patch.object(release_backfill, "inspect", return_value=inspector):
            with self.assertRaises(RuntimeError) as ctx:
                release_backfill.verify_computed_submit_binding_readiness(session)

        self.assertIn("COMPUTED_SUBMIT_BINDING_NOT_READY", str(ctx.exception))
        self.assertIn("candidate_fingerprint", str(ctx.exception))

    def test_verify_legacy_wrapper_cutover_readiness_requires_zero_traffic(self) -> None:
        with self.assertRaises(RuntimeError) as ctx:
            release_backfill.verify_legacy_wrapper_cutover_readiness(
                {"legacy_subchild_update_retired_used": 1}
            )

        self.assertIn("LEGACY_WRAPPER_CUTOVER_NOT_READY", str(ctx.exception))
        self.assertIn("legacy_subchild_update_retired_used", str(ctx.exception))

    def test_verify_legacy_computed_payload_reference_readiness_blocks_item_key_rows(self) -> None:
        session = MagicMock()
        legacy_row = SimpleNamespace(
            id=uuid4(),
            computed_payload={"line_items": [{"item_key": "legacy-item"}]},
        )

        with patch.object(
            release_backfill,
            "_iter_project_computed_system_rows",
            return_value=[legacy_row],
        ):
            with self.assertRaises(RuntimeError) as ctx:
                release_backfill.verify_legacy_computed_payload_reference_readiness(session)

        self.assertIn("LEGACY_COMPUTED_PAYLOAD_REFERENCE_NOT_READY", str(ctx.exception))
        self.assertIn(str(legacy_row.id), str(ctx.exception))
