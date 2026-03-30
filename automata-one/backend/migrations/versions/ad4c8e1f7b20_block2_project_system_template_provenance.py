"""block2 project system template provenance

Revision ID: ad4c8e1f7b20
Revises: 4b8c2d1e9f60
Create Date: 2026-03-10 23:15:00.000000
"""

from __future__ import annotations

from collections import defaultdict
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "ad4c8e1f7b20"
down_revision: Union[str, Sequence[str], None] = "4b8c2d1e9f60"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _backfill_template_fk(
    bind,
    *,
    child_table_name: str,
    child_fk_column_name: str,
    source_column_name: str,
    template_table_name: str,
    template_source_column_name: str,
) -> None:
    metadata = sa.MetaData()
    uuid_type = postgresql.UUID(as_uuid=True)

    project_system = sa.Table(
        "project_system",
        metadata,
        sa.Column("id", uuid_type),
        sa.Column("system_variant_id", uuid_type),
    )
    child = sa.Table(
        child_table_name,
        metadata,
        sa.Column("id", uuid_type),
        sa.Column("project_system_id", uuid_type),
        sa.Column(source_column_name, uuid_type),
        sa.Column("order_index", sa.Integer),
        sa.Column(child_fk_column_name, uuid_type),
    )
    template = sa.Table(
        template_table_name,
        metadata,
        sa.Column("id", uuid_type),
        sa.Column("system_variant_id", uuid_type),
        sa.Column(template_source_column_name, uuid_type),
        sa.Column("order_index", sa.Integer),
    )

    template_rows = bind.execute(
        sa.select(
            template.c.id,
            template.c.system_variant_id,
            template.c[template_source_column_name],
            template.c.order_index,
        )
    ).mappings()
    grouped_templates = defaultdict(list)
    for row in template_rows:
        grouped_templates[(row["system_variant_id"], row[template_source_column_name])].append(row)

    child_rows = bind.execute(
        sa.select(
            child.c.id,
            child.c[source_column_name],
            child.c.order_index,
            child.c[child_fk_column_name],
            project_system.c.system_variant_id,
        ).select_from(
            child.join(project_system, child.c.project_system_id == project_system.c.id)
        )
    ).mappings()

    for row in child_rows:
        if row[child_fk_column_name] is not None:
            continue
        candidates = list(grouped_templates.get((row["system_variant_id"], row[source_column_name]), []))
        chosen_template_id = None
        if len(candidates) == 1:
            chosen_template_id = candidates[0]["id"]
        elif row["order_index"] is not None:
            order_matches = [item for item in candidates if item["order_index"] == row["order_index"]]
            if len(order_matches) == 1:
                chosen_template_id = order_matches[0]["id"]

        if chosen_template_id is None:
            continue

        bind.execute(
            child.update()
            .where(child.c.id == row["id"])
            .values({child_fk_column_name: chosen_template_id})
        )


def upgrade() -> None:
    op.add_column(
        "project_system_profile",
        sa.Column("profile_template_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "project_system_glass",
        sa.Column("glass_template_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "project_system_material",
        sa.Column("material_template_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "project_system_remote",
        sa.Column("remote_template_id", postgresql.UUID(as_uuid=True), nullable=True),
    )

    op.create_foreign_key(
        "fk_project_system_profile_template_id",
        "project_system_profile",
        "system_profile_template",
        ["profile_template_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_project_system_glass_template_id",
        "project_system_glass",
        "system_glass_template",
        ["glass_template_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_project_system_material_template_id",
        "project_system_material",
        "system_material_template",
        ["material_template_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_project_system_remote_template_id",
        "project_system_remote",
        "system_remote_template",
        ["remote_template_id"],
        ["id"],
        ondelete="SET NULL",
    )

    op.create_index(
        "ix_project_system_profile_template_id",
        "project_system_profile",
        ["profile_template_id"],
    )
    op.create_index(
        "ix_project_system_glass_template_id",
        "project_system_glass",
        ["glass_template_id"],
    )
    op.create_index(
        "ix_project_system_material_template_id",
        "project_system_material",
        ["material_template_id"],
    )
    op.create_index(
        "ix_project_system_remote_template_id",
        "project_system_remote",
        ["remote_template_id"],
    )

    bind = op.get_bind()
    _backfill_template_fk(
        bind,
        child_table_name="project_system_profile",
        child_fk_column_name="profile_template_id",
        source_column_name="profile_id",
        template_table_name="system_profile_template",
        template_source_column_name="profile_id",
    )
    _backfill_template_fk(
        bind,
        child_table_name="project_system_glass",
        child_fk_column_name="glass_template_id",
        source_column_name="glass_type_id",
        template_table_name="system_glass_template",
        template_source_column_name="glass_type_id",
    )
    _backfill_template_fk(
        bind,
        child_table_name="project_system_material",
        child_fk_column_name="material_template_id",
        source_column_name="material_id",
        template_table_name="system_material_template",
        template_source_column_name="material_id",
    )
    _backfill_template_fk(
        bind,
        child_table_name="project_system_remote",
        child_fk_column_name="remote_template_id",
        source_column_name="remote_id",
        template_table_name="system_remote_template",
        template_source_column_name="remote_id",
    )


def downgrade() -> None:
    op.drop_index("ix_project_system_remote_template_id", table_name="project_system_remote")
    op.drop_index("ix_project_system_material_template_id", table_name="project_system_material")
    op.drop_index("ix_project_system_glass_template_id", table_name="project_system_glass")
    op.drop_index("ix_project_system_profile_template_id", table_name="project_system_profile")

    op.drop_constraint("fk_project_system_remote_template_id", "project_system_remote", type_="foreignkey")
    op.drop_constraint("fk_project_system_material_template_id", "project_system_material", type_="foreignkey")
    op.drop_constraint("fk_project_system_glass_template_id", "project_system_glass", type_="foreignkey")
    op.drop_constraint("fk_project_system_profile_template_id", "project_system_profile", type_="foreignkey")

    op.drop_column("project_system_remote", "remote_template_id")
    op.drop_column("project_system_material", "material_template_id")
    op.drop_column("project_system_glass", "glass_template_id")
    op.drop_column("project_system_profile", "profile_template_id")
