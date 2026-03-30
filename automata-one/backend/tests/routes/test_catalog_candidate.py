from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routes import catalog as catalog_routes
from app.routes import system_variant as system_variant_routes
from app.schemas.system import (
    EffectiveFormulaDefinition,
    EffectiveLineItemDefinition,
    EffectiveSystemReadModel,
    SellableSurfaceReadModel,
    TerminalCandidateResponse,
    TerminalSubchildRef,
)
from app.services.catalog_browse import CatalogBrowseContractError
from app.services.terminal_candidate import SELLABLE_SURFACE_FORMULAS_SOURCE, TerminalCandidateService


class CatalogCandidateRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = FastAPI()
        self.app.include_router(catalog_routes.public_router)
        self.app.include_router(system_variant_routes.public_router)
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        self.client.close()

    def _override_user(self, role: str = "dealer") -> None:
        user = SimpleNamespace(id=uuid4(), role=role)
        self.app.dependency_overrides[catalog_routes.get_current_user] = lambda: user
        self.app.dependency_overrides[catalog_routes.get_db] = lambda: None
        self.app.dependency_overrides[system_variant_routes.get_current_user] = lambda: user
        self.app.dependency_overrides[system_variant_routes.get_db] = lambda: None

    def _override_db_only(self) -> None:
        self.app.dependency_overrides[catalog_routes.get_db] = lambda: None
        self.app.dependency_overrides[system_variant_routes.get_db] = lambda: None

    def test_terminal_candidate_returns_normalized_effective_system(self) -> None:
        self._override_user()
        system_id = uuid4()
        root_subchild_id = uuid4()
        terminal_subchild_id = uuid4()
        response_model = TerminalCandidateResponse(
            candidate_token="opaque-signed-token",
            candidate_expires_at="2026-03-24T18:00:00Z",
            catalog_snapshot_id="catalog-snapshot:abc123",
            terminal_subchild=TerminalSubchildRef(
                subchild_id=str(terminal_subchild_id),
                name="Wind Sensor Pack",
                path=[str(system_id), str(root_subchild_id), str(terminal_subchild_id)],
            ),
            effective_system=EffectiveSystemReadModel(
                effective_system_id=str(terminal_subchild_id),
                display_name="Wind Sensor Pack",
                line_item_definitions=[
                    EffectiveLineItemDefinition(
                        item_key="m_sensor",
                        label="Sensor",
                        unit="ADET",
                        formula_expression="1",
                        input_schema={"type": "object"},
                    )
                ],
                formula_definitions=[
                    EffectiveFormulaDefinition(
                        formula_key="f_margin",
                        expression="base*1.1",
                        depends_on=["base"],
                    )
                ],
            ),
        )

        with patch.object(
            catalog_routes.TerminalCandidateService,
            "build_terminal_candidate",
            return_value=response_model,
        ) as service_mock:
            response = self.client.get(f"/catalog/subchildren/{terminal_subchild_id}/terminal-candidate")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(
            sorted(body.keys()),
            [
                "candidate_expires_at",
                "candidate_token",
                "catalog_snapshot_id",
                "effective_system",
                "terminal_subchild",
            ],
        )
        self.assertEqual(body["terminal_subchild"]["subchild_id"], str(terminal_subchild_id))
        self.assertEqual(
            sorted(body["effective_system"].keys()),
            [
                "display_name",
                "effective_system_id",
                "formula_definitions",
                "line_item_definitions",
            ],
        )
        self.assertEqual(body["effective_system"]["line_item_definitions"][0]["item_key"], "m_sensor")
        self.assertEqual(response.headers["Deprecation"], "true")
        self.assertEqual(response.headers["Sunset"], "migration-window")
        self.assertEqual(
            response.headers["Link"],
            f"</api/subchildren/{terminal_subchild_id}/sellable-surface>; rel=\"successor-version\"",
        )
        service_mock.assert_called_once()

    def test_non_terminal_candidate_request_returns_409(self) -> None:
        self._override_user()
        subchild_id = uuid4()

        with patch.object(
            catalog_routes.TerminalCandidateService,
            "build_terminal_candidate",
            side_effect=CatalogBrowseContractError(
                status_code=409,
                code="SUBCHILD_NOT_TERMINAL",
                message="Subchild is not terminal.",
                details={"subchild_id": str(subchild_id)},
            ),
        ):
            response = self.client.get(f"/catalog/subchildren/{subchild_id}/terminal-candidate")

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "SUBCHILD_NOT_TERMINAL")
        self.assertNotIn("detail", response.json())

    def test_candidate_response_contains_snapshot_and_expiry(self) -> None:
        self._override_user()
        terminal_subchild_id = uuid4()
        response_model = TerminalCandidateResponse(
            candidate_token="opaque-signed-token",
            candidate_expires_at="2026-03-24T18:00:00Z",
            catalog_snapshot_id="catalog-snapshot:cutover-ready",
            terminal_subchild=TerminalSubchildRef(
                subchild_id=str(terminal_subchild_id),
                name="Leaf",
                path=[str(terminal_subchild_id)],
            ),
            effective_system=EffectiveSystemReadModel(
                effective_system_id=str(terminal_subchild_id),
                display_name="Leaf",
                line_item_definitions=[
                    EffectiveLineItemDefinition(
                        item_key="m_leaf",
                        label="Leaf Item",
                        unit="ADET",
                        formula_expression="1",
                        input_schema={"type": "object"},
                    )
                ],
                formula_definitions=[
                    EffectiveFormulaDefinition(
                        formula_key="f_leaf",
                        expression="base",
                        depends_on=["base"],
                    )
                ],
            ),
        )

        with patch.object(
            catalog_routes.TerminalCandidateService,
            "build_terminal_candidate",
            return_value=response_model,
        ):
            response = self.client.get(f"/catalog/subchildren/{terminal_subchild_id}/terminal-candidate")

        payload = response.json()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(payload["catalog_snapshot_id"], "catalog-snapshot:cutover-ready")
        self.assertEqual(payload["candidate_expires_at"], "2026-03-24T18:00:00Z")
        self.assertNotIn("candidate_fingerprint", payload)
        self.assertEqual(response.headers["Deprecation"], "true")
        self.assertEqual(
            response.headers["Link"],
            f"</api/subchildren/{terminal_subchild_id}/sellable-surface>; rel=\"successor-version\"",
        )

    def test_sellable_surface_returns_public_contract_shape(self) -> None:
        self._override_user()
        terminal_subchild_id = uuid4()
        response_model = SellableSurfaceReadModel(
            subchild_id=terminal_subchild_id,
            is_sellable=True,
            depth=2,
            sellable_surface={
                "items": [
                    {
                        "definition_id": str(uuid4()),
                        "label": "Kasa Profili",
                    }
                ],
                "calc_rules": [],
                "calc_variables": [],
                "derived_variables": [],
                "formulas": [],
            },
            composition={
                "inherited_sources": [{"subchild_id": str(uuid4()), "depth": 1}],
                "local_source": {"subchild_id": str(terminal_subchild_id)},
            },
        )

        with patch.object(
            system_variant_routes.TerminalCandidateService,
            "build_sellable_surface",
            create=True,
            return_value=response_model,
        ) as service_mock:
            response = self.client.get(f"/api/subchildren/{terminal_subchild_id}/sellable-surface")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["subchild_id"], str(terminal_subchild_id))
        self.assertTrue(payload["is_sellable"])
        self.assertIn("composition", payload)
        self.assertIn("sellable_surface", payload)
        service_mock.assert_called_once()

    def test_sellable_surface_route_preserves_contract_error_shape(self) -> None:
        self._override_user()
        subchild_id = uuid4()

        with patch.object(
            system_variant_routes.TerminalCandidateService,
            "build_sellable_surface",
            create=True,
            side_effect=CatalogBrowseContractError(
                status_code=409,
                code="SELLABLE_ONLY_TERMINAL",
                message="Only sellable terminal subchildren can expose a sellable surface.",
                details={"subchild_id": str(subchild_id)},
            ),
        ):
            response = self.client.get(f"/api/subchildren/{subchild_id}/sellable-surface")

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error"]["code"], "SELLABLE_ONLY_TERMINAL")

    def test_sellable_surface_requires_authenticated_user(self) -> None:
        self._override_db_only()

        response = self.client.get(f"/api/subchildren/{uuid4()}/sellable-surface")

        self.assertEqual(response.status_code, 401)
        self.assertEqual(response.json()["detail"], "Not authenticated")


