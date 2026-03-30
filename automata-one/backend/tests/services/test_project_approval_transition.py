import unittest

from app.schemas.project_approval import (
    ApproveProjectRequest,
    SubChildPublishImpactReadModel,
)
from app.schemas.project_computed_system import ComputedSystemSubmitRequest
from app.services import project_approval


class ProjectApprovalTransitionTests(unittest.TestCase):
    def test_approval_confirmation_model_remains_separate_from_computed_submit(self) -> None:
        approval_fields = set(ApproveProjectRequest.__fields__.keys()) | set(
            SubChildPublishImpactReadModel.__fields__.keys()
        )
        computed_submit_fields = set(ComputedSystemSubmitRequest.__fields__.keys())

        self.assertIn("impact_confirmation_token", approval_fields)
        self.assertIn("expected_impact_hash", approval_fields)
        self.assertIn("confirmation_token", approval_fields)
        self.assertNotIn("candidate_token", approval_fields)
        self.assertNotIn("computed_payload", approval_fields)
        self.assertNotIn("terminal_subchild_id", approval_fields)

        self.assertIn("subchild_id", computed_submit_fields)
        self.assertIn("inputs", computed_submit_fields)
        self.assertIn("candidate_token", computed_submit_fields)
        self.assertNotIn("impact_confirmation_token", computed_submit_fields)
        self.assertNotIn("expected_impact_hash", computed_submit_fields)

        summary = project_approval._normalize_publish_impact_summary(
            {
                "impact_hash": "sha256:impact",
                "requires_confirmation": True,
                "confirmation_token": "ict_token",
                "confirmation_expires_at": "2026-03-24T12:00:00+00:00",
                "impacted_count": 2,
                "top_reason_codes": ["LINEAGE_PARENT_MISSING"],
            }
        )

        self.assertIsNotNone(summary)
        assert summary is not None
        self.assertEqual(summary.authority_scope, "approval_only")
        self.assertEqual(summary.confirmation_token, "ict_token")
        self.assertEqual(summary.impact_hash, "sha256:impact")


if __name__ == "__main__":
    unittest.main()
