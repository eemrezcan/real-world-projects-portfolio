"""add snapshot columns to project product

Revision ID: e7f8a9b0c1d2
Revises: d6e7f8a9b0c1
Create Date: 2026-03-08 23:55:00.000000
"""

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "e7f8a9b0c1d2"
down_revision = "d6e7f8a9b0c1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("project_product", sa.Column("product_name_snapshot", sa.String(length=255), nullable=True))
    op.add_column("project_product", sa.Column("variant_label_snapshot", sa.String(length=255), nullable=True))
    op.add_column("project_product", sa.Column("product_photo_url_snapshot", sa.String(length=500), nullable=True))
    op.add_column("project_product", sa.Column("pricing_type_snapshot", sa.String(length=20), nullable=True))
    op.add_column("project_product", sa.Column("unit_snapshot", sa.String(length=10), nullable=True))

    op.execute(
        """
        UPDATE project_product AS pp
        SET
            product_name_snapshot = p.name,
            variant_label_snapshot = (
                SELECT pv.label
                FROM product_variant AS pv
                WHERE pv.id = pp.product_variant_id
            ),
            product_photo_url_snapshot = p.photo_url,
            pricing_type_snapshot = p.pricing_type,
            unit_snapshot = p.unit
        FROM product AS p
        WHERE pp.product_id = p.id
        """
    )


def downgrade() -> None:
    op.drop_column("project_product", "unit_snapshot")
    op.drop_column("project_product", "pricing_type_snapshot")
    op.drop_column("project_product", "product_photo_url_snapshot")
    op.drop_column("project_product", "variant_label_snapshot")
    op.drop_column("project_product", "product_name_snapshot")
