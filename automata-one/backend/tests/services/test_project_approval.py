from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from app.schemas.project_approval import CartRowReadModel
from app.services import project_approval
from app.services import project_pricing


class ProjectApprovalServiceTests(TestCase):
    def setUp(self) -> None:
        project_approval._RUNTIME_STATE_BACKEND = "memory"
        project_approval._OBSERVABILITY_BACKEND = "memory"
        project_pricing._RETRY_COOLDOWN_BACKEND = "memory"
        project_approval.clear_project_approval_runtime_state()

    def tearDown(self) -> None:
        project_approval.clear_project_approval_runtime_state()
        project_approval._RUNTIME_STATE_BACKEND = "database"
        project_approval._OBSERVABILITY_BACKEND = "database"
        project_pricing._RETRY_COOLDOWN_BACKEND = "database"

    def test_get_project_approval_context_returns_fresh_context_with_token(self) -> None:
        project = SimpleNamespace(
            id=uuid4(),
            is_teklif=True,
            price_stale=False,
            cart_revision=7,
        )

        context = project_approval.get_project_approval_context(
            None,
            project=project,
            actor_id=uuid4(),
            viewer_role="dealer",
        )

        self.assertEqual(context.freshness_state, "fresh")
        self.assertEqual(context.cart_revision, 7)
        self.assertEqual(context.blocking_reason_codes, [])
        self.assertEqual(context.blocking_rows_count, 0)
        self.assertTrue(context.freshness_token.startswith("fr_"))

    def test_get_project_approval_context_marks_stale_when_price_is_stale(self) -> None:
        project = SimpleNamespace(
            id=uuid4(),
            is_teklif=True,
            price_stale=True,
            cart_revision=3,
        )

        context = project_approval.get_project_approval_context(
            None,
            project=project,
            actor_id=uuid4(),
            viewer_role="dealer",
        )

        self.assertEqual(context.freshness_state, "stale")
        self.assertIn("PRICE_STALE_AT_APPROVAL", context.blocking_reason_codes)
        self.assertEqual(context.blocking_rows_count, 0)

    def test_get_project_approval_context_marks_blocked_when_auto_removed_rows_exist(self) -> None:
        project = SimpleNamespace(
            id=uuid4(),
            is_teklif=True,
            price_stale=False,
            cart_revision=11,
        )
        row = CartRowReadModel(
            row_id="ps-1",
            row_type="system",
            lineage_node_id="ln-1",
            parent_lineage_node_id="ln-0",
            selected_leaf_variant_id="sv-1",
            source_kind="inherited",
            quantity=1,
            unit_price=0,
            total_price=0,
            resolution_state="auto_removed",
            invalidation_reason_code="REQUIRED_ANCESTOR_INACTIVE",
        )

        with patch.object(
            project_approval,
            "_load_rows_for_approval",
            return_value=(project, [row], {}),
        ):
            context = project_approval.get_project_approval_context(
                None,
                project=project,
                actor_id=uuid4(),
                viewer_role="admin",
            )

        self.assertEqual(context.freshness_state, "blocked")
        self.assertEqual(context.blocking_rows_count, 1)
        self.assertEqual(context.blocking_reason_codes, ["REQUIRED_ANCESTOR_INACTIVE"])

    def test_retry_project_price_sync_reuses_running_job_and_returns_stale_context(self) -> None:
        project_id = uuid4()
        project = SimpleNamespace(
            id=project_id,
            is_teklif=True,
            price_stale=True,
            cart_revision=5,
        )
        project_approval._set_sync_job(
            project_id,
            project_approval._PriceSyncJobState(
                status="RUNNING",
                trigger="ON_OPEN",
                updated_at=datetime.now(timezone.utc),
            ),
        )

        with patch.object(project_approval, "_start_price_sync_job") as start_mock:
            context = project_approval.retry_project_price_sync(
                None,
                project=project,
                actor_id=uuid4(),
                viewer_role="dealer",
            )

        self.assertEqual(context.freshness_state, "stale")
        self.assertIn("PRICE_STALE_AT_APPROVAL", context.blocking_reason_codes)
        start_mock.assert_not_called()
