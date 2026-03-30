from __future__ import annotations

from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from fastapi import HTTPException

from app.schemas.project_approval import ProjectApplyLeafRequest, ProjectImpactPreviewRequest
from app.services import project_approval
from app.services import project_pricing
from app.services import template_lineage_impact


class ProjectLineageApplyServiceTests(TestCase):
    def setUp(self) -> None:
        project_approval._RUNTIME_STATE_BACKEND = "memory"
        project_approval._OBSERVABILITY_BACKEND = "memory"
        project_pricing._RETRY_COOLDOWN_BACKEND = "memory"
        project_approval.clear_project_approval_runtime_state()

    def tearDown(self) -> None:
        project_approval.clear_project_approval_runtime_state()
        project_approval._RUNTIME_STATE_BACKEND = "database"
        project_approval._OBSERVABILITY_BACKEND = "database"
        project_pricing._RETRY_COOLDOWN_BACKEND = "database"

    def test_preview_application_persists_freshness_token(self) -> None:
        project_id = uuid4()
        lineage_node_id = uuid4()
        payload = ProjectImpactPreviewRequest(
            system_variant_id=uuid4(),
            lineage_node_id=lineage_node_id,
            lineage_revision=8,
            effective_payload_digest="sha256:deadbeef",
            quantity=2,
        )
        service = project_approval.ProjectLineageApplyService(MagicMock())
        impact_preview = SimpleNamespace(
            project=SimpleNamespace(id=project_id),
            pricing_delta={"grand_total_delta": 25.0},
            conflicts=(),
            requires_confirmation=False,
        )

        with patch.object(
            project_approval.LineageResolutionService,
            "resolve_effective_leaf",
            return_value=SimpleNamespace(
                lineage_revision=8,
                effective_payload_digest="sha256:deadbeef",
            ),
        ), patch.object(
            project_approval.ProjectLineageApplyService,
            "_impact_service",
            return_value=MagicMock(
                preview_lineage_leaf_application=MagicMock(return_value=impact_preview)
            ),
        ):
            result = service.preview_application(
                project_id=project_id,
                payload=payload,
                actor=SimpleNamespace(id=uuid4(), role="dealer"),
            )

        self.assertEqual(result.project_id, project_id)
        self.assertTrue(result.freshness_token.startswith("lf_"))
        self.assertIsNone(result.impact_confirmation_token)
        stored = project_approval._get_lineage_preview_token_state_with_db(project_id)
        self.assertIsNotNone(stored)
        self.assertEqual(stored["lineage_node_id"], lineage_node_id)
        self.assertEqual(stored["freshness_token"], result.freshness_token)
        self.assertFalse(stored["token_consumed"])

    def test_preview_application_issues_confirmation_token_when_conflicts_exist(self) -> None:
        project_id = uuid4()
        lineage_node_id = uuid4()
        payload = ProjectImpactPreviewRequest(
            system_variant_id=uuid4(),
            lineage_node_id=lineage_node_id,
            lineage_revision=9,
            effective_payload_digest="sha256:feedface",
            quantity=1,
        )
        service = project_approval.ProjectLineageApplyService(MagicMock())
        impact_preview = SimpleNamespace(
            project=SimpleNamespace(id=project_id),
            pricing_delta={"grand_total_delta": 12.5},
            conflicts=(
                {
                    "code": "PROJECT_SELECTION_REPLACED",
                    "project_system_id": str(uuid4()),
                },
            ),
            requires_confirmation=True,
        )

        with patch.object(
            project_approval.LineageResolutionService,
            "resolve_effective_leaf",
            return_value=SimpleNamespace(
                lineage_revision=9,
                effective_payload_digest="sha256:feedface",
            ),
        ), patch.object(
            project_approval.ProjectLineageApplyService,
            "_impact_service",
            return_value=MagicMock(
                preview_lineage_leaf_application=MagicMock(return_value=impact_preview)
            ),
        ):
            result = service.preview_application(
                project_id=project_id,
                payload=payload,
                actor=SimpleNamespace(id=uuid4(), role="dealer"),
            )

        self.assertTrue(result.impact_confirmation_token.startswith("lic_"))
        stored = project_approval._get_lineage_preview_token_state_with_db(project_id)
        self.assertEqual(stored["impact_confirmation_token"], result.impact_confirmation_token)

    def test_preview_application_rejects_stale_digest(self) -> None:
        project_id = uuid4()
        payload = ProjectImpactPreviewRequest(
            system_variant_id=uuid4(),
            lineage_node_id=uuid4(),
            lineage_revision=5,
            effective_payload_digest="sha256:deadbeef",
            quantity=1,
        )
        service = project_approval.ProjectLineageApplyService(MagicMock())

        with patch.object(
            project_approval.LineageResolutionService,
            "resolve_effective_leaf",
            return_value=SimpleNamespace(
                lineage_revision=5,
                effective_payload_digest="sha256:actual1234",
            ),
        ):
            with self.assertRaises(project_approval.ProjectLineageApplyContractError) as ctx:
                service.preview_application(
                    project_id=project_id,
                    payload=payload,
                    actor=SimpleNamespace(id=uuid4(), role="dealer"),
                )

        self.assertEqual(ctx.exception.status_code, 412)
        self.assertEqual(ctx.exception.code, "EFFECTIVE_RESOLUTION_STALE")
        self.assertIsNone(project_approval._get_lineage_preview_token_state_with_db(project_id))

    def test_preview_application_logs_stale_digest_event(self) -> None:
        project_id = uuid4()
        payload = ProjectImpactPreviewRequest(
            system_variant_id=uuid4(),
            lineage_node_id=uuid4(),
            lineage_revision=5,
            effective_payload_digest="sha256:deadbeef",
            quantity=1,
        )
        service = project_approval.ProjectLineageApplyService(MagicMock())

        with patch.object(
            project_approval.LineageResolutionService,
            "resolve_effective_leaf",
            return_value=SimpleNamespace(
                lineage_revision=5,
                effective_payload_digest="sha256:actual1234",
            ),
        ), patch.object(project_approval.logger, "info") as logger_mock:
            with self.assertRaises(project_approval.ProjectLineageApplyContractError):
                service.preview_application(
                    project_id=project_id,
                    payload=payload,
                    actor=SimpleNamespace(id=uuid4(), role="dealer"),
                )

        logger_mock.assert_called_once()
        self.assertEqual(logger_mock.call_args.args[0], "project_lineage_apply_event")

    def test_apply_requires_confirmation_token_when_preview_reported_conflicts(self) -> None:
        project_id = uuid4()
        lineage_node_id = uuid4()
        token_state = project_approval._issue_lineage_preview_tokens_with_db(
            project_id=project_id,
            lineage_node_id=lineage_node_id,
            requires_confirmation=True,
        )
        payload = ProjectApplyLeafRequest(
            system_variant_id=uuid4(),
            lineage_node_id=lineage_node_id,
            lineage_revision=8,
            effective_payload_digest="sha256:deadbeef",
            freshness_token=str(token_state["freshness_token"]),
            impact_confirmation_token=None,
            application_mode="sellable_product",
        )
        service = project_approval.ProjectLineageApplyService(MagicMock())

        with patch.object(
            project_approval.ProjectLineageApplyService,
            "_ensure_project_access",
            return_value=SimpleNamespace(
                id=project_id,
                created_by=uuid4(),
                cart_revision=3,
                price_stale=False,
            ),
        ), patch.object(
            project_approval.LineageResolutionService,
            "resolve_effective_leaf",
            return_value=SimpleNamespace(
                lineage_revision=8,
                effective_payload_digest="sha256:deadbeef",
                resolved_leaf=SimpleNamespace(lineage_path=[uuid4(), lineage_node_id]),
            ),
        ):
            with self.assertRaises(project_approval.ProjectLineageApplyContractError) as ctx:
                service.apply_leaf(
                    project_id=project_id,
                    payload=payload,
                    idempotency_key="idem-confirm-1",
                    actor=SimpleNamespace(id=uuid4(), role="dealer"),
                )

        self.assertEqual(ctx.exception.status_code, 428)
        self.assertEqual(ctx.exception.code, "IMPACT_CONFIRMATION_REQUIRED")

    def test_apply_returns_idempotent_replay_for_same_key(self) -> None:
        project_id = uuid4()
        lineage_node_id = uuid4()
        project_system_id = uuid4()
        token_state = project_approval._issue_lineage_preview_tokens_with_db(
            project_id=project_id,
            lineage_node_id=lineage_node_id,
            requires_confirmation=False,
        )
        payload = ProjectApplyLeafRequest(
            system_variant_id=uuid4(),
            lineage_node_id=lineage_node_id,
            lineage_revision=9,
            effective_payload_digest="sha256:feedface",
            freshness_token=str(token_state["freshness_token"]),
            impact_confirmation_token=None,
            application_mode="sellable_product",
        )
        service = project_approval.ProjectLineageApplyService(MagicMock())

        with patch.object(
            project_approval.ProjectLineageApplyService,
            "_ensure_project_access",
            return_value=SimpleNamespace(
                id=project_id,
                created_by=uuid4(),
                cart_revision=6,
                price_stale=False,
            ),
        ), patch.object(
            project_approval.LineageResolutionService,
            "resolve_effective_leaf",
            return_value=SimpleNamespace(
                lineage_revision=9,
                effective_payload_digest="sha256:feedface",
                resolved_leaf=SimpleNamespace(lineage_path=[uuid4(), lineage_node_id]),
            ),
        ), patch.object(
            project_approval.ProjectLineageApplyService,
            "_persist_project_selection",
            return_value=SimpleNamespace(
                id=project_system_id,
                lineage_node_id=lineage_node_id,
            ),
        ) as persist_mock, patch.object(
            project_approval.ProjectLineageApplyService,
            "_mark_pricing_state_dirty",
            return_value=None,
        ):
            first = service.apply_leaf(
                project_id=project_id,
                payload=payload,
                idempotency_key="idem-apply-1",
                actor=SimpleNamespace(id=uuid4(), role="dealer"),
            )
            second = service.apply_leaf(
                project_id=project_id,
                payload=payload,
                idempotency_key="idem-apply-1",
                actor=SimpleNamespace(id=uuid4(), role="dealer"),
            )

        self.assertEqual(first.status, "applied")
        self.assertEqual(second.status, "idempotent_replay")
        self.assertEqual(second.application_id, first.application_id)
        self.assertEqual(second.project_sellable_product_id, first.project_sellable_product_id)
        persist_mock.assert_called_once()

    def test_apply_logs_idempotent_replay_event(self) -> None:
        project_id = uuid4()
        lineage_node_id = uuid4()
        project_system_id = uuid4()
        token_state = project_approval._issue_lineage_preview_tokens_with_db(
            project_id=project_id,
            lineage_node_id=lineage_node_id,
            requires_confirmation=False,
        )
        payload = ProjectApplyLeafRequest(
            system_variant_id=uuid4(),
            lineage_node_id=lineage_node_id,
            lineage_revision=9,
            effective_payload_digest="sha256:feedface",
            freshness_token=str(token_state["freshness_token"]),
            impact_confirmation_token=None,
            application_mode="sellable_product",
        )
        service = project_approval.ProjectLineageApplyService(MagicMock())

        with patch.object(
            project_approval.ProjectLineageApplyService,
            "_ensure_project_access",
            return_value=SimpleNamespace(
                id=project_id,
                created_by=uuid4(),
                cart_revision=6,
                price_stale=False,
            ),
        ), patch.object(
            project_approval.LineageResolutionService,
            "resolve_effective_leaf",
            return_value=SimpleNamespace(
                lineage_revision=9,
                effective_payload_digest="sha256:feedface",
                resolved_leaf=SimpleNamespace(lineage_path=[uuid4(), lineage_node_id]),
            ),
        ), patch.object(
            project_approval.ProjectLineageApplyService,
            "_persist_project_selection",
            return_value=SimpleNamespace(
                id=project_system_id,
                lineage_node_id=lineage_node_id,
            ),
        ), patch.object(
            project_approval.ProjectLineageApplyService,
            "_mark_pricing_state_dirty",
            return_value=None,
        ), patch.object(project_approval.logger, "info") as logger_mock:
            service.apply_leaf(
                project_id=project_id,
                payload=payload,
                idempotency_key="idem-apply-2",
                actor=SimpleNamespace(id=uuid4(), role="dealer"),
            )
            service.apply_leaf(
                project_id=project_id,
                payload=payload,
                idempotency_key="idem-apply-2",
                actor=SimpleNamespace(id=uuid4(), role="dealer"),
            )

        self.assertEqual(logger_mock.call_args.args[0], "project_lineage_apply_event")

    def test_apply_logs_impact_confirmation_required_event(self) -> None:
        project_id = uuid4()
        lineage_node_id = uuid4()
        token_state = project_approval._issue_lineage_preview_tokens_with_db(
            project_id=project_id,
            lineage_node_id=lineage_node_id,
            requires_confirmation=True,
        )
        payload = ProjectApplyLeafRequest(
            system_variant_id=uuid4(),
            lineage_node_id=lineage_node_id,
            lineage_revision=8,
            effective_payload_digest="sha256:deadbeef",
            freshness_token=str(token_state["freshness_token"]),
            impact_confirmation_token=None,
            application_mode="sellable_product",
        )
        service = project_approval.ProjectLineageApplyService(MagicMock())

        with patch.object(
            project_approval.ProjectLineageApplyService,
            "_ensure_project_access",
            return_value=SimpleNamespace(
                id=project_id,
                created_by=uuid4(),
                cart_revision=3,
                price_stale=False,
            ),
        ), patch.object(
            project_approval.LineageResolutionService,
            "resolve_effective_leaf",
            return_value=SimpleNamespace(
                lineage_revision=8,
                effective_payload_digest="sha256:deadbeef",
                resolved_leaf=SimpleNamespace(lineage_path=[uuid4(), lineage_node_id]),
            ),
        ), patch.object(project_approval.logger, "info") as logger_mock:
            with self.assertRaises(project_approval.ProjectLineageApplyContractError):
                service.apply_leaf(
                    project_id=project_id,
                    payload=payload,
                    idempotency_key="idem-confirm-2",
                    actor=SimpleNamespace(id=uuid4(), role="dealer"),
                )

        self.assertEqual(logger_mock.call_args.args[0], "project_lineage_apply_event")

    def test_mark_pricing_state_dirty_marks_snapshot_and_project(self) -> None:
        project_id = uuid4()
        actor_id = uuid4()
        snapshot = SimpleNamespace(
            recompute_state=None,
            invalidation_reason_code=None,
            source_lineage_revision=None,
        )
        project = SimpleNamespace(
            id=project_id,
            created_by=actor_id,
            cart_revision=4,
            price_stale=False,
        )
        payload = ProjectApplyLeafRequest(
            system_variant_id=uuid4(),
            lineage_node_id=uuid4(),
            lineage_revision=11,
            effective_payload_digest="sha256:deadbeef",
            freshness_token="lf_12345678",
            impact_confirmation_token=None,
            application_mode="sellable_product",
        )
        db = MagicMock()
        db.info = {}
        service = project_approval.ProjectLineageApplyService(db)

        with patch.object(
            project_approval,
            "get_latest_pricing_snapshot",
            return_value=snapshot,
        ):
            result = service._mark_pricing_state_dirty(
                project=project,
                payload=payload,
                actor=SimpleNamespace(id=actor_id),
            )

        self.assertIs(result, snapshot)
        self.assertTrue(project.price_stale)
        self.assertEqual(project.cart_revision, 5)
        self.assertEqual(snapshot.recompute_state, "pending_recompute")
        self.assertEqual(snapshot.invalidation_reason_code, "LINEAGE_APPLY_PENDING")
        self.assertEqual(snapshot.source_lineage_revision, 11)
        db.flush.assert_called_once()


