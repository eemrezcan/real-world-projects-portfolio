"""Frozen contracts: faz-1.2 dealer inclusion payload boundaries."""

from __future__ import annotations

from decimal import Decimal
from fastapi.responses import JSONResponse
from unittest.mock import patch
from uuid import uuid4

from app.routes import project as project_routes
from app.schemas.project import (
    DealerSystemCompositionSummaryOut,
    DealerSystemLabelsOut,
    DealerSystemPriceSummaryOut,
    DealerSystemReadinessFlagsOut,
    DealerSystemSummaryOut,
    InclusionConfig,
)
from tests.routes.project_contract_base import ProjectContractRouteTestCase


class ProjectContractPhase12RouteTests(ProjectContractRouteTestCase):
    def test_dealer_inclusion_update_rejects_non_contract_payload(self) -> None:
        self._override_user("dealer")

        with patch.object(project_routes, "get_project", return_value=self._project_row()):
            response = self.client.put(
                f"/api/projects/{self.project_id}/systems/{uuid4()}/inclusion",
                json={
                    "inclusion_config": {"preset": "full"},
                    "profiles": [],
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertIsInstance(response.json()["detail"], list)

    def test_dealer_inclusion_update_returns_queued_change_order_for_approved_project(self) -> None:
        self._override_user("dealer")
        approved_project = self._project_row()
        approved_project.is_teklif = False

        with patch.object(project_routes, "get_project", return_value=approved_project), patch.object(
            project_routes,
            "_queue_approved_project_change_order",
            return_value=JSONResponse(status_code=202, content={"queued": True}),
        ):
            response = self.client.put(
                f"/api/projects/{self.project_id}/systems/{uuid4()}/inclusion",
                json={
                    "inclusion_config": {
                        "preset": "without_glass",
                        "categories": {
                            "profiles": True,
                            "glass": False,
                            "materials": True,
                            "remotes": True,
                        },
                    }
                },
            )

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json(), {"queued": True})

    def test_dealer_inclusion_update_materializes_token_payload_before_write(self) -> None:
        self._override_user("dealer")
        self.app.dependency_overrides[project_routes.get_db] = lambda: object()
        project_system_id = uuid4()
        resolved_inclusion = InclusionConfig(
            preset="custom",
            categories={"profiles": True, "glass": True, "materials": True, "remotes": True},
            excluded_items=[uuid4()],
        )
        dealer_summary = DealerSystemSummaryOut(
            project_system_id=project_system_id,
            system_variant_id=uuid4(),
            labels=DealerSystemLabelsOut(system="Sistem", variant="V1"),
            width_mm=1200,
            height_mm=1400,
            quantity=1,
            variable_values={},
            inclusion_config=None,
            composition_summary=DealerSystemCompositionSummaryOut(),
            price_summary=DealerSystemPriceSummaryOut(currency="TRY", line_total=Decimal("0")),
            readiness_flags=DealerSystemReadinessFlagsOut(),
        )

        with patch.object(project_routes, "get_project", return_value=self._project_row()), patch.object(
            project_routes.dealer_inclusion_contract,
            "materialize_dealer_system_inclusion_update_for_write",
            return_value=resolved_inclusion,
        ) as materialize_mock, patch.object(
            project_routes.project_system_mutations,
            "apply_update_project_system_inclusion_mutation",
            return_value=type("ProjectSystemRow", (), {"inclusion_config": resolved_inclusion})(),
        ) as update_mock, patch.object(
            project_routes,
            "_invalidate_optimization_after_content_change",
            return_value=None,
        ), patch.object(
            project_routes,
            "_record_admin_auto_approved_project_change_order",
            return_value=None,
        ), patch.object(
            project_routes,
            "_build_project_system_for_user",
            return_value=dealer_summary,
        ):
            response = self.client.put(
                f"/api/projects/{self.project_id}/systems/{project_system_id}/inclusion",
                json={
                    "inclusion_config": {
                        "preset": "custom",
                        "excluded_items": ["inc_token_1"],
                    }
                },
            )

        self.assertEqual(response.status_code, 200)
        materialize_mock.assert_called_once()
        self.assertEqual(update_mock.call_args.kwargs["inclusion_config"], resolved_inclusion)
