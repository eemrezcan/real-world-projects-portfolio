from __future__ import annotations

import copy
import unittest
from types import SimpleNamespace
from uuid import UUID, uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.crud import system_variant as system_variant_crud
from app.models.app_user import AppUser
from app.models.project import Project, ProjectComputedSystem
from app.models.system import System, SystemLineageNode
from app.routes import project as project_routes
from app.routes import system_variant as system_variant_routes
from app.schemas.project_computed_system import ComputedSystemSubmitRequest
from app.schemas.system import SellableSurfaceReadModel
from app.services.project_computed_system import (
    PROJECT_COMPUTED_CHECKSUM_RECIPE_VERSION,
    build_project_computed_checksum_payload,
    hash_project_computed_checksum_payload,
)
from tests.sqlite_contract_harness import SQLiteContractHarness


class SQLiteContractIntegrationTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.harness = SQLiteContractHarness()
        self.app = FastAPI()
        self.app.include_router(system_variant_routes.public_router)
        self.app.include_router(project_routes.router)
        self.client = TestClient(self.app)

        self.user_id = uuid4()
        self.system_id = uuid4()
        self.project_id = uuid4()
        self.user = SimpleNamespace(id=self.user_id, role="dealer")

        with self.harness.session_scope() as db:
            db.add(AppUser(id=self.user_id, role="dealer", status="active", is_deleted=False))
            db.add(System(id=self.system_id, name="SQLite Contract System"))
            db.add(
                Project(
                    id=self.project_id,
                    project_kodu="SQLITE-001",
                    project_name="SQLite Contract Project",
                    created_by=self.user_id,
                )
            )
            db.commit()

        self.app.dependency_overrides[system_variant_routes.get_db] = self.harness.get_db_override
        self.app.dependency_overrides[project_routes.get_db] = self.harness.get_db_override
        self.app.dependency_overrides[system_variant_routes.get_current_user] = lambda: self.user
        self.app.dependency_overrides[project_routes.get_current_user] = lambda: self.user

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        self.client.close()
        self.harness.dispose()

    def _base_inheritance(self) -> dict[str, object]:
        return {
            "profile_items": "none",
            "glass_items": "none",
            "other_material_items": "none",
            "remote_items": "none",
            "calc_rules": "none",
            "calc_variables": "none",
            "derived_variables": "none",
            "selected_ids": {},
        }

    def _base_local_definitions(self) -> dict[str, list[dict[str, object]]]:
        return {
            "profile_items": [],
            "glass_items": [],
            "other_material_items": [],
            "remote_items": [],
            "calc_rules": [],
            "calc_variables": [],
            "derived_variables": [],
        }

    def _create_root_subchild(self, *, name: str = "Root Branch") -> dict[str, object]:
        response = self.client.post(
            f"/api/systems/{self.system_id}/subchildren",
            json={
                "name": name,
                "is_sellable": False,
                "inheritance": self._base_inheritance(),
                "local_definitions": self._base_local_definitions(),
            },
        )
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def _create_sellable_leaf(self) -> tuple[dict[str, object], dict[str, object]]:
        root_body = self._create_root_subchild()
        response = self.client.post(
            f"/api/subchildren/{root_body['subchild_id']}/subchildren",
            json={
                "name": "Leaf Surface",
                "is_sellable": True,
                "inheritance": self._base_inheritance(),
                "local_definitions": {
                    "profile_items": [],
                    "glass_items": [],
                    "other_material_items": [{"label": "Motor", "type": "hardware"}],
                    "remote_items": [],
                    "calc_rules": [{"label": "Area Rule", "expression": "gross_area * 1"}],
                    "calc_variables": [{"label": "gross_area", "type": "number"}],
                    "derived_variables": [],
                },
            },
        )
        self.assertEqual(response.status_code, 201, response.text)
        return root_body, response.json()

    def _get_sellable_surface(self, *, subchild_id: str) -> SellableSurfaceReadModel:
        response = self.client.get(f"/api/subchildren/{subchild_id}/sellable-surface")
        self.assertEqual(response.status_code, 200, response.text)
        return SellableSurfaceReadModel.parse_obj(response.json())

    def _build_valid_submit_payload(
        self,
        *,
        subchild_id: str,
        sellable_surface: SellableSurfaceReadModel,
    ) -> dict[str, object]:
        source_item_id = sellable_surface.sellable_surface["items"][0]["definition_id"]
        payload = {
            "subchild_id": subchild_id,
            "inputs": {"gross_area": 10},
            "computed_payload": {
                "line_items": [
                    {
                        "source_item_id": source_item_id,
                        "quantity": 1,
                        "unit": "ADET",
                        "total_price": 100,
                        "inputs": {"gross_area": 10},
                    }
                ],
                "measurements": {"gross_area": 10},
                "quantities": {"panel_count": 1},
                "totals": {"grand_total": 100},
            },
            "client_context": {
                "formula_engine": "frontend",
                "formula_engine_version": "1.0.0",
                "client_calculation_checksum": "sha256:placeholder",
            },
        }
        parsed_payload = ComputedSystemSubmitRequest.parse_obj(payload)
        checksum_payload = build_project_computed_checksum_payload(
            payload=parsed_payload,
            current_surface=sellable_surface,
        )
        payload["client_context"]["client_calculation_checksum"] = hash_project_computed_checksum_payload(
            checksum_payload
        )
        return payload

    def test_subchild_public_flow_round_trips_against_sqlite_harness(self) -> None:
        root_body, leaf_body = self._create_sellable_leaf()

        detail_response = self.client.get(f"/api/subchildren/{leaf_body['subchild_id']}")
        self.assertEqual(detail_response.status_code, 200, detail_response.text)
        detail_body = detail_response.json()
        sellable_surface = self._get_sellable_surface(subchild_id=str(leaf_body["subchild_id"]))

        self.assertEqual(detail_body["mother_subchild_id"], root_body["subchild_id"])
        self.assertEqual(
            detail_body["effective_surface"]["other_material_item_ids"],
            [sellable_surface.sellable_surface["items"][0]["definition_id"]],
        )
        self.assertEqual(
            sellable_surface.sellable_surface["formulas"][0]["expression"],
            "gross_area * 1",
        )
        self.assertEqual(
            sellable_surface.composition["local_source"]["subchild_id"],
            leaf_body["subchild_id"],
        )

        with self.harness.session_scope() as db:
            leaf_node = (
                db.query(SystemLineageNode)
                .filter(SystemLineageNode.id == UUID(str(leaf_body["subchild_id"])))
                .first()
            )
            self.assertIsNotNone(leaf_node)
            self.assertEqual(leaf_node.parent_id, UUID(str(root_body["subchild_id"])))
            self.assertEqual(
                leaf_node.provenance_path,
                [UUID(str(root_body["subchild_id"])), UUID(str(leaf_body["subchild_id"]))],
            )
            contract = system_variant_crud.read_subchild_contract(leaf_node.legacy_system_variant)
            self.assertTrue(contract["is_sellable"])
            self.assertEqual(
                contract["local_definitions"]["calc_rules"][0]["expression"],
                "gross_area * 1",
            )

    def test_subchild_patch_sellable_guard_preserves_persisted_state_in_sqlite_harness(self) -> None:
        root_body = self._create_root_subchild()

        child_response = self.client.post(
            f"/api/subchildren/{root_body['subchild_id']}/subchildren",
            json={
                "name": "Mid Branch",
                "is_sellable": False,
                "inheritance": self._base_inheritance(),
                "local_definitions": self._base_local_definitions(),
            },
        )
        self.assertEqual(child_response.status_code, 201, child_response.text)

        patch_response = self.client.patch(
            f"/api/subchildren/{root_body['subchild_id']}",
            json={"is_sellable": True, "expected_depth": 0},
        )
        self.assertEqual(patch_response.status_code, 409, patch_response.text)
        self.assertEqual(patch_response.json()["error"]["code"], "SELLABLE_ONLY_TERMINAL")

        detail_response = self.client.get(f"/api/subchildren/{root_body['subchild_id']}")
        self.assertEqual(detail_response.status_code, 200, detail_response.text)
        self.assertFalse(detail_response.json()["is_sellable"])

        with self.harness.session_scope() as db:
            root_node = (
                db.query(SystemLineageNode)
                .filter(SystemLineageNode.id == UUID(str(root_body["subchild_id"])))
                .first()
            )
            self.assertIsNotNone(root_node)
            contract = system_variant_crud.read_subchild_contract(root_node.legacy_system_variant)
            self.assertFalse(contract["is_sellable"])

    def test_project_computed_system_submit_and_get_round_trip_against_sqlite_harness(self) -> None:
        _, leaf_body = self._create_sellable_leaf()
        sellable_surface = self._get_sellable_surface(subchild_id=str(leaf_body["subchild_id"]))
        payload = self._build_valid_submit_payload(
            subchild_id=str(leaf_body["subchild_id"]),
            sellable_surface=sellable_surface,
        )

        submit_response = self.client.post(
            f"/api/carts/{self.project_id}/computed-systems",
            json=payload,
        )
        self.assertEqual(submit_response.status_code, 201, submit_response.text)
        submit_body = submit_response.json()

        get_response = self.client.get(
            f"/api/carts/{self.project_id}/computed-systems/{submit_body['computed_system_id']}"
        )
        self.assertEqual(get_response.status_code, 200, get_response.text)
        get_body = get_response.json()

        self.assertEqual(get_body["subchild_id"], str(leaf_body["subchild_id"]))
        self.assertEqual(get_body["inputs"], {"gross_area": 10})
        self.assertEqual(get_body["computed_payload"]["totals"]["grand_total"], 100)

        with self.harness.session_scope() as db:
            persisted_row = (
                db.query(ProjectComputedSystem)
                .filter(ProjectComputedSystem.id == UUID(submit_body["computed_system_id"]))
                .first()
            )
            self.assertIsNotNone(persisted_row)
            self.assertEqual(persisted_row.terminal_subchild_id, UUID(str(leaf_body["subchild_id"])))
            self.assertEqual(
                persisted_row.client_context["checksum_recipe_version"],
                PROJECT_COMPUTED_CHECKSUM_RECIPE_VERSION,
            )
            self.assertEqual(
                persisted_row.computed_payload["line_items"][0]["source_item_id"],
                payload["computed_payload"]["line_items"][0]["source_item_id"],
            )

    def test_project_computed_system_rejects_invalid_reference_and_stale_checksum_in_sqlite_harness(self) -> None:
        _, leaf_body = self._create_sellable_leaf()
        sellable_surface = self._get_sellable_surface(subchild_id=str(leaf_body["subchild_id"]))
        payload = self._build_valid_submit_payload(
            subchild_id=str(leaf_body["subchild_id"]),
            sellable_surface=sellable_surface,
        )

        invalid_payload = copy.deepcopy(payload)
        invalid_payload["computed_payload"]["line_items"][0]["source_item_id"] = str(uuid4())
        invalid_response = self.client.post(
            f"/api/carts/{self.project_id}/computed-systems",
            json=invalid_payload,
        )
        self.assertEqual(invalid_response.status_code, 422, invalid_response.text)
        self.assertEqual(invalid_response.json()["error"]["code"], "INVALID_REFERENCE_ID")

        stale_payload = copy.deepcopy(payload)
        stale_payload["client_context"]["client_calculation_checksum"] = "sha256:stale"
        stale_response = self.client.post(
            f"/api/carts/{self.project_id}/computed-systems",
            json=stale_payload,
        )
        self.assertEqual(stale_response.status_code, 409, stale_response.text)
        self.assertEqual(stale_response.json()["error"]["code"], "STALE_SELLABLE_SURFACE")

        with self.harness.session_scope() as db:
            persisted_count = db.query(ProjectComputedSystem).count()
            self.assertEqual(persisted_count, 0)


if __name__ == "__main__":
    unittest.main()
