"""drop legacy project_extra tables

Revision ID: d7e8f9a0b1c2
Revises: c1d2e3f4a5b6
Create Date: 2026-03-11 01:25:00.000000
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "d7e8f9a0b1c2"
down_revision: Union[str, Sequence[str], None] = "c1d2e3f4a5b6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _table_exists(bind, table_name: str) -> bool:
    return table_name in sa.inspect(bind).get_table_names()


def upgrade() -> None:
    bind = op.get_bind()
    for table_name in (
        "project_extra_remote",
        "project_extra_glass",
        "project_extra_profile",
        "project_extra_material",
    ):
        if _table_exists(bind, table_name):
            op.drop_table(table_name)


def downgrade() -> None:
    bind = op.get_bind()

    if not _table_exists(bind, "project_extra_material"):
        op.create_table(
            "project_extra_material",
            sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("project_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("material_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("count", sa.Integer(), nullable=False),
            sa.Column("variant_key", sa.String(length=50), nullable=True),
            sa.Column("cut_length_mm", sa.Numeric(), nullable=True),
            sa.Column("unit_price", sa.Numeric(), nullable=True),
            sa.Column("price_currency", sa.String(length=5), nullable=True),
            sa.Column("fx_rate_to_try", sa.Numeric(precision=18, scale=8), nullable=True),
            sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=True),
            sa.Column("cam_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("profil_aksesuar_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("boya_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("siparis_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("optimizasyon_detayli_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("optimizasyon_detaysiz_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column(
                "updated_at",
                postgresql.TIMESTAMP(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
            sa.ForeignKeyConstraint(["material_id"], ["other_material.id"], ondelete=None),
            sa.ForeignKeyConstraint(["project_id"], ["project.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )

    if not _table_exists(bind, "project_extra_profile"):
        op.create_table(
            "project_extra_profile",
            sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("project_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("profile_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("cut_length_mm", sa.Numeric(), nullable=False),
            sa.Column("cut_count", sa.Integer(), nullable=False),
            sa.Column("unit_price", sa.Numeric(), nullable=True),
            sa.Column("price_currency", sa.String(length=5), nullable=True),
            sa.Column("fx_rate_to_try", sa.Numeric(precision=18, scale=8), nullable=True),
            sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=True),
            sa.Column("is_painted", sa.Boolean(), nullable=False, server_default=sa.text("false")),
            sa.Column("profile_color_id", postgresql.UUID(as_uuid=True), nullable=True),
            sa.Column("profile_color_text", sa.String(length=50), nullable=True),
            sa.Column("cam_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("profil_aksesuar_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("boya_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("siparis_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("optimizasyon_detayli_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("optimizasyon_detaysiz_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column(
                "updated_at",
                postgresql.TIMESTAMP(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
            sa.ForeignKeyConstraint(["profile_color_id"], ["color.id"], ondelete=None),
            sa.ForeignKeyConstraint(["profile_id"], ["profile.id"], ondelete=None),
            sa.ForeignKeyConstraint(["project_id"], ["project.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )

    if not _table_exists(bind, "project_extra_glass"):
        op.create_table(
            "project_extra_glass",
            sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("project_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("glass_type_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("width_mm", sa.Numeric(), nullable=False),
            sa.Column("height_mm", sa.Numeric(), nullable=False),
            sa.Column("count", sa.Integer(), nullable=False),
            sa.Column("area_m2", sa.Numeric(), nullable=True),
            sa.Column("unit_price", sa.Numeric(), nullable=True),
            sa.Column("price_currency", sa.String(length=5), nullable=True),
            sa.Column("fx_rate_to_try", sa.Numeric(precision=18, scale=8), nullable=True),
            sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=True),
            sa.Column("glass_color_id_1", postgresql.UUID(as_uuid=True), nullable=True),
            sa.Column("glass_color_1", sa.String(length=50), nullable=True),
            sa.Column("glass_color_id_2", postgresql.UUID(as_uuid=True), nullable=True),
            sa.Column("glass_color_2", sa.String(length=50), nullable=True),
            sa.Column("cam_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("profil_aksesuar_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("boya_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("siparis_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("optimizasyon_detayli_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("optimizasyon_detaysiz_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column(
                "updated_at",
                postgresql.TIMESTAMP(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
            sa.ForeignKeyConstraint(["glass_color_id_1"], ["color.id"], ondelete=None),
            sa.ForeignKeyConstraint(["glass_color_id_2"], ["color.id"], ondelete=None),
            sa.ForeignKeyConstraint(["glass_type_id"], ["glass_type.id"], ondelete=None),
            sa.ForeignKeyConstraint(["project_id"], ["project.id"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )

    if not _table_exists(bind, "project_extra_remote"):
        op.create_table(
            "project_extra_remote",
            sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("project_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("remote_id", postgresql.UUID(as_uuid=True), nullable=False),
            sa.Column("count", sa.Integer(), nullable=False),
            sa.Column("unit_price", sa.Numeric(), nullable=True),
            sa.Column("price_currency", sa.String(length=5), nullable=True),
            sa.Column("fx_rate_to_try", sa.Numeric(precision=18, scale=8), nullable=True),
            sa.Column("created_at", postgresql.TIMESTAMP(timezone=True), server_default=sa.text("now()"), nullable=True),
            sa.Column("cam_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("profil_aksesuar_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("boya_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("siparis_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("optimizasyon_detayli_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column("optimizasyon_detaysiz_ciktisi", sa.Boolean(), nullable=False, server_default=sa.text("true")),
            sa.Column(
                "updated_at",
                postgresql.TIMESTAMP(timezone=True),
                server_default=sa.text("now()"),
                nullable=False,
            ),
            sa.ForeignKeyConstraint(["project_id"], ["project.id"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint(["remote_id"], ["remote.id"], ondelete=None),
            sa.PrimaryKeyConstraint("id"),
        )
