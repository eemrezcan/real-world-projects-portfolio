from __future__ import annotations

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

import main  # noqa: F401

from app.crud import project as project_crud


class ProjectLineagePhase0101CrudTests(TestCase):
    def test_add_only_systems_to_project_binds_lineage_before_child_population(self) -> None:
        project_id = uuid4()
        system_variant_id = uuid4()
        db = MagicMock()
        project = SimpleNamespace(id=project_id)
        db.query.return_value.filter.return_value.first.return_value = project
        payload = [
            SimpleNamespace(
                system_variant_id=system_variant_id,
                variable_values=None,
                width_mm=1200,
                height_mm=1400,
                quantity=2,
            )
        ]

        with patch.object(project_crud, "assert_project_editable"), patch.object(
            project_crud,
            "_normalize_vars_and_dimensions",
            return_value=({}, 1200, 1400, 2),
        ), patch.object(
            project_crud,
            "_populate_project_system_children",
        ) as populate_mock, patch.object(
            project_crud,
            "bind_project_system_lineage",
        ) as bind_mock:
            result = project_crud.add_only_systems_to_project(
                db,
                project_id,
                payload,
                commit=False,
            )

        self.assertIs(result, project)
        bind_mock.assert_called_once()
        populate_mock.assert_called_once()
        self.assertEqual(bind_mock.call_args.kwargs["project_system"].system_variant_id, system_variant_id)

    def test_update_project_system_refreshes_lineage_binding(self) -> None:
        project_id = uuid4()
        project_system_id = uuid4()
        system_variant_id = uuid4()
        project_system = SimpleNamespace(
            id=project_system_id,
            project_id=project_id,
            system_variant_id=system_variant_id,
        )
        project = SimpleNamespace(id=project_id)
        db = MagicMock()
        db.query.return_value.filter.return_value.first.side_effect = [project_system, project]
        payload = SimpleNamespace(
            variable_values=None,
            width_mm=1000,
            height_mm=900,
            quantity=1,
            inclusion_config=None,
        )

        with patch.object(project_crud, "assert_project_editable"), patch.object(
            project_crud,
            "_normalize_vars_and_dimensions",
            return_value=({}, 1000, 900, 1),
        ), patch.object(
            project_crud,
            "_populate_project_system_children",
        ), patch.object(
            project_crud,
            "bind_project_system_lineage",
        ) as bind_mock:
            updated = project_crud.update_project_system(
                db,
                project_id,
                project_system_id,
                payload,
                commit=False,
            )

        self.assertIs(updated, project_system)
        bind_mock.assert_called_once_with(
            db,
            project_system=project_system,
            source_kind="local",
        )
