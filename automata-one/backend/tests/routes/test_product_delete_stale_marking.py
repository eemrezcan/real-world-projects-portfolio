from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

import main  # noqa: F401

from app.routes import product as product_routes


class ProductDeleteStaleMarkingRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.app = FastAPI()
        self.app.include_router(product_routes.router)
        self.client = TestClient(self.app)
        self.db = SimpleNamespace(commit=unittest.mock.Mock(), rollback=unittest.mock.Mock())

        self.app.dependency_overrides[product_routes.get_current_admin] = lambda: SimpleNamespace(
            id=uuid4(),
            role="admin",
        )
        self.app.dependency_overrides[product_routes.get_db] = lambda: self.db

    def tearDown(self) -> None:
        self.app.dependency_overrides.clear()
        self.client.close()

    def test_delete_product_marks_impacted_rows_auto_removed(self) -> None:
        product_id = uuid4()
        with patch.object(product_routes.product_crud, "delete_product", return_value=True) as delete_mock, patch.object(
            product_routes.project_pricing_hooks,
            "mark_project_products_auto_removed_for_deleted_product",
            return_value=3,
        ) as stale_mock:
            response = self.client.delete(f"/api/products/{product_id}")

        self.assertEqual(response.status_code, 204)
        delete_mock.assert_called_once_with(self.db, product_id)
        stale_mock.assert_called_once_with(
            self.db,
            product_id=product_id,
            reason_code="SELECTED_LEAF_DELETED",
            commit=False,
        )
        self.db.commit.assert_called_once()
        self.db.rollback.assert_not_called()

    def test_delete_product_variant_marks_impacted_rows_auto_removed(self) -> None:
        product_id = uuid4()
        variant_id = uuid4()
        with patch.object(
            product_routes.product_crud,
            "delete_product_variant",
            return_value=True,
        ) as delete_mock, patch.object(
            product_routes.project_pricing_hooks,
            "mark_project_products_auto_removed_for_deleted_product",
            return_value=1,
        ) as stale_mock:
            response = self.client.delete(f"/api/products/{product_id}/variants/{variant_id}")

        self.assertEqual(response.status_code, 204)
        delete_mock.assert_called_once_with(self.db, product_id, variant_id)
        stale_mock.assert_called_once_with(
            self.db,
            product_variant_id=variant_id,
            reason_code="SELECTED_LEAF_DELETED",
            commit=False,
        )
        self.db.commit.assert_called_once()


if __name__ == "__main__":
    unittest.main()