class TemplateLineageImpactPreviewTests(TestCase):
    def test_preview_lineage_leaf_application_rejects_missing_apply_target(self) -> None:
        project_id = uuid4()
        actor_id = uuid4()
        payload = ProjectImpactPreviewRequest(
            system_variant_id=uuid4(),
            lineage_node_id=uuid4(),
            lineage_revision=7,
            effective_payload_digest="sha256:abc123ef",
            quantity=1,
        )
        project = SimpleNamespace(
            id=project_id,
            created_by=actor_id,
            is_teklif=True,
        )
        db = MagicMock()
        db.query.return_value.filter.return_value.all.return_value = []
        service = template_lineage_impact.TemplateLineageImpactService(db)

        with patch.object(
            template_lineage_impact,
            "get_project",
            return_value=project,
        ), patch.object(
            template_lineage_impact.TemplateLineageImpactService,
            "_record_impact_observability",
        ):
            with self.assertRaises(HTTPException) as ctx:
                service.preview_lineage_leaf_application(
                    project_id=project_id,
                    payload=payload,
                    canonical_leaf=SimpleNamespace(
                        effective={"pricing_inputs": {}},
                        effective_payload_digest="sha256:abc123ef",
                    ),
                    actor=SimpleNamespace(id=actor_id, role="dealer"),
                )

        self.assertEqual(getattr(ctx.exception, "status_code", None), 404)

    def test_preview_lineage_leaf_application_builds_conflict_and_pricing_delta(self) -> None:
        project_id = uuid4()
        actor_id = uuid4()
        requested_lineage_node_id = uuid4()
        existing_lineage_node_id = uuid4()
        payload = ProjectImpactPreviewRequest(
            system_variant_id=uuid4(),
            lineage_node_id=requested_lineage_node_id,
            lineage_revision=7,
            effective_payload_digest="sha256:abc123ef",
            quantity=2,
        )
        project = SimpleNamespace(
            id=project_id,
            created_by=actor_id,
            is_teklif=True,
        )
        db = MagicMock()
        db.query.return_value.filter.return_value.all.return_value = [
            SimpleNamespace(
                id=uuid4(),
                effective_cart_selection_target_lineage_node_id=existing_lineage_node_id,
                lineage_node_id=existing_lineage_node_id,
                pinned_lineage_revision=3,
                effective_payload_digest="sha256:old0000",
                resolution_state="active",
            )
        ]
        service = template_lineage_impact.TemplateLineageImpactService(db)

        with patch.object(
            template_lineage_impact,
            "get_project",
            return_value=project,
        ), patch.object(
            template_lineage_impact.TemplateLineageImpactService,
            "_record_impact_observability",
        ):
            result = service.preview_lineage_leaf_application(
                project_id=project_id,
                payload=payload,
                canonical_leaf=SimpleNamespace(
                    effective={
                        "pricing_inputs": {
                            "unit_price_try": 12.5,
                        }
                    },
                    effective_payload_digest="sha256:abc123ef",
                ),
                actor=SimpleNamespace(id=actor_id, role="dealer"),
            )

        self.assertTrue(result.requires_confirmation)
        self.assertEqual(result.pricing_delta["grand_total_delta"], 25.0)
        self.assertEqual(result.conflicts[0]["code"], "PROJECT_SELECTION_REPLACED")
