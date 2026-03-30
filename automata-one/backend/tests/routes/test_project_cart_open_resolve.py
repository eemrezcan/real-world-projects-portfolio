from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import patch
from uuid import uuid4

from app.routes import project as project_routes
from app.schemas.project_approval import (
    AutoRemovalReasonCount,
    AutoRemovalSummaryReadModel,
    CartOpenResolveResponse,
    CartRowReadModel,
    SyncVisibilityReadModel,
)
from tests.routes.project_contract_base import ProjectContractRouteTestCase


class ProjectCartOpenResolveRouteTests(ProjectContractRouteTestCase):
    def test_open_resolve_returns_silent_payload_for_dealer_owner(self) -> None:
        self._override_user("dealer")
        project = self._project_row()
        root_lineage_id = uuid4()
        leaf_lineage_id = uuid4()
        response_payload = CartOpenResolveResponse(
            project_id=self.project_id,
            cart_revision=4,
            resolved_at=datetime.now(timezone.utc),
            resolution_state="resolved",
            rows=[
                CartRowReadModel(
                    row_id="ps-1",
                    row_type="system",
                    lineage_node_id=str(leaf_lineage_id),
                    parent_lineage_node_id=str(root_lineage_id),
                    ancestor_context_lineage_node_ids=[str(root_lineage_id)],
                    same_source_group_id="grp:local:leaf-cart",
                    selected_leaf_variant_id=str(uuid4()),
                    source_kind="local",
                    quantity=2,
                    unit_price=100,
                    total_price=200,
                    resolution_state="active",
                    invalidation_reason_code=None,
                )
            ],
            auto_removed_summary=None,
            sync_visibility=SyncVisibilityReadModel(mode="silent", admin_notices=[]),
            blocking_reason_codes=[],
        )

        with patch.object(project_routes, "get_project", return_value=project), patch.object(
            project_routes.project_cart_resolver,
            "open_resolve_project_cart",
            return_value=response_payload,
        ) as resolver_mock:
            response = self.client.post(
                f"/api/projects/{self.project_id}/cart/open-resolve",
                json={"trigger": "cart_open", "client_open_token": "open-1"},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["sync_visibility"]["mode"], "silent")
        self.assertIsNone(payload.get("auto_removed_summary"))
        self.assertEqual(payload["resolution_state"], "resolved")
        self.assertEqual(payload["rows"][0]["ancestor_context_lineage_node_ids"], [str(root_lineage_id)])
        self.assertEqual(payload["rows"][0]["same_source_group_id"], "grp:local:leaf-cart")
        resolver_mock.assert_called_once()

    def test_open_resolve_returns_informational_payload_for_admin_owner(self) -> None:
        admin_id = uuid4()
        self._override_user("admin", user_id=admin_id)
        project = self._project_row(created_by=admin_id)
        root_lineage_id = uuid4()
        leaf_lineage_id = uuid4()
        response_payload = CartOpenResolveResponse(
            project_id=self.project_id,
            cart_revision=8,
            resolved_at=datetime.now(timezone.utc),
            resolution_state="resolved",
            rows=[
                CartRowReadModel(
                    row_id="ps-1",
                    row_type="system",
                    lineage_node_id=str(leaf_lineage_id),
                    parent_lineage_node_id=str(root_lineage_id),
                    ancestor_context_lineage_node_ids=[str(root_lineage_id)],
                    same_source_group_id="grp:local:leaf-admin",
                    selected_leaf_variant_id=str(uuid4()),
                    source_kind="local",
                    quantity=1,
                    unit_price=0,
                    total_price=0,
                    resolution_state="auto_removed",
                    invalidation_reason_code="TEMPLATE_REFERENCE_REMOVED",
                )
            ],
            auto_removed_summary=AutoRemovalSummaryReadModel(
                removed_count=1,
                reasons=[
                    AutoRemovalReasonCount(
                        reason_code="TEMPLATE_REFERENCE_REMOVED",
                        count=1,
                    )
                ],
            ),
            sync_visibility=SyncVisibilityReadModel(
                mode="informational",
                admin_notices=["1 satir template referansi kaldirildigi icin otomatik kaldirildi."],
            ),
            blocking_reason_codes=["TEMPLATE_REFERENCE_REMOVED"],
        )

        with patch.object(project_routes, "get_project", return_value=project), patch.object(
            project_routes.project_cart_resolver,
            "open_resolve_project_cart",
            return_value=response_payload,
        ):
            response = self.client.post(
                f"/api/projects/{self.project_id}/cart/open-resolve",
                json={"trigger": "cart_open"},
            )

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["sync_visibility"]["mode"], "informational")
        self.assertEqual(payload["auto_removed_summary"]["removed_count"], 1)
        self.assertEqual(payload["rows"][0]["lineage_node_id"], str(leaf_lineage_id))
        self.assertEqual(payload["blocking_reason_codes"], ["TEMPLATE_REFERENCE_REMOVED"])

    def test_open_resolve_returns_role_access_denied_for_out_of_scope_dealer(self) -> None:
        self._override_user("dealer")
        project = self._project_row(created_by=uuid4())

        with patch.object(project_routes, "get_project", return_value=project):
            response = self.client.post(
                f"/api/projects/{self.project_id}/cart/open-resolve",
                json={"trigger": "cart_open"},
            )

        self.assertEqual(response.status_code, 403)
        payload = response.json()
        self.assertEqual(payload["error_code"], "ROLE_ACCESS_DENIED")

    def test_open_resolve_returns_role_access_denied_for_admin_cross_owner_scope(self) -> None:
        self._override_user("admin", user_id=uuid4())
        project = self._project_row(created_by=uuid4())

        with patch.object(project_routes, "get_project", return_value=project):
            response = self.client.post(
                f"/api/projects/{self.project_id}/cart/open-resolve",
                json={"trigger": "cart_open"},
            )

        self.assertEqual(response.status_code, 403)
        payload = response.json()
        self.assertEqual(payload["error_code"], "ROLE_ACCESS_DENIED")
