from __future__ import annotations

from types import SimpleNamespace
from unittest import TestCase
from uuid import uuid4

from app.crud import order_version as order_version_crud


class OrderSnapshotLineageTests(TestCase):
    def test_build_lineage_manifest_freezes_leaf_target_and_ancestor_context(self) -> None:
        system_row = SimpleNamespace(
            id=uuid4(),
            effective_cart_selection_target_lineage_node_id=uuid4(),
            ancestor_context_lineage_node_ids=[uuid4(), uuid4()],
            same_source_group_id="grp:template:1",
            source_kind="inherited",
        )

        manifest = order_version_crud.build_lineage_manifest([system_row])

        self.assertEqual(manifest["manifest_version"], order_version_crud.LINEAGE_MANIFEST_VERSION)
        row = manifest["system_rows"][0]
        self.assertEqual(
            row["effective_cart_selection_target_lineage_node_id"],
            str(system_row.effective_cart_selection_target_lineage_node_id),
        )
        self.assertEqual(
            row["ancestor_context_lineage_node_ids"],
            [str(node_id) for node_id in system_row.ancestor_context_lineage_node_ids],
        )
        self.assertEqual(row["same_source_group_id"], "grp:template:1")
        self.assertEqual(row["source_kind"], "inherited")

    def test_normalize_lineage_manifest_keeps_legacy_rows_readable(self) -> None:
        normalized = order_version_crud.normalize_lineage_manifest(
            [
                {
                    "lineage_node_id": "ln_root",
                    "parent_lineage_node_id": "ln_parent",
                    "source_kind": "local",
                }
            ]
        )

        self.assertEqual(normalized["manifest_version"], order_version_crud.LEGACY_LINEAGE_MANIFEST_VERSION)
        self.assertEqual(
            normalized["system_rows"][0]["effective_cart_selection_target_lineage_node_id"],
            "ln_root",
        )
        self.assertEqual(
            normalized["system_rows"][0]["ancestor_context_lineage_node_ids"],
            ["ln_parent"],
        )
