from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

import main  # noqa: F401

from app.routes import catalog as catalog_routes
from app.schemas.system import (
    CatalogParentRef,
    CatalogSubchildNode,
    CatalogSubchildrenResponse,
    CatalogSystemNode,
    CatalogSystemsResponse,
    SubchildSummaryReadModel,
)
from app.services.catalog_browse import CatalogBrowseContractError


class CatalogBrowseRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = FastAPI()
        self.app.include_router(catalog_routes.public_router)
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        self.client.close()

    def _override_user(self, role: str = "dealer") -> None:
        self.app.dependency_overrides[catalog_routes.get_current_user] = lambda: SimpleNamespace(
            id=uuid4(),
            role=role,
        )
        self.app.dependency_overrides[catalog_routes.get_db] = lambda: None

    def test_list_systems_returns_contract_shape(self) -> None:
        self._override_user()
        system_id = uuid4()
        response_model = CatalogSystemsResponse(
            systems=[
                CatalogSystemNode(
                    system_id=system_id,
                    name="Pergola",
                    has_children=True,
                )
            ],
            next_cursor="2",
        )

        with patch.object(
            catalog_routes.CatalogBrowseService,
            "list_systems",
            return_value=response_model,
        ) as service_mock:
            response = self.client.get("/catalog/systems")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(sorted(body.keys()), ["next_cursor", "systems"])
        self.assertEqual(sorted(body["systems"][0].keys()), ["has_children", "name", "system_id"])
        self.assertEqual(body["systems"][0]["system_id"], str(system_id))
        service_mock.assert_called_once()

    def test_list_system_subchildren_uses_contract_path(self) -> None:
        self._override_user()
        system_id = uuid4()
        subchild_id = uuid4()
        response_model = CatalogSubchildrenResponse(
            parent=CatalogParentRef(parent_type="system", parent_id=system_id),
            subchildren=[
                CatalogSubchildNode(
                    subchild_id=subchild_id,
                    name="Wind Sensor",
                    is_terminal=False,
                    has_children=True,
                )
            ],
        )

        with patch.object(
            catalog_routes.CatalogBrowseService,
            "list_system_subchildren",
            return_value=response_model,
        ):
            response = self.client.get(f"/catalog/systems/{system_id}/subchildren")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["parent"]["parent_type"], "system")
        self.assertEqual(sorted(body["subchildren"][0].keys()), ["has_children", "is_terminal", "name", "subchild_id"])
        self.assertNotIn("lineage_node_id", body["subchildren"][0])
        self.assertEqual(response.headers["Deprecation"], "true")
        self.assertEqual(response.headers["Sunset"], "migration-window")
        self.assertEqual(
            response.headers["Link"],
            f"</api/systems/{system_id}/subchildren>; rel=\"successor-version\"",
        )

    def test_public_list_system_subchildren_returns_summary_shape(self) -> None:
        self._override_user()
        system_id = uuid4()
        subchild_id = uuid4()

        with patch.object(
            catalog_routes.CatalogBrowseService,
            "list_system_subchildren_summary",
            return_value=[
                SubchildSummaryReadModel(
                    subchild_id=subchild_id,
                    name="Wind Sensor",
                    mother_subchild_id=None,
                    depth=0,
                    is_terminal=False,
                    is_sellable=False,
                    child_count=2,
                    depth_warning=False,
                    depth_blocked=False,
                )
            ],
        ) as service_mock:
            response = self.client.get(f"/api/systems/{system_id}/subchildren")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body[0]["subchild_id"], str(subchild_id))
        self.assertEqual(body[0]["child_count"], 2)
        self.assertIn("depth_warning", body[0])
        self.assertIn("depth_blocked", body[0])
        service_mock.assert_called_once()

    def test_public_list_system_subchildren_returns_404_for_unknown_system(self) -> None:
        self._override_user()
        system_id = uuid4()

        with patch.object(
            catalog_routes.CatalogBrowseService,
            "list_system_subchildren_summary",
            side_effect=CatalogBrowseContractError(
                status_code=404,
                code="SYSTEM_NOT_FOUND",
                message="System not found.",
                details={"system_id": str(system_id)},
            ),
        ):
            response = self.client.get(f"/api/systems/{system_id}/subchildren")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "SYSTEM_NOT_FOUND")
        self.assertNotIn("detail", response.json())

    def test_list_subchild_children_uses_recursive_contract_path(self) -> None:
        self._override_user()
        subchild_id = uuid4()
        child_id = uuid4()
        response_model = CatalogSubchildrenResponse(
            parent=CatalogParentRef(parent_type="subchild", parent_id=subchild_id),
            subchildren=[
                CatalogSubchildNode(
                    subchild_id=child_id,
                    name="Remote Pack",
                    is_terminal=True,
                    has_children=False,
                )
            ],
        )

        with patch.object(
            catalog_routes.CatalogBrowseService,
            "list_subchild_children",
            return_value=response_model,
        ):
            response = self.client.get(f"/catalog/subchildren/{subchild_id}/subchildren")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["parent"]["parent_type"], "subchild")
        self.assertEqual(body["subchildren"][0]["subchild_id"], str(child_id))
        self.assertEqual(response.headers["Deprecation"], "true")
        self.assertEqual(response.headers["Sunset"], "migration-window")
        self.assertEqual(
            response.headers["Link"],
            f"</api/subchildren/{subchild_id}/subchildren>; rel=\"successor-version\"",
        )

    def test_public_list_subchild_children_returns_summary_shape(self) -> None:
        self._override_user()
        subchild_id = uuid4()
        child_id = uuid4()

        with patch.object(
            catalog_routes.CatalogBrowseService,
            "list_subchild_children_summary",
            return_value=[
                SubchildSummaryReadModel(
                    subchild_id=child_id,
                    name="Remote Pack",
                    mother_subchild_id=subchild_id,
                    depth=1,
                    is_terminal=True,
                    is_sellable=True,
                    child_count=0,
                    depth_warning=False,
                    depth_blocked=False,
                )
            ],
        ):
            response = self.client.get(f"/api/subchildren/{subchild_id}/subchildren")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body[0]["mother_subchild_id"], str(subchild_id))
        self.assertTrue(body[0]["is_terminal"])
        self.assertTrue(body[0]["is_sellable"])

    def test_public_list_subchild_children_returns_404_for_unknown_subchild(self) -> None:
        self._override_user()
        subchild_id = uuid4()

        with patch.object(
            catalog_routes.CatalogBrowseService,
            "list_subchild_children_summary",
            side_effect=CatalogBrowseContractError(
                status_code=404,
                code="SUBCHILD_NOT_FOUND",
                message="Subchild not found.",
                details={"subchild_id": str(subchild_id)},
            ),
        ):
            response = self.client.get(f"/api/subchildren/{subchild_id}/subchildren")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "SUBCHILD_NOT_FOUND")
        self.assertNotIn("detail", response.json())


class CatalogBrowseSummaryServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = FastAPI()
        self.app.include_router(catalog_routes.public_router)
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        self.client.close()

    def _override_user(self, role: str = "dealer") -> None:
        self.app.dependency_overrides[catalog_routes.get_current_user] = lambda: SimpleNamespace(
            id=uuid4(),
            role=role,
        )
        self.app.dependency_overrides[catalog_routes.get_db] = lambda: None

    def test_to_subchild_summary_sets_warning_and_block_flags(self) -> None:
        service = catalog_routes.CatalogBrowseService(db=None)
        subchild_id = uuid4()
        mother_subchild_id = uuid4()

        model = service._to_subchild_summary(
            {
                "subchild_id": subchild_id,
                "name": "Deep Leaf",
                "mother_subchild_id": mother_subchild_id,
                "depth": 9,
                "child_count": 0,
                "is_sellable": True,
                "is_terminal": True,
            }
        )

        self.assertEqual(model.subchild_id, subchild_id)
        self.assertEqual(model.mother_subchild_id, mother_subchild_id)
        self.assertTrue(model.depth_warning)
        self.assertTrue(model.depth_blocked)
        self.assertTrue(model.is_terminal)
        self.assertEqual(model.child_count, 0)

    def test_to_subchild_summary_preserves_non_terminal_child_count(self) -> None:
        service = catalog_routes.CatalogBrowseService(db=None)

        model = service._to_subchild_summary(
            {
                "subchild_id": uuid4(),
                "name": "Branch",
                "mother_subchild_id": None,
                "depth": 7,
                "child_count": 3,
                "is_sellable": False,
                "is_terminal": False,
            }
        )

        self.assertTrue(model.depth_warning)
        self.assertFalse(model.depth_blocked)
        self.assertFalse(model.is_terminal)
        self.assertEqual(model.child_count, 3)

    def test_recursive_subchild_list_marks_only_terminal_nodes_as_sellable(self) -> None:
        self._override_user()
        subchild_id = uuid4()
        branch_id = uuid4()
        leaf_id = uuid4()
        response_model = CatalogSubchildrenResponse(
            parent=CatalogParentRef(parent_type="subchild", parent_id=subchild_id),
            subchildren=[
                CatalogSubchildNode(
                    subchild_id=branch_id,
                    name="Branch",
                    is_terminal=False,
                    has_children=True,
                ),
                CatalogSubchildNode(
                    subchild_id=leaf_id,
                    name="Leaf",
                    is_terminal=True,
                    has_children=False,
                ),
            ],
        )

        with patch.object(
            catalog_routes.CatalogBrowseService,
            "list_subchild_children",
            return_value=response_model,
        ):
            response = self.client.get(f"/catalog/subchildren/{subchild_id}/subchildren")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertFalse(body["subchildren"][0]["is_terminal"])
        self.assertTrue(body["subchildren"][0]["has_children"])
        self.assertTrue(body["subchildren"][1]["is_terminal"])
        self.assertFalse(body["subchildren"][1]["has_children"])

    def test_catalog_browse_route_preserves_contract_error_shape(self) -> None:
        self._override_user()
        system_id = uuid4()

        with patch.object(
            catalog_routes.CatalogBrowseService,
            "list_system_subchildren",
            side_effect=CatalogBrowseContractError(
                status_code=404,
                code="SYSTEM_NOT_FOUND",
                message="System not found.",
                details={"system_id": str(system_id)},
            ),
        ):
            response = self.client.get(f"/catalog/systems/{system_id}/subchildren")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "SYSTEM_NOT_FOUND")
        self.assertNotIn("detail", response.json())

    def test_catalog_browse_paths_do_not_expose_legacy_variant_contract(self) -> None:
        self._override_user()
        system_id = uuid4()
        subchild_id = uuid4()
        response_model = CatalogSubchildrenResponse(
            parent=CatalogParentRef(parent_type="system", parent_id=system_id),
            subchildren=[
                CatalogSubchildNode(
                    subchild_id=subchild_id,
                    name="Clean Contract Node",
                    is_terminal=True,
                    has_children=False,
                )
            ],
        )

        with patch.object(
            catalog_routes.CatalogBrowseService,
            "list_system_subchildren",
            return_value=response_model,
        ):
            response = self.client.get(f"/catalog/systems/{system_id}/subchildren")

        payload = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("legacy_system_variant_id", payload["subchildren"][0])
        self.assertNotIn("lineage_node_id", payload["subchildren"][0])
        self.assertNotIn("same_source_group_id", payload["subchildren"][0])


if __name__ == "__main__":
    unittest.main()
