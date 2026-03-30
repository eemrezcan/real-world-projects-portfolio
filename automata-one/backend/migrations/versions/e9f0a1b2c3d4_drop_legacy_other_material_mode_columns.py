"""drop legacy other material mode columns

Revision ID: e9f0a1b2c3d4
Revises: c4d5e6f7a8b9
Create Date: 2026-03-26 18:20:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "e9f0a1b2c3d4"
down_revision = "c4d5e6f7a8b9"
branch_labels = None
depends_on = None


def _has_column(inspector: sa.Inspector, table_name: str, column_name: str) -> bool:
    return any(col.get("name") == column_name for col in inspector.get_columns(table_name))


def _has_check(inspector: sa.Inspector, table_name: str, check_name: str) -> bool:
    return any(constraint.get("name") == check_name for constraint in inspector.get_check_constraints(table_name))


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    for check in inspector.get_check_constraints("other_material"):
        name = check.get("name")
        sqltext = str(check.get("sqltext") or "").lower()
        if not name:
            continue
        if name == "ck_other_material_fiyat_turu" or "fiyat_turu" in sqltext or "hesaplama_turu" in sqltext:
            op.drop_constraint(name, "other_material", type_="check")

    inspector = sa.inspect(bind)
    if _has_column(inspector, "other_material", "fiyat_turu"):
        op.drop_column("other_material", "fiyat_turu")

    inspector = sa.inspect(bind)
    if _has_column(inspector, "other_material", "hesaplama_turu"):
        op.drop_column("other_material", "hesaplama_turu")

    inspector = sa.inspect(bind)
    if _has_column(inspector, "other_material_variant", "birim_agirlik"):
        op.drop_column("other_material_variant", "birim_agirlik")


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not _has_column(inspector, "other_material", "hesaplama_turu"):
        op.add_column("other_material", sa.Column("hesaplama_turu", sa.String(length=20), nullable=True))

    inspector = sa.inspect(bind)
    if not _has_column(inspector, "other_material", "fiyat_turu"):
        op.add_column("other_material", sa.Column("fiyat_turu", sa.String(length=20), nullable=True))

    inspector = sa.inspect(bind)
    if not _has_column(inspector, "other_material_variant", "birim_agirlik"):
        op.add_column("other_material_variant", sa.Column("birim_agirlik", sa.Numeric(), nullable=True))

    inspector = sa.inspect(bind)
    if _has_column(inspector, "other_material", "fiyat_turu") and not _has_check(
        inspector,
        "other_material",
        "ck_other_material_fiyat_turu",
    ):
        op.create_check_constraint(
            "ck_other_material_fiyat_turu",
            "other_material",
            "(fiyat_turu IS NULL) OR (fiyat_turu IN ('adet_fiyat', 'metre_fiyat', 'agirlik_fiyat'))",
        )
