from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi import HTTPException

from app.crud import project_approval_runtime as runtime_crud
from app.services import template_lineage_impact


class LineageCutoverAuditTests(TestCase):
    def test_preview_response_emits_rollout_audit_metric_and_activity(self) -> None:
        service = template_lineage_impact.TemplateLineageImpactService(MagicMock())
        project_id = uuid4()
        lineage_node_id = uuid4()

        with patch.object(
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
        ) as audit_mock, patch(
            "app.services.template_lineage_impact.project_approval_service.emit_approval_metric"
        ) as metric_mock, patch(
            "app.services.template_lineage_impact.activity_service.record_lineage_cutover_event"
        ) as activity_mock, patch(
            "app.services.template_lineage_impact.logger.info"
        ) as logger_mock:
            response = service._preview_response(
                project_id=project_id,
                actor_id=uuid4(),
                confirmation_subject_id=lineage_node_id,
                action="delete_sub_child",
                target_lineage_node_id=lineage_node_id,
                expected_revision=4,
                impacted_nodes=[
                    template_lineage_impact.ImpactedNode(
                        lineage_node_id=lineage_node_id,
                        display_name="Branch A",
                        impact_reason_code="DESCENDANT_WILL_BE_REMOVED",
                        impact_scope="descendant",
                    )
                ],
                requires_confirmation=True,
            )

        self.assertTrue(response.requires_confirmation)
        audit_mock.assert_called_once()
        metric_mock.assert_called_once_with(
            event_name="lineage_impact_preview",
            outcome="confirmation_required",
            project_id=project_id,
            db=service.db,
        )
        activity_mock.assert_called_once()
        logger_mock.assert_called_once()

    def test_delete_failure_records_error_activity(self) -> None:
        db = MagicMock()
        service = template_lineage_impact.TemplateLineageImpactService(db)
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
                detail={
                    "error_code": "IMPACT_CONFIRMATION_EXPIRED",
                    "details": {"lineage_node_id": str(lineage_node_id)},
                },
            ),
        ), patch(
            "app.services.template_lineage_impact.project_approval_service.record_approval_audit"
        ) as audit_mock, patch(
            "app.services.template_lineage_impact.project_approval_service.emit_approval_metric"
        ) as metric_mock, patch(
            "app.services.template_lineage_impact.activity_service.record_error_outcome_durable"
        ) as activity_mock, patch(
            "app.services.template_lineage_impact.logger.info"
        ) as logger_mock:
            with self.assertRaises(HTTPException):
                service.delete_sub_child_with_confirmation(
                    sub_child_lineage_node_id=lineage_node_id,
                    project_id=project_id,
                    expected_parent_revision=7,
                    confirmation_token="ict_expired",
                    actor=actor,
                )

        audit_mock.assert_called_once()
        metric_mock.assert_called_once_with(
            event_name="lineage_impact_delete",
            outcome="failed",
            project_id=project_id,
            db=None,
        )
        activity_mock.assert_called_once()
        logger_mock.assert_called_once()
