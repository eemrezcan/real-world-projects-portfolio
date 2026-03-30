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


class SubChildOptionAFoundationMigrationTests(TestCase):
    def test_upgrade_adds_foundation_columns_and_runs_backfill(self) -> None:
        module = _load_module(
            "phase01_sub_child_option_a_foundation_migration",
            "migrations/versions/6b7c8d9e0f10_phase01_sub_child_option_a_foundation.py",
        )
        fake_bind = MagicMock()
        fake_session = MagicMock()
        session_factory = MagicMock(return_value=fake_session)
        fake_op = SimpleNamespace(
            add_column=MagicMock(),
            create_index=MagicMock(),
            create_foreign_key=MagicMock(),
            drop_constraint=MagicMock(),
            drop_index=MagicMock(),
            drop_column=MagicMock(),
            get_bind=MagicMock(return_value=fake_bind),
            f=lambda value: value,
        )

        with patch.object(module, "op", fake_op), patch.object(
            module,
            "Session",
            session_factory,
        ), patch.object(module, "backfill_sub_child_option_a_foundation") as backfill_mock:
            module.upgrade()

        added_column_names = [call.args[1].name for call in fake_op.add_column.call_args_list]
        self.assertIn("same_source_group_id", added_column_names)
        self.assertIn("effective_cart_selection_target_lineage_node_id", added_column_names)
        self.assertIn("provenance_lineage_node_id", added_column_names)
        backfill_mock.assert_called_once_with(fake_session)
        fake_session.commit.assert_called_once_with()
        fake_session.rollback.assert_not_called()
        fake_session.close.assert_called_once_with()

    def test_upgrade_rolls_back_when_backfill_fails(self) -> None:
        module = _load_module(
            "phase01_sub_child_option_a_foundation_migration_failure",
            "migrations/versions/6b7c8d9e0f10_phase01_sub_child_option_a_foundation.py",
        )
        fake_session = MagicMock()
        session_factory = MagicMock(return_value=fake_session)
        fake_op = SimpleNamespace(
            add_column=MagicMock(),
            create_index=MagicMock(),
            create_foreign_key=MagicMock(),
            drop_constraint=MagicMock(),
            drop_index=MagicMock(),
            drop_column=MagicMock(),
            get_bind=MagicMock(return_value=MagicMock()),
            f=lambda value: value,
        )

        with patch.object(module, "op", fake_op), patch.object(
            module,
            "Session",
            session_factory,
        ), patch.object(
            module,
            "backfill_sub_child_option_a_foundation",
            side_effect=RuntimeError("boom"),
        ):
            with self.assertRaises(RuntimeError):
                module.upgrade()

        fake_session.rollback.assert_called_once_with()
        fake_session.commit.assert_not_called()
        fake_session.close.assert_called_once_with()
