from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.core.exceptions import InsufficientStockError
from app.schemas.project_approval import ApproveProjectRequest
from app.services import project_approval
from app.services import project_pricing


class ProjectApprovalPhase0102ServiceTests(TestCase):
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

    def test_approve_project_rejects_expired_freshness_token(self) -> None:
        project = SimpleNamespace(
            id=uuid4(),
            is_teklif=True,
            price_stale=False,
            approval_date=None,
        )
        evaluation = project_approval.ApprovalFreshnessEvaluation(
            project_id=project.id,
            cart_revision=9,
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
            side_effect=project_approval.ProjectApprovalContractError(
                status_code=409,
                code="APPROVAL_CONTEXT_EXPIRED",
                message="Approval blocked: approval context expired.",
                retryable=True,
            ),
        ):
            with self.assertRaises(project_approval.ProjectApprovalContractError) as ctx:
                project_approval.approve_project(
                    None,
                    project=project,
                    payload=ApproveProjectRequest(freshness_token="fr-expired"),
                    actor_id=uuid4(),
                    viewer_role="dealer",
                )

        self.assertEqual(ctx.exception.code, "APPROVAL_CONTEXT_EXPIRED")

    def test_approve_project_returns_auto_removal_required_when_blocked(self) -> None:
        project = SimpleNamespace(
            id=uuid4(),
            is_teklif=True,
            price_stale=False,
            approval_date=None,
        )
        evaluation = project_approval.ApprovalFreshnessEvaluation(
            project_id=project.id,
            cart_revision=4,
            freshness_state="blocked",
            blocking_reason_codes=["REQUIRED_ANCESTOR_INACTIVE"],
            blocking_rows_count=2,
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
        ):
            with self.assertRaises(project_approval.ProjectApprovalContractError) as ctx:
                project_approval.approve_project(
                    None,
                    project=project,
                    payload=ApproveProjectRequest(freshness_token="fr-blocked"),
                    actor_id=uuid4(),
                    viewer_role="dealer",
                )

        self.assertEqual(ctx.exception.code, "AUTO_REMOVAL_REQUIRED")
        self.assertEqual(ctx.exception.details["removed_count"], 2)

    def test_auto_removal_required_uses_durable_observability_sink(self) -> None:
        project = SimpleNamespace(
            id=uuid4(),
            is_teklif=True,
            price_stale=False,
            approval_date=None,
        )
        evaluation = project_approval.ApprovalFreshnessEvaluation(
            project_id=project.id,
            cart_revision=4,
            freshness_state="blocked",
            blocking_reason_codes=["REQUIRED_ANCESTOR_INACTIVE"],
            blocking_rows_count=2,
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
            project_approval,
            "record_approval_audit",
        ) as audit_mock, patch.object(
            project_approval,
            "emit_approval_metric",
        ) as metric_mock:
            with self.assertRaises(project_approval.ProjectApprovalContractError):
                project_approval.approve_project(
                    MagicMock(),
                    project=project,
                    payload=ApproveProjectRequest(freshness_token="fr-blocked"),
                    actor_id=uuid4(),
                    viewer_role="dealer",
                )

        self.assertIsNone(audit_mock.call_args.kwargs["db"])
        metric_mock.assert_called_once_with(
            event_name="approval_failed",
            outcome="auto_removal_required",
            project_id=project.id,
            db=None,
        )

    def test_execute_project_approval_uses_negative_stock_fallback_internally(self) -> None:
        actor_id = uuid4()
        project_id = uuid4()
        order_code = "ORD-2026-000200"
        project_row = SimpleNamespace(id=project_id, is_teklif=True, approval_date=datetime.now(timezone.utc))
        tx_row = SimpleNamespace(mode="allow_negative")
        db = MagicMock()
        db.query.return_value.filter.return_value.first.side_effect = [
            SimpleNamespace(id=actor_id),
            project_row,
        ]

        with patch.object(
            project_approval.order_crud,
            "get_order_by_project_id",
            side_effect=[None, SimpleNamespace(id=uuid4(), order_code=order_code)],
        ), patch.object(
            project_approval.inventory_service,
            "approve_project_with_inventory",
            side_effect=[
                InsufficientStockError([{"item": "profile"}]),
                (project_row, tx_row),
            ],
        ) as approve_mock:
            result = project_approval._execute_project_approval(
                db,
                project_id=project_id,
                actor_id=actor_id,
                source_cart_revision=12,
                client_request_id="req-approval",
            )

        self.assertEqual(result.order_id, order_code)
        self.assertEqual(result.inventory_resolution, "NEGATIVE_STOCK_FALLBACK")
        self.assertFalse(result.idempotent_reuse)
        self.assertEqual(approve_mock.call_args_list[1].kwargs["stock_resolution"], "allow_negative")
        self.assertEqual(approve_mock.call_args_list[1].kwargs["source_cart_revision"], 12)

    def test_approve_project_returns_idempotent_terminal_result_for_existing_order(self) -> None:
        project = SimpleNamespace(
            id=uuid4(),
            is_teklif=False,
            approval_date=datetime.now(timezone.utc),
        )
        existing_order = SimpleNamespace(id=uuid4(), order_code="ORD-2026-000201")
        evaluation = project_approval.ApprovalFreshnessEvaluation(
            project_id=project.id,
            cart_revision=2,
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
        self.assertTrue(result.idempotent_reuse)
