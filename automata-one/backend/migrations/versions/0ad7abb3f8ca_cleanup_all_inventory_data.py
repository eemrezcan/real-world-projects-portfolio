"""cleanup_all_inventory_data

Revision ID: 0ad7abb3f8ca
Revises: 4d12f7c4b9ae
Create Date: 2026-03-04 22:59:03.804525

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0ad7abb3f8ca'
down_revision: Union[str, Sequence[str], None] = '4d12f7c4b9ae'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Cleanup all inventory data for manual stock-card transition."""
    conn = op.get_bind()

    movement_delete = conn.execute(sa.text("DELETE FROM inventory_movement"))
    print(f"[cleanup_all_inventory_data] Deleted {movement_delete.rowcount} inventory_movement records")

    tx_delete = conn.execute(sa.text("DELETE FROM project_inventory_tx"))
    print(f"[cleanup_all_inventory_data] Deleted {tx_delete.rowcount} project_inventory_tx records")

    item_delete = conn.execute(sa.text("DELETE FROM inventory_item"))
    print(f"[cleanup_all_inventory_data] Deleted {item_delete.rowcount} inventory_item records")

    project_reset = conn.execute(
        sa.text(
            """
            UPDATE project
               SET stock_last_synced_at = NULL,
                   stock_last_sync_batch_id = NULL,
                   stock_last_sync_by = NULL
            """
        )
    )
    print(f"[cleanup_all_inventory_data] Reset stock sync fields on {project_reset.rowcount} project rows")


def downgrade() -> None:
    """No-op: this migration performs irreversible data cleanup."""
    pass
