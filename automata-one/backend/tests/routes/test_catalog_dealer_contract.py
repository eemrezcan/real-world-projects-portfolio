"""Frozen contracts: faz-1.1 catalog dealer/admin visibility."""

from __future__ import annotations

import unittest
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

import main  # noqa: F401

from app.routes import catalog as catalog_routes


class CatalogDealerContractRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = FastAPI()
        self.app.include_router(catalog_routes.router)
        self.client = TestClient(self.app)

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        self.client.close()

    def _override_user(self, role: str) -> None:
        self.app.dependency_overrides[catalog_routes.get_current_user] = lambda: SimpleNamespace(
            id=uuid4(),
            role=role,
        )
        self.app.dependency_overrides[catalog_routes.get_db] = lambda: None

    def test_dealer_catalog_products_use_behavior_contract(self) -> None:
        self._override_user("dealer")
        items = [
            {
                "id": uuid4(),
                "name": "Cam Panel",
                "description": None,
                "photo_url": None,
                "product_type": "component",
                "resolved_price": Decimal("250.00"),
                "in_stock": True,
                "behavior": "area",
                "variant_options": [],
                "display_unit": "m2",
                "form_defaults": {"quantity": 1, "count": 1},
            }
        ]

        with unittest.mock.patch.object(
            catalog_routes.crud,
            "get_catalog_products",
            return_value=(items, 1),
        ):
            response = self.client.get("/api/catalog/products")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["items"][0]["behavior"], "area")
        self.assertEqual(payload["items"][0]["display_unit"], "m2")
        self.assertNotIn("source_type", payload["items"][0])
        self.assertNotIn("pricing_type", payload["items"][0])

    def test_admin_catalog_products_keep_internal_fields(self) -> None:
        self._override_user("admin")
        items = [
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
        ]

        with unittest.mock.patch.object(
            catalog_routes.crud,
            "get_catalog_products",
            return_value=(items, 1),
        ):
            response = self.client.get("/api/catalog/products")

        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["items"][0]["source_type"], "remote")
        self.assertIn("unit", payload["items"][0])


if __name__ == "__main__":
    unittest.main()
