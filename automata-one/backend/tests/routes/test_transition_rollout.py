from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routes import catalog as catalog_routes
from app.routes import project as project_routes
from app.routes import system_variant as system_variant_routes
from app.schemas.project_computed_system import ComputedPayload, ComputedSystemReadModel
from app.schemas.system import (
    CatalogParentRef,
    CatalogSubchildNode,
    CatalogSubchildrenResponse,
    SellableSurfaceReadModel,
    SubChildLineageReadModel,
)
from app.services import release_backfill


class TransitionRolloutGateTests(unittest.TestCase):
    def test_rollout_gate_fails_when_binding_storage_missing(self) -> None:
        session = SimpleNamespace(bind=object())
        inspector = MagicMock()
        inspector.get_table_names.return_value = ["project_computed_system"]
        inspector.get_columns.return_value = [
            {"name": "project_id"},
            {"name": "terminal_subchild_id"},
            {"name": "catalog_snapshot_id"},
            {"name": "candidate_token_hash"},
            {"name": "computed_payload"},
        ]
        inspector.get_indexes.return_value = [
            {"name": "ix_project_computed_system_project_id"},
        ]

        with patch.object(release_backfill, "inspect", return_value=inspector):
            with self.assertRaises(RuntimeError) as ctx:
                release_backfill.verify_computed_submit_binding_readiness(session)

        self.assertIn("COMPUTED_SUBMIT_BINDING_NOT_READY", str(ctx.exception))
        self.assertIn("candidate_fingerprint", str(ctx.exception))
        self.assertIn("ix_project_computed_system_terminal_subchild_id", str(ctx.exception))

    def test_rollout_gate_helper_is_hard_stop(self) -> None:
        with self.assertRaises(RuntimeError) as ctx:
            release_backfill.ensure_rollout_gate(False, "ROLL_OUT_BLOCKED", "candidate storage missing")

        self.assertEqual(str(ctx.exception), "ROLL_OUT_BLOCKED: candidate storage missing")

    def test_rollout_gate_fails_when_legacy_wrapper_traffic_is_present(self) -> None:
        with self.assertRaises(RuntimeError) as ctx:
            release_backfill.verify_legacy_wrapper_cutover_readiness(
                {
                    "legacy_subchild_read_bridge_used": 1,
                    "legacy_subchild_create_retired_used": 2,
                }
            )

        self.assertIn("LEGACY_WRAPPER_CUTOVER_NOT_READY", str(ctx.exception))
        self.assertIn("legacy_subchild_read_bridge_used", str(ctx.exception))

    def test_rollout_gate_fails_when_legacy_computed_rows_need_reference_backfill(self) -> None:
        session = MagicMock()
        legacy_row = SimpleNamespace(
            id=uuid4(),
            computed_payload={"line_items": [{"item_key": "legacy-item"}]},
        )

        with patch.object(
            release_backfill,
            "_iter_project_computed_system_rows",
            return_value=[legacy_row],
        ):
            with self.assertRaises(RuntimeError) as ctx:
                release_backfill.verify_legacy_computed_payload_reference_readiness(session)

        self.assertIn("LEGACY_COMPUTED_PAYLOAD_REFERENCE_NOT_READY", str(ctx.exception))
        self.assertIn(str(legacy_row.id), str(ctx.exception))


class TransitionRouteRolloutTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = FastAPI()
        self.app.include_router(catalog_routes.public_router)
        self.app.include_router(system_variant_routes.router)
        self.app.include_router(system_variant_routes.public_router)
        self.app.include_router(project_routes.router)
        self.client = TestClient(self.app)
        self.project_id = uuid4()
        self.system_id = uuid4()
        self.subchild_id = uuid4()
        self.user_id = uuid4()

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        self.client.close()

    def _override_user(self, role: str = "dealer") -> None:
        user = SimpleNamespace(id=self.user_id, role=role)
        self.app.dependency_overrides[catalog_routes.get_current_user] = lambda: user
        self.app.dependency_overrides[catalog_routes.get_db] = lambda: None
        self.app.dependency_overrides[system_variant_routes.get_current_user] = lambda: user
        self.app.dependency_overrides[system_variant_routes.get_db] = lambda: None
        self.app.dependency_overrides[project_routes.get_current_user] = lambda: user
        self.app.dependency_overrides[project_routes.get_db] = lambda: None

    def _valid_submit_payload(self) -> dict:
        return {
            "subchild_id": str(self.subchild_id),
            "inputs": {"genislik": 1200},
            "computed_payload": {
                "line_items": [
                    {
                        "source_item_id": str(uuid4()),
                        "quantity": 1,
                        "unit": "ADET",
                        "total_price": 100,
                        "inputs": {},
                    }
                ],
                "measurements": {"kesim_olcusu": 1192},
                "quantities": {"adet": 1},
                "totals": {"grand_total": 100},
            },
            "client_context": {
                "formula_engine": "frontend",
                "formula_engine_version": "1.0.0",
                "client_calculation_checksum": "sha256:cutover",
            },
        }

    def test_catalog_compatibility_route_points_to_subchild_successor(self) -> None:
        self._override_user()
        response_model = CatalogSubchildrenResponse(
            parent=CatalogParentRef(parent_type="system", parent_id=self.system_id),
            subchildren=[
                CatalogSubchildNode(
                    subchild_id=self.subchild_id,
                    name="Leaf",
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
            response = self.client.get(f"/catalog/systems/{self.system_id}/subchildren")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Deprecation"], "true")
        self.assertEqual(
            response.headers["Link"],
            f"</api/systems/{self.system_id}/subchildren>; rel=\"successor-version\"",
        )

    def test_legacy_read_bridge_points_to_subchild_successor(self) -> None:
        self._override_user()
        response_model = SubChildLineageReadModel(
            project_id=self.project_id,
            root_lineage_node_id=self.subchild_id,
            cart_revision=1,
            effective_cart_selection_target_lineage_node_id=self.subchild_id,
            ancestor_context_lineage_node_ids=[],
            same_source_groups=[],
            mutability_policy_version="phase04.02",
            transition_surface="legacy_wrapper",
            deprecated_params=[],
            successor_endpoints=[f"/api/subchildren/{self.subchild_id}"],
            warnings=[],
        )

        with patch.object(
            system_variant_routes.LegacySubchildAdapterService,
            "read_legacy_subchild_tree",
            return_value=response_model,
        ):
            response = self.client.get(
                f"/api/system-variants/{self.subchild_id}/sub-children",
                params={"project_id": str(self.project_id)},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Deprecation"], "true")
        self.assertEqual(
            response.headers["Link"],
            f'</api/subchildren/{self.subchild_id}>; rel="successor-version"',
        )

    def test_unauthenticated_browse_and_submit_routes_require_auth(self) -> None:
        browse_response = self.client.get(f"/api/subchildren/{self.subchild_id}/sellable-surface")
        submit_response = self.client.post(
            f"/api/carts/{self.project_id}/computed-systems",
            json=self._valid_submit_payload(),
        )

        self.assertEqual(browse_response.status_code, 401)
        self.assertEqual(submit_response.status_code, 401)

    def test_authenticated_browse_and_submit_keep_access_boundaries_distinct(self) -> None:
        self._override_user()
        computed_system_id = uuid4()

        with patch.object(
            system_variant_routes.TerminalCandidateService,
            "build_sellable_surface",
            return_value=SellableSurfaceReadModel(
                subchild_id=self.subchild_id,
                is_sellable=True,
                depth=0,
                sellable_surface={
                    "items": [],
                    "calc_rules": [],
                    "calc_variables": [],
                    "derived_variables": [],
                    "formulas": [],
                },
                composition={"inherited_sources": [], "local_source": {"subchild_id": str(self.subchild_id)}},
            ),
        ), patch.object(
            project_routes.ProjectComputedSystemService,
            "submit",
            side_effect=project_routes.ProjectComputedSystemContractError(
                status_code=403,
                code="FORBIDDEN",
                message="Project access denied.",
                details={"project_id": str(self.project_id)},
            ),
        ), patch.object(
            project_routes.ProjectComputedSystemService,
            "get",
            return_value=ComputedSystemReadModel(
                computed_system_id=str(computed_system_id),
                project_id=str(self.project_id),
                subchild_id=str(self.subchild_id),
                inputs={"genislik": 1200},
                computed_payload=ComputedPayload.parse_obj(
                    {
                        "line_items": [
                            {
                                "source_item_id": str(uuid4()),
                                "quantity": 1,
                                "unit": "ADET",
                                "total_price": 100,
                                "inputs": {},
                            }
                        ],
                        "measurements": {"kesim_olcusu": 1192},
                        "quantities": {"adet": 1},
                        "totals": {"grand_total": 100},
                    }
                ),
                created_at="2026-03-25T10:00:00Z",
            ),
        ):
            browse_response = self.client.get(f"/api/subchildren/{self.subchild_id}/sellable-surface")
            submit_response = self.client.post(
                f"/api/carts/{self.project_id}/computed-systems",
                json=self._valid_submit_payload(),
            )

        self.assertEqual(browse_response.status_code, 200)
        self.assertEqual(submit_response.status_code, 403)
        self.assertEqual(submit_response.json()["error"]["code"], "FORBIDDEN")


if __name__ == "__main__":
    unittest.main()
