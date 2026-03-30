"""phase05 lineage parent authoring source

Revision ID: 6a7b8c9d0e2f
Revises: 5d3c7e1a9b20
Create Date: 2026-03-21 20:15:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.services.release_backfill import backfill_system_variant_parent_links


# revision identifiers, used by Alembic.
revision = "6a7b8c9d0e2f"
down_revision = "5d3c7e1a9b20"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "system_variant",
        sa.Column("parent_system_variant_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_index(
        op.f("ix_system_variant_parent_system_variant_id"),
        "system_variant",
        ["parent_system_variant_id"],
        unique=False,
    )
    op.create_foreign_key(
        "fk_system_variant_parent_system_variant_id",
        "system_variant",
        "system_variant",
        ["parent_system_variant_id"],
        ["id"],
        ondelete="RESTRICT",
    )

    bind = op.get_bind()
    bind.execute(
        sa.text(
            """
            UPDATE system_variant AS child
            SET parent_system_variant_id = parent.legacy_system_variant_id
            FROM system_lineage_node AS child_ln
            JOIN system_lineage_node AS parent
              ON parent.id = child_ln.parent_id
            WHERE child.id = child_ln.legacy_system_variant_id
              AND child.parent_system_variant_id IS NULL
            """
        )
    )

    session = Session(bind=bind)
    try:
        backfill_system_variant_parent_links(session)
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def downgrade() -> None:
    op.drop_constraint("fk_system_variant_parent_system_variant_id", "system_variant", type_="foreignkey")
    op.drop_index(op.f("ix_system_variant_parent_system_variant_id"), table_name="system_variant")
    op.drop_column("system_variant", "parent_system_variant_id")
