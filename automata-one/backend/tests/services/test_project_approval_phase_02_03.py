from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.services import project_approval
from app.services import project_pricing


class ProjectApprovalPhase0203ServiceTests(TestCase):
    def setUp(self) -> None:
        project_approval._OBSERVABILITY_BACKEND = "database"
        project_approval._RUNTIME_STATE_BACKEND = "memory"
        project_pricing._RETRY_COOLDOWN_BACKEND = "database"
        project_approval.clear_project_approval_runtime_state()

    def tearDown(self) -> None:
        project_approval.clear_project_approval_runtime_state()
        project_approval._OBSERVABILITY_BACKEND = "database"
        project_approval._RUNTIME_STATE_BACKEND = "database"
        project_pricing._RETRY_COOLDOWN_BACKEND = "database"

    def test_shared_cooldown_blocks_cross_worker_retry_storm(self) -> None:
        project_id = uuid4()
        actor_id = uuid4()
        shared_store: dict[tuple[str, str], datetime] = {}
        db_writer = MagicMock()
        db_reader = MagicMock()
        now = datetime.now(timezone.utc)

        def _upsert_retry(_db, *, project_id, actor_id, requested_at):
            shared_store[(str(project_id), str(actor_id))] = requested_at

        def _get_retry(_db, *, project_id, actor_id):
            return shared_store.get((str(project_id), str(actor_id)))

        with patch.object(
            project_pricing.approval_observability_crud,
            "upsert_retry_cooldown_request",
            side_effect=_upsert_retry,
        ), patch.object(
            project_pricing.approval_observability_crud,
            "get_retry_cooldown_requested_at",
            side_effect=_get_retry,
        ):
            project_pricing.record_retry_cooldown_request(
                project_id=project_id,
                actor_id=actor_id,
                requested_at=now,
                db=db_writer,
            )
            with self.assertRaises(project_pricing.RetryCooldownError) as ctx:
                project_pricing.enforce_retry_cooldown(
                    project_id=project_id,
                    actor_id=actor_id,
                    now=now + timedelta(seconds=1),
                    db=db_reader,
                )

        self.assertGreaterEqual(ctx.exception.remaining_seconds, 1)

    def test_metrics_and_audit_are_emitted_to_central_sink_for_pending_and_terminal_outcomes(self) -> None:
        metrics_store: dict[str, int] = {}
        audit_store: list[SimpleNamespace] = []
        db = MagicMock()
        project_id = uuid4()
        actor_id = uuid4()

        def _increment_metric(_db, *, metric_name, outcome, project_id=None, **_kwargs):
            key = f"{metric_name}:{outcome}"
            metrics_store[key] = metrics_store.get(key, 0) + 1
            return SimpleNamespace(count=metrics_store[key])

        def _create_audit(_db, *, project_id, actor_id, action, outcome, details=None, **_kwargs):
            row = SimpleNamespace(
                created_at=datetime.now(timezone.utc),
                project_id=project_id,
                actor_id=actor_id,
                action=action,
                outcome=outcome,
                details=details or {},
            )
            audit_store.append(row)
            return row

        with patch.object(
            project_approval.approval_observability_crud,
            "increment_metric_counter",
            side_effect=_increment_metric,
        ), patch.object(
            project_approval.approval_observability_crud,
            "create_audit_event",
            side_effect=_create_audit,
        ), patch.object(
            project_approval.approval_observability_crud,
            "get_metric_snapshot",
            side_effect=lambda _db: dict(metrics_store),
        ), patch.object(
            project_approval.approval_observability_crud,
            "list_audit_events",
            side_effect=lambda _db, project_id=None: [
                row for row in audit_store if project_id is None or row.project_id == project_id
            ],
        ):
            project_approval.record_approval_audit(
                db=db,
                project_id=project_id,
                actor_id=actor_id,
                action="approval_pending_retained",
                outcome="final_revalidation_started",
                details={"trigger": "ON_APPROVAL"},
            )
            project_approval.emit_approval_metric(
                db=db,
                event_name="approval_pending_retained",
                outcome="final_revalidation_started",
                project_id=project_id,
            )
            project_approval.record_approval_audit(
                db=db,
                project_id=project_id,
                actor_id=actor_id,
                action="approval_completed",
                outcome="approved",
                details={"idempotent_reuse": False},
            )
            project_approval.emit_approval_metric(
                db=db,
                event_name="approval_completed",
                outcome="approved",
                project_id=project_id,
            )

            metrics = project_approval.get_approval_metrics_snapshot(db=db)
            audits = project_approval.get_approval_audit_events(project_id=project_id, db=db)

        self.assertEqual(metrics["approval_pending_retained:final_revalidation_started"], 1)
        self.assertEqual(metrics["approval_completed:approved"], 1)
        self.assertEqual(audits[0]["action"], "approval_pending_retained")
        self.assertEqual(audits[-1]["outcome"], "approved")

    def test_legacy_put_traffic_metric_can_drive_cleanup_gate(self) -> None:
        db = MagicMock()
        with patch.object(
            project_approval.approval_observability_crud,
            "get_metric_snapshot",
            return_value={
                "legacy_put:delegated": 2,
                "approval_worker_pickup:deduped": 0,
                "approval_failed:price_sync_failed": 0,
                "price_sync:failed": 0,
            },
        ), patch.object(
            project_approval.approval_runtime_crud,
            "list_runtime_rows",
            return_value=[],
        ):
            summary = project_approval.get_approval_rollout_summary(
                db,
                legacy_put_cleanup_max_traffic=0,
            )

        self.assertFalse(summary["cleanup_gate_ready"])
        self.assertEqual(summary["legacy_put_traffic_count"], 2)
        self.assertIn("legacy_put_traffic", summary["alerts"])
