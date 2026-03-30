"""Frozen contracts: faz-1.5 admin-only technical helper surfaces."""

from __future__ import annotations

from unittest.mock import patch
from uuid import uuid4

from app.routes import project as project_routes
from tests.routes.project_contract_base import ProjectContractRouteTestCase


class ProjectContractPhase15RouteTests(ProjectContractRouteTestCase):
    def test_dealer_is_blocked_from_technical_requirements_surface(self) -> None:
        self._override_user("dealer")

        response = self.client.get(f"/api/projects/{self.project_id}/requirements")

        self.assertEqual(response.status_code, 403)
        self.assertIn("technical project surface", response.json()["detail"])

    def test_dealer_is_blocked_from_requirements_item_patch_route(self) -> None:
        self._override_user("dealer")

        with patch.object(project_routes, "get_project", return_value=self._project_row()):
            response = self.client.patch(
                f"/api/projects/{self.project_id}/requirements/items",
                json={"items": []},
            )

        self.assertEqual(response.status_code, 403)
        self.assertIn("technical project surface", response.json()["detail"])

    def test_dealer_is_blocked_from_profile_allowed_lengths_helpers(self) -> None:
        self._override_user("dealer")

        with patch.object(project_routes, "get_project", return_value=self._project_row()):
            response = self.client.get(f"/api/projects/{self.project_id}/profile-allowed-lengths")

        self.assertEqual(response.status_code, 403)
        self.assertIn("technical project surface", response.json()["detail"])

    def test_dealer_is_blocked_from_bulk_optimization_helper_routes(self) -> None:
        self._override_user("dealer")

        response = self.client.get(f"/api/bulk-optimization/{uuid4()}")

        self.assertEqual(response.status_code, 403)
        self.assertIn("technical helper surface", response.json()["detail"])

    def test_dealer_is_blocked_from_me_calculation_helper_routes(self) -> None:
        self._override_user("dealer")

        response = self.client.get("/api/me/calculation-helpers")

        self.assertEqual(response.status_code, 403)
        self.assertIn("technical helper surface", response.json()["detail"])
