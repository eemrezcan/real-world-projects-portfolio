from __future__ import annotations

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import ANY, MagicMock, patch
from uuid import uuid4

from app.services import order as order_service


class OrderReactivateSnapshotServiceTests(TestCase):
    def test_reactivate_restores_exact_requested_snapshot_row(self) -> None:
        order = SimpleNamespace(
            id=uuid4(),
            project_id=uuid4(),
            status="cancelled",
            tenant_id=uuid4(),
        )
        requested_snapshot = SimpleNamespace(
            snapshot_version_id="osv_fixed",
            snapshot_data={"snapshot_version_id": "osv_fixed"},
            items_snapshot={},
            pricing_snapshot={"id": str(uuid4()), "totals": {"grand_total": "0"}},
        )
        baseline_snapshot = SimpleNamespace(
            snapshot_version_id="osv_fixed",
            snapshot_data={"snapshot_version_id": "osv_fixed"},
            items_snapshot={},
            pricing_snapshot={"id": str(uuid4()), "totals": {"grand_total": "0"}},
        )
        reactivated_order = SimpleNamespace(
            id=order.id,
            project_id=order.project_id,
            status="approved",
            tenant_id=order.tenant_id,
        )

        with patch.object(
            order_service,
            "_get_snapshot_by_version_id_or_raise",
            return_value=requested_snapshot,
        ), patch.object(
            order_service,
            "_get_frozen_snapshot_or_raise",
            return_value=baseline_snapshot,
        ), patch.object(
            order_service,
            "_restore_financial_snapshot",
        ) as restore_mock, patch.object(
            order_service.order_crud,
            "change_order_status",
            return_value=reactivated_order,
        ), patch.object(
            order_service,
            "_record_reactivation_history",
        ), patch.object(
            order_service.notification_service,
            "send_order_notification",
        ), patch.object(
            order_service,
            "_record_order_lifecycle_observability",
        ):
            result, snapshot_version_id, message = order_service.reactivate_order(
                MagicMock(),
                order=order,
                restore_snapshot_version_id="osv_fixed",
                performed_by=uuid4(),
            )

        self.assertIs(result, reactivated_order)
        self.assertEqual(snapshot_version_id, "osv_fixed")
        self.assertEqual(message, "Order reactivated from frozen snapshot.")
        restore_mock.assert_called_once_with(
            ANY,
            order=order,
            order_version=requested_snapshot,
        )
