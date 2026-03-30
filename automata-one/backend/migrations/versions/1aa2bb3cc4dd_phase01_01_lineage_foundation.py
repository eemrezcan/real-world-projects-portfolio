"""phase01.01 lineage foundation

Revision ID: 1aa2bb3cc4dd
Revises: 0f1a2b3c4d5e, 4b8c2d1e9f60, f0a1b2c3d4e5
Create Date: 2026-03-21 12:00:00
"""

from __future__ import annotations

import uuid

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision = "1aa2bb3cc4dd"
down_revision = ("0f1a2b3c4d5e", "4b8c2d1e9f60", "f0a1b2c3d4e5")
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "system_lineage_node",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("legacy_system_variant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("parent_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("depth", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("lineage_status_reason", sa.String(length=100), nullable=True),
        sa.Column("created_at", sa.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["legacy_system_variant_id"],
            ["system_variant.id"],
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["system_lineage_node.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "legacy_system_variant_id",
            name="uq_system_lineage_node_legacy_variant",
        ),
    )
    op.create_index(
        "ix_system_lineage_node_parent_depth",
        "system_lineage_node",
        ["parent_id", "depth"],
        unique=False,
    )
    op.create_index(
        op.f("ix_system_lineage_node_legacy_system_variant_id"),
        "system_lineage_node",
        ["legacy_system_variant_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_system_lineage_node_parent_id"),
        "system_lineage_node",
        ["parent_id"],
        unique=False,
    )

    op.add_column(
        "project",
        sa.Column("cart_revision", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "project_system",
        sa.Column("lineage_node_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "project_system",
        sa.Column("parent_lineage_node_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "project_system",
        sa.Column("source_kind", sa.String(length=20), nullable=False, server_default="local"),
    )
    op.add_column(
        "project_system",
        sa.Column("resolution_state", sa.String(length=20), nullable=False, server_default="active"),
    )
    op.add_column(
        "project_system",
        sa.Column("invalidation_reason_code", sa.String(length=100), nullable=True),
    )
    op.create_index(op.f("ix_project_system_lineage_node_id"), "project_system", ["lineage_node_id"], unique=False)
    op.create_index(
        op.f("ix_project_system_parent_lineage_node_id"),
        "project_system",
        ["parent_lineage_node_id"],
        unique=False,
    )
    op.create_foreign_key(
        "fk_project_system_lineage_node_id",
        "project_system",
        "system_lineage_node",
        ["lineage_node_id"],
        ["id"],
    )
    op.create_foreign_key(
        "fk_project_system_parent_lineage_node_id",
        "project_system",
        "system_lineage_node",
        ["parent_lineage_node_id"],
        ["id"],
    )

    op.add_column(
        "order_version",
        sa.Column(
            "lineage_manifest",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )

    bind = op.get_bind()
    system_variant = sa.table(
        "system_variant",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("is_active", sa.Boolean()),
        sa.column("is_deleted", sa.Boolean()),
    )
    system_lineage_node = sa.table(
        "system_lineage_node",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("legacy_system_variant_id", postgresql.UUID(as_uuid=True)),
        sa.column("parent_id", postgresql.UUID(as_uuid=True)),
        sa.column("depth", sa.Integer()),
        sa.column("is_active", sa.Boolean()),
        sa.column("lineage_status_reason", sa.String(length=100)),
    )

    existing_variant_ids = {
        row[0]
        for row in bind.execute(sa.select(system_lineage_node.c.legacy_system_variant_id)).all()
    }
    missing_rows: list[dict[str, object]] = []
    for row in bind.execute(
        sa.select(
            system_variant.c.id,
            system_variant.c.is_active,
            system_variant.c.is_deleted,
        )
    ):
        if row.id in existing_variant_ids:
            continue
        is_active = bool(row.is_active) and not bool(row.is_deleted)
        reason = None
        if bool(row.is_deleted):
            reason = "SYSTEM_VARIANT_DELETED"
        elif not bool(row.is_active):
            reason = "SYSTEM_VARIANT_INACTIVE"
        missing_rows.append(
            {
                "id": uuid.uuid4(),
                "legacy_system_variant_id": row.id,
                "parent_id": None,
                "depth": 0,
                "is_active": is_active,
                "lineage_status_reason": reason,
            }
        )
    if missing_rows:
        op.bulk_insert(system_lineage_node, missing_rows)

    bind.execute(
        sa.text(
            """
            UPDATE project_system AS ps
            SET lineage_node_id = ln.id,
                parent_lineage_node_id = ln.parent_id
            FROM system_lineage_node AS ln
            WHERE ps.system_variant_id = ln.legacy_system_variant_id
              AND ps.lineage_node_id IS NULL
            """
        )
    )
    op.alter_column("project_system", "lineage_node_id", nullable=False)


def downgrade() -> None:
    op.drop_column("order_version", "lineage_manifest")

    op.drop_constraint("fk_project_system_parent_lineage_node_id", "project_system", type_="foreignkey")
    op.drop_constraint("fk_project_system_lineage_node_id", "project_system", type_="foreignkey")
    op.drop_index(op.f("ix_project_system_parent_lineage_node_id"), table_name="project_system")
    op.drop_index(op.f("ix_project_system_lineage_node_id"), table_name="project_system")
    op.drop_column("project_system", "invalidation_reason_code")
    op.drop_column("project_system", "resolution_state")
    op.drop_column("project_system", "source_kind")
    op.drop_column("project_system", "parent_lineage_node_id")
    op.drop_column("project_system", "lineage_node_id")
    op.drop_column("project", "cart_revision")

    op.drop_index(op.f("ix_system_lineage_node_parent_id"), table_name="system_lineage_node")
    op.drop_index(op.f("ix_system_lineage_node_legacy_system_variant_id"), table_name="system_lineage_node")
    op.drop_index("ix_system_lineage_node_parent_depth", table_name="system_lineage_node")
    op.drop_table("system_lineage_node")
