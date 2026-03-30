from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import patch
from uuid import uuid4

from app.routes import project as project_routes
from app.schemas.project_approval import ApprovalRoleViewOut, ApproveProjectResponse
from tests.routes.project_contract_base import ProjectContractRouteTestCase


class ProjectApprovalContractPhase0102RouteTests(ProjectContractRouteTestCase):
    def test_approve_returns_201_for_dealer_without_internal_stock_fields(self) -> None:
        self._override_user("dealer")
        response_payload = ApproveProjectResponse(
            project_id=self.project_id,
            order_id="ORD-2026-000123",
            idempotent_reuse=False,
            approved_at=datetime.now(timezone.utc),
            role_view=ApprovalRoleViewOut(type="dealer", message="Sepet onaylandı, sipariş oluşturuldu."),
        )

        with patch.object(project_routes, "get_project", return_value=self._project_row()), patch.object(
            project_routes.project_approval_service,
            "approve_project",
            return_value=response_payload,
        ):
            response = self.client.post(
                f"/api/projects/{self.project_id}/approve",
                json={"freshness_token": "fr-approve"},
            )

        self.assertEqual(response.status_code, 201)
        payload = response.json()
        self.assertEqual(payload["approval_state"], "APPROVED")
        self.assertNotIn("inventory_resolution", payload)

    def test_approve_returns_201_for_admin_with_internal_fallback_field(self) -> None:
        admin_id = uuid4()
        self._override_user("admin", user_id=admin_id)
        response_payload = ApproveProjectResponse(
            project_id=self.project_id,
            order_id="ORD-2026-000124",
            idempotent_reuse=True,
            approved_at=datetime.now(timezone.utc),
            role_view=ApprovalRoleViewOut(type="admin", message="Sepet onaylandı, sipariş oluşturuldu."),
            inventory_resolution="NEGATIVE_STOCK_FALLBACK",
        )

        with patch.object(
            project_routes,
            "get_project",
            return_value=self._project_row(created_by=admin_id),
        ), patch.object(
            project_routes.project_approval_service,
            "approve_project",
            return_value=response_payload,
        ):
            response = self.client.post(
                f"/api/projects/{self.project_id}/approve",
                json={"freshness_token": "fr-admin"},
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["inventory_resolution"], "NEGATIVE_STOCK_FALLBACK")

    def test_approve_returns_contract_error_when_freshness_failed(self) -> None:
        self._override_user("dealer")

        with patch.object(project_routes, "get_project", return_value=self._project_row()), patch.object(
            project_routes.project_approval_service,
            "approve_project",
            side_effect=project_routes.project_approval_service.ProjectApprovalContractError(
                status_code=409,
                code="APPROVAL_FRESHNESS_FAILED",
                message="Approval blocked: cart freshness check failed.",
                retryable=True,
                details={"blocking_reason_codes": ["PRICE_STALE_AT_APPROVAL"]},
            ),
        ):
            response = self.client.post(
                f"/api/projects/{self.project_id}/approve",
                json={"freshness_token": "fr-stale"},
            )

        self.assertEqual(response.status_code, 409)
        payload = response.json()
        self.assertEqual(payload["error_code"], "APPROVAL_FRESHNESS_FAILED")
        self.assertEqual(payload["details"]["blocking_reason_codes"], ["PRICE_STALE_AT_APPROVAL"])

    def test_approve_returns_422_when_freshness_token_missing(self) -> None:
        self._override_user("dealer")

        with patch.object(project_routes, "get_project", return_value=self._project_row()):
            response = self.client.post(
                f"/api/projects/{self.project_id}/approve",
                json={"client_request_id": str(uuid4())},
            )

        self.assertEqual(response.status_code, 422)
        payload = response.json()
        self.assertEqual(payload["error_code"], "APPROVAL_VALIDATION_FAILED")
