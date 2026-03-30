"""add calc_config to system_variant and variable_values to project_system

Revision ID: 1c0f74f5215b
Revises: 0e1d0a6b24af
Create Date: 2025-12-15 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "1c0f74f5215b"
down_revision: Union[str, Sequence[str], None] = "0e1d0a6b24af"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


SEED_CALC_CONFIG = {
    "version": 1,
    "variables": [
        {
            "key": "sistem_genislik",
            "label": "En (mm)",
            "type": "number",
            "unit": "mm",
            "defaultValue": 0,
            "min": 0,
            "max": None,
            "step": 1,
            "required": False,
        },
        {
            "key": "sistem_yukseklik",
            "label": "Yükseklik (mm)",
            "type": "number",
            "unit": "mm",
            "defaultValue": 0,
            "min": 0,
            "max": None,
            "step": 1,
            "required": False,
        },
        {
            "key": "sistem_adet",
            "label": "Adet",
            "type": "number",
            "unit": None,
            "defaultValue": 1,
            "min": 0,
            "max": None,
            "step": 1,
            "required": False,
        },
    ],
    "formulas": [],
}


def upgrade() -> None:
    op.add_column(
        "system_variant",
        sa.Column(
            "calc_config",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )
    op.add_column(
        "project_system",
        sa.Column(
            "variable_values",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )

    conn = op.get_bind()

    # Seed calc_config for all existing variants
    conn.execute(
        sa.text(
            """
            UPDATE system_variant
            SET calc_config = :cfg
            WHERE calc_config IS NULL OR calc_config = '{}'::jsonb
            """
        ).bindparams(sa.bindparam("cfg", value=SEED_CALC_CONFIG, type_=postgresql.JSONB))
    )

    # Backfill variable_values from existing width/height/quantity
    conn.execute(
        sa.text(
            """
            UPDATE project_system
            SET variable_values = jsonb_build_object(
                'sistem_genislik', COALESCE(width_mm, 0),
                'sistem_yukseklik', COALESCE(height_mm, 0),
                'sistem_adet', COALESCE(quantity, 0)
            )
            WHERE variable_values IS NULL OR variable_values = '{}'::jsonb
            """
        )
    )


def downgrade() -> None:
    op.drop_column("project_system", "variable_values")
    op.drop_column("system_variant", "calc_config")
