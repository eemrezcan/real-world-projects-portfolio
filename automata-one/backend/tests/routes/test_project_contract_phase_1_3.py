"""Frozen contracts: faz-1.3 behavior-driven dealer product payloads."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from fastapi.responses import JSONResponse
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from app.routes import project as project_routes
from app.schemas.project_product import DealerProjectProductMetadataOut, DealerProjectProductOut
from tests.routes.project_contract_base import ProjectContractRouteTestCase


class ProjectContractPhase13RouteTests(ProjectContractRouteTestCase):
    def test_dealer_product_add_accepts_behavior_payload(self) -> None:
        self._override_user("dealer")
        row = SimpleNamespace(id=uuid4())

        with patch.object(project_routes, "get_project", return_value=self._project_row()), patch.object(
            project_routes.project_product_crud,
            "add_product_to_project",
            return_value=row,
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
            "_serialize_project_product_for_user",
            return_value=DealerProjectProductOut(
                id=row.id,
                project_id=self.project_id,
                product_id=uuid4(),
                product_variant_id=None,
                product_type="component",
                behavior="area",
                variant_options=[],
                display_unit="m2",
                form_defaults={"quantity": 1, "count": 1},
                quantity=Decimal("1"),
                unit_price=Decimal("250.00"),
                price_currency="TRY",
                note=None,
                metadata=DealerProjectProductMetadataOut(
                    behavior="area",
                    width_mm=Decimal("900"),
                    height_mm=Decimal("2100"),
                    count=2,
                ),
                is_active=True,
                order_index=0,
                created_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc),
                product_name="Cam Panel",
                variant_label=None,
                product_photo_url=None,
                pricing_type="olculu",
                unit="m2",
                line_total=Decimal("500.00"),
            ),
        ):
            response = self.client.post(
                f"/api/projects/{self.project_id}/products",
                json={
                    "product_id": str(uuid4()),
                    "quantity": 1,
                    "metadata": {
                        "behavior": "area",
                        "width_mm": 900,
                        "height_mm": 2100,
                        "count": 2,
                    },
                },
            )

        self.assertEqual(response.status_code, 201)
        passed_payload = add_mock.call_args.args[2]
        self.assertEqual(passed_payload.metadata.behavior, "area")
        self.assertEqual(passed_payload.metadata.count, 2)
        self.assertEqual(response.json()["behavior"], "area")

    def test_dealer_product_add_rejects_technical_metadata_payload(self) -> None:
        self._override_user("dealer")

        with patch.object(project_routes, "get_project", return_value=self._project_row()):
            response = self.client.post(
                f"/api/projects/{self.project_id}/products",
                json={
                    "product_id": str(uuid4()),
                    "quantity": 1,
                    "metadata": {
                        "behavior": "length",
                        "cut_length_mm": 6000,
                    },
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertIsInstance(response.json()["detail"], list)

    def test_dealer_product_add_returns_queued_change_order_for_approved_project(self) -> None:
        self._override_user("dealer")
        approved_project = self._project_row()
        approved_project.is_teklif = False

        with patch.object(project_routes, "get_project", return_value=approved_project), patch.object(
            project_routes,
            "_queue_approved_project_change_order",
            return_value=JSONResponse(status_code=202, content={"queued": True}),
        ):
            response = self.client.post(
                f"/api/projects/{self.project_id}/products",
                json={
                    "product_id": str(uuid4()),
                    "quantity": 1,
                    "metadata": {"behavior": "count"},
                },
            )

        self.assertEqual(response.status_code, 202)
        self.assertEqual(response.json(), {"queued": True})

    def test_dealer_product_update_accepts_behavior_payload(self) -> None:
        self._override_user("dealer")
        product_row_id = uuid4()

        with patch.object(project_routes, "get_project", return_value=self._project_row()), patch.object(
            project_routes.project_product_crud,
            "update_project_product",
            return_value=SimpleNamespace(id=product_row_id),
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
            "_serialize_project_product_for_user",
            return_value=DealerProjectProductOut(
                id=product_row_id,
                project_id=self.project_id,
                product_id=uuid4(),
                product_variant_id=None,
                product_type="component",
                behavior="variant_count",
                variant_options=[],
                display_unit="adet",
                form_defaults={"quantity": 1, "variant_key": "6000"},
                quantity=Decimal("2"),
                unit_price=Decimal("75.00"),
                price_currency="TRY",
                note=None,
                metadata=DealerProjectProductMetadataOut(
                    behavior="variant_count",
                    variant_key="6000",
                ),
                is_active=True,
                order_index=0,
                created_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc),
                product_name="Profil",
                variant_label=None,
                product_photo_url=None,
                pricing_type="olculu",
                unit="kg",
                line_total=Decimal("150.00"),
            ),
        ):
            response = self.client.put(
                f"/api/projects/{self.project_id}/products/{product_row_id}",
                json={
                    "quantity": 2,
                    "metadata": {
                        "behavior": "variant_count",
                        "variant_key": "6000",
                    },
                },
            )

        self.assertEqual(response.status_code, 200)
        passed_payload = update_mock.call_args.args[3]
        self.assertEqual(passed_payload.metadata.behavior, "variant_count")
        self.assertEqual(passed_payload.metadata.variant_key, "6000")
