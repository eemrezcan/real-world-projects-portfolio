"""phase06 strict tree boundary split

Revision ID: 8e7c6b5a4d31
Revises: 6c8d9e0f1a21
Create Date: 2026-03-23 22:20:00.000000
"""

import logging
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "8e7c6b5a4d31"
down_revision: Union[str, Sequence[str], None] = "6c8d9e0f1a21"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None
logger = logging.getLogger(__name__)


def _has_column(inspector: sa.Inspector, table_name: str, column_name: str) -> bool:
    return any(col["name"] == column_name for col in inspector.get_columns(table_name))


def _has_index(inspector: sa.Inspector, table_name: str, index_name: str) -> bool:
    return any(index["name"] == index_name for index in inspector.get_indexes(table_name))


def _has_foreign_key(inspector: sa.Inspector, table_name: str, constraint_name: str) -> bool:
    return any(fk.get("name") == constraint_name for fk in inspector.get_foreign_keys(table_name))


def log_migration_validation_event(event: str, payload: dict[str, object]) -> None:
    logger.info("lineage_migration_event", extra={"event": event, **payload})


def _count_invalid_depth_rows(bind) -> int | None:
    try:
        result = bind.execute(sa.text("SELECT COUNT(*) FROM system_lineage_node WHERE depth > 9"))
    except Exception:
        return None
    scalar = None
    if hasattr(result, "scalar_one_or_none"):
        scalar = result.scalar_one_or_none()
    elif hasattr(result, "scalar"):
        scalar = result.scalar()
    elif hasattr(result, "fetchone"):
        row = result.fetchone()
        scalar = row[0] if row else None
    try:
        return int(scalar) if scalar is not None else None
    except (TypeError, ValueError):
        return None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    quarantine_count = _count_invalid_depth_rows(bind)

    if not _has_column(inspector, "system_variant", "lineage_root_identity"):
        op.add_column("system_variant", sa.Column("lineage_root_identity", sa.String(length=64), nullable=True))
    if not _has_column(inspector, "system_variant", "lineage_revision"):
        op.add_column(
            "system_variant",
            sa.Column("lineage_revision", sa.Integer(), nullable=False, server_default="1"),
        )

    if not _has_column(inspector, "system_lineage_node", "archive_state"):
        op.add_column(
            "system_lineage_node",
            sa.Column("archive_state", sa.String(length=16), nullable=False, server_default="active"),
        )

    if not _has_column(inspector, "project_system", "pinned_lineage_revision"):
        op.add_column("project_system", sa.Column("pinned_lineage_revision", sa.Integer(), nullable=True))
    if not _has_column(inspector, "project_system", "effective_payload_digest"):
        op.add_column("project_system", sa.Column("effective_payload_digest", sa.String(length=80), nullable=True))
    if not _has_column(inspector, "project_system", "application_mode"):
        op.add_column("project_system", sa.Column("application_mode", sa.String(length=32), nullable=True))

    if not _has_column(inspector, "project_approval_runtime", "lineage_node_id"):
        op.add_column(
            "project_approval_runtime",
            sa.Column("lineage_node_id", postgresql.UUID(as_uuid=True), nullable=True),
        )
    if not _has_column(inspector, "project_approval_runtime", "freshness_token"):
        op.add_column("project_approval_runtime", sa.Column("freshness_token", sa.String(length=96), nullable=True))
    if not _has_column(inspector, "project_approval_runtime", "impact_confirmation_token"):
        op.add_column(
            "project_approval_runtime",
            sa.Column("impact_confirmation_token", sa.String(length=96), nullable=True),
        )
    if not _has_column(inspector, "project_approval_runtime", "token_consumed"):
        op.add_column(
            "project_approval_runtime",
            sa.Column("token_consumed", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        )
    if not _has_column(inspector, "project_approval_runtime", "expires_at"):
        op.add_column("project_approval_runtime", sa.Column("expires_at", sa.TIMESTAMP(timezone=True), nullable=True))

    if not _has_column(inspector, "project_pricing_snapshot", "recompute_state"):
        op.add_column("project_pricing_snapshot", sa.Column("recompute_state", sa.String(length=32), nullable=True))
    if not _has_column(inspector, "project_pricing_snapshot", "invalidation_reason_code"):
        op.add_column(
            "project_pricing_snapshot",
            sa.Column("invalidation_reason_code", sa.String(length=100), nullable=True),
        )
    if not _has_column(inspector, "project_pricing_snapshot", "source_lineage_revision"):
        op.add_column("project_pricing_snapshot", sa.Column("source_lineage_revision", sa.Integer(), nullable=True))

    inspector = sa.inspect(bind)
    if not _has_index(inspector, "system_variant", "ix_system_variant_lineage_root_identity"):
        op.create_index("ix_system_variant_lineage_root_identity", "system_variant", ["lineage_root_identity"], unique=False)
    if not _has_index(inspector, "project_approval_runtime", "ix_project_approval_runtime_freshness_token"):
        op.create_index(
            "ix_project_approval_runtime_freshness_token",
            "project_approval_runtime",
            ["freshness_token"],
            unique=False,
        )
    if not _has_index(inspector, "project_approval_runtime", "ix_project_approval_runtime_impact_confirmation_token"):
        op.create_index(
            "ix_project_approval_runtime_impact_confirmation_token",
            "project_approval_runtime",
            ["impact_confirmation_token"],
            unique=False,
        )
    if not _has_foreign_key(
        inspector,
        "project_approval_runtime",
        "fk_project_approval_runtime_lineage_node_id_system_lineage_node",
    ):
        op.create_foreign_key(
            "fk_project_approval_runtime_lineage_node_id_system_lineage_node",
            "project_approval_runtime",
            "system_lineage_node",
            ["lineage_node_id"],
            ["id"],
            ondelete="SET NULL",
        )

    op.execute(
        sa.text(
            """
            UPDATE system_variant
            SET lineage_root_identity = CONCAT('sv-root-', id::text)
            WHERE lineage_root_identity IS NULL
            """
        )
    )
    op.execute(
        sa.text(
            """
            UPDATE system_variant
            SET lineage_revision = 1
            WHERE lineage_revision IS NULL OR lineage_revision < 1
            """
        )
    )
    op.execute(
        sa.text(
            """
            UPDATE system_lineage_node
            SET archive_state = CASE
                WHEN depth > 9 THEN 'archived'
                ELSE 'active'
            END
            WHERE archive_state IS NULL
               OR archive_state NOT IN ('active', 'archived')
               OR depth > 9
            """
        )
    )
    op.execute(sa.text("UPDATE project_approval_runtime SET token_consumed = false WHERE token_consumed IS NULL"))
    if quarantine_count and quarantine_count > 0:
        log_migration_validation_event(
            "depth_quarantine_detected",
            {
                "row_count": quarantine_count,
                "hard_limit": 9,
            },
        )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if _has_foreign_key(
        inspector,
        "project_approval_runtime",
        "fk_project_approval_runtime_lineage_node_id_system_lineage_node",
    ):
        op.drop_constraint(
            "fk_project_approval_runtime_lineage_node_id_system_lineage_node",
            "project_approval_runtime",
            type_="foreignkey",
        )

    inspector = sa.inspect(bind)
    if _has_index(inspector, "project_approval_runtime", "ix_project_approval_runtime_impact_confirmation_token"):
        op.drop_index("ix_project_approval_runtime_impact_confirmation_token", table_name="project_approval_runtime")
    if _has_index(inspector, "project_approval_runtime", "ix_project_approval_runtime_freshness_token"):
        op.drop_index("ix_project_approval_runtime_freshness_token", table_name="project_approval_runtime")
    if _has_index(inspector, "system_variant", "ix_system_variant_lineage_root_identity"):
        op.drop_index("ix_system_variant_lineage_root_identity", table_name="system_variant")

    inspector = sa.inspect(bind)
    if _has_column(inspector, "project_pricing_snapshot", "source_lineage_revision"):
        op.drop_column("project_pricing_snapshot", "source_lineage_revision")
    if _has_column(inspector, "project_pricing_snapshot", "invalidation_reason_code"):
        op.drop_column("project_pricing_snapshot", "invalidation_reason_code")
    if _has_column(inspector, "project_pricing_snapshot", "recompute_state"):
        op.drop_column("project_pricing_snapshot", "recompute_state")

    if _has_column(inspector, "project_approval_runtime", "expires_at"):
        op.drop_column("project_approval_runtime", "expires_at")
    if _has_column(inspector, "project_approval_runtime", "token_consumed"):
        op.drop_column("project_approval_runtime", "token_consumed")
    if _has_column(inspector, "project_approval_runtime", "impact_confirmation_token"):
        op.drop_column("project_approval_runtime", "impact_confirmation_token")
    if _has_column(inspector, "project_approval_runtime", "freshness_token"):
        op.drop_column("project_approval_runtime", "freshness_token")
    if _has_column(inspector, "project_approval_runtime", "lineage_node_id"):
        op.drop_column("project_approval_runtime", "lineage_node_id")

    if _has_column(inspector, "project_system", "application_mode"):
        op.drop_column("project_system", "application_mode")
    if _has_column(inspector, "project_system", "effective_payload_digest"):
        op.drop_column("project_system", "effective_payload_digest")
    if _has_column(inspector, "project_system", "pinned_lineage_revision"):
        op.drop_column("project_system", "pinned_lineage_revision")

    if _has_column(inspector, "system_lineage_node", "archive_state"):
        op.drop_column("system_lineage_node", "archive_state")

    if _has_column(inspector, "system_variant", "lineage_revision"):
        op.drop_column("system_variant", "lineage_revision")
    if _has_column(inspector, "system_variant", "lineage_root_identity"):
        op.drop_column("system_variant", "lineage_root_identity")
