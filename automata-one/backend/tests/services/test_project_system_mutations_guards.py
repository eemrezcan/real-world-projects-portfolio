from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import HTTPException

from app.schemas.project import CartRowMutationWriteModel
from app.services import project_system_mutations


class ProjectSystemMutationGuardTests(unittest.TestCase):
    def test_update_project_system_rejects_lineage_reassignment(self) -> None:
        db = Mock()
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
        ), self.assertRaises(HTTPException) as ctx:
            project_system_mutations.apply_update_project_system_mutation(
                db,
                project_id=project_id,
                project_system_id=project_system_id,
                payload=CartRowMutationWriteModel(
                    row_id=str(project_system_id),
                    lineage_node_id=str(uuid4()),
                ),
                actor=SimpleNamespace(id=uuid4(), role="dealer"),
            )

        self.assertEqual(ctx.exception.status_code, 422)
        self.assertEqual(ctx.exception.detail["details"]["reason_code"], "LINEAGE_REPARENT_FORBIDDEN")

    def test_update_project_system_uses_existing_dimensions_and_mutated_fields_only(self) -> None:
        db = Mock()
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
            variable_values={"kanat": 2.0},
            inclusion_config={"preset": "full"},
        )
        actor = SimpleNamespace(id=uuid4(), role="dealer")

        with patch.object(
            project_system_mutations,
            "_load_project_system_row",
            return_value=current_row,
        ), patch.object(
            project_system_mutations,
            "update_project_system",
            return_value=current_row,
        ) as update_mock, patch.object(
            project_system_mutations,
            "apply_project_content_mutation_side_effects",
            return_value=None,
        ) as side_effect_mock:
            result = project_system_mutations.apply_update_project_system_mutation(
                db,
                project_id=project_id,
                project_system_id=project_system_id,
                payload=CartRowMutationWriteModel(
                    row_id=str(project_system_id),
                    quantity=3,
                    variable_values={"kanat": 4.0},
                ),
                actor=actor,
            )

        self.assertIs(result, current_row)
        passed_payload = update_mock.call_args.args[3]
        self.assertEqual(passed_payload.system_variant_id, current_row.system_variant_id)
        self.assertEqual(float(passed_payload.width_mm), 1200)
        self.assertEqual(float(passed_payload.height_mm), 1400)
        self.assertEqual(passed_payload.quantity, 3)
        self.assertEqual(passed_payload.variable_values, {"kanat": 4.0})
        self.assertEqual(getattr(passed_payload.inclusion_config, "preset", None), "full")
        side_effect_mock.assert_called_once_with(
            db,
            project_id=project_id,
            actor=actor,
        )

    def test_inherited_same_source_row_is_immutable(self) -> None:
        db = Mock()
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
            source_kind="inherited",
            same_source_group_id="grp:inherited:tpl-22",
        )

        with patch.object(
            project_system_mutations,
            "_load_project_system_row",
            return_value=current_row,
        ), self.assertRaises(HTTPException) as ctx:
            project_system_mutations.apply_update_project_system_mutation(
                db,
                project_id=project_id,
                project_system_id=project_system_id,
                payload=CartRowMutationWriteModel(
                    row_id=str(project_system_id),
                    quantity=2,
                ),
                actor=SimpleNamespace(id=uuid4(), role="dealer"),
            )

        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.detail["error_code"], "SAME_SOURCE_GROUP_LOCKED")
        self.assertEqual(
            ctx.exception.detail["details"]["same_source_group_id"],
            "grp:inherited:tpl-22",
        )

    def test_delete_inherited_row_fails_closed(self) -> None:
        db = Mock()
        project_id = uuid4()
        project_system_id = uuid4()
        current_row = SimpleNamespace(
            id=project_system_id,
            project_id=project_id,
            source_kind="inherited",
            same_source_group_id="",
        )

        with patch.object(
            project_system_mutations,
            "_load_project_system_row",
            return_value=current_row,
        ), self.assertRaises(HTTPException) as ctx:
            project_system_mutations.apply_delete_project_system_mutation(
                db,
                project_id=project_id,
                project_system_id=project_system_id,
                actor=SimpleNamespace(id=uuid4(), role="dealer"),
            )

        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.detail["error_code"], "LINEAGE_MUTATION_FORBIDDEN")


if __name__ == "__main__":
    unittest.main()
