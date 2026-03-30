from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from app.schemas.project_approval import ApproveProjectRequest
from app.services import project_approval
from app.services import project_pricing


class ProjectApprovalPhase0104ServiceTests(TestCase):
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

    def test_retry_project_price_sync_applies_cooldown_and_records_metrics(self) -> None:
        actor_id = uuid4()
        project = SimpleNamespace(
            id=uuid4(),
            is_teklif=True,
            price_stale=True,
            cart_revision=5,
        )

        with patch.object(project_approval, "_start_price_sync_job", return_value=True):
            context = project_approval.retry_project_price_sync(
                None,
                project=project,
                actor_id=actor_id,
                viewer_role="dealer",
            )

            with self.assertRaises(project_approval.ProjectApprovalContractError) as ctx:
                project_approval.retry_project_price_sync(
                    None,
                    project=project,
                    actor_id=actor_id,
                    viewer_role="dealer",
                )

        self.assertEqual(context.freshness_state, "stale")
        self.assertEqual(ctx.exception.code, "PRICE_SYNC_FAILED")
        self.assertIn("çok sık", ctx.exception.message.lower())
        metrics = project_approval.get_approval_metrics_snapshot()
        self.assertEqual(metrics["price_sync_retry:accepted"], 1)
        self.assertEqual(metrics["price_sync_retry:cooldown_blocked"], 1)
        audit_events = project_approval.get_approval_audit_events(project_id=project.id)
        self.assertEqual(audit_events[0]["action"], "price_sync_retry_requested")
        self.assertEqual(audit_events[-1]["outcome"], "cooldown_blocked")

    def test_approve_project_records_idempotent_completion_metric(self) -> None:
        project = SimpleNamespace(
            id=uuid4(),
            is_teklif=False,
            approval_date=datetime.now(timezone.utc),
        )
        existing_order = SimpleNamespace(id=uuid4(), order_code="ORD-2026-000503")
        evaluation = project_approval.ApprovalFreshnessEvaluation(
            project_id=project.id,
            cart_revision=1,
            freshness_state="fresh",
            blocking_reason_codes=[],
            blocking_rows_count=0,
            checked_at=datetime.now(timezone.utc),
        )

        with patch.object(
            project_approval,
            "_evaluate_approval_freshness",
            return_value=evaluation,
        ), patch.object(
            project_approval,
            "_consume_freshness_token_with_db",
            return_value={},
        ), patch.object(
            project_approval.order_crud,
            "get_order_by_project_id",
            return_value=existing_order,
        ):
            result = project_approval.approve_project(
                None,
                project=project,
                payload=ApproveProjectRequest(freshness_token="fr-fresh"),
                actor_id=uuid4(),
                viewer_role="dealer",
            )

        self.assertEqual(result.order_id, existing_order.order_code)
        metrics = project_approval.get_approval_metrics_snapshot()
        self.assertEqual(metrics["approval_completed:idempotent_reuse"], 1)
