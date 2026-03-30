"""Frozen contracts: faz-1.3 catalog behavior metadata projection."""

from __future__ import annotations

import unittest
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

import main  # noqa: F401

from app.routes import catalog as catalog_routes


class CatalogBehaviorMetadataRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = FastAPI()
        self.app.include_router(catalog_routes.router)
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        self.client.close()

    def _override_user(self, role: str) -> None:
        def _user_override():
            return SimpleNamespace(id=uuid4(), role=role)

        self.app.dependency_overrides[catalog_routes.get_current_user] = _user_override
        self.app.dependency_overrides[catalog_routes.get_db] = lambda: None

    def test_dealer_catalog_combined_route_keeps_behavior_metadata_only(self) -> None:
        self._override_user("dealer")
        payload = {
            "systems": [],
            "products": [
                {
                    "id": uuid4(),
                    "name": "Panel",
                    "description": None,
                    "photo_url": None,
                    "product_type": "component",
                    "resolved_price": Decimal("250.00"),
                    "in_stock": True,
                    "behavior": "area",
                    "variant_options": [
                        {
                            "variant_key": "6000",
                            "label": "6000 mm",
                            "price": Decimal("250.00"),
                            "effective_price": Decimal("275.00"),
                            "in_stock": True,
                            "selection_priority": 0,
                            "is_default": True,
                        }
                    ],
                    "display_unit": "m2",
                    "form_defaults": {"quantity": 1, "count": 1},
                }
            ],
            "total_systems": 0,
            "total_products": 1,
        }

        with patch.object(catalog_routes.crud, "get_catalog_combined", return_value=payload):
            response = self.client.get("/api/catalog/")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["products"][0]["behavior"], "area")
        self.assertEqual(body["products"][0]["display_unit"], "m2")
        self.assertEqual(body["products"][0]["variant_options"][0]["effective_price"], 275.0)
        self.assertEqual(body["products"][0]["variant_options"][0]["selection_priority"], 0)
        self.assertTrue(body["products"][0]["variant_options"][0]["is_default"])
        self.assertNotIn("source_type", body["products"][0])
        self.assertNotIn("variants", body["products"][0])

    def test_admin_catalog_combined_route_keeps_internal_product_fields(self) -> None:
        self._override_user("admin")
        payload = {
            "systems": [],
            "products": [
                {
                    "id": uuid4(),
                    "name": "Kumanda",
                    "description": None,
                    "photo_url": None,
                    "product_type": "component",
                    "source_type": "remote",
                    "source_id": uuid4(),
                    "pricing_type": None,
                    "unit": "adet",
                    "base_price": None,
                    "resolved_price": Decimal("99.00"),
                    "sales_type": None,
                    "in_stock": True,
                    "variants": [],
                }
            ],
            "total_systems": 0,
            "total_products": 1,
        }

        with patch.object(catalog_routes.crud, "get_catalog_combined", return_value=payload):
            response = self.client.get("/api/catalog/")

        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["products"][0]["source_type"], "remote")
        self.assertIn("variants", body["products"][0])


if __name__ == "__main__":
    unittest.main()
