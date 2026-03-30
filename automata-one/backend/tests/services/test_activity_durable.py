from __future__ import annotations

from unittest import TestCase
from unittest.mock import MagicMock, patch
from uuid import uuid4

from app.services import activity


class ActivityDurableTests(TestCase):
    def test_record_error_outcome_durable_commits_managed_session(self) -> None:
        managed_db = MagicMock()

        with patch.object(
            activity,
            "SessionLocal",
            return_value=managed_db,
        ), patch.object(
            activity,
            "record_system_activity",
            return_value=MagicMock(),
        ) as record_mock:
            activity.record_error_outcome_durable(
                project_id=uuid4(),
                error_code="IMPACT_CONFIRMATION_EXPIRED",
                context={"project_id": "demo"},
                created_by=uuid4(),
            )

        record_mock.assert_called_once()
        managed_db.commit.assert_called_once_with()
        managed_db.close.assert_called_once_with()
