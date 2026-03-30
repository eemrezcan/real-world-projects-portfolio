from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import patch
from uuid import uuid4

from app.routes import project as project_routes
from app.schemas.project_approval import ApprovalContextResponse
from tests.routes.project_contract_base import ProjectContractRouteTestCase


def _context(project_id, *, cart_revision: int, freshness_state: str, reasons: list[str] | None = None):
    return ApprovalContextResponse(
        project_id=project_id,
        cart_revision=cart_revision,
        freshness_state=freshness_state,
        freshness_token="fr_test_token",
        blocking_reason_codes=reasons or [],
        blocking_rows_count=len(reasons or []),
        checked_at=datetime.now(timezone.utc),
    )


class ProjectApprovalContractPhase0101RouteTests(ProjectContractRouteTestCase):
    def test_get_approval_context_returns_200_with_freshness_payload(self) -> None:
        self._override_user("dealer")

        with patch.object(project_routes, "get_project", return_value=self._project_row()), patch.object(
            project_routes.project_approval_service,
            "get_project_approval_context",
            return_value=_context(self.project_id, cart_revision=12, freshness_state="fresh"),
        ):
            response = self.client.get(f"/api/projects/{self.project_id}/approval-context")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["freshness_state"], "fresh")
        self.assertEqual(payload["cart_revision"], 12)
        self.assertEqual(payload["blocking_reason_codes"], [])

    def test_get_approval_context_returns_top_level_contract_error(self) -> None:
        self._override_user("dealer")

        with patch.object(project_routes, "get_project", return_value=self._project_row()), patch.object(
            project_routes.project_approval_service,
            "get_project_approval_context",
            side_effect=project_routes.project_approval_service.ProjectApprovalContractError(
                status_code=409,
                code="APPROVAL_FRESHNESS_FAILED",
                message="Approval blocked: cart freshness check failed.",
                retryable=True,
                details={"blocking_reason_codes": ["PRICE_STALE_AT_APPROVAL"]},
            ),
        ):
            response = self.client.get(f"/api/projects/{self.project_id}/approval-context")

        self.assertEqual(response.status_code, 409)
        payload = response.json()
        self.assertEqual(payload["error_code"], "APPROVAL_FRESHNESS_FAILED")
        self.assertTrue(payload["retryable"])
        self.assertEqual(payload["details"]["blocking_reason_codes"], ["PRICE_STALE_AT_APPROVAL"])

    def test_retry_price_sync_returns_200_with_context(self) -> None:
        self._override_user("dealer")

        with patch.object(project_routes, "get_project", return_value=self._project_row()), patch.object(
            project_routes.project_approval_service,
            "retry_project_price_sync",
            return_value=_context(
                self.project_id,
                cart_revision=4,
                freshness_state="stale",
                reasons=["PRICE_STALE_AT_APPROVAL"],
            ),
        ):
            response = self.client.post(
                f"/api/projects/{self.project_id}/price-sync/retry",
                json={"reason": "USER_RETRY"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["freshness_state"], "stale")

    def test_retry_price_sync_returns_403_for_out_of_scope_dealer(self) -> None:
        self._override_user("dealer")

        with patch.object(project_routes, "get_project", return_value=self._project_row(created_by=uuid4())):
            response = self.client.post(
                f"/api/projects/{self.project_id}/price-sync/retry",
                json={"reason": "USER_RETRY"},
            )

        self.assertEqual(response.status_code, 403)
        payload = response.json()
        self.assertEqual(payload["error_code"], "ROLE_ACCESS_DENIED")