class SellableSurfaceServiceTests(unittest.TestCase):
    def test_build_sellable_surface_returns_effective_composition(self) -> None:
        service = TerminalCandidateService(MagicMock())
        terminal_subchild_id = uuid4()
        inherited_subchild_id = uuid4()
        inherited_definition_id = uuid4()
        local_definition_id = uuid4()
        context = SimpleNamespace(
            node=SimpleNamespace(id=terminal_subchild_id),
            depth=2,
            child_count=0,
            is_sellable=True,
            effective_by_bucket={
                "profile_items": [
                    {
                        "definition_id": inherited_definition_id,
                        "label": "Kasa Profili",
                        "source_subchild_id": inherited_subchild_id,
                    },
                    {
                        "definition_id": local_definition_id,
                        "label": "Damlalik Profili",
                        "source_subchild_id": terminal_subchild_id,
                    },
                ],
                "glass_items": [],
                "other_material_items": [],
                "remote_items": [],
                "calc_rules": [
                    {
                        "definition_id": uuid4(),
                        "expression": "genislik*yukseklik",
                        "source_subchild_id": terminal_subchild_id,
                    }
                ],
                "calc_variables": [],
                "derived_variables": [],
            },
        )

        with patch.object(
            service.lineage_resolution,
            "resolve_subchild_read_context",
            return_value=context,
        ), patch(
            "app.services.terminal_candidate.system_variant_crud.get_subchild_node",
            return_value=SimpleNamespace(depth=1),
        ):
            response = service.build_sellable_surface(
                subchild_id=terminal_subchild_id,
                actor=SimpleNamespace(id=uuid4(), role="dealer"),
            )

        self.assertEqual(response.subchild_id, terminal_subchild_id)
        self.assertEqual(response.sellable_surface["items"][0]["definition_id"], str(inherited_definition_id))
        self.assertEqual(response.composition["inherited_sources"][0]["subchild_id"], str(inherited_subchild_id))
        self.assertEqual(response.composition["inherited_sources"][0]["depth"], 1)
        self.assertEqual(response.composition["local_source"]["subchild_id"], str(terminal_subchild_id))
        self.assertIn("formulas", response.sellable_surface)

    def test_build_sellable_surface_projects_formulas_from_calc_rules(self) -> None:
        service = TerminalCandidateService(MagicMock())
        terminal_subchild_id = uuid4()
        calc_rule_definition_id = uuid4()
        context = SimpleNamespace(
            node=SimpleNamespace(id=terminal_subchild_id),
            depth=0,
            child_count=0,
            is_sellable=True,
            effective_by_bucket={
                "profile_items": [],
                "glass_items": [],
                "other_material_items": [],
                "remote_items": [],
                "calc_rules": [
                    {
                        "definition_id": calc_rule_definition_id,
                        "expression": "genislik*yukseklik",
                        "source_subchild_id": terminal_subchild_id,
                    }
                ],
                "calc_variables": [],
                "derived_variables": [],
            },
        )

        with patch.object(
            service.lineage_resolution,
            "resolve_subchild_read_context",
            return_value=context,
        ):
            response = service.build_sellable_surface(
                subchild_id=terminal_subchild_id,
                actor=SimpleNamespace(id=uuid4(), role="dealer"),
            )

        self.assertEqual(SELLABLE_SURFACE_FORMULAS_SOURCE, "calc_rules_projection")
        self.assertEqual(
            response.sellable_surface["calc_rules"],
            [
                {
                    "definition_id": str(calc_rule_definition_id),
                    "expression": "genislik*yukseklik",
                    "source_subchild_id": str(terminal_subchild_id),
                }
            ],
        )
        self.assertEqual(
            response.sellable_surface["formulas"],
            [
                {
                    "definition_id": str(calc_rule_definition_id),
                    "expression": "genislik*yukseklik",
                    "source_subchild_id": str(terminal_subchild_id),
                }
            ],
        )

    def test_build_sellable_surface_rejects_non_terminal_or_non_sellable_node(self) -> None:
        service = TerminalCandidateService(MagicMock())
        context = SimpleNamespace(
            node=SimpleNamespace(id=uuid4()),
            depth=1,
            child_count=1,
            is_sellable=False,
            effective_by_bucket={},
        )

        with patch.object(
            service.lineage_resolution,
            "resolve_subchild_read_context",
            return_value=context,
        ):
            with self.assertRaises(CatalogBrowseContractError) as ctx:
                service.build_sellable_surface(
                    subchild_id=context.node.id,
                    actor=SimpleNamespace(id=uuid4(), role="dealer"),
                )

        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.code, "SELLABLE_ONLY_TERMINAL")


if __name__ == "__main__":
    unittest.main()
