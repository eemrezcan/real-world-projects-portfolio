"""phase01 sub-child option A foundation

Revision ID: 6b7c8d9e0f10
Revises: 6a7b8c9d0e2f
Create Date: 2026-03-23 12:30:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.services.release_backfill import (
    backfill_sub_child_option_a_foundation,
    verify_catalog_hierarchy_contract_readiness,
)


# revision identifiers, used by Alembic.
revision = "6b7c8d9e0f10"
down_revision = "6a7b8c9d0e2f"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Preserve lineage foundation and fail fast if catalog hierarchy invariants are not rollout-safe."""
    op.add_column(
        "system_lineage_node",
        sa.Column("project_scope_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "system_lineage_node",
        sa.Column("display_name", sa.String(length=120), nullable=True),
    )
    op.add_column(
        "system_lineage_node",
        sa.Column("reason_variant_code", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "system_lineage_node",
        sa.Column("source_kind", sa.String(length=16), nullable=False, server_default="inherited"),
    )
    op.add_column(
        "system_lineage_node",
        sa.Column("resolution_state", sa.String(length=16), nullable=False, server_default="active"),
    )
    op.add_column(
        "system_lineage_node",
        sa.Column("template_lineage_node_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "system_lineage_node",
        sa.Column("same_source_group_id", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "system_lineage_node",
        sa.Column("append_only_key", sa.String(length=256), nullable=True),
    )
    op.add_column(
        "system_lineage_node",
        sa.Column("provenance_path", postgresql.ARRAY(postgresql.UUID(as_uuid=True)), nullable=True),
    )
    op.add_column(
        "system_lineage_node",
        sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index(op.f("ix_system_lineage_node_project_scope_id"), "system_lineage_node", ["project_scope_id"], unique=False)
    op.create_index(
        op.f("ix_system_lineage_node_template_lineage_node_id"),
        "system_lineage_node",
        ["template_lineage_node_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_system_lineage_node_same_source_group_id"),
        "system_lineage_node",
        ["same_source_group_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_system_lineage_node_append_only_key"),
        "system_lineage_node",
        ["append_only_key"],
        unique=False,
    )
    op.create_index(
        "ix_system_lineage_node_parent_same_source",
        "system_lineage_node",
        ["parent_id", "same_source_group_id"],
        unique=False,
    )
    op.create_foreign_key(
        "fk_system_lineage_node_template_lineage_node_id",
        "system_lineage_node",
        "system_lineage_node",
        ["template_lineage_node_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.add_column(
        "project_system",
        sa.Column(
            "effective_cart_selection_target_lineage_node_id",
            postgresql.UUID(as_uuid=True),
            nullable=True,
        ),
    )
    op.add_column(
        "project_system",
        sa.Column(
            "ancestor_context_lineage_node_ids",
            postgresql.ARRAY(postgresql.UUID(as_uuid=True)),
            nullable=True,
        ),
    )
    op.add_column(
        "project_system",
        sa.Column("same_source_group_id", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "project_system",
        sa.Column("selection_revision", sa.Integer(), nullable=False, server_default="0"),
    )
    op.create_index(
        "ix_project_system_eff_cart_target_ln_id",
        "project_system",
        ["effective_cart_selection_target_lineage_node_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_project_system_same_source_group_id"),
        "project_system",
        ["same_source_group_id"],
        unique=False,
    )
    op.create_foreign_key(
        "fk_project_system_eff_cart_target_ln_id",
        "project_system",
        "system_lineage_node",
        ["effective_cart_selection_target_lineage_node_id"],
        ["id"],
    )

    op.add_column(
        "project_product",
        sa.Column("same_source_group_id", sa.String(length=128), nullable=True),
    )
    op.add_column(
        "project_product",
        sa.Column("inherited_source_lock_reason", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "project_product",
        sa.Column("provenance_lineage_node_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_index(
        "ix_project_product_same_source_group_id",
        "project_product",
        ["same_source_group_id"],
        unique=False,
    )
    op.create_index(
        "ix_project_product_provenance_lineage_node_id",
        "project_product",
        ["provenance_lineage_node_id"],
        unique=False,
    )
    op.create_foreign_key(
        "fk_project_product_provenance_lineage_node_id",
        "project_product",
        "system_lineage_node",
        ["provenance_lineage_node_id"],
        ["id"],
    )

    bind = op.get_bind()
    session = Session(bind=bind)
    try:
        backfill_sub_child_option_a_foundation(session)
        verify_catalog_hierarchy_contract_readiness(session)
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def downgrade() -> None:
    """Rollback only the historical foundation columns; no computed/project history rows are rewritten."""
    op.drop_constraint("fk_project_product_provenance_lineage_node_id", "project_product", type_="foreignkey")
    op.drop_index("ix_project_product_provenance_lineage_node_id", table_name="project_product")
    op.drop_index("ix_project_product_same_source_group_id", table_name="project_product")
    op.drop_column("project_product", "provenance_lineage_node_id")
    op.drop_column("project_product", "inherited_source_lock_reason")
    op.drop_column("project_product", "same_source_group_id")

    op.drop_constraint(
        "fk_project_system_eff_cart_target_ln_id",
        "project_system",
        type_="foreignkey",
    )
    op.drop_index(
        op.f("ix_project_system_same_source_group_id"),
        table_name="project_system",
    )
    op.drop_index(
        "ix_project_system_eff_cart_target_ln_id",
        table_name="project_system",
    )
    op.drop_column("project_system", "selection_revision")
    op.drop_column("project_system", "same_source_group_id")
    op.drop_column("project_system", "ancestor_context_lineage_node_ids")
    op.drop_column("project_system", "effective_cart_selection_target_lineage_node_id")

    op.drop_constraint(
        "fk_system_lineage_node_template_lineage_node_id",
        "system_lineage_node",
        type_="foreignkey",
    )
    op.drop_index("ix_system_lineage_node_parent_same_source", table_name="system_lineage_node")
    op.drop_index(op.f("ix_system_lineage_node_append_only_key"), table_name="system_lineage_node")
    op.drop_index(op.f("ix_system_lineage_node_same_source_group_id"), table_name="system_lineage_node")
    op.drop_index(op.f("ix_system_lineage_node_template_lineage_node_id"), table_name="system_lineage_node")
    op.drop_index(op.f("ix_system_lineage_node_project_scope_id"), table_name="system_lineage_node")
    op.drop_column("system_lineage_node", "revision")
    op.drop_column("system_lineage_node", "provenance_path")
    op.drop_column("system_lineage_node", "append_only_key")
    op.drop_column("system_lineage_node", "same_source_group_id")
    op.drop_column("system_lineage_node", "template_lineage_node_id")
    op.drop_column("system_lineage_node", "resolution_state")
    op.drop_column("system_lineage_node", "source_kind")
    op.drop_column("system_lineage_node", "reason_variant_code")
    op.drop_column("system_lineage_node", "display_name")
    op.drop_column("system_lineage_node", "project_scope_id")
