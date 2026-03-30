from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

import main  # noqa: F401

from app.routes import system_variant as system_variant_routes
from app.schemas.system import (
    SameSourceGroupReadModel,
    SubChildLineageReadModel,
    SubChildNodeReadModel,
)


class SystemVariantSubChildrenRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = FastAPI()
        self.app.include_router(system_variant_routes.router)
        self.client = TestClient(self.app)
        self.project_id = uuid4()
        self.root_id = uuid4()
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

    def test_get_sub_children_returns_legacy_wrapper_payload(self) -> None:
        self._override_user("dealer")
        response_model = SubChildLineageReadModel(
            project_id=self.project_id,
            root_lineage_node_id=self.root_id,
            cart_revision=3,
            effective_cart_selection_target_lineage_node_id=self.child_id,
            ancestor_context_lineage_node_ids=[self.root_id],
            same_source_groups=[
                SameSourceGroupReadModel(
                    same_source_group_id=f"grp:local:{self.root_id}",
                    source_kind="local",
                    group_label="Local",
                    is_group_mutable=True,
                    nodes=[
                        SubChildNodeReadModel(
                            lineage_node_id=self.child_id,
                            legacy_system_variant_id=uuid4(),
                            parent_lineage_node_id=self.root_id,
                            display_name="Branch A",
                            reason_variant_code="capacity_split",
                            source_kind="local",
                            resolution_state="active",
                            is_leaf=True,
                            is_mutable=True,
                            is_selectable=True,
                            same_source_group_id=f"grp:local:{self.root_id}",
                            descendant_count=0,
                        )
                    ],
                )
            ],
            mutability_policy_version="phase01.01",
        )

        with patch.object(
            system_variant_routes.LegacySubchildAdapterService,
            "read_legacy_subchild_tree",
            return_value=response_model,
        ) as service_mock:
            response = self.client.get(
                f"/api/system-variants/{self.root_id}/sub-children",
                params={"project_id": str(self.project_id)},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(
            payload["effective_cart_selection_target_lineage_node_id"],
            str(self.child_id),
        )
        self.assertEqual(payload["same_source_groups"][0]["nodes"][0]["display_name"], "Branch A")
        self.assertEqual(response.headers["Deprecation"], "true")
        self.assertEqual(response.headers["Sunset"], "migration-window")
        self.assertEqual(
            response.headers["Link"],
            '</catalog/systems>; rel="successor-version"',
        )
        service_mock.assert_called_once()

    def test_create_sub_child_returns_retired_migration_error(self) -> None:
        self._override_user("dealer")
        response = self.client.post(
            f"/api/system-variants/{self.root_id}/sub-children",
            headers={"Idempotency-Key": "idem-00000001"},
            json={
                "display_name": "Branch A",
                "reason_variant_code": "capacity_split",
                "template_lineage_node_id": None,
                "expected_parent_revision": 0,
                "client_mutation_id": "client-00000001",
            },
        )

        self.assertEqual(response.status_code, 410)
        payload = response.json()
        self.assertEqual(payload["detail"]["error_code"], "LEGACY_SUB_CHILD_CREATE_RETIRED")
        self.assertEqual(
            payload["detail"]["details"]["successor_endpoint"],
            "/api/canonical/lineage/nodes",
        )

    def test_selection_returns_retired_flow_error(self) -> None:
        self._override_user("dealer")
        response = self.client.post(
            f"/api/system-variants/{self.root_id}/selection",
            params={"project_id": str(self.project_id)},
            json={
                "focused_lineage_node_id": str(self.root_id),
                "selected_descendant_lineage_node_ids": [str(self.root_id)],
                "selection_scope": "all_descendants",
                "expected_root_revision": 0,
                "client_mutation_id": "select-00000001",
            },
        )

        self.assertEqual(response.status_code, 410)
        self.assertEqual(response.json()["detail"]["error_code"], "LEGACY_SELECTION_FLOW_RETIRED")


if __name__ == "__main__":
    unittest.main()
