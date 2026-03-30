from __future__ import annotations

from contextlib import nullcontext
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from app.services import project_pricing_hooks


class ProjectPricingHooksRevisionTests(unittest.TestCase):
    def test_mark_project_content_changed_marks_stale_and_bumps_revision(self) -> None:
        project = SimpleNamespace(
            id=uuid4(),
            is_teklif=True,
            price_stale=False,
            cart_revision=4,
        )
        db = Mock()
        db.query.return_value.filter.return_value.all.return_value = [project]

        changed = project_pricing_hooks.mark_project_content_changed(
            db,
            project_id=project.id,
            commit=False,
        )

        self.assertTrue(changed)
        self.assertTrue(project.price_stale)
        self.assertEqual(project.cart_revision, 5)
        db.flush.assert_called_once()

    def test_mark_impacted_rows_stale_applies_reason_codes_and_bumps_once(self) -> None:
        project_id = uuid4()
        lineage_node_id = uuid4()
        project = SimpleNamespace(id=project_id, is_teklif=True, price_stale=False, cart_revision=8)
        system_row = SimpleNamespace(
            id=uuid4(),
            project_id=project_id,
            lineage_node_id=lineage_node_id,
            effective_cart_selection_target_lineage_node_id=lineage_node_id,
            resolution_state="active",
            invalidation_reason_code=None,
        )
        product_row = SimpleNamespace(
            id=uuid4(),
            project_id=project_id,
            provenance_lineage_node_id=lineage_node_id,
            is_active=True,
            resolution_state="active",
            invalidation_reason_code=None,
        )
        db = Mock()

        project_query = Mock()
        project_query.filter.return_value.first.return_value = project
        project_system_query = Mock()
        project_system_query.filter.return_value.all.return_value = [system_row]
        child_update_query = Mock()
        child_update_query.filter.return_value.update.return_value = 1
        project_product_query = Mock()
        project_product_query.filter.return_value.all.return_value = [product_row]
        db.query.side_effect = [
            project_query,
            project_system_query,
            child_update_query,
            child_update_query,
            child_update_query,
            child_update_query,
            project_product_query,
        ]

        with patch.object(
            project_pricing_hooks.project_pricing,
            "suspend_price_stale_tracking",
            return_value=nullcontext(),
        ), patch.object(
            project_pricing_hooks,
            "_touch_impacted_projects",
            return_value=1,
        ) as touch_mock:
            result = project_pricing_hooks.mark_impacted_rows_stale(
                db=db,
                project_id=project_id,
                impacted_nodes=[
                    SimpleNamespace(
                        lineage_node_id=lineage_node_id,
                        impact_reason_code="SELECTED_LEAF_DELETED",
                    )
                ],
                actor=None,
                commit=False,
            )

        self.assertEqual(result["project_system_rows"], 1)
        self.assertEqual(result["project_product_rows"], 1)
        self.assertEqual(system_row.invalidation_reason_code, "SELECTED_LEAF_DELETED")
        self.assertEqual(product_row.invalidation_reason_code, "SELECTED_LEAF_DELETED")
        touch_mock.assert_called_once_with(db, project_ids=[project_id])
        db.flush.assert_called_once()


if __name__ == "__main__":
    unittest.main()
