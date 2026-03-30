"""rename cart pricing snapshot table to order pricing snapshot

Revision ID: e3f4a5b6c7d8
Revises: d1e2f3a4b5c6
Create Date: 2026-03-26 17:25:00.000000
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision = "e3f4a5b6c7d8"
down_revision = "d1e2f3a4b5c6"
branch_labels = None
depends_on = None


def _table_exists(conn, table_name: str) -> bool:
    return bool(
        conn.execute(
            sa.text(
                """
                SELECT 1
                FROM information_schema.tables
                WHERE table_schema = current_schema()
                  AND table_name = :table_name
                LIMIT 1
                """
            ),
            {"table_name": table_name},
        ).scalar()
    )


def _index_exists(conn, index_name: str) -> bool:
    return bool(
        conn.execute(
            sa.text(
                """
                SELECT 1
                FROM pg_indexes
                WHERE schemaname = current_schema()
                  AND indexname = :index_name
                LIMIT 1
                """
            ),
            {"index_name": index_name},
        ).scalar()
    )


def upgrade() -> None:
    conn = op.get_bind()

    if _table_exists(conn, "cart_pricing_snapshot") and not _table_exists(conn, "order_pricing_snapshot"):
        op.execute(sa.text('ALTER TABLE "cart_pricing_snapshot" RENAME TO "order_pricing_snapshot"'))

    old_index = "ix_project_pricing_snapshot_project_id"
    new_index = "ix_order_pricing_snapshot_cart_id"

    if _index_exists(conn, old_index) and not _index_exists(conn, new_index):
        op.execute(sa.text(f'ALTER INDEX "{old_index}" RENAME TO "{new_index}"'))

    if _table_exists(conn, "order_pricing_snapshot") and not _index_exists(conn, new_index):
        op.create_index(new_index, "order_pricing_snapshot", ["cart_id"], unique=False)


def downgrade() -> None:
    conn = op.get_bind()

    old_index = "ix_project_pricing_snapshot_project_id"
    new_index = "ix_order_pricing_snapshot_cart_id"

    if _index_exists(conn, new_index) and not _index_exists(conn, old_index):
        op.execute(sa.text(f'ALTER INDEX "{new_index}" RENAME TO "{old_index}"'))

    if _table_exists(conn, "order_pricing_snapshot") and not _table_exists(conn, "cart_pricing_snapshot"):
        op.execute(sa.text('ALTER TABLE "order_pricing_snapshot" RENAME TO "cart_pricing_snapshot"'))
