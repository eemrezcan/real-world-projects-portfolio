"""backend optimize contract cleanup

Revision ID: 7b1c9d2e4f60
Revises: 6a1e9b4c2d33
Create Date: 2026-03-07 19:40:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "7b1c9d2e4f60"
down_revision: Union[str, Sequence[str], None] = "6a1e9b4c2d33"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(inspector: sa.Inspector, table_name: str, column_name: str) -> bool:
    return any(col["name"] == column_name for col in inspector.get_columns(table_name))


def _has_check_constraint(inspector: sa.Inspector, table_name: str, constraint_name: str) -> bool:
    return any(row.get("name") == constraint_name for row in inspector.get_check_constraints(table_name))


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    op.execute(
        sa.text(
            """
            UPDATE other_material
            SET optimizasyon_turu = 'bfd_material'
            WHERE lower(btrim(COALESCE(optimizasyon_turu, ''))) = 'ffd_material'
            """
        )
    )

    if not _has_column(inspector, "project_optimization", "engine_snapshot"):
        op.add_column(
            "project_optimization",
            sa.Column("engine_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        )
    op.alter_column("project_optimization", "engine_used", existing_type=sa.String(length=50), nullable=True)

    op.execute(
        sa.text(
            """
            UPDATE project_optimization
            SET engine_used = 'bfd_material'
            WHERE optimization_type = 'other_material'
              AND lower(btrim(COALESCE(engine_used, ''))) = 'ffd_material'
            """
        )
    )
    op.execute(
        sa.text(
            """
            UPDATE project_optimization
            SET engine_snapshot = CASE
                WHEN optimization_type = 'profile' THEN
                    jsonb_build_object(
                        'selection_allowed', false,
                        'source', COALESCE(NULLIF(engine_used, ''), 'legacy_profile_engine'),
                        'deduction_count',
                        CASE
                            WHEN jsonb_typeof(deductions) = 'array' THEN jsonb_array_length(deductions)
                            ELSE 0
                        END
                    )
                WHEN optimization_type = 'other_material' AND NULLIF(engine_used, '') IS NOT NULL THEN
                    jsonb_build_object(
                        'engine_key', lower(btrim(engine_used)),
                        'engine_keys', jsonb_build_array(lower(btrim(engine_used))),
                        'deduction_count',
                        CASE
                            WHEN jsonb_typeof(deductions) = 'array' THEN jsonb_array_length(deductions)
                            ELSE 0
                        END
                    )
                ELSE engine_snapshot
            END
            WHERE engine_snapshot IS NULL
            """
        )
    )
    op.execute(
        sa.text(
            """
            UPDATE project_optimization
            SET engine_used = NULL
            WHERE optimization_type = 'profile'
            """
        )
    )

    if not _has_column(inspector, "bulk_optimization", "engine_snapshot"):
        op.add_column(
            "bulk_optimization",
            sa.Column("engine_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        )
    op.alter_column("bulk_optimization", "engine_used", existing_type=sa.String(length=50), nullable=True)

    inspector = sa.inspect(bind)
    if _has_check_constraint(inspector, "bulk_optimization", "ck_bulk_optimization_type"):
        op.drop_constraint("ck_bulk_optimization_type", "bulk_optimization", type_="check")

    op.execute(sa.text("UPDATE bulk_optimization SET optimization_type = 'mixed'"))
    op.execute(
        sa.text(
            """
            UPDATE bulk_optimization
            SET engine_used = 'bfd_material'
            WHERE lower(btrim(COALESCE(engine_used, ''))) = 'ffd_material'
            """
        )
    )
    op.execute(
        sa.text(
            """
            UPDATE bulk_optimization
            SET engine_snapshot = jsonb_build_object(
                'scope', 'legacy_bulk',
                'engine_key', NULLIF(lower(btrim(COALESCE(engine_used, ''))), ''),
                'engine_keys',
                CASE
                    WHEN NULLIF(engine_used, '') IS NULL THEN '[]'::jsonb
                    ELSE jsonb_build_array(lower(btrim(engine_used)))
                END,
                'deduction_count',
                CASE
                    WHEN jsonb_typeof(deductions) = 'array' THEN jsonb_array_length(deductions)
                    ELSE 0
                END
            )
            WHERE engine_snapshot IS NULL
            """
        )
    )

    op.create_check_constraint(
        "ck_bulk_optimization_type",
        "bulk_optimization",
        "optimization_type IN ('mixed')",
    )


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)

    op.execute(
        sa.text(
            """
            UPDATE project_optimization
            SET engine_used = COALESCE(engine_used, 'reconcile_profile_deductions')
            WHERE optimization_type = 'profile'
            """
        )
    )
    op.alter_column("project_optimization", "engine_used", existing_type=sa.String(length=50), nullable=False)
    if _has_column(inspector, "project_optimization", "engine_snapshot"):
        op.drop_column("project_optimization", "engine_snapshot")

    inspector = sa.inspect(bind)
    if _has_check_constraint(inspector, "bulk_optimization", "ck_bulk_optimization_type"):
        op.drop_constraint("ck_bulk_optimization_type", "bulk_optimization", type_="check")
    op.execute(sa.text("UPDATE bulk_optimization SET optimization_type = 'other_material' WHERE optimization_type = 'mixed'"))
    op.create_check_constraint(
        "ck_bulk_optimization_type",
        "bulk_optimization",
        "optimization_type IN ('profile','other_material')",
    )
    op.execute(
        sa.text(
            """
            UPDATE bulk_optimization
            SET engine_used = COALESCE(engine_used, 'bfd_material')
            WHERE engine_used IS NULL
            """
        )
    )
    op.alter_column("bulk_optimization", "engine_used", existing_type=sa.String(length=50), nullable=False)
    if _has_column(inspector, "bulk_optimization", "engine_snapshot"):
        op.drop_column("bulk_optimization", "engine_snapshot")
