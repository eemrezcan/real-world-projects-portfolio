from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

import main  # noqa: F401

from app.routes import catalog as catalog_routes
from app.routes import system as system_routes
from app.services.lineage_resolution import LineageInvariantViolation
from app.services.template_lineage_impact import ImpactedDraftRow, TemplateRemovalPreview


class TemplateDeleteProtectionRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = FastAPI()
        self.app.include_router(system_routes.router)
        self.app.include_router(catalog_routes.router)
        self.client = TestClient(self.app)
        self.db = SimpleNamespace(commit=Mock(), rollback=Mock())

        admin_override = lambda: SimpleNamespace(id=uuid4(), role="admin")
        self.app.dependency_overrides[system_routes.get_current_admin] = admin_override
        self.app.dependency_overrides[catalog_routes.get_current_admin] = admin_override
        self.app.dependency_overrides[system_routes.get_db] = lambda: self.db
        self.app.dependency_overrides[catalog_routes.get_db] = lambda: self.db

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        self.client.close()

    def test_template_delete_returns_preview_before_confirm(self) -> None:
        template_id = uuid4()
        preview = TemplateRemovalPreview(
            template_kind="profile",
            template_id=template_id,
            system_variant_id=uuid4(),
            impacted_rows=(ImpactedDraftRow(project_id=uuid4(), row_id=uuid4()),),
        )

        with patch.object(
            system_routes.template_lineage_impact,
            "collect_template_removal_impacts",
            return_value=preview,
        ), patch.object(
            system_routes.template_lineage_impact,
            "serialize_template_removal_preview",
            return_value={"reason_code": "TEMPLATE_REFERENCE_REMOVED", "impacted_descendant_count": 1},
        ), patch.object(system_routes, "delete_profile_template") as delete_mock:
            response = self.client.delete(f"/api/system-templates/profiles/{template_id}")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["reason_code"], "TEMPLATE_REFERENCE_REMOVED")
        delete_mock.assert_not_called()
        self.db.commit.assert_not_called()

    def test_template_delete_confirm_applies_auto_removed_marking(self) -> None:
        template_id = uuid4()
        impacted_system_id = uuid4()
        preview = TemplateRemovalPreview(
            template_kind="profile",
            template_id=template_id,
            system_variant_id=uuid4(),
            impacted_rows=(ImpactedDraftRow(project_id=uuid4(), row_id=impacted_system_id),),
        )

        with patch.object(
            system_routes.template_lineage_impact,
            "collect_template_removal_impacts",
            return_value=preview,
        ), patch.object(system_routes, "delete_profile_template", return_value=True) as delete_mock, patch.object(
            system_routes.project_pricing_hooks,
            "mark_project_systems_auto_removed_for_reason",
            return_value=1,
        ) as stale_mock:
            response = self.client.delete(f"/api/system-templates/profiles/{template_id}?confirm=true")

        self.assertEqual(response.status_code, 204)
        delete_mock.assert_called_once_with(self.db, template_id, commit=False)
        stale_mock.assert_called_once_with(
            self.db,
            project_system_ids=[impacted_system_id],
            reason_code="TEMPLATE_REFERENCE_REMOVED",
            commit=False,
        )
        self.db.commit.assert_called_once()

    def test_catalog_delete_rejects_template_bound_master_item(self) -> None:
        profile_id = uuid4()
        with patch.object(
            catalog_routes.template_lineage_impact,
            "ensure_master_item_delete_allowed",
            side_effect=LineageInvariantViolation(
                "LINEAGE_PARENT_DELETE_FORBIDDEN",
                {"item_id": str(profile_id), "child_count": 2},
            ),
        ), patch.object(catalog_routes.crud, "delete_profile") as delete_mock:
            response = self.client.delete(f"/api/catalog/profiles/{profile_id}")

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"]["error_code"], "LINEAGE_INVARIANT_VIOLATION")
        self.assertEqual(
            response.json()["detail"]["details"]["reason_code"],
            "LINEAGE_PARENT_DELETE_FORBIDDEN",
        )
        delete_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
