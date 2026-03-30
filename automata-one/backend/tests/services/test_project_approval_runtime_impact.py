from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import unittest
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from fastapi import HTTPException

from app.crud import project_approval_runtime as runtime_crud


class ProjectApprovalRuntimeImpactTests(TestCase):
    def test_issue_and_consume_lineage_preview_tokens(self) -> None:
        project_id = uuid4()
        lineage_node_id = uuid4()
        row = SimpleNamespace(
            sync_state=None,
            approval_state=None,
            lineage_node_id=None,
            freshness_token=None,
            impact_confirmation_token=None,
            token_consumed=False,
            expires_at=None,
        )
        db = Mock()
        now = datetime.now(timezone.utc)

        with patch.object(runtime_crud, "get_or_create_runtime_row", return_value=row):
            issued = runtime_crud.issue_lineage_preview_tokens(
                db,
                project_id=project_id,
                lineage_node_id=lineage_node_id,
                requires_confirmation=True,
                observed_at=now,
            )

        self.assertTrue(issued.freshness_token.startswith("lf_"))
        self.assertTrue(issued.impact_confirmation_token.startswith("lic_"))
        self.assertEqual(row.lineage_node_id, lineage_node_id)

        with patch.object(runtime_crud, "get_runtime_row", return_value=row):
            consumed = runtime_crud.consume_lineage_preview_tokens(
                db,
                project_id=project_id,
                lineage_node_id=lineage_node_id,
                freshness_token=issued.freshness_token,
                impact_confirmation_token=issued.impact_confirmation_token,
                observed_at=now + timedelta(seconds=5),
            )

        self.assertTrue(consumed["token_consumed"])

    def test_store_and_load_lineage_apply_replay(self) -> None:
        project_id = uuid4()
        row = SimpleNamespace(sync_state=None, approval_state=None)
        db = Mock()
        now = datetime.now(timezone.utc)

        with patch.object(runtime_crud, "get_or_create_runtime_row", return_value=row):
            replay = runtime_crud.store_lineage_apply_replay(
                db,
                project_id=project_id,
                idempotency_key="idem-1",
                request_fingerprint="sha256:req",
                result_payload={"application_id": str(uuid4()), "status": "applied"},
                observed_at=now,
            )

        self.assertEqual(replay.idempotency_key, "idem-1")
        self.assertIn("lineage_apply_replays", row.sync_state["impact_runtime"])

        with patch.object(runtime_crud, "get_runtime_row", return_value=row):
            loaded = runtime_crud.get_lineage_apply_replay(
                db,
                project_id=project_id,
                idempotency_key="idem-1",
            )

        self.assertEqual(loaded["request_fingerprint"], "sha256:req")
        self.assertEqual(loaded["result_payload"]["status"], "applied")

    def test_consume_publish_impact_confirmation_requires_token_when_summary_demands_it(self) -> None:
        project_id = uuid4()
        row = SimpleNamespace(
            sync_state={
                "impact_runtime": {
                    "payload_version": 1,
                    "latest_publish_impact": {
                        "action": "publish_draft",
                        "impact_hash": "sha256:impact",
                        "requires_confirmation": True,
                        "impacted_count": 2,
                        "top_reason_codes": ["DESCENDANT_WILL_BE_REMOVED"],
                        "expected_revision": 5,
                    },
                    "confirmations": {},
                }
            },
            approval_state=None,
        )
        db = Mock()

        with patch.object(runtime_crud, "get_runtime_row", return_value=row):
            with self.assertRaises(HTTPException) as ctx:
                runtime_crud.consume_publish_impact_confirmation(
                    db,
                    project_id=project_id,
                    cart_revision=5,
                    impact_confirmation_token=None,
                    expected_impact_hash=None,
                )

        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.detail["error_code"], "IMPACT_CONFIRMATION_REQUIRED")

    def test_mint_and_consume_impact_confirmation(self) -> None:
        project_id = uuid4()
        lineage_node_id = uuid4()
        row = SimpleNamespace(sync_state=None, approval_state=None)
        db = Mock()
        now = datetime.now(timezone.utc)

        with patch.object(runtime_crud, "get_or_create_runtime_row", return_value=row):
            confirmation = runtime_crud.mint_impact_confirmation(
                db,
                project_id=project_id,
                lineage_node_id=lineage_node_id,
                action="delete_sub_child",
                impacted_nodes=[
                    {
                        "lineage_node_id": lineage_node_id,
                        "display_name": "Branch A",
                        "impact_reason_code": "SELECTED_LEAF_DELETED",
                        "impact_scope": "direct",
                    }
                ],
                expected_revision=4,
                requires_confirmation=True,
                observed_at=now,
            )

        self.assertTrue(confirmation.confirmation_token)
        self.assertEqual(
            row.sync_state["impact_runtime"]["payload_version"],
            runtime_crud.IMPACT_RUNTIME_PAYLOAD_VERSION,
        )
        self.assertEqual(
            row.sync_state["impact_runtime"]["confirmations"][confirmation.confirmation_token]["impact_hash"],
            confirmation.impact_hash,
        )

        with patch.object(runtime_crud, "get_runtime_row", return_value=row):
            consumed = runtime_crud.consume_impact_confirmation(
                db,
                project_id=project_id,
                lineage_node_id=lineage_node_id,
                confirmation_token=confirmation.confirmation_token,
                expected_revision=4,
                action="delete_sub_child",
                expected_impact_hash=confirmation.impact_hash,
                observed_at=now + timedelta(seconds=5),
            )

        self.assertIsNotNone(consumed["consumed_at"])

    def test_consume_impact_confirmation_rejects_expired_token(self) -> None:
        project_id = uuid4()
        lineage_node_id = uuid4()
        expired_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        row = SimpleNamespace(
            sync_state={
                "impact_runtime": {
                    "payload_version": 1,
                    "confirmations": {
                        "ict_expired": {
                            "token": "ict_expired",
                            "action": "delete_sub_child",
                            "lineage_node_id": str(lineage_node_id),
                            "impact_hash": "sha256:expired",
                            "expected_revision": 7,
                            "requires_confirmation": True,
                            "impacted_nodes": [],
                            "created_at": expired_at.isoformat(),
                            "expires_at": expired_at.isoformat(),
                            "consumed_at": None,
                        }
                    },
                }
            },
            approval_state=None,
        )
        db = Mock()

        with patch.object(runtime_crud, "get_runtime_row", return_value=row):
            with self.assertRaises(HTTPException) as ctx:
                runtime_crud.consume_impact_confirmation(
                    db,
                    project_id=project_id,
                    lineage_node_id=lineage_node_id,
                    confirmation_token="ict_expired",
                    expected_revision=7,
                    action="delete_sub_child",
                    expected_impact_hash="sha256:expired",
                )

        self.assertEqual(ctx.exception.status_code, 409)
        self.assertEqual(ctx.exception.detail["error_code"], "IMPACT_CONFIRMATION_EXPIRED")


if __name__ == "__main__":
    unittest.main()
