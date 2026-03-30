"""allow profile source variants on product

Revision ID: c4d5e6f7a8b9
Revises: b3c4d5e6f7a8
Create Date: 2026-03-26 13:30:00.000000
"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "c4d5e6f7a8b9"
down_revision = "b3c4d5e6f7a8"
branch_labels = None
depends_on = None


def _drop_source_variant_fk_constraints() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    for fk in inspector.get_foreign_keys("product"):
        constrained = list(fk.get("constrained_columns") or [])
        if "source_variant_id" in constrained and fk.get("name"):
            op.drop_constraint(fk["name"], "product", type_="foreignkey")


def upgrade() -> None:
    _drop_source_variant_fk_constraints()

    op.execute("ALTER TABLE product DROP CONSTRAINT IF EXISTS ck_product_source_variant_type")
    op.execute("ALTER TABLE product DROP CONSTRAINT IF EXISTS ck_product_profile_variant_required")

    op.create_check_constraint(
        "ck_product_source_variant_type",
        "product",
        "source_variant_id IS NULL OR source_type IN ('profile','other_material')",
    )


def downgrade() -> None:
    op.execute("ALTER TABLE product DROP CONSTRAINT IF EXISTS ck_product_profile_variant_required")
    op.execute("ALTER TABLE product DROP CONSTRAINT IF EXISTS ck_product_source_variant_type")

    op.create_check_constraint(
        "ck_product_source_variant_type",
        "product",
        "source_variant_id IS NULL OR source_type = 'other_material'",
    )
    op.create_foreign_key(
        "product_source_variant_id_fkey",
        "product",
        "other_material_variant",
        ["source_variant_id"],
        ["id"],
        ondelete="SET NULL",
    )
