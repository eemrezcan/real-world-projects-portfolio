from __future__ import annotations

from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.services import project_approval
from app.services import project_pricing


class ProjectApprovalObservabilityTests(TestCase):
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

    def test_record_approval_audit_preserves_reason_codes_and_source(self) -> None:
        project_id = uuid4()
        actor_id = uuid4()

        project_approval.record_approval_audit(
            project_id=project_id,
            actor_id=actor_id,
            action="cart_open_resolve",
            outcome="blocked",
            details={"viewer_role": "admin"},
            reason_codes=["REQUIRED_ANCESTOR_INACTIVE", "REQUIRED_ANCESTOR_INACTIVE"],
            source="cart_open",
        )

        events = project_approval.get_approval_audit_events(project_id=project_id)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["action"], "cart_open_resolve")
        self.assertEqual(events[0]["outcome"], "blocked")
        self.assertEqual(events[0]["reason_codes"], ["REQUIRED_ANCESTOR_INACTIVE"])
        self.assertEqual(events[0]["source"], "cart_open")

    def test_rollout_summary_includes_new_release_gate_alerts(self) -> None:
        with patch.object(
            project_approval,
            "get_approval_metrics_snapshot",
            return_value={
                "cart_open_resolve:blocked": 2,
                "order_lifecycle_order_cancel:state_conflict": 1,
                "order_lifecycle_order_reactivate:snapshot_unavailable": 3,
            },
        ), patch.object(project_approval.approval_runtime_crud, "list_runtime_rows", return_value=[]):
            summary = project_approval.get_approval_rollout_summary(MagicMock())

        self.assertIn("cart_open_blocked", summary["alerts"])
        self.assertIn("order_lifecycle_conflict", summary["alerts"])
        self.assertIn("order_snapshot_unavailable", summary["alerts"])
        self.assertEqual(summary["cart_open_blocked_count"], 2)
        self.assertEqual(summary["order_lifecycle_conflict_count"], 1)
        self.assertEqual(summary["order_snapshot_unavailable_count"], 3)
        self.assertFalse(summary["cleanup_gate_ready"])

    def test_record_approval_audit_commits_managed_session_when_db_not_provided(self) -> None:
        project_id = uuid4()
        actor_id = uuid4()
        managed_db = MagicMock()
        project_approval._OBSERVABILITY_BACKEND = "database"

        with patch.object(
            project_approval,
            "SessionLocal",
            return_value=managed_db,
        ), patch.object(
            project_approval.approval_observability_crud,
            "create_audit_event",
        ) as create_mock:
            project_approval.record_approval_audit(
                project_id=project_id,
                actor_id=actor_id,
                action="approval_failed",
                outcome="freshness_failed",
                details={"cart_revision": 4},
                reason_codes=["APPROVAL_FRESHNESS_FAILED"],
                source="approval",
                db=None,
            )

        create_mock.assert_called_once()
        managed_db.commit.assert_called_once_with()
        managed_db.close.assert_called_once_with()
