"""seed default production stages

Revision ID: 4d5e6f7a8b91
Revises: 3c4d5e6f7a80
Create Date: 2026-03-05 20:25:00.000000

"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Sequence, Union
from uuid import uuid4

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "4d5e6f7a8b91"
down_revision: Union[str, Sequence[str], None] = "3c4d5e6f7a80"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


DEFAULT_STAGE_ROWS = [
    {"name": "Kesim", "sort_order": 1, "color_hex": "#EF4444"},
    {"name": "Delme / Isleme", "sort_order": 2, "color_hex": "#F97316"},
    {"name": "Kaynak", "sort_order": 3, "color_hex": "#EAB308"},
    {"name": "Montaj", "sort_order": 4, "color_hex": "#22C55E"},
    {"name": "Boyama", "sort_order": 5, "color_hex": "#3B82F6"},
    {"name": "Cam Takma", "sort_order": 6, "color_hex": "#06B6D4"},
    {"name": "Aksesuar Montaji", "sort_order": 7, "color_hex": "#8B5CF6"},
    {"name": "Kalite Kontrol", "sort_order": 8, "color_hex": "#EC4899"},
    {"name": "Paketleme", "sort_order": 9, "color_hex": "#6B7280"},
]


def seed_default_production_stages(conn) -> int:
    table = sa.table(
        "production_stage",
        sa.column("id", sa.dialects.postgresql.UUID(as_uuid=True)),
        sa.column("name", sa.String()),
        sa.column("description", sa.Text()),
        sa.column("sort_order", sa.Integer()),
        sa.column("color_hex", sa.String()),
        sa.column("is_active", sa.Boolean()),
        sa.column("is_default", sa.Boolean()),
        sa.column("created_at", sa.TIMESTAMP(timezone=True)),
        sa.column("updated_at", sa.TIMESTAMP(timezone=True)),
    )

    existing_names = {
        row["name"]
        for row in conn.execute(sa.select(table.c.name).where(table.c.is_default == sa.true())).mappings().all()
    }

    now_ts = datetime.now(timezone.utc)
    inserted = 0
    for row in DEFAULT_STAGE_ROWS:
        if row["name"] in existing_names:
            continue
        conn.execute(
            table.insert().values(
                id=uuid4(),
                name=row["name"],
                description=None,
                sort_order=row["sort_order"],
                color_hex=row["color_hex"],
                is_active=True,
                is_default=True,
                created_at=now_ts,
                updated_at=now_ts,
            )
        )
        inserted += 1
    return inserted


def upgrade() -> None:
    conn = op.get_bind()
    seed_default_production_stages(conn)


def downgrade() -> None:
    conn = op.get_bind()
    conn.execute(sa.text("DELETE FROM production_stage WHERE is_default = true"))
