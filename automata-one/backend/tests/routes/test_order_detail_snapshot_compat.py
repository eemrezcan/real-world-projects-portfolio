from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.routes import order as order_routes
from app.schemas.order import OrderOut


def _build_order_out(*, order_id, project_id, tenant_id) -> OrderOut:
    now = datetime.now(timezone.utc)
    return OrderOut(
        id=order_id,
        order_code="SIP-1",
        project_id=project_id,
        tenant_id=tenant_id,
        customer_id=None,
        status="approved",
        priority="normal",
        due_date=None,
        approval_date=None,
        cancellation_date=None,
        cancellation_reason=None,
        planned_production_start=None,
        planned_production_end=None,
        actual_production_start=None,
        actual_production_end=None,
        pricing_snapshot_id=None,
        subtotal=Decimal("0"),
        discount_total=Decimal("0"),
        tax_rate=Decimal("0.20"),
        tax_amount=Decimal("0"),
        grand_total=Decimal("0"),
        payment_status="unpaid",
        total_paid=Decimal("0"),
        remaining_balance=Decimal("0"),
        payment_due_date=None,
        notes=None,
        current_version=1,
        created_by=tenant_id,
        created_at=now,
        updated_at=now,
        project_name="Demo",
        project_code="PRJ-1",
        customer_name=None,
        customer_company=None,
        tenant_name="Dealer",
        production_progress=0,
    )


class OrderDetailSnapshotCompatRouteTests(TestCase):
    def setUp(self) -> None:
        self.app = FastAPI()
        self.app.include_router(order_routes.router)
        self.client = TestClient(self.app)
        self.db = MagicMock()
        self.order_id = uuid4()
        self.project_id = uuid4()
        self.tenant_id = uuid4()
        self.app.dependency_overrides[order_routes.get_db] = lambda: self.db
        self.app.dependency_overrides[order_routes.get_current_user] = lambda: SimpleNamespace(
            id=self.tenant_id,
            role="dealer",
        )

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        self.client.close()

    def test_dealer_detail_reads_legacy_lineage_manifest_through_snapshot_normalizer(self) -> None:
        order_obj = SimpleNamespace(
            id=self.order_id,
            project_id=self.project_id,
            tenant_id=self.tenant_id,
            status="approved",
        )
        frozen_snapshot = SimpleNamespace(
            snapshot_version_id="osv_legacy",
            snapshot_data={"snapshot_version_id": "osv_legacy", "source_cart_revision": 5},
            items_snapshot={
                "systems": [],
                "products": [],
                "extra_profiles": [],
                "extra_glasses": [],
                "extra_requirements": [],
                "extra_remotes": [],
            },
            pricing_snapshot=None,
            lineage_manifest=[{"lineage_node_id": "ln_root", "source_kind": "local"}],
        )

        with patch.object(order_routes, "_get_order_with_access", return_value=order_obj), patch.object(
            order_routes.order_version_crud,
            "get_baseline_order_version",
            return_value=frozen_snapshot,
        ), patch.object(
            order_routes,
            "_to_order_out",
            return_value=_build_order_out(
                order_id=self.order_id,
                project_id=self.project_id,
                tenant_id=self.tenant_id,
            ),
        ), patch.object(order_routes, "_build_activity_items", return_value=[]):
            response = self.client.get(f"/api/orders/{self.order_id}/dealer-detail")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["snapshot_version_id"], "osv_legacy")
        self.assertEqual(payload["lineage_manifest"]["manifest_version"], 1)
        self.assertEqual(
            payload["lineage_manifest"]["system_rows"][0]["effective_cart_selection_target_lineage_node_id"],
            "ln_root",
        )
