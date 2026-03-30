from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.routes import project as project_routes
from app.schemas.project_approval import (
    ApprovalContextResponse,
    ApprovalRoleViewOut,
    ApproveProjectResponse,
)
from tests.routes.project_contract_base import ProjectContractRouteTestCase


def _legacy_context(project_id):
    return ApprovalContextResponse(
        project_id=project_id,
        cart_revision=8,
        freshness_state="fresh",
        freshness_token="fr-legacy",
        blocking_reason_codes=[],
        blocking_rows_count=0,
        checked_at=datetime.now(timezone.utc),
    )


class ProjectApprovalContractPhase0103RouteTests(ProjectContractRouteTestCase):
    def test_legacy_put_delegates_to_approve_pipeline_with_freshness_token(self) -> None:
        self._override_user("dealer")
        response_payload = ApproveProjectResponse(
            project_id=self.project_id,
            order_id="ORD-2026-000301",
            idempotent_reuse=False,
            approved_at=datetime.now(timezone.utc),
            role_view=ApprovalRoleViewOut(type="dealer", message="Sepet onaylandı, sipariş oluşturuldu."),
        )

        with patch.object(project_routes, "get_project", return_value=self._project_row()), patch.object(
            project_routes.project_approval_service,
            "get_project_approval_context",
            return_value=_legacy_context(self.project_id),
        ), patch.object(
            project_routes.project_approval_service,
            "approve_project",
            return_value=response_payload,
        ) as approve_mock, patch.object(project_routes, "update_project_all") as update_mock:
            response = self.client.put(
                f"/api/projects/{self.project_id}",
                json={"is_teklif": False, "priority": "urgent"},
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.headers.get("Deprecation"), "true")
        approve_kwargs = approve_mock.call_args.kwargs
        self.assertEqual(approve_kwargs["payload"].freshness_token, "fr-legacy")
        self.assertEqual(approve_kwargs["legacy_options"].priority, "urgent")
        update_mock.assert_not_called()

    def test_legacy_put_cannot_bypass_scope_checks(self) -> None:
        self._override_user("dealer")

        with patch.object(
            project_routes,
            "get_project",
            return_value=self._project_row(created_by=uuid4()),
        ):
            response = self.client.put(
                f"/api/projects/{self.project_id}",
                json={"is_teklif": False},
            )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.headers.get("Deprecation"), "true")
        self.assertEqual(response.json()["error_code"], "ROLE_ACCESS_DENIED")

    def test_dealer_legacy_put_omits_internal_fields_in_approval_response(self) -> None:
        self._override_user("dealer")
        response_payload = ApproveProjectResponse(
            project_id=self.project_id,
            order_id="ORD-2026-000302",
            idempotent_reuse=False,
            approved_at=datetime.now(timezone.utc),
            role_view=ApprovalRoleViewOut(type="dealer", message="Sepet onaylandı, sipariş oluşturuldu."),
            inventory_resolution="NEGATIVE_STOCK_FALLBACK",
        )

        with patch.object(project_routes, "get_project", return_value=self._project_row()), patch.object(
            project_routes.project_approval_service,
            "get_project_approval_context",
            return_value=_legacy_context(self.project_id),
        ), patch.object(
            project_routes.project_approval_service,
            "approve_project",
            return_value=response_payload,
        ):
            response = self.client.put(
                f"/api/projects/{self.project_id}",
                json={"is_teklif": False},
            )

        self.assertEqual(response.status_code, 201)
        self.assertNotIn("inventory_resolution", response.json())

    def test_admin_legacy_put_can_include_operational_fields_when_contract_allows(self) -> None:
        admin_id = uuid4()
        self._override_user("admin", user_id=admin_id)
        response_payload = ApproveProjectResponse(
            project_id=self.project_id,
            order_id="ORD-2026-000303",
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
            "get_project_approval_context",
            return_value=_legacy_context(self.project_id),
        ), patch.object(
            project_routes.project_approval_service,
            "approve_project",
            return_value=response_payload,
        ):
            response = self.client.put(
                f"/api/projects/{self.project_id}",
                json={"is_teklif": False},
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["inventory_resolution"], "NEGATIVE_STOCK_FALLBACK")

    def test_repeated_legacy_put_calls_reuse_same_terminal_result(self) -> None:
        self._override_user("dealer")
        response_payload = ApproveProjectResponse(
            project_id=self.project_id,
            order_id="ORD-2026-000304",
            idempotent_reuse=True,
            approved_at=datetime.now(timezone.utc),
            role_view=ApprovalRoleViewOut(type="dealer", message="Sepet onaylandı, sipariş oluşturuldu."),
        )

        with patch.object(project_routes, "get_project", return_value=self._project_row()), patch.object(
            project_routes.project_approval_service,
            "get_project_approval_context",
            return_value=_legacy_context(self.project_id),
        ), patch.object(
            project_routes.project_approval_service,
            "approve_project",
            return_value=response_payload,
        ):
            first = self.client.put(
                f"/api/projects/{self.project_id}",
                json={"is_teklif": False},
            )
            second = self.client.put(
                f"/api/projects/{self.project_id}",
                json={"is_teklif": False},
            )

        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 201)
        self.assertEqual(first.json()["order_id"], second.json()["order_id"])
        self.assertTrue(first.json()["idempotent_reuse"])
