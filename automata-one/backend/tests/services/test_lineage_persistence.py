from __future__ import annotations

from unittest import TestCase
from uuid import uuid4

from app.crud import system_variant as system_variant_crud


class LineagePersistenceTests(TestCase):
    def test_compute_same_source_group_id_prefers_template_anchor(self) -> None:
        template_id = uuid4()
        lineage_node_id = uuid4()

        group_id = system_variant_crud.compute_same_source_group_id(
            source_kind="inherited",
            template_lineage_node_id=template_id,
            lineage_node_id=lineage_node_id,
        )

        self.assertEqual(group_id, f"grp:inherited:{template_id}")

    def test_build_append_only_key_uses_lineage_node_when_template_missing(self) -> None:
        parent_id = uuid4()
        lineage_node_id = uuid4()

        append_only_key = system_variant_crud.build_append_only_key(
            parent_id=parent_id,
            template_lineage_node_id=None,
            lineage_node_id=lineage_node_id,
            reason_variant_code="capacity_split",
        )

        self.assertEqual(append_only_key, f"{parent_id}:{lineage_node_id}:capacity_split")
