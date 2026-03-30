"""backfill order production stages for active orders

Revision ID: 5e6f7a8b9c02
Revises: 4d5e6f7a8b91
Create Date: 2026-03-05 20:30:00.000000

"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Sequence, Union
from uuid import uuid4

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "5e6f7a8b9c02"
down_revision: Union[str, Sequence[str], None] = "4d5e6f7a8b91"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


ACTIVE_ORDER_STATUSES = (
    "new",
    "confirmed",
    "in_production",
    "produced",
    "ready_for_delivery",
    "in_delivery",
)


def backfill_order_production_stages(conn) -> int:
    order = sa.table(
        "order",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("status", sa.String()),
    )
    stage = sa.table(
        "production_stage",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("is_active", sa.Boolean()),
        sa.column("sort_order", sa.Integer()),
    )
    link = sa.table(
        "order_production_stage",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("order_id", postgresql.UUID(as_uuid=True)),
        sa.column("production_stage_id", postgresql.UUID(as_uuid=True)),
        sa.column("status", sa.String()),
        sa.column("planned_start_date", sa.TIMESTAMP(timezone=True)),
        sa.column("planned_end_date", sa.TIMESTAMP(timezone=True)),
        sa.column("actual_start_date", sa.TIMESTAMP(timezone=True)),
        sa.column("actual_end_date", sa.TIMESTAMP(timezone=True)),
        sa.column("notes", sa.Text()),
        sa.column("updated_by", postgresql.UUID(as_uuid=True)),
        sa.column("created_at", sa.TIMESTAMP(timezone=True)),
        sa.column("updated_at", sa.TIMESTAMP(timezone=True)),
    )

    stage_ids = [
        row["id"]
        for row in conn.execute(
            sa.select(stage.c.id)
            .where(stage.c.is_active == sa.true())
            .order_by(stage.c.sort_order.asc(), stage.c.id.asc())
        ).mappings().all()
    ]
    if not stage_ids:
        return 0

    order_ids = [
        row["id"]
        for row in conn.execute(sa.select(order.c.id).where(order.c.status.in_(ACTIVE_ORDER_STATUSES))).mappings().all()
    ]
    if not order_ids:
        return 0

    existing_pairs = {
        (row["order_id"], row["production_stage_id"])
        for row in conn.execute(
            sa.select(link.c.order_id, link.c.production_stage_id).where(link.c.order_id.in_(order_ids))
        ).mappings().all()
    }

    now_ts = datetime.now(timezone.utc)
    rows_to_insert: list[dict] = []
    for order_id in order_ids:
        for stage_id in stage_ids:
            pair = (order_id, stage_id)
            if pair in existing_pairs:
                continue
            existing_pairs.add(pair)
            rows_to_insert.append(
                {
                    "id": uuid4(),
                    "order_id": order_id,
                    "production_stage_id": stage_id,
                    "status": "pending",
                    "planned_start_date": None,
                    "planned_end_date": None,
                    "actual_start_date": None,
                    "actual_end_date": None,
                    "notes": None,
                    "updated_by": None,
                    "created_at": now_ts,
                    "updated_at": now_ts,
                }
            )

    if rows_to_insert:
        conn.execute(link.insert(), rows_to_insert)
    return len(rows_to_insert)


def upgrade() -> None:
    conn = op.get_bind()
    backfill_order_production_stages(conn)


def downgrade() -> None:
    pass
