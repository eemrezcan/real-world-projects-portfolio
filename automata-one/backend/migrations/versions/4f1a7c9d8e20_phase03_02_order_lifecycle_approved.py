"""phase03.02 order lifecycle approved status

Revision ID: 4f1a7c9d8e20
Revises: 3ab7c4d5e6f0
Create Date: 2026-03-21 15:10:00.000000
"""

from alembic import op


# revision identifiers, used by Alembic.
revision = "4f1a7c9d8e20"
down_revision = "3ab7c4d5e6f0"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_constraint("ck_order_status", "order", type_="check")
    op.create_check_constraint(
        "ck_order_status",
        "order",
        "status IN ('new','approved','confirmed','in_production','produced','ready_for_delivery','in_delivery','delivered','cancelled')",
    )
    op.execute("UPDATE \"order\" SET status = 'approved' WHERE status = 'new'")


def downgrade() -> None:
    op.execute("UPDATE \"order\" SET status = 'new' WHERE status = 'approved'")
    op.drop_constraint("ck_order_status", "order", type_="check")
    op.create_check_constraint(
        "ck_order_status",
        "order",
        "status IN ('new','confirmed','in_production','produced','ready_for_delivery','in_delivery','delivered','cancelled')",
    )
