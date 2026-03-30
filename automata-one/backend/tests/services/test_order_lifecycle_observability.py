from __future__ import annotations

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.services import order as order_service
from app.services import project_approval
from app.services import project_pricing


class OrderLifecycleObservabilityTests(TestCase):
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

    def test_cancel_order_emits_success_audit_and_metric(self) -> None:
        project_id = uuid4()
        actor_id = uuid4()
        order = SimpleNamespace(
            id=uuid4(),
            project_id=project_id,
            status="approved",
            tenant_id=uuid4(),
            cancellation_reason=None,
            cancellation_date=None,
        )
        cancelled_order = SimpleNamespace(
            id=order.id,
            project_id=project_id,
            status="cancelled",
            tenant_id=order.tenant_id,
            cancellation_reason="Operator note",
            cancellation_date=None,
        )
        frozen_snapshot = SimpleNamespace(
            snapshot_version_id="osv_fixed",
            snapshot_data={"snapshot_version_id": "osv_fixed"},
        )

        with patch.object(order_service, "_get_frozen_snapshot_or_raise", return_value=frozen_snapshot), patch.object(
            order_service.order_version_crud,
            "create_order_version",
        ), patch.object(
            order_service.order_crud,
            "force_cancel_order",
            return_value=cancelled_order,
        ), patch.object(
            order_service.notification_service,
            "send_order_notification",
        ), patch.object(
            order_service.activity_service,
            "record_system_activity",
        ) as activity_mock:
            result, snapshot_version_id, _ = order_service.cancel_order(
                MagicMock(),
                order=order,
                reason_code="ADMIN_DIRECT",
                reason_text="Operator note",
                performed_by=actor_id,
                revert_stock=False,
                client_request_id="req-1",
            )

        self.assertIs(result, cancelled_order)
        self.assertEqual(snapshot_version_id, "osv_fixed")
        metrics = project_approval.get_approval_metrics_snapshot()
        self.assertEqual(metrics["order_lifecycle_order_cancel:cancelled"], 1)
        events = project_approval.get_approval_audit_events(project_id=project_id)
        self.assertEqual(events[-1]["action"], "order_cancel")
        self.assertEqual(events[-1]["outcome"], "cancelled")
        self.assertEqual(events[-1]["reason_codes"], ["ADMIN_DIRECT"])
        activity_mock.assert_called_once()

    def test_reactivate_order_emits_snapshot_unavailable_observability(self) -> None:
        project_id = uuid4()
        actor_id = uuid4()
        order = SimpleNamespace(
            id=uuid4(),
            project_id=project_id,
            status="cancelled",
            tenant_id=uuid4(),
        )

        with patch.object(
            order_service,
            "_get_frozen_snapshot_or_raise",
            side_effect=ValueError("ORDER_SNAPSHOT_UNAVAILABLE"),
        ), patch.object(order_service.activity_service, "record_system_activity") as activity_mock:
            with self.assertRaises(ValueError):
                order_service.reactivate_order(
                    MagicMock(),
                    order=order,
                    restore_snapshot_version_id="osv_missing",
                    performed_by=actor_id,
                )

        metrics = project_approval.get_approval_metrics_snapshot()
        self.assertEqual(metrics["order_lifecycle_order_reactivate:snapshot_unavailable"], 1)
        events = project_approval.get_approval_audit_events(project_id=project_id)
        self.assertEqual(events[-1]["action"], "order_reactivate")
        self.assertEqual(events[-1]["outcome"], "snapshot_unavailable")
        self.assertEqual(events[-1]["reason_codes"], ["ORDER_SNAPSHOT_UNAVAILABLE"])
        activity_mock.assert_not_called()

    def test_cancel_order_state_conflict_uses_durable_observability_sink(self) -> None:
        project_id = uuid4()
        actor_id = uuid4()
        order = SimpleNamespace(
            id=uuid4(),
            project_id=project_id,
            status="delivered",
            tenant_id=uuid4(),
        )
        db = MagicMock()

        with patch.object(project_approval, "record_approval_audit") as audit_mock, patch.object(
            project_approval,
            "emit_approval_metric",
        ) as metric_mock:
            with self.assertRaises(ValueError):
                order_service.cancel_order(
                    db,
                    order=order,
                    reason_code="ADMIN_DIRECT",
                    performed_by=actor_id,
                    revert_stock=False,
                )

        self.assertIsNone(audit_mock.call_args.kwargs["db"])
        metric_mock.assert_called_once_with(
            event_name="order_lifecycle_order_cancel",
            outcome="state_conflict",
            project_id=project_id,
            db=None,
        )
