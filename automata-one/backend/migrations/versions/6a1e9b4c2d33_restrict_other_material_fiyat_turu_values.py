"""restrict other material fiyat_turu values

Revision ID: 6a1e9b4c2d33
Revises: 3d94a0d6f1b2
Create Date: 2026-03-06 22:45:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "6a1e9b4c2d33"
down_revision: Union[str, Sequence[str], None] = "3d94a0d6f1b2"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_check_constraint(inspector: sa.Inspector, table_name: str, constraint_name: str) -> bool:
    return any(row.get("name") == constraint_name for row in inspector.get_check_constraints(table_name))


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    formul_count = bind.execute(
        sa.text("SELECT COUNT(*) FROM other_material WHERE fiyat_turu = 'formul_fiyat'")
    ).scalar()
    if int(formul_count or 0) > 0:
        raise RuntimeError(
            "Cannot drop 'formul_fiyat' from ck_other_material_fiyat_turu while rows still use that value."
        )

    if _has_check_constraint(inspector, "other_material", "ck_other_material_fiyat_turu"):
        op.drop_constraint("ck_other_material_fiyat_turu", "other_material", type_="check")

    op.create_check_constraint(
        "ck_other_material_fiyat_turu",
        "other_material",
        "(fiyat_turu IS NULL) OR (fiyat_turu IN ('adet_fiyat', 'metre_fiyat', 'agirlik_fiyat'))",
    )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    if _has_check_constraint(inspector, "other_material", "ck_other_material_fiyat_turu"):
        op.drop_constraint("ck_other_material_fiyat_turu", "other_material", type_="check")

    op.create_check_constraint(
        "ck_other_material_fiyat_turu",
        "other_material",
        "(fiyat_turu IS NULL) OR (fiyat_turu IN ('adet_fiyat', 'metre_fiyat', 'agirlik_fiyat', 'formul_fiyat'))",
    )
