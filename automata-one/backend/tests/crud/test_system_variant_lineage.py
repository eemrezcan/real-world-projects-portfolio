from __future__ import annotations

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.crud import system_variant as system_variant_crud
from app.schemas.system import SystemVariantCreate


class SystemVariantCanonicalPersistenceTests(TestCase):
    def test_ensure_system_variant_canonical_fields_populates_defaults(self) -> None:
        variant = SimpleNamespace(
            id=uuid4(),
            lineage_root_identity=None,
            lineage_revision=0,
        )

        result = system_variant_crud.ensure_system_variant_canonical_fields(variant)

        self.assertIs(result, variant)
        self.assertTrue(str(variant.lineage_root_identity).startswith("sv-root-"))
        self.assertEqual(variant.lineage_revision, 1)

    def test_create_system_variant_sets_canonical_fields_before_parent_assignment(self) -> None:
        db = MagicMock()
        payload = SystemVariantCreate(
            system_id=uuid4(),
            name="Variant A",
            is_active=True,
            sort_index=0,
        )

        with patch.object(system_variant_crud, "assign_system_variant_parent") as assign_parent_mock:
            created = system_variant_crud.create_system_variant(db, payload.system_id, payload)

        added_variant = db.add.call_args_list[0].args[0]
        self.assertEqual(created, db.refresh.call_args.args[0])
        self.assertTrue(str(added_variant.lineage_root_identity).startswith("sv-root-"))
        self.assertEqual(added_variant.lineage_revision, 1)
        assign_parent_mock.assert_called_once()

    def test_list_invalid_depth_rows_serializes_quarantine_candidates(self) -> None:
        row = SimpleNamespace(
            id=uuid4(),
            legacy_system_variant_id=uuid4(),
            depth=11,
            archive_state="archived",
        )
        db = MagicMock()
        db.query.return_value.filter.return_value.order_by.return_value.all.return_value = [row]

        result = system_variant_crud.list_invalid_depth_rows(db)

        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["depth"], 11)
        self.assertEqual(result[0]["archive_state"], "archived")

    def test_build_lineage_tree_read_model_normalizes_root_parent_and_depth(self) -> None:
        system_variant_id = uuid4()
        root_lineage_node_id = uuid4()
        child_lineage_node_id = uuid4()
        root_node = SimpleNamespace(
            id=root_lineage_node_id,
            parent_id=uuid4(),
            depth=3,
            revision=8,
            source_kind="inherited",
            archive_state="active",
        )
        child_node = SimpleNamespace(
            id=child_lineage_node_id,
            parent_id=root_lineage_node_id,
            depth=4,
            revision=8,
            source_kind="local",
            archive_state="archived",
        )
        variant = SimpleNamespace(
            id=system_variant_id,
            lineage_root_identity="sv-root-demo",
            lineage_revision=8,
            lineage_node=root_node,
        )

        with patch.object(
            system_variant_crud,
            "get_canonical_variant",
            return_value=variant,
        ), patch.object(
            system_variant_crud,
            "_build_tree_index",
            return_value=(
                {
                    root_lineage_node_id: root_node,
                    child_lineage_node_id: child_node,
                },
                {
                    root_lineage_node_id: [child_node],
                    uuid4(): [root_node],
                },
            ),
        ), patch.object(
            system_variant_crud,
            "_collect_subtree_ids",
            return_value={root_lineage_node_id, child_lineage_node_id},
        ):
            result = system_variant_crud.build_lineage_tree_read_model(
                MagicMock(),
                system_variant_id=system_variant_id,
            )

        self.assertEqual(result["nodes"][0]["parent_lineage_node_id"], None)
        self.assertEqual(result["nodes"][0]["depth"], 0)
        self.assertEqual(result["nodes"][1]["depth"], 1)
        self.assertEqual(result["nodes"][1]["archive_state"], "archived")

    def test_insert_lineage_node_links_parent_and_returns_revision(self) -> None:
        system_variant_id = uuid4()
        parent_variant_id = uuid4()
        parent_lineage_node_id = uuid4()
        variant = SimpleNamespace(
            id=system_variant_id,
            lineage_root_identity=None,
            lineage_revision=1,
            calc_config={},
            parent_system_variant_id=None,
        )
        lineage_node = SimpleNamespace(
            id=uuid4(),
            parent_id=None,
            depth=0,
            display_name=None,
            source_kind="inherited",
            archive_state="active",
            legacy_system_variant=variant,
        )
        variant.lineage_node = lineage_node
        parent_variant = SimpleNamespace(id=parent_variant_id)
        parent_node = SimpleNamespace(
            id=parent_lineage_node_id,
            legacy_system_variant=parent_variant,
        )
        db = MagicMock()

        with patch.object(
            system_variant_crud,
            "get_canonical_variant",
            return_value=variant,
        ), patch.object(
            system_variant_crud,
            "get_canonical_lineage_node",
            return_value=parent_node,
        ), patch.object(
            system_variant_crud,
            "_canonical_recalculate_subtree_depths",
        ), patch.object(
            system_variant_crud,
            "_canonical_refresh_subtree_paths",
        ), patch.object(
            system_variant_crud,
            "_bump_canonical_component_revision",
            return_value=6,
        ):
            result = system_variant_crud.insert_lineage_node(
                db,
                payload={
                    "system_variant_id": system_variant_id,
                    "parent_lineage_node_id": parent_lineage_node_id,
                    "display_name": "Node A",
                    "source_kind": "local",
                    "local_overrides": {"formulas": [], "materials": [], "relations": []},
                    "depth": 2,
                    "warnings": ["depth_soft_warning"],
                },
            )

        self.assertEqual(lineage_node.parent_id, parent_lineage_node_id)
        self.assertEqual(variant.parent_system_variant_id, parent_variant_id)
        self.assertEqual(result["lineage_revision"], 6)
        self.assertEqual(result["warnings"], ["depth_soft_warning"])

    def test_patch_lineage_node_updates_archive_state_and_returns_revision(self) -> None:
        system_variant_id = uuid4()
        variant = SimpleNamespace(
            id=system_variant_id,
            lineage_root_identity="sv-root-demo",
            lineage_revision=4,
            calc_config={},
        )
        lineage_node = SimpleNamespace(
            id=uuid4(),
            depth=2,
            archive_state="active",
            legacy_system_variant=variant,
        )
        db = MagicMock()

        with patch.object(
            system_variant_crud,
            "get_canonical_lineage_node",
            return_value=lineage_node,
        ), patch.object(
            system_variant_crud,
            "_bump_canonical_component_revision",
            return_value=5,
        ):
            result = system_variant_crud.patch_lineage_node(
                db,
                lineage_node_id=lineage_node.id,
                payload={
                    "archive_state": "archived",
                    "local_overrides_patch": [{"op": "replace"}],
                    "warnings": [],
                },
            )

        self.assertEqual(lineage_node.archive_state, "archived")
        self.assertEqual(result["lineage_revision"], 5)

    def test_load_lineage_chain_returns_root_to_leaf_order(self) -> None:
        root_lineage_node_id = uuid4()
        leaf_lineage_node_id = uuid4()
        root_variant = SimpleNamespace(
            id=uuid4(),
            lineage_root_identity="sv-root-root",
            lineage_revision=7,
        )
        leaf_variant = SimpleNamespace(
            id=uuid4(),
            lineage_root_identity="sv-root-leaf",
            lineage_revision=7,
        )
        root_node = SimpleNamespace(
            id=root_lineage_node_id,
            parent_id=None,
            depth=2,
            revision=7,
            source_kind="inherited",
            archive_state="active",
            legacy_system_variant=root_variant,
        )
        leaf_node = SimpleNamespace(
            id=leaf_lineage_node_id,
            parent_id=root_lineage_node_id,
            depth=3,
            revision=7,
            source_kind="local",
            archive_state="active",
            legacy_system_variant=leaf_variant,
        )

        with patch.object(
            system_variant_crud,
            "get_canonical_lineage_node",
            return_value=leaf_node,
        ), patch.object(
            system_variant_crud,
            "_build_tree_index",
            return_value=(
                {
                    root_lineage_node_id: root_node,
                    leaf_lineage_node_id: leaf_node,
                },
                {
                    root_lineage_node_id: [leaf_node],
                    None: [root_node],
                },
            ),
        ), patch.object(
            system_variant_crud,
            "_build_provenance_path",
            return_value=[root_lineage_node_id, leaf_lineage_node_id],
        ):
            result = system_variant_crud.load_lineage_chain(
                MagicMock(),
                lineage_node_id=leaf_lineage_node_id,
                system_variant_id=leaf_variant.id,
            )

        self.assertEqual([row["lineage_node_id"] for row in result], [root_lineage_node_id, leaf_lineage_node_id])
        self.assertEqual(result[0]["depth"], 0)
        self.assertEqual(result[1]["depth"], 1)
        self.assertEqual(result[1]["lineage_root_identity"], "sv-root-leaf")

    def test_load_effective_merge_inputs_reads_override_payloads(self) -> None:
        lineage_node_id = uuid4()
        variant = SimpleNamespace(
            id=uuid4(),
            lineage_root_identity="sv-root-demo",
            lineage_revision=3,
            calc_config={
                "canonical_local_overrides": {
                    "formulas": [{"formula_id": "f_margin", "expr": "base"}],
                    "materials": [],
                    "relations": [],
                },
                "canonical_local_overrides_patches": [
                    {"op": "replace", "path": "/pricing_inputs/waste_rate", "value": 0.03}
                ],
                "pricing_inputs": {"waste_rate": 0.01},
            },
        )
        node = SimpleNamespace(
            id=lineage_node_id,
            source_kind="local",
            archive_state="active",
            legacy_system_variant=variant,
        )
        db = MagicMock()
        db.query.return_value.options.return_value.filter.return_value.all.return_value = [node]

        result = system_variant_crud.load_effective_merge_inputs(
            db,
            lineage_node_ids=[lineage_node_id],
        )

        self.assertEqual(result[0]["local_overrides"]["formulas"][0]["formula_id"], "f_margin")
        self.assertEqual(result[0]["local_overrides_patch"][0]["op"], "replace")
        self.assertEqual(result[0]["pricing_inputs"]["waste_rate"], 0.01)
