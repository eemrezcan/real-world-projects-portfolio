"""phase04 sub-child cutover backfill

Revision ID: 6c8d9e0f1a21
Revises: 6b7c8d9e0f10
Create Date: 2026-03-23 18:10:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.services.release_backfill import (
    backfill_phase04_sub_child_cutover,
    verify_catalog_hierarchy_contract_readiness,
)


# revision identifiers, used by Alembic.
revision = "6c8d9e0f1a21"
down_revision = "6b7c8d9e0f10"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Apply cutover backfill and verify hierarchy compatibility before enabling public contract routes."""
    op.add_column(
        "order_version",
        sa.Column("snapshot_version_id", sa.String(length=128), nullable=True),
    )
    op.create_index(
        op.f("ix_order_version_snapshot_version_id"),
        "order_version",
        ["snapshot_version_id"],
        unique=False,
    )
    op.alter_column(
        "order_version",
        "lineage_manifest",
        existing_type=postgresql.JSONB(astext_type=sa.Text()),
        existing_nullable=False,
        server_default=sa.text(
            "jsonb_build_object('manifest_version', 2, 'system_rows', jsonb_build_array())"
        ),
    )

    bind = op.get_bind()
    session = Session(bind=bind)
    try:
        backfill_phase04_sub_child_cutover(session)
        verify_catalog_hierarchy_contract_readiness(session)
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def downgrade() -> None:
    """Rollback only verification-safe cutover helpers; historical computed/order snapshots remain history."""
    op.alter_column(
        "order_version",
        "lineage_manifest",
        existing_type=postgresql.JSONB(astext_type=sa.Text()),
        existing_nullable=False,
        server_default=sa.text("'[]'::jsonb"),
    )
    op.drop_index(op.f("ix_order_version_snapshot_version_id"), table_name="order_version")
    op.drop_column("order_version", "snapshot_version_id")
