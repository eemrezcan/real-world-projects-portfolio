from __future__ import annotations

from datetime import datetime, timezone
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.services import project_approval
from app.services import project_pricing


class ProjectApprovalPhase0202ServiceTests(TestCase):
    def setUp(self) -> None:
        project_approval._RUNTIME_STATE_BACKEND = "database"
        project_approval._OBSERVABILITY_BACKEND = "memory"
        project_pricing._RETRY_COOLDOWN_BACKEND = "memory"
        project_approval.clear_project_approval_runtime_state()

    def tearDown(self) -> None:
        project_approval.clear_project_approval_runtime_state()
        project_approval._RUNTIME_STATE_BACKEND = "database"
        project_approval._OBSERVABILITY_BACKEND = "database"
        project_pricing._RETRY_COOLDOWN_BACKEND = "database"

    def test_retained_approval_survives_memory_clear_when_persisted_store_keeps_state(self) -> None:
        project_id = uuid4()
        actor_id = uuid4()
        db = MagicMock()
        persisted_approval_state: dict[str, object] = {}
        legacy_options = project_approval.LegacyApprovalOptions(priority="critical")

        def _set_approval_state(_db, *, project_id, approval_state, **_kwargs):
            persisted_approval_state[str(project_id)] = dict(approval_state) if approval_state is not None else None

        def _get_approval_state(_db, *, project_id):
            payload = persisted_approval_state.get(str(project_id))
            return dict(payload) if isinstance(payload, dict) else None

        with patch.object(
            project_approval.approval_runtime_crud,
            "set_approval_state",
            side_effect=_set_approval_state,
        ), patch.object(
            project_approval.approval_runtime_crud,
            "get_approval_state",
            side_effect=_get_approval_state,
        ):
            retained = project_approval._retain_pending_approval(
                db=db,
                project_id=project_id,
                actor_id=actor_id,
                client_request_id="req-persisted",
                legacy_options=legacy_options,
            )

            project_approval.clear_project_approval_runtime_state()
            restored = project_approval._get_pending_approval_with_db(project_id, db=db)

        self.assertEqual(retained.status, "FINAL_PRICE_REVALIDATION_RUNNING")
        self.assertIsNotNone(restored)
        self.assertEqual(restored.client_request_id, "req-persisted")
        self.assertEqual(restored.actor_id, actor_id)
        self.assertEqual(restored.legacy_options.priority, "critical")

    def test_claim_pending_approval_deserializes_persisted_lock_result(self) -> None:
        project_id = uuid4()
        actor_id = uuid4()
        db = MagicMock()
        serialized_state = project_approval._serialize_pending_approval_state(
            project_approval._PendingApprovalState(
                status="APPROVAL_COMMITTING",
                actor_id=actor_id,
                updated_at=datetime.now(timezone.utc),
                request_retained=True,
                client_request_id="req-lock",
            )
        )

        with patch.object(
            project_approval.approval_runtime_crud,
            "claim_processing_lock",
            return_value=serialized_state,
        ) as claim_mock:
            claimed = project_approval._claim_pending_approval_for_execution(
                db=db,
                project_id=project_id,
            )

        self.assertIsNotNone(claimed)
        self.assertEqual(claimed.status, "APPROVAL_COMMITTING")
        self.assertEqual(claimed.client_request_id, "req-lock")
        claim_mock.assert_called_once()

    def test_worker_commits_single_order_under_duplicate_pickups(self) -> None:
        project_id = uuid4()
        actor_id = uuid4()
        first_db = MagicMock()
        second_db = MagicMock()
        pending = project_approval._PendingApprovalState(
            status="APPROVAL_COMMITTING",
            actor_id=actor_id,
            updated_at=datetime.now(timezone.utc),
            request_retained=True,
            client_request_id="req-worker",
        )

        with patch.object(
            project_approval,
            "SessionLocal",
            side_effect=[first_db, second_db],
        ), patch.object(
            project_approval,
            "_claim_pending_approval_for_execution",
            side_effect=[pending, None],
        ), patch.object(
            project_approval,
            "_complete_retained_approval",
        ) as complete_mock:
            project_approval.worker_run_retained_approval(project_id=project_id)
            project_approval.worker_run_retained_approval(project_id=project_id)

        complete_mock.assert_called_once_with(
            first_db,
            project_id=project_id,
            pending_approval=pending,
        )
        first_db.close.assert_called_once()
        second_db.close.assert_called_once()
