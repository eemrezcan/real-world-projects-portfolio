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
    CanonicalNodeWriteResultModel,
    LeafEffectiveReadModel,
    LeafIdentityRead,
    LeafProvenanceReadModel,
    LineageNodeRead,
    LineageTreeReadModel,
    ProvenanceContribution,
    ProvenanceLayer,
)


class CanonicalLineageRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = FastAPI()
        self.app.include_router(system_variant_routes.canonical_router)
        self.client = TestClient(self.app)
        self.system_variant_id = uuid4()
        self.root_lineage_node_id = uuid4()
        self.child_lineage_node_id = uuid4()

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        self.client.close()

    def _override_user(self, role: str = "admin") -> None:
        self.app.dependency_overrides[system_variant_routes.get_current_user] = lambda: SimpleNamespace(
            id=uuid4(),
            role=role,
        )
        self.app.dependency_overrides[system_variant_routes.get_db] = lambda: None

    def test_get_lineage_tree_returns_contract_payload(self) -> None:
        self._override_user()
        response_model = LineageTreeReadModel(
            system_variant_id=self.system_variant_id,
            lineage_root_identity="sv-root-test",
            lineage_revision=4,
            nodes=[
                LineageNodeRead(
                    lineage_node_id=self.root_lineage_node_id,
                    parent_lineage_node_id=None,
                    depth=0,
                    source_kind="inherited",
                    archive_state="active",
                ),
                LineageNodeRead(
                    lineage_node_id=self.child_lineage_node_id,
                    parent_lineage_node_id=self.root_lineage_node_id,
                    depth=1,
                    source_kind="local",
                    archive_state="active",
                ),
            ],
        )

        with patch.object(
            system_variant_routes.LineageResolutionService,
            "get_lineage_tree",
            return_value=response_model,
        ) as service_mock:
            response = self.client.get(
                f"/api/canonical/system-variants/{self.system_variant_id}/lineage/tree"
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["lineage_root_identity"], "sv-root-test")
        self.assertEqual(payload["nodes"][1]["parent_lineage_node_id"], str(self.root_lineage_node_id))
        service_mock.assert_called_once()

    def test_create_lineage_node_forwards_idempotency_header(self) -> None:
        self._override_user()
        write_result = CanonicalNodeWriteResultModel(
            lineage_node_id=self.child_lineage_node_id,
            system_variant_id=self.system_variant_id,
            lineage_revision=5,
            depth=1,
            warnings=[],
        )

        with patch.object(
            system_variant_routes.LineageResolutionService,
            "create_lineage_node",
            return_value=write_result,
        ) as service_mock:
            response = self.client.post(
                "/api/canonical/lineage/nodes",
                headers={"Idempotency-Key": "idem-00000001"},
                json={
                    "system_variant_id": str(self.system_variant_id),
                    "parent_lineage_node_id": str(self.root_lineage_node_id),
                    "display_name": "Branch A",
                    "source_kind": "local",
                    "local_overrides": {
                        "formulas": [],
                        "materials": [],
                        "relations": [],
                    },
                    "expected_parent_revision": 2,
                    "elevation_reason": None,
                },
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()["lineage_node_id"], str(self.child_lineage_node_id))
        self.assertEqual(service_mock.call_args.kwargs["idempotency_key"], "idem-00000001")

    def test_create_lineage_node_rejects_legacy_source_kind(self) -> None:
        self._override_user()

        response = self.client.post(
            "/api/canonical/lineage/nodes",
            json={
                "system_variant_id": str(self.system_variant_id),
                "parent_lineage_node_id": str(self.root_lineage_node_id),
                "display_name": "Branch A",
                "source_kind": "template",
                "local_overrides": {
                    "formulas": [],
                    "materials": [],
                    "relations": [],
                },
                "expected_parent_revision": 2,
                "elevation_reason": None,
            },
        )

        self.assertEqual(response.status_code, 422)
        payload = response.json()
        self.assertEqual(payload["error"]["code"], "ENUM_SOURCE_KIND_UNSUPPORTED")

    def test_update_lineage_node_returns_contract_error_envelope(self) -> None:
        self._override_user()

        with patch.object(
            system_variant_routes.LineageResolutionService,
            "update_lineage_node",
            side_effect=system_variant_routes.LineageContractError(
                status_code=409,
                code="LINEAGE_REVISION_CONFLICT",
                message="Lineage revision mismatch.",
                details={"expected_lineage_revision": 4, "actual_lineage_revision": 5},
            ),
        ):
            response = self.client.patch(
                f"/api/canonical/lineage/nodes/{self.child_lineage_node_id}",
                json={
                    "lineage_revision": 4,
                    "archive_state": "archived",
                },
            )

        self.assertEqual(response.status_code, 409)
        payload = response.json()
        self.assertEqual(payload["error"]["code"], "LINEAGE_REVISION_CONFLICT")
        self.assertEqual(payload["error"]["details"]["actual_lineage_revision"], 5)

    def test_resolve_effective_leaf_returns_contract_payload(self) -> None:
        self._override_user()
        response_model = LeafEffectiveReadModel(
            system_variant_id=self.system_variant_id,
            lineage_root_identity="sv-root-test",
            lineage_revision=4,
            resolved_leaf=LeafIdentityRead(
                lineage_node_id=self.child_lineage_node_id,
                depth=1,
                lineage_path=[self.root_lineage_node_id, self.child_lineage_node_id],
            ),
            effective={
                "materials": [{"material_id": "m_steel", "qty": 1.25}],
            },
            effective_payload_digest="sha256:deadbeef",
        )

        with patch.object(
            system_variant_routes.LineageResolutionService,
            "resolve_effective_leaf",
            return_value=response_model,
        ) as service_mock:
            response = self.client.post(
                f"/api/canonical/lineage/leaves/{self.child_lineage_node_id}/resolve-effective",
                json={
                    "system_variant_id": str(self.system_variant_id),
                    "expected_lineage_revision": 4,
                    "include": ["materials"],
                    "strict_depth_guard": True,
                },
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["resolved_leaf"]["lineage_node_id"], str(self.child_lineage_node_id))
        self.assertEqual(payload["effective_payload_digest"], "sha256:deadbeef")
        service_mock.assert_called_once()

    def test_resolve_effective_leaf_returns_stale_error_envelope(self) -> None:
        self._override_user()

        with patch.object(
            system_variant_routes.LineageResolutionService,
            "resolve_effective_leaf",
            side_effect=system_variant_routes.LineageContractError(
                status_code=412,
                code="EFFECTIVE_RESOLUTION_STALE",
                message="Effective resolution is stale.",
                details={"expected_lineage_revision": 4, "actual_lineage_revision": 5},
            ),
        ):
            response = self.client.post(
                f"/api/canonical/lineage/leaves/{self.child_lineage_node_id}/resolve-effective",
                json={
                    "system_variant_id": str(self.system_variant_id),
                    "expected_lineage_revision": 4,
                    "include": ["materials"],
                    "strict_depth_guard": True,
                },
            )

        self.assertEqual(response.status_code, 412)
        self.assertEqual(response.json()["error"]["code"], "EFFECTIVE_RESOLUTION_STALE")

    def test_read_leaf_provenance_returns_contract_payload(self) -> None:
        self._override_user()
        response_model = LeafProvenanceReadModel(
            system_variant_id=self.system_variant_id,
            lineage_revision=4,
            leaf_lineage_node_id=self.child_lineage_node_id,
            layers=[
                ProvenanceLayer(
                    lineage_node_id=self.root_lineage_node_id,
                    depth=0,
                    source_kind="inherited",
                    contributions=[
                        ProvenanceContribution(
                            field="formulas.f_margin",
                            origin="base",
                        )
                    ],
                ),
                ProvenanceLayer(
                    lineage_node_id=self.child_lineage_node_id,
                    depth=1,
                    source_kind="local",
                    contributions=[
                        ProvenanceContribution(
                            field="materials.m_steel",
                            origin="override",
                        )
                    ],
                ),
            ],
            effective_summary={
                "effective_payload_digest": "sha256:deadbeef",
                "changed_fields_count": 2,
            },
            field_origin_index={
                "materials.m_steel": {
                    "lineage_node_id": str(self.child_lineage_node_id),
                    "origin": "override",
                }
            },
        )

        with patch.object(
            system_variant_routes.LineageResolutionService,
            "read_leaf_provenance",
            return_value=response_model,
        ):
            response = self.client.post(
                f"/api/canonical/lineage/leaves/{self.child_lineage_node_id}/read-provenance",
                json={
                    "system_variant_id": str(self.system_variant_id),
                    "expected_lineage_revision": 4,
                    "include_archived_layers": False,
                },
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["layers"][0]["depth"], 0)
        self.assertEqual(
            payload["field_origin_index"]["materials.m_steel"]["lineage_node_id"],
            str(self.child_lineage_node_id),
        )


if __name__ == "__main__":
    unittest.main()
