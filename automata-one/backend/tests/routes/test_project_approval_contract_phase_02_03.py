from __future__ import annotations

from unittest.mock import patch
from uuid import uuid4

from app.routes import project as project_routes
from tests.routes.project_contract_base import ProjectContractRouteTestCase


class ProjectApprovalContractPhase0203RouteTests(ProjectContractRouteTestCase):
    def test_legacy_put_conflict_counts_as_legacy_traffic(self) -> None:
        self._override_user("dealer")
        project = self._project_row()
        project.customer_id = uuid4()

        with patch.object(project_routes, "get_project", return_value=project):
            response = self.client.put(
                f"/api/projects/{self.project_id}",
                json={"is_teklif": False, "customer_id": str(uuid4())},
            )

        self.assertEqual(response.status_code, 409)
        metrics = project_routes.project_approval_service.get_approval_metrics_snapshot()
        self.assertEqual(metrics["legacy_put:conflict_customer_change"], 1)
        audits = project_routes.project_approval_service.get_approval_audit_events(project_id=self.project_id)
        self.assertEqual(audits[-1]["outcome"], "conflict_customer_change")
