from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4


REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_module(name: str, relative_path: str):
    path = REPO_ROOT / relative_path
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Could not load migration module: {relative_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class MigrationBackfillTests(TestCase):
    def test_phase01_upgrade_backfills_missing_lineage_rows_and_project_bindings(self) -> None:
        module = _load_module(
            "phase01_lineage_foundation_migration",
            "migrations/versions/1aa2bb3cc4dd_phase01_01_lineage_foundation.py",
        )
        active_variant_id = uuid4()
        inactive_variant_id = uuid4()
        existing_rows_result = MagicMock()
        existing_rows_result.all.return_value = []
        variant_rows = [
            SimpleNamespace(id=active_variant_id, is_active=True, is_deleted=False),
            SimpleNamespace(id=inactive_variant_id, is_active=False, is_deleted=False),
        ]
        fake_bind = MagicMock()
        fake_bind.execute.side_effect = [
            existing_rows_result,
            variant_rows,
            MagicMock(),
        ]
        fake_op = SimpleNamespace(
            create_table=MagicMock(),
            create_index=MagicMock(),
            add_column=MagicMock(),
            create_foreign_key=MagicMock(),
            bulk_insert=MagicMock(),
            alter_column=MagicMock(),
            drop_column=MagicMock(),
            drop_constraint=MagicMock(),
            drop_index=MagicMock(),
            drop_table=MagicMock(),
            get_bind=MagicMock(return_value=fake_bind),
            f=lambda value: value,
        )

        with patch.object(module, "op", fake_op):
            module.upgrade()

        inserted_rows = fake_op.bulk_insert.call_args.args[1]
        self.assertEqual(len(inserted_rows), 2)
        self.assertEqual(
            {row["legacy_system_variant_id"] for row in inserted_rows},
            {active_variant_id, inactive_variant_id},
        )
        inactive_row = next(
            row for row in inserted_rows if row["legacy_system_variant_id"] == inactive_variant_id
        )
        self.assertFalse(inactive_row["is_active"])
        self.assertEqual(inactive_row["lineage_status_reason"], "SYSTEM_VARIANT_INACTIVE")
        fake_op.alter_column.assert_called_once_with("project_system", "lineage_node_id", nullable=False)
        self.assertEqual(fake_bind.execute.call_count, 3)

    def test_phase04_upgrade_adds_reason_codes_and_runs_guardrail_backfill(self) -> None:
        module = _load_module(
            "phase04_observability_backfill_migration",
            "migrations/versions/5d3c7e1a9b20_phase04_01_observability_backfill.py",
        )
        fake_bind = MagicMock()
        fake_session = MagicMock()
        session_factory = MagicMock(return_value=fake_session)
        fake_op = SimpleNamespace(
            add_column=MagicMock(),
            drop_column=MagicMock(),
            get_bind=MagicMock(return_value=fake_bind),
        )

        with patch.object(module, "op", fake_op), patch.object(
            module,
            "Session",
            session_factory,
        ), patch.object(module, "backfill_release_guardrails") as backfill_mock:
            module.upgrade()

        session_factory.assert_called_once_with(bind=fake_bind)
        added_column = fake_op.add_column.call_args.args[1]
        self.assertEqual(added_column.name, "reason_codes")
        backfill_mock.assert_called_once_with(fake_session)
        fake_session.commit.assert_called_once_with()
        fake_session.rollback.assert_not_called()
        fake_session.close.assert_called_once_with()

    def test_phase04_upgrade_rolls_back_when_guardrail_backfill_fails(self) -> None:
        module = _load_module(
            "phase04_observability_backfill_migration_failure",
            "migrations/versions/5d3c7e1a9b20_phase04_01_observability_backfill.py",
        )
        fake_session = MagicMock()
        session_factory = MagicMock(return_value=fake_session)
        fake_op = SimpleNamespace(
            add_column=MagicMock(),
            drop_column=MagicMock(),
            get_bind=MagicMock(return_value=MagicMock()),
        )

        with patch.object(module, "op", fake_op), patch.object(
            module,
            "Session",
            session_factory,
        ), patch.object(
            module,
            "backfill_release_guardrails",
            side_effect=RuntimeError("boom"),
        ):
            with self.assertRaises(RuntimeError):
                module.upgrade()

        fake_session.rollback.assert_called_once_with()
        fake_session.commit.assert_not_called()
        fake_session.close.assert_called_once_with()

    def test_phase05_upgrade_adds_parent_authoring_column_and_runs_backfill(self) -> None:
        module = _load_module(
            "phase05_lineage_parent_authoring_migration",
            "migrations/versions/6a7b8c9d0e2f_phase05_lineage_parent_authoring.py",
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
        ), patch.object(module, "backfill_system_variant_parent_links") as backfill_mock:
            module.upgrade()

        added_column = fake_op.add_column.call_args.args[1]
        self.assertEqual(added_column.name, "parent_system_variant_id")
        fake_op.create_foreign_key.assert_called_once()
        self.assertTrue(fake_bind.execute.called)
        backfill_mock.assert_called_once_with(fake_session)
        fake_session.commit.assert_called_once_with()
        fake_session.close.assert_called_once_with()
