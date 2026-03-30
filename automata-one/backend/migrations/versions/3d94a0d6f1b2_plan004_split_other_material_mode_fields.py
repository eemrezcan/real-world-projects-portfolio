"""plan004 split other material mode fields

Revision ID: 3d94a0d6f1b2
Revises: 0f1a2b3c4d5e
Create Date: 2026-03-06 15:20:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "3d94a0d6f1b2"
down_revision: Union[str, Sequence[str], None] = "0f1a2b3c4d5e"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(inspector: sa.Inspector, table_name: str, column_name: str) -> bool:
    return any(col["name"] == column_name for col in inspector.get_columns(table_name))


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if not _has_column(inspector, "other_material", "varyantli"):
        op.add_column(
            "other_material",
            sa.Column("varyantli", sa.Boolean(), nullable=True, server_default=sa.false()),
        )
    if not _has_column(inspector, "other_material", "satis_turu"):
        op.add_column("other_material", sa.Column("satis_turu", sa.String(length=20), nullable=True))
    if not _has_column(inspector, "other_material", "optimizasyon_turu"):
        op.add_column("other_material", sa.Column("optimizasyon_turu", sa.String(length=50), nullable=True))
    if not _has_column(inspector, "project_extra_material", "variant_key"):
        op.add_column("project_extra_material", sa.Column("variant_key", sa.String(length=50), nullable=True))

    op.execute(
        """
        UPDATE other_material
        SET
            varyantli = CASE
                WHEN lower(btrim(COALESCE(hesaplama_turu, ''))) = 'optimizasyonlu' THEN TRUE
                WHEN varyantli IS NOT NULL THEN varyantli
                ELSE FALSE
            END,
            satis_turu = CASE
                WHEN lower(btrim(COALESCE(satis_turu, ''))) IN ('adet', 'olcu') THEN lower(btrim(satis_turu))
                WHEN lower(btrim(COALESCE(hesaplama_turu, ''))) IN ('metreli', 'olculu', 'optimizasyonlu') THEN 'olcu'
                ELSE 'adet'
            END,
            optimizasyon_turu = CASE
                WHEN lower(btrim(COALESCE(optimizasyon_turu, ''))) = 'bfd_material' THEN 'bfd_material'
                WHEN lower(btrim(COALESCE(hesaplama_turu, ''))) = 'optimizasyonlu' THEN 'bfd_material'
                ELSE NULL
            END
        """
    )

    op.execute(
        """
        UPDATE other_material
        SET optimizasyon_turu = NULL
        WHERE NOT (varyantli IS TRUE AND satis_turu = 'olcu')
        """
    )

    op.alter_column(
        "other_material",
        "varyantli",
        existing_type=sa.Boolean(),
        nullable=False,
        server_default=sa.false(),
    )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if _has_column(inspector, "other_material", "hesaplama_turu"):
        op.execute(
            """
            UPDATE other_material
            SET hesaplama_turu = CASE
                WHEN varyantli IS TRUE AND satis_turu = 'olcu' AND optimizasyon_turu = 'bfd_material' THEN 'optimizasyonlu'
                WHEN satis_turu = 'olcu' THEN 'metreli'
                ELSE 'adetli'
            END
            """
        )

    if _has_column(inspector, "project_extra_material", "variant_key"):
        op.drop_column("project_extra_material", "variant_key")
    if _has_column(inspector, "other_material", "optimizasyon_turu"):
        op.drop_column("other_material", "optimizasyon_turu")
    if _has_column(inspector, "other_material", "satis_turu"):
        op.drop_column("other_material", "satis_turu")
    if _has_column(inspector, "other_material", "varyantli"):
        op.drop_column("other_material", "varyantli")
