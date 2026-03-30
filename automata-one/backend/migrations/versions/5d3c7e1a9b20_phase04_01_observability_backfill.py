"""phase04.01 observability backfill guardrails

Revision ID: 5d3c7e1a9b20
Revises: 4f1a7c9d8e20
Create Date: 2026-03-21 16:05:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.services.release_backfill import backfill_release_guardrails


# revision identifiers, used by Alembic.
revision = "5d3c7e1a9b20"
down_revision = "4f1a7c9d8e20"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "project_approval_audit_event",
        sa.Column(
            "reason_codes",
            postgresql.ARRAY(sa.String(length=100)),
            nullable=False,
            server_default=sa.text("'{}'"),
        ),
    )

    bind = op.get_bind()
    session = Session(bind=bind)
    try:
        backfill_release_guardrails(session)
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def downgrade() -> None:
    # Historical lineage/order backfill rows remain in place by design.
    op.drop_column("project_approval_audit_event", "reason_codes")
