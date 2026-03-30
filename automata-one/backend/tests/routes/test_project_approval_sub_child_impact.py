from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import patch
from uuid import uuid4

from app.routes import project as project_routes
from app.schemas.project_approval import (
    ApprovalContextResponse,
    SubChildPublishImpactReadModel,
)
from tests.routes.project_contract_base import ProjectContractRouteTestCase


def _context(project_id):
    return ApprovalContextResponse(
        project_id=project_id,
        cart_revision=15,
        freshness_state="fresh",
        freshness_token="fr-impact",
        blocking_reason_codes=[],
        blocking_rows_count=0,
        checked_at=datetime.now(timezone.utc),
        sub_child_publish_impact=SubChildPublishImpactReadModel(
            impact_hash="sha256:impact",
            requires_confirmation=True,
            impacted_count=3,
            top_reason_codes=[
                "DESCENDANT_WILL_BE_REMOVED",
                "REQUIRED_ANCESTOR_INACTIVE",
            ],
        ),
    )


class ProjectApprovalSubChildImpactRouteTests(ProjectContractRouteTestCase):
    def test_approval_context_adds_publish_impact_block(self) -> None:
        self._override_user("dealer")

        with patch.object(project_routes, "get_project", return_value=self._project_row()), patch.object(
            project_routes.project_approval_service,
            "get_project_approval_context",
            return_value=_context(self.project_id),
        ):
            response = self.client.get(f"/api/projects/{self.project_id}/approval-context")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["freshness_state"], "fresh")
        self.assertEqual(payload["sub_child_publish_impact"]["impact_hash"], "sha256:impact")
        self.assertEqual(payload["sub_child_publish_impact"]["impacted_count"], 3)
        self.assertEqual(
            payload["sub_child_publish_impact"]["top_reason_codes"],
            ["DESCENDANT_WILL_BE_REMOVED", "REQUIRED_ANCESTOR_INACTIVE"],
        )

    def test_approve_requires_impact_confirmation_when_service_demands_it(self) -> None:
        self._override_user("dealer")

        with patch.object(project_routes, "get_project", return_value=self._project_row()), patch.object(
            project_routes.project_approval_service,
            "approve_project",
            side_effect=project_routes.project_approval_service.ProjectApprovalContractError(
                status_code=409,
                code="IMPACT_CONFIRMATION_REQUIRED",
                message="Approval requires explicit confirmation of sub-child publish impact.",
                retryable=True,
                details={"project_id": str(self.project_id), "cart_revision": 15},
            ),
        ):
            response = self.client.post(
                f"/api/projects/{self.project_id}/approve",
                json={"freshness_token": "fr-impact"},
            )

        self.assertEqual(response.status_code, 409)
        payload = response.json()
        self.assertEqual(payload["error_code"], "IMPACT_CONFIRMATION_REQUIRED")
        self.assertEqual(payload["details"]["cart_revision"], 15)
