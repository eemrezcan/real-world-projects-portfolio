"""extend_other_material_and_templates_and_psm

Revision ID: ae2dd43b8717
Revises: 7f91fed6f2ff
Create Date: 2026-03-03 21:09:52.853874

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = 'ae2dd43b8717'
down_revision: Union[str, Sequence[str], None] = '7f91fed6f2ff'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("other_material", sa.Column("fiyat_turu", sa.String(length=20), nullable=True))
    op.execute(
        sa.text(
            """
            UPDATE other_material
               SET fiyat_turu = 'agirlik_fiyat'
             WHERE hesaplama_turu = 'olculu'
               AND fiyat_turu IS NULL
            """
        )
    )
    op.execute(
        sa.text(
            """
            UPDATE other_material
               SET fiyat_turu = 'adet_fiyat'
             WHERE hesaplama_turu = 'adetli'
               AND fiyat_turu IS NULL
            """
        )
    )
    op.create_check_constraint(
        "ck_other_material_fiyat_turu",
        "other_material",
        "(fiyat_turu IS NULL) OR (fiyat_turu IN ('adet_fiyat', 'metre_fiyat', 'agirlik_fiyat', 'formul_fiyat'))",
    )

    op.add_column("project_system_material", sa.Column("variant_key", sa.String(length=50), nullable=True))
    op.add_column("project_system_material", sa.Column("optimization_result", postgresql.JSONB(astext_type=sa.Text()), nullable=True))

    op.add_column("system_material_template", sa.Column("formula_price", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("system_material_template", "formula_price")
    op.drop_column("project_system_material", "optimization_result")
    op.drop_column("project_system_material", "variant_key")
    op.drop_constraint("ck_other_material_fiyat_turu", "other_material", type_="check")
    op.drop_column("other_material", "fiyat_turu")
