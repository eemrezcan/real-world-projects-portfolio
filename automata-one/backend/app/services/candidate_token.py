from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from jose import ExpiredSignatureError, JWTError, jwt

from app.core.config import settings


@dataclass(frozen=True)
class CandidateTokenClaims:
    terminal_subchild_id: str
    catalog_snapshot_id: str
    fingerprint: str
    expires_at: datetime
    scope_key: str


class CandidateTokenError(Exception):
    def __init__(self, *, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class CandidateTokenService:
    TOKEN_KIND = "terminal_candidate"

    def __init__(self, *, ttl: timedelta | None = None) -> None:
        self.ttl = ttl if ttl is not None else timedelta(minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES)

    def default_expires_at(self) -> datetime:
        return datetime.now(timezone.utc) + self.ttl

    def build_scope_key(self, *, actor) -> str:
        actor_id = getattr(actor, "id", None)
        actor_role = str(getattr(actor, "role", "") or "anonymous").strip().lower() or "anonymous"
        return f"{actor_role}:{actor_id}" if actor_id is not None else actor_role

    def mint(self, claims: CandidateTokenClaims) -> str:
        expires_at = claims.expires_at.astimezone(timezone.utc)
        payload = {
            "kind": self.TOKEN_KIND,
            "terminal_subchild_id": claims.terminal_subchild_id,
            "catalog_snapshot_id": claims.catalog_snapshot_id,
            "fingerprint": claims.fingerprint,
            "scope_key": claims.scope_key,
            "exp": int(expires_at.timestamp()),
        }
        return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)

    def verify(self, token: str) -> CandidateTokenClaims:
        try:
            payload = jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
        except ExpiredSignatureError as exc:
            raise CandidateTokenError(
                code="CANDIDATE_TOKEN_EXPIRED",
                message="Candidate token expired.",
            ) from exc
        except JWTError as exc:
            raise CandidateTokenError(
                code="CANDIDATE_TOKEN_INVALID",
                message="Candidate token invalid.",
            ) from exc

        if payload.get("kind") != self.TOKEN_KIND:
            raise CandidateTokenError(
                code="CANDIDATE_TOKEN_INVALID",
                message="Candidate token invalid.",
            )

        terminal_subchild_id = str(payload.get("terminal_subchild_id") or "").strip()
        catalog_snapshot_id = str(payload.get("catalog_snapshot_id") or "").strip()
        fingerprint = str(payload.get("fingerprint") or "").strip()
        scope_key = str(payload.get("scope_key") or "").strip()
        exp_raw = payload.get("exp")

        if not terminal_subchild_id or not catalog_snapshot_id or not fingerprint or not scope_key or exp_raw in (None, ""):
            raise CandidateTokenError(
                code="CANDIDATE_TOKEN_INVALID",
                message="Candidate token invalid.",
            )

        try:
            expires_at = datetime.fromtimestamp(int(exp_raw), tz=timezone.utc)
        except (TypeError, ValueError, OSError) as exc:
            raise CandidateTokenError(
                code="CANDIDATE_TOKEN_INVALID",
                message="Candidate token invalid.",
            ) from exc

        return CandidateTokenClaims(
            terminal_subchild_id=terminal_subchild_id,
            catalog_snapshot_id=catalog_snapshot_id,
            fingerprint=fingerprint,
            expires_at=expires_at,
            scope_key=scope_key,
        )
