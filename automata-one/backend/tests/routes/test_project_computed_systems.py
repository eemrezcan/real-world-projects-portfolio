from __future__ import annotations

from unittest.mock import patch
from uuid import uuid4

from app.routes import project as project_routes
from app.schemas.project_computed_system import ComputedPayload, ComputedSystemReadModel
from app.services.project_computed_system import ProjectComputedSystemContractError
from tests.routes.project_contract_base import ProjectContractRouteTestCase


class ProjectComputedSystemsRouteTests(ProjectContractRouteTestCase):
    def _valid_submit_payload(self, *, subchild_id=None, source_item_id=None) -> dict:
        return {
            "subchild_id": str(subchild_id or uuid4()),
            "inputs": {"genislik": 1200},
            "computed_payload": {
                "line_items": [
                    {
                        "source_item_id": str(source_item_id or uuid4()),
                        "quantity": 1,
                        "unit": "ADET",
                        "unit_price": 100,
                        "total_price": 100,
                        "inputs": {"length": 5},
                    }
                ],
                "measurements": {"kesim_olcusu": 1192},
                "quantities": {"adet": 1},
                "totals": {"grand_total": 100},
            },
            "client_context": {
                "formula_engine": "frontend",
                "formula_engine_version": "1.0.0",
                "client_calculation_checksum": "sha256:client-checksum",
            },
        }

    def test_submit_computed_system_persists_without_full_recompute(self) -> None:
        self._override_user("dealer")
        computed_system_id = uuid4()

        with patch.object(
            project_routes.ProjectComputedSystemService,
            "submit",
            return_value=ComputedSystemReadModel(
                computed_system_id=str(computed_system_id),
                project_id=str(self.project_id),
                subchild_id=str(uuid4()),
                inputs={"genislik": 1200},
                computed_payload=ComputedPayload.parse_obj(
                    {
                        "line_items": [
                            {
                                "source_item_id": str(uuid4()),
                                "quantity": 1,
                                "unit": "ADET",
                                "unit_price": 100,
                                "total_price": 100,
                                "inputs": {"length": 5},
                            }
                        ],
                        "measurements": {"kesim_olcusu": 1192},
                        "quantities": {"adet": 1},
                        "totals": {"grand_total": 100},
                    }
                ),
                created_at="2026-03-24T18:00:00Z",
            ),
        ):
            response = self.client.post(
                f"/api/carts/{self.project_id}/computed-systems",
                json=self._valid_submit_payload(),
            )

        self.assertEqual(response.status_code, 201)
        payload = response.json()
        self.assertEqual(payload["computed_system_id"], str(computed_system_id))
        self.assertIn("subchild_id", payload)
        self.assertNotIn("terminal_subchild_id", payload)
        self.assertNotIn("catalog_snapshot_id", payload)
        self.assertIn("source_item_id", payload["computed_payload"]["line_items"][0])

    def test_submit_rejects_missing_checksum_as_computation_payload_invalid(self) -> None:
        self._override_user("dealer")
        payload = self._valid_submit_payload()
        del payload["client_context"]["client_calculation_checksum"]

        response = self.client.post(
            f"/api/carts/{self.project_id}/computed-systems",
            json=payload,
        )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "COMPUTATION_PAYLOAD_INVALID")

    def test_submit_requires_authenticated_user(self) -> None:
        response = self.client.post(
            f"/api/carts/{self.project_id}/computed-systems",
            json=self._valid_submit_payload(),
        )

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["detail"], "Not authenticated")

    def test_submit_rejects_legacy_candidate_token_field(self) -> None:
        self._override_user("dealer")
        payload = self._valid_submit_payload()
        payload["candidate_token"] = "opaque-signed-token-value"

        response = self.client.post(
            f"/api/carts/{self.project_id}/computed-systems",
            json=payload,
        )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "COMPUTATION_PAYLOAD_INVALID")

    def test_submit_rejects_invalid_reference_ids(self) -> None:
        self._override_user("dealer")

        with patch.object(
            project_routes.ProjectComputedSystemService,
            "submit",
            side_effect=ProjectComputedSystemContractError(
                status_code=422,
                code="INVALID_REFERENCE_ID",
                message="Computed payload references unavailable sellable-surface items.",
                details={"source_item_ids": [str(uuid4())]},
            ),
        ):
            response = self.client.post(
                f"/api/carts/{self.project_id}/computed-systems",
                json=self._valid_submit_payload(),
            )

        self.assertEqual(response.status_code, 422)
        self.assertEqual(response.json()["error"]["code"], "INVALID_REFERENCE_ID")

    def test_submit_returns_409_for_stale_sellable_surface(self) -> None:
        self._override_user("dealer")

        with patch.object(
            project_routes.ProjectComputedSystemService,
            "submit",
            side_effect=ProjectComputedSystemContractError(
                status_code=409,
                code="STALE_SELLABLE_SURFACE",
                message="Sellable surface changed after read; refetch required.",
                details={"subchild_id": str(uuid4())},
            ),
        ):
            response = self.client.post(
                f"/api/carts/{self.project_id}/computed-systems",
                json=self._valid_submit_payload(),
            )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "STALE_SELLABLE_SURFACE")

    def test_submit_returns_403_for_forbidden_project_access(self) -> None:
        self._override_user("dealer")

        with patch.object(
            project_routes.ProjectComputedSystemService,
            "submit",
            side_effect=ProjectComputedSystemContractError(
                status_code=403,
                code="FORBIDDEN",
                message="Project access denied.",
                details={"project_id": str(self.project_id)},
            ),
        ):
            response = self.client.post(
                f"/api/carts/{self.project_id}/computed-systems",
                json=self._valid_submit_payload(),
            )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(response.json()["error"]["code"], "FORBIDDEN")

    def test_submit_returns_project_not_found_for_unknown_project(self) -> None:
        self._override_user("dealer")
        project_id = uuid4()

        with patch.object(
            project_routes.ProjectComputedSystemService,
            "submit",
            side_effect=ProjectComputedSystemContractError(
                status_code=404,
                code="PROJECT_NOT_FOUND",
                message="Project not found.",
                details={"project_id": str(project_id)},
            ),
        ):
            response = self.client.post(
                f"/api/carts/{project_id}/computed-systems",
                json=self._valid_submit_payload(),
            )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "PROJECT_NOT_FOUND")

    def test_get_computed_system_reads_persisted_authority(self) -> None:
        self._override_user("dealer")
        computed_system_id = uuid4()

        with patch.object(
            project_routes.ProjectComputedSystemService,
            "get",
            return_value=ComputedSystemReadModel(
                computed_system_id=str(computed_system_id),
                project_id=str(self.project_id),
                subchild_id=str(uuid4()),
                inputs={"gross_area": 12.4},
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
                        "measurements": {"gross_area": 12.4},
                        "quantities": {"panel_count": 4},
                        "totals": {"grand_total": 100},
                    }
                ),
                created_at="2026-03-24T18:00:00Z",
            ),
        ):
            response = self.client.get(
                f"/api/carts/{self.project_id}/computed-systems/{computed_system_id}"
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["computed_system_id"], str(computed_system_id))
        self.assertEqual(payload["computed_payload"]["quantities"]["panel_count"], 4)
        self.assertEqual(payload["inputs"]["gross_area"], 12.4)
        self.assertIn("subchild_id", payload)
        self.assertNotIn("terminal_subchild_id", payload)

    def test_get_returns_project_not_found_when_scoped_row_is_missing(self) -> None:
        self._override_user("dealer")
        computed_system_id = uuid4()

        with patch.object(
            project_routes.ProjectComputedSystemService,
            "get",
            side_effect=ProjectComputedSystemContractError(
                status_code=404,
                code="PROJECT_NOT_FOUND",
                message="Project or computed system not found in allowed scope.",
                details={"computed_system_id": str(computed_system_id)},
            ),
        ):
            response = self.client.get(
                f"/api/carts/{self.project_id}/computed-systems/{computed_system_id}"
            )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["code"], "PROJECT_NOT_FOUND")

    def test_submit_and_read_keep_project_authority_separate(self) -> None:
        self._override_user("dealer")
        computed_system_id = uuid4()
        subchild_id = uuid4()
        response_model = ComputedSystemReadModel(
            computed_system_id=str(computed_system_id),
            project_id=str(self.project_id),
            subchild_id=str(subchild_id),
            inputs={"gross_area": 20},
            computed_payload=ComputedPayload.parse_obj(
                {
                    "line_items": [
                        {
                            "source_item_id": str(uuid4()),
                            "quantity": 2,
                            "unit": "ADET",
                            "total_price": 250,
                            "inputs": {},
                        }
                    ],
                    "measurements": {"gross_area": 20},
                    "quantities": {"panel_count": 2},
                    "totals": {"grand_total": 250},
                }
            ),
            created_at="2026-03-24T18:00:00Z",
        )

        with patch.object(
            project_routes.ProjectComputedSystemService,
            "submit",
            return_value=response_model,
        ), patch.object(
            project_routes.ProjectComputedSystemService,
            "get",
            return_value=response_model,
        ):
            submit_payload = self._valid_submit_payload(subchild_id=subchild_id)
            submit_payload["inputs"] = {"gross_area": 20}
            submit_payload["computed_payload"]["measurements"] = {"gross_area": 20}
            submit_payload["computed_payload"]["quantities"] = {"panel_count": 2}
            submit_payload["computed_payload"]["totals"] = {"grand_total": 250}
            submit_payload["computed_payload"]["line_items"][0]["quantity"] = 2
            submit_payload["computed_payload"]["line_items"][0]["total_price"] = 250

            submit_response = self.client.post(
                f"/api/carts/{self.project_id}/computed-systems",
                json=submit_payload,
            )
            read_response = self.client.get(
                f"/api/carts/{self.project_id}/computed-systems/{computed_system_id}"
            )

        submit_body = submit_response.json()
        read_body = read_response.json()
        self.assertEqual(submit_response.status_code, 201)
        self.assertEqual(read_response.status_code, 200)
        self.assertNotIn("effective_system", submit_body)
        self.assertNotIn("formula_definitions", submit_body)
        self.assertNotIn("candidate_fingerprint", submit_body)
        self.assertNotIn("catalog_snapshot_id", submit_body)
        self.assertNotIn("effective_system", read_body)
        self.assertEqual(read_body["project_id"], str(self.project_id))
        self.assertIn("subchild_id", submit_body)
        self.assertNotIn("terminal_subchild_id", submit_body)
