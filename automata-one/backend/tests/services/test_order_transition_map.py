from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.crud import order as order_crud


class OrderTransitionMapTests(TestCase):
    def test_cancelled_orders_can_transition_back_to_approved(self) -> None:
        self.assertEqual(order_crud.VALID_TRANSITIONS["cancelled"], ["approved"])
        self.assertIn("cancelled", order_crud.VALID_TRANSITIONS["approved"])

    def test_reactivation_clears_cancellation_metadata(self) -> None:
        order = SimpleNamespace(
            id=uuid4(),
            status="cancelled",
            cancellation_date=datetime.now(timezone.utc),
            cancellation_reason="Customer requested cancellation",
        )
        db = MagicMock()

        with patch.object(order_crud, "add_order_history"), patch(
            "app.services.notification.send_order_notification"
        ):
            updated = order_crud.change_order_status(
                db,
                order=order,
                new_status="approved",
                performed_by=uuid4(),
            )

        self.assertIs(updated, order)
        self.assertEqual(order.status, "approved")
        self.assertIsNone(order.cancellation_date)
        self.assertIsNone(order.cancellation_reason)

    def test_invalid_reactivation_target_still_raises(self) -> None:
        order = SimpleNamespace(
            id=uuid4(),
            status="cancelled",
            cancellation_date=datetime.now(timezone.utc),
            cancellation_reason="Customer requested cancellation",
        )
        db = MagicMock()

        with self.assertRaises(ValueError):
            order_crud.change_order_status(
                db,
                order=order,
                new_status="delivered",
                performed_by=uuid4(),
            )
