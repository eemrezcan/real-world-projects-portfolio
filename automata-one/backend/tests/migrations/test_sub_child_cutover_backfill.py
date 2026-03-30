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


class SubChildCutoverBackfillMigrationTests(TestCase):
    def test_upgrade_adds_snapshot_column_and_runs_cutover_backfill(self) -> None:
        module = _load_module(
            "phase04_sub_child_cutover_backfill_migration",
            "migrations/versions/6c8d9e0f1a21_phase04_sub_child_cutover_backfill.py",
        )
        fake_bind = MagicMock()
        fake_session = MagicMock()
        session_factory = MagicMock(return_value=fake_session)
        fake_op = SimpleNamespace(
            add_column=MagicMock(),
            create_index=MagicMock(),
            alter_column=MagicMock(),
            drop_index=MagicMock(),
            drop_column=MagicMock(),
            get_bind=MagicMock(return_value=fake_bind),
            f=lambda value: value,
        )

        with patch.object(module, "op", fake_op), patch.object(
            module,
            "Session",
            session_factory,
        ), patch.object(module, "backfill_phase04_sub_child_cutover") as backfill_mock:
            module.upgrade()

        added_column = fake_op.add_column.call_args.args[1]
        self.assertEqual(added_column.name, "snapshot_version_id")
        fake_op.create_index.assert_called_once()
        fake_op.alter_column.assert_called_once()
        backfill_mock.assert_called_once_with(fake_session)
        fake_session.commit.assert_called_once_with()
        fake_session.rollback.assert_not_called()
        fake_session.close.assert_called_once_with()

    def test_upgrade_rolls_back_when_cutover_backfill_fails(self) -> None:
        module = _load_module(
            "phase04_sub_child_cutover_backfill_migration_failure",
            "migrations/versions/6c8d9e0f1a21_phase04_sub_child_cutover_backfill.py",
        )
        fake_session = MagicMock()
        session_factory = MagicMock(return_value=fake_session)
        fake_op = SimpleNamespace(
            add_column=MagicMock(),
            create_index=MagicMock(),
            alter_column=MagicMock(),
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
            "backfill_phase04_sub_child_cutover",
            side_effect=RuntimeError("boom"),
        ):
            with self.assertRaises(RuntimeError):
                module.upgrade()

        fake_session.rollback.assert_called_once_with()
        fake_session.commit.assert_not_called()
        fake_session.close.assert_called_once_with()
