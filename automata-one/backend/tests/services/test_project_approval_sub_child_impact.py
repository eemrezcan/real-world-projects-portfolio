from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.schemas.project_approval import ApproveProjectRequest, SubChildPublishImpactReadModel
from app.services import project_approval
from app.services import project_pricing


class ProjectApprovalSubChildImpactServiceTests(TestCase):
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

    def test_get_project_approval_context_includes_publish_impact_block(self) -> None:
        project = SimpleNamespace(
            id=uuid4(),
            is_teklif=True,
            price_stale=False,
            cart_revision=12,
        )
        publish_impact = SubChildPublishImpactReadModel(
            impact_hash="sha256:impact",
            requires_confirmation=True,
            impacted_count=2,
            top_reason_codes=["DESCENDANT_WILL_BE_REMOVED"],
        )

        with patch.object(
            project_approval,
            "_load_publish_impact_with_db",
            return_value=publish_impact,
        ):
            context = project_approval.get_project_approval_context(
                None,
                project=project,
                actor_id=uuid4(),
                viewer_role="dealer",
            )

        self.assertIsNotNone(context.sub_child_publish_impact)
        self.assertEqual(context.sub_child_publish_impact.impact_hash, "sha256:impact")
        self.assertTrue(context.sub_child_publish_impact.requires_confirmation)

    def test_approve_project_requires_impact_confirmation_when_publish_impact_demands_it(self) -> None:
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
            return_value={},
        ), patch.object(
            project_approval,
            "_load_publish_impact_with_db",
            return_value=SubChildPublishImpactReadModel(
                impact_hash="sha256:impact",
                requires_confirmation=True,
                impacted_count=1,
                top_reason_codes=["DESCENDANT_WILL_BE_REMOVED"],
            ),
        ), patch.object(
            project_approval.order_crud,
            "get_order_by_project_id",
            return_value=None,
        ):
            with self.assertRaises(project_approval.ProjectApprovalContractError) as ctx:
                project_approval.approve_project(
                    None,
                    project=project,
                    payload=ApproveProjectRequest(freshness_token="fr-impact"),
                    actor_id=uuid4(),
                    viewer_role="dealer",
                )

        self.assertEqual(ctx.exception.code, "IMPACT_CONFIRMATION_REQUIRED")
        self.assertEqual(ctx.exception.details["cart_revision"], 9)

    def test_approve_project_rejects_stale_impact_hash_even_with_valid_freshness_token(self) -> None:
        project = SimpleNamespace(
            id=uuid4(),
            is_teklif=True,
            price_stale=False,
            approval_date=None,
        )
        evaluation = project_approval.ApprovalFreshnessEvaluation(
            project_id=project.id,
            cart_revision=7,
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
            project_approval,
            "_load_publish_impact_with_db",
            return_value=SubChildPublishImpactReadModel(
                impact_hash="sha256:expected",
                requires_confirmation=True,
                impacted_count=2,
                top_reason_codes=["REQUIRED_ANCESTOR_INACTIVE"],
            ),
        ), patch.object(
            project_approval.order_crud,
            "get_order_by_project_id",
            return_value=None,
        ):
            with self.assertRaises(project_approval.ProjectApprovalContractError) as ctx:
                project_approval.approve_project(
                    None,
                    project=project,
                    payload=ApproveProjectRequest(
                        freshness_token="fr-impact",
                        impact_confirmation_token="ict_123",
                        expected_impact_hash="sha256:stale",
                    ),
                    actor_id=uuid4(),
                    viewer_role="dealer",
                )

        self.assertEqual(ctx.exception.code, "IMPACT_CONFIRMATION_EXPIRED")

    def test_stale_impact_hash_uses_durable_observability_sink(self) -> None:
        project = SimpleNamespace(
            id=uuid4(),
            is_teklif=True,
            price_stale=False,
            approval_date=None,
        )
        evaluation = project_approval.ApprovalFreshnessEvaluation(
            project_id=project.id,
            cart_revision=7,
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
            project_approval,
            "_load_publish_impact_with_db",
            return_value=SubChildPublishImpactReadModel(
                impact_hash="sha256:expected",
                requires_confirmation=True,
                impacted_count=2,
                top_reason_codes=["REQUIRED_ANCESTOR_INACTIVE"],
            ),
        ), patch.object(
            project_approval.order_crud,
            "get_order_by_project_id",
            return_value=None,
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
                    payload=ApproveProjectRequest(
                        freshness_token="fr-impact",
                        impact_confirmation_token="ict_123",
                        expected_impact_hash="sha256:stale",
                    ),
                    actor_id=uuid4(),
                    viewer_role="dealer",
                )

        self.assertIsNone(audit_mock.call_args.kwargs["db"])
        metric_mock.assert_called_once_with(
            event_name="approval_failed",
            outcome="impact_confirmation_expired",
            project_id=project.id,
            db=None,
        )
