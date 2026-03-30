from __future__ import annotations

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock
from uuid import uuid4

from app.crud import order_version as order_version_crud


class OrderSnapshotFreezeTests(TestCase):
    def test_snapshot_boundary_metadata_is_embedded_into_snapshot_data(self) -> None:
        payload, snapshot_version_id = order_version_crud._build_snapshot_boundary_data(
            snapshot_data={"order_code": "ORD-1"},
            source_cart_revision=42,
            snapshot_version_id=None,
            client_request_id="req-42",
        )

        self.assertEqual(payload["source_cart_revision"], 42)
        self.assertEqual(payload["client_request_id"], "req-42")
        self.assertEqual(payload["snapshot_version_id"], snapshot_version_id)
        self.assertTrue(snapshot_version_id.startswith("osv_"))

    def test_existing_snapshot_version_id_is_preserved(self) -> None:
        payload, snapshot_version_id = order_version_crud._build_snapshot_boundary_data(
            snapshot_data={"snapshot_version_id": "osv_fixed"},
            source_cart_revision=7,
            snapshot_version_id="osv_fixed",
            client_request_id=None,
        )

        self.assertEqual(snapshot_version_id, "osv_fixed")
        self.assertEqual(payload["snapshot_version_id"], "osv_fixed")
        self.assertEqual(payload["source_cart_revision"], 7)

    def test_get_snapshot_version_id_ignores_legacy_snapshot_data_bridge(self) -> None:
        row = SimpleNamespace(
            snapshot_version_id=None,
            snapshot_data={"snapshot_version_id": "osv_legacy"},
        )

        self.assertIsNone(order_version_crud.get_snapshot_version_id(row))

    def test_lookup_by_snapshot_version_id_does_not_scan_legacy_snapshot_data(self) -> None:
        db = MagicMock()
        query = db.query.return_value
        filtered = query.filter.return_value
        ordered = filtered.order_by.return_value
        ordered.first.return_value = None

        result = order_version_crud.get_order_version_by_snapshot_version_id(
            db,
            order_id=uuid4(),
            snapshot_version_id="osv_legacy",
        )

        self.assertIsNone(result)
        ordered.all.assert_not_called()
