from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

import main  # noqa: F401

from app.routes import order as order_routes


class OrderReactivateRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = FastAPI()
        self.app.include_router(order_routes.router)
        self.client = TestClient(self.app)
        self.order_id = uuid4()
        self.db = MagicMock()
        self.app.dependency_overrides[order_routes.get_db] = lambda: self.db

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        self.client.close()

    def _override_user(self, role: str) -> None:
        user_id = uuid4()

        def _current_user():
            return SimpleNamespace(id=user_id, role=role)

        self.app.dependency_overrides[order_routes.get_current_user] = _current_user

    def test_admin_can_reactivate_cancelled_order(self) -> None:
        self._override_user("admin")
        cancelled_order = SimpleNamespace(id=self.order_id, status="cancelled")
        reactivated_order = SimpleNamespace(id=self.order_id, status="approved")

        with patch.object(order_routes, "_get_order_with_access", return_value=cancelled_order), patch.object(
            order_routes.order_service,
            "reactivate_order",
            return_value=(
                reactivated_order,
                "osv_fixed",
                "Order reactivated from frozen snapshot.",
            ),
        ), patch.object(order_routes.order_crud, "get_order_by_id", return_value=reactivated_order):
            response = self.client.post(
                f"/api/orders/{self.order_id}/reactivate",
                json={"restore_snapshot_version_id": "osv_fixed"},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["status"], "approved")
        self.assertEqual(payload["snapshot_version_id"], "osv_fixed")

    def test_dealer_cannot_reactivate_order(self) -> None:
        self._override_user("dealer")

        response = self.client.post(
            f"/api/orders/{self.order_id}/reactivate",
            json={"restore_snapshot_version_id": "osv_fixed"},
        )

        self.assertEqual(response.status_code, 403)
        payload = response.json()
        detail = payload.get("detail", payload)
        self.assertEqual(detail["error_code"], "ROLE_ACCESS_DENIED")

    def test_reactivate_returns_contract_conflict_body_for_non_cancelled_order(self) -> None:
        self._override_user("admin")
        approved_order = SimpleNamespace(id=self.order_id, status="approved")

        with patch.object(order_routes, "_get_order_with_access", return_value=approved_order), patch.object(
            order_routes.order_service,
            "reactivate_order",
            side_effect=ValueError("ORDER_STATE_CONFLICT"),
        ):
            response = self.client.post(
                f"/api/orders/{self.order_id}/reactivate",
                json={"restore_snapshot_version_id": "osv_fixed"},
            )

        self.assertEqual(response.status_code, 409)
        detail = response.json()["detail"]
        self.assertEqual(detail["error_code"], "ORDER_STATE_CONFLICT")
        self.assertEqual(detail["details"]["current_status"], "approved")
        self.assertEqual(detail["details"]["requested_action"], "reactivate")

    def test_reactivate_returns_snapshot_unavailable_contract_body(self) -> None:
        self._override_user("admin")
        cancelled_order = SimpleNamespace(id=self.order_id, status="cancelled")

        with patch.object(order_routes, "_get_order_with_access", return_value=cancelled_order), patch.object(
            order_routes.order_service,
            "reactivate_order",
            side_effect=ValueError("ORDER_SNAPSHOT_UNAVAILABLE"),
        ):
            response = self.client.post(
                f"/api/orders/{self.order_id}/reactivate",
                json={"restore_snapshot_version_id": "osv_missing"},
            )

        self.assertEqual(response.status_code, 409)
        detail = response.json()["detail"]
        self.assertEqual(detail["error_code"], "ORDER_SNAPSHOT_UNAVAILABLE")
        self.assertEqual(detail["details"]["requested_action"], "reactivate")
