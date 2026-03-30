from __future__ import annotations

from datetime import timedelta
from datetime import datetime, timezone
from unittest import TestCase

from app.services.candidate_token import CandidateTokenClaims, CandidateTokenService


class CandidateTokenServiceTests(TestCase):
    def test_candidate_token_binds_terminal_subchild_and_snapshot(self) -> None:
        service = CandidateTokenService()
        expires_at = datetime.now(timezone.utc) + timedelta(minutes=30)
        claims = CandidateTokenClaims(
            terminal_subchild_id="subchild-123",
            catalog_snapshot_id="catalog-snapshot:abc123",
            fingerprint="sha256:deadbeef",
            expires_at=expires_at,
            scope_key="dealer:42",
        )

        token = service.mint(claims)
        verified = service.verify(token)

        self.assertEqual(verified.terminal_subchild_id, claims.terminal_subchild_id)
        self.assertEqual(verified.catalog_snapshot_id, claims.catalog_snapshot_id)
        self.assertEqual(verified.fingerprint, claims.fingerprint)
        self.assertEqual(verified.scope_key, claims.scope_key)
        self.assertEqual(verified.expires_at, expires_at.replace(microsecond=0))
