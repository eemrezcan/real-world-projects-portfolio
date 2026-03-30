from __future__ import annotations

from unittest.mock import patch
from uuid import uuid4

from app.routes import project as project_routes
from tests.routes.project_contract_base import ProjectContractRouteTestCase


class ProjectAccessGuardRouteTests(ProjectContractRouteTestCase):
    def test_non_owner_dealer_cannot_update_project_system(self) -> None:
        self._override_user("dealer")

        with patch.object(
            project_routes,
            "get_project",
            return_value=self._project_row(created_by=uuid4()),
        ):
            response = self.client.put(
                f"/api/projects/{self.project_id}/systems/{uuid4()}",
                json={"quantity": 2},
            )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["detail"]["error_code"], "ROLE_ACCESS_DENIED")

    def test_non_owner_admin_cannot_add_project_product(self) -> None:
        self._override_user("admin", user_id=uuid4())

        with patch.object(
            project_routes,
            "get_project",
            return_value=self._project_row(created_by=uuid4()),
        ):
            response = self.client.post(
                f"/api/projects/{self.project_id}/products",
                json={
                    "product_id": str(uuid4()),
                    "quantity": 1,
                },
            )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["detail"]["error_code"], "ROLE_ACCESS_DENIED")


if __name__ == "__main__":
    import unittest

    unittest.main()
