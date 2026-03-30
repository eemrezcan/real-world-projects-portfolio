from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from app.schemas.project import CartRowMutationWriteModel
from app.services import project_system_mutations


class ProjectSystemMutationServiceTests(unittest.TestCase):
    def test_add_project_systems_commits_after_side_effects(self) -> None:
        db = Mock()
        project = SimpleNamespace(id=uuid4())
        actor = SimpleNamespace(id=uuid4(), role="dealer")
        systems = [SimpleNamespace(system_variant_id=uuid4())]

        with patch.object(
            project_system_mutations,
            "add_only_systems_to_project",
            return_value=project,
        ) as add_mock, patch.object(
            project_system_mutations,
            "apply_project_content_mutation_side_effects",
            return_value=None,
        ) as side_effect_mock:
            result = project_system_mutations.apply_add_project_systems_mutation(
                db,
                project_id=project.id,
                systems=systems,
                actor=actor,
                enforce_editable=False,
            )

        self.assertIs(result, project)
        add_mock.assert_called_once_with(
            db,
            project.id,
            systems,
            commit=False,
            enforce_editable=False,
        )
        side_effect_mock.assert_called_once_with(
            db,
            project_id=project.id,
            actor=actor,
        )
        db.commit.assert_called_once()
        db.refresh.assert_called_once_with(project)
        db.rollback.assert_not_called()

    def test_update_project_system_rolls_back_on_failure(self) -> None:
        db = Mock()
        actor = SimpleNamespace(id=uuid4(), role="admin")
        project_id = uuid4()
        project_system_id = uuid4()
        current_row = SimpleNamespace(
            id=project_system_id,
            project_id=project_id,
            lineage_node_id=uuid4(),
            system_variant_id=uuid4(),
            width_mm=1200,
            height_mm=1400,
            quantity=1,
            variable_values={},
            inclusion_config=None,
        )

        with patch.object(
            project_system_mutations,
            "_load_project_system_row",
            return_value=current_row,
        ), patch.object(
            project_system_mutations,
            "update_project_system",
            side_effect=ValueError("boom"),
        ):
            with self.assertRaises(ValueError):
                project_system_mutations.apply_update_project_system_mutation(
                    db,
                    project_id=project_id,
                    project_system_id=project_system_id,
                    payload=CartRowMutationWriteModel(
                        row_id=str(project_system_id),
                        quantity=2,
                    ),
                    actor=actor,
                )

        db.rollback.assert_called_once()
        db.commit.assert_not_called()


if __name__ == "__main__":
    unittest.main()
