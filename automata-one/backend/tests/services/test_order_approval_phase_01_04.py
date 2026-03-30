from __future__ import annotations

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.services import order as order_service
from app.services import project_approval
from app.services import project_pricing


class OrderApprovalPhase0104ServiceTests(TestCase):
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

    def test_create_order_on_project_approval_reuses_existing_order_without_duplicate_notification(self) -> None:
        project = SimpleNamespace(id=uuid4(), customer_id=None, approval_date=None)
        existing_order = SimpleNamespace(id=uuid4(), order_code="ORD-2026-000601")

        with patch.object(
            order_service.order_crud,
            "get_order_by_project_id",
            return_value=existing_order,
        ), patch.object(order_service.notification_service, "send_order_notification") as notify_mock:
            result = order_service.create_order_on_project_approval(
                MagicMock(),
                project=project,
                tenant_id=uuid4(),
                performed_by=uuid4(),
            )

        self.assertIs(result, existing_order)
        notify_mock.assert_not_called()
        metrics = project_approval.get_approval_metrics_snapshot()
        self.assertEqual(metrics["order_creation:reused_existing"], 1)
