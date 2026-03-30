from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch


REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_module(name: str, relative_path: str):
    path = REPO_ROOT / relative_path
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load migration module: {relative_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class StrictTreeBoundarySplitMigrationTests(TestCase):
    def test_upgrade_adds_boundary_columns_and_quarantines_invalid_depth(self) -> None:
        module = _load_module(
            "phase06_strict_tree_boundary_split",
            "migrations/versions/8e7c6b5a4d31_phase06_strict_tree_boundary_split.py",
        )

        fake_inspector = MagicMock()
        fake_inspector.get_columns.return_value = []
        fake_inspector.get_indexes.return_value = []
        fake_inspector.get_foreign_keys.return_value = []
        fake_op = SimpleNamespace(
            add_column=MagicMock(),
            create_index=MagicMock(),
            create_foreign_key=MagicMock(),
            drop_column=MagicMock(),
            drop_index=MagicMock(),
            drop_constraint=MagicMock(),
            execute=MagicMock(),
        )
        fake_bind = MagicMock()
        fake_bind.execute.return_value.scalar_one_or_none.return_value = 3
        fake_op.get_bind = MagicMock(return_value=fake_bind)

        with patch.object(module, "op", fake_op), patch.object(module.sa, "inspect", return_value=fake_inspector), patch.object(
            module.logger,
            "info",
        ) as logger_mock:
            module.upgrade()

        added_columns = [call.args[1].name for call in fake_op.add_column.call_args_list]
        self.assertIn("lineage_root_identity", added_columns)
        self.assertIn("lineage_revision", added_columns)
        self.assertIn("archive_state", added_columns)
        self.assertIn("pinned_lineage_revision", added_columns)
        self.assertIn("freshness_token", added_columns)
        self.assertIn("recompute_state", added_columns)
        fake_op.create_foreign_key.assert_called_once()

        executed_sql = "\n".join(str(call.args[0]) for call in fake_op.execute.call_args_list)
        self.assertIn("lineage_root_identity", executed_sql)
        self.assertIn("archive_state", executed_sql)
        self.assertIn("token_consumed", executed_sql)
        logger_mock.assert_called_once()

    def test_downgrade_drops_boundary_columns_when_present(self) -> None:
        module = _load_module(
            "phase06_strict_tree_boundary_split_downgrade",
            "migrations/versions/8e7c6b5a4d31_phase06_strict_tree_boundary_split.py",
        )

        columns_by_table = {
            "system_variant": [{"name": "lineage_root_identity"}, {"name": "lineage_revision"}],
            "system_lineage_node": [{"name": "archive_state"}],
            "project_system": [
                {"name": "pinned_lineage_revision"},
                {"name": "effective_payload_digest"},
                {"name": "application_mode"},
            ],
            "project_approval_runtime": [
                {"name": "lineage_node_id"},
                {"name": "freshness_token"},
                {"name": "impact_confirmation_token"},
                {"name": "token_consumed"},
                {"name": "expires_at"},
            ],
            "project_pricing_snapshot": [
                {"name": "recompute_state"},
                {"name": "invalidation_reason_code"},
                {"name": "source_lineage_revision"},
            ],
        }
        indexes_by_table = {
            "system_variant": [{"name": "ix_system_variant_lineage_root_identity"}],
            "project_approval_runtime": [
                {"name": "ix_project_approval_runtime_freshness_token"},
                {"name": "ix_project_approval_runtime_impact_confirmation_token"},
            ],
        }
        foreign_keys_by_table = {
            "project_approval_runtime": [
                {"name": "fk_project_approval_runtime_lineage_node_id_system_lineage_node"}
            ]
        }

        fake_inspector = MagicMock()
        fake_inspector.get_columns.side_effect = lambda table_name: columns_by_table.get(table_name, [])
        fake_inspector.get_indexes.side_effect = lambda table_name: indexes_by_table.get(table_name, [])
        fake_inspector.get_foreign_keys.side_effect = lambda table_name: foreign_keys_by_table.get(table_name, [])
        fake_op = SimpleNamespace(
            add_column=MagicMock(),
            create_index=MagicMock(),
            create_foreign_key=MagicMock(),
            drop_column=MagicMock(),
            drop_index=MagicMock(),
            drop_constraint=MagicMock(),
            execute=MagicMock(),
            get_bind=MagicMock(return_value=MagicMock()),
        )

        with patch.object(module, "op", fake_op), patch.object(module.sa, "inspect", return_value=fake_inspector):
            module.downgrade()

        dropped_columns = [call.args[1] for call in fake_op.drop_column.call_args_list]
        self.assertIn("lineage_root_identity", dropped_columns)
        self.assertIn("archive_state", dropped_columns)
        self.assertIn("freshness_token", dropped_columns)
        self.assertIn("recompute_state", dropped_columns)
        fake_op.drop_constraint.assert_called_once()
