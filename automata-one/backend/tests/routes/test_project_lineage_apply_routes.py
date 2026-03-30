from __future__ import annotations

from unittest.mock import patch
from uuid import uuid4

from app.routes import project as project_routes
from app.schemas.project_approval import (
    ProjectApplyLeafWriteResultModel,
    ProjectImpactPreviewReadModel,
)
from app.services import project_approval as project_approval_service
from tests.routes.project_contract_base import ProjectContractRouteTestCase


class ProjectLineageApplyRouteTests(ProjectContractRouteTestCase):
    def test_preview_lineage_leaf_application_returns_contract_payload(self) -> None:
        self._override_user("dealer")
        lineage_node_id = uuid4()

        with patch.object(
            project_routes.project_approval_service.ProjectLineageApplyService,
            "preview_application",
            return_value=ProjectImpactPreviewReadModel(
                project_id=self.project_id,
                lineage_node_id=lineage_node_id,
                lineage_revision=8,
                pricing_delta={"grand_total_delta": 12.5},
                conflicts=[],
                freshness_token="fresh_00000001",
                impact_confirmation_token=None,
            ),
        ):
            response = self.client.post(
                f"/api/projects/{self.project_id}/lineage-leaf-applications/preview-impact",
                json={
                    "system_variant_id": str(uuid4()),
                    "lineage_node_id": str(lineage_node_id),
                    "lineage_revision": 8,
                    "effective_payload_digest": "sha256:deadbeef",
                    "quantity": 1,
                },
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["lineage_revision"], 8)
        self.assertEqual(payload["freshness_token"], "fresh_00000001")

    def test_preview_lineage_leaf_application_maps_stale_contract_error(self) -> None:
        self._override_user("dealer")

        with patch.object(
            project_routes.project_approval_service.ProjectLineageApplyService,
            "preview_application",
            side_effect=project_approval_service.ProjectLineageApplyContractError(
                status_code=412,
                code="EFFECTIVE_RESOLUTION_STALE",
                message="Effective resolution is stale.",
                details={"actual_effective_payload_digest": "sha256:current1234"},
            ),
        ):
            response = self.client.post(
                f"/api/projects/{self.project_id}/lineage-leaf-applications/preview-impact",
                json={
                    "system_variant_id": str(uuid4()),
                    "lineage_node_id": str(uuid4()),
                    "lineage_revision": 8,
                    "effective_payload_digest": "sha256:deadbeef",
                    "quantity": 1,
                },
            )

        self.assertEqual(response.status_code, 412)
        self.assertEqual(
            response.json()["error"]["code"],
            "EFFECTIVE_RESOLUTION_STALE",
        )

    def test_apply_lineage_leaf_forwards_idempotency_header(self) -> None:
        self._override_user("dealer")
        lineage_node_id = uuid4()
        application_id = uuid4()
        sellable_product_id = uuid4()

        with patch.object(
            project_routes.project_approval_service.ProjectLineageApplyService,
            "apply_leaf",
            return_value=ProjectApplyLeafWriteResultModel(
                project_id=self.project_id,
                application_id=application_id,
                project_sellable_product_id=sellable_product_id,
                lineage_node_id=lineage_node_id,
                lineage_revision=8,
                status="applied",
            ),
        ) as service_mock:
            response = self.client.post(
                f"/api/projects/{self.project_id}/lineage-leaf-applications",
                headers={"Idempotency-Key": "idem-00000002"},
                json={
                    "system_variant_id": str(uuid4()),
                    "lineage_node_id": str(lineage_node_id),
                    "lineage_revision": 8,
                    "effective_payload_digest": "sha256:deadbeef",
                    "freshness_token": "fresh_00000001",
                    "impact_confirmation_token": None,
                    "application_mode": "sellable_product",
                },
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["application_id"], str(application_id))
        self.assertEqual(service_mock.call_args.kwargs["idempotency_key"], "idem-00000002")
        self.assertEqual(response.headers["X-Project-Sellable-Product-Alias"], "ProjectSystem.id")

    def test_apply_lineage_leaf_requires_idempotency_header(self) -> None:
        self._override_user("dealer")

        response = self.client.post(
            f"/api/projects/{self.project_id}/lineage-leaf-applications",
            json={
                "system_variant_id": str(uuid4()),
                "lineage_node_id": str(uuid4()),
                "lineage_revision": 8,
                "effective_payload_digest": "sha256:deadbeef",
                "freshness_token": "fresh_00000001",
                "impact_confirmation_token": None,
                "application_mode": "sellable_product",
            },
        )

        self.assertEqual(response.status_code, 422)

    def test_apply_lineage_leaf_maps_confirmation_required_error(self) -> None:
        self._override_user("dealer")

        with patch.object(
            project_routes.project_approval_service.ProjectLineageApplyService,
            "apply_leaf",
            side_effect=project_approval_service.ProjectLineageApplyContractError(
                status_code=428,
                code="IMPACT_CONFIRMATION_REQUIRED",
                message="Apply requires explicit impact confirmation.",
                details={"lineage_node_id": str(uuid4())},
            ),
        ):
            response = self.client.post(
                f"/api/projects/{self.project_id}/lineage-leaf-applications",
                headers={"Idempotency-Key": "idem-00000003"},
                json={
                    "system_variant_id": str(uuid4()),
                    "lineage_node_id": str(uuid4()),
                    "lineage_revision": 8,
                    "effective_payload_digest": "sha256:deadbeef",
                    "freshness_token": "fresh_00000001",
                    "impact_confirmation_token": None,
                    "application_mode": "sellable_product",
                },
            )

        self.assertEqual(response.status_code, 428)
        self.assertEqual(
            response.json()["error"]["code"],
            "IMPACT_CONFIRMATION_REQUIRED",
        )
