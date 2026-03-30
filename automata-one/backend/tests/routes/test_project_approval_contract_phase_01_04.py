from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import patch
from uuid import uuid4

from app.routes import project as project_routes
from app.schemas.project_approval import (
    ApprovalContextResponse,
    ApprovalRoleViewOut,
    ApproveProjectResponse,
)
from tests.routes.project_contract_base import ProjectContractRouteTestCase


def _context(project_id):
    return ApprovalContextResponse(
        project_id=project_id,
        cart_revision=15,
        freshness_state="fresh",
        freshness_token="fr-route",
        blocking_reason_codes=[],
        blocking_rows_count=0,
        checked_at=datetime.now(timezone.utc),
    )


class ProjectApprovalContractPhase0104RouteTests(ProjectContractRouteTestCase):
    def test_post_approve_and_legacy_put_share_same_terminal_state(self) -> None:
        self._override_user("dealer")
        response_payload = ApproveProjectResponse(
            project_id=self.project_id,
            order_id="ORD-2026-000501",
            idempotent_reuse=True,
            approved_at=datetime.now(timezone.utc),
            role_view=ApprovalRoleViewOut(type="dealer", message="Sepet onaylandı, sipariş oluşturuldu."),
        )

        with patch.object(project_routes, "get_project", return_value=self._project_row()), patch.object(
            project_routes.project_approval_service,
            "approve_project",
            return_value=response_payload,
        ), patch.object(
            project_routes.project_approval_service,
            "get_project_approval_context",
            return_value=_context(self.project_id),
        ):
            post_response = self.client.post(
                f"/api/projects/{self.project_id}/approve",
                json={"freshness_token": "fr-post"},
            )
            put_response = self.client.put(
                f"/api/projects/{self.project_id}",
                json={"is_teklif": False},
            )

        self.assertEqual(post_response.status_code, 201)
        self.assertEqual(put_response.status_code, 201)
        self.assertEqual(post_response.json()["order_id"], put_response.json()["order_id"])
        self.assertTrue(post_response.json()["idempotent_reuse"])
        self.assertTrue(put_response.json()["idempotent_reuse"])

    def test_approve_echoes_request_id_header(self) -> None:
        self._override_user("dealer")
        request_id = str(uuid4())
        response_payload = ApproveProjectResponse(
            project_id=self.project_id,
            order_id="ORD-2026-000502",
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
                json={"freshness_token": "fr-request", "client_request_id": request_id},
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.headers.get("X-Request-ID"), request_id)
