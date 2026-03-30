"""add order production progress cache

Revision ID: e5f6a7b8c9d0
Revises: d4e5f6a7b8c9
Create Date: 2026-03-06 07:05:00.000000

"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "e5f6a7b8c9d0"
down_revision: Union[str, Sequence[str], None] = "d4e5f6a7b8c9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "order",
        sa.Column(
            "production_progress",
            sa.Numeric(precision=5, scale=2),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )
    op.create_index("ix_order_production_progress", "order", ["production_progress"], unique=False)

    op.execute(
        """
        WITH order_progress AS (
            SELECT
                ops.order_id AS order_id,
                ROUND(
                    (SUM(CASE WHEN ops.status IN ('completed', 'skipped') THEN 1 ELSE 0 END)::numeric * 100.0)
                    / NULLIF(COUNT(ops.id), 0),
                    2
                ) AS progress_value
            FROM order_production_stage AS ops
            GROUP BY ops.order_id
        )
        UPDATE "order" AS o
        SET production_progress = COALESCE(order_progress.progress_value, 0)
        FROM order_progress
        WHERE o.id = order_progress.order_id;
        """
    )


def downgrade() -> None:
    op.drop_index("ix_order_production_progress", table_name="order")
    op.drop_column("order", "production_progress")
