from __future__ import annotations

from datetime import datetime, timezone
import unittest
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch
from uuid import uuid4

from fastapi import HTTPException

from app.crud import project_approval_runtime as runtime_crud
from app.services import template_lineage_impact
from app.services.lineage_resolution import LineageInvariantViolation


class TemplateLineageImpactTests(unittest.TestCase):
    def test_master_item_delete_is_blocked_when_template_bound(self) -> None:
        session = MagicMock()
        session.no_autoflush = nullcontext()

        query = MagicMock()
        query.filter.return_value = query
        query.scalar.return_value = 2
        session.query.return_value = query

        with self.assertRaises(LineageInvariantViolation) as ctx:
            template_lineage_impact.ensure_master_item_delete_allowed(
                session,
                item_type="profile",
                item_id=uuid4(),
            )

        self.assertEqual(ctx.exception.reason_code, "LINEAGE_PARENT_DELETE_FORBIDDEN")
        self.assertEqual(ctx.exception.details["child_count"], 2)
        self.assertTrue(ctx.exception.details["is_template_bound"])

    def test_collect_template_removal_impacts_reports_descendants(self) -> None:
        template_id = uuid4()
        system_variant_id = uuid4()
        project_id = uuid4()
        project_system_id = uuid4()

        session = MagicMock()
        session.no_autoflush = nullcontext()

        first_query = MagicMock()
        first_query.filter.return_value = first_query
        first_query.first.return_value = SimpleNamespace(
            id=template_id,
            system_variant_id=system_variant_id,
        )

        second_query = MagicMock()
        second_query.join.return_value = second_query
        second_query.filter.return_value = second_query
        second_query.distinct.return_value = second_query
        second_query.order_by.return_value = second_query
        second_query.all.return_value = [(project_id, project_system_id)]

        session.query.side_effect = [first_query, second_query]

        preview = template_lineage_impact.collect_template_removal_impacts(
            session,
            template_kind="profile",
            template_id=template_id,
        )

        self.assertIsNotNone(preview)
        assert preview is not None
        self.assertEqual(preview.template_id, template_id)
        self.assertEqual(preview.system_variant_id, system_variant_id)
        self.assertEqual(preview.reason_code, "TEMPLATE_REFERENCE_REMOVED")
        self.assertEqual(preview.impacted_descendant_count, 1)
        self.assertEqual(preview.impacted_rows[0].project_id, project_id)
        self.assertEqual(preview.impacted_rows[0].row_id, project_system_id)

    def test_preview_sub_child_impact_mints_confirmation_when_descendants_exist(self) -> None:
        service = template_lineage_impact.TemplateLineageImpactService(MagicMock())
        project_id = uuid4()
        lineage_node_id = uuid4()
        actor = SimpleNamespace(id=uuid4(), role="dealer")
        target_node = SimpleNamespace(id=lineage_node_id, parent_id=None, revision=4)

        with patch.object(service, "_ensure_project_access", return_value=SimpleNamespace(id=project_id)), patch.object(
            service,
            "_load_lineage_node",
            return_value=target_node,
        ), patch.object(service, "_assert_delete_allowed"), patch.object(
            service,
            "_assert_delete_preview_revision",
        ), patch.object(
            service,
            "_collect_delete_impacted_nodes",
            return_value=[
                template_lineage_impact.ImpactedNode(
                    lineage_node_id=uuid4(),
                    display_name="Branch A",
                    impact_reason_code="DESCENDANT_WILL_BE_REMOVED",
                    impact_scope="descendant",
                )
            ],
        ), patch.object(
            runtime_crud,
            "mint_impact_confirmation",
            return_value=runtime_crud.ImpactConfirmationRecord(
                confirmation_token="ict_token",
                impact_hash="sha256:test",
                confirmation_expires_at=datetime.now(timezone.utc),
                requires_confirmation=True,
                action="delete_sub_child",
                lineage_node_id=lineage_node_id,
                expected_revision=4,
                impacted_nodes=(
                    {
                        "lineage_node_id": str(lineage_node_id),
                        "display_name": "Branch A",
                        "impact_reason_code": "DESCENDANT_WILL_BE_REMOVED",
                        "impact_scope": "descendant",
                    },
                ),
            ),
        ), patch(
            "app.services.template_lineage_impact.project_approval_service.record_approval_audit"
        ), patch(
            "app.services.template_lineage_impact.project_approval_service.emit_approval_metric"
        ), patch(
            "app.services.template_lineage_impact.activity_service.record_lineage_cutover_event"
        ):
            response = service.preview_sub_child_impact(
                lineage_node_id=lineage_node_id,
                project_id=project_id,
                payload=SimpleNamespace(
                    action="delete_sub_child",
                    target_lineage_node_id=lineage_node_id,
                    include_descendants=True,
                    expected_revision=4,
                ),
                actor=actor,
            )

        self.assertTrue(response.requires_confirmation)
        self.assertEqual(response.confirmation_token, "ict_token")
        self.assertEqual(response.impacted_nodes[0].impact_reason_code, "DESCENDANT_WILL_BE_REMOVED")

    def test_delete_sub_child_with_confirmation_surfaces_expired_token(self) -> None:
        service = template_lineage_impact.TemplateLineageImpactService(Mock())
        project_id = uuid4()
        lineage_node_id = uuid4()
        actor = SimpleNamespace(id=uuid4(), role="dealer")
        target_node = SimpleNamespace(
            id=lineage_node_id,
            parent_id=None,
            revision=7,
            source_kind="local",
            resolution_state="active",
        )

        with patch.object(service, "_ensure_project_access", return_value=SimpleNamespace(id=project_id)), patch.object(
            service,
            "_load_lineage_node",
            return_value=target_node,
        ), patch.object(service, "_assert_delete_allowed"), patch.object(
            service,
            "_assert_delete_commit_revision",
        ), patch.object(
            service,
            "_collect_delete_impacted_nodes",
            return_value=[
                template_lineage_impact.ImpactedNode(
                    lineage_node_id=lineage_node_id,
                    display_name="Branch A",
                    impact_reason_code="SELECTED_LEAF_DELETED",
                    impact_scope="direct",
                )
            ],
        ), patch.object(
            runtime_crud,
            "consume_impact_confirmation",
            side_effect=HTTPException(
                status_code=409,
                detail={"error_code": "IMPACT_CONFIRMATION_EXPIRED"},
            ),
        ), patch(
            "app.services.template_lineage_impact.project_approval_service.record_approval_audit"
        ), patch(
            "app.services.template_lineage_impact.project_approval_service.emit_approval_metric"
        ), patch(
            "app.services.template_lineage_impact.activity_service.record_error_outcome_durable"
        ):
            with self.assertRaises(HTTPException) as ctx:
                service.delete_sub_child_with_confirmation(
                    sub_child_lineage_node_id=lineage_node_id,
                    project_id=project_id,
                    expected_parent_revision=7,
                    confirmation_token="ict_expired",
                    actor=actor,
                )

        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.detail["error_code"], "IMPACT_CONFIRMATION_EXPIRED")


if __name__ == "__main__":
    unittest.main()
