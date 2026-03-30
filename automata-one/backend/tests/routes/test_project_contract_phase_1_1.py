"""Frozen contracts: faz-1.1 dealer/admin project surface boundaries."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from app.routes import project as project_routes
from app.schemas.project_product import (
    DealerProjectProductListOut,
    DealerProjectProductMetadataOut,
    DealerProjectProductOut,
    ProjectProductListOut,
    ProjectProductOut,
)
from tests.routes.project_contract_base import ProjectContractRouteTestCase


class ProjectContractPhase11RouteTests(ProjectContractRouteTestCase):
    def test_dealer_products_endpoint_hides_technical_fields(self) -> None:
        self._override_user("dealer")
        payload = DealerProjectProductListOut(
            items=[
                DealerProjectProductOut(
                    id=uuid4(),
                    project_id=self.project_id,
                    product_id=uuid4(),
                    product_variant_id=None,
                    product_type="component",
                    behavior="count",
                    variant_options=[],
                    display_unit="adet",
                    form_defaults={"quantity": 1},
                    quantity=Decimal("2"),
                    unit_price=Decimal("125.50"),
                    price_currency="TRY",
                    note=None,
                    metadata=DealerProjectProductMetadataOut(behavior="count"),
                    is_active=True,
                    order_index=0,
                    created_at=datetime.now(timezone.utc),
                    updated_at=datetime.now(timezone.utc),
                    product_name="Panel",
                    variant_label=None,
                    product_photo_url=None,
                    pricing_type="adetli",
                    unit="adet",
                    line_total=Decimal("251.00"),
                )
            ],
            total_price=Decimal("251.00"),
        )

        with patch.object(project_routes, "get_project", return_value=self._project_row()), patch.object(
            project_routes.project_product_crud,
            "get_dealer_project_products",
            return_value=payload,
        ):
            response = self.client.get(f"/api/projects/{self.project_id}/products")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertNotIn("source_type", body["items"][0])
        self.assertNotIn("source_id", body["items"][0])

    def test_admin_products_endpoint_keeps_technical_fields(self) -> None:
        self._override_user("admin", user_id=uuid4())
        payload = ProjectProductListOut(
            items=[
                ProjectProductOut(
                    id=uuid4(),
                    project_id=self.project_id,
                    product_id=uuid4(),
                    product_variant_id=None,
                    product_type="component",
                    source_type="remote",
                    source_id=uuid4(),
                    quantity=Decimal("1"),
                    pricing_quantity=Decimal("1"),
                    pricing_uom="adet",
                    unit_price=Decimal("99.00"),
                    price_currency="TRY",
                    note=None,
                    metadata=None,
                    migrated_from_type=None,
                    migrated_from_id=None,
                    is_active=True,
                    order_index=0,
                    created_at=datetime.now(timezone.utc),
                    updated_at=datetime.now(timezone.utc),
                    product_name="Kumanda",
                    product_name_snapshot=None,
                    variant_label=None,
                    variant_label_snapshot=None,
                    product_photo_url=None,
                    product_photo_url_snapshot=None,
                    pricing_type="adetli",
                    pricing_type_snapshot=None,
                    unit="adet",
                    unit_snapshot=None,
                    inventory_item_id_snapshot=None,
                    inventory_item_type_snapshot=None,
                    inventory_variant_key_snapshot=None,
                    qty_base_snapshot=None,
                    line_total_formula="quantity * unit_price_try",
                    line_total=Decimal("99.00"),
                )
            ],
            total_price=Decimal("99.00"),
        )

        with patch.object(project_routes, "get_project", return_value=self._project_row(created_by=uuid4())), patch.object(
            project_routes.project_product_crud,
            "get_project_products",
            return_value=payload,
        ):
            response = self.client.get(f"/api/projects/{self.project_id}/products")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["items"][0]["source_type"], "remote")
        self.assertIn("pricing_quantity", body["items"][0])

    def test_dealer_system_update_rejects_technical_child_rows(self) -> None:
        self._override_user("dealer")
        payload = {
            "system_variant_id": str(uuid4()),
            "width_mm": 1200,
            "height_mm": 1400,
            "quantity": 1,
            "profiles": [
                {
                    "profile_id": str(uuid4()),
                    "cut_length_mm": 1200,
                    "cut_count": 1,
                    "total_weight_kg": 2.5,
                }
            ],
        }

        with patch.object(project_routes, "get_project", return_value=self._project_row()):
            response = self.client.put(
                f"/api/projects/{self.project_id}/systems/{uuid4()}",
                json=payload,
            )

        self.assertEqual(response.status_code, 400)
        self.assertIsInstance(response.json()["detail"], list)

    def test_dealer_system_add_accepts_frozen_base_payload(self) -> None:
        self._override_user("dealer")
        project_out = {
            "id": str(self.project_id),
            "project_name": "Demo Proje",
            "created_by": str(self.dealer_id),
            "project_kodu": "PRJ-1",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "press_price": None,
            "painted_price": None,
            "use_project_override": False,
            "price_stale": False,
            "price_last_synced_at": None,
            "customer_name": None,
            "company_name": None,
            "folder_name": None,
            "is_teklif": True,
            "paint_status": "unknown",
            "glass_status": "unknown",
            "production_status": "unknown",
            "approval_date": None,
            "is_draft_pricing": True,
            "pricing_note": "draft",
            "pricing_snapshot_created_at": None,
            "pricing_is_stale": False,
            "pricing_stale_since": None,
        }

        with patch.object(project_routes, "get_project", return_value=self._project_row()), patch.object(
            project_routes.project_system_mutations,
            "apply_add_project_systems_mutation",
            return_value=self._project_row(),
        ) as add_mock, patch.object(
            project_routes,
            "_invalidate_optimization_after_content_change",
            return_value=None,
        ), patch.object(
            project_routes,
            "_record_admin_auto_approved_project_change_order",
            return_value=None,
        ), patch.object(
            project_routes,
            "_to_project_out",
            return_value=project_out,
        ):
            response = self.client.post(
                f"/api/projects/{self.project_id}/add-requirements",
                json={
                    "systems": [
                        {
                            "system_variant_id": str(uuid4()),
                            "width_mm": 1200,
                            "height_mm": 1400,
                            "quantity": 1,
                            "inclusion_config": {"preset": "full"},
                        }
                    ]
                },
            )

        self.assertEqual(response.status_code, 200)
        passed_systems = add_mock.call_args.kwargs["systems"]
        self.assertEqual(len(passed_systems), 1)
        self.assertEqual(float(passed_systems[0].width_mm), 1200)
