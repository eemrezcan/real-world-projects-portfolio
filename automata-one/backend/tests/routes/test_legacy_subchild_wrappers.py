from __future__ import annotations

import importlib
import unittest
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

import main  # noqa: F401

from app.routes import catalog as catalog_routes
from app.routes import project as project_routes
from app.routes import system_variant as system_variant_routes
from app.schemas import project_computed_system as project_computed_system_schemas
from app.schemas import system as system_schemas


APPROVED_PUBLIC_ENDPOINTS = {
    "GET /catalog/systems",
    "GET /catalog/systems/{system_id}/subchildren",
    "GET /catalog/subchildren/{subchild_id}/subchildren",
    "GET /catalog/subchildren/{subchild_id}/terminal-candidate",
    "POST /projects/{project_id}/computed-systems",
    "GET /projects/{project_id}/computed-systems/{computed_system_id}",
}
MANDATORY_CONTRACT_BLOCKS = {
    "API signature",
    "Request model",
    "Read model",
    "Write model",
    "Error model",
    "Source-of-truth policy",
    "Reuse matrix",
    "Validation checklist",
}


def raise_contract_trace_mismatch(missing: str) -> None:
    raise AssertionError(f"Missing approved contract trace: {missing}")


class LegacySubchildWrapperRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = FastAPI()
        self.app.include_router(system_variant_routes.router)
        self.client = TestClient(self.app)
        self.project_id = uuid4()
        self.lineage_node_id = uuid4()

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        self.client.close()

    def _override_user(self, role: str = "dealer") -> None:
        self.app.dependency_overrides[system_variant_routes.get_current_user] = lambda: SimpleNamespace(
            id=uuid4(),
            role=role,
        )
        self.app.dependency_overrides[system_variant_routes.get_db] = lambda: None

    def test_legacy_create_payload_with_template_source_kind_is_rejected(self) -> None:
        self._override_user()

        response = self.client.post(
            f"/api/system-variants/{self.lineage_node_id}/sub-children",
            json={
                "source_kind": "template",
                "system_variant_id": 17,
            },
        )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["detail"]["error_code"], "ENUM_SOURCE_KIND_UNSUPPORTED")

    def test_legacy_update_route_is_retired_in_favor_of_canonical_patch(self) -> None:
        self._override_user()

        response = self.client.patch(
            f"/api/system-variants/{self.lineage_node_id}",
            params={"project_id": str(self.project_id)},
            json={
                "display_name": "Branch B",
            },
        )

        self.assertEqual(response.status_code, 410)
        payload = response.json()
        self.assertEqual(payload["detail"]["error_code"], "LEGACY_SUB_CHILD_UPDATE_RETIRED")
        self.assertEqual(
            payload["detail"]["details"]["successor_endpoint"],
            f"/api/canonical/lineage/nodes/{self.lineage_node_id}",
        )


class ContractTraceAlignmentTests(unittest.TestCase):
    def test_contract_trace_matrix_matches_approved_endpoints(self) -> None:
        route_trace = [
            *catalog_routes.PHASE00_APPROVED_CATALOG_ROUTE_TRACE,
            *project_routes.PHASE00_APPROVED_PROJECT_ROUTE_TRACE,
        ]
        traced_endpoints = [entry["contract_endpoint"] for entry in route_trace]

        self.assertCountEqual(traced_endpoints, APPROVED_PUBLIC_ENDPOINTS)
        self.assertEqual(len(traced_endpoints), len(set(traced_endpoints)))

        for entry in route_trace:
            module = importlib.import_module(entry["module"])
            symbol = entry["symbol"]
            if not hasattr(module, symbol):
                raise_contract_trace_mismatch(f"{entry['module']}:{symbol}")

    def test_trace_matrix_covers_mandatory_contract_blocks(self) -> None:
        block_trace = [
            *catalog_routes.PHASE00_APPROVED_CATALOG_ROUTE_TRACE,
            *project_routes.PHASE00_APPROVED_PROJECT_ROUTE_TRACE,
            *system_schemas.PHASE00_SYSTEM_CONTRACT_BLOCK_TRACE,
            *project_computed_system_schemas.PHASE00_PROJECT_COMPUTED_SYSTEM_BLOCK_TRACE,
        ]
        traced_blocks = {entry["block"] for entry in block_trace}
        self.assertTrue(MANDATORY_CONTRACT_BLOCKS.issubset(traced_blocks))

    def test_legacy_transition_surfaces_are_traced_separately(self) -> None:
        legacy_trace = [
            *project_routes.PHASE00_LEGACY_PROJECT_TRANSITION_ROUTE_TRACE,
            *system_variant_routes.PHASE00_LEGACY_SYSTEM_VARIANT_ROUTE_TRACE,
        ]
        legacy_endpoints = {entry["legacy_endpoint"] for entry in legacy_trace}

        self.assertTrue(legacy_endpoints)
        self.assertTrue(APPROVED_PUBLIC_ENDPOINTS.isdisjoint(legacy_endpoints))

        for entry in legacy_trace:
            module = importlib.import_module(entry["module"])
            symbol = entry["symbol"]
            if not hasattr(module, symbol):
                raise_contract_trace_mismatch(f"{entry['module']}:{symbol}")


if __name__ == "__main__":
    unittest.main()
