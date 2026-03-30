from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.schemas.project_approval import CartOpenResolveRequest, CartRowReadModel
from app.services import project_approval
from app.services import project_cart_resolver


class ProjectCartResolverServiceTests(TestCase):
    def setUp(self) -> None:
        project_approval._OBSERVABILITY_BACKEND = "memory"
        project_approval.clear_project_approval_runtime_state()

    def tearDown(self) -> None:
        project_approval.clear_project_approval_runtime_state()
        project_approval._OBSERVABILITY_BACKEND = "database"

    def test_build_cart_open_response_hides_auto_removed_rows_for_dealer(self) -> None:
        project = SimpleNamespace(
            id=uuid4(),
            cart_revision=9,
            price_stale=False,
        )
        rows = [
            CartRowReadModel(
                row_id="ps-1",
                row_type="system",
                lineage_node_id=str(uuid4()),
                parent_lineage_node_id=None,
                selected_leaf_variant_id=str(uuid4()),
                source_kind="local",
                quantity=2,
                unit_price=100,
                total_price=200,
                resolution_state="active",
                invalidation_reason_code=None,
            ),
            CartRowReadModel(
                row_id="pp-1",
                row_type="product",
                lineage_node_id=None,
                parent_lineage_node_id=None,
                selected_leaf_variant_id=None,
                source_kind="local",
                quantity=1,
                unit_price=0,
                total_price=0,
                resolution_state="auto_removed",
                invalidation_reason_code="SELECTED_LEAF_DELETED",
            ),
        ]

        response = project_approval.build_cart_open_response(
            project=project,
            rows=rows,
            viewer_role="dealer",
            resolved_at=datetime.now(timezone.utc),
        )

        self.assertEqual(response.resolution_state, "resolved")
        self.assertEqual(len(response.rows), 1)
        self.assertIsNone(response.auto_removed_summary)
        self.assertEqual(response.sync_visibility.mode, "silent")
        self.assertEqual(response.blocking_reason_codes, ["SELECTED_LEAF_DELETED"])

    def test_build_cart_open_response_returns_admin_summary_and_notices(self) -> None:
        project = SimpleNamespace(
            id=uuid4(),
            cart_revision=11,
            price_stale=False,
        )
        rows = [
            CartRowReadModel(
                row_id="ps-1",
                row_type="system",
                lineage_node_id=str(uuid4()),
                parent_lineage_node_id=None,
                selected_leaf_variant_id=str(uuid4()),
                source_kind="local",
                quantity=1,
                unit_price=0,
                total_price=0,
                resolution_state="auto_removed",
                invalidation_reason_code="TEMPLATE_REFERENCE_REMOVED",
            ),
            CartRowReadModel(
                row_id="pp-1",
                row_type="product",
                lineage_node_id=None,
                parent_lineage_node_id=None,
                selected_leaf_variant_id=None,
                source_kind="local",
                quantity=1,
                unit_price=0,
                total_price=0,
                resolution_state="auto_removed",
                invalidation_reason_code="SELECTED_LEAF_DELETED",
            ),
        ]

        response = project_approval.build_cart_open_response(
            project=project,
            rows=rows,
            viewer_role="admin",
            resolved_at=datetime.now(timezone.utc),
        )

        self.assertEqual(response.sync_visibility.mode, "informational")
        self.assertEqual(response.auto_removed_summary.removed_count, 2)
        self.assertEqual(len(response.auto_removed_summary.reasons), 2)
        self.assertEqual(len(response.sync_visibility.admin_notices), 2)
        self.assertEqual(
            response.blocking_reason_codes,
            ["SELECTED_LEAF_DELETED", "TEMPLATE_REFERENCE_REMOVED"],
        )

    def test_build_cart_open_response_marks_blocked_when_prices_remain_stale(self) -> None:
        project = SimpleNamespace(
            id=uuid4(),
            cart_revision=3,
            price_stale=True,
        )
        rows = [
            CartRowReadModel(
                row_id="ps-1",
                row_type="system",
                lineage_node_id=str(uuid4()),
                parent_lineage_node_id=None,
                selected_leaf_variant_id=str(uuid4()),
                source_kind="local",
                quantity=1,
                unit_price=10,
                total_price=10,
                resolution_state="active",
                invalidation_reason_code=None,
            )
        ]

        response = project_approval.build_cart_open_response(
            project=project,
            rows=rows,
            viewer_role="dealer",
            resolved_at=datetime.now(timezone.utc),
        )

        self.assertEqual(response.resolution_state, "blocked")
        self.assertEqual(response.blocking_reason_codes, ["PRICE_STALE_AT_APPROVAL"])

    def test_open_resolve_project_cart_refreshes_pricing_and_commits(self) -> None:
        project_id = uuid4()
        user = SimpleNamespace(id=uuid4(), role="dealer")
        project = SimpleNamespace(id=project_id, cart_revision=5, price_stale=False)
        db = MagicMock()
        rows = [
            CartRowReadModel(
                row_id="ps-1",
                row_type="system",
                lineage_node_id=str(uuid4()),
                parent_lineage_node_id=None,
                selected_leaf_variant_id=str(uuid4()),
                source_kind="local",
                quantity=1,
                unit_price=10,
                total_price=10,
                resolution_state="active",
                invalidation_reason_code=None,
            )
        ]
        response_payload = project_approval.build_cart_open_response(
            project=project,
            rows=rows,
            viewer_role="dealer",
            resolved_at=datetime.now(timezone.utc),
        )

        with patch.object(
            project_cart_resolver,
            "_load_project_for_cart",
            side_effect=[project, project],
        ), patch.object(
            project_cart_resolver,
            "_reconcile_project_system_rows",
            return_value=False,
        ), patch.object(
            project_cart_resolver,
            "_needs_pricing_refresh",
            return_value=True,
        ), patch.object(
            project_cart_resolver,
            "_refresh_project_pricing",
        ) as refresh_mock, patch.object(
            project_cart_resolver,
            "_build_cart_rows",
            return_value=rows,
        ), patch.object(
            project_approval,
            "build_cart_open_response",
            return_value=response_payload,
        ):
            response = project_cart_resolver.open_resolve_project_cart(
                db,
                project=project,
                user=user,
                payload=CartOpenResolveRequest(trigger="cart_open"),
            )

        self.assertIs(response, response_payload)
        refresh_mock.assert_called_once()
        db.commit.assert_called_once()

    def test_open_resolve_project_cart_rolls_back_on_contract_error(self) -> None:
        project = SimpleNamespace(id=uuid4())
        user = SimpleNamespace(id=uuid4(), role="dealer")
        db = MagicMock()

        with patch.object(
            project_cart_resolver,
            "_load_project_for_cart",
            return_value=project,
        ), patch.object(
            project_cart_resolver,
            "_reconcile_project_system_rows",
            side_effect=project_cart_resolver.ProjectCartResolverContractError(
                status_code=422,
                error_code="LINEAGE_INVARIANT_VIOLATION",
                message="Cart lineage resolution failed.",
            ),
        ), patch.object(
            project_cart_resolver.activity_service,
            "record_lineage_cutover_event_durable",
        ):
            with self.assertRaises(project_cart_resolver.ProjectCartResolverContractError):
                project_cart_resolver.open_resolve_project_cart(
                    db,
                    project=project,
                    user=user,
                    payload=CartOpenResolveRequest(trigger="cart_open"),
                )

        db.rollback.assert_called_once()

    def test_open_resolve_project_cart_failure_uses_durable_observability_sink(self) -> None:
        project = SimpleNamespace(id=uuid4(), cart_revision=0)
        user = SimpleNamespace(id=uuid4(), role="dealer")
        db = MagicMock()

        with patch.object(
            project_cart_resolver,
            "_load_project_for_cart",
            return_value=project,
        ), patch.object(
            project_cart_resolver,
            "_reconcile_project_system_rows",
            side_effect=project_cart_resolver.ProjectCartResolverContractError(
                status_code=422,
                error_code="LINEAGE_INVARIANT_VIOLATION",
                message="Cart lineage resolution failed.",
            ),
        ), patch.object(
            project_approval,
            "record_approval_audit",
        ) as audit_mock, patch.object(
            project_approval,
            "emit_approval_metric",
        ) as metric_mock, patch.object(
            project_cart_resolver.activity_service,
            "record_lineage_cutover_event_durable",
        ) as activity_mock:
            with self.assertRaises(project_cart_resolver.ProjectCartResolverContractError):
                project_cart_resolver.open_resolve_project_cart(
                    db,
                    project=project,
                    user=user,
                    payload=CartOpenResolveRequest(trigger="cart_open"),
                )

        self.assertIsNone(audit_mock.call_args.kwargs["db"])
        metric_mock.assert_called_once_with(
            event_name="cart_open_resolve",
            outcome="failed",
            project_id=project.id,
            db=None,
        )
        activity_mock.assert_called_once()

    def test_normalize_system_cart_projection_promotes_leaf_target(self) -> None:
        db = MagicMock()
        root_id = uuid4()
        leaf_id = uuid4()
        leaf_variant_id = uuid4()
        row = SimpleNamespace(
            id=uuid4(),
            lineage_node_id=root_id,
            parent_lineage_node_id=None,
            effective_cart_selection_target_lineage_node_id=None,
            ancestor_context_lineage_node_ids=None,
            same_source_group_id=None,
            selection_revision=3,
            source_kind="local",
            system_variant_id=uuid4(),
        )
        root_node = SimpleNamespace(id=root_id, parent_id=None, source_kind="local", same_source_group_id="grp:local:root")
        leaf_node = SimpleNamespace(
            id=leaf_id,
            parent_id=root_id,
            legacy_system_variant_id=leaf_variant_id,
            source_kind="local",
            same_source_group_id="grp:local:leaf",
        )
        changed = project_cart_resolver._normalize_system_cart_projection(
            db,
            row=row,
            node_by_id={
                root_id: root_node,
                leaf_id: leaf_node,
            },
            children_by_parent={
                None: [root_node],
                root_id: [leaf_node],
                leaf_id: [],
            },
        )

        self.assertTrue(changed)
        self.assertEqual(row.lineage_node_id, leaf_id)
        self.assertEqual(row.parent_lineage_node_id, root_id)
        self.assertEqual(row.effective_cart_selection_target_lineage_node_id, leaf_id)
        self.assertEqual(row.ancestor_context_lineage_node_ids, [root_id])
        self.assertEqual(row.same_source_group_id, "grp:local:leaf")
        self.assertEqual(row.system_variant_id, leaf_variant_id)
        self.assertEqual(row.selection_revision, 4)
        db.add.assert_called_with(row)

    def test_build_product_row_surfaces_same_source_group_metadata(self) -> None:
        product_row = SimpleNamespace(
            id=uuid4(),
            product=SimpleNamespace(),
            quantity=1,
            unit_price=Decimal("25"),
            component_metadata=None,
            resolution_state="active",
            is_active=True,
            invalidation_reason_code=None,
            same_source_group_id="grp:inherited:tpl-22",
            inherited_source_lock_reason="template_inherited",
            provenance_lineage_node_id=uuid4(),
        )

        row = project_cart_resolver._build_product_row(product_row)

        self.assertEqual(row.same_source_group_id, "grp:inherited:tpl-22")
        self.assertEqual(row.source_kind, "inherited")
