from __future__ import annotations

import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

import main  # noqa: F401

from app.routes import system_variant as system_variant_routes
from app.schemas.system import (
    CanonicalNodeWriteResultModel,
    ImpactedNodeReadModel,
    SubChildImpactPreviewReadModel,
)


class SystemVariantImpactRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = FastAPI()
        self.app.include_router(system_variant_routes.router)
        self.client = TestClient(self.app)
        self.project_id = uuid4()
        self.lineage_node_id = uuid4()
        self.child_id = uuid4()

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        self.client.close()

    def _override_user(self, role: str = "dealer") -> None:
        self.app.dependency_overrides[system_variant_routes.get_current_user] = lambda: SimpleNamespace(
            id=uuid4(),
            role=role,
        )
        self.app.dependency_overrides[system_variant_routes.get_db] = lambda: None

    def test_preview_sub_child_impact_returns_confirmation_payload(self) -> None:
        self._override_user("dealer")
        response_model = SubChildImpactPreviewReadModel(
            action="delete_sub_child",
            target_lineage_node_id=self.lineage_node_id,
            impact_hash="sha256:test",
            requires_confirmation=True,
            confirmation_token="ict_token",
            confirmation_expires_at=datetime.now(timezone.utc),
            impacted_nodes=[
                ImpactedNodeReadModel(
                    lineage_node_id=self.child_id,
                    display_name="Branch A",
                    impact_reason_code="DESCENDANT_WILL_BE_REMOVED",
                    impact_scope="descendant",
                )
            ],
            blocking_errors=[],
        )

        with patch.object(
            system_variant_routes.TemplateLineageImpactService,
            "preview_sub_child_impact",
            return_value=response_model,
        ) as service_mock:
            response = self.client.post(
                f"/api/system-variants/{self.lineage_node_id}/impact-preview",
                params={"project_id": str(self.project_id)},
                json={
                    "action": "delete_sub_child",
                    "target_lineage_node_id": str(self.lineage_node_id),
                    "include_descendants": True,
                    "expected_revision": 4,
                },
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["requires_confirmation"])
        self.assertEqual(payload["confirmation_token"], "ict_token")
        self.assertEqual(payload["impacted_nodes"][0]["impact_reason_code"], "DESCENDANT_WILL_BE_REMOVED")
        service_mock.assert_called_once()

    def test_delete_sub_child_forwards_confirmation_inputs(self) -> None:
        self._override_user("dealer")
        write_result = CanonicalNodeWriteResultModel(
            lineage_node_id=self.child_id,
            system_variant_id=uuid4(),
            lineage_revision=6,
            depth=1,
            warnings=[],
        )

        with patch.object(
            system_variant_routes.LegacySubchildAdapterService,
            "archive_legacy_subchild",
            return_value=write_result,
        ) as service_mock:
            response = self.client.delete(
                f"/api/system-variants/{self.child_id}",
                params={
                    "expected_parent_revision": 5,
                    "confirmation_token": "ict_token",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["lineage_revision"], 6)
        self.assertIn("legacy_expected_parent_revision_alias_used", response.json()["warnings"])
        self.assertEqual(service_mock.call_args.kwargs["lineage_revision"], 5)
        self.assertEqual(response.headers["Deprecation"], "true")

    def test_admin_variant_delete_uses_explicit_admin_path(self) -> None:
        self._override_user("admin")
        with patch.object(system_variant_routes, "delete_system_variant", return_value=True) as delete_mock:
            response = self.client.delete(f"/api/system-variants/admin/{self.child_id}")

        self.assertEqual(response.status_code, 204)
        delete_mock.assert_called_once()

    def test_sc06_delete_requires_lineage_revision_input(self) -> None:
        self._override_user("dealer")
        response = self.client.delete(f"/api/system-variants/{self.child_id}")
        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"]["error_code"], "MISSING_LINEAGE_REVISION")


if __name__ == "__main__":
    unittest.main()
