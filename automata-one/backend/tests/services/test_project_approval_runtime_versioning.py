from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch
from uuid import uuid4

from app.crud import project_approval_runtime as runtime_crud


class ProjectApprovalRuntimeVersioningTests(TestCase):
    def test_normalize_impact_runtime_payload_upgrades_legacy_version(self) -> None:
        now = datetime.now(timezone.utc)
        payload = {
            "payload_version": 1,
            "latest_publish_impact": {
                "action": "publish_draft",
                "impact_hash": "sha256:test",
                "requires_confirmation": True,
                "impacted_count": 2,
                "top_reason_codes": ["DESCENDANT_WILL_BE_REMOVED"],
                "expected_revision": 7,
            },
            "confirmations": {
                "ict_active": {
                    "token": "ict_active",
                    "action": "publish_draft",
                    "lineage_node_id": str(uuid4()),
                    "impact_hash": "sha256:test",
                    "expected_revision": 7,
                    "requires_confirmation": True,
                    "impacted_nodes": [],
                    "created_at": now.isoformat(),
                    "expires_at": (now + timedelta(minutes=5)).isoformat(),
                    "consumed_at": None,
                }
            },
        }

        normalized = runtime_crud.normalize_impact_runtime_payload(payload, observed_at=now)

        assert normalized is not None
        self.assertEqual(
            normalized["payload_version"],
            runtime_crud.IMPACT_RUNTIME_PAYLOAD_VERSION,
        )
        self.assertEqual(
            normalized["latest_publish_impact"]["impact_hash"],
            "sha256:test",
        )
        self.assertIn("ict_active", normalized["confirmations"])

    def test_load_latest_publish_impact_reads_legacy_runtime_rows(self) -> None:
        project_id = uuid4()
        row = SimpleNamespace(
            sync_state={
                "impact_runtime": {
                    "payload_version": 1,
                    "latest_publish_impact": {
                        "action": "publish_draft",
                        "impact_hash": "sha256:legacy",
                        "requires_confirmation": True,
                        "impacted_count": 1,
                        "top_reason_codes": ["TEMPLATE_REFERENCE_REMOVED"],
                        "expected_revision": 4,
                    },
                    "confirmations": {},
                }
            }
        )

        with patch.object(runtime_crud, "get_runtime_row", return_value=row):
            payload = runtime_crud.load_latest_publish_impact(
                Mock(),
                project_id=project_id,
                cart_revision=4,
            )

        self.assertIsNotNone(payload)
        assert payload is not None
        self.assertEqual(payload["impact_hash"], "sha256:legacy")
        self.assertEqual(payload["expected_revision"], 4)
