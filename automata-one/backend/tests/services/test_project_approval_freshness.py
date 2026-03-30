from __future__ import annotations

from types import SimpleNamespace
from unittest import TestCase
from uuid import uuid4

from app.services import project_approval
from app.services import project_pricing


class ProjectApprovalFreshnessTests(TestCase):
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

    def test_freshness_token_is_single_use(self) -> None:
        project = SimpleNamespace(
            id=uuid4(),
            is_teklif=True,
            price_stale=False,
            cart_revision=18,
        )
        context = project_approval.get_project_approval_context(
            None,
            project=project,
            actor_id=uuid4(),
            viewer_role="dealer",
        )

        project_approval._consume_freshness_token_with_db(
            project_id=project.id,
            token=context.freshness_token,
            cart_revision=context.cart_revision,
        )

        with self.assertRaises(project_approval.ProjectApprovalContractError) as ctx:
            project_approval._consume_freshness_token_with_db(
                project_id=project.id,
                token=context.freshness_token,
                cart_revision=context.cart_revision,
            )

        self.assertEqual(ctx.exception.code, "APPROVAL_CONTEXT_EXPIRED")
