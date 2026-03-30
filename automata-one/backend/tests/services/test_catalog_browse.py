from __future__ import annotations

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.crud import system_variant as system_variant_crud
from app.services import catalog_browse, lineage_resolution


class CatalogBrowseServiceTests(TestCase):
    def test_build_catalog_subchild_projection_marks_only_terminal_nodes_as_sellable(self) -> None:
        lineage_node_id = uuid4()
        child_id = uuid4()
        lineage_node = SimpleNamespace(
            id=lineage_node_id,
            display_name="Branch A",
            legacy_system_variant=SimpleNamespace(name="Branch A"),
            parent_id=None,
        )
        child_node = SimpleNamespace(
            id=child_id,
            display_name="Leaf A",
            legacy_system_variant=SimpleNamespace(name="Leaf A"),
            parent_id=lineage_node_id,
        )
        node_by_id = {
            lineage_node_id: lineage_node,
            child_id: child_node,
        }
        children_by_parent = {
            lineage_node_id: [child_node],
        }

        non_terminal = system_variant_crud.build_catalog_subchild_projection(
            MagicMock(),
            lineage_node_id=lineage_node_id,
            visible_lineage_node_ids={lineage_node_id, child_id},
            node_by_id=node_by_id,
            children_by_parent=children_by_parent,
        )
        terminal = system_variant_crud.build_catalog_subchild_projection(
            MagicMock(),
            lineage_node_id=lineage_node_id,
            visible_lineage_node_ids={lineage_node_id},
            node_by_id=node_by_id,
            children_by_parent=children_by_parent,
        )

        self.assertTrue(non_terminal["has_children"])
        self.assertFalse(non_terminal["is_terminal"])
        self.assertFalse(terminal["has_children"])
        self.assertTrue(terminal["is_terminal"])

    def test_build_catalog_subchild_row_preserves_owner_and_parent_distinction(self) -> None:
        db = MagicMock()
        service = catalog_browse.CatalogBrowseService(db)
        system_id = uuid4()
        root_variant_id = uuid4()
        parent_node_id = uuid4()
        child_node_id = uuid4()
        parent_node = SimpleNamespace(id=parent_node_id)
        child_node = SimpleNamespace(id=child_node_id)
        node_by_id = {
            parent_node_id: parent_node,
            child_node_id: child_node,
        }
        children_by_parent = {
            parent_node_id: [child_node],
        }

        with patch.object(
            service.lineage_resolution,
            "resolve_subchild_context",
            return_value=lineage_resolution.ResolvedSubchildContext(
                lineage_node_id=child_node_id,
                owning_system_id=system_id,
                owning_system_variant_id=root_variant_id,
                immediate_parent_type="subchild",
                immediate_parent_id=parent_node_id,
            ),
        ), patch(
            "app.crud.system_variant.build_catalog_subchild_projection",
            return_value={
                "subchild_id": child_node_id,
                "name": "Leaf A",
                "has_children": False,
                "is_terminal": True,
            },
        ) as projection_mock:
            row = service._build_catalog_subchild_row(
                lineage_node_id=child_node_id,
                expected_parent_type="subchild",
                expected_parent_id=parent_node_id,
                expected_owning_system_id=system_id,
                expected_owning_system_variant_id=root_variant_id,
                visible_lineage_node_ids={parent_node_id, child_node_id},
                node_by_id=node_by_id,
                children_by_parent=children_by_parent,
            )

        self.assertEqual(row["subchild_id"], child_node_id)
        projection_mock.assert_called_once()


class ResolvedSubchildContextTests(TestCase):
    def test_resolve_subchild_context_preserves_owner_and_parent_distinction(self) -> None:
        db = MagicMock()
        service = lineage_resolution.LineageResolutionService(db)
        system_id = uuid4()
        root_variant_id = uuid4()
        child_variant_id = uuid4()
        root_node_id = uuid4()
        child_node_id = uuid4()
        root_variant = SimpleNamespace(id=root_variant_id, system_id=system_id)
        child_variant = SimpleNamespace(id=child_variant_id, system_id=system_id)
        root_node = SimpleNamespace(
            id=root_node_id,
            parent_id=None,
            legacy_system_variant=root_variant,
        )
        child_node = SimpleNamespace(
            id=child_node_id,
            parent_id=root_node_id,
            legacy_system_variant=child_variant,
        )

        with patch(
            "app.crud.system_variant.get_canonical_lineage_node",
            return_value=child_node,
        ), patch(
            "app.crud.system_variant._build_tree_index",
            return_value=(
                {
                    root_node_id: root_node,
                    child_node_id: child_node,
                },
                {
                    None: [root_node],
                    root_node_id: [child_node],
                },
            ),
        ), patch(
            "app.crud.system_variant._build_provenance_path",
            return_value=[root_node_id, child_node_id],
        ):
            result = service.resolve_subchild_context(subchild_id=child_node_id)

        self.assertEqual(result.lineage_node_id, child_node_id)
        self.assertEqual(result.owning_system_id, system_id)
        self.assertEqual(result.owning_system_variant_id, root_variant_id)
        self.assertEqual(result.immediate_parent_type, "subchild")
        self.assertEqual(result.immediate_parent_id, root_node_id)
