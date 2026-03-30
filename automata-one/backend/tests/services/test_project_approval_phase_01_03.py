from __future__ import annotations

from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import ANY, MagicMock, patch
from uuid import uuid4

from app.schemas.inventory import ProfileDeductionIn
from app.schemas.project import OptimizationDeductionIn
from app.schemas.project_approval import ApproveProjectRequest
from app.services import project_approval
from app.services import project_pricing


class ProjectApprovalPhase0103ServiceTests(TestCase):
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

    def test_approve_project_passes_legacy_options_through_to_execute(self) -> None:
        project = MagicMock()
        project.id = uuid4()
        project.is_teklif = True
        project.approval_date = None
        legacy_options = project_approval.LegacyApprovalOptions(
            priority="critical",
            due_date=datetime.now(timezone.utc),
            profile_deductions=[
                ProfileDeductionIn(profile_id=uuid4(), variant_key="6000", qty=2)
            ],
            other_material_deductions=[
                OptimizationDeductionIn(
                    item_type="other_material",
                    item_id=uuid4(),
                    variant_key="MAT-01",
                    qty=3,
                    uom="ADET",
                )
            ],
            other_material_engine_key="bfd_material",
        )
        evaluation = project_approval.ApprovalFreshnessEvaluation(
            project_id=project.id,
            cart_revision=13,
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
            return_value=None,
        ), patch.object(
            project_approval,
            "_execute_project_approval",
            return_value=project_approval.ApprovalExecutionResult(
                order_id="ORD-2026-000401",
                approved_at=datetime.now(timezone.utc),
                idempotent_reuse=False,
            ),
        ) as execute_mock:
            project_approval.approve_project(
                None,
                project=project,
                payload=ApproveProjectRequest(freshness_token="fr-fresh"),
                actor_id=uuid4(),
                viewer_role="dealer",
                legacy_options=legacy_options,
            )

        execute_mock.assert_called_once_with(
            ANY,
            project_id=project.id,
            actor_id=ANY,
            legacy_options=legacy_options,
            source_cart_revision=13,
            client_request_id=None,
        )

    def test_complete_retained_approval_reuses_retained_legacy_options(self) -> None:
        project_id = uuid4()
        actor_id = uuid4()
        legacy_options = project_approval.LegacyApprovalOptions(priority="urgent")
        pending = project_approval._PendingApprovalState(
            status="FINAL_PRICE_REVALIDATION_RUNNING",
            actor_id=actor_id,
            updated_at=datetime.now(timezone.utc),
            request_retained=True,
            client_request_id="req-1",
            legacy_options=legacy_options,
        )

        with patch.object(
            project_approval,
            "_execute_project_approval",
            return_value=project_approval.ApprovalExecutionResult(
                order_id="ORD-2026-000401",
                approved_at=datetime.now(timezone.utc),
                idempotent_reuse=False,
            ),
        ) as execute_mock:
            project_approval._complete_retained_approval(
                MagicMock(),
                project_id=project_id,
                pending_approval=pending,
            )

        execute_mock.assert_called_once_with(
            ANY,
            project_id=project_id,
            actor_id=actor_id,
            legacy_options=legacy_options,
        )
        stored = project_approval._get_pending_approval(project_id)
        self.assertIsNotNone(stored)
        self.assertEqual(stored.status, "APPROVED")
        self.assertEqual(stored.legacy_options, legacy_options)
