from __future__ import annotations

from types import SimpleNamespace
from unittest import TestCase
from uuid import uuid4

from app.services import project_view


def _order_version_row():
    return SimpleNamespace(
        snapshot_version_id="osv_fixed",
        snapshot_data={
            "snapshot_version_id": "osv_fixed",
            "source_cart_revision": 42,
        },
        items_snapshot={
            "systems": [],
            "products": [],
            "extra_profiles": [],
            "extra_glasses": [],
            "extra_requirements": [],
            "extra_remotes": [],
        },
        pricing_snapshot={
            "id": str(uuid4()),
            "project_id": str(uuid4()),
            "mode": "default",
            "rows": [],
            "totals": {
                "subtotal": "0",
                "tax_amount": "0",
                "grand_total": "0",
            },
        },
        lineage_manifest=[
            {
                "lineage_node_id": "ln_root",
                "parent_lineage_node_id": "ln_parent",
                "source_kind": "local",
            }
        ],
    )


class OrderDetailRoleShapingTests(TestCase):
    def test_snapshot_detail_payload_is_built_from_frozen_boundary(self) -> None:
        payload = project_view.build_snapshot_order_detail_payload(_order_version_row())

        self.assertEqual(payload["snapshot_version_id"], "osv_fixed")
        self.assertEqual(payload["source_cart_revision"], 42)
        self.assertEqual(payload["items_snapshot"]["systems"], [])
        self.assertEqual(payload["pricing_snapshot"]["mode"], "default")
        self.assertEqual(payload["lineage_manifest"]["manifest_version"], 1)
        self.assertEqual(
            payload["lineage_manifest"]["system_rows"][0]["effective_cart_selection_target_lineage_node_id"],
            "ln_root",
        )

    def test_admin_diagnostics_add_reason_history_without_mutating_dealer_shape(self) -> None:
        diagnostics = project_view.build_snapshot_order_admin_diagnostics(
            _order_version_row(),
            reason_code_history=[{"reason_code": "ADMIN_DIRECT"}],
        )

        self.assertEqual(
            diagnostics["auto_removal_diagnostics"]["lineage_manifest"][0][
                "effective_cart_selection_target_lineage_node_id"
            ],
            "ln_root",
        )
        self.assertEqual(diagnostics["reason_code_history"][0]["reason_code"], "ADMIN_DIRECT")

    def test_missing_snapshot_version_id_fails_closed(self) -> None:
        order_version = SimpleNamespace(
            snapshot_version_id=None,
            snapshot_data={},
            items_snapshot={},
            pricing_snapshot={},
            lineage_manifest=[],
        )

        with self.assertRaises(ValueError):
            project_view.build_snapshot_order_detail_payload(order_version)

    def test_json_only_snapshot_version_id_bridge_fails_closed(self) -> None:
        order_version = SimpleNamespace(
            snapshot_version_id=None,
            snapshot_data={"snapshot_version_id": "osv_legacy"},
            items_snapshot={},
            pricing_snapshot={},
            lineage_manifest=[],
        )

        with self.assertRaises(ValueError):
            project_view.build_snapshot_order_detail_payload(order_version)
