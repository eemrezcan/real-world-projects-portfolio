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
        cart_revision=21,
        freshness_state="fresh",
        freshness_token="fr-successor",
        blocking_reason_codes=[],
        blocking_rows_count=0,
        checked_at=datetime.now(timezone.utc),
    )


class ProjectApprovalContractPhase0201RouteTests(ProjectContractRouteTestCase):
    def test_legacy_put_ignores_non_approval_metadata_fields_and_emits_successor_link(self) -> None:
        self._override_user("dealer")
        response_payload = ApproveProjectResponse(
            project_id=self.project_id,
            order_id="ORD-2026-000701",
            idempotent_reuse=False,
            approved_at=datetime.now(timezone.utc),
            role_view=ApprovalRoleViewOut(type="dealer", message="Sepet onaylandı, sipariş oluşturuldu."),
        )

        with patch.object(project_routes, "get_project", return_value=self._project_row()), patch.object(
            project_routes.project_approval_service,
            "get_project_approval_context",
            return_value=_context(self.project_id),
        ), patch.object(
            project_routes.project_approval_service,
            "approve_project",
            return_value=response_payload,
        ) as approve_mock, patch.object(project_routes, "update_project_all") as update_mock:
            response = self.client.put(
                f"/api/projects/{self.project_id}",
                json={
                    "is_teklif": False,
                    "priority": "urgent",
                    "project_name": "Ignored legacy metadata",
                    "paint_status": "ignored",
                },
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.headers.get("Deprecation"), "true")
        self.assertEqual(
            response.headers.get("Link"),
            f"</api/projects/{self.project_id}/approve>; rel=\"successor-version\"",
        )
        self.assertIsNone(response.headers.get("Sunset"))
        update_mock.assert_not_called()
        approve_kwargs = approve_mock.call_args.kwargs
        self.assertEqual(approve_kwargs["payload"].freshness_token, "fr-successor")
        self.assertEqual(approve_kwargs["legacy_options"].priority, "urgent")

    def test_legacy_put_error_response_keeps_successor_link_and_no_sunset(self) -> None:
        self._override_user("dealer")

        with patch.object(
            project_routes,
            "get_project",
            return_value=self._project_row(created_by=uuid4()),
        ):
            response = self.client.put(
                f"/api/projects/{self.project_id}",
                json={"is_teklif": False, "project_name": "Ignored legacy metadata"},
            )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.headers.get("Deprecation"), "true")
        self.assertEqual(
            response.headers.get("Link"),
            f"</api/projects/{self.project_id}/approve>; rel=\"successor-version\"",
        )
        self.assertIsNone(response.headers.get("Sunset"))
        self.assertEqual(response.json()["error_code"], "ROLE_ACCESS_DENIED")

    def test_legacy_put_conflict_response_keeps_successor_link_and_no_sunset(self) -> None:
        self._override_user("dealer")
        project = self._project_row()
        project.customer_id = uuid4()

        with patch.object(project_routes, "get_project", return_value=project):
            response = self.client.put(
                f"/api/projects/{self.project_id}",
                json={"is_teklif": False, "customer_id": str(uuid4())},
            )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.headers.get("Deprecation"), "true")
        self.assertEqual(
            response.headers.get("Link"),
            f"</api/projects/{self.project_id}/approve>; rel=\"successor-version\"",
        )
        self.assertIsNone(response.headers.get("Sunset"))
